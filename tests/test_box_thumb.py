try:  # 无头 + 禁弹窗（tests/support.py）：discover 与 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from PySide6.QtWidgets import QApplication

from stockloc.box_thumb import parse_thumb_query, render_box_thumb, thumb_png
from stockloc.store import Store

_app = QApplication.instance() or QApplication([])


class QueryTest(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(
            parse_thumb_query("box=3&cells=1,2;0,4"), (3, ((1, 2), (0, 4)))
        )

    def test_ignore_bad_cells(self):
        self.assertEqual(parse_thumb_query("box=2&cells=a,b;3,4;;5"), (2, ((3, 4),)))

    def test_invalid(self):
        self.assertIsNone(parse_thumb_query("cells=1,2"))
        self.assertIsNone(parse_thumb_query("box=abc"))
        self.assertIsNone(parse_thumb_query(""))


class ThumbTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "stock.db")
        self.box_id = self.store.add_box("0402电容", 7, 8, "", 2)

    def tearDown(self):
        self.store.conn.close()
        self.tmp.cleanup()

    def test_render_grid_thumb(self):
        box = self.store.box(self.box_id)
        image = render_box_thumb(box, [(2, 3)])
        self.assertFalse(image.isNull())
        self.assertLessEqual(image.width(), 320)
        self.assertLessEqual(image.height(), 240)

    def test_thumb_png_bytes(self):
        data = thumb_png(self.store, self.box_id, ((2, 3),))
        self.assertIsNotNone(data)
        self.assertTrue(data.startswith(b"\x89PNG"))
        self.assertIs(thumb_png(self.store, self.box_id, ((2, 3),)), data)

    def test_unknown_box(self):
        self.assertIsNone(thumb_png(self.store, 999, ((0, 0),)))

    def test_out_of_range_cells_ignored(self):
        data = thumb_png(self.store, self.box_id, ((99, 99),))
        self.assertTrue(data.startswith(b"\x89PNG"))


class PageHandlerTest(unittest.TestCase):
    """内嵌页用的 _PageHandler：静态文件和 /stockloc/thumb 都要通。"""

    def setUp(self):
        import http.server
        from functools import partial

        from stockloc.box_thumb import ThumbService
        from stockloc.ui.weld_page import _PageHandler

        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.store = Store(base / "stock.db")
        self.box_id = self.store.add_box("A 盒", 2, 2, "", 1)
        (base / "page.html").write_text("<html>hi</html>", encoding="utf-8")
        self.service = ThumbService(base / "stock.db")
        handler = partial(
            _PageHandler, directory=str(base), thumbs=self.service.png
        )
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.service.close()
        self.store.conn.close()
        self.tmp.cleanup()

    def test_static_file_still_served(self):
        with urllib.request.urlopen(self.url + "page.html", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn(b"hi", resp.read())

    def test_thumb_endpoint(self):
        with urllib.request.urlopen(
            self.url + f"stockloc/thumb?box={self.box_id}&cells=1,1", timeout=5
        ) as resp:
            self.assertEqual(resp.headers.get("Content-Type"), "image/png")
            self.assertTrue(resp.read().startswith(b"\x89PNG"))


if __name__ == "__main__":
    unittest.main()
