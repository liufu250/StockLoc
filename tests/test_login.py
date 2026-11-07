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
from PySide6.QtWidgets import QApplication, QDialog, QLineEdit

from stockloc.dav import config as dav_config
from stockloc.dav import build_transport
from stockloc.dav.config import (
    DAV_BASE,
    DavSettings,
    clear_credentials,
    load_settings,
    save_settings,
)
from stockloc.replay import assert_same, dump
from stockloc.store import Store
from stockloc.ui.login_dialog import (
    APP_PASSWORD_URL,
    REGISTER_URL,
    LoginDialog,
    RegisterWizard,
    ensure_login,
    normalize_login_url,
    probe_login,
    validate_library,
)

try:
    from tests.test_dav_transport import FakeDav, JianguoFakeDav, _FakeDavHandler
except ImportError:
    from test_dav_transport import FakeDav, JianguoFakeDav, _FakeDavHandler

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


class _RecordingHandler(_FakeDavHandler):
    """记录每个请求的方法/路径/Depth，用来断言本机模式完全没有请求。"""

    records: list

    def _send(self, status: int, body: bytes = b"", content_type: str = "text/plain"):
        type(self).records.append(
            (self.command, self.path, (self.headers.get("Depth") or "").strip())
        )
        return super()._send(status, body, content_type)


class RecordingFakeDav(AuthFakeDav):
    """像 FakeDav 一样工作，但不需要认证，并把请求记下来。"""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        handler = type(
            "_RecordingHandler",
            (_RecordingHandler,),
            {"root": self.root, "records": []},
        )
        self.handler = handler
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(
            target=lambda: self.httpd.serve_forever(poll_interval=0.05), daemon=True
        )
        self.thread.start()
        host, port = self.httpd.server_address[:2]
        self.base_url = f"http://{host}:{port}/dav/"

    @property
    def records(self) -> list:
        return self.handler.records

    @property
    def hits(self) -> int:
        return len(self.records)


class _ConflictMkcolHandler(_FakeDavHandler):
    """模拟部分坚果云网关：目标已存在时 MKCOL 返回 409 而不是 405。"""

    def do_MKCOL(self):
        target = self._local()
        if target is not None and target.exists():
            return self._send(409)
        return super().do_MKCOL()


class ConflictFakeDav(AuthFakeDav):
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        handler = type(
            "_ConflictMkcolHandler", (_ConflictMkcolHandler,), {"root": self.root}
        )
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(
            target=lambda: self.httpd.serve_forever(poll_interval=0.05), daemon=True
        )
        self.thread.start()
        host, port = self.httpd.server_address[:2]
        self.base_url = f"http://{host}:{port}/dav/"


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
        self.wait_job(dialog, timeout)
        return dialog

    def wait_job(self, dialog, timeout: float = 10.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            _app.processEvents()
            if not dialog._running:
                break
            time.sleep(0.01)
        _app.processEvents()
        dialog._pool.waitForDone(1000)
        self.assertEqual(dialog._pool.activeThreadCount(), 0)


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


class BuiltinAddressTest(LoginTestBase):
    def test_new_install_uses_builtin_address_and_shows_readonly_info(self):
        loaded = load_settings()
        self.assertEqual(loaded.base_url, DAV_BASE.rstrip("/"))
        self.assertEqual(
            str(self.raw_settings().value("base_url", "") or ""),
            DAV_BASE.rstrip("/"),
            "没有旧地址时应把内置地址写进配置（迁移）",
        )

        dialog = LoginDialog(loaded)
        self.assertEqual(dialog.server_label.text(), "服务器：坚果云 WebDAV（内置）")
        self.assertEqual(dialog.address_label.text(), DAV_BASE)
        self.assertFalse(
            any(field.text() == DAV_BASE for field in dialog.findChildren(QLineEdit)),
            "地址不应再出现在可编辑输入框里",
        )
        self.assertTrue(dialog.remember.isChecked(), "新用户默认勾选记住密码")

    def test_saved_custom_address_is_kept(self):
        custom = "https://nas.local/remote.php/dav/files/me"
        save_settings(
            DavSettings(
                enabled=True,
                base_url=custom + "/",
                username="me",
                password="secret",
                library="home",
                remember=True,
            )
        )
        loaded = load_settings()
        self.assertEqual(loaded.base_url, custom)

        dialog = LoginDialog(loaded)
        self.assertIn("自定义 WebDAV", dialog.server_label.text())
        self.assertEqual(dialog.address_label.text(), custom + "/")


class LocalModeTest(LoginTestBase):
    def test_local_button_makes_zero_requests_and_is_remembered(self):
        server = RecordingFakeDav(self.dir / "localdav")
        self.servers.append(server)
        # 先放一份已保存的账号，确认本机模式会把它清掉。
        save_settings(self.settings(remember=True, url=server.base_url))
        self.assertEqual(load_settings().password, "secret")
        dialog = LoginDialog(
            DavSettings(
                enabled=True,
                base_url=server.base_url,
                username="tester",
                password="secret",
                library="lib1",
                remember=True,
            )
        )
        dialog._use_local_only()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(server.hits, 0, "仅本机模式不该发任何网络请求")

        loaded = load_settings()
        self.assertFalse(loaded.enabled)
        self.assertTrue(loaded.local_only)
        self.assertEqual(loaded.username, "")
        self.assertEqual(loaded.password, "")
        self.assertFalse(loaded.remember)
        self.assertEqual(str(self.raw_settings().value("password_enc", "") or ""), "")

        # 重启：ensure_login 看到本机模式直接返回，不弹登录、不联网。
        again = ensure_login(settings=loaded)
        self.assertIsNotNone(again)
        self.assertTrue(again.local_only)
        self.assertEqual(server.hits, 0)

        # 退出登录后应忘掉本机模式，下次重新询问。
        clear_credentials()
        self.assertFalse(load_settings().local_only)

    def test_main_window_status_says_local_mode(self):
        from stockloc.main_window import MainWindow

        store = Store(self.dir / "local.db")
        # 主窗口构造时会排一个 0ms 的「手机访问自动监听」定时器；
        # 测试里把它换成空操作，避免在后面的测试里留下 stockloc-mobile 线程。
        with mock.patch(
            "stockloc.main_window.autostart_mobile", return_value=("", False)
        ):
            window = MainWindow(
                store,
                DavSettings(
                    enabled=False,
                    base_url=DAV_BASE,
                    library="default",
                    local_only=True,
                ),
            )
            try:
                self.assertEqual(window.account_label.text(), "本机模式（未同步）")
            finally:
                window.close()
                window.deleteLater()
                _app.processEvents()
                store.conn.close()


class RegisterWizardTest(LoginTestBase):
    def _go_to_step3(self) -> RegisterWizard:
        wizard = RegisterWizard(self.settings(remember=True))
        self.assertEqual(wizard.step, 0)
        self.assertEqual(wizard.register_url.text(), REGISTER_URL)
        wizard._next()
        self.assertEqual(wizard.step, 1)
        self.assertEqual(wizard.app_password_url.text(), APP_PASSWORD_URL)
        wizard._next()
        self.assertEqual(wizard.step, 2)
        self.assertEqual(wizard.next_btn.text(), "登录并进入")
        return wizard

    def test_wizard_creates_library_then_publish_and_pull(self):
        wizard = self._go_to_step3()
        wizard.library.setText("lib1")
        wizard.username.setText("tester")
        wizard.password.setText("secret")
        wizard._next()
        self.wait_job(wizard)

        self.assertEqual(wizard.result(), QDialog.DialogCode.Accepted)
        self.assertIsNotNone(wizard.result_settings())
        library_dir = self.server.root / "stockloc" / "lib1"
        self.assertTrue((library_dir / "manifest.json").is_file())

        loaded = load_settings()
        self.assertEqual(loaded.username, "tester")
        self.assertEqual(loaded.password, "secret")
        self.assertTrue(loaded.enabled)
        self.assertFalse(loaded.local_only)

        a = Store(self.dir / "register-a.db")
        b = Store(self.dir / "register-b.db")
        try:
            box = a.add_box("盒1", 1, 2)
            a.set_slot(box, 0, 0, "10K", 100)
            first = build_transport(
                a, wizard.result_settings(), retry_delays=()
            ).sync_once()
            self.assertTrue(first.ok, first.errors)
            self.assertGreater(first.published_ops, 0)

            second = build_transport(
                b, wizard.result_settings(), retry_delays=()
            ).sync_once()
            self.assertTrue(second.ok, second.errors)
            self.assertGreater(second.pulled_ops, 0)
            assert_same(dump(a), dump(b), "注册后发布/拉取")
        finally:
            a.conn.close()
            b.conn.close()

    def test_wizard_request_shape_and_level_by_level_mkcol(self):
        server = RecordingFakeDav(self.dir / "registerdav")
        self.servers.append(server)
        wizard = RegisterWizard(self.settings(remember=True, url=server.base_url))
        wizard._next()
        wizard._next()
        wizard.library.setText("lib9")
        wizard._next()
        self.wait_job(wizard)
        self.assertEqual(wizard.result(), QDialog.DialogCode.Accepted)

        records = server.records
        self.assertTrue(
            any(
                method == "MKCOL" and path.rstrip("/") == "/dav/stockloc"
                for method, path, _depth in records
            ),
            records,
        )
        self.assertTrue(
            any(
                method == "MKCOL" and path.rstrip("/") == "/dav/stockloc/lib9"
                for method, path, _depth in records
            ),
            records,
        )
        self.assertTrue(
            any(
                method == "PROPFIND"
                and path.rstrip("/") == "/dav/stockloc/lib9"
                and depth == "0"
                for method, path, depth in records
            ),
            records,
        )

    def test_cancel_before_login_saves_no_credentials(self):
        wizard = self._go_to_step3()
        wizard.username.setText("tester")
        wizard.password.setText("secret")
        wizard.reject()

        loaded = load_settings()
        self.assertEqual(loaded.username, "")
        self.assertEqual(loaded.password, "")
        self.assertEqual(str(self.raw_settings().value("password_enc", "") or ""), "")
        self.assertFalse((self.server.root / "stockloc").exists())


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

    def test_existing_mkcol_409_is_treated_as_success_only_after_propfind(self):
        server = ConflictFakeDav(self.dir / "conflictdav")
        self.servers.append(server)
        (server.root / "stockloc").mkdir()

        dialog = self.run_login(
            LoginDialog(self.settings(url=server.base_url, library="lib2"))
        )
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        self.assertTrue(
            (server.root / "stockloc" / "lib2" / "manifest.json").is_file()
        )

    def test_ancestors_not_found_409_still_creates_library(self):
        """坚果云父目录缺失时 PROPFIND 回 409（不是 404），首次建库也要能进。"""
        server = JianguoFakeDav(self.dir / "jianguodav")
        self.servers.append(server)

        dialog = self.run_login(
            LoginDialog(self.settings(url=server.base_url, library="lib1"))
        )
        self.assertEqual(
            dialog.result(), QDialog.DialogCode.Accepted, dialog.status.text()
        )
        self.assertTrue(
            (server.root / "stockloc" / "lib1" / "manifest.json").is_file()
        )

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
