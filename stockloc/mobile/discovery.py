"""局域网服务广播（mDNS / zeroconf）。

手机扫一次码后要「认对机器、IP 变了还能找回来」，所以广播里必须带一个每台电脑
独有的标识（server_id，见 identity.py）：

- 服务类型 ``_stockloc._tcp.local.``，实例名 ``StockLoc-<server_id 前 6 位>``。
  同一网段两台电脑实例名不同，不会互相覆盖；zeroconf 万一还是发现重名，会自己
  加 ``-2`` 后缀，``Discovery.instance`` / ``name_conflict`` 把这件事实报给面板。
- TXT：``id=<完整 server_id>``、``name=<电脑显示名，默认主机名>``、
  ``scheme=http|https``、``ver=1``、``path=/``。
- SRV 端口 = 服务实际监听端口；A 记录 = 本机当前所有局域网 IPv4。
- 后台线程每 POLL_INTERVAL 秒比一次 IP 与端口，变了就 ``update_service``。

约定：
- zeroconf 是可选依赖。没装时 available=False，start() 只把状态记成 unavailable，
  主程序和服务照常跑，只是手机不能自动发现。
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

SERVICE_TYPE = "_stockloc._tcp.local."
INSTANCE_PREFIX = "StockLoc"
TXT_VER = "1"
SERVICE_TTL = 120
HOST_TTL = 120
POLL_INTERVAL = 5.0
SCHEMES = ("http", "https")

try:  # 可选依赖：装坏了也当没装，不要让 import 把整个程序拖垮
    from zeroconf import ServiceInfo, Zeroconf

    ZC_AVAILABLE = True
except Exception:  # ImportError 为主
    ServiceInfo = None
    Zeroconf = None
    ZC_AVAILABLE = False


def mdns_instance(server_id: str) -> str:
    """实例名短标签（不含服务类型）：StockLoc-<前 6 位小写 hex>。"""
    short = str(server_id or "").strip().lower()[:6]
    return f"{INSTANCE_PREFIX}-{short}" if short else INSTANCE_PREFIX


def mdns_fqdn(server_id: str) -> str:
    return f"{mdns_instance(server_id)}.{SERVICE_TYPE}"


class Discovery:
    """一条 mDNS 广播的生命周期。由 MobileApp 在服务启动/停止时调用。"""

    def __init__(
        self,
        host: str = DEFAULT_HOST,
        *,
        server_id: str = "",
        name: str = "",
        scheme: str = "http",
        ips_provider: Callable[[], list[str]] = lan_ipv4_addresses,
        zc_factory: Callable[[], object] | None = None,
        poll_interval: float = POLL_INTERVAL,
    ):
        self.host = host
        self.server_id = str(server_id or "").strip().lower()
        self.name = (name or "").strip() or socket.gethostname() or INSTANCE_PREFIX
        self.scheme = scheme if scheme in SCHEMES else "http"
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
        # 实例名：请求的名字 vs zeroconf 实际用的名字（重名时它会加 -2）。
        self._requested_name = mdns_fqdn(self.server_id)
        self._actual_name = ""
        self._name_conflict = False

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

    @property
    def instance(self) -> str:
        """实际广播的实例名短标签；重名时带 zeroconf 加的 ``-2`` 后缀。"""
        full = self._actual_name or self._requested_name
        suffix = "." + SERVICE_TYPE
        return full[: -len(suffix)] if full.endswith(suffix) else full

    @property
    def name_conflict(self) -> bool:
        """zeroconf 有没有因为重名改过实例名。"""
        return self._name_conflict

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
                self._note_name(info)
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
            "mDNS 广播已启动：%s（%s）→ %s.local:%s",
            self.instance,
            self.server_id or "无 server_id",
            self.host,
            self._port,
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
        self._actual_name = ""
        self._name_conflict = False
        if not ZC_AVAILABLE:
            self._state = "unavailable"
            self._error = "未安装 zeroconf"
        else:
            self._state = "off"
            self._error = ""

    def set_port(self, port: int) -> bool:
        """服务换了监听端口：立刻按新端口刷一次 SRV（没在广播就只记下来）。"""
        self._port = int(port)
        return self.refresh() if self.running else False

    def refresh(self) -> bool:
        """本机地址或监听端口变了就重新注册；返回是否发生了更新。"""
        with self._lock:
            zc, old, old_ips = self._zc, self._info, self._ips
        if zc is None:
            return False
        ips = self._collect_ips()
        # 端口也要比：服务换端口后手机得靠新的 SRV 端口连回来。
        if ips == old_ips and (old is None or int(old.port) == self._port):
            return False
        try:
            if not ips:
                # 网卡全掉了：先注销，等地址回来再发，别让手机解析到旧 IP。
                if old is not None:
                    zc.unregister_service(old)
                with self._lock:
                    self._info = None
                    self._ips = ()
                    self._actual_name = ""
                    self._name_conflict = False
                self._state = "running"
                self._error = ""
                log.info("mDNS：本机暂无局域网地址，已暂停广播")
                return True

            info = self._build_info(ips)
            if old is None:
                zc.register_service(info, allow_name_change=True)
                self._note_name(info)
            else:
                update = getattr(zc, "update_service", None)
                if update is not None:
                    update(info)
                else:  # 很老的 zeroconf 没有 update_service
                    zc.unregister_service(old)
                    zc.register_service(info, allow_name_change=True)
                    self._note_name(info)
            with self._lock:
                self._info = info
                self._ips = ips
            self._state = "running"
            self._error = ""
            log.info(
                "mDNS 已更新：%s → %s.local:%s (%s)",
                self.instance,
                self.host,
                self._port,
                ", ".join(ips),
            )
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
            self._requested_name,
            addresses=[socket.inet_aton(ip) for ip in ips],
            port=self._port,
            properties={
                "id": self.server_id,
                "name": self.name,
                "scheme": self.scheme,
                "ver": TXT_VER,
                "path": "/",
            },
            server=f"{self.host}.",
            host_ttl=HOST_TTL,
            other_ttl=SERVICE_TTL,
        )

    def _note_name(self, info) -> None:
        """记住 zeroconf 实际用的名字；被改名（重名冲突）时留一行日志。"""
        actual = str(getattr(info, "name", "") or self._requested_name)
        was = self._name_conflict
        self._actual_name = actual
        self._name_conflict = actual != self._requested_name
        if self._name_conflict and not was:
            log.warning(
                "mDNS 实例名冲突，已改为 %s（原 %s）",
                self.instance,
                self._requested_name,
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
