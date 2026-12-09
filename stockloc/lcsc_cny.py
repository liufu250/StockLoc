"""立创商城人民币价格的解析与算钱（纯逻辑，不依赖 Qt）。

**为什么不用 jlcpcb 那个选料接口的价**：它返回的 ``shopCostPrice`` 是国际站/
SMT 用的参考价，和立创商城中文站的实际价对不上（实测 C820o4 是 0.00406，中文站
阶梯首档 0.0133，差 3 倍多），而且它不告诉你起订量——按缺口直接乘出来的金额会
严重偏小。待购买页要回答的是「买这些一共多少钱」，所以价必须来自中文站。

规则：

* 阶梯价 ``[(起订量, 单价)]`` 按**实买数量**落档（买 5000 个用 5000+ 那一档）；
* 起订量（MOQ）决定最少买多少（缺口 15 个遇上 100 个起订，就是买 100 个）；
* 小计 = 实买数量 × 落档单价；合计 = 各行小计相加。

本模块只管「解析文本 + 算钱」，浏览器采集在 ``ui/lcsc_fetch.py``。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_PRICE_RE = re.compile(r"[￥¥]\s*(\d+(?:\.\d+)?)")
_MOQ_RE = re.compile(r"起订量[：:]\s*(\d+)\s*个")
_REEL_RE = re.compile(r"(\d+)\s*个\s*/\s*(圆盘|托盘|管|编带|卷|袋|盒)")
_STOCK_RE = re.compile(r"现货[：:]\s*([\d,]+)")
_CODE_RE = re.compile(r"C\d{4,}")


def _money(text: str) -> float | None:
    match = _PRICE_RE.search(text or "")
    if not match:
        return None
    value = float(match.group(1))
    return value if value > 0 else None


def _to_start(raw) -> int | None:
    try:
        start = int(str(raw).strip().rstrip("+").replace("+", ""))
    except (TypeError, ValueError):
        return None
    return start if start > 0 else None


def parse_ladder_rows(rows: list[dict]) -> list[tuple[int, float]]:
    """页面逐行读出来的 ``{"start": "100+", "parts": ["100+", "￥0.0133", …]}`` → 阶梯。

    同一行里「折扣价 / 原价 / 折合整盘价」会并排出现，只取**第一个**价格
    （立创把折扣价排在最前）；同一档只留第一条。坏行跳过，按起订量升序。

    早期抓的夹具把价格单独放在 ``prices`` 里（``{"start": 100, "prices": ["￥0.0133"]}``），
    两种形状都认。
    """
    tiers: dict[int, float] = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        start = _to_start(row.get("start"))
        if start is None:
            continue
        texts = list(row.get("parts") or []) + list(row.get("prices") or [])
        price = None
        for text in texts:
            price = _money(str(text))
            if price is not None:
                break
        if price is None or start in tiers:
            continue
        tiers[start] = price
    return sorted(tiers.items())


def parse_ladder_lines(text: str) -> list[tuple[int, float]]:
    """从**有换行**的文字里提阶梯（每行 ``10000+   ￥0.00648``）。

    注意：网页把「100+」和价格拆成相邻元素后，``textContent`` 会拼成
    ``100+￥0.01331000+￥0.0109…`` 这种没有分隔的串，正则分不清价格在哪一位
    结束（会把下一档起订量吃进价格）。那种情况一律走 :func:`parse_ladder_rows`
    的结构化数据——**错价比没价危险**，宁可不给价。
    """
    tiers: dict[int, float] = {}
    for line in (text or "").splitlines():
        match = re.match(r"\s*(\d+)\+?\s+[￥¥]\s*(\d+(?:\.\d+)?)\s*$", line)
        if not match:
            continue
        start, price = int(match.group(1)), float(match.group(2))
        if start > 0 and price > 0 and start not in tiers:
            tiers[start] = price
    return sorted(tiers.items())


def parse_item_detail(text: str) -> dict:
    """商品页正文 → ``{"moq": int, "reel": int, "stock": int}``；缺的项是 0。"""
    body = text or ""
    result = {"moq": 0, "reel": 0, "stock": 0}
    match = _MOQ_RE.search(body)
    if match:
        result["moq"] = int(match.group(1))
    match = _REEL_RE.search(body)
    if match:
        result["reel"] = int(match.group(1))
    match = _STOCK_RE.search(body)
    if match:
        result["stock"] = int(match.group(1).replace(",", ""))
    return result


def parse_card_tiers(raw) -> list[tuple[int, float]]:
    """搜索结果卡片里的价格梯度：``[[100, 0.0101], …]`` 或 ``[["100+", "￥0.0101"], …]``。

    两种形状都认（真实采集给的是数值对，夹具里可能是页面原文），坏行跳过。
    """
    tiers: dict[int, float] = {}
    for row in raw or []:
        if not isinstance(row, (list, tuple)) or len(row) < 2:
            continue
        start = _to_start(row[0])
        price = _money(str(row[1]))
        if price is None and isinstance(row[1], (int, float)):
            price = float(row[1]) if float(row[1]) > 0 else None
        if start is None or price is None or start in tiers:
            continue
        tiers[start] = price
    return sorted(tiers.items())


def card_quotes(cards, fetched_at: str = "") -> list[LcscQuote]:
    """搜索结果页的一批卡片 → ``LcscQuote`` 列表（同一编号只留第一条）。

    卡片来自 ``ui/lcsc_fetch.py`` 的 ``SEARCH_TIERS_JS``：编号、商品 ID、型号、封装、
    价格梯度。**起订量取第一档**（立创商城起订量就是第一档起点），库存拿不到就留
    0（0 表示「不知道」，不是「没货」——见 :mod:`stockloc.buy_cheapest`）。
    """
    out: list[LcscQuote] = []
    seen: set[str] = set()
    for card in cards or []:
        if not isinstance(card, dict):
            continue
        code = normalize_code(str(card.get("code") or ""))
        if not code or code in seen:
            continue
        tiers = parse_card_tiers(card.get("tiers"))
        if not tiers:
            continue
        seen.add(code)
        pid = str(card.get("pid") or "").strip()
        out.append(
            LcscQuote(
                code=code,
                tiers=tiers,
                moq=int(tiers[0][0]),
                stock=0,
                url=f"https://item.szlcsc.com/{pid}.html" if pid else "",
                model=str(card.get("model") or ""),
                fetched_at=fetched_at,
                error="",
                source="search",
            )
        )
    return out


def normalize_code(text: str) -> str:
    """从「C25804」「立创 C25804」「…?q=C25804」里取出标准编号；取不到返回空串。"""
    match = _CODE_RE.search((text or "").strip().upper())
    return match.group(0) if match else ""


def tier_price(tiers: list[tuple[int, float]], qty: float | int | None) -> float | None:
    """按数量落档：买 N 个时单价是多少（落在 ``start <= N`` 的最高一档）。

    数量为空/小于第一档时用第一档（就是起订量那一档的价）。
    """
    if not tiers:
        return None
    ordered = sorted((int(start), float(price)) for start, price in tiers)
    try:
        need = float(qty or 0)
    except (TypeError, ValueError):
        need = 0.0
    price = ordered[0][1]
    for start, unit in ordered:
        if need >= start:
            price = unit
        else:
            break
    return price


def required_qty(qty: float | int | None, moq: float | int | None = 0) -> int | None:
    """实际要买的数量：向上取整，且不能少于起订量；都没有时返回 None。"""
    need: int | None = None
    if qty is not None:
        try:
            value = float(qty)
        except (TypeError, ValueError):
            value = 0.0
        if value > 0:
            need = int(value + 0.999999)
    minimum = max(0, int(moq or 0))
    if need is None:
        return minimum or None
    return max(need, minimum)


def quote_total(
    tiers: list[tuple[int, float]],
    qty: float | int | None,
    moq: float | int | None = 0,
) -> tuple[int | None, float | None, float | None]:
    """算这一行的「实买数量 / 落档单价 / 小计」；没有阶梯价时后两项是 ``None``。"""
    buy = required_qty(qty, moq)
    if buy is None:
        return None, None, None
    unit = tier_price(tiers, buy)
    if unit is None:
        return buy, None, None
    return buy, unit, round(buy * unit, 6)


def taobao_total(
    qty: float | int | None,
    price: float | None,
    pack: float | int | None = 1,
) -> tuple[int | None, float | None]:
    """淘宝小计：整包卖（100 只/包）时按包数向上取整。

    ``(要买几个, 小计)``；没有价格时第二项是 ``None``。
    """
    if price is None:
        return None, None
    need = required_qty(qty)
    if need is None:
        return None, None
    size = max(1, int(pack or 1))
    if size == 1:
        return need, round(need * float(price), 6)
    packs = -(-need // size)
    return packs * size, round(packs * float(price), 6)


@dataclass
class LcscQuote:
    """一颗料在立创商城的报价（人民币）；``tiers`` 是 ``[(起订量, 单价)]``。"""

    code: str
    tiers: list[tuple[int, float]] = field(default_factory=list)
    moq: int = 0
    reel: int = 0
    stock: int = 0
    url: str = ""
    model: str = ""
    fetched_at: str = ""
    error: str = ""
    # "item"：商品页的结构化阶梯；"card"：退回搜索卡片（页面改版时）
    source: str = "item"

    @property
    def ok(self) -> bool:
        return bool(self.tiers) and not self.error

    @property
    def first_price(self) -> float | None:
        return self.tiers[0][1] if self.tiers else None

    def unit_price(self, qty: float | int | None) -> float | None:
        """这一颗料在这个采购数下的单价（没起订量约束时直接落档）。"""
        return tier_price(self.tiers, qty)

    def total(
        self, qty: float | int | None
    ) -> tuple[int | None, float | None, float | None]:
        """``(实买数量, 落档单价, 小计)``；起订量已经在 :func:`quote_total` 里生效。"""
        return quote_total(self.tiers, qty, self.moq)

    @property
    def ladder_text(self) -> str:
        """「100+￥0.0133 / 1000+￥0.0109 …」，给 tooltip 和 CSV 用。"""
        return " / ".join(f"{start}+￥{price:g}" for start, price in self.tiers)

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "tiers": [[int(start), float(price)] for start, price in self.tiers],
            "moq": int(self.moq),
            "reel": int(self.reel),
            "stock": int(self.stock),
            "url": self.url,
            "model": self.model,
            "fetched_at": self.fetched_at,
            "error": self.error,
            "source": self.source,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "LcscQuote":
        tiers: list[tuple[int, float]] = []
        for pair in data.get("tiers") or []:
            try:
                tiers.append((int(pair[0]), float(pair[1])))
            except (TypeError, ValueError, IndexError):
                continue
        return cls(
            code=str(data.get("code") or "").upper(),
            tiers=sorted(tiers),
            moq=int(data.get("moq") or 0),
            reel=int(data.get("reel") or 0),
            stock=int(data.get("stock") or 0),
            url=str(data.get("url") or ""),
            model=str(data.get("model") or ""),
            fetched_at=str(data.get("fetched_at") or ""),
            error=str(data.get("error") or ""),
            source=str(data.get("source") or "item"),
        )


__all__ = [
    "LcscQuote",
    "normalize_code",
    "parse_item_detail",
    "parse_ladder_lines",
    "parse_ladder_rows",
    "quote_total",
    "required_qty",
    "taobao_total",
    "tier_price",
]
