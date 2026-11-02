"""启动登录：校验规则、WebDAV 验证、记住密码、退出登录清凭据。

本地假 WebDAV 复用 ``tests/test_dav_transport.py`` 的实现；这里额外加了一个
带 Basic Auth 的处理器，用来覆盖 401。QSettings 指向临时 ini，不碰本机
真正的 ``stockloc/dav`` 配置。
"""

try:  # 无头 + 禁弹窗（tests/support.py）
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import base64
import json
import socket
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QDialog

from stockloc.dav import config as dav_config
from stockloc.dav.config import (
    DavSettings,
    clear_credentials,
    load_settings,
    save_settings,
)
from stockloc.ui.login_dialog import (
    LoginDialog,
    ensure_login,
    normalize_login_url,
    probe_login,
    validate_library,
)

try:
    from tests.test_dav_transport import FakeDav, _FakeDavHandler
except ImportError:
    from test_dav_transport import FakeDav, _FakeDavHandler

_app = QApplication.instance() or QApplication([])


class _AuthHandler(_FakeDavHandler):
    """所有方法先查 Basic Auth，不对就 401。"""

    expected = ""

    def _authorized(self) -> bool:
        if (self.headers.get("Authorization") or "") == self.expected:
            return True
        self._send(401, b"authentication required")
        return False

    def do_PROPFIND(self):
        if self._authorized():
            super().do_PROPFIND()

    def do_GET(self):
        if self._authorized():
            super().do_GET()

    def do_PUT(self):
        if self._authorized():
            super().do_PUT()

    def do_MOVE(self):
        if self._authorized():
            super().do_MOVE()

    def do_MKCOL(self):
        if self._authorized():
            super().do_MKCOL()

    def do_DELETE(self):
        if self._authorized():
            super().do_DELETE()


class AuthFakeDav:
    """与 FakeDav 同样的临时目录，但要求 tester/secret。"""

    def __init__(self, root: Path, username: str = "tester", password: str = "secret"):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode()
        handler = type(
            "_AuthHandler",
            (_AuthHandler,),
            {"root": self.root, "expected": "Basic " + token},
        )
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(
            target=lambda: self.httpd.serve_forever(poll_interval=0.05), daemon=True
        )
        self.thread.start()
        host, port = self.httpd.server_address[:2]
        self.base_url = f"http://{host}:{port}/dav/"

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


class LoginTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.settings_file = self.dir / "dav-settings.ini"
        self._patch = mock.patch.object(dav_config, "_settings", self._qsettings)
        self._patch.start()
        self.servers: list = []
        self.server = self.new_server(self.dir / "webdav")

    def tearDown(self):
        self._patch.stop()
        for server in self.servers:
            server.stop()
        self.tmp.cleanup()

    # ---------------- 脚手架 ----------------
    def _qsettings(self) -> QSettings:
        return QSettings(str(self.settings_file), QSettings.IniFormat)

    def new_server(self, root: Path) -> FakeDav:
        server = FakeDav(root)
        self.servers.append(server)
        return server

    def settings(
        self,
        *,
        remember: bool = True,
        password: str = "secret",
        library: str = "lib1",
        url: str | None = None,
    ) -> DavSettings:
        return DavSettings(
            enabled=True,
            base_url=(url or self.server.base_url).rstrip("/"),
            username="tester",
            password=password,
            library=library,
            remember=remember,
        )

    def raw_settings(self) -> QSettings:
        return self._qsettings()

    def run_login(self, dialog: LoginDialog, timeout: float = 10.0) -> LoginDialog:
        dialog._login()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            _app.processEvents()
            if not dialog._running:
                break
            time.sleep(0.01)
        _app.processEvents()
        dialog._pool.waitForDone(1000)
        self.assertEqual(dialog._pool.activeThreadCount(), 0)
        return dialog


class ValidationTest(unittest.TestCase):
    def test_url_requires_http_scheme_and_adds_trailing_slash(self):
        self.assertEqual(
            normalize_login_url("https://dav.jianguoyun.com/dav"),
            "https://dav.jianguoyun.com/dav/",
        )
        self.assertEqual(
            normalize_login_url("  http://nas.local/remote.php/dav/files/me  "),
            "http://nas.local/remote.php/dav/files/me/",
        )
        for bad in ("dav.example.com/dav", "ftp://x/", "https://", ""):
            with self.subTest(url=bad):
                with self.assertRaises(ValueError):
                    normalize_login_url(bad)

    def test_library_rule(self):
        self.assertEqual(validate_library("home"), "home")
        self.assertEqual(validate_library("a-1_b"), "a-1_b")
        for bad in ("", "Home", "a b", "库", "a" * 33, "a.b"):
            with self.subTest(library=bad):
                with self.assertRaises(ValueError):
                    validate_library(bad)


class LoginDialogTest(LoginTestBase):
    def test_success_creates_library_manifest_and_encrypts_password(self):
        dialog = self.run_login(LoginDialog(self.settings(remember=True)))
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)

        library_dir = self.server.root / "stockloc" / "lib1"
        manifest = json.loads((library_dir / "manifest.json").read_text("utf-8"))
        self.assertEqual(manifest["v"], 1)
        self.assertEqual(manifest["devices"], {})
        self.assertFalse((library_dir / "devices").exists(), "登录不该建设备目录")

        loaded = load_settings()
        self.assertEqual(loaded.base_url, self.server.base_url.rstrip("/"))
        self.assertEqual(loaded.username, "tester")
        self.assertEqual(loaded.library, "lib1")
        self.assertTrue(loaded.remember)
        self.assertEqual(loaded.password, "secret")

        stored = str(self.raw_settings().value("password_enc", "") or "")
        self.assertTrue(stored)
        self.assertNotEqual(stored, "secret")
        self.assertNotIn("secret", stored)

    def test_401_shows_friendly_message_and_creates_nothing(self):
        auth = AuthFakeDav(self.dir / "authdav")
        self.servers.append(auth)
        dialog = self.run_login(
            LoginDialog(self.settings(password="wrong", url=auth.base_url))
        )
        self.assertNotEqual(dialog.result(), QDialog.DialogCode.Accepted)
        self.assertIn("账号或密码不对", dialog.status.text())
        self.assertIn("应用密码", dialog.status.text())
        self.assertFalse((auth.root / "stockloc").exists())

    def test_network_failure_message(self):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        ok, message, _info = probe_login(
            self.settings(url=f"http://127.0.0.1:{port}/"), timeout=2.0
        )
        self.assertFalse(ok)
        self.assertIn("连不上服务器", message)

    def test_unchecked_remember_does_not_store_password(self):
        save_settings(self.settings(remember=True))
        self.assertEqual(load_settings().password, "secret")

        dialog = self.run_login(LoginDialog(self.settings(remember=False)))
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(dialog.result_settings().password, "secret")

        loaded = load_settings()
        self.assertFalse(loaded.remember)
        self.assertEqual(loaded.password, "")
        stored = str(self.raw_settings().value("password_enc", "") or "")
        self.assertEqual(stored, "")

    def test_invalid_library_does_not_create_directory(self):
        dialog = LoginDialog(self.settings(library="Bad Lib"))
        self.run_login(dialog)
        self.assertNotEqual(dialog.result(), QDialog.DialogCode.Accepted)
        self.assertIn("库标识", dialog.status.text())
        self.assertFalse((self.server.root / "stockloc").exists())

    def test_second_login_reuses_existing_manifest(self):
        first = self.run_login(LoginDialog(self.settings()))
        self.assertEqual(first.result(), QDialog.DialogCode.Accepted)
        manifest_path = self.server.root / "stockloc" / "lib1" / "manifest.json"
        manifest_path.write_text('{"v": 1, "devices": {"keep": {}}}', encoding="utf-8")

        second = self.run_login(LoginDialog(self.settings()))
        self.assertEqual(second.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(
            json.loads(manifest_path.read_text("utf-8"))["devices"],
            {"keep": {}},
            "已有 manifest 不该被登录覆盖",
        )


class AutoLoginTest(LoginTestBase):
    def test_probe_and_ensure_login_return_saved_settings(self):
        save_settings(self.settings(remember=True))
        saved = load_settings()
        ok, message, info = probe_login(saved)
        self.assertTrue(ok, message)
        self.assertTrue(info.created)

        result = ensure_login(settings=saved)
        self.assertIsNotNone(result)
        self.assertEqual(result.password, "secret")
        self.assertEqual(result.library, "lib1")

    def test_cancel_returns_none_and_creates_nothing(self):
        settings = DavSettings(
            enabled=True,
            base_url=self.server.base_url.rstrip("/"),
            username="tester",
            password="",
            library="lib1",
            remember=False,
        )
        with mock.patch.object(
            LoginDialog, "exec", lambda self, *a, **k: QDialog.DialogCode.Rejected
        ):
            result = ensure_login(settings=settings)
        self.assertIsNone(result)
        self.assertFalse((self.server.root / "stockloc").exists())
        self.assertEqual(list(self.dir.glob("*.db")), [])


class LogoutTest(LoginTestBase):
    def test_clear_credentials_removes_password_but_keeps_address(self):
        save_settings(self.settings(remember=True))
        self.assertEqual(load_settings().password, "secret")

        clear_credentials()
        loaded = load_settings()
        self.assertFalse(loaded.remember)
        self.assertFalse(loaded.enabled)
        self.assertEqual(loaded.password, "")
        self.assertEqual(loaded.base_url, self.server.base_url.rstrip("/"))
        self.assertEqual(loaded.library, "lib1")
        self.assertEqual(
            str(self.raw_settings().value("password_enc", "") or ""), ""
        )


if __name__ == "__main__":
    unittest.main()
