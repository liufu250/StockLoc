"""立创搜索结果卡片 → 候选料（纯逻辑，不依赖 Qt）。

为什么需要这一层：待购买比价原本是「选料接口给参考价 → 挑最便宜的 3 颗 →
逐个打开商品页读阶梯价」。但搜索页（``so.szlcsc.com/global.html``）的每张结果
卡片本身就带着完整的价格梯度：

    编号C25804 … 阻值10kΩ 精度±1% 功率100mW … 100+￥0.0101 1000+￥0.0079 …

也就是说**一次页面加载就能拿到整页候选的真价**，不用一颗一颗开商品页。这里负责
把卡片文字解析成 :class:`stockloc.jlc.JlcPart`（好让 :mod:`stockloc.lcsc_match`
用同一套规则判「性能是否等价」）和阶梯价。

规矩和别处一样：卡片上的价是**折扣价在前、原价在后**，只取第一个价；卡片没写
的字段就当不知道（不猜）。库存读不到就留 0——0 表示「不知道」，不是「没货」。
"""

from __future__ import annotations

import re

from .jlc import JlcPart
from .lcsc_cny import normalize_code, parse_card_tiers

_CODE_RE = re.compile(r"编号(C\d{4,})")
_BRAND_RE = re.compile(r"品牌(.+?)封装")
_PACKAGE_RE = re.compile(r"封装(.+?)类目")
_CATEGORY_RE = re.compile(r"类目(.+?)编号")
# 卡片开头是型号，可能带「爆款」前缀
_MODEL_RE = re.compile(r"爆款(.+?)品牌")
_MODEL_PLAIN_RE = re.compile(r"^(.+?)品牌")

_VALUE_RES_RE = re.compile(r"阻值([^精功额温描编]*)")
_VALUE_CAP_RE = re.compile(r"容值([^精功额温描编]*)")
_TOLERANCE_RE = re.compile(r"精度(±\d+(?:\.\d+)?%|-\d+%\s*~\s*\+\d+%)")
_VOLTAGE_RE = re.compile(r"(?:额定电压|耐压)([0-9.]+\s*(?:kV|V))")
# 卡片里紧跟着介质值的是「RoHS」「描述」这类字，只认已知介质，别把 RoHS 吃进来
_DIELECTRIC_RE = re.compile(
    r"温度系数(C0G|NP0|NPO|COG|X7R|X6S|X6R|X5R|Y5V|Z5U)", re.IGNORECASE
)

# 类目里出现这些词就当作「电阻 / 电容」，和 jlc.classify 的判断保持一致
_RES_WORDS = ("贴片电阻", "电阻")
_CAP_WORDS = ("贴片电容", "电容")


def _first(match: re.Pattern[str], text: str) -> str:
    found = match.search(text or "")
    return found.group(1).strip() if found else ""


def card_category(text: str, category: str = "") -> str:
    """卡片 → ``电阻 / 电容 / 其他``；判不出就是「其他」（走型号匹配）。

    先看类目/卡片里的「电阻/电容」字样；只在没有这类字样时才按「阻值 / 容值」
    这两个只属于被动元件的字段兜底——宁可判成「其他」也不硬猜。
    """
    probe = f"{category} {text}"
    if any(word in probe for word in _CAP_WORDS):
        return "电容"
    if any(word in probe for word in _RES_WORDS):
        return "电阻"
    if _VALUE_RES_RE.search(probe):
        return "电阻"
    if _VALUE_CAP_RE.search(probe):
        return "电容"
    return "其他"


def card_attrs(text: str) -> list[tuple[str, str]]:
    """卡片文字 → 属性对（中文名，和 :data:`stockloc.jlc.ATTR_ZH` 对得上）。

    ``lcsc_match._attr`` 会同时按英文名和中文名找，所以这里统一用中文名存。
    """
    attrs: list[tuple[str, str]] = []
    for name, match in (
        ("阻值", _VALUE_RES_RE),
        ("容值", _VALUE_CAP_RE),
        ("精度", _TOLERANCE_RE),
        ("耐压", _VOLTAGE_RE),
        ("温度系数/介质", _DIELECTRIC_RE),
    ):
        value = _first(match, text)
        if value:
            attrs.append((name, value))
    return attrs


def card_to_part(card: dict) -> JlcPart | None:
    """一张搜索卡片 → :class:`JlcPart`；没有编号就返回 ``None``。

    ``cny_price`` 留空：卡片给的阶梯价才是钱，这里不制造第二套价。
    """
    if not isinstance(card, dict):
        return None
    code = normalize_code(str(card.get("code") or ""))
    if not code:
        return None
    text = str(card.get("text") or "")
    model = str(card.get("model") or "") or _first(_MODEL_RE, text)
    if not model:
        plain = _MODEL_PLAIN_RE.match(text)
        model = plain.group(1).strip() if plain else ""
    return JlcPart(
        code=code,
        model=model,
        brand=str(card.get("brand") or "") or _first(_BRAND_RE, text),
        package=str(card.get("package") or "") or _first(_PACKAGE_RE, text),
        name=str(card.get("category") or "") or _first(_CATEGORY_RE, text),
        category=card_category(text, str(card.get("category") or "")),
        attrs=card_attrs(text),
        url=f"https://item.szlcsc.com/{card.get('pid')}.html"
        if card.get("pid")
        else "",
        stock=0,  # 卡片上的「现货 42KK+」是约数，不参与库存判断
        matched_by="keyword",
    )


def cards_parts(cards) -> list[JlcPart]:
    """一批卡片 → 一批候选料（按编号去重）。"""
    parts: list[JlcPart] = []
    seen: set[str] = set()
    for card in cards or []:
        part = card_to_part(card)
        if part is None or part.code in seen:
            continue
        seen.add(part.code)
        parts.append(part)
    return parts


def cards_tiers(cards) -> list[tuple[str, list[tuple[int, float]]]]:
    """一批卡片 → ``[(编号, 阶梯价)]``，只留有价的。"""
    out: list[tuple[str, list[tuple[int, float]]]] = []
    for card in cards or []:
        if not isinstance(card, dict):
            continue
        code = normalize_code(str(card.get("code") or ""))
        tiers = parse_card_tiers(card.get("tiers"))
        if code and tiers:
            out.append((code, tiers))
    return out


__all__ = [
    "card_attrs",
    "card_category",
    "card_to_part",
    "cards_parts",
    "cards_tiers",
]
