"""汉印 BLE 打印：FF00 服务，FF02 写入、FF01/FF03 状态通知。

bleak 的 WinRT 后端不能在 Qt 的 GUI 线程里跑（STA 回调冲突），
所以扫描/检测/打印都交给一个无 Qt 的子进程 `ble_worker.py`。

打印使用常驻的 `serve` 模式：连接只建立一次，连续打印不再反复连/断。
分片、流控、断线重连都在 worker 里（见 ble_worker.BlePrinter），
这里只负责进程生命周期、任务投递和把 worker 的诊断行写进 data/print.log。
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QSettings, QThread, QTimer, Signal

from .ble_worker import (
    DISCONNECT_TIMEOUT,
    NOTIFY_TIMEOUT,
    PROFILES,
    RECONNECT_TIMEOUT,
    SCAN_TIMEOUT,
    WRITE_TIMEOUT,
)

WORKER = Path(__file__).with_name("ble_worker.py")
CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
_SESSION: "BleSession | None" = None

BLE_CONNECT_TIMEOUT = 20.0
UNCERTAIN_RETRY_GUARD_SECONDS = 30.0
PAPER_CHECK_ATTEMPTS = 3
# 设置里只给三档中文名，具体数字在 ble_worker.PROFILES 里。
BLE_PROFILE_CHOICES = (
    ("conservative", "保守（20 字节一片，最不容易断）"),
    ("balanced", "均衡（按 MTU 分片，默认）"),
    ("fast", "快速（信号好时最快）"),
)
BLE_PROFILE_KEYS = tuple(key for key, _label in BLE_PROFILE_CHOICES)

# worker 打到 stderr 的结构化诊断行前缀（其余 stderr 留着当错误信息）。
_DIAG_PREFIXES = (
    "SCAN ",
    "JOB ",
    "WRITE ",
    "PROBE ",
    "RECONNECT ",
    "CONNECT ",
    "NOTIFY ",
    "DRAIN ",
    "DONE ",
    "LINK ",
    "LABEL_LEARN ",
    "GIVEUP ",
)

_LOGGER: logging.Logger | None = None


def _data_dir() -> Path:
    """打印日志和 stock.db 放同一个 data 目录，用户能直接把日志发回来。"""
    if getattr(sys, "frozen", False):
        if sys.platform == "darwin":
            # .app 包内不可写（写了也会破坏签名），和 main.py 的 BASE 保持一致。
            return Path.home() / "Library" / "Application Support" / "StockLoc" / "data"
        return Path(sys.executable).parent / "data"
    return WORKER.parents[2] / "data"


def print_logger() -> logging.Logger:
    """打印诊断日志（data/print.log，512 KB 轮转 2 份）。"""
    global _LOGGER
    if _LOGGER is not None:
        return _LOGGER
    logger = logging.getLogger("stockloc.print")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if not logger.handlers:
        try:
            path = _data_dir() / "print.log"
            path.parent.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(
                path, maxBytes=512 * 1024, backupCount=2, encoding="utf-8"
            )
            handler.setFormatter(
                logging.Formatter("%(asctime)s %(message)s", "%Y-%m-%d %H:%M:%S")
            )
            logger.addHandler(handler)
        except OSError:
            pass  # 写不了日志不能影响打印
    _LOGGER = logger
    return logger


def ble_profile_key() -> str:
    """设置里的「蓝牙写入参数」档位，认不出的值回落到均衡。"""
    key = (
        str(QSettings("stockloc", "label").value("ble_profile", "balanced") or "")
        .strip()
        .lower()
    )
    return key if key in BLE_PROFILE_KEYS else "balanced"


def _worker_command(args: list[str]) -> list[str]:
    """BLE 子进程命令。

    源码运行用 python(w) 跑 ble_worker.py；打包后没有解释器，
    就用同一个 exe 加 --ble-worker 前缀（main.py 里分发）。
    """
    if getattr(sys, "frozen", False):
        return [sys.executable, "--ble-worker", *args]
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    return [str(pythonw if pythonw.exists() else exe), str(WORKER), *args]


class BleTask(QThread):
    """在后台线程里跑慢的 BLE 操作，避免 Qt 界面卡死。"""

    ok = Signal(object)
    failed = Signal(str)

    def __init__(self, fn, *args, **kwargs):
        super().__init__()
        self._fn = fn
        self._args = args
        self._kwargs = kwargs

    def run(self) -> None:
        try:
            result = self._fn(*self._args, **self._kwargs)
        except Exception as exc:  # noqa: BLE001 - 交给 UI 显示
            self.failed.emit(str(exc))
            return
        self.ok.emit(result)


def _run(args: list[str], timeout: float, payload: bytes | None = None) -> str:
    proc = subprocess.run(
        _worker_command(args),
        input=payload,
        capture_output=True,
        timeout=timeout,
        creationflags=CREATE_NO_WINDOW,
    )
    if proc.returncode != 0:
        message = proc.stderr.decode("utf-8", "ignore").strip()
        raise RuntimeError(message or f"BLE 子进程失败（{proc.returncode}）")
    return proc.stdout.decode("utf-8", "ignore").strip()


def _clean_error(message: str) -> str:
    text = message.strip()
    lower = text.lower()
    if "not powered on" in lower or "bluetooth radio" in lower:
        return "电脑蓝牙未开启（或蓝牙适配器不可用），请先在系统设置里打开蓝牙"
    if "not found" in lower or "device with address" in lower:
        return "找不到打印机（没开机、不在广播，或正被手机占用）"
    if "unreachable" in lower:
        return "打印机不可达（检查电源和距离，或先断开手机/其他程序对它的占用）"
    if not text:
        return "蓝牙操作超时"
    return text


def scan_ble(timeout: float = 6.0) -> list[tuple[str, str, int]]:
    """扫描附近 BLE 设备，返回 (address, name, rssi)，按信号强度排序。"""
    text = _run(["scan", str(timeout)], timeout + 15)
    return [(str(a), str(n), int(r)) for a, n, r in json.loads(text)]


def ble_online(address: str, timeout: float = 10.0) -> tuple[bool, str]:
    """连接一下，能连上就认为在线。"""
    if not address:
        return False, "没有选择打印机"
    try:
        _run(["check", address, str(timeout)], timeout + 15)
    except Exception as exc:  # noqa: BLE001 - 直接把原因给用户
        return False, f"连不上（{_clean_error(str(exc))}）"
    return True, "在线"


def send_label_learning(address: str, profile: str = "balanced") -> str:
    """发送一次汉印检查纸张命令，不会生成或投递标签位图。"""
    if not address:
        raise RuntimeError("没有选择蓝牙打印机")
    # learn-label 可能经历首次建链或三次重连；预算必须覆盖每次清理、通知绑定和写入。
    worker_timeout = (
        BLE_CONNECT_TIMEOUT
        + PAPER_CHECK_ATTEMPTS
        * (RECONNECT_TIMEOUT + SCAN_TIMEOUT + NOTIFY_TIMEOUT + DISCONNECT_TIMEOUT)
        + WRITE_TIMEOUT
        + 10.0
    )
    timeout = worker_timeout + 5.0
    try:
        result = _run(
            ["learn-label", address, str(BLE_CONNECT_TIMEOUT), profile], timeout
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("检查纸张超时，请检查打印机是否仍在走纸。") from exc
    except Exception as exc:  # noqa: BLE001 - 统一给界面中文错误
        raise RuntimeError(_clean_error(str(exc))) from exc
    if result != "LABEL_LEARN_SENT":
        raise RuntimeError("没有收到检查纸张指令已发送的确认")
    return result


def send_ble(
    payload: bytes,
    address: str,
    timeout: float = 30.0,
) -> None:
    """旧的一次性发送（会连一次、断一次）；正常打印走 BleSession。"""
    if not address:
        raise RuntimeError("没有选择打印机")
    profile = ble_profile_key()
    try:
        _run(
            ["send", address, str(timeout), profile],
            timeout + PROFILES[profile].drain_timeout + 20,
            payload=payload,
        )
    except Exception as exc:  # noqa: BLE001 - 直接把原因给用户
        raise RuntimeError(_clean_error(str(exc))) from exc


def _job_budget_ms(payload_len: int) -> int:
    """父进程的兜底超时。

    正常情况 worker 会在发送中断时报告结果待确认，
    这里只防「进程活着但不回话」。按最慢 1 KB/s 的写入、预连接最多 3 次
    （每次扫描 + 10 秒连接 + 退避）和收尾等待再留 20 秒余量，
    免得把正在写大图的进程提前杀掉。
    """
    profile = PROFILES[ble_profile_key()]
    write = max(5.0, payload_len / 1000.0)
    reconnect = 3 * (SCAN_TIMEOUT + 10.0 + 3.4)
    return int((20.0 + write + profile.drain_timeout + reconnect) * 1000)


class BleSession(QObject):
    """常驻 BLE 会话：首次连接后保持链路，后续打印直接复用。"""

    connected = Signal(str)
    connect_failed = Signal(str)
    disconnected = Signal()
    job_retry = Signal(int)
    job_sent = Signal(str)
    job_finished = Signal(bool, str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._proc: QProcess | None = None

        self._address = ""
        self._ready = False
        self._connecting = False
        self._job_busy = False
        self._job_dispatched = False
        self._uncertain_until = 0.0
        self._pending: bytes | None = None
        self._stdout = b""
        self._stderr = b""
        self._stderr_tail: list[str] = []
        self._retries = 0
        self._closing = False
        self._manual_disconnected = False
        self._paper_check_busy = False
        self._paper_check_manual_state: bool | None = None
        self._profile = ""

        self._connect_timer = QTimer(self)
        self._connect_timer.setSingleShot(True)
        self._connect_timer.timeout.connect(self._connect_timeout)

        self._job_timer = QTimer(self)
        self._job_timer.setSingleShot(True)
        self._job_timer.timeout.connect(self._job_timeout)

    # ---------------- 对外 ----------------
    @property
    def manual_disconnected(self) -> bool:
        """用户主动点了断开：预连接要尊重这个状态。"""
        return self._manual_disconnected

    def is_ready(self, address: str) -> bool:
        return (
            self._ready
            and self._address == address
            and self._proc is not None
            and self._proc.state() == QProcess.Running
        )

    @property
    def is_busy(self) -> bool:
        """有打印任务或检查纸张任务时禁止另一种操作。"""
        return (
            self._job_busy
            or self._pending is not None
            or self._paper_check_busy
        )

    @property
    def paper_check_busy(self) -> bool:
        return self._paper_check_busy

    def begin_paper_check(self) -> bool:
        """占用会话并断开常驻 worker，但保留自动连接偏好。"""
        if self.is_busy or self.uncertain_remaining() > 0:
            return False
        self._paper_check_manual_state = self._manual_disconnected
        self._paper_check_busy = True
        self.disconnect(keep_auto_connect=True)
        return True

    def end_paper_check(self) -> None:
        self._paper_check_busy = False
        if self._paper_check_manual_state is not None:
            self._manual_disconnected = self._paper_check_manual_state
            self._paper_check_manual_state = None

    def uncertain_remaining(self) -> int:
        return max(0, int(self._uncertain_until - time.monotonic() + 0.999))

    def connect_device(self, address: str) -> None:
        """检测/预览用：连上后保持链路，不打印。"""
        if not address:
            self.connect_failed.emit("没有选择打印机")
            return
        if self._paper_check_busy:
            self.connect_failed.emit("检查纸张进行中，请等打印机停止走纸后再连接")
            return
        self._manual_disconnected = False
        if self.is_ready(address):
            self.connected.emit(address)
            return
        if self._connecting and self._address == address:
            return
        self._start(address)

    def enable_auto_connect(self) -> None:
        self._manual_disconnected = False

    def disconnect(self, *, keep_auto_connect: bool = False) -> None:
        """断开当前 worker；手动断开时保持断开，临时操作保留自动连接。"""
        had_job = self._job_busy or self._pending is not None
        was_dispatched = self._job_dispatched
        if self._paper_check_busy and not keep_auto_connect:
            self._paper_check_manual_state = True
        else:
            self._manual_disconnected = not keep_auto_connect
        self._connect_timer.stop()
        self._job_timer.stop()
        self._ready = False
        self._connecting = False
        self._job_busy = False
        self._job_dispatched = False
        self._pending = None
        self._stop_process()
        self.disconnected.emit()
        if had_job:
            message = "蓝牙已断开"
            if was_dispatched:
                message = self._mark_uncertain(f"{message}。")
            self.job_finished.emit(False, message)

    def send(self, address: str, payload: bytes) -> None:
        if not address:
            self.job_finished.emit(False, "没有选择打印机")
            return
        if self._paper_check_busy:
            self.job_finished.emit(False, "检查纸张进行中，请等打印机停止走纸后再打印")
            return
        if self._manual_disconnected and not self.is_ready(address):
            self.job_finished.emit(False, "蓝牙未连接，请先在右上角连接")
            return
        if self._job_busy:
            # 串行投递：同一个 worker 同时只持有一个打印任务。
            self.job_finished.emit(False, "上一张还在打印，请稍候")
            return
        remaining = self.uncertain_remaining()
        if remaining > 0:
            self.job_finished.emit(
                False,
                f"上一张打印结果无法确认，请等待约 {remaining} 秒观察是否出纸；"
                "为避免重复出纸，电脑端暂不重复发送。",
            )
            return
        if self._profile != ble_profile_key():
            # 设置里换了写入档位：先停掉旧 worker 再起新的（不会两个进程抢链路）。
            self._pending = payload
            self._job_busy = True
            self._start(address)
            return
        if self.is_ready(address):
            self._write_job(payload)
            return
        self._pending = payload
        self._job_busy = True
        if self._connecting and self._address == address:
            return
        self._start(address)

    def close(self) -> None:
        self._closing = True
        self._manual_disconnected = True
        self._connect_timer.stop()
        self._job_timer.stop()
        self._ready = False
        self._connecting = False
        self._job_busy = False
        self._job_dispatched = False
        self._pending = None
        self._stop_process()

    # ---------------- 内部 ----------------
    def _start(self, address: str) -> None:
        self._stop_process()
        self._address = address
        self._ready = False
        self._connecting = True
        self._retries = 0
        self._stdout = b""
        self._stderr = b""
        self._stderr_tail = []
        profile = ble_profile_key()
        self._profile = profile
        proc = self._new_process()
        self._proc = proc
        cmd = _worker_command(
            ["serve", address, str(BLE_CONNECT_TIMEOUT), profile]
        )
        if not getattr(sys, "frozen", False):
            proc.setWorkingDirectory(str(WORKER.parents[2]))
        print_logger().info(
            "session start address=%s profile=%s", address, profile
        )
        proc.start(cmd[0], cmd[1:])
        # 比 worker 自己的「扫描 + 连接超时」多留几秒，让它先报出具体原因。
        self._connect_timer.start(
            int((BLE_CONNECT_TIMEOUT + SCAN_TIMEOUT + 4) * 1000)
        )

    def _new_process(self) -> QProcess:
        """每次启动都新建 QProcess。

        旧进程的 finished/errorOccurred 是排队投递的，复用一个 QProcess
        时它可能在重启之后才送到，把刚起来的新会话当成崩溃再杀一遍，
        于是两个 worker 抢同一条 BLE 链路。用 sender() 认身份就不会误伤。
        """
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.SeparateChannels)
        proc.readyReadStandardOutput.connect(self._read_stdout)
        proc.readyReadStandardError.connect(self._read_stderr)
        proc.errorOccurred.connect(self._process_error)
        proc.finished.connect(self._process_finished)
        return proc

    def _write_job(self, payload: bytes) -> None:
        self._pending = None
        self._job_busy = True
        self._job_dispatched = False
        self._retries = 0
        proc = self._proc
        if proc is None:
            self._fail("蓝牙进程未启动")
            return
        budget = _job_budget_ms(len(payload))
        header = len(payload).to_bytes(4, "big")
        if proc.write(header + payload) < 0:
            self._fail("无法写入蓝牙进程")
            return
        self._job_dispatched = True
        print_logger().info(
            "dispatch bytes=%d budget=%dms", len(payload), budget
        )
        self._job_timer.start(budget)

    def _sender(self) -> QProcess | None:
        proc = self.sender()
        if isinstance(proc, QProcess) and proc is self._proc:
            return proc
        return None

    def _read_stdout(self) -> None:
        proc = self._sender()
        if proc is None:
            return
        self._stdout += bytes(proc.readAllStandardOutput())
        while b"\n" in self._stdout:
            line, self._stdout = self._stdout.split(b"\n", 1)
            text = line.decode("utf-8", "ignore").strip()
            if text:
                self._handle_stdout(text)

    def _handle_stdout(self, text: str) -> None:
        if text == "READY":
            self._ready = True
            self._connecting = False
            self._connect_timer.stop()
            self.connected.emit(self._address)
            if self._pending is not None:
                self._write_job(self._pending)
        elif text == "SENT":
            # 数据已经全部写入打印机（最后一片带应答），剩下的只是走纸。
            # 这里只更新状态，保持 busy；必须等 DONE 才允许下一张任务。
            if self._job_busy:
                message = self._sent_message()
                print_logger().info("job sent retries=%d", self._retries)
                self.job_sent.emit(message)
        elif text == "DONE":
            # worker 收到 dithering_finish，打印机已确认当前任务完成。
            if self._job_busy:
                self._job_busy = False
                self._job_dispatched = False
                self._job_timer.stop()
                print_logger().info("job done retries=%d", self._retries)
                self.job_finished.emit(True, self._ok_message())
        elif text == "UNCERTAIN":
            # 数据已发出但缺少打印机完成通知；不要谎报成功，也不要自动补打一张。
            if self._job_busy:
                self._job_busy = False
                self._job_dispatched = False
                self._job_timer.stop()
                print_logger().info("job outcome uncertain: no finish notification")
                self.job_finished.emit(
                    False,
                    self._mark_uncertain(
                        "数据已发送，但未收到打印机完成确认。"
                    ),
                )
        elif text.startswith("NOT_SENT"):
            # worker 在真正写入标签数据前建链失败，不应进入重复出纸保护期。
            self._job_dispatched = False
            self._fail(_clean_error(text[8:].strip()))
        elif text == "OK":
            # 兼容旧版 worker：旧版把 OK 当作任务结束。
            if self._job_busy:
                self._job_busy = False
                self._job_dispatched = False
                self._job_timer.stop()
                print_logger().info("job ok retries=%d", self._retries)
                self.job_finished.emit(True, self._ok_message())
        elif text.startswith("RETRY"):
            # 兼容旧版 worker 的重试进度行。
            self._retries += 1
            print_logger().info("worker %s", text)
            if self._job_busy:
                self.job_retry.emit(self._retries)
        elif text.startswith("ERROR"):
            self._fail(_clean_error(text[5:]))

    def _read_stderr(self) -> None:
        proc = self._sender()
        if proc is None:
            return
        self._stderr += bytes(proc.readAllStandardError())
        while b"\n" in self._stderr:
            line, self._stderr = self._stderr.split(b"\n", 1)
            text = line.decode("utf-8", "ignore").strip()
            if not text:
                continue
            if text.startswith(_DIAG_PREFIXES):
                print_logger().info("ble %s", text)
            else:
                self._stderr_tail = [*self._stderr_tail[-9:], text]

    def _sent_message(self) -> str:
        if not self._retries:
            return "已发送，打印机走纸中"
        return f"已发送，打印机走纸中（断线后重连 {self._retries} 次，本张已整张重发）"

    def _ok_message(self) -> str:
        if not self._retries:
            return "已打印"
        return f"已打印（断线后重连 {self._retries} 次，本张已整张重发）"

    def _process_error(self, error) -> None:
        if self._sender() is None or self._closing:
            return
        if error == QProcess.FailedToStart:
            self._fail(f"无法启动蓝牙子进程：{self._proc.errorString()}")
        elif error in (
            QProcess.Crashed,
            QProcess.ReadError,
            QProcess.WriteError,
        ):
            self._fail("蓝牙子进程错误")

    def _process_finished(self, code, _status) -> None:
        if self._sender() is None or self._closing:
            return
        if not (self._connecting or self._ready or self._job_busy):
            return
        message = self._stderr_tail[-1] if self._stderr_tail else ""
        self._fail(message or f"蓝牙进程退出（{code}）")

    def _connect_timeout(self) -> None:
        self._fail("蓝牙连接超时（检查电源、广播，或手机汉码是否占用）")

    def _job_timeout(self) -> None:
        self._fail("打印超时（链路或打印机没有响应）")

    def _mark_uncertain(self, message: str) -> str:
        self._uncertain_until = time.monotonic() + UNCERTAIN_RETRY_GUARD_SECONDS
        if "打印结果无法确认" in message:
            if "阻止重复投递" in message:
                return message
            return (
                f"{message.rstrip()}\n电脑端将在 {int(UNCERTAIN_RETRY_GUARD_SECONDS)} 秒内"
                "阻止重复投递；确认未出纸后再手动打印。"
            )
        return (
            f"{message}打印结果无法确认，请先检查是否已出纸；"
            f"电脑端将在 {int(UNCERTAIN_RETRY_GUARD_SECONDS)} 秒内阻止重复投递，"
            "确认未出纸后再手动打印。"
        )

    def _fail(self, message: str) -> None:
        was_connecting = self._connecting and not self._ready
        was_connected = self._ready
        had_job = self._job_busy or self._pending is not None
        was_dispatched = self._job_dispatched
        self._connect_timer.stop()
        self._job_timer.stop()
        self._ready = False
        self._connecting = False
        self._job_busy = False
        self._job_dispatched = False
        self._pending = None
        self._stop_process()
        clean = _clean_error(message)
        if had_job and was_dispatched:
            clean = self._mark_uncertain(f"{clean}\n")
        print_logger().info("fail %s", clean)
        if was_connecting or was_connected:
            self.connect_failed.emit(clean)
        if had_job:
            self.job_finished.emit(False, clean)

    def _stop_process(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        if proc.state() != QProcess.NotRunning:
            # 先关 stdin，让 serve 走 finally 里的 client.disconnect()，
            # 否则直接 kill 进程后系统可能还占着 BLE 链路一会儿。
            proc.closeWriteChannel()
            if not proc.waitForFinished(1200):
                proc.kill()
                proc.waitForFinished(300)
        proc.deleteLater()


def get_ble_session() -> BleSession:
    global _SESSION
    if _SESSION is None:
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
        _SESSION = BleSession(app)
        if app is not None:
            app.aboutToQuit.connect(_SESSION.close)
    return _SESSION
