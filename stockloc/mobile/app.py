"""手机访问服务的生命周期与线程桥。

- 明文 HTTP 是主路径（契约 §1.1）；TLS 是可选能力，`tls=False` 时不生成证书。
- 证书在 <数据目录>/tls/，token 在 <数据目录>/mobile_tokens.json。
- 读：HTTP 线程用独立的只读 Store 连接（WAL + 一把锁），构造在主线程完成。
- 写：HTTP 线程只往 queue.Queue 里投递意图，由 Qt 主线程的 QTimer 取出执行
  （`api_write.py` 的写接口全部走 `submit_write`，HTTP 线程不碰 Store）。
"""

from __future__ import annotations

import logging
import queue
import sqlite3
import threading
from concurrent.futures import Future, TimeoutError as FutureTimeout
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QCoreApplication, QSettings, QTimer

from ..store import Store
from .api_read import ReadApi
from .api_write import WriteApi
from .auth import AuthStore
from .certs import (
    DEFAULT_HOST,
    CertInfo,
    ensure_cert,
    lan_ipv4_addresses,
    local_names,
    normalize_host,
)
from .discovery import Discovery
from .identity import ServerIdentity, load_server_identity
from .intents import INTENT_DIR, INTENT_FILE, IntentLog
from .ota import AppDist, DIST_DIR_NAME
from .server import APP_NAME, API_VERSION, MobileServer, port_is_free

log = logging.getLogger("stockloc.mobile")

DEFAULT_PORT = 8761  # HTTPS（可选）
DEFAULT_PLAIN_PORT = 8760  # 明文 HTTP（主路径）
# 端口固定：保存的端口被占用时，只在这几个标准端口里退避，绝不漂到随机高端口。
STANDARD_PORTS = (8760, 8761, 8762)
# 旧版「端口 +1」最多漂 10 次，会落到 8755–8770 之外（线上见过 12498）。
# 落在区间外、又不是用户显式保存的端口，启动时迁回默认端口。
DRIFT_PORT_MIN = 8755
DRIFT_PORT_MAX = 8770
PORT_MIN = 1024
PORT_MAX = 65535
PORT_BUSY_MESSAGE = (
    "端口 8760-8762 都被占用，请关闭占用端口的程序，或在面板里改端口"
)
WRITE_QUEUE_SIZE = 64


def port_candidates(requested: int) -> list[int]:
    """候选端口：保存的端口优先，其后按 8760 → 8761 → 8762，最多 3 个。

    ``requested=0`` 是自动化测试用的「随便给一个空闲端口」，不参与退避。
    """
    port = int(requested)
    if port <= 0:
        return [0]
    order = [port]
    for candidate in STANDARD_PORTS:
        if candidate not in order:
            order.append(candidate)
    return order[:3]


def is_drift_port(port: int) -> bool:
    """这个端口是不是旧版「端口 +1」漂出来的临时值。

    8755–8770 是旧逻辑会连续试到的区间；区间外（例如 12498）一律算漂移。
    用户显式保存的端口不算漂移，由面板的 port_explicit 标记区分。
    """
    try:
        value = int(port)
    except (TypeError, ValueError):
        return True
    return not (DRIFT_PORT_MIN <= value <= DRIFT_PORT_MAX)


class PortUnavailable(RuntimeError):
    """8760–8762 都试过且都不能监听。不要再漂到随机高端口。"""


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
        # 阶段 2：格位详情与增量同步要的只读查询（都在 store.py 里，纯 SELECT）
        "slot_state",
        "photo_path",
        "db_info",
        "clock_watermark",
        "clock_oldest",
        "clock_since",
        "clock_fields",
        "box_rev",
        "box_revs",
        "slot_keys",
        "ops_since",
    }
)


class ReadStore:
    """HTTP 线程专用的只读连接：单锁串行，只暴露白名单里的读方法。"""

    def __init__(self, path: str | Path):
        # RLock：只读事务里会再次调用白名单方法，锁必须可重入。
        self._lock = threading.RLock()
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

    @contextmanager
    def transaction(self):
        """只读事务：全量快照要「盒子、格位、料号」取同一时刻（契约 §4.4）。

        写连接走 WAL，读事务不会挡住它；这里只保证自己不读到半截状态。
        """
        with self._lock:
            conn = self._store.conn
            started = not conn.in_transaction
            if started:
                conn.execute("BEGIN")
            try:
                yield
            finally:
                if started:
                    try:
                        conn.rollback()  # 只读事务，回滚就是结束
                    except sqlite3.Error:
                        pass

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
        port: int | None = None,
        auth: AuthStore | None = None,
        host: str | None = None,
        tls: bool = True,
    ):
        self.store = store
        self.root = Path(root) if root else Path(store.path).parent
        self.auth = auth or AuthStore(self.root / "mobile_tokens.json")
        self.app_name = APP_NAME
        self.api_version = API_VERSION
        # TLS 是可选能力：默认仍按面板现有文案走 HTTPS；tls=False 时只监听明文 HTTP
        # （Flutter 客户端走这条，见契约 §1.1）。
        self._tls = bool(tls)
        self._requested_port = int(
            (DEFAULT_PORT if self._tls else DEFAULT_PLAIN_PORT) if port is None else port
        )
        self._port = self._requested_port
        # 域名来自面板的 QSettings("stockloc","mobile") host，显式传入优先（测试用）。
        self._host = normalize_host(_configured_host() if host is None else host)
        # 这台电脑、这个库在手机眼里的身份：server_id 重启不变，复制 data 目录会换新。
        self.identity: ServerIdentity = load_server_identity(
            Path(store.path), store.device.device, clash=bool(store.device.clash)
        )
        self._discovery = self._new_discovery()
        self._cert: CertInfo | None = None
        self._server: MobileServer | None = None
        self._read: ReadStore | None = None
        self.api = ReadApi(self)
        # 幂等日志：<数据目录>/mobile/intents.jsonl，重启后仍然有效（契约 §6.7）。
        self.intents = IntentLog(self.root / INTENT_DIR / INTENT_FILE)
        self.write_api = WriteApi(self)
        # 写成功后在主线程回调一次，给 UI 留一个「手机改过了，刷新一下」的挂点。
        self.on_write: Callable[[], None] | None = None
        # 手机 App 的 OTA 仓库：data/app_dist/（发布由面板写入，这里只负责定位与启动时重建）
        self.dist = AppDist(self.root / DIST_DIR_NAME)
        self._queue: queue.Queue[WriteIntent] = queue.Queue(WRITE_QUEUE_SIZE)
        self._qtimer: QTimer | None = None
        # 最近一次启动失败的原因（证书 / 端口 / 权限），面板重新打开时也要能看到。
        self._last_error = ""

    # ---------------- 生命周期 ----------------
    @property
    def running(self) -> bool:
        return self._server is not None and self._server.running

    @property
    def port(self) -> int:
        return self._server.actual_port if self._server is not None else self._port

    @property
    def requested_port(self) -> int:
        """用户保存的端口；实际监听端口看 ``port``（被占用时可能退避过）。"""
        return self._requested_port

    @property
    def last_error(self) -> str:
        return self._last_error

    @property
    def tls(self) -> bool:
        return self._tls

    @property
    def writes_enabled(self) -> bool:
        """阶段 3 起写接口已接上（api_write.py）：/api/meta 的 features.write 与
        `/api/slots` 的 writable 都按它如实返回。"""
        return True

    @property
    def ocr_enabled(self) -> bool:
        """识图在阶段 4；未接上时客户端应直接隐藏入口（契约 §3.2）。"""
        return False

    @property
    def host(self) -> str:
        """面板里配置的域名（不带结尾点）。"""
        return self._host

    @property
    def discovery(self) -> Discovery:
        return self._discovery

    @property
    def server_id(self) -> str:
        """手机用它认机器：同一个库重启不变，不同电脑不同（见 identity.py）。"""
        return self.identity.server_id

    @property
    def server_name(self) -> str:
        """广播与 /api/health 里的电脑显示名，默认主机名。"""
        return self.identity.name

    def _new_discovery(self) -> Discovery:
        """按当前域名 / 传输方式 / 身份造一条广播；改域名时要重造一份。"""
        return Discovery(
            self._host,
            server_id=self.server_id,
            name=self.server_name,
            scheme=self._scheme,
        )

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
        self._discovery = self._new_discovery()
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
        if self._cert is not None:
            return self._cert.allowed_hosts | {self._host}
        # 明文模式没有证书的 SAN 可借，按同一份名字表算（域名 + 本机主机名 + 本机 IPv4）。
        dns, ips = local_names(self._host)
        return frozenset(dns | ips | {"localhost", "127.0.0.1", self._host})

    @property
    def read_store(self) -> ReadStore | None:
        return self._read

    def apply_port(self, port: int) -> int:
        """改监听端口：面板保存后调用。

        只改内存里的请求端口，QSettings 由面板在用户显式保存时写；运行中会先停
        服务再按新端口重开，重开失败就把异常抛给面板（服务保持停止）。
        """
        value = int(port)
        if not (PORT_MIN <= value <= PORT_MAX):
            raise ValueError(f"端口要在 {PORT_MIN}–{PORT_MAX} 之间")
        if value == self._requested_port:
            return self.port
        was_running = self.running
        if was_running:
            self.stop()
        self._requested_port = value
        self._port = value
        self._last_error = ""
        if was_running:
            self.start()
        return self.port

    def start(self) -> int:
        if self.running:
            return self.port
        self._last_error = ""
        try:
            self._cert = (
                ensure_cert(self.root / "tls", host=self._host) if self._tls else None
            )
            self._read = ReadStore(self.store.path)
            # latest.json 丢了但有 apk：按文件名里的 code 重建，手机问 /api/app/latest 才有答案。
            try:
                self.dist.ensure()
            except OSError as exc:
                # 重建失败只影响 OTA，不能因此起不来手机访问。
                log.warning("重建手机更新包索引失败：%s", exc)

            last_error: OSError | None = None
            server = None
            for candidate in port_candidates(self._requested_port):
                if candidate and not port_is_free(candidate):
                    # Windows 的 SO_REUSEADDR 允许两个 socket 抢同一端口，
                    # 不能等 HTTPServer 自己 bind 失败；先单独试一次。
                    last_error = OSError(f"端口 {candidate} 已被占用")
                    log.warning("手机访问端口 %s 已被占用，换下一个", candidate)
                    continue
                attempt = MobileServer(
                    self,
                    port=candidate,
                    cert=self._cert.cert if self._cert is not None else None,
                    key=self._cert.key if self._cert is not None else None,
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
                # 不再像旧版那样一路 +1 漂到 876x/1xxxx：停在这里，把原因交给面板。
                raise PortUnavailable(PORT_BUSY_MESSAGE) from last_error

            self._server = server
            self.auth.issue_code()
            self._start_timer()
            # 广播失败只影响手机能不能用域名找到电脑，不影响服务本身。
            self._discovery.start(self.port)
            self._check_discovery_port()
        except Exception as exc:
            # 启动失败时别留下没人关的 SQLite 连接 / 半个监听 socket。
            self._last_error = str(exc) or exc.__class__.__name__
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

    def _check_discovery_port(self) -> None:
        """启动后自检：mDNS 的 SRV 端口必须等于实际监听端口。

        广播里报的端口和手机真正该连的端口不一致时，手机永远连不上。这里发现
        不一致就按实际端口重新广播，并在日志里留一条错误（面板显示仍以 service
        实例为准，不各自读配置）。
        """
        if not self._discovery.running:
            return
        expected = self.port
        actual = self._discovery.port
        if actual == expected:
            return
        log.error(
            "mDNS 广播端口 %s 与实际监听端口 %s 不一致，按实际端口重新广播",
            actual,
            expected,
        )
        self._discovery.set_port(expected)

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
        self._last_error = ""
        try:
            self.intents.close()  # 顺手压实一次幂等日志（不影响已写入的记录）
        except Exception:
            log.debug("压实幂等日志失败", exc_info=True)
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
    def _scheme(self) -> str:
        return "https" if self._tls else "http"

    @property
    def primary_ip(self) -> str:
        """当前局域网 IPv4：取第一块非回环地址；没有就返回空串。

        每次现取而不缓存：换了 Wi-Fi / 插拔网线后，面板、二维码、mDNS 要同时
        跟着变（二维码靠载荷字符串变化自动重建）。
        """
        for ip in lan_ipv4_addresses():
            if not ip.startswith("127."):
                return ip
        return ""

    @property
    def primary_url(self) -> str:
        """面板与二维码的主地址：IP 优先。

        Android 系统不查 mDNS，``stockloc.local`` 解析不了；IP 是所有手机都能
        直接连的。取不到局域网 IP 时才退回域名（总比给空地址好）。服务没开时
        返回空串。
        """
        if not self.running:
            return ""
        host = self.primary_ip or self._host
        return f"{self._scheme}://{host}:{self.port}"

    @property
    def alt_url(self) -> str:
        """备用域名地址（iOS 能解析 mDNS）；主地址已经是 IP。"""
        if not self.running:
            return ""
        return f"{self._scheme}://{self._host}:{self.port}"

    def addresses(self) -> list[str]:
        """备用地址：域名（iOS 可解析 mDNS）在前，然后是各 IP 直连与本机测试。"""
        if not self.running:
            return []
        result: list[str] = [self.alt_url]
        for ip in lan_ipv4_addresses():
            if ip.startswith("127."):
                continue
            url = f"{self._scheme}://{ip}:{self.port}"
            if url not in result:
                result.append(url)
        result.append(f"{self._scheme}://127.0.0.1:{self.port}")
        return result

    def cert_download_url(self) -> str:
        """只有启用 TLS 才有证书可下载；明文模式返回空串。"""
        if not self._tls:
            return ""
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
                self._notify_write()

    def _notify_write(self) -> None:
        """写成功后在主线程通知一次 UI；回调自己抛错不能影响写请求的结果。"""
        hook = self.on_write
        if hook is None:
            return
        try:
            hook()
        except Exception:
            log.debug("手机写入后的刷新回调失败", exc_info=True)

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
