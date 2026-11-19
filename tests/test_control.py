"""全局开关：``control.json`` 的解析、拉取、缓存兜底，以及「焊接」页的停用/恢复。

不联网：清单由本地 ``ThreadingHTTPServer`` 提供，QSettings 指向临时 ini。
"""

from __future__ import annotations

try:  # 无头 + 禁弹窗（tests/support.py）
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from stockloc import control
from stockloc.main_window import WELD_TAB

_app = QApplication.instance() or QApplication([])

OFF_PAYLOAD = {
    "schema": 1,
    "issued": "2026-11-10T08:00:00Z",
    "features": {"weld": {"enabled": False, "message": "本周维护，焊接辅助暂停。"}},
}


def off_text(message: str = "本周维护，焊接辅助暂停。") -> str:
    data = json.loads(json.dumps(OFF_PAYLOAD))
    data["features"]["weld"]["message"] = message
    return json.dumps(data, ensure_ascii=False)


# ---------------- 本地假站点 ----------------
class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    body: bytes | None = None

    def log_message(self, *args):  # 测试里不要刷请求日志
        pass

    def do_GET(self):
        if self.path != "/control.json" or self.body is None:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(self.body)))
        self.end_headers()
        self.wfile.write(self.body)


class _Server:
    def __init__(self) -> None:
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self) -> "_Server":
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)

    @property
    def url(self) -> str:
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}/control.json"


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = QSettings(str(Path(self.tmp.name) / "control.ini"), QSettings.IniFormat)
        self._patch = mock.patch.object(control, "_settings", lambda: self.settings)
        self._patch.start()
        self._reset()

    def tearDown(self) -> None:
        self._patch.stop()
        self.tmp.cleanup()

    def _reset(self) -> None:
        control._FEATURES = {}
        control._CHECKED_AT = 0.0
        control._LAST_ERROR = ""
        control.reset_cache_loaded()

    def point_at(self, url: str) -> None:
        self.settings.setValue("url", url)


# ---------------- 解析 ----------------
class ParseTest(_Base):
    def test_reads_feature(self) -> None:
        features = control.parse_control(off_text("维护中"))
        self.assertFalse(features["weld"].enabled)
        self.assertEqual(features["weld"].message, "维护中")

    def test_missing_enabled_defaults_to_on(self) -> None:
        features = control.parse_control('{"schema": 1, "features": {"weld": {}}}')
        self.assertTrue(features["weld"].enabled)

    def test_empty_features_is_fine(self) -> None:
        self.assertEqual(control.parse_control('{"schema": 1}'), {})

    def test_rejects_bad_documents(self) -> None:
        for text in (
            "不是 json",
            "[]",
            '{"schema": 2}',
            '{"schema": 1, "features": []}',
            '{"schema": 1, "features": {"weld": 1}}',
            '{"schema": 1, "features": {"weld": {"enabled": "false"}}}',
            '{"schema": 1, "features": {"weld": {"message": 5}}}',
        ):
            with self.subTest(text=text):
                with self.assertRaises(control.ControlError):
                    control.parse_control(text)


# ---------------- 拉取 ----------------
class FetchTest(_Base):
    def test_pulls_off_state(self) -> None:
        with _Server() as server:
            _Handler.body = off_text().encode("utf-8")
            self.point_at(server.url)
            self.assertTrue(control.refresh(timeout=3))
            self.assertFalse(control.weld_enabled())
            self.assertEqual(control.weld_message(), "本周维护，焊接辅助暂停。")
            self.assertEqual(control.snapshot()["features"]["weld"]["source"], "remote")

    def test_missing_file_means_no_switch(self) -> None:
        with _Server() as server:
            _Handler.body = None
            self.point_at(server.url)
            self.assertTrue(control.refresh(timeout=3))
            self.assertTrue(control.weld_enabled())

    def test_broken_file_keeps_feature_on(self) -> None:
        with _Server() as server:
            _Handler.body = b"{ not json"
            self.point_at(server.url)
            self.assertFalse(control.refresh(timeout=3))
            self.assertTrue(control.weld_enabled())
            self.assertIn("格式", control.last_error())

    def test_unreachable_host_is_not_fatal(self) -> None:
        self.point_at("http://127.0.0.1:1/control.json")
        self.assertFalse(control.refresh(timeout=1))
        self.assertTrue(control.weld_enabled())
        self.assertTrue(control.last_error())


# ---------------- 缓存兜底 ----------------
class CacheTest(_Base):
    def test_off_state_survives_offline_restart(self) -> None:
        with _Server() as server:
            _Handler.body = off_text().encode("utf-8")
            self.point_at(server.url)
            self.assertTrue(control.refresh(timeout=3))
            self.assertFalse(control.weld_enabled())

        # 模拟「下次启动、断网」：内存清空，只剩 QSettings 里的缓存。
        self._reset()
        self.point_at("http://127.0.0.1:1/control.json")
        self.assertFalse(control.refresh(timeout=1))
        self.assertFalse(control.weld_enabled(), "断网时应该沿用上次的关闭状态")
        self.assertEqual(control.snapshot()["features"]["weld"]["source"], "cache")

    def test_back_to_on_overwrites_cache(self) -> None:
        with _Server() as server:
            self.point_at(server.url)
            _Handler.body = off_text().encode("utf-8")
            control.refresh(timeout=3)
            _Handler.body = json.dumps(
                {"schema": 1, "features": {"weld": {"enabled": True}}}
            ).encode("utf-8")
            self.assertTrue(control.refresh(timeout=3))
            self.assertTrue(control.weld_enabled())

        self._reset()
        self.point_at("http://127.0.0.1:1/control.json")
        control.refresh(timeout=1)
        self.assertTrue(control.weld_enabled())


# ---------------- 主窗口 ----------------
class WeldSwitchUiTest(unittest.TestCase):
    def setUp(self) -> None:
        # sqlite 连接由 Store 持有到进程结束，删临时目录时文件可能还开着，忽略即可。
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        mobile = QSettings("stockloc", "mobile")
        self._old_mobile = mobile.value("enabled", None)
        mobile.setValue("enabled", False)
        mobile.sync()
        from stockloc.store import Store

        self.store = Store(Path(self.tmp.name) / "switch.db")

    def tearDown(self) -> None:
        mobile = QSettings("stockloc", "mobile")
        if self._old_mobile is None:
            mobile.remove("enabled")
        else:
            mobile.setValue("enabled", self._old_mobile)
        mobile.sync()
        self.tmp.cleanup()

    def _window(self):
        from stockloc.main_window import MainWindow

        win = MainWindow(self.store)
        self.addCleanup(win.deleteLater)
        return win

    def test_off_removes_tab_and_on_puts_it_back(self) -> None:
        with mock.patch.object(control, "weld_enabled", return_value=False), mock.patch.object(
            control, "weld_message", return_value="本周维护，焊接辅助暂停。"
        ):
            win = self._window()
            try:
                self.assertFalse(win._weld_available)
                self.assertEqual(win.tabs.indexOf(win.weld), -1)
                self.assertEqual(win.tabs.count(), 9)
                self.assertFalse(win.nav_buttons[win.weld].isEnabled())
                self.assertIn("焊接", win.nav_buttons[win.weld].toolTip())
                # 从「立创在线」自动接收焊接 HTML 的入口也要拦住
                win._open_weld_html("C:/tmp/x.html")
                self.assertIn("暂停", win.msg_label.text())
            finally:
                win.close()

        with mock.patch.object(control, "weld_enabled", return_value=True):
            win = self._window()
            try:
                self.assertTrue(win._weld_available)
                self.assertEqual(win.tabs.indexOf(win.weld), WELD_TAB)
                self.assertEqual(win.tabs.count(), 10)
                self.assertTrue(win.nav_buttons[win.weld].isEnabled())
            finally:
                win.close()

    def test_flip_off_while_reading_that_page_moves_away(self) -> None:
        win = self._window()
        try:
            win.tabs.setCurrentWidget(win.weld)
            with mock.patch.object(control, "weld_enabled", return_value=False):
                win._apply_control()
            self.assertNotEqual(win.tabs.currentWidget(), win.weld)
            self.assertEqual(win.tabs.count(), 9)
        finally:
            win.close()

    def test_flip_back_on_inserts_at_original_slot(self) -> None:
        with mock.patch.object(control, "weld_enabled", return_value=False):
            win = self._window()
            try:
                with mock.patch.object(control, "weld_enabled", return_value=True):
                    win._apply_control()
                self.assertEqual(win.tabs.indexOf(win.weld), WELD_TAB)
                self.assertEqual(win.tabs.tabText(WELD_TAB), "焊接")
                self.assertTrue(win._weld_available)
                self.assertIn("恢复", win.msg_label.text())
            finally:
                win.close()


if __name__ == "__main__":
    unittest.main()
