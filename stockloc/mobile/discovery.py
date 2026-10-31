"""局域网域名广播（mDNS / zeroconf）。

手机拿不到主机名就只能输 IP，换 Wi-Fi 后地址还会变。这里用 zeroconf 广播两件事：
- 主机名 <host>. 的 A 记录，指向本机当前所有局域网 IPv4（默认 stockloc.local）；
- _https._tcp 服务记录（实例 StockLoc，TXT 带 path=/、ver=1），供服务发现与调试。

约定：
- zeroconf 是可选依赖。没装时 available=False，start() 只把状态记成 unavailable，
  主程序和服务照常跑，只是手机要靠用户在路由器里配静态 DNS 或直接用 IP。
- 后台线程每 POLL_INTERVAL 秒看一眼 IP 有没有变，变了重新注册；stop() 干净注销。
- 任何异常都只写日志、改状态，绝不往上抛——广播失败不该影响手机访问服务本身。
"""

from __future__ import annotations

import ipaddress
import logging
import socket
import threading
from typing import Callable

from .certs import DEFAULT_HOST, lan_ipv4_addresses

log = logging.getLogger("stockloc.mobile")

SERVICE_TYPE = "_https._tcp.local."
SERVICE_NAME = "StockLoc._https._tcp.local."
SERVICE_TTL = 120
HOST_TTL = 120
POLL_INTERVAL = 5.0

try:  # 可选依赖：装坏了也当没装，不要让 import 把整个程序拖垮
    from zeroconf import ServiceInfo, Zeroconf

    ZC_AVAILABLE = True
except Exception:  # ImportError 为主
    ServiceInfo = None
    Zeroconf = None
    ZC_AVAILABLE = False


class Discovery:
    """一条 mDNS 广播的生命周期。由 MobileApp 在服务启动/停止时调用。"""

    def __init__(
        self,
        host: str = DEFAULT_HOST,
        *,
        ips_provider: Callable[[], list[str]] = lan_ipv4_addresses,
        zc_factory: Callable[[], object] | None = None,
        poll_interval: float = POLL_INTERVAL,
    ):
        self.host = host
        self._ips_provider = ips_provider
        self._zc_factory = zc_factory or Zeroconf
        self._poll_interval = poll_interval
        self._lock = threading.Lock()
        self._zc = None
        self._info = None
        self._ips: tuple[str, ...] = ()
        self._thread: threading.Thread | None = None
        self._stop_event: threading.Event | None = None
        self._port = 0
        self._state = "off"  # off / running / error / unavailable
        self._error = ""

    # ---------------- 状态 ----------------
    @property
    def available(self) -> bool:
        return bool(ZC_AVAILABLE)

    @property
    def state(self) -> str:
        return self._state

    @property
    def error(self) -> str:
        return self._error

    @property
    def ips(self) -> tuple[str, ...]:
        return self._ips

    @property
    def running(self) -> bool:
        return self._zc is not None

    @property
    def port(self) -> int:
        return self._port

    # ---------------- 启停 ----------------
    def start(self, port: int = 0) -> bool:
        """开始广播；返回是否真的发出去了。任何失败都记状态并返回 False。"""
        self._port = int(port)
        self.stop()
        if not ZC_AVAILABLE or self._zc_factory is None:
            self._state = "unavailable"
            self._error = "未安装 zeroconf"
            log.info("未安装 zeroconf，跳过 mDNS 广播：%s", self._error)
            return False

        zc = None
        info = None
        ips = self._collect_ips()
        try:
            zc = self._zc_factory()
            info = self._build_info(ips)
            if info is not None:
                zc.register_service(info, allow_name_change=True)
        except Exception as exc:
            log.warning("mDNS 广播启动失败：%s", exc)
            self._release(zc, info)
            self._state = "error"
            self._error = str(exc)
            return False

        with self._lock:
            self._zc = zc
            self._info = info
            self._ips = ips
        self._state = "running"
        self._error = ""
        event = threading.Event()
        self._stop_event = event
        thread = threading.Thread(
            target=self._monitor,
            args=(event,),
            name="stockloc-mdns",
            daemon=True,
        )
        self._thread = thread
        thread.start()
        log.info(
            "mDNS 广播已启动：%s.local → %s",
            self.host,
            ", ".join(ips) or "（暂无局域网地址）",
        )
        return True

    def stop(self) -> None:
        """停止轮询并注销记录；重复调用、未启动、没装依赖都安全。"""
        event, self._stop_event = self._stop_event, None
        if event is not None:
            event.set()
        thread, self._thread = self._thread, None
        if (
            thread is not None
            and thread is not threading.current_thread()
            and thread.is_alive()
        ):
            thread.join(timeout=2.0)

        with self._lock:
            zc, info = self._zc, self._info
            self._zc = None
            self._info = None
            self._ips = ()
        self._release(zc, info)
        if not ZC_AVAILABLE:
            self._state = "unavailable"
            self._error = "未安装 zeroconf"
        else:
            self._state = "off"
            self._error = ""

    def refresh(self) -> bool:
        """本机地址变了就重新注册；返回是否发生了更新。"""
        with self._lock:
            zc, old, old_ips = self._zc, self._info, self._ips
        if zc is None:
            return False
        ips = self._collect_ips()
        if ips == old_ips:
            return False
        try:
            if not ips:
                # 网卡全掉了：先注销，等地址回来再发，别让手机解析到旧 IP。
                if old is not None:
                    zc.unregister_service(old)
                with self._lock:
                    self._info = None
                    self._ips = ()
                self._state = "running"
                self._error = ""
                log.info("mDNS：本机暂无局域网地址，已暂停广播")
                return True

            info = self._build_info(ips)
            if old is None:
                zc.register_service(info, allow_name_change=True)
            else:
                update = getattr(zc, "update_service", None)
                if update is not None:
                    update(info)
                else:  # 很老的 zeroconf 没有 update_service
                    zc.unregister_service(old)
                    zc.register_service(info, allow_name_change=True)
            with self._lock:
                self._info = info
                self._ips = ips
            self._state = "running"
            self._error = ""
            log.info("mDNS 地址已更新：%s.local → %s", self.host, ", ".join(ips))
            return True
        except Exception as exc:
            log.warning("mDNS 重新广播失败：%s", exc)
            self._state = "error"
            self._error = str(exc)
            return False

    # ---------------- 内部 ----------------
    def _monitor(self, event: threading.Event) -> None:
        while not event.wait(self._poll_interval):
            try:
                self.refresh()
            except Exception:  # refresh 自己已经兜了，这里再保险一层
                log.debug("mDNS 刷新异常", exc_info=True)

    def _collect_ips(self) -> tuple[str, ...]:
        found: set[str] = set()
        try:
            for text in self._ips_provider() or ():
                try:
                    ip = ipaddress.ip_address(str(text))
                except ValueError:
                    continue
                if ip.version == 4 and not ip.is_loopback and not ip.is_unspecified:
                    found.add(str(ip))
        except Exception as exc:
            log.debug("枚举局域网地址失败：%s", exc)
        return tuple(sorted(found))

    def _build_info(self, ips: tuple[str, ...]):
        if not ips or ServiceInfo is None:
            return None
        return ServiceInfo(
            SERVICE_TYPE,
            SERVICE_NAME,
            addresses=[socket.inet_aton(ip) for ip in ips],
            port=self._port,
            properties={"path": "/", "ver": "1"},
            server=f"{self.host}.",
            host_ttl=HOST_TTL,
            other_ttl=SERVICE_TTL,
        )

    @staticmethod
    def _release(zc, info) -> None:
        if zc is None:
            return
        try:
            if info is not None:
                zc.unregister_service(info)
        except Exception as exc:
            log.debug("注销 mDNS 记录失败：%s", exc)
        try:
            zc.close()
        except Exception as exc:
            log.debug("关闭 zeroconf 失败：%s", exc)
