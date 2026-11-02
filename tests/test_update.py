"""电脑端 OTA：版本比较、清单解析、下载/校验/重试/取消、启动安装器。

不联网：清单与安装包都由本地 ``ThreadingHTTPServer`` 提供（回环 http 是
``update`` 里唯一允许的非 https 例外，供测试用）。QSettings 指向临时 ini，
不碰本机真正保存的更新源。
"""

try:  # 无头 + 禁弹窗（tests/support.py）
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import hashlib
import json
import socket
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import urlsplit

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from stockloc import update
from stockloc.ui.update_dialog import UpdateDialog

_app = QApplication.instance() or QApplication([])


# ---------------- 本地假 Gitee ----------------
class _State:
    def __init__(self) -> None:
        self.manifest = b"{}"
        self.package = b""
        self.interrupts = 0
        self.chunk_delay = 0.0
        self.requests: list[str] = []


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    state: _State

    def log_message(self, *args):  # 测试里不要往 stderr 刷请求日志
        pass

    def _send(self, status: int, body: bytes = b"", content_type: str = "application/octet-stream"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self):
        path = urlsplit(self.path).path
        state = self.state
        state.requests.append(path)
        if path == "/update.json":
            return self._send(200, state.manifest, "application/json; charset=utf-8")
        if path != "/package.bin":
            return self._send(404, b"not found", "text/plain")

        data = state.package
        if state.interrupts:
            # 声明完整长度但只发三分之一就断开：客户端必须能识别并重试。
            state.interrupts -= 1
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data[: max(1, len(data) // 3)])
                self.wfile.flush()
            except (ConnectionError, OSError):
                pass
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self.close_connection = True
            return
        if state.chunk_delay:
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            step = 64 * 1024
            try:
                for start in range(0, len(data), step):
                    self.wfile.write(data[start : start + step])
                    self.wfile.flush()
                    time.sleep(state.chunk_delay)
            except (ConnectionError, OSError):
                pass
            self.close_connection = True
            return
        self._send(200, data)


class FakeGitee:
    def __init__(self) -> None:
        self.state = _State()
        handler = type("_Handler", (_Handler,), {"state": self.state})
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(
            target=lambda: self.httpd.serve_forever(poll_interval=0.02), daemon=True
        )
        self.thread.start()
        host, port = self.httpd.server_address[:2]
        self.base = f"http://{host}:{port}"

    @property
    def manifest_url(self) -> str:
        return self.base + "/update.json"

    def publish(self, data: bytes, *, version: str = "0.3.0", notes: str = "新增电脑端自动更新"):
        self.state.package = data
        body = {
            "version": version,
            "notes": notes,
            "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "url": self.base + "/package.bin",
            "channels": {"stable": version},
        }
        self.state.manifest = json.dumps(body, ensure_ascii=False).encode("utf-8")
        return body

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


def _qsettings(path: Path) -> QSettings:
    return QSettings(str(path), QSettings.IniFormat)


# ---------------- 版本 ----------------
class VersionTest(unittest.TestCase):
    def test_ordering(self):
        cases = [
            ("0.1.0", "0.2.0", -1),
            ("0.9.0", "0.10.0", -1),  # 按数字比，不是字符串
            ("0.10.0", "0.9.0", 1),
            ("1.0.0", "1.0.0", 0),
            ("v1.2", "1.2.0", 0),
            ("1.0.0+build.7", "1.0.0", 0),
            ("1.0.0-beta", "1.0.0", -1),
            ("1.0.0-beta.2", "1.0.0-beta.10", -1),
            ("1.0.0-alpha", "1.0.0-beta", -1),
            ("1.0.0-beta", "1.0.0-beta.1", -1),
            ("0.1.0", "0.1.0-rc.1", 1),
        ]
        for current, new, expected in cases:
            with self.subTest(current=current, new=new):
                self.assertEqual(update.compare_version(current, new), expected)

    def test_parse_rejects_garbage(self):
        for text in ("", "abc", "1.x", "1..2", "1.0.0-"):
            with self.subTest(text=text):
                with self.assertRaises(update.UpdateError):
                    update.parse_version(text)

    def test_compare_rejects_garbage(self):
        with self.assertRaises(update.UpdateError):
            update.compare_version("ok", "nope")


# ---------------- 清单 ----------------
class ManifestTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.settings_file = Path(self.tmp.name) / "update-settings.ini"
        self._patch = mock.patch.object(
            update, "_settings", lambda: _qsettings(self.settings_file)
        )
        self._patch.start()

    def tearDown(self):
        self._patch.stop()
        self.tmp.cleanup()

    def test_default_manifest_url_is_exact(self):
        self.assertEqual(
            update.DEFAULT_MANIFEST_URL,
            "https://gitee.com/lfsm66/YuanJianCunChu/raw/main/update.json",
        )
        self.assertEqual(
            update.manifest_url(), "https://gitee.com/lfsm66/YuanJianCunChu/raw/main/update.json"
        )
        self.assertEqual(update.manifest_url(""), update.DEFAULT_MANIFEST_URL)

    def test_repo_normalize_and_override(self):
        self.assertEqual(
            update.normalize_repo("https://gitee.com/lfsm66/YuanJianCunChu/tree/main"),
            "lfsm66/YuanJianCunChu",
        )
        self.assertEqual(
            update.normalize_repo("git@gitee.com:lfsm66/YuanJianCunChu.git"),
            "lfsm66/YuanJianCunChu",
        )
        self.assertEqual(update.normalize_repo("bad"), "")
        self.assertEqual(
            update.manifest_url("someone/else"),
            "https://gitee.com/someone/else/raw/main/update.json",
        )

    def test_fetch_uses_exact_default_manifest_url(self):
        captured = {}

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, limit=-1):
                return b'{"version": "0.1.0"}'

        def fake_open(request, timeout=0):
            captured["url"] = request.full_url
            return FakeResponse()

        with mock.patch.object(update, "_opener") as opener:
            opener.return_value.open.side_effect = fake_open
            update.fetch_manifest(timeout=1.0)
        self.assertEqual(
            captured["url"],
            "https://gitee.com/lfsm66/YuanJianCunChu/raw/main/update.json",
        )

        # 覆盖更新源后，清单地址跟着换，但仍是 https://gitee.com/<owner>/<repo>/raw/main/update.json
        update.save_repo("someone/else")
        with mock.patch.object(update, "_opener") as opener:
            opener.return_value.open.side_effect = fake_open
            update.fetch_manifest(timeout=1.0)
        self.assertEqual(
            captured["url"], "https://gitee.com/someone/else/raw/main/update.json"
        )

    def test_parse_full_manifest(self):
        body = {
            "version": "0.3.0",
            "notes": "第一行\n第二行",
            "size": 81234567,
            "sha256": "A" * 64,
            "url": "https://gitee.com/lfsm66/YuanJianCunChu/releases/download/v0.3.0/StockLoc-Setup-0.3.0.exe",
            "channels": {"stable": "0.3.0"},
        }
        manifest = update.parse_manifest(json.dumps(body), repo=update.default_repo())
        self.assertEqual(manifest.version, "0.3.0")
        self.assertEqual(manifest.notes, "第一行\n第二行")
        self.assertEqual(manifest.size, 81234567)
        self.assertEqual(manifest.sha256, "a" * 64)
        self.assertTrue(manifest.published)
        self.assertEqual(manifest.channels["stable"], "0.3.0")

    def test_parse_allows_unpublished_template(self):
        body = {"version": "0.1.0", "notes": "", "size": "", "sha256": "", "url": ""}
        manifest = update.parse_manifest(json.dumps(body))
        self.assertFalse(manifest.published)
        self.assertEqual(manifest.size, 0)

    def test_parse_rejects_bad_manifests(self):
        valid = {
            "version": "0.3.0",
            "size": 10,
            "sha256": "a" * 64,
            "url": "https://gitee.com/lfsm66/YuanJianCunChu/releases/download/v0.3.0/x.exe",
        }
        cases = {
            "not json": ("{", "JSON"),
            "not object": ("[]", "顶层"),
            "no version": (json.dumps({"notes": "x"}), "version"),
            "bad version": (json.dumps({**valid, "version": "0.3.x"}), "版本号"),
            "bad sha": (json.dumps({**valid, "sha256": "1234"}), "sha256"),
            "negative size": (json.dumps({**valid, "size": -1}), "负数"),
            "partial fields": (
                json.dumps({**valid, "sha256": ""}),
                "url / size / sha256",
            ),
            "http gitee": (
                json.dumps(
                    {
                        **valid,
                        "url": valid["url"].replace("https://", "http://"),
                    }
                ),
                "https",
            ),
            "other repo": (
                json.dumps(
                    {
                        **valid,
                        "url": "https://gitee.com/other/repo/releases/download/v0.3.0/x.exe",
                    }
                ),
                "不属于",
            ),
            "not a release": (
                json.dumps(
                    {
                        **valid,
                        "url": "https://gitee.com/lfsm66/YuanJianCunChu/raw/main/x.exe",
                    }
                ),
                "Release",
            ),
        }
        for name, (text, expected) in cases.items():
            with self.subTest(name=name):
                with self.assertRaises(update.UpdateError) as ctx:
                    update.parse_manifest(text, repo=update.default_repo())
                self.assertIn(expected, str(ctx.exception))

    def test_download_url_must_match_repo(self):
        url = (
            "https://gitee.com/lfsm66/YuanJianCunChu/releases/download/"
            "v0.3.0/StockLoc-Setup-0.3.0.exe"
        )
        self.assertEqual(update.check_download_url(url, update.default_repo()), url)
        with self.assertRaises(update.UpdateError):
            update.check_download_url(url, "someone/else")

    def test_repo_template_file_is_valid(self):
        root = Path(update.__file__).resolve().parents[1]
        text = (root / "update.json").read_text(encoding="utf-8")
        data = json.loads(text)
        self.assertEqual(data["version"], update.__version__)
        self.assertEqual(data["size"], "")
        self.assertEqual(data["sha256"], "")
        self.assertEqual(data["url"], "")
        manifest = update.parse_manifest(text)
        self.assertFalse(manifest.published)
        self.assertIn("发布时", data["_说明"])
        # 公开仓库：模板里不能出现任何密钥字段。
        lowered = {str(key).lower() for key in data}
        for forbidden in ("api_key", "apikey", "token", "password", "secret"):
            self.assertNotIn(forbidden, lowered)
        self.assertNotIn("sk-", text)


# ---------------- 服务器 ----------------
class ServerTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.settings_file = self.dir / "update-settings.ini"
        self._patch = mock.patch.object(
            update, "_settings", lambda: _qsettings(self.settings_file)
        )
        self._patch.start()
        self.server = FakeGitee()

    def tearDown(self):
        self._patch.stop()
        self.server.stop()
        self.tmp.cleanup()

    def manifest(self, **kwargs):
        return self.server.publish(bytes(range(256)) * 3000, **kwargs)  # 768000 字节


class FetchTest(ServerTestBase):
    def test_fetch_200(self):
        self.manifest(version="0.3.0")
        manifest = update.fetch_manifest(
            self.server.manifest_url, timeout=5.0, repo=update.default_repo()
        )
        self.assertEqual(manifest.version, "0.3.0")
        self.assertEqual(manifest.size, 768000)
        self.assertTrue(manifest.published)
        self.assertEqual(update.compare_version(update.current_version(), manifest.version), -1)

    def test_fetch_404(self):
        with self.assertRaises(update.UpdateError) as ctx:
            update.fetch_manifest(self.server.base + "/nope.json", timeout=5.0)
        self.assertIn("update.json", str(ctx.exception))
        self.assertIn("404", str(ctx.exception))

    def test_fetch_unreachable(self):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        with self.assertRaises(update.UpdateError) as ctx:
            update.fetch_manifest(f"http://127.0.0.1:{port}/update.json", timeout=1.0)
        self.assertIn("无法访问 Gitee", str(ctx.exception))

    def test_fetch_rejects_plain_http_remote(self):
        with self.assertRaises(update.UpdateError):
            update.fetch_manifest("http://example.com/update.json", timeout=1.0)


class DownloadTest(ServerTestBase):
    def test_download_progress_and_verify(self):
        self.manifest()
        dest = self.dir / "更新 安装包" / "setup.exe"
        seen = []
        update.download(
            self.server.base + "/package.bin",
            dest,
            on_progress=lambda done, total: seen.append((done, total)),
            cancel=threading.Event(),
        )
        self.assertEqual(dest.read_bytes(), self.server.state.package)
        self.assertEqual(seen[0], (0, 0))
        self.assertEqual(seen[-1], (768000, 768000))
        sizes = [done for done, _total in seen]
        self.assertEqual(sizes, sorted(sizes))
        ok, reason = update.verify(dest, 768000, hashlib.sha256(dest.read_bytes()).hexdigest())
        self.assertTrue(ok, reason)

    def test_verify_catches_mismatch(self):
        self.manifest()
        dest = self.dir / "pkg.exe"
        update.download(self.server.base + "/package.bin", dest)
        good = hashlib.sha256(dest.read_bytes()).hexdigest()
        ok, reason = update.verify(dest, 768000, "0" * 64)
        self.assertFalse(ok)
        self.assertIn("sha256", reason)
        ok, reason = update.verify(dest, 1, good)
        self.assertFalse(ok)
        self.assertIn("大小", reason)
        ok, reason = update.verify(dest, 768000, "")
        self.assertFalse(ok)
        self.assertIn("缺少 sha256", reason)
        ok, reason = update.verify(self.dir / "missing.exe", 768000, good)
        self.assertFalse(ok)
        self.assertIn("不存在", reason)

    def test_download_retries_after_interruption(self):
        self.manifest()
        self.server.state.interrupts = 1
        dest = self.dir / "pkg.exe"
        update.download(self.server.base + "/package.bin", dest, cancel=threading.Event())
        self.assertEqual(dest.read_bytes(), self.server.state.package)
        self.assertEqual(self.server.state.requests.count("/package.bin"), 2)

    def test_download_gives_up_after_two_retries(self):
        self.manifest()
        self.server.state.interrupts = 3
        with self.assertRaises(update.UpdateError) as ctx:
            update.download(self.server.base + "/package.bin", self.dir / "pkg.exe")
        self.assertIn("已重试 2 次", str(ctx.exception))
        self.assertEqual(self.server.state.requests.count("/package.bin"), 3)
        self.assertFalse((self.dir / "pkg.exe.part").exists())

    def test_download_cancel(self):
        self.manifest()
        self.server.state.chunk_delay = 0.02
        cancel = threading.Event()
        dest = self.dir / "pkg.exe"

        def on_progress(done, _total):
            if done >= 128 * 1024:
                cancel.set()

        with self.assertRaises(update.UpdateCancelled):
            update.download(
                self.server.base + "/package.bin", dest, on_progress=on_progress, cancel=cancel
            )
        self.assertFalse(dest.exists())
        self.assertFalse((self.dir / "pkg.exe.part").exists())

    def test_download_404_is_not_retried(self):
        with self.assertRaises(update.UpdateError) as ctx:
            update.download(self.server.base + "/missing.exe", self.dir / "pkg.exe")
        self.assertIn("地址不可用", str(ctx.exception))
        self.assertEqual(self.server.state.requests.count("/missing.exe"), 1)

    def test_download_rejects_plain_http_remote(self):
        with self.assertRaises(update.UpdateError):
            update.download("http://example.com/x.exe", self.dir / "x.exe")


# ---------------- 安装器 ----------------
class InstallerTest(unittest.TestCase):
    def test_install_args_use_silent_not_verysilent(self):
        self.assertIn("/SILENT", update.INSTALL_ARGS)
        self.assertNotIn("/VERYSILENT", update.INSTALL_ARGS)
        self.assertIn("/SUPPRESSMSGBOXES", update.INSTALL_ARGS)
        self.assertIn("/CLOSEAPPLICATIONS", update.INSTALL_ARGS)
        self.assertIn("/RESTARTAPPLICATIONS", update.INSTALL_ARGS)

    def test_install_command_for_exe(self):
        program, params = update.install_command(Path("C:/Program Files/StockLoc/Setup.exe"))
        self.assertTrue(program.endswith("Setup.exe"))
        for flag in update.INSTALL_ARGS:
            self.assertIn(flag, params)

    def test_missing_installer_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(update.UpdateError) as ctx:
                update.launch_installer(Path(tmp) / "没有这个.exe")
            self.assertIn("不存在", str(ctx.exception))

    @unittest.skipUnless(sys.platform == "win32", "用 .bat 假安装器验证参数，仅 Windows")
    def test_launch_fake_installer_with_spaces_and_chinese(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "更新 测试 目录"
            folder.mkdir()
            script = folder / "假安装器.bat"
            script.write_text(
                '@echo off\r\n> "%~dp0launched.txt" echo %*\r\n',
                encoding="ascii",
            )
            update.launch_installer(script)
            output = folder / "launched.txt"
            deadline = time.monotonic() + 15
            while not output.exists() and time.monotonic() < deadline:
                time.sleep(0.1)
            self.assertTrue(output.exists(), "假安装器没有被启动")
            called = output.read_text(encoding="utf-8", errors="replace")
            for flag in update.INSTALL_ARGS:
                self.assertIn(flag, called)


# ---------------- 空闲不发请求 ----------------
class IdleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.settings_file = self.dir / "update-settings.ini"
        self._patch = mock.patch.object(
            update, "_settings", lambda: _qsettings(self.settings_file)
        )
        self._patch.start()

    def tearDown(self):
        self._patch.stop()
        self.tmp.cleanup()

    def test_auto_check_can_be_disabled(self):
        update._settings().setValue("auto_check", "false")
        from stockloc.main_window import MainWindow

        with mock.patch.object(update, "fetch_manifest") as fetch:
            MainWindow._auto_check_update(object())
            _app.processEvents()
        fetch.assert_not_called()

    def test_dialog_without_auto_check_does_not_fetch(self):
        with mock.patch.object(update, "fetch_manifest") as fetch:
            dialog = UpdateDialog(None, auto_check=False)
            _app.processEvents()
            fetch.assert_not_called()
            self.assertFalse(dialog.download_btn.isEnabled())
            self.assertFalse(dialog.install_btn.isEnabled())
            dialog.deleteLater()

    def test_auto_check_worker_runs_only_when_enabled(self):
        update._settings().setValue("auto_check", "true")
        from stockloc.main_window import MainWindow

        class Dummy:
            def _on_auto_update(self, *_args):
                pass

        worker = mock.MagicMock()
        with mock.patch.object(update, "fetch_manifest") as fetch, mock.patch(
            "stockloc.ui.update_dialog.CheckWorker", return_value=worker
        ):
            MainWindow._auto_check_update(Dummy())
            fetch.assert_not_called()  # 线程还没被调度，构造时不会偷偷联网
        worker.start.assert_called_once()
        self.assertTrue(update.auto_check_enabled())


if __name__ == "__main__":
    unittest.main()
