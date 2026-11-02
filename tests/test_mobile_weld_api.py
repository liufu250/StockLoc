"""焊接导出文件接口（契约 §3.12 / §3.13）：列表、下载、Range、路径安全。

用真 HTTP 起明文服务，requests 逐条打；目录就是 MobileApp.root/exports，
与桌面 OnlinePage.export_dir 同一处。
"""

from __future__ import annotations

try:  # 无头 + 禁弹窗（tests/support.py）：discover 与 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import hashlib
import os
import tempfile
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path

import requests
from PySide6.QtWidgets import QApplication

from stockloc.mobile.api_read import ApiError
from stockloc.mobile.api_weld import export_path, parse_range
from stockloc.mobile.app import MobileApp
from stockloc.mobile.auth import AuthStore
from stockloc.store import Store

_app = QApplication.instance() or QApplication([])

# 一份小 HTML：测下载字节与 Range 足够，不需要真的 19MB
HTML = b"<!doctype html><title>Interactive BOM</title>\n" + b"x" * 4096


class WeldExportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / "stock.db")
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

    def write(self, name: str, data: bytes = HTML, mtime: float | None = None) -> Path:
        directory = self.root / "exports"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / name
        path.write_bytes(data)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def names(self) -> list[str]:
        response = self.get("/api/weld/exports")
        self.assertEqual(response.status_code, 200, response.text)
        return [item["name"] for item in response.json()["items"]]

    # ---------------- 列表 ----------------
    def test_list_without_directory_is_empty(self):
        # setUp 没建 exports/：目录不存在是空列表，不是错误
        self.assertFalse((self.root / "exports").exists())
        response = self.get("/api/weld/exports")
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["items"], [])
        self.assertEqual(data["count"], 0)
        self.assertEqual(data["exports"], [])

    def test_list_empty_directory(self):
        (self.root / "exports").mkdir()
        response = self.get("/api/weld/exports")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["items"], [])
        self.assertEqual(response.json()["count"], 0)

    def test_list_fields(self):
        mtime = datetime(2026, 10, 30, 10, 2, 20, tzinfo=timezone.utc).timestamp()
        self.write("InteractiveBOM_PCB1_2026-10-30.html", mtime=mtime)
        data = self.get("/api/weld/exports").json()
        self.assertEqual(data["count"], 1)
        item = data["items"][0]
        self.assertEqual(
            set(item), {"name", "size", "mtime", "board", "url"}
        )
        self.assertEqual(item["name"], "InteractiveBOM_PCB1_2026-10-30.html")
        self.assertEqual(item["size"], len(HTML))
        self.assertEqual(item["mtime"], "2026-10-30T10:02:20Z")
        self.assertEqual(item["board"], "PCB1")
        self.assertEqual(
            item["url"],
            "/api/weld/exports/InteractiveBOM_PCB1_2026-10-30.html",
        )
        # 1.1.2 客户端读的旧键：内容是同一批，name/size 齐全
        self.assertEqual(data["exports"][0]["name"], item["name"])
        self.assertEqual(data["exports"][0]["size"], item["size"])

    def test_list_only_html_files(self):
        self.write("InteractiveBOM_PCB1_2026-10-30.html")
        self.write("notes.txt")
        self.write("schematic.htm")  # 只认 .html，.htm 不算
        (self.root / "exports" / "folder.html").mkdir()  # 同名目录不算文件
        self.assertEqual(
            self.names(), ["InteractiveBOM_PCB1_2026-10-30.html"]
        )

    def test_list_sorted_by_mtime_desc(self):
        self.write(
            "InteractiveBOM_OLD_2026-10-01.html",
            mtime=datetime(2026, 10, 1, tzinfo=timezone.utc).timestamp(),
        )
        self.write(
            "InteractiveBOM_NEW_2026-10-30.html",
            mtime=datetime(2026, 10, 30, tzinfo=timezone.utc).timestamp(),
        )
        self.write(
            "InteractiveBOM_MID_2026-10-15.html",
            mtime=datetime(2026, 10, 15, tzinfo=timezone.utc).timestamp(),
        )
        self.assertEqual(
            self.names(),
            [
                "InteractiveBOM_NEW_2026-10-30.html",
                "InteractiveBOM_MID_2026-10-15.html",
                "InteractiveBOM_OLD_2026-10-01.html",
            ],
        )

    def test_board_name_parsing(self):
        self.write("InteractiveBOM_PCB6_3_2026-10-28.html")
        self.write("InteractiveBOM_PCB1.html")  # 没有日期：解析不出
        self.write("random.html")
        boards = {
            item["name"]: item["board"]
            for item in self.get("/api/weld/exports").json()["items"]
        }
        self.assertEqual(boards["InteractiveBOM_PCB6_3_2026-10-28.html"], "PCB6_3")
        self.assertEqual(boards["InteractiveBOM_PCB1.html"], "")
        self.assertEqual(boards["random.html"], "")

    # ---------------- 下载 ----------------
    def test_download_matches_source_bytes(self):
        path = self.write("InteractiveBOM_PCB1_2026-10-30.html")
        response = self.get("/api/weld/exports/InteractiveBOM_PCB1_2026-10-30.html")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.content, path.read_bytes())
        self.assertEqual(
            hashlib.sha256(response.content).hexdigest(),
            hashlib.sha256(path.read_bytes()).hexdigest(),
        )
        self.assertTrue(
            response.headers["Content-Type"].startswith("text/html")
        )
        self.assertIn("charset=utf-8", response.headers["Content-Type"])
        self.assertEqual(response.headers["Content-Length"], str(len(HTML)))
        self.assertIn(
            'attachment; filename="InteractiveBOM_PCB1_2026-10-30.html"',
            response.headers["Content-Disposition"],
        )
        self.assertEqual(response.headers["Accept-Ranges"], "bytes")

    def test_uppercase_html_suffix_can_be_downloaded(self):
        # 列表按大小写不敏感认后缀，下载就得认同一份，不然列表里有、点了 404
        path = self.write("InteractiveBOM_PCB1_2026-10-30.HTML")
        self.assertIn("InteractiveBOM_PCB1_2026-10-30.HTML", self.names())
        response = self.get("/api/weld/exports/" + path.name)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.content, HTML)

    def test_download_missing_file_is_404(self):
        response = self.get("/api/weld/exports/InteractiveBOM_NOPE_2026-10-30.html")
        self.assertEqual(response.status_code, 404, response.text)

    def test_download_illegal_names_are_404(self):
        self.write("InteractiveBOM_PCB1_2026-10-30.html")
        for name in (
            "..",  # 只有 ..：正则不匹配
            "%2e%2e%2fstock.db",  # 解码后是 ../stock.db
            "%2e%2e%5cstock.db",  # 解码后是 ..\stock.db
            "a%2Fb.html",  # 解码后是 a/b.html
            "noext",  # 没有扩展名
            "notes.txt",  # 不是 .html
            "InteractiveBOM_PCB1_2026-10-30.html.html/..",  # 多段路径
        ):
            response = self.get(f"/api/weld/exports/{name}")
            self.assertEqual(
                response.status_code, 404, f"{name} 应回 404，实际 {response.status_code}"
            )
            # 不能把库文件漏出去
            self.assertNotIn(b"SQLite format", response.content)

        # 未编码的 a/b.html 与 ../ 由路由/分发层挡掉
        for path in (
            "/api/weld/exports/a/b.html",
            "/api/weld/exports/../stock.db",
        ):
            self.assertEqual(
                self.get(path).status_code, 404, path
            )

    def test_no_token_is_401(self):
        self.write("InteractiveBOM_PCB1_2026-10-30.html")
        for path in (
            "/api/weld/exports",
            "/api/weld/exports/InteractiveBOM_PCB1_2026-10-30.html",
        ):
            response = self.session.get(self.base + path, timeout=8)
            self.assertEqual(response.status_code, 401, response.text)
            self.assertEqual(response.json()["error"]["code"], "unauthorized")

    # ---------------- Range ----------------
    def test_range_first_1024_bytes(self):
        self.write("InteractiveBOM_PCB1_2026-10-30.html")
        response = self.get(
            "/api/weld/exports/InteractiveBOM_PCB1_2026-10-30.html",
            headers={"Range": "bytes=0-1023"},
        )
        self.assertEqual(response.status_code, 206, response.text)
        self.assertEqual(response.content, HTML[:1024])
        self.assertEqual(len(response.content), 1024)
        self.assertEqual(
            response.headers["Content-Range"], f"bytes 0-1023/{len(HTML)}"
        )
        self.assertEqual(response.headers["Content-Length"], "1024")
        self.assertEqual(response.headers["Accept-Ranges"], "bytes")

    def test_range_open_ended_and_suffix(self):
        self.write("InteractiveBOM_PCB1_2026-10-30.html")
        url = "/api/weld/exports/InteractiveBOM_PCB1_2026-10-30.html"
        tail = self.get(url, headers={"Range": "bytes=100-"})
        self.assertEqual(tail.status_code, 206, tail.text)
        self.assertEqual(tail.content, HTML[100:])
        self.assertEqual(
            tail.headers["Content-Range"], f"bytes 100-{len(HTML) - 1}/{len(HTML)}"
        )

        last = self.get(url, headers={"Range": "bytes=-10"})
        self.assertEqual(last.status_code, 206, last.text)
        self.assertEqual(last.content, HTML[-10:])

    def test_range_out_of_bounds_is_416(self):
        self.write("InteractiveBOM_PCB1_2026-10-30.html")
        url = "/api/weld/exports/InteractiveBOM_PCB1_2026-10-30.html"
        for value in (f"bytes={len(HTML)}-", "bytes=999999-", "bytes=100-10"):
            response = self.get(url, headers={"Range": value})
            self.assertEqual(response.status_code, 416, f"{value} → {response.status_code}")
            self.assertEqual(
                response.headers["Content-Range"], f"bytes */{len(HTML)}"
            )
            self.assertEqual(response.content, b"")

    def test_range_header_that_cannot_be_parsed_is_ignored(self):
        self.write("InteractiveBOM_PCB1_2026-10-30.html")
        url = "/api/weld/exports/InteractiveBOM_PCB1_2026-10-30.html"
        for value in ("items=0-1", "bytes=abc", "bytes=0-1,5-6"):
            response = self.get(url, headers={"Range": value})
            self.assertEqual(response.status_code, 200, f"{value} → {response.status_code}")
            self.assertEqual(response.content, HTML)

    def test_multi_hundred_kb_file_streams_fully(self):
        # 超过 256KB 的分块大小，确认流式循环不会截断
        big = b"<html>" + bytes(range(256)) * 2000 + b"</html>"
        self.write("InteractiveBOM_BIG_2026-10-30.html", data=big)
        response = self.get("/api/weld/exports/InteractiveBOM_BIG_2026-10-30.html")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.content, big)
        self.assertEqual(len(response.content), len(big))


class PathSafetyUnitTest(unittest.TestCase):
    """直接打 export_path：绕过 HTTP 分发层，确认穿越在这里也被挡住。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "exports").mkdir()
        self.backend = types.SimpleNamespace(root=self.root)

    def test_rejects_traversal_and_wrong_names(self):
        (self.root / "stock.db").write_bytes(b"SQLite format 3\x00")
        for name in (
            "../stock.db",
            "..\\stock.db",
            "a/b.html",
            "noext",
            "",
            "x.html\x00",
        ):
            with self.assertRaises(ApiError) as ctx:
                export_path(self.backend, name)
            self.assertEqual(ctx.exception.status, 404, name)

    def test_accepts_plain_name(self):
        path = self.root / "exports" / "InteractiveBOM_PCB1_2026-10-30.html"
        path.write_bytes(HTML)
        self.assertEqual(
            export_path(self.backend, path.name).resolve(), path.resolve()
        )


class RangeParseUnitTest(unittest.TestCase):
    def test_valid_ranges(self):
        self.assertEqual(parse_range("bytes=0-1023", 5000), (0, 1023))
        self.assertEqual(parse_range("bytes=100-", 5000), (100, 4999))
        self.assertEqual(parse_range("bytes=-10", 5000), (4990, 4999))
        # 结束位置超出文件末尾：夹到最后一个字节（RFC 7233）
        self.assertEqual(parse_range("bytes=4990-9999", 5000), (4990, 4999))
        self.assertEqual(parse_range("bytes=0-", 5000), (0, 4999))
        self.assertIsNone(parse_range("", 5000))
        self.assertIsNone(parse_range("items=0-1", 5000))

    def test_unsatisfiable_is_416(self):
        from stockloc.mobile.api_weld import RangeNotSatisfiable

        for value in ("bytes=5000-", "bytes=10-5", "bytes=-0"):
            with self.assertRaises(RangeNotSatisfiable, msg=value):
                parse_range(value, 5000)


if __name__ == "__main__":
    unittest.main()
