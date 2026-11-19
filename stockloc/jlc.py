"""嘉立创（JLC/立创商城）元件参数查询：纯后端，不做 UI。

焊接页的候选对比表按分类给行：电阻只看阻值 / 精度 / 封装，电容多一行耐压，
IC 和其它元件直接列嘉立创返回的全部 attributes。查询接口是嘉立创 PCB 公开的
选料接口，不需要鉴权：

    POST https://jlcpcb.com/api/overseas-pcb-order/v1/shoppingCart/smtGood/selectSmtComponentList
    {"keyword": "C25804", "currentPage": 1, "pageSize": 1}

设计约束：

* ``get()`` 失败不抛异常，返回 ``None``，原因放 ``last_error``；
* ``search()`` 一次取多颗候选（pageSize=limit），带分档价格、库存和起订量，
  供 ``lcsc_match`` 做「性能优先、价格最低」的自动匹配；
* 缓存独立存 ``data/jlc_cache.json``，TTL 30 天，不写库存库；
* 全局限速 ≤ 1 请求/秒，后台线程池最多 2 个并发；
* 关键词搜索可能匹配到别的型号，结果标 ``matched_by="keyword"``，UI 要提示。
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.request
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, Mapping

ENDPOINT = (
    "https://jlcpcb.com/api/overseas-pcb-order/v1/shoppingCart/smtGood/"
    "selectSmtComponentList"
)
USER_AGENT = "StockLoc/0.2 (+local)"
TIMEOUT = 8.0
RETRY_DELAY = 1.0
CACHE_TTL = 30 * 24 * 3600  # 30 天；立创参数基本不变，过期只是兜底
CODE_RE = re.compile(r"^C\d+$", re.IGNORECASE)

# 属性名中文化：没在表里的保留英文原名，绝不丢弃。
ATTR_ZH: dict[str, str] = {
    "Resistance": "阻值",
    "Capacitance": "容值",
    "Tolerance": "精度",
    "Voltage Rating": "耐压",
    "Power(Watts)": "功率",
    "Temperature Coefficient": "温度系数/介质",
    "Operating Temperature": "工作温度",
    "Single supply": "单电源电压",
    "Vos - Input Offset Voltage": "输入失调电压",
    "Gain Bandwidth Product": "增益带宽积",
    "Number of Channels": "通道数",
    "Slew Rate": "压摆率",
    "Input Offset Current(Ios)": "输入失调电流",
    "Common Mode Rejection Ratio(CMRR)": "共模抑制比",
    "Output Current": "输出电流",
    "Voltage - Supply": "供电电压",
    "CPU Core": "内核",
    "CPU Maximum Speed": "主频",
    "Program Storage Size": "Flash",
    "RAM Size": "RAM",
    "ADC (Bit)": "ADC 位数",
    "Number of I/O": "IO 数",
    "EEPROM": "EEPROM",
    "Oscillator Type": "振荡器",
    # 实测样本里出现、但上面没列到的常用项
    "Voltage-Supply(Max)": "最大电压",
    "Type": "类型",
}


def _norm(name: str) -> str:
    """属性名归一化：忽略大小写、空格、连字符和括号差异。"""
    return re.sub(r"[^a-z0-9]+", "", str(name).lower())


_ATTR_INDEX = {_norm(k): v for k, v in ATTR_ZH.items()}


def attr_zh(name: str) -> str:
    """英文属性名 → 中文；未收录的原样返回。"""
    return _ATTR_INDEX.get(_norm(name), name)


# 分类关键词：先看立创的 componentTypeEn / firstSortName，判不出再用属性兜底。
_RESISTOR_WORDS = ("resistor", "resistance", "电阻")
_CAPACITOR_WORDS = ("capacitor", "capacitance", "电容")
_IC_WORDS = (
    "integrated",
    "microcontroller",
    "mcu",
    "amplifier",
    "regulator",
    "interface",
    "logic",
    "op amp",
    "opamp",
    "sensor",
    "memory",
    "adc",
    "dac",
    "driver",
    "chip",
)


def classify(
    component_type: str = "",
    first_sort: str = "",
    attrs: Iterable[tuple[str, str]] = (),
) -> str:
    """按立创分类字段判「电阻 / 电容 / IC / 其他」，判不出用属性名兜底。"""
    text = f"{component_type} {first_sort}".lower()
    if any(word in text for word in _RESISTOR_WORDS):
        return "电阻"
    if any(word in text for word in _CAPACITOR_WORDS):
        return "电容"
    if any(word in text for word in _IC_WORDS):
        return "IC"
    names = {_norm(name) for name, _value in attrs}
    if _norm("Resistance") in names:
        return "电阻"
    if _norm("Capacitance") in names:
        return "电容"
    return "其他"


@dataclass
class JlcPart:
    """嘉立创返回的一颗料；attrs 已按 ATTR_ZH 中文化，顺序保持接口原序。

    ``cny_price`` 是接口里的 ``shopCostPrice``（国际站/SMT 参考价，人民币），
    **不能当成交价用**：它和立创商城中文站的价差 3 倍多（C25900：0.00401
    vs 中文站 100+ ￥0.0102），也不带起订量。这里只留着做粗排和人工参考；
    待购买页的钱一律由 ``ui/lcsc_fetch.py`` 读中文站阶梯价后按实买数量算。
    ``usd_ladder`` 是国际站阶梯价（美元，同样只作参考）。
    """

    code: str
    model: str = ""
    brand: str = ""
    package: str = ""
    name: str = ""
    category: str = "其他"
    attrs: list[tuple[str, str]] = field(default_factory=list)
    describe: str = ""
    url: str = ""
    stock: int = 0
    fetched_at: str = ""
    # "code"：按 LCSC 编号查到的；"keyword"：按型号搜到的，可能不是同一颗
    matched_by: str = "code"
    # 价格按数量分档；接口价格只用于同批比较，不在界面写死币种。
    price_tiers: list[tuple[int, int, float]] = field(default_factory=list)
    initial_price: float = 0.0
    min_qty: int = 1
    library: str = ""
    cny_price: float | None = None
    usd_ladder: list[tuple[int, float]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.price_tiers = sorted(
            self.price_tiers, key=lambda item: item[0]
        )

    def to_dict(self) -> dict:
        data = asdict(self)
        data["attrs"] = [list(pair) for pair in self.attrs]
        data["price_tiers"] = [list(tier) for tier in self.price_tiers]
        data["usd_ladder"] = [
            [int(start), float(price)] for start, price in self.usd_ladder
        ]
        return data

    @classmethod
    def from_dict(cls, data: Mapping) -> "JlcPart":
        attrs = [
            (str(pair[0]), str(pair[1]))
            for pair in data.get("attrs", [])
            if isinstance(pair, (list, tuple)) and len(pair) >= 2
        ]
        tiers: list[tuple[int, int, float]] = []
        for tier in data.get("price_tiers", []) or []:
            if not isinstance(tier, (list, tuple)) or len(tier) < 3:
                continue
            try:
                tiers.append((int(tier[0]), int(tier[1]), float(tier[2])))
            except (TypeError, ValueError):
                continue
        try:
            stock = int(data.get("stock") or 0)
        except (TypeError, ValueError):
            stock = 0
        try:
            initial_price = float(data.get("initial_price") or 0)
        except (TypeError, ValueError):
            initial_price = 0.0
        try:
            min_qty = int(data.get("min_qty") or 1)
        except (TypeError, ValueError):
            min_qty = 1
        try:
            cny_price = float(data["cny_price"]) if data.get("cny_price") else None
        except (TypeError, ValueError):
            cny_price = None
        if cny_price is not None and cny_price <= 0:
            cny_price = None
        ladder: list[tuple[int, float]] = []
        for pair in data.get("usd_ladder") or []:
            try:
                ladder.append((int(pair[0]), float(pair[1])))
            except (TypeError, ValueError, IndexError):
                continue
        return cls(
            code=str(data.get("code") or ""),
            model=str(data.get("model") or ""),
            brand=str(data.get("brand") or ""),
            package=str(data.get("package") or ""),
            name=str(data.get("name") or ""),
            category=str(data.get("category") or "其他"),
            attrs=attrs,
            describe=str(data.get("describe") or ""),
            url=str(data.get("url") or ""),
            stock=stock,
            fetched_at=str(data.get("fetched_at") or ""),
            matched_by=str(data.get("matched_by") or "code"),
            price_tiers=sorted(tiers, key=lambda item: item[0]),
            initial_price=initial_price,
            min_qty=max(1, min_qty),
            library=str(data.get("library") or ""),
            cny_price=cny_price,
            usd_ladder=ladder,
        )

    def unit_price(self, qty: int = 1) -> float | None:
        """按数量取档位单价；没有价格返回 ``None``。

        数量小于第一档按第一档，超过最后一档按最后一档；``endNumber=-1``
        表示该档没有上限。接口偶尔不返回档位，退回 ``initial_price``。
        """
        qty = max(1, int(qty or 1))
        if not self.price_tiers:
            return self.initial_price or None
        for start, end, price in self.price_tiers:
            if qty >= start and (end < 0 or qty <= end):
                return price
        if qty < self.price_tiers[0][0]:
            return self.price_tiers[0][2]
        return self.price_tiers[-1][2]


def _now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _stamp(value: str) -> float:
    """ISO 时间戳 → epoch 秒；解析失败按 0（等于过期）处理。"""
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc
        ).timestamp()
    except (TypeError, ValueError):
        return 0.0


class _RateLimiter:
    """全局请求节流：两次实际请求之间至少间隔 ``min_interval`` 秒。"""

    def __init__(
        self,
        min_interval: float = 1.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.min_interval = float(min_interval)
        self._clock = clock
        self._sleep = sleep
        self._next = 0.0
        self._lock = threading.Lock()

    def acquire(self) -> None:
        with self._lock:
            now = self._clock()
            wait = self._next - now
            if wait > 0:
                self._sleep(wait)
                now = self._clock()
            self._next = now + self.min_interval


_GLOBAL_LIMITER = _RateLimiter()
_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="jlc")
_CACHE_LOCK = threading.RLock()


def _post(keyword: str, page_size: int, timeout: float) -> dict:
    body = json.dumps(
        {
            "keyword": keyword,
            "currentPage": 1,
            "pageSize": max(1, min(int(page_size), 50)),
        },
        ensure_ascii=False,
    ).encode("utf-8")
    request = urllib.request.Request(
        ENDPOINT,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read()
    return json.loads(raw.decode("utf-8"))


def _http_transport(keyword: str, timeout: float) -> dict:
    """真实网络请求；任何失败都抛异常，由 JlcLookup 统一重试/记录。"""
    return _post(keyword, 1, timeout)


def _http_transport_many(keyword: str, timeout: float, limit: int = 20) -> dict:
    """一次取多颗候选，给「最低价匹配」用。"""
    return _post(keyword, limit, timeout)


def _rows(response: Mapping) -> list[dict]:
    data = response.get("data") if isinstance(response, Mapping) else None
    info = data.get("componentPageInfo") if isinstance(data, Mapping) else None
    items = info.get("list") if isinstance(info, Mapping) else None
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, Mapping)]


def _text(item: Mapping, *keys: str) -> str:
    for key in keys:
        value = item.get(key)
        if value not in (None, ""):
            return str(value).strip()
    return ""


def _float(value: object) -> float | None:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _int(value: object, default: int = 0) -> int:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _prices(item: Mapping) -> list[tuple[int, int, float]]:
    """解析 ``componentPrices``；坏档位直接跳过，不拖垮整颗料。"""
    raw = item.get("componentPrices")
    tiers: list[tuple[int, int, float]] = []
    if isinstance(raw, list):
        for tier in raw:
            if not isinstance(tier, Mapping):
                continue
            price = _float(tier.get("productPrice"))
            if price is None or price <= 0:
                continue
            start = max(1, _int(tier.get("startNumber"), 1))
            end = _int(tier.get("endNumber"), -1)
            tiers.append((start, end, price))
    tiers.sort(key=lambda item: item[0])
    return tiers


def _parse_part(item: Mapping, matched_by: str) -> JlcPart | None:
    code = _text(item, "componentCode").upper()
    if not CODE_RE.match(code):
        return None

    raw_attrs = item.get("attributes")
    attrs: list[tuple[str, str]] = []
    if isinstance(raw_attrs, list):
        for attr in raw_attrs:
            if not isinstance(attr, Mapping):
                continue
            name = _text(
                attr,
                "attribute_name_en",
                "attributeNameEn",
                "attribute_name",
                "name",
            )
            if not name:
                continue
            value = _text(
                attr,
                "attribute_value_name",
                "attributeValueName",
                "attribute_value",
                "value",
            )
            attrs.append((attr_zh(name), value))

    try:
        stock = int(item.get("stockCount") or 0)
    except (TypeError, ValueError):
        stock = 0

    tiers = _prices(item)
    initial = _float(item.get("initialPrice"))
    if initial is None or initial <= 0:
        initial = tiers[0][2] if tiers else 0.0
    min_qty = max(1, _int(item.get("minPurchaseNum"), 1))

    return JlcPart(
        code=code,
        model=_text(item, "componentModelEn", "componentModel"),
        brand=_text(item, "componentBrandEn", "componentBrand"),
        package=_text(
            item, "componentSpecificationEn", "componentSpecification"
        ),
        name=_text(item, "componentName"),
        category=classify(
            _text(item, "componentTypeEn"),
            _text(item, "firstSortName"),
            attrs,
        ),
        attrs=attrs,
        describe=_text(item, "describe"),
        url=f"https://www.lcsc.com/search?q={code}",
        stock=stock,
        fetched_at=_now_utc(),
        matched_by=matched_by,
        price_tiers=tiers,
        initial_price=initial,
        min_qty=min_qty,
        library=_text(item, "componentLibraryType"),
        cny_price=_cny_price(item),
        usd_ladder=_ladder(item.get("componentPrices")),
    )


def _positive(value: object) -> float | None:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _cny_price(item: Mapping) -> float | None:
    """人民币参考价：``shopCostPrice`` 是嘉立创商城价，国际站阶梯价是美元。

    接口只给美元时退回阶梯价首档（页面会标注「美元参考」由 UI 处理），
    这里不做汇率换算——汇率是会漂的，显示出来就得负责。
    """
    price = _positive(item.get("shopCostPrice"))
    if price is None:
        price = _positive(item.get("initialPrice"))
    return price


def _ladder(raw: object) -> list[tuple[int, float]]:
    """阶梯价 ``[(起订量, 单价), ...]``，按起订量升序；坏数据跳过。"""
    if not isinstance(raw, list):
        return []
    ladder: list[tuple[int, float]] = []
    for row in raw:
        if not isinstance(row, Mapping):
            continue
        try:
            start = int(row.get("startNumber") or 0)
            price = float(row.get("productPrice") or 0)
        except (TypeError, ValueError):
            continue
        if price > 0:
            ladder.append((start, price))
    ladder.sort(key=lambda pair: pair[0])
    return ladder


class JlcLookup:
    """带缓存和限速的查询入口。

    ``transport`` / ``search_transport`` 只给测试注入：
    ``transport(keyword, timeout) -> dict``，返回接口原始 JSON；真实网络用
    模块内的 ``_http_transport``（单颗）和 ``_http_transport_many``（多候选）。
    """

    def __init__(
        self,
        cache_path: Path | str,
        *,
        transport: Callable[[str, float], dict] | None = None,
        search_transport: Callable[[str, float], dict] | None = None,
        limiter: _RateLimiter | None = None,
        ttl: float = CACHE_TTL,
        timeout: float = TIMEOUT,
        retry_delay: float = RETRY_DELAY,
        executor: ThreadPoolExecutor | None = None,
    ) -> None:
        self.cache_path = Path(cache_path)
        self.ttl = float(ttl)
        self.timeout = float(timeout)
        self.retry_delay = float(retry_delay)
        self.last_error = ""
        self._transport = transport or _http_transport
        # 测试注入的 transport 也拿来跑多结果搜索；生产用 pageSize=limit 的版本。
        self._search_transport = search_transport or transport
        self._limiter = limiter or _GLOBAL_LIMITER
        self._executor = executor or _EXECUTOR
        self._cache: dict[str, dict] | None = None
        self._search_cache: dict[tuple[str, int], tuple[float, list[JlcPart]]] = {}

    # ---- 缓存 ---------------------------------------------------------
    def _load(self) -> dict[str, dict]:
        with _CACHE_LOCK:
            if self._cache is not None:
                return self._cache
            try:
                with open(self.cache_path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                self._cache = data if isinstance(data, dict) else {}
            except (OSError, ValueError):
                self._cache = {}
            return self._cache

    def _fresh(self, key: str) -> JlcPart | None:
        """缓存命中且未过期才返回；过期/损坏一律当作没有。"""
        entry = self._load().get(key)
        if not isinstance(entry, Mapping):
            return None
        fetched = _stamp(str(entry.get("fetched_at") or ""))
        if not fetched or time.time() - fetched > self.ttl:
            return None
        part = JlcPart.from_dict(entry)
        return part if CODE_RE.match(part.code) else None

    def _store(self, key: str, part: JlcPart) -> None:
        payload = part.to_dict()
        with _CACHE_LOCK:
            cache = self._load()
            cache[key] = payload
            # 关键词命中的结果额外按真实编号存一份，下次直接查编号就能命中。
            if part.matched_by == "keyword" and part.code:
                cache[part.code] = payload
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.cache_path.with_name(self.cache_path.name + ".tmp")
            # 先合并磁盘上的其它实例写入，避免互相覆盖。
            disk: dict = {}
            try:
                with open(self.cache_path, "r", encoding="utf-8") as fh:
                    loaded = json.load(fh)
                if isinstance(loaded, dict):
                    disk = loaded
            except (OSError, ValueError):
                pass
            disk.update(cache)
            cache.clear()
            cache.update(disk)
            text = json.dumps(cache, ensure_ascii=False, indent=2) + "\n"
            with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.cache_path)

    # ---- 查询 ---------------------------------------------------------
    def get(self, keyword: str, refresh: bool = False) -> JlcPart | None:
        """按 LCSC 编号（C25804）或型号关键词查一颗料。

        命中缓存直接返回；失败返回 ``None``，原因写 ``last_error``，
        不把异常抛给 UI。
        """
        query = (keyword or "").strip()
        if not query:
            self.last_error = "查询为空"
            return None
        code_mode = bool(CODE_RE.match(query))
        cache_key = query.upper() if code_mode else query

        if not refresh:
            cached = self._fresh(cache_key)
            if cached is not None:
                self.last_error = ""
                return cached

        part = self._fetch(query, code_mode)
        if part is None:
            return None
        self._store(cache_key, part)
        self.last_error = ""
        return part

    def search(
        self, keyword: str, limit: int = 20, refresh: bool = False
    ) -> list[JlcPart]:
        """按关键词取多颗候选（带价格/库存），给最低价匹配用。

        结果只在本实例内存里缓存，不写 ``jlc_cache.json``；失败返回空列表，
        原因写 ``last_error``。查询同样走全局限速和失败重试 1 次。
        """
        query = (keyword or "").strip()
        if not query:
            self.last_error = "查询为空"
            return []
        limit = max(1, min(int(limit), 50))
        key = (query.casefold(), limit)
        if not refresh:
            cached = self._search_cache.get(key)
            if cached is not None and time.time() - cached[0] <= self.ttl:
                self.last_error = ""
                return list(cached[1])

        parts = self._search_fetch(query, limit)
        if parts is None:
            return []
        self._search_cache[key] = (time.time(), list(parts))
        self.last_error = ""
        return parts

    def _search_fetch(self, query: str, limit: int) -> list[JlcPart] | None:
        error = ""
        for attempt in range(2):  # 首次 + 失败重试 1 次
            if attempt and self.retry_delay > 0:
                time.sleep(self.retry_delay)
            try:
                self._limiter.acquire()
                if self._search_transport is not None:
                    response = self._search_transport(query, self.timeout)
                else:
                    response = _http_transport_many(
                        query, self.timeout, limit
                    )
            except Exception as exc:  # 网络/HTTP/JSON 都归到这里
                error = f"请求失败：{exc}"
                continue
            parts: list[JlcPart] = []
            seen: set[str] = set()
            for item in _rows(response):
                part = _parse_part(item, "keyword")
                if part is None or part.code in seen:
                    continue
                seen.add(part.code)
                parts.append(part)
                if len(parts) >= limit:
                    break
            if parts:
                return parts
            error = "响应里没有有效的元件"
        self.last_error = error or "查询失败"
        return None

    def _fetch(self, query: str, code_mode: bool) -> JlcPart | None:
        error = ""
        for attempt in range(2):  # 首次 + 失败重试 1 次
            if attempt:
                if self.retry_delay > 0:
                    time.sleep(self.retry_delay)
            try:
                self._limiter.acquire()
                response = self._transport(query, self.timeout)
            except Exception as exc:  # 网络/HTTP/JSON 都归到这里
                error = f"请求失败：{exc}"
                continue
            part = self._pick_part(response, query, code_mode)
            if part is not None:
                return part
            error = "响应里没有有效的元件（或编号不匹配）"
        self.last_error = error or "查询失败"
        return None

    @staticmethod
    def _pick_part(
        response: Mapping, query: str, code_mode: bool
    ) -> JlcPart | None:
        for item in _rows(response):
            part = _parse_part(item, "code" if code_mode else "keyword")
            if part is None:
                continue
            if code_mode and part.code.upper() != query.upper():
                continue
            return part
        return None

    # ---- 后台预热 -----------------------------------------------------
    def warm(self, keys: Iterable[str]) -> Future:
        """后台预热一批编号/型号，返回整批完成的 Future（值是成功条数）。

        去重、跳过已有缓存；网络请求在 2 线程池里跑，不阻塞 UI。
        """
        todo: list[str] = []
        seen: set[str] = set()
        for raw in keys:
            key = (raw or "").strip()
            if not key:
                continue
            norm = key.upper() if CODE_RE.match(key) else key
            if norm in seen:
                continue
            seen.add(norm)
            if self._fresh(norm) is not None:
                continue
            todo.append(key)

        done: Future = Future()
        if not todo:
            done.set_result(0)
            return done

        lock = threading.Lock()
        state = {"left": len(todo), "ok": 0}

        def _tick(future: Future) -> None:
            with lock:
                state["left"] -= 1
                try:
                    if future.result() is not None:
                        state["ok"] += 1
                except Exception:
                    pass
                if state["left"] == 0:
                    done.set_result(state["ok"])

        for key in todo:
            future = self._executor.submit(self.get, key)
            future.add_done_callback(_tick)
        return done


def _pick(data: Mapping, *keys: str) -> str:
    for key in keys:
        value = data.get(key)
        if value not in (None, ""):
            return str(value).strip()
    return "—"


def _lookup_attr(part: JlcPart, *names: str) -> str:
    """从 JlcPart.attrs 里取属性值；names 可以是英文原名或中文名。"""
    wanted = set(names)
    wanted.update(attr_zh(name) for name in names)
    wanted_norm = {_norm(name) for name in names}
    for name, value in part.attrs:
        if name in wanted or _norm(name) in wanted_norm:
            return value or "—"
    return "—"


def compare_rows(
    category: str, ours: Mapping, theirs: JlcPart
) -> list[tuple[str, str, str]]:
    """生成对比表行 ``(字段名, 本行值, 候选值)``，缺失统一 ``—``。

    * 电阻：阻值 / 精度 / 封装；
    * 电容：容值 / 精度 / 耐压 / 封装；
    * IC / 其他：型号 / 品牌 / 封装 + 全部 attributes（总行数最多 16）。
    """
    ours = ours or {}
    if category == "电阻":
        return [
            (
                "阻值",
                _pick(ours, "value", "resistance", "spec"),
                _lookup_attr(theirs, "Resistance"),
            ),
            (
                "精度",
                _pick(ours, "tolerance", "precision"),
                _lookup_attr(theirs, "Tolerance"),
            ),
            (
                "封装",
                _pick(ours, "footprint", "package", "spec"),
                theirs.package or "—",
            ),
        ]
    if category == "电容":
        return [
            (
                "容值",
                _pick(ours, "value", "capacitance", "spec"),
                _lookup_attr(theirs, "Capacitance"),
            ),
            (
                "精度",
                _pick(ours, "tolerance", "precision"),
                _lookup_attr(theirs, "Tolerance"),
            ),
            (
                "耐压",
                _pick(ours, "voltage"),
                _lookup_attr(theirs, "Voltage Rating"),
            ),
            (
                "封装",
                _pick(ours, "footprint", "package", "spec"),
                theirs.package or "—",
            ),
        ]

    rows: list[tuple[str, str, str]] = [
        (
            "型号",
            _pick(ours, "model", "pn"),
            theirs.model or "—",
        ),
        (
            "品牌",
            _pick(ours, "brand", "manufacturer"),
            theirs.brand or "—",
        ),
        (
            "封装",
            _pick(ours, "footprint", "package"),
            theirs.package or "—",
        ),
    ]
    for name, value in theirs.attrs:
        rows.append((name, _pick(ours, name), value or "—"))
    return rows[:16]


__all__ = [
    "ATTR_ZH",
    "JlcLookup",
    "JlcPart",
    "attr_zh",
    "classify",
    "compare_rows",
]
