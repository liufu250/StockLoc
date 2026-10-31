"""手机访问服务的生命周期与线程桥。

- 证书在 <数据目录>/tls/，token 在 <数据目录>/mobile_tokens.json。
- 读：HTTP 线程用独立的只读 Store 连接（WAL + 一把锁），构造在主线程完成。
- 写：HTTP 线程只往 queue.Queue 里投递意图，由 Qt 主线程的 QTimer 取出执行；
  阶段 1 没有写接口，handler 留空，但通道先搭好，避免以后有人顺手在 handler 里碰 Store。
"""

from __future__ import annotations

import logging
import queue
import sqlite3
import threading
from concurrent.futures import Future, TimeoutError as FutureTimeout
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QCoreApplication, QSettings, QTimer

from ..store import Store
from .auth import AuthStore
from .certs import DEFAULT_HOST, CertInfo, ensure_cert, normalize_host
from .discovery import Discovery
from .server import APP_NAME, API_VERSION, MobileServer

log = logging.getLogger("stockloc.mobile")

DEFAULT_PORT = 8761
PORT_TRIES = 10
WRITE_QUEUE_SIZE = 64


def _configured_host() -> str:
    """读面板保存的域名；没有、读不到或非法都回退默认值。"""
    try:
        value = QSettings("stockloc", "mobile").value("host", DEFAULT_HOST)
    except Exception:
        return DEFAULT_HOST
    return normalize_host(value)


class MobileError(Exception):
    """给 HTTP 层用的服务错误（队列满 / 服务没启动）。"""

    def __init__(self, code: str, message: str, status: int = 503):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


@dataclass
class WriteIntent:
    fn: Callable[[Store], Any]
    future: Future


_READ_METHODS = frozenset(
    {
        "boxes",
        "box",
        "slots",
        "search",
        "part",
        "parts",
        "part_map",
        "locations",
        "locations_map",
        "stock_map",
        "uncounted_set",
        "pending_parts",
        "pending_qtys",
        "bom_count",
        "bom_parents",
        "bom_children",
        "stats",
        "stock_log",
    }
)


class ReadStore:
    """HTTP 线程专用的只读连接：单锁串行，只暴露白名单里的读方法。"""

    def __init__(self, path: str | Path):
        self._lock = threading.Lock()
        self._store = Store(path, check_same_thread=False)
        try:
            mode = self._store.conn.execute("PRAGMA journal_mode=WAL").fetchone()
            log.debug("手机读连接 journal_mode=%s", mode[0] if mode else "?")
        except sqlite3.Error as exc:
            log.debug("切 WAL 失败，继续用默认 journal：%s", exc)

    def __getattr__(self, name: str):
        if name not in _READ_METHODS:
            raise AttributeError(f"ReadStore 只提供只读方法，拒绝 {name}")
        target = getattr(self._store, name)

        def call(*args, **kwargs):
            with self._lock:
                return target(*args, **kwargs)

        return call

    def close(self) -> None:
        with self._lock:
            try:
                self._store.conn.close()
            except sqlite3.Error:
                pass


class MobileApp:
    """一个进程内只有一个实例；由「手机访问」面板启停。"""

    def __init__(
        self,
        store: Store,
        *,
        root: str | Path | None = None,
        port: int = DEFAULT_PORT,
        auth: AuthStore | None = None,
        host: str | None = None,
    ):
        self.store = store
        self.root = Path(root) if root else Path(store.path).parent
        self.auth = auth or AuthStore(self.root / "mobile_tokens.json")
        self.app_name = APP_NAME
        self.api_version = API_VERSION
        self._requested_port = int(port)
        self._port = int(port)
        # 域名来自面板的 QSettings("stockloc","mobile") host，显式传入优先（测试用）。
        self._host = normalize_host(_configured_host() if host is None else host)
        self._discovery = Discovery(self._host)
        self._cert: CertInfo | None = None
        self._server: MobileServer | None = None
        self._read: ReadStore | None = None
        self._queue: queue.Queue[WriteIntent] = queue.Queue(WRITE_QUEUE_SIZE)
        self._qtimer: QTimer | None = None

    # ---------------- 生命周期 ----------------
    @property
    def running(self) -> bool:
        return self._server is not None and self._server.running

    @property
    def port(self) -> int:
        return self._server.actual_port if self._server is not None else self._port

    @property
    def host(self) -> str:
        """面板里配置的域名（不带结尾点）。"""
        return self._host

    @property
    def discovery(self) -> Discovery:
        return self._discovery

    def apply_host(self, text: str) -> tuple[bool, str]:
        """改域名：返回 (是否变化, 规范化后的域名)。

        运行中会先停服务、重签证书、再按请求端口重新打开；证书换了，手机要重新信任一次。
        QSettings 的持久化由面板负责（这里不写，免得测试污染真实配置）。
        """
        host = normalize_host(text)
        if host == self._host:
            return False, host
        was_running = self.running
        if was_running:
            self.stop()
        self._host = host
        self._discovery.stop()
        self._discovery = Discovery(host)
        if was_running:
            self.start()
        return True, host

    @property
    def cert_path(self) -> Path:
        if self._cert is not None:
            return self._cert.cert
        return self.root / "tls" / "cert.pem"

    @property
    def cert_key_path(self) -> Path:
        if self._cert is not None:
            return self._cert.key
        return self.root / "tls" / "key.pem"

    @property
    def allowed_hosts(self) -> frozenset[str]:
        if self._cert is None:
            return frozenset({"localhost", "127.0.0.1", self._host})
        return self._cert.allowed_hosts | {self._host}

    @property
    def read_store(self) -> ReadStore | None:
        return self._read

    def start(self) -> int:
        if self.running:
            return self.port
        try:
            self._cert = ensure_cert(self.root / "tls", host=self._host)
            self._read = ReadStore(self.store.path)

            last_error: OSError | None = None
            ports = (
                [self._requested_port]
                if self._requested_port == 0
                else list(
                    range(self._requested_port, self._requested_port + PORT_TRIES)
                )
            )
            server = None
            for candidate in ports:
                attempt = MobileServer(
                    self,
                    port=candidate,
                    cert=self._cert.cert,
                    key=self._cert.key,
                )
                try:
                    # 先把 backend 接上，监听线程启动后的第一个请求就能看到 running=True。
                    self._server = attempt
                    self._port = attempt.start()
                    server = attempt
                    break
                except OSError as exc:
                    self._server = None
                    last_error = exc
                    continue
            if server is None:
                if last_error is not None:
                    raise last_error
                raise RuntimeError("手机访问服务启动失败")

            self._server = server
            self.auth.issue_code()
            self._start_timer()
            # 广播失败只影响手机能不能用域名找到电脑，不影响服务本身。
            self._discovery.start(self.port)
        except Exception:
            # 启动失败时别留下没人关的 SQLite 连接 / 半个监听 socket。
            self._discovery.stop()
            read, self._read = self._read, None
            if read is not None:
                read.close()
            server, self._server = self._server, None
            if server is not None:
                server.stop()
            raise

        log.info("手机访问已启动，端口 %s", self._port)
        return self._port

    def stop(self) -> None:
        self._stop_timer()
        self._discovery.stop()
        server, self._server = self._server, None
        if server is not None:
            server.stop()
        read, self._read = self._read, None
        if read is not None:
            read.close()
        self._discard_queue()
        log.info("手机访问已停止")

    def _discard_queue(self) -> None:
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                return
            if not item.future.done():
                item.future.set_exception(MobileError("not_running", "服务已停止", 503))

    # ---------------- 配对 ----------------
    def pairing_code(self) -> tuple[str | None, float]:
        return self.auth.code_info()

    def refresh_pairing_code(self) -> str:
        return self.auth.issue_code()

    def devices(self) -> list[dict]:
        return self.auth.devices()

    def revoke(self, token_id: str) -> bool:
        return self.auth.revoke(token_id)

    def revoke_all(self) -> int:
        return self.auth.revoke_all()

    @property
    def configured(self) -> bool:
        return self.auth.configured

    @property
    def paired_count(self) -> int:
        return self.auth.paired_count

    # ---------------- 地址 ----------------
    @property
    def primary_url(self) -> str:
        """面板的主地址：域名优先，手机不用记 IP。服务没开时返回空串。"""
        if not self.running:
            return ""
        return f"https://{self._host}:{self.port}"

    def addresses(self) -> list[str]:
        """备用地址：按 IP 直连，给不解析 .local 的安卓用。"""
        if not self.running:
            return []
        result: list[str] = []
        if self._cert is not None:
            for ip in self._cert.ips:
                if not ip.startswith("127."):
                    result.append(f"https://{ip}:{self.port}")
        result.append(f"https://127.0.0.1:{self.port}")
        return result

    def cert_download_url(self) -> str:
        base = self.primary_url
        if not base:
            return ""
        return base.rstrip("/") + "/cert.crt"

    # ---------------- 写队列（阶段 2/3 使用） ----------------
    def submit_write(self, fn: Callable[[Store], Any], timeout: float = 3.0) -> Any:
        """HTTP 线程调用：投递到主线程执行，返回结果或抛 MobileError。"""
        if not self.running:
            raise MobileError("not_running", "手机访问服务未启动", 503)
        future: Future = Future()
        try:
            self._queue.put_nowait(WriteIntent(fn, future))
        except queue.Full:
            raise MobileError("busy", "写队列已满，请稍后再试", 503) from None
        try:
            return future.result(timeout=timeout)
        except FutureTimeout:
            future.cancel()
            raise MobileError("busy", "写队列等待超时", 503) from None

    def _drain_writes(self) -> None:
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                return
            if item.future.cancelled():
                continue
            try:
                result = item.fn(self.store)
            except Exception as exc:
                item.future.set_exception(exc)
            else:
                item.future.set_result(result)

    def _start_timer(self) -> None:
        if QCoreApplication.instance() is None:
            # 无 Qt 的自动化测试里不建定时器，需要时手动调 _drain_writes。
            return
        timer = QTimer()
        timer.setInterval(50)
        timer.timeout.connect(self._drain_writes)
        timer.start()
        self._qtimer = timer

    def _stop_timer(self) -> None:
        timer, self._qtimer = self._qtimer, None
        if timer is not None:
            timer.stop()
            timer.deleteLater()
