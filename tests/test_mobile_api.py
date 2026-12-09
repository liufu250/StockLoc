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
import hashlib
import json
import tempfile
import unittest
import warnings
from pathlib import Path

import requests
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from stockloc.mobile.api_read import ApiError, check_uid
from stockloc.mobile.app import MobileApp
from stockloc.mobile.auth import AuthStore
from stockloc.ops import OP_SCHEMA_VERSION
from stockloc.store import Store, cell_label

_app = QApplication.instance() or QApplication([])

# 一张最小的 JPEG 头，够 photo 接口判断 Content-Type 与 ETag 用
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 64 + b"\xff\xd9"
# 一份假 APK（约 50KB）：只用来测 OTA 的搬运与校验，不要求能安装
APK_BYTES = b"PK\x03\x04" + bytes(range(256)) * 200


class ApiTestBase(unittest.TestCase):
    """一个盒子 A（7×8 分两区）、一个盒子 B，几个格位 + 料号 + 待入库 + BOM。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / "stock.db")
        self.box_a = self.store.add_box(
            "贴片元件盒 · 56格", 7, 8, "工作台左侧", 2, storage_type="编带"
        )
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
        # 手机靠 server_id 认「还是不是那台电脑」；scheme/port 用来重组地址。
        self.assertRegex(data["server_id"], r"^[0-9a-f]{16}$")
        self.assertEqual(data["server_id"], self.app.server_id)
        self.assertEqual(data["server_name"], self.app.server_name)
        self.assertEqual(data["port"], self.app.port)
        self.assertEqual(data["scheme"], "http")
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
        self.assertTrue(data["features"]["write"])  # 阶段 3 起写接口已接上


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
                self.assertEqual(response.json()["scheme"], "https")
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
            "/api/stock-log",
            "/api/changes",
            "/api/ops",
            "/api/snapshot",
            "/api/app/latest",
            "/api/app/download/1",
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
        self.assertEqual(box["storage_type"], "编带")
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
        self.assertEqual(box["storage_type"], "编带")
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


class UidTest(ApiTestBase):
    """老库的 uid 是 `legacy-<id>-<sha1[:8]>`，不能只认 32 位 hex（线上「盒子不存在」的根因）。"""

    LEGACY_UID = "legacy-1-5fe53d48"

    def setUp(self):
        super().setUp()
        # 模拟从老库迁移出来的 uid：真实 data/stock.db 的 7 个盒子全是这个形状
        with self.store.conn:
            self.store.conn.execute(
                "UPDATE boxes SET uid=? WHERE id=?", (self.LEGACY_UID, self.box_b)
            )
        self.store.set_box_photo(self.box_b, str(self.photo))

    def test_check_uid_accepts_legacy_uuid_and_loose_ids(self):
        for value in (
            self.LEGACY_UID,
            "legacy-10-3bfea5b3",
            "0" * 32,
            "7d1e8c0b4a5f4e6d9a1b2c3d4e5f6a7b",
            "Box.1:2_3-4",
        ):
            self.assertEqual(check_uid(value), value)

    def test_check_uid_rejects_too_long_and_illegal_chars(self):
        for value in ("", "a" * 65, "has space", "a/b", "a\\b", "a\nb", "%00"):
            with self.assertRaises(ApiError) as ctx:
                check_uid(value)
            self.assertEqual(ctx.exception.status, 404, value)
            self.assertEqual(ctx.exception.message, "盒子不存在")

    def test_legacy_uid_works_on_every_box_endpoint(self):
        uid = self.LEGACY_UID
        detail = self.get(f"/api/boxes/{uid}")
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertEqual(detail.json()["box"]["uid"], uid)

        grid = self.get(f"/api/boxes/{uid}/grid")
        self.assertEqual(grid.status_code, 200, grid.text)
        self.assertEqual(grid.json()["box_uid"], uid)

        thumb = self.get(f"/api/boxes/{uid}/thumb.png", params={"w": "160"})
        self.assertEqual(thumb.status_code, 200, thumb.text)
        self.assertTrue(thumb.content.startswith(b"\x89PNG"))

        photo = self.get(f"/api/boxes/{uid}/photo")
        self.assertEqual(photo.status_code, 200, photo.text)
        self.assertEqual(photo.content, JPEG_BYTES)

        slot = self.get(f"/api/slots/{uid}/3/1")
        self.assertEqual(slot.status_code, 200, slot.text)
        self.assertEqual(slot.json()["box_uid"], uid)
        self.assertEqual(slot.json()["cell"]["pn"], "10K")

    def test_uid_case_fallback(self):
        # 先精确匹配，再退回大小写不敏感比较（uid 本身可能大小写敏感，入口不盲目小写）
        self.assertEqual(self.get(f"/api/boxes/{self.LEGACY_UID.upper()}").status_code, 200)
        self.assertEqual(self.get(f"/api/boxes/{self.uid_a.upper()}").status_code, 200)

    def test_unknown_and_malformed_uid_is_404(self):
        for uid in ("legacy-999-deadbeef", "a" * 65, "a%20b", "0" * 32):
            for suffix in ("", "/grid", "/thumb.png", "/photo"):
                response = self.get(f"/api/boxes/{uid}{suffix}")
                self.assertEqual(response.status_code, 404, f"{uid} {suffix}")
                self.assertEqual(response.json()["error"]["code"], "not_found")
            self.assertEqual(self.get(f"/api/slots/{uid}/0/0").status_code, 404)

    def test_every_listed_uid_is_reachable(self):
        """回归：/api/boxes 返回的每个 uid 都必须能被详情/库位图/缩略图接受。"""
        boxes = self.get("/api/boxes").json()["boxes"]
        self.assertTrue(boxes)
        for box in boxes:
            uid = box["uid"]
            self.assertEqual(self.get(f"/api/boxes/{uid}").status_code, 200, uid)
            self.assertEqual(self.get(f"/api/boxes/{uid}/grid").status_code, 200, uid)
            thumb = self.get(f"/api/boxes/{uid}/thumb.png", params={"w": "160"})
            self.assertEqual(thumb.status_code, 200, uid)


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
        self.assertTrue(data["writable"])  # 写接口已接上（契约 §6）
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
            # op 线格式版本（ops.OP_SCHEMA_VERSION）；当前为 3。
            self.assertEqual(item["v"], OP_SCHEMA_VERSION)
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
        box = next(item for item in data["boxes"] if item["uid"] == self.uid_a)
        self.assertEqual(box["storage_type"], "编带")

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


class AppDistTest(ApiTestBase):
    """OTA：发布、latest 契约、分块下载、鉴权与重建。"""

    def publish(self, code: int = 2, name: str = "1.0.1", notes: str = "修复盒子 404"):
        apk = self.root / f"stockloc-{code}-{name}.apk"
        apk.write_bytes(APK_BYTES)
        return apk, self.app.dist.publish(
            apk, version_code=code, version_name=name, notes=notes
        )

    def test_latest_without_package_is_200_with_empty_meta(self):
        response = self.get("/api/app/latest")
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertFalse(data["has_update_meta"])
        self.assertEqual(data["version_code"], 0)
        self.assertEqual(data["version_name"], "")
        self.assertEqual(data["size"], 0)
        self.assertEqual(data["sha256"], "")

    def test_publish_then_latest_contract(self):
        apk, meta = self.publish()
        self.assertTrue((self.root / "app_dist" / "app-2.apk").is_file())
        self.assertFalse((self.root / "app_dist" / "app-2.apk.tmp").exists())
        self.assertEqual(meta["download_url"], "/api/app/download/2")

        data = self.get("/api/app/latest").json()
        self.assertTrue(data["has_update_meta"])
        self.assertEqual(data["version_name"], "1.0.1")
        self.assertEqual(data["version_code"], 2)
        self.assertEqual(data["size"], len(APK_BYTES))
        self.assertEqual(data["sha256"], hashlib.sha256(APK_BYTES).hexdigest())
        self.assertEqual(data["notes"], "修复盒子 404")
        self.assertRegex(data["published_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(data["download_url"], "/api/app/download/2")

        # latest.json 也是原子写的：目录里不留下临时文件
        stored = json.loads(
            (self.root / "app_dist" / "latest.json").read_text(encoding="utf-8")
        )
        self.assertEqual(stored["version_code"], 2)
        self.assertEqual(stored["sha256"], data["sha256"])

    def test_download_bytes_and_headers(self):
        self.publish()
        response = self.get("/api/app/download/2")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            response.headers["Content-Type"],
            "application/vnd.android.package-archive",
        )
        self.assertEqual(response.headers["Content-Length"], str(len(APK_BYTES)))
        self.assertEqual(
            response.headers["Content-Disposition"],
            'attachment; filename="stockloc-2.apk"',
        )
        self.assertEqual(response.content, APK_BYTES)
        self.assertEqual(
            hashlib.sha256(response.content).hexdigest(),
            self.get("/api/app/latest").json()["sha256"],
        )

    def test_download_needs_token_and_missing_code_is_404(self):
        self.publish()
        without = self.session.get(self.base + "/api/app/download/2", timeout=8)
        self.assertEqual(without.status_code, 401)
        self.assertEqual(without.json()["error"]["code"], "unauthorized")
        without_latest = self.session.get(self.base + "/api/app/latest", timeout=8)
        self.assertEqual(without_latest.status_code, 401)

        self.assertEqual(self.get("/api/app/download/999").status_code, 404)
        # 路由只认整数 code：带路径片段/穿越的请求根本匹配不上
        for path in (
            "/api/app/download/2.apk",
            "/api/app/download/..%2f..%2flatest.json",
            "/api/app/download/2%00",
        ):
            self.assertEqual(self.get(path).status_code, 404, path)

    def test_republish_same_code_replaces_package(self):
        self.publish(code=2, name="1.0.1")
        newer = b"PK\x03\x04" + b"x" * 4096
        apk = self.root / "stockloc-2-1.0.1-hotfix.apk"
        apk.write_bytes(newer)
        self.app.dist.publish(apk, version_code=2, version_name="1.0.1-hotfix")
        data = self.get("/api/app/latest").json()
        self.assertEqual(data["size"], len(newer))
        self.assertEqual(data["sha256"], hashlib.sha256(newer).hexdigest())
        self.assertEqual(self.get("/api/app/download/2").content, newer)

    def test_ensure_rebuilds_latest_json_from_existing_apk(self):
        dist = self.app.dist
        dist.root.mkdir(parents=True, exist_ok=True)
        (dist.root / "app-7.apk").write_bytes(APK_BYTES)
        self.assertFalse(dist.meta_path.exists())
        dist.ensure()

        data = self.get("/api/app/latest").json()
        self.assertTrue(data["has_update_meta"])
        self.assertEqual(data["version_code"], 7)
        self.assertEqual(data["size"], len(APK_BYTES))
        self.assertEqual(data["sha256"], hashlib.sha256(APK_BYTES).hexdigest())

    def test_publish_rejects_bad_version_and_missing_file(self):
        with self.assertRaises(ValueError):
            self.app.dist.publish(self.root / "x.apk", version_code=0)
        with self.assertRaises(FileNotFoundError):
            self.app.dist.publish(self.root / "x.apk", version_code=3)


class AppDistStartupTest(unittest.TestCase):
    def test_start_rebuilds_missing_latest_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = Store(root / "stock.db")
            dist_dir = root / "app_dist"
            dist_dir.mkdir()
            (dist_dir / "app-9.apk").write_bytes(APK_BYTES)

            app = MobileApp(store, root=root, port=0, tls=False)
            app.start()
            try:
                meta = app.dist.latest()
                self.assertTrue(meta["has_update_meta"])
                self.assertEqual(meta["version_code"], 9)
                self.assertEqual(
                    meta["sha256"], hashlib.sha256(APK_BYTES).hexdigest()
                )
                self.assertTrue((dist_dir / "latest.json").is_file())
            finally:
                app.stop()
                store.conn.close()


class PublishPanelTest(ApiTestBase):
    """面板的「发布手机更新包…」：offscreen 下直接调按钮逻辑，不 show()、不弹框。"""

    def dialog(self):
        from stockloc.ui import mobile_dialog

        old = mobile_dialog._SERVICE
        mobile_dialog._SERVICE = self.app  # 面板复用测试里这个已启动的服务
        self.addCleanup(setattr, mobile_dialog, "_SERVICE", old)
        panel = mobile_dialog.MobileDialog(self.store)
        self.addCleanup(panel.deleteLater)
        return panel

    def test_publish_shows_current_version(self):
        panel = self.dialog()
        self.assertIn("还没有发布", panel.app_version_label.text())

        apk = self.root / "stockloc-3-1.0.2.apk"
        apk.write_bytes(APK_BYTES)
        self.assertTrue(panel.publish_apk(apk))
        self.assertIn("1.0.2", panel.app_version_label.text())
        self.assertIn("code 3", panel.app_version_label.text())
        self.assertIn("已发布", panel.app_hint.text())

        data = self.get("/api/app/latest").json()
        self.assertEqual(data["version_code"], 3)
        self.assertEqual(data["version_name"], "1.0.2")

    def test_button_opens_file_picker_and_publishes(self):
        """按钮接的就是 publish_apk：把选文件对话框换成固定返回值即可无人值守跑完。"""
        from unittest.mock import patch

        panel = self.dialog()
        apk = self.root / "stockloc-4-1.1.0.apk"
        apk.write_bytes(APK_BYTES)
        with patch(
            "stockloc.ui.mobile_dialog.QFileDialog.getOpenFileName",
            return_value=(str(apk), "Android 安装包 (*.apk)"),
        ):
            panel.publish_app_btn.click()
        self.assertIn("1.1.0", panel.app_version_label.text())
        self.assertEqual(self.get("/api/app/latest").json()["version_code"], 4)

    def test_bad_file_only_writes_status_line(self):
        panel = self.dialog()
        self.assertFalse(panel.publish_apk(self.root / "nope.apk"))
        self.assertIn("找不到文件", panel.app_hint.text())

        notes = self.root / "notes.txt"
        notes.write_text("x", encoding="utf-8")
        self.assertFalse(panel.publish_apk(notes))
        self.assertIn("只接受 .apk", panel.app_hint.text())

        # 失败只落在卡片状态行，主状态行还是服务状态
        self.assertNotIn("发布失败", panel.status.text())

    def test_unknown_version_asks_user_and_cancels_cleanly(self):
        from unittest.mock import patch

        panel = self.dialog()
        apk = self.root / "release.apk"
        apk.write_bytes(APK_BYTES)
        with patch("stockloc.ui.mobile_dialog.read_apk_version", return_value=None):
            # tests/support.py 把 QInputDialog.getText 固定成「取消」
            self.assertFalse(panel.publish_apk(apk))
        self.assertIn("需要填写 versionCode", panel.app_hint.text())
        self.assertFalse(self.get("/api/app/latest").json()["has_update_meta"])

    def test_manual_version_overrides_filename(self):
        panel = self.dialog()
        apk = self.root / "stockloc-2-1.0.1.apk"
        apk.write_bytes(APK_BYTES)
        self.assertTrue(
            panel.publish_apk(apk, version_code=5, version_name="2.0.0", notes="手填")
        )
        data = self.get("/api/app/latest").json()
        self.assertEqual((data["version_code"], data["version_name"]), (5, "2.0.0"))
        self.assertEqual(data["notes"], "手填")


if __name__ == "__main__":
    unittest.main()
