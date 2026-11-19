"""蓝牙打印的分片 / 流控 / 断线重连测试（假 client，不需要真机）。

真机验证见交付说明；这里覆盖的是「不接打印机也能确定对错」的部分：
MTU → 分片长度、哪些片带应答、中途掉线整张重发、重连后重新挂通知、
任务前探活失败先重连、没有通知能力时按字节估收尾时间。
"""

from __future__ import annotations

try:  # 无头 + 禁弹窗（tests/support.py）：discover 与 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import asyncio
import time
import unittest

from stockloc.ui import ble_worker
from stockloc.ui.ble_worker import (
    MIN_CHUNK,
    PROFILES,
    BlePrinter,
    chunk_size,
    estimate_drain,
    profile_for,
    send_payload,
)


def _quiet(_line: str) -> None:
    pass


class _FakeChar:
    def __init__(self, props) -> None:
        self.properties = list(props)


class _FakeServices:
    def __init__(self, props) -> None:
        self._props = props

    def get_characteristic(self, _uuid):
        return _FakeChar(self._props)


class FakeClient:
    """记录每次 write 的长度和 response 标志；可脚本化掉线与探活失败。"""

    def __init__(
        self,
        *,
        mtu: int = 185,
        drop_after: int | None = None,
        probe_error: Exception | None = None,
        notify_error: Exception | None = None,
        finish_bytes: int | None = None,
        write_props: list[str] | None = None,
    ) -> None:
        self.mtu_size = mtu
        self.is_connected = True
        self.drop_after = drop_after          # 累计写到这么多字节后模拟掉线
        self.probe_error = probe_error
        self.notify_error = notify_error
        self.finish_bytes = finish_bytes      # 累计写到这么多字节时发 dithering_finish
        if write_props is not None:
            self.services = _FakeServices(write_props)
        self.writes: list[tuple[int, bool]] = []
        self.offsets: list[int] = []          # 每次写入在整包里的偏移
        self.written = 0
        self.probes = 0
        self.notify_binds = 0
        self.disconnect_calls = 0
        self.handler = None
        self._notify = None

    async def start_notify(self, _uuid, callback) -> None:
        if self.notify_error is not None:
            raise self.notify_error
        self.notify_binds += 1
        self._notify = callback

    async def stop_notify(self, _uuid) -> None:
        self._notify = None

    async def disconnect(self) -> None:
        self.disconnect_calls += 1
        self.is_connected = False

    async def write_gatt_char(self, _uuid, data, response: bool = False) -> None:
        data = bytes(data)
        if not data:
            # 0 长度写 = 任务前探活：走真实通道但不给打印机追加字节
            self.probes += 1
            if self.probe_error is not None:
                raise self.probe_error
            return
        if not self.is_connected:
            raise OSError("Not connected")
        if self.drop_after is not None and self.written >= self.drop_after:
            self.is_connected = False
            raise OSError("远端关闭链路")
        self.writes.append((len(data), bool(response)))
        self.offsets.append(self.written)
        self.written += len(data)
        if (
            self.finish_bytes is not None
            and self._notify is not None
            and self.written >= self.finish_bytes
        ):
            self._notify(None, bytearray(b"dithering_finish"))


class ScriptedConnector:
    """按顺序发放假 client；发完还连就把「连不上」抛出来。"""

    def __init__(self, clients) -> None:
        self._clients = list(clients)
        self.calls = 0

    async def __call__(self, _address, _timeout, on_disconnect):
        self.calls += 1
        if not self._clients:
            raise ConnectionError("连不上")
        client = self._clients.pop(0)
        client.handler = on_disconnect
        return client


class Sleeper:
    """记录被要求等多久；避免测试真的睡。"""

    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, delay: float) -> None:
        self.calls.append(delay)


class ChunkPlanTest(unittest.TestCase):
    def test_balanced_follows_mtu(self):
        self.assertEqual(chunk_size(23, PROFILES["balanced"]), 20)
        self.assertEqual(chunk_size(185, PROFILES["balanced"]), 180)
        self.assertEqual(chunk_size(100, PROFILES["balanced"]), 97)
        self.assertEqual(chunk_size(247, PROFILES["balanced"]), 180)

    def test_missing_or_bogus_mtu_falls_back_to_20(self):
        for mtu in (0, -8, None, "x"):
            self.assertEqual(chunk_size(mtu, PROFILES["balanced"]), MIN_CHUNK)

    def test_conservative_ignores_mtu(self):
        self.assertEqual(chunk_size(247, PROFILES["conservative"]), MIN_CHUNK)

    def test_profile_falls_back_to_balanced(self):
        self.assertIs(profile_for("fast"), PROFILES["fast"])
        self.assertIs(profile_for("没这个档"), PROFILES["balanced"])
        self.assertIs(profile_for(None), PROFILES["balanced"])

    def test_estimate_drain_is_bounded(self):
        self.assertAlmostEqual(estimate_drain(0), 0.3)
        self.assertAlmostEqual(estimate_drain(4000), 0.5)
        self.assertAlmostEqual(estimate_drain(10**6), 3.0)

    def test_ack_interval_trades_round_trips_for_safety(self):
        # 保守档每 240 字节确认一次；均衡档每 1 KB；都是「多久排空一次发送队列」
        self.assertEqual(ble_worker.ack_interval(PROFILES["conservative"], 20), 12)
        self.assertEqual(ble_worker.ack_interval(PROFILES["balanced"], 180), 6)
        self.assertEqual(ble_worker.ack_interval(PROFILES["balanced"], 20), 51)


class JobBudgetTest(unittest.TestCase):
    def test_budget_covers_retries_and_grows_with_payload(self):
        from stockloc.ui.printer_ble import _job_budget_ms

        small = _job_budget_ms(200)
        big = _job_budget_ms(13000)
        self.assertLess(small, big)
        # 以前固定 30 秒：写大图时进程会在正写着的时候被父进程杀掉
        self.assertGreater(big, 60000)


def _pump(app, seconds: float) -> None:
    """跑一会儿 Qt 事件循环（子进程信号和定时器都靠它投递）。"""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)


class SessionProtocolTest(unittest.TestCase):
    """父进程的 SENT / RETRY 行处理：发完就解锁，不等走纸。"""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtCore import QCoreApplication

        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def setUp(self):
        import logging

        import stockloc.ui.printer_ble as pb

        self.pb = pb
        self.old_logger = pb._LOGGER
        pb._LOGGER = logging.getLogger("tests.ble.protocol")
        self.session = pb.BleSession()

    def tearDown(self):
        self.session.close()
        self.pb._LOGGER = self.old_logger

    def test_sent_unlocks_before_drain(self):
        finished: list[tuple[bool, str]] = []
        self.session.job_finished.connect(
            lambda ok, message: finished.append((ok, message))
        )
        self.session._job_busy = True
        self.session._retries = 0

        self.session._handle_stdout("SENT")

        self.assertFalse(self.session._job_busy)
        self.assertEqual(finished, [(True, "已发送，打印机走纸中")])

    def test_sent_reports_retries(self):
        finished: list[tuple[bool, str]] = []
        self.session.job_finished.connect(
            lambda ok, message: finished.append((ok, message))
        )
        self.session._job_busy = True
        self.session._retries = 2

        self.session._handle_stdout("SENT")

        self.assertIn("重连 2 次", finished[0][1])

    def test_retry_line_updates_ui_counter(self):
        retries: list[int] = []
        self.session.job_retry.connect(retries.append)
        self.session._job_busy = True

        self.session._handle_stdout("RETRY 1")
        self.session._handle_stdout("RETRY 2")

        self.assertEqual(retries, [1, 2])


class ProcessRaceTest(unittest.TestCase):
    """重启 worker 时，旧进程迟到的 finished 不能把新会话打成失败。"""

    def test_restart_ignores_previous_process_exit(self):
        import logging
        import sys

        from PySide6.QtCore import QCoreApplication

        import stockloc.ui.printer_ble as pb

        app = QCoreApplication.instance() or QCoreApplication([])
        stub = [
            sys.executable,
            "-c",
            "import time\nprint('READY', flush=True)\ntime.sleep(30)",
        ]
        old_command, old_logger = pb._worker_command, pb._LOGGER
        pb._worker_command = lambda _args: list(stub)
        pb._LOGGER = logging.getLogger("tests.ble.print")  # 不往 data/print.log 写
        session = pb.BleSession()
        try:
            session._start("AA:BB")
            _pump(app, 0.5)
            self.assertTrue(session._ready)
            first = session._proc

            session._start("AA:BB")  # 重启：旧进程被 kill，新进程接手
            _pump(app, 0.8)          # 旧进程的 finished 在这段时间里投递
            self.assertIsNotNone(session._proc)
            self.assertIsNot(session._proc, first)
            self.assertTrue(session._ready)  # 新会话没被旧信号打掉
        finally:
            session.close()
            pb._worker_command, pb._LOGGER = old_command, old_logger


class WindowsConnectTest(unittest.IsolatedAsyncioTestCase):
    """WinRT 的字符串地址会先扫满 timeout；建链前先短扫，扫不到就按地址直连。"""

    def setUp(self):
        import sys
        from unittest.mock import patch

        if sys.platform != "win32":
            self.skipTest("只有 Windows 的 bleak 后端会先扫描")
        quiet = patch.object(ble_worker, "_diag", lambda _line: None)
        quiet.start()
        self.addCleanup(quiet.stop)

    async def test_found_device_is_passed_to_client(self):
        from unittest.mock import AsyncMock, patch

        import bleak
        from bleak.backends.device import BLEDevice

        device = BLEDevice("AA:BB:CC:DD:EE:FF", "printer", None)
        created = {}

        class FakeClient:
            def __init__(self, target, **kwargs):
                created["target"] = target
                created["kwargs"] = kwargs

            async def connect(self):
                created["connected"] = True

            async def disconnect(self):
                pass

        with patch.object(
            bleak.BleakScanner,
            "find_device_by_address",
            AsyncMock(return_value=device),
        ), patch.object(bleak, "BleakClient", FakeClient):
            client = await ble_worker._bleak_connect(
                "AA:BB:CC:DD:EE:FF", 5.0, lambda _client: None
            )

        self.assertIs(created["target"], device)
        self.assertTrue(created["connected"])
        self.assertIsInstance(client, FakeClient)

    async def test_missing_device_skips_winrt_rescan(self):
        from unittest.mock import AsyncMock, patch

        import bleak
        from bleak.backends.device import BLEDevice

        created = {}

        class FakeClient:
            def __init__(self, target, **kwargs):
                created["target"] = target

            async def connect(self):
                pass

            async def disconnect(self):
                pass

        with patch.object(
            bleak.BleakScanner,
            "find_device_by_address",
            AsyncMock(return_value=None),
        ), patch.object(bleak, "BleakClient", FakeClient):
            await ble_worker._bleak_connect(
                "AA:BB:CC:DD:EE:FF", 5.0, lambda _client: None
            )

        target = created["target"]
        self.assertIsInstance(target, BLEDevice)
        self.assertEqual(target.address, "AA:BB:CC:DD:EE:FF")

    async def test_connect_timeout_is_bounded(self):
        from unittest.mock import AsyncMock, patch

        import bleak

        disconnected = []

        class HangingClient:
            def __init__(self, _target, **_kwargs):
                pass

            async def connect(self):
                await asyncio.sleep(5)

            async def disconnect(self):
                disconnected.append(1)

        with patch.object(
            bleak.BleakScanner,
            "find_device_by_address",
            AsyncMock(return_value=None),
        ), patch.object(bleak, "BleakClient", HangingClient):
            with self.assertRaisesRegex(TimeoutError, "蓝牙连接超时"):
                await ble_worker._bleak_connect(
                    "AA:BB:CC:DD:EE:FF", 0.01, lambda _client: None
                )

        self.assertEqual(disconnected, [1])


class CleanErrorTest(unittest.TestCase):
    def test_radio_off_has_actionable_message(self):
        from stockloc.ui.printer_ble import _clean_error

        message = _clean_error("Bluetooth radio is not powered on")
        self.assertIn("蓝牙未开启", message)

    def test_not_found_and_unreachable_are_explained(self):
        from stockloc.ui.printer_ble import _clean_error

        self.assertIn("找不到打印机", _clean_error("Device with address AA was not found"))
        self.assertIn("不可达", _clean_error("Unreachable"))


class SendPayloadTest(unittest.IsolatedAsyncioTestCase):
    async def test_mtu_23_sends_20_byte_chunks(self):
        client = FakeClient(mtu=23)
        stats = await send_payload(
            client, bytes(130), chunk=20, ack_every=3, diag=_quiet
        )
        self.assertEqual(stats.chunks, 7)
        lengths = [length for length, _ in client.writes]
        self.assertEqual(lengths[:6], [20] * 6)
        self.assertEqual(lengths[-1], 10)  # 最后一片按剩余字节收尾
        self.assertEqual(sum(lengths), 130)

    async def test_only_flow_control_chunks_are_acked(self):
        client = FakeClient()
        await send_payload(
            client, bytes(1800), chunk=180, ack_every=6, diag=_quiet
        )
        self.assertEqual(
            [response for _, response in client.writes],
            [False] * 5 + [True] + [False] * 3 + [True],
        )

    async def test_dead_link_before_chunk_raises_linklost(self):
        client = FakeClient()
        client.is_connected = False
        with self.assertRaises(ble_worker.LinkLost):
            await send_payload(client, bytes(100), chunk=20, ack_every=2, diag=_quiet)
        self.assertEqual(client.writes, [])


class PrinterSessionTest(unittest.IsolatedAsyncioTestCase):
    def _printer(self, clients, *, diag=_quiet, profile="balanced"):
        connector = ScriptedConnector(clients)
        sleeper = Sleeper()
        printer = BlePrinter(
            "AA:BB:CC:DD:EE:FF",
            profile=profile,
            connect=connector,
            backoff=(0, 0, 0),
            sleep=sleeper,
            diag=diag,
        )
        return printer, connector, sleeper

    async def test_job_uses_mtu_chunks(self):
        client = FakeClient(mtu=23, finish_bytes=100)
        printer, _connector, _sleeper = self._printer([client])
        await printer.connect()
        await printer.print_job(bytes(100))
        self.assertEqual(printer.chunk, 20)
        self.assertEqual({length for length, _ in client.writes}, {20})

    async def test_mid_job_disconnect_resends_whole_job(self):
        first = FakeClient(mtu=185, drop_after=360)  # 第 3 片时掉线
        second = FakeClient(mtu=185, finish_bytes=1800)
        printer, connector, _sleeper = self._printer([first, second])
        await printer.connect()
        retries: list[int] = []
        await printer.print_job(
            bytes(range(256)) * 7 + bytes(8),  # 1800 字节 = 10 片
            index=1,
            on_retry=lambda n, _exc: retries.append(n),
        )
        self.assertEqual(connector.calls, 2)
        self.assertEqual(first.written, 360)          # 旧链路只写出了 2 片
        self.assertEqual(second.offsets[0], 0)        # 从第 0 字节整张重发
        self.assertEqual(second.written, 1800)
        self.assertEqual(retries, [1])

    async def test_reconnect_rebinds_notify(self):
        first = FakeClient(mtu=185, drop_after=0)
        second = FakeClient(mtu=185, finish_bytes=200)
        printer, _connector, _sleeper = self._printer([first, second])
        await printer.connect()
        await printer.print_job(bytes(200))
        self.assertEqual(second.notify_binds, 1)      # 新链路重新 start_notify
        self.assertTrue(printer.has_notify)

    async def test_preflight_failure_reconnects_before_printing(self):
        first = FakeClient(mtu=185, probe_error=TimeoutError())
        second = FakeClient(mtu=185, finish_bytes=200)
        printer, connector, _sleeper = self._printer([first, second])
        await printer.connect()
        await printer.print_job(bytes(200))
        self.assertEqual(first.writes, [])            # 一片都没往死链路写
        self.assertEqual(connector.calls, 2)
        self.assertEqual(second.written, 200)

    async def test_unsupported_probe_keeps_link(self):
        client = FakeClient(
            mtu=185, probe_error=ValueError("empty write"), finish_bytes=200
        )
        printer, connector, _sleeper = self._printer([client])
        await printer.connect()
        await printer.print_job(bytes(200))
        self.assertEqual(connector.calls, 1)          # 不是链路问题，不重连
        self.assertEqual(client.written, 200)

    async def test_write_only_with_response_acks_every_chunk(self):
        # FF02 只支持带应答写时退化成每片确认，不会整包写完才报错
        client = FakeClient(
            mtu=185, finish_bytes=360, write_props=["write", "notify"]
        )
        printer, _connector, _sleeper = self._printer([client])
        await printer.connect()
        self.assertFalse(printer.can_write_fast)
        await printer.print_job(bytes(360))
        self.assertEqual({ack for _, ack in client.writes}, {True})

    async def test_notify_finish_replaces_fixed_sleep(self):
        client = FakeClient(mtu=185, finish_bytes=1800)
        printer, _connector, sleeper = self._printer([client])
        await printer.connect()
        await printer.print_job(bytes(1800))
        self.assertEqual(sleeper.calls, [])           # 收到 finish 就不再固定等 1 秒

    async def test_no_notify_uses_estimate(self):
        client = FakeClient(mtu=185, notify_error=RuntimeError("不支持通知"))
        printer, _connector, sleeper = self._printer([client])
        await printer.connect()
        self.assertFalse(printer.has_notify)
        await printer.print_job(bytes(4000))
        self.assertEqual(len(sleeper.calls), 1)
        self.assertAlmostEqual(sleeper.calls[0], 0.5, places=3)

    async def test_hanging_notify_bind_does_not_block_print(self):
        class HangingNotifyClient(FakeClient):
            async def start_notify(self, _uuid, _callback) -> None:
                await asyncio.sleep(5)

        client = HangingNotifyClient(mtu=185)
        printer, _connector, sleeper = self._printer([client])
        original = ble_worker.NOTIFY_TIMEOUT
        ble_worker.NOTIFY_TIMEOUT = 0.01
        try:
            await printer.connect()
            self.assertFalse(printer.has_notify)
            await printer.print_job(bytes(100))
        finally:
            ble_worker.NOTIFY_TIMEOUT = original
        self.assertEqual(len(sleeper.calls), 1)  # 退回按字节估收尾

    async def test_on_sent_fires_before_drain(self):
        client = FakeClient(mtu=185, finish_bytes=100)
        printer, _connector, _sleeper = self._printer([client])
        await printer.connect()
        events: list[str] = []
        await printer.print_job(
            bytes(100),
            on_sent=lambda: events.append("sent"),
        )
        self.assertEqual(events, ["sent"])

    async def test_second_job_reuses_link(self):
        client = FakeClient(mtu=185, finish_bytes=100)
        printer, connector, _sleeper = self._printer([client])
        await printer.connect()
        await printer.print_job(bytes(100), index=1)
        client.written = 0                            # 第二张重新计 finish 阈值
        await printer.print_job(bytes(100), index=2)
        self.assertEqual(connector.calls, 1)          # 连续打印不重新建连

    async def test_retries_are_bounded(self):
        clients = [FakeClient(mtu=185, drop_after=0) for _ in range(4)]
        printer, connector, _sleeper = self._printer(clients)
        await printer.connect()
        with self.assertRaises(OSError):
            await printer.print_job(bytes(200))
        self.assertEqual(connector.calls, 4)          # 首次 + 3 次重连，然后放弃

    async def test_reconnect_exhausted_raises_linklost(self):
        printer, connector, _sleeper = self._printer([])
        with self.assertRaises(ble_worker.LinkLost):
            await printer.print_job(bytes(100))
        self.assertEqual(connector.calls, 3)

    async def test_diagnostics_are_structured(self):
        lines: list[str] = []
        first = FakeClient(mtu=23, drop_after=40)
        second = FakeClient(mtu=185, finish_bytes=100)
        printer, _connector, _sleeper = self._printer([first, second], diag=lines.append)
        await printer.connect()
        await printer.print_job(bytes(100), index=2)
        text = "\n".join(lines)
        for token in (
            "CONNECT ok mtu=23 chunk=20",
            "JOB start n=2 bytes=100 mtu=23 chunk=20",
            "WRITE fail at chunk 2/5",
            "RETRY n=2 attempt=1",
            "RECONNECT ok in",
            "CONNECT ok mtu=185 chunk=180",
            "DONE n=2",
        ):
            self.assertIn(token, text)


if __name__ == "__main__":
    unittest.main()
