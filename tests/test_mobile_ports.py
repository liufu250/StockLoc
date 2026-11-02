"""手机访问端口策略：固定退避、都占用时停止、旧版漂移端口迁移、mDNS 端口自检。

这些用例不依赖随机端口：8760–8762 在本机被系统/其它程序占用时跳过，
免得把「别人占着」误判成实现错误。
"""

from __future__ import annotations

try:  # 无头 + 禁弹窗（tests/support.py）
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import socket
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from stockloc.mobile import discovery as discovery_module
from stockloc.mobile.app import (
    PORT_BUSY_MESSAGE,
    MobileApp,
    PortUnavailable,
    is_drift_port,
    port_candidates,
)
from stockloc.mobile.discovery import Discovery
from stockloc.mobile.server import port_is_free
from stockloc.store import Store
from stockloc.ui import mobile_dialog

_app = QApplication.instance() or QApplication([])


class PortPolicyTest(unittest.TestCase):
    def test_candidates_start_with_saved_port_then_standard_order(self):
        self.assertEqual(port_candidates(8760), [8760, 8761, 8762])
        # 保存 8761：先试 8761，再按 8760 → 8762（最多 3 个）。
        self.assertEqual(port_candidates(8761), [8761, 8760, 8762])
        self.assertEqual(port_candidates(8762), [8762, 8760, 8761])
        # 用户手填的其它端口：先试它，再退到标准端口，且总数不超过 3。
        self.assertEqual(port_candidates(9000), [9000, 8760, 8761])
        # 0 是测试用的「随便给一个」，不参与退避。
        self.assertEqual(port_candidates(0), [0])

    def test_drift_detection(self):
        self.assertTrue(is_drift_port(12498))
        self.assertTrue(is_drift_port(8000))
        self.assertFalse(is_drift_port(8755))
        self.assertFalse(is_drift_port(8760))
        self.assertFalse(is_drift_port(8770))


class _PortHolder:
    """占住一个端口，模拟「别的程序在用」。"""

    def __init__(self, port: int = 0):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        # 旧版服务端开着 SO_REUSEADDR；探测逻辑必须仍然能识破这种占用。
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("0.0.0.0", port))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


class _FakeServer:
    """不真的监听：只按候选端口返回「实际端口」，用来验证退避顺序。"""

    def __init__(self, backend, *, host="0.0.0.0", port=8761, cert=None, key=None):
        self.backend = backend
        self.port = int(port)
        self.actual_port = int(port)
        self.cert = cert
        self.key = key
        self.running = False

    def start(self) -> int:
        self.running = True
        return self.actual_port

    def stop(self) -> None:
        self.running = False


class PortBindTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / "stock.db")
        self.apps: list[MobileApp] = []
        self.holders: list[_PortHolder] = []
        mobile_dialog.take_notices()

    def tearDown(self):
        for app in self.apps:
            app.stop()
        for holder in self.holders:
            holder.close()
        self.store.conn.close()

    def hold(self, port: int = 0) -> _PortHolder:
        holder = _PortHolder(port)
        self.holders.append(holder)
        return holder

    def app(self, port: int) -> MobileApp:
        app = MobileApp(self.store, root=self.root, port=port, tls=False)
        self.apps.append(app)
        return app

    def test_port_probe_detects_real_occupancy(self):
        # Windows 上 SO_REUSEADDR 会让第二个 HTTPServer 也能绑同一端口；
        # port_is_free 用不带复用的 socket 试绑，必须如实报占用。
        holder = self.hold()
        self.assertFalse(port_is_free(holder.port))
        holder.close()
        self.holders.remove(holder)
        self.assertTrue(port_is_free(holder.port))

    def test_saved_port_occupied_falls_back_to_next_standard_port(self):
        tried: list[int] = []

        def fake_free(port, host="0.0.0.0"):
            tried.append(int(port))
            return int(port) != 8760  # 8760 被占用

        with patch("stockloc.mobile.app.port_is_free", side_effect=fake_free), patch(
            "stockloc.mobile.app.MobileServer", _FakeServer
        ):
            app = self.app(8760)
            self.assertEqual(app.start(), 8761)
        self.assertEqual(tried, [8760, 8761])
        self.assertEqual(app.port, 8761)
        # 保存的端口不变：临时退避不写回配置。
        self.assertEqual(app.requested_port, 8760)

    def test_all_standard_ports_occupied_stops_with_clear_message(self):
        tried: list[int] = []

        def fake_free(port, host="0.0.0.0"):
            tried.append(int(port))
            return False

        with patch("stockloc.mobile.app.port_is_free", side_effect=fake_free), patch(
            "stockloc.mobile.app.MobileServer", _FakeServer
        ):
            app = self.app(8760)
            with self.assertRaises(PortUnavailable) as ctx:
                app.start()
        self.assertEqual(tried, [8760, 8761, 8762])
        self.assertEqual(str(ctx.exception), PORT_BUSY_MESSAGE)
        self.assertEqual(app.last_error, PORT_BUSY_MESSAGE)
        self.assertFalse(app.running)
        self.assertEqual(app.port, 8760)
        # 没有留下监听线程（不会漂到随机高端口继续跑）。
        self.assertFalse(
            any(t.name == "stockloc-mobile" for t in threading.enumerate())
        )

    def test_start_success_does_not_write_port_back(self):
        settings = QSettings(str(self.root / "mobile.ini"), QSettings.IniFormat)
        settings.setValue("port", 8760)
        settings.setValue("port_explicit", False)
        settings.setValue("enabled", True)
        settings.sync()

        app = self.app(8760)
        old = mobile_dialog._SERVICE
        mobile_dialog._SERVICE = app
        self.addCleanup(setattr, mobile_dialog, "_SERVICE", old)
        panel = mobile_dialog.MobileDialog(self.store)
        self.addCleanup(panel.deleteLater)
        panel._settings = settings  # 别碰真实注册表

        with patch(
            "stockloc.mobile.app.port_is_free",
            side_effect=lambda port, host="0.0.0.0": int(port) != 8760,
        ), patch("stockloc.mobile.app.MobileServer", _FakeServer):
            panel._start_service()
        self.assertEqual(app.port, 8761)
        settings.sync()
        self.assertEqual(int(settings.value("port")), 8760)
        self.assertFalse(bool(settings.value("port_explicit", False, type=bool)))
        self.assertIn("8761", panel.status.text())
        self.assertIn(f":{8761}", panel.primary_addr.text())


class PortMigrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        mobile_dialog.take_notices()

    def settings(self) -> QSettings:
        value = QSettings(
            str(Path(self.tmp.name) / "mobile.ini"), QSettings.IniFormat
        )
        return value

    def test_drifted_12498_migrates_back_to_8760_once(self):
        settings = self.settings()
        settings.setValue("port", 12498)
        settings.setValue("port_explicit", False)

        self.assertEqual(
            mobile_dialog._saved_port(tls=False, settings=settings), 8760
        )
        settings.sync()
        self.assertEqual(int(settings.value("port")), 8760)
        notices = mobile_dialog.take_notices()
        self.assertEqual(len(notices), 1)
        self.assertIn("12498", notices[0])
        self.assertIn("8760", notices[0])

        # 再读一次不会再提示（迁移只发生一次）。
        self.assertEqual(
            mobile_dialog._saved_port(tls=False, settings=settings), 8760
        )
        self.assertEqual(mobile_dialog.take_notices(), [])

    def test_explicit_custom_port_is_kept(self):
        settings = self.settings()
        settings.setValue("port", 12498)
        settings.setValue("port_explicit", True)
        self.assertEqual(
            mobile_dialog._saved_port(tls=False, settings=settings), 12498
        )
        self.assertEqual(mobile_dialog.take_notices(), [])

    def test_standard_port_is_kept_and_tls_default_is_8761(self):
        settings = self.settings()
        settings.setValue("port", 8761)
        self.assertEqual(
            mobile_dialog._saved_port(tls=False, settings=settings), 8761
        )

        empty = QSettings(
            str(Path(self.tmp.name) / "empty.ini"), QSettings.IniFormat
        )
        self.assertEqual(mobile_dialog._saved_port(tls=True, settings=empty), 8761)
        self.assertEqual(
            mobile_dialog._saved_port(tls=False, settings=empty), 8760
        )


class _StrayDiscovery:
    """模拟广播里的 SRV 端口和实际监听端口不一致。"""

    def __init__(self):
        self.running = True
        self.port = 9999
        self.started: int | None = None
        self.set_calls: list[int] = []
        self.available = True
        self.host = "stockloc.local"
        self.instance = "StockLoc-test"
        self.name_conflict = False
        self.ips: tuple[str, ...] = ()

    def start(self, port: int) -> bool:
        self.started = int(port)
        self.running = True
        return True

    def stop(self) -> None:
        self.running = False

    def set_port(self, port: int) -> bool:
        self.set_calls.append(int(port))
        self.port = int(port)
        return True


class DiscoveryPortSelfCheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / "stock.db")

    def tearDown(self):
        self.store.conn.close()

    def test_mismatched_srv_port_is_rebroadcast_at_actual_port(self):
        app = MobileApp(self.store, root=self.root, port=0, tls=False)
        stray = _StrayDiscovery()
        app._discovery = stray
        try:
            actual = app.start()
            self.assertEqual(stray.started, actual)
            # 自检发现不一致后按实际端口重播。
            self.assertEqual(stray.set_calls, [actual])
            self.assertEqual(stray.port, actual)
        finally:
            app.stop()

    def test_discovery_port_matches_listen_port_on_real_broadcast(self):
        # 用真实 Discovery + 假 zeroconf，确认 SRV 端口就是实际监听端口。
        fake = _FakeZeroconf()
        with patch.object(discovery_module, "ServiceInfo", _FakeServiceInfo):
            real = Discovery(
                "stockloc.local",
                server_id="3f9ac1ab12cd34ef",
                ips_provider=lambda: ["10.0.0.5"],
                zc_factory=lambda: fake,
                poll_interval=3600,
            )
            app = MobileApp(self.store, root=self.root, port=0, tls=False)
            app._discovery = real
            try:
                actual = app.start()
                self.assertEqual(real.port, actual)
                self.assertEqual(fake.registered[0].port, actual)
            finally:
                app.stop()


class _FakeServiceInfo:
    def __init__(
        self,
        type_,
        name,
        *,
        addresses,
        port,
        properties,
        server,
        host_ttl,
        other_ttl,
    ):
        self.type = type_
        self.name = name
        self.addresses = [socket.inet_ntoa(item) for item in addresses]
        self.port = port
        self.properties = dict(properties)
        self.server = server
        self.host_ttl = host_ttl
        self.other_ttl = other_ttl


class _FakeZeroconf:
    def __init__(self):
        self.registered = []
        self.updated = []
        self.unregistered = []
        self.closed = False

    def register_service(self, info, allow_name_change=False):
        self.registered.append(info)

    def update_service(self, info):
        self.updated.append(info)

    def unregister_service(self, info):
        self.unregistered.append(info)

    def close(self):
        self.closed = True


if __name__ == "__main__":
    unittest.main()
