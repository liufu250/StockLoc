"""待购买清单的比价逻辑：立创候选、规则匹配、金额汇总（纯逻辑）。

页面在 ``ui/buy_page.py``，清单读写与字段定义在 ``stockloc/buylist.py``。

为什么要有「规则复核」：立创的公开接口是关键词搜索，返回的是同类料里最靠前
的几条。阻容只要一条同值同封装的候选就能用；芯片必须型号主体能对上，否则
换一颗芯片就是换一个电路。所以：

* :func:`match_confidence` 打分（阻容按数值+封装，芯片按型号主体，封装加减分）；
* :func:`search_item` 最多给 4 条候选，按分数从高到低；
* :func:`apply_candidate` 只有在达到 :func:`threshold_for` 时才写回，
  低分候选只列出来让人自己点，不猜。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable

from .bom import (
    display_pn,
    package_of,
    value_key,
)
from .buylist import BuyItem
from .jlc import JlcLookup, JlcPart

MAX_CANDIDATES = 4
# 阻容拼的是数值+封装，关键词搜索第一条同值同封装就够用；芯片要求更严。
PASSIVE_MIN = 0.60
CHIP_MIN = 0.90
HIGH_CONFIDENCE = CHIP_MIN


def _norm(text: str) -> str:
    """型号比较：忽略大小写、空格、连字符、括号和常见型号后缀。"""
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(text or "").lower())


def _same_package(ours: str, theirs: str) -> bool | None:
    """封装是否一致；两边都没写时返回 None（不参与打分）。

    立创的封装比 BOM 写得细（``LQFP-48(7x7)`` vs ``LQFP-48``），所以先看
    归一化后的包含关系，只差一点的（``SOT-23`` / ``SOT-23-6``）不算不一致。
    """
    ours_key = _norm(ours)
    theirs_key = _norm(theirs)
    if not ours_key or not theirs_key:
        return None
    if ours_key == theirs_key:
        return True
    if ours_key in theirs_key or theirs_key in ours_key:
        return True
    return False


def _value_key_of(text: str) -> tuple[str, str] | None:
    return value_key((text or "").strip())


def _part_value(part: JlcPart) -> tuple[str, str] | None:
    """候选的阻容值：优先看属性里的阻值/容值，其次看型号（型号里也可能写着 1002）。"""
    for name, value in part.attrs:
        if name in ("阻值", "容值"):
            key = _value_key_of(value)
            if key is not None:
                return key
    if part.model:
        for name, value in part.attrs:
            if name in ("阻值", "容值"):
                continue
            key = _value_key_of(value)
            if key is not None:
                return key
    return None


def match_confidence(item: BuyItem, part: JlcPart) -> float:
    """一行待购买料和一条立创候选的匹配度（0–1）。"""
    if item.lcsc and item.lcsc == part.code.upper():
        return 1.0  # 已经存过编号，直接认定

    ours = _norm(item.base or item.pn)
    ours_value = _value_key_of(item.base or item.pn)
    theirs_value = _part_value(part)
    score = 0.0

    if ours_value is not None and theirs_value is not None:
        # 阻容：数值就是身份，值对上满分，值不对直接判负。
        score = 1.0 if ours_value == theirs_value else 0.0
    elif ours_value is not None:
        # 阻容但候选没写阻值/容值：只能当「扫描件」参考，不能自动采用。
        score = 0.35 if _same_package(item.package, part.package) else 0.0
    else:
        model = _norm(part.model)
        if ours and model:
            if ours == model:
                score = 1.0
            elif model.startswith(ours):
                score = 0.95
            elif ours in model or model in ours:
                score = 0.90
            else:
                score = 0.0
        elif model:
            score = 0.35  # 本行没型号，只能按关键词碰运气

    if score <= 0:
        return 0.0

    same = _same_package(item.package, part.package)
    if same is True:
        score += 0.05
    elif same is False:
        score -= 0.30

    if item.voltage and part.category == "电容":
        ours_v = _voltage(item.voltage)
        theirs_v = _attr_number(part, "耐压", "Voltage Rating")
        # 耐压只卡「够不够」，更高耐压同样能用（体积/价格可能变贵）。
        if ours_v is not None and theirs_v is not None and theirs_v < ours_v:
            score -= 0.25
    return round(max(0.0, min(1.0, score)), 2)


_VOLT_RE = re.compile(r"\d+(?:\.\d+)?")


def _voltage(text: str) -> float | None:
    """耐压里的数字：``16V`` / ``16V~50V`` / ``50 V`` 都取第一个数。"""
    match = _VOLT_RE.search(str(text or ""))
    return float(match.group(0)) if match else None


def _attr_number(part: JlcPart, *names: str) -> float | None:
    wanted = {name.lower() for name in names}
    for name, value in part.attrs:
        if name.lower() in wanted:
            return _voltage(value)
    return None


@dataclass
class Candidate:
    """一条立创候选；``confidence`` 是相对本行的匹配度。"""

    code: str
    model: str = ""
    package: str = ""
    price: float | None = None
    stock: int | None = None
    confidence: float = 0.0
    matched_by: str = "code"

    @property
    def label(self) -> str:
        bits = [self.code]
        if self.model:
            bits.append(self.model)
        if self.package:
            bits.append(self.package)
        if self.price is not None:
            bits.append(f"¥{self.price:g}")
        bits.append(f"{self.confidence:.0%}")
        return " · ".join(bits)

    @property
    def confident(self) -> bool:
        return self.confidence >= 0.9

    @property
    def usable(self) -> bool:
        """阻容放宽到 0.6（值+封装对上就够），芯片要 0.9。"""
        return self.confidence >= PASSIVE_MIN


@dataclass
class SearchResult:
    """一行料的查价结果：候选列表 + 失败原因。"""

    pn: str
    candidates: list[Candidate] = field(default_factory=list)
    error: str = ""
    queries: list[str] = field(default_factory=list)

    @property
    def best(self) -> Candidate | None:
        return self.candidates[0] if self.candidates else None

    @property
    def best_usable(self) -> Candidate | None:
        best = self.best
        if best is None or not best.usable:
            return None
        return best


def search_queries(item: BuyItem) -> list[str]:
    """按可信度从高到低给关键词：编号 → 型号+封装 → 值+封装；最多 3 条。

    同一个关键词只查一次；``JlcLookup`` 自带缓存，重复查询不会重复打接口。
    """
    queries: list[str] = []
    if item.lcsc:
        queries.append(item.lcsc)
    base = display_pn(item.base or item.pn)
    model = base
    spec = package_of(item.package)
    if base:
        queries.append(f"{model} {spec}".strip() if spec else model)
    if item.name and item.name not in ("其他", "（未建档）"):
        queries.append(f"{model} {item.name}".strip())
    seen: set[str] = set()
    unique: list[str] = []
    for query in queries:
        key = query.strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        unique.append(query.strip())
    return unique[:3]


def _to_candidate(part: JlcPart, confidence: float) -> Candidate:
    return Candidate(
        code=part.code,
        model=part.model,
        package=part.package,
        # 价格只用来「有哪些料」的初步排序，正式金额一律走 lcsc_cny 的人民币
        # 阶梯价：jlc 接口给的 shopCostPrice 和中文站实际价对不上（差 3 倍）。
        price=part.cny_price,
        stock=part.stock,
        confidence=confidence,
        matched_by=part.matched_by,
    )


def candidates_from_part(
    item: BuyItem, part: JlcPart, minimum: float = 0.30
) -> list[Candidate]:
    candidate = _to_candidate(part, match_confidence(item, part))
    return [candidate] if candidate.confidence >= minimum else []


def search_item(
    item: BuyItem,
    lookup: JlcLookup,
    *,
    max_candidates: int = MAX_CANDIDATES,
    minimum: float = 0.30,
) -> SearchResult:
    """逐关键词查立创，凑够高分候选就收手。

    失败原因只留最后一条（页面显示一行就够）；``JlcLookup`` 自己会限速重试。
    """
    queries = search_queries(item)
    result = SearchResult(pn=item.pn, queries=list(queries))
    found: dict[str, Candidate] = {}
    errors: list[str] = []
    for query in queries:
        part = lookup.get(query)
        if part is None:
            errors.append(lookup.last_error or "查询失败")
            continue
        candidate = _to_candidate(part, match_confidence(item, part))
        old = found.get(candidate.code)
        if old is None or candidate.confidence > old.confidence:
            found[candidate.code] = candidate
        best = max(found.values(), key=lambda c: c.confidence)
        if len(found) >= max_candidates or best.confidence >= HIGH_CONFIDENCE:
            break
    usable = [
        candidate for candidate in found.values()
        if candidate.confidence >= minimum
    ]
    result.candidates = sorted(
        usable, key=lambda c: (-c.confidence, c.code)
    )[:max_candidates]
    if not result.candidates:
        result.error = errors[-1] if errors else "没找到同型号的立创料"
    return result


def search_all(
    items: Iterable[BuyItem],
    lookup: JlcLookup,
    *,
    skip_known: bool = False,
    max_items: int | None = None,
) -> list[SearchResult]:
    """批量查价（要在后台线程里跑）：逐行调用 :func:`search_item`。

    ``skip_known`` 时跳过「已经有编号**且**已经有阶梯价」的行（页面「只查没查过的」）。
    有编号没阶梯价的还要再查：编号只说明是哪颗料，价得另外去商城读。
    查询失败不抛异常，原因写在每一条 ``SearchResult.error`` 里。
    """
    results: list[SearchResult] = []
    for item in items:
        if max_items is not None and len(results) >= max_items:
            break
        if skip_known and item.lcsc and item.lcsc_tiers:
            continue
        results.append(search_item(item, lookup))
    return results


def batch_apply(
    items: Iterable[BuyItem], results: Iterable[SearchResult], stamp: str
) -> int:
    """把一批查价结果里「够可信」的最佳候选写回；返回写入条数。"""
    by_pn = {item.pn: item for item in items}
    written = 0
    for result in results:
        item = by_pn.get(result.pn)
        if item is None:
            continue
        best = result.best
        if best is None:
            continue
        if apply_candidate(item, best, stamp):
            written += 1
    return written


def threshold_for(item: BuyItem) -> float:
    """自动采用的门槛：阻容只要值+封装对上（0.6），其它必须型号主体一致（0.9）。"""
    return PASSIVE_MIN if value_key(item.base or item.pn) else CHIP_MIN


def apply_candidate(
    item: BuyItem, candidate: Candidate, stamp: str, *, force: bool = False
) -> bool:
    """把候选写回清单（编号/型号/封装/库存/查询时间）。

    默认只写达到 :func:`threshold_for` 门槛的候选；低分候选要人点一次
    （``force=True``，页面里是「采用这条」），免得搜索第一条就把错料写进去。

    这里**不写价格**：此处的 ``candidate.price`` 只是 SM 接口的参考价，和立创
    中文站实际价对不上。编号定下来后，价格由 ``ui/lcsc_fetch.py`` 去中文站读
    阶梯价，再写 ``lcsc_tiers`` / ``lcsc_moq`` / ``lcsc_price``。
    """
    if not force and candidate.confidence < threshold_for(item):
        return False
    item.lcsc = candidate.code.upper()
    item.lcsc_model = candidate.model
    item.lcsc_package = candidate.package
    item.lcsc_stock = candidate.stock
    item.lcsc_at = stamp
    item.multi_package = False
    return True


def clear_lcsc(item: BuyItem) -> None:
    item.lcsc = ""
    item.lcsc_model = ""
    item.lcsc_package = ""
    item.lcsc_price = None
    item.lcsc_tiers = []
    item.lcsc_moq = 0
    item.lcsc_stock = None
    item.lcsc_at = ""


def summarize(items: Iterable[BuyItem]) -> dict[str, float]:
    """页面顶部汇总：条数、缺口数、实际要买的数量、已知金额、缺价条数。

    ``qty`` 是缺口合计；``buy_qty`` 是「按起订量/整包算完以后真要买多少个」，
    金额按后者算，所以这两个数经常不一样（15 个缺口遇上 100 个起订就是买 100）。
    """
    rows = list(items)
    qty = sum(int(item.qty or 0) for item in rows)
    buy_qty = 0
    for item in rows:
        lcsc_buy = item.lcsc_buy[0]
        taobao_buy = item.taobao_buy[0]
        known = [n for n in (lcsc_buy, taobao_buy) if n]
        buy_qty += min(known) if known else int(item.qty or 0)
    amount = sum(item.amount or 0.0 for item in rows)
    priced = sum(1 for item in rows if item.best_price is not None)
    ordered = sum(1 for item in rows if item.status != "待购买")
    return {
        "items": len(rows),
        "qty": float(qty),
        "buy_qty": float(buy_qty),
        "amount": round(amount, 4),
        "priced": float(priced),
        "unpriced": float(len(rows) - priced),
        "ordered": float(ordered),
    }


def taobao_keyword(item: BuyItem) -> str:
    """淘宝搜索词：型号/值 + 封装 + 类型（和页面用的是同一个拼法）。"""
    from .buylist import taobao_query

    return taobao_query(item)


__all__ = [
    "Candidate",
    "CHIP_MIN",
    "HIGH_CONFIDENCE",
    "MAX_CANDIDATES",
    "PASSIVE_MIN",
    "SearchResult",
    "apply_candidate",
    "candidates_from_part",
    "clear_lcsc",
    "match_confidence",
    "search_item",
    "search_queries",
    "summarize",
    "taobao_keyword",
    "threshold_for",
]
