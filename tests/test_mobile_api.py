"""手机 API 契约（阶段 2）：只读接口、缩略图缓存、HLC 游标。

用真 HTTP：起一个明文 HTTP 服务，requests 逐条打接口。
字段与状态码严格照 docs/手机API契约.md §3 / §4，不在这里造新语义。
"""

from __future__ import annotations

try:  # 无头 + 禁弹窗（tests/support.py）：discover 与 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import gzip
import json
import tempfile
import unittest
import warnings
from pathlib import Path

import requests
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from stockloc.mobile.app import MobileApp
from stockloc.mobile.auth import AuthStore
from stockloc.store import Store, cell_label

_app = QApplication.instance() or QApplication([])

# 一张最小的 JPEG 头，够 photo 接口判断 Content-Type 与 ETag 用
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 64 + b"\xff\xd9"


class ApiTestBase(unittest.TestCase):
    """一个盒子 A（7×8 分两区）、一个盒子 B，几个格位 + 料号 + 待入库 + BOM。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / "stock.db")
        self.box_a = self.store.add_box("贴片元件盒 · 56格", 7, 8, "工作台左侧", 2)
        self.box_b = self.store.add_box("电阻盒 · 28格", 4, 7, "", 1)
        self.uid_a = self.store.box(self.box_a).uid
        self.uid_b = self.store.box(self.box_b).uid

        self.store.upsert_part(
            "10K", "贴片电阻", "0805", "个", "50V", "", "C25804", "", "1%", ""
        )
        self.store.upsert_part(
            "22uF", "贴片电容", "0805", "个", "25V", "", "C45783", "X5R", "10%", ""
        )
        self.store.set_slot(self.box_a, 0, 6, "10K", 100, "", "0805", "50V")
        self.store.set_slot(self.box_a, 1, 0, "22uF 0805", 10, "备用", "0805", "25V")
        self.store.set_slot(self.box_b, 3, 1, "10K", 50, "", "0805", "50V")
        # (1,2) 在 7×8 分两区的盒子里编号是 "1-7"（区-序号），用来测格位号搜索
        self.store.set_slot(self.box_a, 1, 2, "100nF", None, "", "0805", "50V")
        self.store.set_pending("22uF 0805", True, 10.0)
        self.store.add_bom_rows(
            [
                ("PCB-CTRL-V1", "10K", 4.0),
                ("PCB-CTRL-V1", "22uF 0805", 2.0),
                ("PCB-LED-V2", "10K", 1.0),
            ]
        )

        self.photo = self.root / "photo.jpg"
        self.photo.write_bytes(JPEG_BYTES)
        self.store.set_box_photo(self.box_a, str(self.photo))

        self.app = MobileApp(
            self.store,
            root=self.root,
            port=0,
            tls=False,  # 明文 HTTP：手机端的主路径
            auth=AuthStore(self.root / "mobile_tokens.json"),
        )
        self.app.start()
        self.base = f"http://127.0.0.1:{self.app.port}"
        self.session = requests.Session()
        self.session.trust_env = False
        self.token = self._pair()
        self.h = {"Authorization": f"Bearer {self.token}"}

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
        return self.session.get(
            self.base + path, headers=headers, timeout=8, **kwargs
        )

    def header_values(self, response, name: str) -> list[str]:
        raw = getattr(response.raw, "headers", None)
        if raw is not None and hasattr(raw, "getlist"):
            return raw.getlist(name)
        return [response.headers[name]] if name in response.headers else []

    def rev(self) -> str:
        return self.store.box_rev(self.uid_a)


class HealthTest(ApiTestBase):
    def test_health_without_token(self):
        response = self.session.get(self.base + "/api/health", timeout=8)
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["api"], 1)
        self.assertIsInstance(data["schema"], int)
        self.assertFalse(data["tls"])  # 明文连接就等于 False，不写死
        self.assertTrue(data["needs_pair"] is False)
        self.assertEqual(data["paired"], 1)
        # 不许泄露任何库存数据
        for key in ("pn", "box", "name", "boxes", "items", "slots"):
            self.assertNotIn(key, data)

    def test_ping_is_alias(self):
        ping = self.session.get(self.base + "/api/ping", timeout=8).json()
        health = self.session.get(self.base + "/api/health", timeout=8).json()
        self.assertEqual(set(ping), set(health))
        self.assertEqual(ping["ok"], health["ok"])

    def test_plain_http_without_cert(self):
        # tls=False 时连证书都不该生成，服务照常监听明文 HTTP
        self.assertFalse((self.root / "tls").exists())
        self.assertTrue(self.app.primary_url.startswith("http://"))
        self.assertEqual(self.app.cert_download_url(), "")
        self.assertEqual(
            self.session.get(self.base + "/api/health", timeout=8).status_code, 200
        )

    def test_meta(self):
        response = self.get("/api/meta")
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["api"], 1)
        self.assertRegex(data["cursor"], r"^\d{13}-\d{4}-[0-9a-z]+$")
        self.assertRegex(data["server"]["device_id"], r"^[0-9a-f]{12}$")
        self.assertTrue(data["server"]["db_uuid"])
        self.assertEqual(data["device"]["name"], "Pixel 8")
        self.assertEqual(data["limits"]["search_limit_max"], 200)
        self.assertIsInstance(data["features"], dict)
        self.assertFalse(data["features"]["write"])  # 阶段 2 没有写接口


class TlsHealthTest(unittest.TestCase):
    """有证书时 /api/health 要如实报 tls=true（附录 A 第 2 条）。"""

    def test_health_reports_tls_on_tls_connection(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "stock.db")
            app = MobileApp(store, root=tmp, port=0)  # 默认就是 HTTPS
            app.start()
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")  # 自签证书
                    response = requests.get(
                        f"https://127.0.0.1:{app.port}/api/health",
                        verify=False,
                        timeout=8,
                    )
                self.assertEqual(response.status_code, 200, response.text)
                self.assertTrue(response.json()["tls"])
            finally:
                app.stop()
                store.conn.close()


class AuthTest(ApiTestBase):
    def test_every_read_endpoint_needs_token(self):
        paths = [
            "/api/meta",
            "/api/inventory/search",
            "/api/boxes",
            f"/api/boxes/{self.uid_a}",
            f"/api/boxes/{self.uid_a}/grid",
            f"/api/boxes/{self.uid_a}/thumb.png",
            f"/api/boxes/{self.uid_a}/photo",
            f"/api/slots/{self.uid_a}/0/6",
            "/api/bom/rows",
            "/api/pending",
            "/api/changes",
            "/api/ops",
            "/api/snapshot",
        ]
        for path in paths:
            response = self.session.get(self.base + path, timeout=8)
            self.assertEqual(response.status_code, 401, path)
            self.assertIn("Bearer", response.headers.get("WWW-Authenticate", ""))
            self.assertEqual(response.json()["error"]["code"], "unauthorized")

    def test_cache_control_is_single_valued(self):
        response = self.get("/api/boxes")
        values = self.header_values(response, "Cache-Control")
        self.assertEqual(values, ["no-store"])

    def test_unknown_path_and_bad_method(self):
        self.assertEqual(self.get("/api/nope").status_code, 404)
        # 写方法先卡 X-StockLoc-Write（契约 §1.10），带上写头才轮到方法检查
        self.assertEqual(
            self.session.post(self.base + "/api/boxes", headers=self.h).status_code,
            403,
        )
        self.assertEqual(
            self.session.post(
                self.base + "/api/boxes",
                headers={**self.h, "X-StockLoc-Write": "1"},
            ).status_code,
            405,
        )


class SearchTest(ApiTestBase):
    def test_search_by_part_number_via_store(self):
        response = self.get("/api/inventory/search", params={"q": "10K"})
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["api"], 1)
        self.assertEqual(data["total_estimate"], 2)
        self.assertEqual(len(data["items"]), 2)
        self.assertFalse(data["has_more"])

        expected = self.store.search("10K")
        self.assertEqual(len(expected), len(data["items"]))
        for item, slot in zip(data["items"], expected):
            self.assertEqual(item["pn"], slot.pn)
            self.assertEqual(item["qty"], slot.qty)
            self.assertEqual(item["row"], slot.row)
            self.assertEqual(item["col"], slot.col)
            self.assertEqual(item["label"], slot.label)
            self.assertEqual(item["cell_number"], slot.number)
            self.assertEqual(item["box_name"], slot.box)
            self.assertEqual(item["name"], slot.name)
            self.assertEqual(item["name_text"], "电阻 › 贴片电阻")
            self.assertEqual(item["name_major"], "电阻")
            self.assertEqual(item["unit"], "个")
            self.assertEqual(item["spec"], "0805")
            self.assertEqual(item["voltage"], "50V")
            self.assertEqual(item["lcsc"], "C25804")
            self.assertRegex(item["box_uid"], r"^[0-9a-f]{32}$")

    def test_search_matches_box_note_and_category(self):
        by_box = self.get("/api/inventory/search", params={"q": "电阻盒"}).json()
        self.assertEqual({i["box_name"] for i in by_box["items"]}, {"电阻盒 · 28格"})

        by_note = self.get("/api/inventory/search", params={"q": "备用"}).json()
        self.assertEqual([i["pn"] for i in by_note["items"]], ["22uF 0805"])

        # 类别文本（"电阻 › 贴片电阻"）也参与匹配，与桌面一致
        by_category = self.get("/api/inventory/search", params={"q": "电阻"}).json()
        self.assertIn("10K", {i["pn"] for i in by_category["items"]})

        # 空 q = 全部格位
        everything = self.get("/api/inventory/search", params={"q": ""}).json()
        self.assertEqual(everything["total_estimate"], 4)

    def test_search_by_cell_label_across_boxes(self):
        label = cell_label(1, 2, 8, 2)
        self.assertEqual(label, "1-7")
        data = self.get("/api/inventory/search", params={"q": label}).json()
        self.assertEqual(len(data["items"]), 1)
        self.assertEqual(data["items"][0]["label"], "1-7")
        self.assertEqual(data["items"][0]["box_uid"], self.uid_a)
        self.assertEqual(data["items"][0]["pn"], "100nF")

        # 空格位的编号不会被搜到（只返回有料的格）
        empty = cell_label(6, 7, 8, 2)
        self.assertEqual(
            self.get("/api/inventory/search", params={"q": empty}).json()["items"],
            [],
        )

    def test_search_pagination_covers_everything_once(self):
        seen = []
        cursor = ""
        for _ in range(10):
            params = {"q": "", "limit": 2}
            if cursor:
                params["cursor"] = cursor
            data = self.get("/api/inventory/search", params=params).json()
            self.assertLessEqual(len(data["items"]), 2)
            seen.extend(data["items"])
            cursor = data["cursor"]
            if not data["has_more"]:
                break
        self.assertEqual(len(seen), 4)
        keys = {(i["box_uid"], i["row"], i["col"]) for i in seen}
        self.assertEqual(len(keys), 4)

    def test_bad_cursor_is_400(self):
        response = self.get("/api/inventory/search", params={"cursor": "zzz"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "bad_request")


class BoxesTest(ApiTestBase):
    def test_boxes_list(self):
        data = self.get("/api/boxes").json()
        self.assertEqual(len(data["boxes"]), 2)
        names = [box["name"] for box in data["boxes"]]
        self.assertEqual(names, sorted(names, key=str.lower))
        box = next(b for b in data["boxes"] if b["uid"] == self.uid_a)
        self.assertEqual(box["rows"], 7)
        self.assertEqual(box["cols"], 8)
        self.assertEqual(box["blocks"], 2)
        self.assertEqual(box["block_width"], 4)
        self.assertEqual(box["filled"], 3)
        self.assertEqual(box["empty"], 53)
        self.assertEqual(box["filled"] + box["empty"], box["cells"])
        self.assertTrue(box["has_photo"])
        self.assertTrue(box["box_rev"])
        self.assertEqual(box["thumb_url"], f"/api/boxes/{self.uid_a}/thumb.png")

        other = next(b for b in data["boxes"] if b["uid"] == self.uid_b)
        self.assertFalse(other["has_photo"])
        self.assertIsNone(other["photo_url"])

    def test_box_detail(self):
        data = self.get(f"/api/boxes/{self.uid_a}").json()
        box = data["box"]
        self.assertEqual(box["uid"], self.uid_a)
        self.assertEqual(len(box["rect"]), 4)
        self.assertEqual(box["rect"], [0.0, 0.0, 1.0, 1.0])
        self.assertIsNone(box["quad"])
        self.assertEqual(box["photo_url"], f"/api/boxes/{self.uid_a}/photo")
        self.assertTrue(box["photo_etag"].startswith('"'))
        self.assertEqual(box["cells"], 7 * 8)  # cells 是格数，不是格位数据
        self.assertNotIn("grid", box)

    def test_unknown_box_is_404(self):
        self.assertEqual(self.get("/api/boxes/" + "0" * 32).status_code, 404)
        self.assertEqual(self.get("/api/boxes/not-a-uid").status_code, 404)

    def test_grid_has_every_cell(self):
        data = self.get(f"/api/boxes/{self.uid_a}/grid").json()
        self.assertEqual(len(data["cells"]), 7 * 8)
        self.assertEqual(data["box_uid"], self.uid_a)
        self.assertEqual(data["box_rev"], self.rev())

        filled = {(c["row"], c["col"]): c for c in data["cells"] if c["has"]}
        self.assertEqual(set(filled), {(0, 6), (1, 0), (1, 2)})
        self.assertEqual(filled[(0, 6)]["pn"], "10K")
        self.assertEqual(filled[(0, 6)]["qty"], 100)
        self.assertEqual(filled[(0, 6)]["unit"], "个")
        self.assertEqual(filled[(0, 6)]["label"], cell_label(0, 6, 8, 2))
        self.assertEqual(filled[(0, 6)]["cell_number"], 7)
        self.assertEqual(filled[(1, 0)]["note"], "备用")
        self.assertEqual(filled[(1, 2)]["label"], "1-7")
        self.assertIsNone(filled[(1, 2)]["qty"])  # 数量未知是 null，不是 0

        empty = next(c for c in data["cells"] if not c["has"])
        self.assertEqual(empty["pn"], "")
        self.assertIsNone(empty["qty"])

        only_filled = self.get(
            f"/api/boxes/{self.uid_a}/grid", params={"filled": "1"}
        ).json()
        self.assertEqual(len(only_filled["cells"]), 3)

    def test_grid_labels_match_cell_label(self):
        data = self.get(f"/api/boxes/{self.uid_b}/grid").json()
        for cell in data["cells"]:
            self.assertEqual(
                cell["label"], cell_label(cell["row"], cell["col"], 7, 1)
            )
            self.assertEqual(cell["cell_number"], cell["row"] * 7 + cell["col"] + 1)


class ThumbTest(ApiTestBase):
    def test_thumb_png_and_cache_headers(self):
        rev = self.rev()
        url = f"/api/boxes/{self.uid_a}/thumb.png"
        first = self.get(url, params={"w": "200", "cells": "0,6", "v": rev})
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.headers["Content-Type"], "image/png")
        self.assertTrue(first.content.startswith(b"\x89PNG"))
        image = QImage.fromData(first.content)
        self.assertFalse(image.isNull())
        self.assertLessEqual(image.width(), 200)

        self.assertEqual(
            self.header_values(first, "Cache-Control"),
            ["private, max-age=31536000, immutable"],
        )
        etag = first.headers["ETag"]
        self.assertIn(rev, etag)

        again = self.get(url, params={"w": "200", "cells": "0,6", "v": rev})
        self.assertEqual(again.content, first.content)  # 同参数 → 同字节
        self.assertEqual(again.headers["ETag"], etag)

        without_v = self.get(url, params={"w": "200", "cells": "0,6"})
        self.assertEqual(self.header_values(without_v, "Cache-Control"), ["no-cache"])

    def test_thumb_follows_box_rev(self):
        url = f"/api/boxes/{self.uid_a}/thumb.png"
        old_rev = self.rev()
        before = self.get(url, params={"w": "240", "v": old_rev})
        self.assertEqual(before.status_code, 200)

        # 改一格：box_rev 变、ETag 变、带旧 v 的 URL 变成 no-cache
        self.store.set_slot(self.box_a, 2, 2, "1K", 3, "", "0603", "")
        new_rev = self.rev()
        self.assertGreater(new_rev, old_rev)
        self.assertNotEqual(new_rev, old_rev)

        after = self.get(url, params={"w": "240", "v": new_rev})
        self.assertEqual(after.status_code, 200)
        self.assertNotEqual(after.headers["ETag"], before.headers["ETag"])
        self.assertIn(new_rev, after.headers["ETag"])
        self.assertEqual(
            self.header_values(after, "Cache-Control"),
            ["private, max-age=31536000, immutable"],
        )

        stale = self.get(url, params={"w": "240", "v": old_rev})
        self.assertEqual(self.header_values(stale, "Cache-Control"), ["no-cache"])
        # 高亮变了 → 字节也得变（缓存键含 marks，不含旧字节）
        marked = self.get(url, params={"w": "240", "cells": "2,2", "v": new_rev})
        self.assertNotEqual(marked.content, after.content)

    def test_thumb_missing_box_and_bad_params(self):
        self.assertEqual(
            self.get("/api/boxes/" + "0" * 32 + "/thumb.png").status_code, 404
        )
        bad = self.get(f"/api/boxes/{self.uid_a}/thumb.png", params={"cells": "x"})
        self.assertEqual(bad.status_code, 422)
        self.assertEqual(bad.json()["error"]["code"], "validation")
        bad_w = self.get(f"/api/boxes/{self.uid_a}/thumb.png", params={"w": "abc"})
        self.assertEqual(bad_w.status_code, 400)


class PhotoTest(ApiTestBase):
    def test_photo_bytes_etag_and_304(self):
        url = f"/api/boxes/{self.uid_a}/photo"
        response = self.get(url)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["Content-Type"], "image/jpeg")
        self.assertEqual(response.content, JPEG_BYTES)
        self.assertEqual(
            self.header_values(response, "Cache-Control"),
            ["private, max-age=86400"],
        )

        etag = response.headers["ETag"]
        box = self.get(f"/api/boxes/{self.uid_a}").json()["box"]
        self.assertEqual(box["photo_etag"], etag)

        cached = self.get(url, headers={**self.h, "If-None-Match": etag})
        self.assertEqual(cached.status_code, 304)
        self.assertEqual(cached.content, b"")

    def test_photo_missing_is_404(self):
        response = self.get(f"/api/boxes/{self.uid_b}/photo")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "not_found")


class SlotTest(ApiTestBase):
    def test_slot_detail(self):
        # 新建整行记的是 field="*" 的 create op；再改一次数量才会有逐字段 HLC
        self.store.set_slot(self.box_a, 0, 6, "10K", 90, "", "0805", "50V")
        data = self.get(f"/api/slots/{self.uid_a}/0/6").json()
        self.assertEqual(data["box_uid"], self.uid_a)
        self.assertEqual(data["label"], cell_label(0, 6, 8, 2))
        self.assertEqual(data["cell_number"], 7)
        self.assertFalse(data["writable"])  # 阶段 2 只读
        self.assertEqual(
            data["cell"],
            {"pn": "10K", "qty": 90, "note": "", "spec": "0805", "voltage": "50V"},
        )
        part = data["part"]
        self.assertEqual(part["pn"], "10K")
        self.assertEqual(part["name_text"], "电阻 › 贴片电阻")
        self.assertEqual(part["lcsc"], "C25804")
        self.assertEqual(part["tolerance"], "1%")

        # 同料号的其它位置（最多 20 条，且不含自己）
        self.assertEqual(len(data["same_pn"]), 1)
        self.assertEqual(data["same_pn"][0]["box_uid"], self.uid_b)
        self.assertEqual(data["same_pn"][0]["qty"], 50)
        self.assertNotIn("same_pn_truncated", data)

        # 逐字段前置条件：5 个字段 + 整行墓碑
        hlc = data["base"]["hlc"]
        self.assertEqual(set(hlc), {"pn", "qty", "note", "spec", "voltage", "*"})
        self.assertRegex(hlc["qty"], r"^\d{13}-\d{4}-[0-9a-z]+$")
        self.assertRegex(hlc["*"], r"^\d{13}-\d{4}-[0-9a-z]+$")
        # 只改过数量：其它字段从没单独写过 → null（不是 ""）
        self.assertIsNone(hlc["pn"])
        self.assertIsNone(hlc["note"])

        # 待入库候选整份下发
        self.assertEqual([row["pn"] for row in data["pending"]], ["22uF 0805"])
        self.assertEqual(data["pending"][0]["base_pn"], "22uF")
        self.assertEqual(data["pending"][0]["spec"], "0805")

    def test_empty_slot(self):
        data = self.get(f"/api/slots/{self.uid_a}/6/7").json()
        self.assertIsNone(data["cell"])
        self.assertIsNone(data["part"])
        self.assertEqual(data["same_pn"], [])
        self.assertIsNone(data["base"]["hlc"]["pn"])

    def test_slot_out_of_range_is_422_and_missing_box_404(self):
        bad = self.get(f"/api/slots/{self.uid_a}/99/0")
        self.assertEqual(bad.status_code, 422)
        self.assertEqual(bad.json()["error"]["code"], "validation")

        missing = self.get("/api/slots/" + "0" * 32 + "/0/0")
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.json()["error"]["code"], "not_found")


class BomPendingTest(ApiTestBase):
    def test_pending(self):
        data = self.get("/api/pending").json()
        self.assertEqual(data["total"], len(self.store.pending_parts()))
        self.assertEqual(len(data["items"]), 1)
        item = data["items"][0]
        self.assertEqual(item["pn"], "22uF 0805")
        self.assertEqual(item["base_pn"], "22uF")
        self.assertEqual(item["spec"], "0805")
        self.assertEqual(item["qty"], 10)
        self.assertEqual(item["name"], "贴片电容")
        self.assertEqual(item["name_major"], "电容")
        self.assertEqual(item["dielectric"], "X5R")
        self.assertEqual(item["tolerance"], "10%")
        self.assertEqual(item["lcsc"], "C45783")

    def test_bom_rows(self):
        data = self.get("/api/bom/rows").json()
        self.assertEqual(data["count"], {"rows": 3, "parents": 2})
        self.assertEqual(data["parents"], ["PCB-CTRL-V1", "PCB-LED-V2"])
        self.assertEqual(len(data["rows"]), 3)

        one = self.get("/api/bom/rows", params={"parent": "PCB-CTRL-V1"}).json()
        self.assertEqual([r["parent"] for r in one["rows"]], ["PCB-CTRL-V1"] * 2)
        self.assertEqual({r["child"] for r in one["rows"]}, {"10K", "22uF 0805"})
        self.assertEqual(one["count"]["rows"], 2)

        paged = self.get("/api/bom/rows", params={"limit": 2}).json()
        self.assertTrue(paged["has_more"])
        rest = self.get(
            "/api/bom/rows", params={"limit": 2, "cursor": paged["cursor"]}
        ).json()
        self.assertFalse(rest["has_more"])
        self.assertEqual(len(paged["rows"]) + len(rest["rows"]), 3)


class ChangesTest(ApiTestBase):
    def test_changes_follow_hlc_cursor(self):
        watermark = self.get("/api/meta").json()["cursor"]

        # 没有变更：各数组为空，游标就是当前水位
        quiet = self.get("/api/changes", params={"since": watermark}).json()
        self.assertEqual(quiet["cursor"], watermark)
        self.assertFalse(quiet["has_more"])
        self.assertFalse(quiet["reset_required"])
        for name in ("boxes", "cells", "parts", "pending", "bom"):
            self.assertEqual(quiet[name], [], name)

        # 新增一格 → 只返回这一格的键
        self.store.set_slot(self.box_b, 0, 0, "100R", 5, "", "0603", "")
        changed = self.get("/api/changes", params={"since": watermark}).json()
        self.assertGreater(changed["cursor"], watermark)
        self.assertEqual(len(changed["cells"]), 1)
        cell = changed["cells"][0]
        self.assertEqual((cell["box_uid"], cell["row"], cell["col"]), (self.uid_b, 0, 0))
        self.assertFalse(cell["deleted"])
        self.assertEqual(cell["cell"]["pn"], "100R")
        self.assertEqual(cell["cell"]["qty"], 5)
        self.assertEqual(changed["counts"]["cells"], 1)

        # 用返回的游标再问一次 → 空
        again = self.get("/api/changes", params={"since": changed["cursor"]}).json()
        self.assertEqual(again["cells"], [])
        self.assertFalse(again["has_more"])

    def test_changes_reports_deletions(self):
        watermark = self.get("/api/meta").json()["cursor"]
        self.store.clear_slot(self.box_a, 0, 6)
        data = self.get("/api/changes", params={"since": watermark}).json()
        entry = next(
            c for c in data["cells"] if (c["row"], c["col"]) == (0, 6)
        )
        self.assertTrue(entry["deleted"])
        self.assertNotIn("cell", entry)

    def test_deleted_box_reports_its_cells(self):
        watermark = self.get("/api/meta").json()["cursor"]
        self.store.delete_box(self.box_a)
        data = self.get("/api/changes", params={"since": watermark}).json()

        box = next(b for b in data["boxes"] if b["uid"] == self.uid_a)
        self.assertTrue(box["deleted"])
        self.assertEqual(set(box), {"uid", "deleted"})

        deleted = {
            (c["row"], c["col"])
            for c in data["cells"]
            if c["box_uid"] == self.uid_a and c["deleted"]
        }
        self.assertIn((0, 6), deleted)
        self.assertIn((1, 0), deleted)

    def test_cursor_ahead_is_409(self):
        response = self.get("/api/changes", params={"since": "9999999999999-0000-ffffffffffff"})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "cursor_ahead")

    def test_ops_are_hlc_ordered(self):
        watermark = self.get("/api/meta").json()["cursor"]
        self.store.set_slot(self.box_b, 1, 1, "1K", 7, "", "0603", "")
        data = self.get("/api/ops", params={"since": watermark}).json()
        self.assertFalse(data["has_more"])
        self.assertGreater(data["cursor"], watermark)
        self.assertTrue(data["ops"])
        hlcs = [item["hlc"] for item in data["ops"]]
        self.assertEqual(hlcs, sorted(hlcs))
        for item in data["ops"]:
            self.assertEqual(
                item["op_id"], f"{item['dev']}-{item['seq']:08d}"
            )
            self.assertEqual(item["v"], 1)
            self.assertEqual(item["tbl"], "slots")
            self.assertEqual(item["key"], {"box": self.uid_b, "row": 1, "col": 1})
            # 新建整行是 field="" 的 create op；改字段才是 set + 字段名
            self.assertIn(item["kind"], {"create", "set"})
            self.assertIn(
                item["field"], {"", "pn", "qty", "note", "spec", "voltage"}
            )

    def test_ops_limit_and_cursor(self):
        watermark = self.get("/api/meta").json()["cursor"]
        # 先建格（整行 create），再改两个字段 → 至少有 2 条 op 可翻页
        self.store.set_slot(self.box_b, 2, 2, "4K7", 9, "新", "0603", "")
        self.store.set_slot(self.box_b, 2, 2, "4K7", 11, "改", "0603", "")
        page = self.get("/api/ops", params={"since": watermark, "limit": 1}).json()
        self.assertTrue(page["has_more"])
        self.assertEqual(len(page["ops"]), 1)
        rest = self.get("/api/ops", params={"since": page["cursor"], "limit": 50}).json()
        self.assertFalse(rest["has_more"])
        self.assertGreater(len(rest["ops"]), 0)
        self.assertNotEqual(page["ops"][0]["op_id"], rest["ops"][0]["op_id"])
        hlcs = [page["ops"][0]["hlc"]] + [item["hlc"] for item in rest["ops"]]
        self.assertEqual(hlcs, sorted(hlcs))


class SnapshotTest(ApiTestBase):
    def test_snapshot_counts_and_cells(self):
        response = self.get("/api/snapshot")
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["api"], 1)
        self.assertEqual(data["device"], self.store.db_info()["device"])
        self.assertEqual(data["cursor"], self.get("/api/meta").json()["cursor"])
        self.assertEqual(data["counts"]["boxes"], 2)
        self.assertEqual(data["counts"]["cells"], 4)  # 只给有料的格位
        self.assertEqual(data["counts"]["parts"], 2)
        self.assertEqual(data["counts"]["pending"], 1)
        self.assertEqual(data["counts"]["bom"], 3)
        self.assertEqual(len(data["cells"]), 4)
        for cell in data["cells"]:
            self.assertFalse(cell["deleted"])
            self.assertTrue(cell["cell"]["pn"])
        self.assertTrue(data["bytes_hint"] > 0)
        for box in data["boxes"]:
            self.assertFalse(box["deleted"])

    def test_snapshot_gzip(self):
        response = self.get(
            "/api/snapshot",
            headers={**self.h, "Accept-Encoding": "gzip"},
            stream=True,
        )
        self.assertEqual(response.headers.get("Content-Encoding"), "gzip")
        raw = response.raw.read(decode_content=False)
        payload = json.loads(gzip.decompress(raw))
        self.assertEqual(payload["counts"]["cells"], 4)

    def test_snapshot_and_changes_agree(self):
        """快照里的格位 == 逐个 changes 追出来的格位（客户端就是这么落地库的）。"""
        snapshot = self.get("/api/snapshot").json()
        from_snapshot = {
            (c["box_uid"], c["row"], c["col"]): (c["cell"]["pn"], c["cell"]["qty"])
            for c in snapshot["cells"]
        }
        from_changes = {}
        data = self.get("/api/changes", params={"since": ""}).json()
        for cell in data["cells"]:
            if cell["deleted"]:
                from_changes.pop((cell["box_uid"], cell["row"], cell["col"]), None)
            else:
                from_changes[(cell["box_uid"], cell["row"], cell["col"])] = (
                    cell["cell"]["pn"],
                    cell["cell"]["qty"],
                )
        self.assertEqual(from_snapshot, from_changes)


if __name__ == "__main__":
    unittest.main()
