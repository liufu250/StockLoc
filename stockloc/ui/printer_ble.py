"""汉印 BLE 打印：FF00 服务，FF02 写入、FF01/FF03 状态通知。

bleak 的 WinRT 后端不能在 Qt 的 GUI 线程里跑（STA 回调冲突），
所以扫描/检测/打印都交给一个无 Qt 的子进程 `ble_worker.py`。

打印使用常驻的 `serve` 模式：连接只建立一次，连续打印不再反复连/断。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QThread, QTimer, Signal

WORKER = Path(__file__).with_name("ble_worker.py")
CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
_SESSION: "BleSession | None" = None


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
    if "not found" in lower or "device with address" in lower:
        return "找不到打印机（没开机、不在广播，或正被手机占用）"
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


def send_ble(
    payload: bytes,
    address: str,
    timeout: float = 30.0,
) -> None:
    """旧的一次性发送（会连一次、断一次）；正常打印走 BleSession。"""
    if not address:
        raise RuntimeError("没有选择打印机")
    try:
        _run(["send", address, str(timeout)], timeout + 20, payload=payload)
    except Exception as exc:  # noqa: BLE001 - 直接把原因给用户
        raise RuntimeError(_clean_error(str(exc))) from exc


class BleSession(QObject):
    """常驻 BLE 会话：首次连接后保持链路，后续打印直接复用。"""

    connected = Signal(str)
    connect_failed = Signal(str)
    disconnected = Signal()
    job_finished = Signal(bool, str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._proc = QProcess(self)
        self._proc.setProcessChannelMode(QProcess.SeparateChannels)
        self._proc.readyReadStandardOutput.connect(self._read_stdout)
        self._proc.readyReadStandardError.connect(self._read_stderr)
        self._proc.errorOccurred.connect(self._process_error)
        self._proc.finished.connect(self._process_finished)

        self._address = ""
        self._ready = False
        self._connecting = False
        self._job_busy = False
        self._pending: bytes | None = None
        self._stdout = b""
        self._stderr = b""
        self._stopping = False
        self._closing = False
        self._manual_disconnected = False

        self._connect_timer = QTimer(self)
        self._connect_timer.setSingleShot(True)
        self._connect_timer.timeout.connect(self._connect_timeout)

        self._job_timer = QTimer(self)
        self._job_timer.setSingleShot(True)
        self._job_timer.timeout.connect(self._job_timeout)

    # ---------------- 对外 ----------------
    def is_ready(self, address: str) -> bool:
        return (
            self._ready
            and self._address == address
            and self._proc.state() == QProcess.Running
        )

    def connect_device(self, address: str) -> None:
        """检测/预览用：连上后保持链路，不打印。"""
        if not address:
            self.connect_failed.emit("没有选择打印机")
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

    def disconnect(self) -> None:
        """手动断开并保持断开，直到再次 connect_device。"""
        had_job = self._job_busy or self._pending is not None
        self._manual_disconnected = True
        self._connect_timer.stop()
        self._job_timer.stop()
        self._ready = False
        self._connecting = False
        self._job_busy = False
        self._pending = None
        self._stop_process()
        self.disconnected.emit()
        if had_job:
            self.job_finished.emit(False, "蓝牙已断开")

    def send(self, address: str, payload: bytes) -> None:
        if not address:
            self.job_finished.emit(False, "没有选择打印机")
            return
        if self._manual_disconnected and not self.is_ready(address):
            self.job_finished.emit(False, "蓝牙未连接，请先在右上角连接")
            return
        if self._job_busy:
            self.job_finished.emit(False, "上一张还在打印，请稍候")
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
        self._pending = None
        self._stop_process()

    # ---------------- 内部 ----------------
    def _start(self, address: str) -> None:
        self._stop_process()
        self._address = address
        self._ready = False
        self._connecting = True
        self._stdout = b""
        self._stderr = b""
        cmd = _worker_command(["serve", address])
        if not getattr(sys, "frozen", False):
            self._proc.setWorkingDirectory(str(WORKER.parents[2]))
        self._proc.start(cmd[0], cmd[1:])
        self._connect_timer.start(25000)

    def _write_job(self, payload: bytes) -> None:
        self._pending = None
        self._job_busy = True
        header = len(payload).to_bytes(4, "big")
        if self._proc.write(header + payload) < 0:
            self._fail("无法写入蓝牙进程")
            return
        self._job_timer.start(30000)

    def _read_stdout(self) -> None:
        self._stdout += bytes(self._proc.readAllStandardOutput())
        while b"\n" in self._stdout:
            line, self._stdout = self._stdout.split(b"\n", 1)
            text = line.decode("utf-8", "ignore").strip()
            if not text:
                continue
            if text == "READY":
                self._ready = True
                self._connecting = False
                self._connect_timer.stop()
                self.connected.emit(self._address)
                if self._pending is not None:
                    self._write_job(self._pending)
            elif text == "OK":
                if self._job_busy:
                    self._job_busy = False
                    self._job_timer.stop()
                    self.job_finished.emit(True, "已打印")
            elif text.startswith("ERROR"):
                self._fail(_clean_error(text[5:]))

    def _read_stderr(self) -> None:
        self._stderr += bytes(self._proc.readAllStandardError())
        if len(self._stderr) > 8192:
            self._stderr = self._stderr[-8192:]

    def _process_error(self, error) -> None:
        if self._stopping or self._closing:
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
        if self._stopping or self._closing:
            return
        if not (self._connecting or self._ready or self._job_busy):
            return
        message = self._stderr.decode("utf-8", "ignore").strip()
        self._fail(message or f"蓝牙进程退出（{code}）")

    def _connect_timeout(self) -> None:
        self._fail("蓝牙连接超时（检查电源、广播，或手机汉码是否占用）")

    def _job_timeout(self) -> None:
        self._fail("打印超时（打印机没有返回完成信号）")

    def _fail(self, message: str) -> None:
        was_connecting = self._connecting and not self._ready
        was_connected = self._ready
        had_job = self._job_busy or self._pending is not None
        self._connect_timer.stop()
        self._job_timer.stop()
        self._ready = False
        self._connecting = False
        self._job_busy = False
        self._pending = None
        self._stop_process()
        clean = _clean_error(message)
        if was_connecting or was_connected:
            self.connect_failed.emit(clean)
        if had_job:
            self.job_finished.emit(False, clean)

    def _stop_process(self) -> None:
        self._stopping = True
        if self._proc.state() != QProcess.NotRunning:
            # 先关 stdin，让 serve 走 finally 里的 client.disconnect()，
            # 否则直接 kill 进程后系统可能还占着 BLE 链路一会儿。
            self._proc.closeWriteChannel()
            if not self._proc.waitForFinished(1200):
                self._proc.kill()
                self._proc.waitForFinished(300)
        self._stopping = False


def get_ble_session() -> BleSession:
    global _SESSION
    if _SESSION is None:
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
        _SESSION = BleSession(app)
        if app is not None:
            app.aboutToQuit.connect(_SESSION.close)
    return _SESSION
