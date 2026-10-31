"""手机写接口（契约 §6）：字段级写入、幂等、前置校验、待入库、撤销、回放一致性。

用真 HTTP + 真 Store（与 tests/test_mobile_api.py 同一套路）。测试里没有 Qt
事件循环，所以请求放后台线程、测试主线程手动泵写队列（app._drain_writes）——
生产里是 QTimer 在 Qt 主线程做同一件事，Store 的使用者也始终是同一个线程。
"""

from __future__ import annotations

try:  # 无头 + 禁弹窗（tests/support.py）：discover 与 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import tempfile
import threading
import unittest
from pathlib import Path

import requests
from PySide6.QtWidgets import QApplication

from stockloc.mobile.app import MobileApp
from stockloc.mobile.auth import AuthStore
from stockloc.replay import apply_ops, assert_same, dump, op_rows
from stockloc.store import Store

_app = QApplication.instance() or QApplication([])


class WriteTestBase(unittest.TestCase):
    """一个 4×4 的盒子 + 一个 2×3 的盒子，一个已入库格位和一份料号档案。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / "stock.db")
        self.box = self.store.add_box("贴片元件盒 · 16格", 4, 4, "工作台", 1)
        self.uid = self.store.box(self.box).uid
        self.other = self.store.add_box("电阻盒 · 6格", 2, 3)
        self.other_uid = self.store.box(self.other).uid
        self.store.upsert_part(
            "10K", "贴片电阻", "0805", "个", "50V", "", "C25804", "", "1%", ""
        )
        self.store.set_slot(self.box, 0, 0, "10K", 100, "盘过", "0805", "50V")
        self.store.set_slot(self.other, 0, 1, "10K", 50, "", "0805", "50V")

        self.app = MobileApp(
            self.store,
            root=self.root,
            port=0,
            tls=False,
            auth=AuthStore(self.root / "mobile_tokens.json"),
        )
        self.app.start()
        self.base = f"http://127.0.0.1:{self.app.port}"
        self.session = requests.Session()
        self.session.trust_env = False
        self.token = self._pair()
        self.h = {"Authorization": f"Bearer {self.token}"}
        self.wh = {**self.h, "X-StockLoc-Write": "1"}

    def tearDown(self):
        self.session.close()
        self.app.stop()
        self.store.conn.close()

    # ---------------- 工具 ----------------
    def _pair(self) -> str:
        code, _left = self.app.pairing_code()
        self.assertTrue(code)
        response = self.session.post(
            self.base + "/api/pair",
            json={"code": code, "device_name": "Pixel 8", "platform": "Android 14"},
            timeout=8,
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["token"]

    def get(self, path: str, **kwargs):
        headers = dict(self.h)
        headers.update(kwargs.pop("headers", {}) or {})
        return self.session.get(self.base + path, headers=headers, timeout=8, **kwargs)

    def write(self, method: str, path: str, payload=None, headers=None):
        """发写请求并泵写队列：Store 只在测试主线程被碰，和生产一致。"""
        result: dict = {}

        def run():
            result["response"] = self.session.request(
                method,
                self.base + path,
                json=payload,
                headers=self.wh if headers is None else headers,
                timeout=10,
            )

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        while thread.is_alive():
            self.app._drain_writes()
            thread.join(0.01)
        thread.join()
        return result["response"]

    def slot_path(self, row: int, col: int, uid: str | None = None) -> str:
        return f"/api/slots/{uid or self.uid}/{row}/{col}"

    def slot_detail(self, row: int, col: int) -> dict:
        response = self.get(self.slot_path(row, col))
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def base_hlc(self, row: int, col: int, *fields: str) -> dict:
        """按 GET /api/slots 的 base.hlc 拼前置条件，只取要写的字段。"""
        hlc = self.slot_detail(row, col)["base"]["hlc"]
        return {"hlc": {name: hlc.get(name) for name in fields}}

    def ops(self, **where):
        sql = "SELECT * FROM ops"
        args: list = []
        if where:
            sql += " WHERE " + " AND ".join(f"{key}=?" for key in where)
            args = list(where.values())
        sql += " ORDER BY seq"
        return [dict(row) for row in self.store.conn.execute(sql, args)]

    def stock_log_count(self) -> int:
        return int(
            self.store.conn.execute("SELECT COUNT(*) FROM stock_log").fetchone()[0]
        )

    def assert_replay_equal(self):
        target = Store(self.root / "replay.db")
        try:
            applied = apply_ops(target, op_rows(self.store))
            self.assertGreater(applied, 0)
            assert_same(dump(self.store), dump(target), "回放")
            self.assertEqual(apply_ops(target, op_rows(self.store)), 0)
        finally:
            target.conn.close()


class SlotPatchTest(WriteTestBase):
    def test_patch_only_touches_given_fields(self):
        # 手机读到的是「盘过」；接着电脑端把备注改了，手机回来只改数量。
        base = {"hlc": {"qty": None}}
        self.store.set_slot(self.box, 0, 0, "10K", 100, "盘过，只剩一盘", "0805", "50V")
        before_note_ops = len(self.ops(field="note"))

        response = self.write(
            "PATCH",
            self.slot_path(0, 0),
            {"set": {"qty": 80}, "base": base, "intent_id": "intent-field-0001"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertTrue(data["applied"])
        self.assertFalse(data["replayed"])
        self.assertEqual(
            data["cell"],
            {"pn": "10K", "qty": 80, "note": "盘过，只剩一盘",
             "spec": "0805", "voltage": "50V"},
        )
        # 电脑端的备注没被整格快照吞掉，而且手机没写 note op。
        self.assertEqual(
            self.store.slot_state(self.box, 0, 0)["note"], "盘过，只剩一盘"
        )
        self.assertEqual(len(self.ops(field="note")), before_note_ops)
        # GET /api/slots 反映新值，并带回新的逐字段 HLC。
        detail = self.slot_detail(0, 0)
        self.assertEqual(detail["cell"]["qty"], 80)
        self.assertRegex(data["base"]["hlc"]["qty"], r"^\d{13}-\d{4}-[0-9a-z]+$")
        self.assertTrue(data["batch"])
        # 变动记录多一条，且挂在同一 batch 上。
        log = self.get("/api/stock-log").json()
        self.assertEqual(log["items"][0]["batch"], data["batch"])
        self.assertEqual(log["items"][0]["new_qty"], 80)

    def test_patch_part_fields_keeps_other_columns(self):
        base = self.base_hlc(0, 0, "pn")
        response = self.write(
            "PATCH",
            self.slot_path(0, 0),
            {
                "set": {"lcsc": "C99999", "unit": "只"},
                "base": base,
                "intent_id": "intent-part-0001",
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        part = self.store.part("10K")
        self.assertEqual(part["lcsc"], "C99999")
        self.assertEqual(part["unit"], "只")
        # 没在 set 里的档案字段保持原值。
        self.assertEqual(part["name"], "贴片电阻")
        self.assertEqual(part["spec"], "0805")
        self.assertEqual(part["voltage"], "50V")
        self.assertEqual(part["tolerance"], "1%")
        self.assertEqual(response.json()["part"]["lcsc"], "C99999")

    def test_patch_name_major_must_match_name(self):
        base = self.base_hlc(0, 0, "pn")
        response = self.write(
            "PATCH",
            self.slot_path(0, 0),
            {
                "set": {"name": "贴片电阻", "name_major": "电容"},
                "base": base,
                "intent_id": "intent-part-0002",
            },
        )
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(response.json()["error"]["code"], "validation")
        self.assertEqual(self.store.part("10K")["name"], "贴片电阻")

    def test_patch_pn_empty_clears_cell(self):
        base = self.base_hlc(0, 0, "pn")
        response = self.write(
            "PATCH",
            self.slot_path(0, 0),
            {"set": {"pn": ""}, "base": base, "intent_id": "intent-clear-0001"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(response.json()["cell"])
        self.assertIsNone(self.store.slot_state(self.box, 0, 0))
        self.assertEqual(self.ops(kind="del")[0]["tbl"], "slots")
        self.assertIsNone(self.slot_detail(0, 0)["cell"])

    def test_delete_slot(self):
        base = self.base_hlc(0, 0, "pn", "*")
        response = self.write(
            "DELETE",
            self.slot_path(0, 0),
            {"base": base, "intent_id": "intent-del-0001"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(response.json()["cell"])
        self.assertIsNone(self.store.slot_state(self.box, 0, 0))

    def test_delete_requires_intent(self):
        response = self.write("DELETE", self.slot_path(0, 0), {})
        self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(response.json()["error"]["code"], "intent_required")
        self.assertIsNotNone(self.store.slot_state(self.box, 0, 0))

    def test_base_hlc_missing_is_412(self):
        response = self.write(
            "PATCH",
            self.slot_path(0, 0),
            {"set": {"qty": 70}, "intent_id": "intent-412-0001"},
        )
        self.assertEqual(response.status_code, 412, response.text)
        error = response.json()["error"]
        self.assertEqual(error["code"], "precondition_required")
        self.assertEqual(error["detail"]["missing"], ["qty"])
        self.assertEqual(self.store.slot_state(self.box, 0, 0)["qty"], 100)

    def test_base_hlc_mismatch_is_409(self):
        # 先让服务端产生 qty 的字段时钟，再用一个过期的值去写。
        first = self.write(
            "PATCH",
            self.slot_path(0, 0),
            {"set": {"qty": 90}, "base": {"hlc": {"qty": None}},
             "intent_id": "intent-409-0001"},
        )
        self.assertEqual(first.status_code, 200, first.text)

        base = {"hlc": {"qty": "0000000000001-0000-000000000000"}}
        response = self.write(
            "PATCH",
            self.slot_path(0, 0),
            {"set": {"qty": 70}, "base": base, "intent_id": "intent-409-0002"},
        )
        self.assertEqual(response.status_code, 409, response.text)
        error = response.json()["error"]
        self.assertEqual(error["code"], "conflict_stale")
        self.assertEqual(error["detail"]["field"], "qty")
        self.assertEqual(error["detail"]["current"]["qty"], 90)
        self.assertEqual(self.store.slot_state(self.box, 0, 0)["qty"], 90)

        # 客户端给 null、服务端已有：同样是 409（说明别人改过这个字段）。
        again = self.write(
            "PATCH",
            self.slot_path(0, 0),
            {"set": {"qty": 70}, "base": {"hlc": {"qty": None}},
             "intent_id": "intent-409-0003"},
        )
        self.assertEqual(again.status_code, 409, again.text)

    def test_out_of_range_and_unknown_field(self):
        bad = self.write(
            "PATCH",
            self.slot_path(9, 0),
            {"set": {"qty": 1}, "base": {"hlc": {"qty": None}},
             "intent_id": "intent-422-0001"},
        )
        self.assertEqual(bad.status_code, 422, bad.text)
        self.assertEqual(bad.json()["error"]["code"], "validation")

        unknown = self.write(
            "PATCH",
            self.slot_path(0, 0),
            {"set": {"price": 1}, "base": {"hlc": {"price": None}},
             "intent_id": "intent-422-0002"},
        )
        self.assertEqual(unknown.status_code, 422, unknown.text)


class IdempotencyTest(WriteTestBase):
    def test_same_intent_replays_first_result(self):
        log_before = self.stock_log_count()
        payload = {
            "set": {"qty": 80},
            "base": {"hlc": {"qty": None}},
            "intent_id": "intent-idem-0001",
        }
        first = self.write("PATCH", self.slot_path(0, 0), payload)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertFalse(first.json()["replayed"])

        # 同一 intent_id 再发一次（内容故意改掉，模拟客户端重试）：只回放首次结果。
        retry = dict(payload)
        retry["set"] = {"qty": 10}
        second = self.write("PATCH", self.slot_path(0, 0), retry)
        self.assertEqual(second.status_code, 200, second.text)
        data = second.json()
        self.assertTrue(data["replayed"])
        self.assertEqual(data["cell"]["qty"], 80)
        self.assertEqual(data["batch"], first.json()["batch"])
        self.assertEqual(self.store.slot_state(self.box, 0, 0)["qty"], 80)
        self.assertEqual(self.stock_log_count(), log_before + 1)

    def test_intent_survives_restart(self):
        payload = {
            "set": {"qty": 80},
            "base": {"hlc": {"qty": None}},
            "intent_id": "intent-restart-0001",
        }
        first = self.write("PATCH", self.slot_path(0, 0), payload)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertTrue((self.root / "mobile" / "intents.jsonl").exists())

        self.app.stop()
        self.app = MobileApp(
            self.store,
            root=self.root,
            port=0,
            tls=False,
            auth=AuthStore(self.root / "mobile_tokens.json"),
        )
        self.app.start()
        self.base = f"http://127.0.0.1:{self.app.port}"

        again = self.write("PATCH", self.slot_path(0, 0), payload)
        self.assertEqual(again.status_code, 200, again.text)
        self.assertTrue(again.json()["replayed"])
        self.assertEqual(self.store.slot_state(self.box, 0, 0)["qty"], 80)


class PendingTest(WriteTestBase):
    def test_add_list_patch_delete(self):
        response = self.write(
            "POST",
            "/api/pending",
            {
                "items": [
                    {"pn": "22uF", "qty": 10, "spec": "0805",
                     "name": "贴片电容", "voltage": "25V", "lcsc": "C45783"},
                    {"pn": "1K", "qty": 5, "spec": "0603", "name": "贴片电阻"},
                ],
                "intent_id": "intent-pending-0001",
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            [item["pn"] for item in response.json()["items"]],
            ["22uF-0805", "1K-0603"],
        )
        listing = self.get("/api/pending").json()
        self.assertEqual({item["pn"] for item in listing["items"]},
                         {"22uF-0805", "1K-0603"})
        # 档案挂在拆掉封装后的料号上（与桌面入库页一致）
        self.assertEqual(self.store.part("22uF")["name"], "贴片电容")

        qty = self.write(
            "PATCH",
            "/api/pending/22uF-0805",
            {"set": {"qty": 42}, "intent_id": "intent-pending-0002"},
        )
        self.assertEqual(qty.status_code, 200, qty.text)
        self.assertEqual(qty.json()["item"]["qty"], 42)
        self.assertEqual(self.store.pending_qtys()["22uF-0805"], 42)

        meta = self.write(
            "PATCH",
            "/api/pending/22uF-0805",
            {"set": {"name": "贴片电容", "link": "https://x/1"},
             "intent_id": "intent-pending-0003"},
        )
        self.assertEqual(meta.status_code, 200, meta.text)
        self.assertEqual(self.store.part("22uF")["link"], "https://x/1")

        removed = self.write(
            "DELETE", "/api/pending/1K-0603", {"intent_id": "intent-pending-0004"}
        )
        self.assertEqual(removed.status_code, 200, removed.text)
        self.assertNotIn("1K-0603", self.store.pending_parts())

        missing = self.write(
            "DELETE", "/api/pending/1K-0603", {"intent_id": "intent-pending-0005"}
        )
        self.assertEqual(missing.status_code, 404, missing.text)

    def test_add_pending_replays(self):
        payload = {
            "items": [{"pn": "22uF", "qty": 10, "spec": "0805"}],
            "intent_id": "intent-pending-0010",
        }
        first = self.write("POST", "/api/pending", payload)
        self.assertEqual(first.status_code, 200, first.text)
        count = len(self.store.pending_parts())
        second = self.write("POST", "/api/pending", payload)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertTrue(second.json()["replayed"])
        self.assertEqual(len(self.store.pending_parts()), count)


class StockInTest(WriteTestBase):
    def test_commit_pending_and_slot(self):
        response = self.write(
            "POST",
            "/api/stock-in/commit",
            {
                "rows": [
                    {"pn": "22uF", "qty": 10, "spec": "0805",
                     "name": "贴片电容", "voltage": "25V", "action": "pending"},
                    {"pn": "1K", "qty": 30, "spec": "0603", "action": "slot",
                     "box_uid": self.other_uid, "row": 1, "col": 2},
                ],
                "intent_id": "intent-stockin-0001",
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["counts"], {"pending": 1, "slot": 1})
        self.assertIn("22uF-0805", self.store.pending_parts())
        cell = self.store.slot_state(self.other, 1, 2)
        self.assertEqual(cell["pn"], "1K")
        self.assertEqual(cell["qty"], 30)
        self.assertEqual(cell["spec"], "0603")

    def test_commit_slot_keeps_unmentioned_fields(self):
        response = self.write(
            "POST",
            "/api/stock-in/commit",
            {
                "rows": [{"pn": "10K", "qty": 77, "action": "slot",
                          "box_uid": self.uid, "row": 0, "col": 0}],
                "intent_id": "intent-stockin-0002",
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        cell = self.store.slot_state(self.box, 0, 0)
        self.assertEqual(cell["qty"], 77)
        # 没在行里出现的字段保持原值（字段级语义）
        self.assertEqual(cell["note"], "盘过")
        self.assertEqual(cell["spec"], "0805")
        self.assertEqual(cell["voltage"], "50V")

    def test_commit_rejects_bad_slot_before_writing(self):
        response = self.write(
            "POST",
            "/api/stock-in/commit",
            {
                "rows": [
                    {"pn": "22uF", "qty": 1, "action": "pending"},
                    {"pn": "1K", "qty": 1, "action": "slot",
                     "box_uid": self.other_uid, "row": 9, "col": 9},
                ],
                "intent_id": "intent-stockin-0003",
            },
        )
        self.assertEqual(response.status_code, 422, response.text)
        self.assertNotIn("22uF", self.store.pending_parts())
        self.assertEqual(self.ops(tbl="pending"), [])


class StockLogUndoTest(WriteTestBase):
    def _change_qty(self, qty: int, intent: str) -> dict:
        base = self.base_hlc(0, 0, "qty")
        response = self.write(
            "PATCH",
            self.slot_path(0, 0),
            {"set": {"qty": qty}, "base": base, "intent_id": intent},
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_stock_log_list_and_undo_by_batch(self):
        changed = self._change_qty(80, "intent-undo-0001")
        log = self.get("/api/stock-log").json()
        self.assertEqual(log["items"][0]["batch"], changed["batch"])
        self.assertEqual(log["items"][0]["box_uid"], self.uid)
        self.assertEqual(log["items"][0]["action"], "手机编辑格位")
        self.assertTrue(log["items"][0]["can_undo"])

        undo = self.write(
            "POST",
            "/api/stock-log/undo",
            {"batch_ids": [changed["batch"]], "intent_id": "intent-undo-0002"},
        )
        self.assertEqual(undo.status_code, 200, undo.text)
        self.assertEqual(undo.json()["restored"], 1)
        self.assertEqual(undo.json()["skipped"], 0)
        self.assertEqual(self.store.slot_state(self.box, 0, 0)["qty"], 100)

        after = self.get("/api/stock-log").json()
        by_batch = {
            item["batch"]: item for item in after["items"]
            if item["batch"] == changed["batch"]
        }
        self.assertTrue(by_batch)
        self.assertTrue(by_batch[changed["batch"]]["undone"])
        self.assertFalse(by_batch[changed["batch"]]["can_undo"])

    def test_undo_by_op_ids(self):
        self._change_qty(80, "intent-undo-0003")
        log = self.get("/api/stock-log").json()
        op_id = log["items"][0]["op_id"]
        self.assertTrue(op_id)
        undo = self.write(
            "POST",
            "/api/stock-log/undo",
            {"op_ids": [op_id], "intent_id": "intent-undo-0004"},
        )
        self.assertEqual(undo.status_code, 200, undo.text)
        self.assertEqual(undo.json()["restored"], 1)
        self.assertEqual(self.store.slot_state(self.box, 0, 0)["qty"], 100)

    def test_undo_needs_exactly_one_of_op_ids_and_batch_ids(self):
        both = self.write(
            "POST",
            "/api/stock-log/undo",
            {"op_ids": ["x"], "batch_ids": ["y"], "intent_id": "intent-undo-0005"},
        )
        self.assertEqual(both.status_code, 422, both.text)
        neither = self.write(
            "POST",
            "/api/stock-log/undo",
            {"intent_id": "intent-undo-0006"},
        )
        self.assertEqual(neither.status_code, 422, neither.text)

    def test_pagination(self):
        self._change_qty(90, "intent-page-0001")
        self._change_qty(80, "intent-page-0002")
        first = self.get("/api/stock-log", params={"limit": 1}).json()
        self.assertEqual(len(first["items"]), 1)
        self.assertTrue(first["has_more"])
        second = self.get(
            "/api/stock-log", params={"limit": 1, "cursor": first["cursor"]}
        ).json()
        self.assertEqual(len(second["items"]), 1)
        self.assertNotEqual(first["items"][0]["id"], second["items"][0]["id"])


class WriteGuardTest(WriteTestBase):
    def test_missing_write_header_is_403(self):
        cases = [
            ("PATCH", self.slot_path(0, 0), {"set": {"qty": 1}}),
            ("DELETE", self.slot_path(0, 0), {}),
            ("POST", "/api/pending", {"items": [{"pn": "1K"}]}),
            ("PATCH", "/api/pending/1K", {"set": {"qty": 1}}),
            ("POST", "/api/stock-in/commit", {"rows": [{"pn": "1K"}]}),
            ("POST", "/api/stock-log/undo", {"batch_ids": ["b"]}),
        ]
        for method, path, payload in cases:
            response = self.session.request(
                method, self.base + path, json=payload, headers=self.h, timeout=8
            )
            self.assertEqual(response.status_code, 403, path)
            self.assertEqual(
                response.json()["error"]["code"], "write_header_required", path
            )

    def test_missing_token_is_401(self):
        response = self.session.patch(
            self.base + self.slot_path(0, 0),
            json={"set": {"qty": 1}},
            headers={"X-StockLoc-Write": "1"},
            timeout=8,
        )
        self.assertEqual(response.status_code, 401, response.text)
        self.assertEqual(response.json()["error"]["code"], "unauthorized")

    def test_content_type_must_be_json(self):
        response = self.session.patch(
            self.base + self.slot_path(0, 0),
            data="qty=1",
            headers={**self.wh, "Content-Type": "text/plain"},
            timeout=8,
        )
        self.assertEqual(response.status_code, 415, response.text)
        self.assertEqual(response.json()["error"]["code"], "unsupported_media")

    def test_writable_flags_report_write_capability(self):
        meta = self.get("/api/meta").json()
        self.assertTrue(meta["features"]["write"])
        self.assertTrue(meta["features"]["weld"])
        self.assertTrue(self.slot_detail(0, 0)["writable"])


class OpsReplayTest(WriteTestBase):
    def test_writes_emit_ops_and_replay_identically(self):
        before = len(self.ops())

        first = self.write(
            "PATCH",
            self.slot_path(0, 0),
            {"set": {"qty": 80}, "base": {"hlc": {"qty": None}},
             "intent_id": "intent-ops-0001"},
        )
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(
            self.write(
                "PATCH",
                self.slot_path(0, 0),
                {"set": {"note": "手机改的"}, "base": {"hlc": {"note": None}},
                 "intent_id": "intent-ops-0002"},
            ).status_code,
            200,
        )
        self.assertEqual(
            self.write(
                "PATCH",
                self.slot_path(1, 1),
                {"set": {"pn": "22R", "qty": 5, "spec": "0603"},
                 "base": {"hlc": {"pn": None, "qty": None, "spec": None}},
                 "intent_id": "intent-ops-0003"},
            ).status_code,
            200,
        )
        self.assertEqual(
            self.write(
                "POST",
                "/api/pending",
                {"items": [{"pn": "1K", "qty": 5, "spec": "0603",
                            "name": "贴片电阻"}],
                 "intent_id": "intent-ops-0004"},
            ).status_code,
            200,
        )
        self.assertEqual(
            self.write(
                "POST",
                "/api/stock-in/commit",
                {"rows": [{"pn": "4K7", "qty": 3, "spec": "0805",
                           "action": "slot", "box_uid": self.other_uid,
                           "row": 1, "col": 0}],
                 "intent_id": "intent-ops-0005"},
            ).status_code,
            200,
        )
        cleared = self.write(
            "DELETE",
            self.slot_path(0, 1),
            {"base": self.base_hlc(0, 1, "pn", "*"), "intent_id": "intent-ops-0006"},
        )
        self.assertEqual(cleared.status_code, 200, cleared.text)

        # 撤销也要靠 ops 复现：改一次数量再撤回去。
        undo_log = self.get("/api/stock-log").json()
        batch = undo_log["items"][0]["batch"]
        self.assertTrue(batch)
        self.assertEqual(
            self.write(
                "POST",
                "/api/stock-log/undo",
                {"batch_ids": [batch], "intent_id": "intent-ops-0007"},
            ).status_code,
            200,
        )

        # op 表确实新增了行（消费端就靠它同步）。
        self.assertGreater(len(self.ops()), before + 5)
        self.assertTrue(any(row["tbl"] == "pending" for row in self.ops()))
        self.assert_replay_equal()


if __name__ == "__main__":
    unittest.main()
