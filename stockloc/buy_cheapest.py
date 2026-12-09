"""待购买：在立创候选里挑「性能对得上、真买下来最便宜」的那颗（纯逻辑）。

为什么单独一层：``buy_search`` 只按「匹配度」取第一条候选，不看价格；
``lcsc_match`` 已经会「先按性能筛、再按总价排」，但它排的是选料接口的参考价
（``shopCostPrice``），和立创商城中文站的实际价差 3 倍多，不能当钱用。待购买页
要回答的是「买这些一共多少钱」，所以分两步走：

1. :func:`plan_for_item` 用 :mod:`stockloc.lcsc_match` 的规则筛出**性能等价**的
   候选（阻值/容值、封装、耐压、介质、精度、型号主体），先按参考价排一遍，给出
   值得去商城读价的 ``shortlist``（默认最便宜的 3 颗）；
2. :meth:`CheapestPlan.with_quotes` 把商城读回来的真实阶梯价/起订量按**这一行的
   采购数**落档算小计，再按小计从低到高重排——这一步才是「最便宜」。

**更快的路子（默认走这条）**：立创搜索结果页的每张卡片本身就带完整价格梯度，
一次页面加载就能拿到整页候选的真价（见 :mod:`stockloc.lcsc_card`）。所以
:func:`plan_from_cards` 直接把「卡片 → 候选 → 按真价排序」一步做完，不必为了
一颗料再开一次商品页；:func:`plan_for_item` + :meth:`with_quotes` 保留给
「查立创价」和候选弹窗这类只有编号、没有搜索页的场景。

沿用待购买页现有的两条规矩：

* 参考价只用来排序，**不当钱**：不进表格金额、不进合计、不进 CSV；
* 没有商城阶梯价就没有金额，宁可显示「待读价」。

性能匹配的判定不在这里重写：一律走 :func:`stockloc.lcsc_match.evaluate_part`，
免得「待购买」和「采购单」两边对同一颗料给出不同结论。

库存只当「软条件」：选料接口报的 ``stockCount`` 不是商城的实时库存，报 0 也可能
是有货的，所以库存不够的候选照样列出来、只是排在后面，并在界面上标一句，让人
下单前自己核对——绝不因为接口没写库存就把整行判死。搜索卡片上的「现货 42KK+」
是约数，采集时一律不写入库存（按「不知道」处理）。
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Mapping

from .buylist import BuyItem, fmt_money, fmt_total, now_text
from .lcsc_card import cards_parts
from .lcsc_cny import LcscQuote, card_quotes, normalize_code, quote_total
from .lcsc_match import (
    MatchSpec,
    ScoredPart,
    collect_candidates,
    evaluate_part,
    spec_from_fields,
)

# 值得去商城读真价的最便宜候选数：每读一颗要开一次商品页（1~2 秒）
SHORTLIST_SIZE = 3
# 一次关键词取多少条候选（接口 pageSize 上限 50）
SEARCH_LIMIT = 50
# 关键词最多查几次（「值+封装」和「值+封装+精度/耐压」）
MAX_QUERIES = 2
# 候选列表最多留多少条（界面表格要能看）
MAX_OPTIONS = 12
MAX_INCOMPATIBLE = 3


def item_qty(item: BuyItem) -> int:
    """这一行「要买几个」：采购数 → 缺口 → 1（都向上取整）。"""
    for value in (item.qty, item.gap):
        try:
            number = float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        if number > 0:
            return int(number + 0.999999)
    return 1


def spec_for_item(item: BuyItem) -> MatchSpec:
    """待购买的一行 → 立创匹配要求（行里没写的性能项不参与筛选）。

    只用 ``name``（「贴片电阻」「MLCC」这类），**不用** ``note``：备注是人写的
    自由文本，里面出现「50V」「1%」这种字样会把匹配条件改严，反而搜不到料。
    """
    return spec_from_fields(
        item.base or item.pn,
        name=item.name,
        spec=item.package,
        voltage=item.voltage,
        dielectric=item.dielectric,
        tolerance=item.tolerance,
        qty=item_qty(item),
    )


def _round(value: float | None) -> float | None:
    return None if value is None else round(float(value), 6)


def _stock_short(stock: int | None, buy_qty: int | None) -> bool:
    """库存是否不够：两边都读到了才算（读不到不猜，见模块说明）。"""
    if not stock or not buy_qty:
        return False
    return int(stock) < int(buy_qty)


@dataclass
class CheapestOption:
    """一条候选：性能是否对得上 + 按这一行采购数算出来的钱。

    ``ref_*`` 是选料接口的参考价（只用来排序）；``tiers`` / ``total`` 只有去商城
    读过这一颗的阶梯价之后才有，``total`` 才是「这一行真花的钱」。
    """

    code: str
    model: str = ""
    package: str = ""
    library: str = ""
    stock: int | None = None
    # 性能（值/封装/耐压/介质/精度/型号）对得上；库存不够不影响这一项
    compatible: bool = True
    # 性能对得上，但接口报的库存不够（软条件，见模块说明）
    stock_short: bool = False
    reasons: list[str] = field(default_factory=list)
    ref_price: float | None = None
    order_qty: int = 1
    ref_total: float | None = None
    tiers: list[tuple[int, float]] = field(default_factory=list)
    moq: int = 0
    buy_qty: int | None = None
    unit: float | None = None
    total: float | None = None
    matched_by: str = "keyword"
    fetched_at: str = ""

    @property
    def priced(self) -> bool:
        """有没有商城价（没有就不算钱，也不参与「最便宜」的结论）。"""
        return self.total is not None

    @property
    def sort_price(self) -> float | None:
        """排序用的价：有商城小计就按小计，没有就退回参考价（仅排序）。"""
        return self.total if self.total is not None else self.ref_total

    @property
    def why(self) -> str:
        """「说明」列：为什么能买 / 为什么不能买。"""
        return "；".join(text for text in self.reasons if text)

    @property
    def label(self) -> str:
        bits = [self.code]
        if self.model:
            bits.append(self.model)
        if self.package:
            bits.append(self.package)
        if self.priced:
            bits.append(
                f"¥{fmt_money(self.unit)}×{self.buy_qty}=¥{fmt_total(self.total)}"
            )
        elif self.ref_price is not None:
            bits.append(f"参考¥{fmt_money(self.ref_price)}")
        return " · ".join(bits)


def _rank_key(option: CheapestOption) -> tuple:
    """性能对得上的排前面；有商城价的排在只有参考价的前面，再按价从低到高。"""
    price = option.sort_price
    return (
        0 if option.compatible else 1,
        0 if option.priced else 1,
        0 if not option.stock_short else 1,
        price if price is not None else float("inf"),
        0 if (option.library or "").lower() == "base" else 1,
        option.code,
    )


def order_options(options: list[CheapestOption]) -> list[CheapestOption]:
    """兼容的按「真价 → 参考价」排，不兼容的只留几条给人看。"""
    ordered = sorted(options, key=_rank_key)
    compatible = [item for item in ordered if item.compatible]
    incompatible = [item for item in ordered if not item.compatible]
    return compatible[:MAX_OPTIONS] + incompatible[:MAX_INCOMPATIBLE]


def option_from_scored(scored: ScoredPart) -> CheapestOption:
    """``lcsc_match`` 打过分的一颗 → 候选（库存不够算「软不兼容」）。"""
    part = scored.part
    return CheapestOption(
        code=(part.code or "").upper(),
        model=part.model,
        package=part.package,
        library=part.library,
        stock=int(part.stock or 0),
        # evaluate_part 把「库存不足」也记成 compatible=False；这里用 perf_ok
        # 拆回来，免得接口没写库存就把整行判死（商城页的现货才是准的）。
        compatible=bool(scored.perf_ok),
        stock_short=not bool(scored.stock_ok),
        reasons=[text for text in scored.reasons if text],
        ref_price=part.cny_price,
        order_qty=int(scored.order_qty or 1),
        ref_total=_round(scored.total_price),
        matched_by=part.matched_by,
    )


@dataclass
class CheapestPlan:
    """一行的比价方案：候选列表 + 建议去读价的编号 + 失败原因。"""

    pn: str
    spec: MatchSpec
    qty: int = 1
    options: list[CheapestOption] = field(default_factory=list)
    shortlist: list[str] = field(default_factory=list)
    queries: list[str] = field(default_factory=list)
    error: str = ""

    @property
    def compatible(self) -> list[CheapestOption]:
        return [item for item in self.options if item.compatible]

    @property
    def best(self) -> CheapestOption | None:
        """最便宜的兼容候选（``options`` 已排好序，取第一条）。"""
        for item in self.options:
            if item.compatible:
                return item
        return None

    @property
    def priced(self) -> list[CheapestOption]:
        """读过商城价的兼容候选，从便宜到贵。"""
        return [item for item in self.compatible if item.priced]

    @property
    def needs_price(self) -> list[str]:
        """还没读商城价、值得去读的编号（最便宜的几颗）。"""
        return [
            item.code
            for item in self.compatible
            if not item.priced and item.code
        ][:SHORTLIST_SIZE]

    def with_quotes(self, quotes: Mapping[str, LcscQuote]) -> "CheapestPlan":
        """把商城读回来的阶梯价填进候选，按「这一行真要花多少钱」重排。

        没读到价（``quote`` 缺/``ok`` 为假）的候选保持原样，只靠参考价排——它们
        不会被当成「最便宜」写进清单，因为 ``total`` 仍然是 ``None``。
        """
        by_code: dict[str, LcscQuote] = {}
        for code, quote in (quotes or {}).items():
            if not isinstance(quote, LcscQuote):
                continue
            key = normalize_code(code) or str(code or "").strip().upper()
            if key:
                by_code[key] = quote
        options = [
            _with_quote(
                option,
                by_code.get(normalize_code(option.code) or option.code),
                self.qty,
            )
            for option in self.options
        ]
        return replace(self, options=order_options(options))


def _with_quote(
    option: CheapestOption, quote: LcscQuote | None, qty: int
) -> CheapestOption:
    """一颗候选 + 它的商城报价 → 按这一行采购数落档算钱。"""
    if quote is None or not quote.ok:
        return option
    buy, unit, total = quote_total(quote.tiers, qty, quote.moq or option.moq)
    stock = int(quote.stock or 0) or option.stock
    return replace(
        option,
        tiers=[(int(start), float(price)) for start, price in quote.tiers],
        moq=int(quote.moq or 0),
        buy_qty=buy,
        unit=unit,
        total=total,
        stock=stock,
        stock_short=_stock_short(stock, buy),
        fetched_at=quote.fetched_at,
    )


def plan_for_item(
    item: BuyItem,
    lookup,
    *,
    limit: int = SEARCH_LIMIT,
    max_queries: int = MAX_QUERIES,
    shortlist: int = SHORTLIST_SIZE,
) -> CheapestPlan:
    """查一行的立创候选并按参考价排好（不发异常，失败原因写在 ``error``）。

    一次关键词取多条候选（``pageSize=50``），两个关键词都查完才收手——只查一次
    很容易漏掉更便宜的那颗；``JlcLookup`` 自带 1 次/秒的限速和缓存。
    """
    try:
        spec = spec_for_item(item)
    except Exception as exc:  # noqa: BLE001 —— 解析异常不该炸到界面
        return CheapestPlan(
            pn=item.pn, spec=MatchSpec(pn=item.pn), error=f"整理匹配条件失败：{exc}"
        )
    plan = CheapestPlan(pn=item.pn, spec=spec, qty=spec.qty)
    try:
        result = collect_candidates(
            lookup,
            spec,
            limit=limit,
            max_queries=max_queries,
            stop_on_first=False,
        )
    except Exception as exc:  # noqa: BLE001 —— 网络/接口异常都归到这里
        plan.error = f"查询失败：{exc}"
        return plan
    plan.queries = list(result.queries)
    plan.error = result.error or ""
    plan.options = order_options(
        [option_from_scored(scored) for scored in result.candidates]
    )
    plan.shortlist = [
        option.code for option in plan.compatible if option.code
    ][: max(0, int(shortlist))]
    if not plan.compatible and not plan.error:
        plan.error = "没有性能对得上的候选"
    return plan


def _card_option(scored: ScoredPart) -> CheapestOption:
    """卡片候选 → 选项：卡片上的库存是约数/读不到，按「不知道」处理。

    ``evaluate_part`` 会把 ``stock < 采购数`` 记成「库存不足」；卡片给的现货
    本来就是「42KK+」这种约数，采集时一律没写库存，所以这里把那一条去掉，
    免得每一行都挂一句「库存不足」的假警报（模块说明里的软条件规则）。
    """
    option = option_from_scored(scored)
    option.stock_short = False
    option.reasons = [
        text for text in option.reasons if not text.startswith("库存不足")
    ]
    return option


def plan_from_cards(
    item: BuyItem, cards, *, shortlist: int = SHORTLIST_SIZE
) -> CheapestPlan:
    """一页搜索卡片 → 直接带商城真价的方案（不必再一颗颗开商品页）。

    卡片解析在 :mod:`stockloc.lcsc_card`，性能判定仍然走
    :func:`stockloc.lcsc_match.evaluate_part`，所以和「查立创价」「采购单」用的是
    同一套等价规则。每张卡片都带整条价格梯度，按这一行的采购数落档算小计，再按
    小计排序——这一次排序就是最终结论，不用第二步。
    """
    try:
        spec = spec_for_item(item)
    except Exception as exc:  # noqa: BLE001 —— 解析异常不该炸到界面
        return CheapestPlan(
            pn=item.pn, spec=MatchSpec(pn=item.pn), error=f"整理匹配条件失败：{exc}"
        )
    plan = CheapestPlan(pn=item.pn, spec=spec, qty=spec.qty)
    parts = cards_parts(cards)
    if not parts:
        plan.error = "搜索页没有可用的候选"
        return plan
    quotes = {
        quote.code: quote
        for quote in card_quotes(cards, fetched_at=now_text())
    }
    options = [
        _with_quote(
            _card_option(evaluate_part(spec, part)),
            quotes.get(part.code),
            plan.qty,
        )
        for part in parts
    ]
    plan.options = order_options(options)
    plan.shortlist = [
        option.code for option in plan.compatible if option.code
    ][: max(0, int(shortlist))]
    if not plan.compatible:
        plan.error = "没有性能对得上的候选"
    return plan


def merge_plans(base: CheapestPlan, extra: CheapestPlan) -> CheapestPlan:
    """两份方案合并：同一编号留「有商城价 / 更便宜」的那条。

    「找最便宜」先拿搜索结果页（真价、覆盖广），不够再补一次关键词接口
    （覆盖可能更广但没有真价），两边都按同一套规则判定，这里只负责去重排序。
    """
    by_code: dict[str, CheapestOption] = {}
    for option in list(base.options) + list(extra.options):
        if not option.code:
            continue
        old = by_code.get(option.code)
        if old is None or _rank_key(option) < _rank_key(old):
            by_code[option.code] = option
    merged = order_options(list(by_code.values()))
    queries = list(dict.fromkeys([*base.queries, *extra.queries]))
    return replace(
        base,
        options=merged,
        queries=queries,
        error=base.error if merged else (base.error or extra.error),
    )


def apply_option(item: BuyItem, option: CheapestOption, stamp: str = "") -> bool:
    """把选中的候选写进清单（编号/型号/封装/库存/阶梯价/起订量）。

    换了编号就把旧的阶梯价清掉——上一颗料的价留在这一行上，会算出一笔不存在的钱。
    只有商城阶梯价才写 ``lcsc_at``；只凭参考价定的编号仍然算「待读价」。
    """
    code = (option.code or "").strip().upper()
    if not code or not option.compatible:
        return False
    stamp = stamp or now_text()
    same_code = (item.lcsc or "").strip().upper() == code
    item.lcsc = code
    item.lcsc_model = option.model
    item.lcsc_package = option.package
    if option.stock:
        item.lcsc_stock = int(option.stock)
    elif not same_code:
        item.lcsc_stock = None
    if option.tiers:
        item.lcsc_tiers = [(int(start), float(price)) for start, price in option.tiers]
        item.lcsc_moq = int(option.moq or 0)
        item.lcsc_price = item.lcsc_buy[1]
        item.lcsc_at = option.fetched_at or stamp
    elif not same_code:
        item.lcsc_tiers = []
        item.lcsc_moq = 0
        item.lcsc_price = None
        item.lcsc_at = ""
    item.multi_package = False
    item.updated_at = stamp
    return True


def miss_text(plan: CheapestPlan) -> str:
    """为什么没定编号：接口报错就报错，否则带上最接近那条候选的原因。

    「没有性能对得上的候选」这句话没法指导下一步；把最便宜那条不兼容候选的
    原因（精度不足：±5% > ±1%）带出来，才知道该改清单还是该改条件。
    """
    base = plan.error or ("没有性能对得上的候选" if plan.options else "")
    top = next((option for option in plan.options if not option.compatible), None)
    if top is None or not base:
        return base
    why = top.why
    return f"{base}（最接近的 {top.code}：{why}）" if why else base


def plan_text(plan: CheapestPlan) -> str:
    """一行结论（状态栏用）：挑中哪颗、要买几个、一共多少钱。"""
    best = plan.best
    if best is None:
        return f"{plan.pn}：{miss_text(plan) or '没有性能对得上的候选'}"
    bits = [f"{plan.pn} → {best.code}"]
    if best.model:
        bits.append(best.model)
    if best.priced:
        bits.append(
            f"¥{fmt_money(best.unit)} × {best.buy_qty} = ¥{fmt_total(best.total)}"
        )
    elif best.ref_price is not None:
        bits.append(f"参考 ¥{fmt_money(best.ref_price)}/个（还没读商城价）")
    if best.stock_short:
        bits.append("（接口报库存不够，下单前核对）")
    return " ".join(bits)


def compare_text(plan: CheapestPlan, limit: int = 3) -> str:
    """「对比：C1 ¥0.90 / C2 ¥1.33」——让人看见便宜多少，而不是只说便宜。"""
    priced = plan.priced[: max(1, int(limit))]
    if len(priced) < 2:
        return ""
    return "对比：" + " / ".join(
        f"{option.code} ¥{fmt_total(option.total)}" for option in priced
    )


def total_of(plans) -> float:
    """一批方案的商城小计合计（没有价的行按 0 算，不假装知道）。"""
    return round(sum((plan.best.total or 0.0) for plan in plans if plan.best), 4)


__all__ = [
    "MAX_INCOMPATIBLE",
    "MAX_OPTIONS",
    "MAX_QUERIES",
    "SEARCH_LIMIT",
    "SHORTLIST_SIZE",
    "CheapestOption",
    "CheapestPlan",
    "apply_option",
    "compare_text",
    "item_qty",
    "merge_plans",
    "miss_text",
    "option_from_scored",
    "order_options",
    "plan_for_item",
    "plan_from_cards",
    "plan_text",
    "spec_for_item",
    "total_of",
]
