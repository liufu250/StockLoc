"""BLE 工作进程：在无 Qt 的独立进程里跑 bleak（避免 WinRT/STA 冲突）。

用法：
  python ble_worker.py scan 6
  python ble_worker.py check <address> 10
  python ble_worker.py send <address> 30 [profile]   打印数据从 stdin 读，发完退出
  python ble_worker.py serve <address> 20 [profile]  常驻：连上后不断开，stdin 收 4 字节长度 + 数据

打印流程（serve）：
  任务前探活 → 按 MTU 分片快速写（无应答）+ 每 N 片带应答写入做流控 →
  等打印机的 dithering_finish 通知；发送中断时报告结果待确认，不盲目重发。

诊断行打到 stderr（JOB / WRITE / PROBE / RECONNECT / DRAIN / DONE），
父进程 printer_ble.py 把它们记到 data/print.log。分片、流控、重连都在这里，
不依赖 Qt，所以能脱离硬件用假 client 测试。
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from dataclasses import dataclass

WRITE_UUID = "0000ff02-0000-1000-8000-00805f9b34fb"
NOTIFY_UUID = "0000ff01-0000-1000-8000-00805f9b34fb"
LABEL_LEARN_COMMAND = b"\x1dsetp\x01\x1dsetL"

MIN_CHUNK = 20        # ATT 默认 MTU 23 的可写载荷
MAX_CHUNK = 180       # 汉印模块的接收缓冲按这个粒度最稳，再大收益很小
PROBE_TIMEOUT = 2.5   # 一次探活 ATT 往返的上限
WRITE_TIMEOUT = 3.0   # 单片带应答写入的上限，超时按掉线处理
RECONNECT_TIMEOUT = 10.0  # 重连单次尝试的超时
DISCONNECT_TIMEOUT = 3.0  # 连接失败后的清理上限，避免重连被断开操作卡住
SCAN_TIMEOUT = 3.0    # Windows 下建链前的短扫；避免 WinRT 按整个 timeout 扫
NOTIFY_TIMEOUT = 3.0  # 绑 finish 通知的上限，失败就按估算收尾
# 没有 finish 通知时按走纸吞吐估算收尾时间：203 dpi、每秒 25 mm 走纸、
# 每行 40 字节左右 ≈ 8 KB/s，钳在 0.3–3 秒。
DRAIN_BYTES_PER_SEC = 8000.0
DRAIN_MIN = 0.3
DRAIN_MAX = 3.0


class LinkLost(RuntimeError):
    """写入前发现链路已断（或安全的预连接重试失败）。"""


class PrintOutcomeUnknown(RuntimeError):
    """发送中断后无法判断打印机是否已接收部分或全部数据。"""


@dataclass(frozen=True)
class TransferProfile:
    """蓝牙写入参数的一个档位（设置里只暴露中文名，不暴露这些数字）。"""

    key: str
    chunk_cap: int      # 单片字节上限
    flush_bytes: int    # 每写多少字节来一次带应答写入（流控）
    drain_timeout: float  # 等 dithering_finish 的上限


PROFILES = {
    # HM-T260L 实测约 16 秒才回完成通知；三档都留足处理时间，收到就立即结束。
    # 20 字节一片 + 每 240 字节确认一次：完全不依赖 MTU 协商，最慢但最不容易断。
    "conservative": TransferProfile("conservative", MIN_CHUNK, 240, 30.0),
    # 按 MTU 分片，每 1 KB 确认一次：一张 13 KB 标签约 12 次往返，
    # 比全部分片带应答少一个数量级，又不会把 4–8 KB 一次性压进打印机缓冲。
    "balanced": TransferProfile("balanced", MAX_CHUNK, 1024, 30.0),
    # 每 4 KB 确认一次：信号好、打印机缓冲大时最快。
    "fast": TransferProfile("fast", MAX_CHUNK, 4096, 30.0),
}


def profile_for(key: str | None) -> TransferProfile:
    """按设置里的档位取参数，认不出的键回落到「均衡」。"""
    name = (key or "").strip().lower()
    return PROFILES.get(name, PROFILES["balanced"])


def chunk_size(mtu: int | None, profile: TransferProfile) -> int:
    """单片字节数 = MTU - 3，收敛在 [20, 档位上限]。

    mtu_size 取不到（返回 0/负数/异常）时退回 20 字节保守写，
    因为没协商过的链路上写得比 MTU 大，Windows 栈会拆包或者直接报错。
    """
    try:
        value = int(mtu)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        value = 0
    cap = max(MIN_CHUNK, profile.chunk_cap)
    if value <= MIN_CHUNK:
        return min(MIN_CHUNK, cap)
    return max(MIN_CHUNK, min(cap, value - 3))


def ack_interval(profile: TransferProfile, chunk: int) -> int:
    """每几片做一次带应答写入（至少 1，即每片都确认）。"""
    return max(1, int(round(profile.flush_bytes / max(1, chunk))))


def job_ack_interval(ack_every: int, total_chunks: int, ack_last: bool) -> int:
    """短任务也要在末片前至少有一次流控 ACK。"""
    interval = max(1, int(ack_every))
    if not ack_last and total_chunks > 1 and interval >= total_chunks:
        return total_chunks - 1
    return interval


def estimate_drain(payload_len: int) -> float:
    """没有通知能力时的收尾等待：按字节数估走纸时间。"""
    return min(DRAIN_MAX, max(DRAIN_MIN, payload_len / DRAIN_BYTES_PER_SEC))


def _diag(line: str) -> None:
    """结构化诊断 → stderr（父进程转存 data/print.log）。"""
    print(line, file=sys.stderr, flush=True)


def _one_line(exc: BaseException) -> str:
    return str(exc).replace("\n", " ")[:160]


def _ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


def _connected(client) -> bool:
    try:
        return bool(getattr(client, "is_connected", False))
    except Exception:  # noqa: BLE001 - 个别后端在断线后取属性会抛
        return False


def _read_mtu(client) -> int:
    """读协商后的 ATT MTU；取不到或不合理就返回 0（调用方退回 20 字节）。"""
    try:
        value = int(getattr(client, "mtu_size", 0) or 0)
    except Exception:  # noqa: BLE001 - WinRT 在会话关闭时会断言失败
        return 0
    return value if 23 <= value <= 517 else 0


def _supports_write_without_response(client, uuid: str) -> bool:
    """FF02 是否支持无应答写。

    汉印模块一般两种都支持；万一不支持，每片都带应答只是慢一点，
    比整包写完再报错要好。拿不到特征属性时按支持处理。
    """
    try:
        char = client.services.get_characteristic(uuid)
        props = {str(prop).lower() for prop in (char.properties or [])}
    except Exception:  # noqa: BLE001 - 查不到就按支持处理
        return True
    return not props or "write-without-response" in props


@dataclass(frozen=True)
class SendStats:
    chunks: int
    acked: int
    bytes: int
    elapsed_ms: int


async def send_payload(
    client,
    payload: bytes,
    *,
    chunk: int = MIN_CHUNK,
    ack_every: int = 1,
    ack_last: bool = True,
    write_uuid: str = WRITE_UUID,
    timeout: float = WRITE_TIMEOUT,
    diag=_diag,
) -> SendStats:
    """把整包数据分片写完。

    默认无应答写（write-without-response）走完每片，每 `ack_every` 片改用带应答写：
    那一次会真的等到打印机回 ACK，把栈里的发送队列排空，既能流控，又能较早发现
    「打印机已经收不下了」。

    HM-T260L 在开始处理最后一片数据时可能不返回 GATT ACK，
    所以普通打印可关闭 `ack_last`，改由 `dithering_finish` 做任务完成确认。
    """
    total = max(1, -(-len(payload) // max(1, chunk)))
    ack_every = job_ack_interval(ack_every, total, ack_last)
    started = time.perf_counter()
    acked = 0
    for index, start in enumerate(range(0, len(payload), chunk)):
        if not _connected(client):
            diag(f"WRITE fail at chunk {index}/{total} reason=disconnected")
            raise LinkLost(f"第 {index}/{total} 片写入前发现链路已断")
        last = start + chunk >= len(payload)
        periodic_ack = (index + 1) % max(1, ack_every) == 0
        ack = (last and ack_last) or (not last and periodic_ack)
        try:
            await asyncio.wait_for(
                client.write_gatt_char(
                    write_uuid, payload[start : start + chunk], response=ack
                ),
                timeout=timeout,
            )
        except TimeoutError:
            diag(f"WRITE fail at chunk {index}/{total} ack={int(ack)} reason=timeout")
            raise
        except Exception as exc:  # noqa: BLE001 - 交给上层决定是否重连
            diag(
                f"WRITE fail at chunk {index}/{total} ack={int(ack)} "
                f"err={type(exc).__name__}: {_one_line(exc)}"
            )
            raise
        if ack:
            acked += 1
    return SendStats(total, acked, len(payload), _ms(started))


async def _disconnect_failed_client(client) -> None:
    """尽力清理失败的连接，但绝不让 disconnect 无限拖住重试。"""
    try:
        await asyncio.wait_for(client.disconnect(), timeout=DISCONNECT_TIMEOUT)
    except Exception:  # noqa: BLE001 - 清理失败不应盖过原始连接错误
        pass


async def _bleak_connect(address: str, timeout: float, on_disconnect):
    import sys

    from bleak import BleakClient, BleakScanner

    target = address
    if sys.platform == "win32":
        # WinRT 后端拿到字符串地址时，会先按整个 timeout 扫一遍再连；
        # 打印机被别处占用、广播变稀时，实测光这一步就要 17 秒。
        # 先自己短扫拿设备对象；扫不到就构造只带地址的 BLEDevice，
        # 跳过第二次扫描直接按地址建链。
        from bleak.backends.device import BLEDevice

        scan_started = time.perf_counter()
        try:
            device = await BleakScanner.find_device_by_address(
                address, timeout=min(SCAN_TIMEOUT, timeout)
            )
        except Exception:  # noqa: BLE001 - 扫不到就按地址直连
            device = None
        _diag(
            f"SCAN {'found' if device else 'missing'} in {_ms(scan_started)}ms"
        )
        target = device or BLEDevice(address, "", None)

    # bleak 3.x 的断线回调只能从构造函数挂（set_disconnected_callback 已移除）。
    client = BleakClient(
        target,
        disconnected_callback=on_disconnect,
        timeout=timeout,
    )
    try:
        await asyncio.wait_for(client.connect(), timeout=timeout)
    except TimeoutError as exc:
        await _disconnect_failed_client(client)
        raise TimeoutError("蓝牙连接超时") from exc
    except BaseException:
        await _disconnect_failed_client(client)
        raise
    return client


class BlePrinter:
    """常驻 BLE 链路；任务前可安全重连，发送中断后绝不盲目整张重发。"""

    def __init__(
        self,
        address: str,
        *,
        timeout: float = 20.0,
        profile: str | TransferProfile = "balanced",
        connect=None,
        backoff: tuple[float, ...] = (0.4, 1.0, 2.0),
        sleep=None,
        diag=_diag,
    ) -> None:
        self.address = address
        self.timeout = timeout
        self.profile = (
            profile if isinstance(profile, TransferProfile) else profile_for(profile)
        )
        self._connect = connect or _bleak_connect
        self._backoff = tuple(backoff)
        self._sleep = sleep or asyncio.sleep
        self._diag = diag

        self.client = None
        self.mtu = 0
        self.chunk = MIN_CHUNK
        self.ack_every = 1
        self.has_notify = False
        self.can_write_fast = True
        self._probe_supported = True
        self._done: asyncio.Event | None = None
        self._notify_handler = None
        self._notify_diagnostic_count = 0

    # ---------------- 对外 ----------------
    async def connect(self) -> None:
        """建链、读 MTU、绑通知。重连也走这里，所以通知一定会重新挂上。"""
        started = time.perf_counter()
        client = await self._connect(self.address, self.timeout, self._on_disconnect)
        link_ms = _ms(started)
        if not _connected(client):
            raise RuntimeError("BLE 连接失败")
        self.client = client
        self.mtu = _read_mtu(client)
        self.chunk = chunk_size(self.mtu, self.profile)
        self.can_write_fast = _supports_write_without_response(client, WRITE_UUID)
        self.ack_every = (
            ack_interval(self.profile, self.chunk) if self.can_write_fast else 1
        )
        if self._done is None:
            self._done = asyncio.Event()
        self._done.clear()
        await self._bind_notify(client)
        self._diag(
            f"CONNECT ok mtu={self.mtu} chunk={self.chunk} "
            f"ack_every={self.ack_every} fast={int(self.can_write_fast)} "
            f"notify={int(self.has_notify)} in {_ms(started)}ms "
            f"(link={link_ms}ms setup={_ms(started) - link_ms}ms)"
        )

    async def close(self) -> None:
        client, self.client = self.client, None
        self.has_notify = False
        if client is None:
            return
        try:
            if self._notify_handler is not None:
                await asyncio.wait_for(
                    client.stop_notify(NOTIFY_UUID), timeout=NOTIFY_TIMEOUT
                )
        except Exception:  # noqa: BLE001 - 已经断了就没什么可停的
            pass
        self._notify_handler = None
        try:
            await asyncio.wait_for(client.disconnect(), timeout=NOTIFY_TIMEOUT)
        except Exception:  # noqa: BLE001
            pass

    async def print_job(
        self,
        payload: bytes,
        *,
        index: int = 1,
        on_sent=None,
    ) -> str:
        """发送一个任务。发送中断时结果不确定，不自动重发以免重复出纸。"""
        if not payload:
            raise ValueError("空打印数据")
        # 此处尚未发送任务数据，预检失败可以安全地重连。
        await self._ensure_link()
        started = time.perf_counter()
        if self._done is not None:
            self._done.clear()
        ack_last = not self.can_write_fast
        total_chunks = max(1, -(-len(payload) // max(1, self.chunk)))
        job_ack_every = job_ack_interval(
            self.ack_every, total_chunks, ack_last
        )
        self._notify_diagnostic_count = 0
        self._diag(
            f"JOB start n={index} bytes={len(payload)} mtu={self.mtu} "
            f"chunk={self.chunk} ack_every={job_ack_every} attempt=0"
        )
        try:
            stats = await send_payload(
                self.client,
                payload,
                chunk=self.chunk,
                ack_every=job_ack_every,
                # 打印机开始处理最后一片时可能不回 GATT ACK；
                # 任务完成由 dithering_finish 通知确认。
                ack_last=ack_last,
                diag=self._diag,
            )
        except Exception as exc:  # noqa: BLE001 - 写入超时可能发生在打印机已接收之后
            self._diag(
                f"JOB outcome unknown n={index} err={type(exc).__name__}: {_one_line(exc)}"
            )
            raise PrintOutcomeUnknown(
                "蓝牙发送中断，打印结果无法确认；为避免重复出纸，程序未自动重发。"
                "请先检查打印机和标签纸，确认未出纸后再手动打印。"
            ) from exc

        if on_sent is not None:
            on_sent()
        drain = await self._drain(payload)
        self._diag(
            f"DONE n={index} elapsed={_ms(started)}ms chunks={stats.chunks} "
            f"acked={stats.acked} drain={drain} attempt=0"
        )
        return drain

    async def learn_label(self) -> SendStats:
        """按汉印协议执行打印机侧检查纸张；不发送打印位图。"""
        await self._ensure_link()
        if self.client is None:
            raise LinkLost("蓝牙连接已断开")
        self._diag("LABEL_LEARN start")
        try:
            stats = await send_payload(
                self.client,
                LABEL_LEARN_COMMAND,
                chunk=self.chunk,
                ack_every=1,
                ack_last=True,
                diag=self._diag,
            )
        except Exception as exc:  # noqa: BLE001 - 命令可能已被打印机接收
            self._diag(
                f"LABEL_LEARN outcome unknown err={type(exc).__name__}: {_one_line(exc)}"
            )
            raise RuntimeError(
                "检查纸张指令发送结果无法确认；请先观察打印机，不要立即重复检查。"
            ) from exc
        self._diag(f"LABEL_LEARN sent bytes={stats.bytes}")
        return stats

    # ---------------- 内部 ----------------
    def _on_disconnect(self, _client) -> None:
        # 只做记录：真正的判定在每片写入前的 is_connected 检查里。
        self._diag("LINK lost")

    def _on_notify(self, _char, data) -> None:
        raw = bytes(data)
        if b"dithering_finish" in raw:
            self._diag(f"NOTIFY finish bytes={len(raw)}")
            if self._done is not None:
                self._done.set()
        elif self._done is not None and self._notify_diagnostic_count < 4:
            self._notify_diagnostic_count += 1
            self._diag(
                f"NOTIFY other n={self._notify_diagnostic_count} "
                f"bytes={len(raw)} hex={raw[:32].hex()}"
            )

    async def _bind_notify(self, client) -> None:
        self._notify_handler = self._on_notify
        try:
            await asyncio.wait_for(
                client.start_notify(NOTIFY_UUID, self._notify_handler),
                timeout=NOTIFY_TIMEOUT,
            )
            self.has_notify = True
        except Exception as exc:  # noqa: BLE001 - 没有通知也能打印，只是收尾靠估算
            self.has_notify = False
            self._diag(f"NOTIFY fail err={type(exc).__name__}: {_one_line(exc)}")

    async def _ensure_link(self) -> None:
        """任务前预检：链路活着就复用，死了先重连再开打。"""
        if self.client is not None and _connected(self.client):
            if await self._probe(self.client):
                return
            self._diag("PROBE fail")
        await self._reconnect()

    async def _probe(self, client) -> bool:
        """0 长度写：走真实数据通道完成一次 ATT 往返，但不给打印机追加字节。"""
        if not self._probe_supported:
            return _connected(client)
        try:
            await asyncio.wait_for(
                client.write_gatt_char(WRITE_UUID, b"", response=True),
                timeout=PROBE_TIMEOUT,
            )
            return True
        except TimeoutError:
            return False
        except Exception:  # noqa: BLE001 - 设备/栈不接受空写，不代表链路断了
            self._probe_supported = False
            self._diag("PROBE unsupported")
            return _connected(client)

    async def _reconnect(self) -> None:
        """指数退避重连；每次都重新 start_notify（见 connect）。"""
        attempts = max(1, len(self._backoff))
        started = time.perf_counter()
        self._diag(f"RECONNECT start tries={attempts}")
        await self.close()
        # 重连不必等满首次连接的 20 秒：试三次都连不上就让用户早点看到结果。
        self.timeout = min(self.timeout, RECONNECT_TIMEOUT)
        last: Exception | None = None
        for attempt in range(1, attempts + 1):
            delay = self._backoff[attempt - 1] if self._backoff else 0.0
            if delay:
                await self._sleep(delay)
            try:
                await self.connect()
                self._diag(
                    f"RECONNECT ok in {_ms(started)}ms attempt={attempt}"
                )
                return
            except Exception as exc:  # noqa: BLE001 - 退避后继续试
                last = exc
                self._diag(
                    f"RECONNECT fail attempt={attempt} "
                    f"err={type(exc).__name__}: {_one_line(exc)}"
                )
        raise LinkLost(f"重连失败（{attempts} 次）：{last}")

    async def _drain(self, payload: bytes) -> str:
        """收尾：等 dithering_finish；没有通知能力按字节数估走纸时间。"""
        if not self.has_notify or self._done is None:
            wait = estimate_drain(len(payload))
            await self._sleep(wait)
            return f"estimate:{wait:.2f}s"
        try:
            await asyncio.wait_for(self._done.wait(), timeout=self.profile.drain_timeout)
            return "notify"
        except TimeoutError:
            self._diag(f"DRAIN no finish in {self.profile.drain_timeout:.0f}s")
            return f"timeout:{self.profile.drain_timeout:.0f}s"


async def scan(timeout: float) -> list[tuple[str, str, int]]:
    from bleak import BleakScanner

    found = await BleakScanner.discover(timeout=timeout, return_adv=True)
    items = [
        (dev.address, dev.name or "", int(adv.rssi))
        for dev, adv in found.values()
        if dev.name
    ]
    return sorted(items, key=lambda item: -item[2])


async def check(address: str, timeout: float) -> None:
    from bleak import BleakClient

    async with BleakClient(address, timeout=timeout) as client:
        if not client.is_connected:
            raise RuntimeError("BLE 连接失败")


async def send(address: str, timeout: float, payload: bytes, profile: str) -> None:
    printer = BlePrinter(address, timeout=timeout, profile=profile)
    try:
        await printer.connect()
        await printer.print_job(payload)
    finally:
        await printer.close()


async def learn_label(address: str, timeout: float, profile: str) -> None:
    """发送一次检查纸张命令；打印机可能自动走出若干张空白标签。"""
    printer = BlePrinter(address, timeout=timeout, profile=profile)
    try:
        await printer.connect()
        await printer.learn_label()
        print("LABEL_LEARN_SENT", flush=True)
    finally:
        await printer.close()


async def serve(address: str, timeout: float, profile: str = "balanced") -> None:
    """常驻模式：连接只建立一次，打印任务从 stdin 连续读，掉线自动重连。"""
    printer = BlePrinter(address, timeout=timeout, profile=profile)
    loop = asyncio.get_running_loop()
    index = 0
    try:
        await printer.connect()
        print("READY", flush=True)

        while True:
            header = await loop.run_in_executor(None, sys.stdin.buffer.read, 4)
            if len(header) != 4:
                break
            size = int.from_bytes(header, "big")
            if size <= 0 or size > 20_000_000:
                raise RuntimeError("无效的打印任务长度")
            payload = await loop.run_in_executor(None, sys.stdin.buffer.read, size)
            if len(payload) != size:
                break

            index += 1
            try:
                drain = await printer.print_job(
                    payload,
                    index=index,
                    # 数据发完、打印机开始走纸：UI 只更新状态，不能提前解锁。
                    on_sent=lambda: print("SENT", flush=True),
                )
            except LinkLost as exc:
                print(f"NOT_SENT {exc}".replace("\n", " "), flush=True)
                return
            except PrintOutcomeUnknown as exc:
                print(f"ERROR {exc}".replace("\n", " "), flush=True)
                return
            except Exception as exc:  # noqa: BLE001 - 交给父进程显示
                print(f"ERROR {type(exc).__name__}: {exc}".replace("\n", " "), flush=True)
                return
            # 只有打印机发出完成通知才报告已打印；估算收尾无法证明实际出纸。
            print("DONE" if drain == "notify" else "UNCERTAIN", flush=True)
    finally:
        await printer.close()


def _utf8_stdio() -> None:
    """stdout/stderr 固定 UTF-8。

    Windows 下管道默认用 gbk，父进程按 UTF-8 解析，中文诊断行会整行乱码。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def main() -> int:
    _utf8_stdio()
    if len(sys.argv) < 2:
        print("missing mode", file=sys.stderr)
        return 2
    mode = sys.argv[1]
    if mode == "serve":
        address = sys.argv[2]
        timeout = float(sys.argv[3]) if len(sys.argv) > 3 else 20.0
        profile = sys.argv[4] if len(sys.argv) > 4 else "balanced"
        try:
            asyncio.run(serve(address, timeout, profile))
        except Exception as exc:  # noqa: BLE001 - 父进程按行读取
            print(f"ERROR {type(exc).__name__}: {exc}".replace("\n", " "), flush=True)
            return 1
        return 0

    try:
        if mode == "scan":
            timeout = float(sys.argv[2]) if len(sys.argv) > 2 else 6.0
            print(json.dumps(asyncio.run(scan(timeout))))
        elif mode == "check":
            address = sys.argv[2]
            timeout = float(sys.argv[3]) if len(sys.argv) > 3 else 10.0
            asyncio.run(asyncio.wait_for(check(address, timeout), timeout=timeout + 5))
            print("ok")
        elif mode == "send":
            address = sys.argv[2]
            timeout = float(sys.argv[3]) if len(sys.argv) > 3 else 30.0
            profile = sys.argv[4] if len(sys.argv) > 4 else "balanced"
            payload = sys.stdin.buffer.read()
            asyncio.run(
                asyncio.wait_for(
                    send(address, timeout, payload, profile),
                    timeout=timeout + profile_for(profile).drain_timeout + 10,
                )
            )
            print("ok")
        elif mode == "learn-label":
            address = sys.argv[2]
            timeout = float(sys.argv[3]) if len(sys.argv) > 3 else 20.0
            profile = sys.argv[4] if len(sys.argv) > 4 else "balanced"
            asyncio.run(
                asyncio.wait_for(
                    learn_label(address, timeout, profile),
                    timeout=(
                        timeout
                        + 3
                        * (
                            RECONNECT_TIMEOUT
                            + SCAN_TIMEOUT
                            + NOTIFY_TIMEOUT
                            + DISCONNECT_TIMEOUT
                        )
                        + WRITE_TIMEOUT
                        + 10
                    ),
                )
            )
        else:
            print("unknown mode", file=sys.stderr)
            return 2
    except Exception as exc:  # noqa: BLE001 - 交给父进程显示
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
