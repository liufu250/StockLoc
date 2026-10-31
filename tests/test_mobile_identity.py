"""手机服务的稳定标识（server_id）与 mDNS 发现契约。

手机记住配对信息后靠 server_id 认机器；这里锁住三件事：
- 实例名 / TXT 字段符合两端约定（_stockloc._tcp，StockLoc-<短 id>）；
- 同一个库重启后 server_id 不变，复制 data 目录到别的电脑会换新的；
- 面板与 /api/health 能把 server_id 说清楚（health 的断言在 test_mobile_api）。
"""

try:  # 无头 + 禁弹窗（tests/support.py）：discover 与 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from stockloc.mobile import discovery as discovery_module
from stockloc.mobile.app import MobileApp
from stockloc.mobile.discovery import SERVICE_TYPE, Discovery, mdns_instance
from stockloc.mobile.identity import (
    derive_server_id,
    load_server_identity,
    server_file,
    server_name,
)
from stockloc.store import Store

_app = QApplication.instance() or QApplication([])

DEVICE = "a1b2c3d4e5f6"
SERVER_ID = "3f9ac1ab12cd34ef"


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
        self.addresses = ["10.0.0.5"]
        self.port = port
        self.properties = dict(properties)
        self.server = server
        self.host_ttl = host_ttl
        self.other_ttl = other_ttl


class _FakeZeroconf:
    """假 zeroconf：可选地把重名的实例改成 <名字>-2，模拟真实现的 allow_name_change。"""

    def __init__(self, taken: set[str] | None = None):
        self.taken = set(taken or ())
        self.registered = []
        self.updated = []
        self.unregistered = []
        self.closed = False

    def register_service(self, info, allow_name_change=False):
        if info.name in self.taken and allow_name_change:
            tag, rest = info.name.split(".", 1)
            info.name = f"{tag}-2.{rest}"
        self.taken.add(info.name)
        self.registered.append(info)

    def update_service(self, info):
        self.updated.append(info)

    def unregister_service(self, info):
        self.unregistered.append(info)

    def close(self):
        self.closed = True


def _patch_zeroconf(fake):
    return (
        patch.object(discovery_module, "ZC_AVAILABLE", True),
        patch.object(discovery_module, "ServiceInfo", _FakeServiceInfo),
        patch.object(Discovery, "_collect_ips", lambda self: ("10.0.0.5",)),
    )


class InstanceNameTest(unittest.TestCase):
    def _run(self, fake, **kwargs):
        patches = _patch_zeroconf(fake)
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        found = Discovery("stockloc.local", zc_factory=lambda: fake, **kwargs)
        self.addCleanup(found.stop)
        return found

    def test_instance_and_txt_follow_contract(self):
        fake = _FakeZeroconf()
        found = self._run(fake, server_id=SERVER_ID, name="zjw", scheme="http")
        self.assertTrue(found.start(8760))
        info = fake.registered[0]
        self.assertEqual(info.type, "_stockloc._tcp.local.")
        self.assertEqual(info.name, "StockLoc-3f9ac1._stockloc._tcp.local.")
        self.assertEqual(found.instance, "StockLoc-3f9ac1")
        self.assertEqual(
            info.properties,
            {
                "id": SERVER_ID,
                "name": "zjw",
                "scheme": "http",
                "ver": "1",
                "path": "/",
            },
        )
        self.assertEqual(info.port, 8760)
        self.assertFalse(found.name_conflict)

    def test_two_instances_do_not_share_a_name(self):
        first = _FakeZeroconf()
        second = _FakeZeroconf(taken=set())
        one = self._run(first, server_id="3f9ac1ab12cd34ef", name="zjw")
        two = self._run(second, server_id="9d0c11ab12cd34ef", name="zjw-2")
        one.start(8760)
        two.start(8760)
        self.assertNotEqual(first.registered[0].name, second.registered[0].name)

    def test_name_conflict_reports_actual_instance(self):
        fake = _FakeZeroconf(taken={"StockLoc-3f9ac1._stockloc._tcp.local."})
        found = self._run(fake, server_id=SERVER_ID, name="zjw")
        self.assertTrue(found.start(8760))
        self.assertTrue(found.name_conflict)
        self.assertEqual(found.instance, "StockLoc-3f9ac1-2")
        self.assertEqual(
            fake.registered[0].name, "StockLoc-3f9ac1-2._stockloc._tcp.local."
        )

    def test_port_change_updates_srv_without_new_registration(self):
        fake = _FakeZeroconf()
        found = self._run(fake, server_id=SERVER_ID, name="zjw")
        found.start(8760)
        self.assertTrue(found.set_port(8765))
        self.assertEqual(len(fake.registered), 1)
        self.assertEqual(len(fake.updated), 1)
        self.assertEqual(fake.updated[0].port, 8765)
        # 端口没变时不要白刷。
        self.assertFalse(found.refresh())


class IdentityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_same_library_keeps_same_id(self):
        db = self.root / "stock.db"
        first = load_server_identity(db, DEVICE, machine="m1")
        second = load_server_identity(db, DEVICE, machine="m1")
        self.assertRegex(first.server_id, r"^[0-9a-f]{16}$")
        self.assertEqual(first.server_id, second.server_id)
        self.assertEqual(first.server_id, derive_server_id(DEVICE))
        self.assertEqual(first.short_id, first.server_id[:6])
        data = json.loads(server_file(db).read_text(encoding="utf-8"))
        self.assertEqual(data["server_id"], first.server_id)
        self.assertEqual(data["device"], DEVICE)
        self.assertEqual(data["machine"], "m1")

    def test_cache_file_can_be_rebuilt(self):
        db = self.root / "stock.db"
        first = load_server_identity(db, DEVICE, machine="m1")
        server_file(db).unlink()
        again = load_server_identity(db, DEVICE, machine="m1")
        self.assertEqual(again.server_id, first.server_id)

    def test_sixteen_hex_device_id_is_used_as_is(self):
        self.assertEqual(derive_server_id("0123456789abcdef"), "0123456789abcdef")

    def test_other_library_gets_other_file_and_id(self):
        one = load_server_identity(self.root / "stock.db", DEVICE, machine="m1")
        two = load_server_identity(self.root / "demo.db", "ffffffffffff", machine="m1")
        self.assertNotEqual(one.server_id, two.server_id)
        self.assertNotEqual(
            server_file(self.root / "stock.db"), server_file(self.root / "demo.db")
        )

    def test_copied_data_dir_gets_new_id_and_original_stays(self):
        src = self.root / "a"
        dst = self.root / "b"
        src.mkdir()
        dst.mkdir()
        original = load_server_identity(src / "stock.db", DEVICE, machine="m1")
        # 模拟整个 data 目录被拷到另一台电脑：缓存文件也跟着过去。
        shutil.copy(server_file(src / "stock.db"), server_file(dst / "stock.db"))

        moved = load_server_identity(dst / "stock.db", DEVICE, machine="m2")
        self.assertNotEqual(moved.server_id, original.server_id)
        self.assertRegex(moved.server_id, r"^[0-9a-f]{16}$")
        # 新机器上重启保持不变……
        self.assertEqual(
            load_server_identity(dst / "stock.db", DEVICE, machine="m2").server_id,
            moved.server_id,
        )
        # ……原机器的文件不动，仍是原标识。
        self.assertEqual(
            load_server_identity(src / "stock.db", DEVICE, machine="m1").server_id,
            original.server_id,
        )

    def test_library_clash_gets_machine_bound_id(self):
        plain = load_server_identity(self.root / "a" / "stock.db", DEVICE, machine="m2")
        # device.json 已经在说「这个设备标识被另一台机器用过」：不能沿用同一个 server_id。
        moved = load_server_identity(
            self.root / "b" / "stock.db", DEVICE, machine="m2", clash=True
        )
        self.assertNotEqual(moved.server_id, plain.server_id)
        self.assertEqual(
            load_server_identity(
                self.root / "b" / "stock.db", DEVICE, machine="m2", clash=True
            ).server_id,
            moved.server_id,
        )

    def test_corrupt_cache_is_replaced(self):
        db = self.root / "stock.db"
        server_file(db).write_text("{ not json", encoding="utf-8")
        ident = load_server_identity(db, DEVICE, machine="m1")
        self.assertEqual(ident.server_id, derive_server_id(DEVICE))
        self.assertEqual(
            json.loads(server_file(db).read_text(encoding="utf-8"))["server_id"],
            ident.server_id,
        )


class ServiceIdentityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / "stock.db")
        self.addCleanup(self.store.conn.close)

    def test_identity_survives_restart_and_reaches_discovery(self):
        first = MobileApp(self.store, root=self.root, port=0, tls=False)
        self.assertRegex(first.server_id, r"^[0-9a-f]{16}$")
        self.assertEqual(first.server_id, derive_server_id(self.store.device.device))
        self.assertEqual(first.server_name, server_name())
        self.assertEqual(first.discovery.server_id, first.server_id)
        self.assertEqual(first.discovery.name, first.server_name)
        self.assertEqual(first.discovery.instance, mdns_instance(first.server_id))
        self.assertEqual(first.discovery.scheme, "http")

        again = MobileApp(self.store, root=self.root, port=0, tls=False)
        self.assertEqual(again.server_id, first.server_id)

    def test_scheme_follows_tls_switch(self):
        app = MobileApp(self.store, root=self.root, port=0, tls=True)
        self.assertEqual(app.discovery.scheme, "https")


class PanelIdentityTest(unittest.TestCase):
    """面板上「这台：StockLoc-3f9ac1 · zjw」这一行：两台电脑靠它区分。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / "stock.db")
        self.service = MobileApp(self.store, root=self.root, port=0, tls=False)
        self.service.start()
        self.addCleanup(self._teardown)

    def _teardown(self):
        self.service.stop()
        self.store.conn.close()

    def _dialog(self):
        from stockloc.ui import mobile_dialog

        old = mobile_dialog._SERVICE
        mobile_dialog._SERVICE = self.service
        self.addCleanup(setattr, mobile_dialog, "_SERVICE", old)
        panel = mobile_dialog.MobileDialog(self.store)
        self.addCleanup(panel.deleteLater)
        return panel

    def test_panel_shows_server_id_and_instance(self):
        panel = self._dialog()
        text = panel.identity_label.text()
        self.assertIn(self.service.server_id, text)
        self.assertIn(f"StockLoc-{self.service.server_id[:6]}", text)
        self.assertIn(self.service.server_name, text)

    def test_panel_reports_instance_name_conflict(self):
        panel = self._dialog()
        discovery = self.service.discovery
        short = f"StockLoc-{self.service.server_id[:6]}"
        discovery._actual_name = f"{short}-2._stockloc._tcp.local."
        discovery._name_conflict = True
        panel._refresh_mdns()
        self.assertIn(f"{short}-2", panel.mdns_label.text())
        self.assertIn("实例名冲突", panel.mdns_label.text())
