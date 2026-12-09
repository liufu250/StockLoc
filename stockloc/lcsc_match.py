"""立创自动匹配：先按性能筛候选，再按采购数量选最低价。

纯逻辑，不依赖 Qt。查询走 :class:`stockloc.jlc.JlcLookup` 的
``search()``（一次取多颗候选，带价格/库存）。

匹配规则：

* 电阻：阻值、封装必须一致；填了精度/耐压时，候选不能更差。
* 电容：容值、封装必须一致；填了耐压/介质/精度时，候选不能更差。
* 芯片 / 连接器 / 其他：型号必须一致（允许 TR/T6 等编带后缀），封装一致。
* 库存必须够 ``max(采购数, 最小起订量)``；价格按这个数量取档位。
* 只有性能匹配的候选才参与「最低价」比较；同价时优先基础库、库存多。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Iterable

from .bom import package_of, part_group, split_spec
from .jlc import JlcLookup, JlcPart, attr_zh

KIND_RESISTANCE = "resistance"
KIND_CAPACITANCE = "capacitance"
KIND_MODEL = "model"

HIGH_MATCH = 0.9
MAX_QUERIES = 2

_RES_MULT = {"R": 1.0, "K": 1e3, "M": 1e6}
_CAP_MULT = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3}
_SMALL_MULT = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3, "": 1.0}

_NUM = r"\d+(?:\.\d+)?"
_RES_RE = re.compile(
    rf"(?<![0-9A-Za-z])({_NUM})\s*([RKM])(\d+)?(?![0-9A-Za-z])",
    re.IGNORECASE,
)
_RES_OHM_RE = re.compile(
    rf"(?<![0-9A-Za-z])({_NUM})\s*([pnum]?)\s*(?:Ω|OHMS?)(?![0-9A-Za-z])",
    re.IGNORECASE,
)
_RES_R_PREFIX_RE = re.compile(
    rf"(?<![0-9A-Za-z])R({_NUM})(?![0-9A-Za-z])", re.IGNORECASE
)
_CAP_RE = re.compile(
    rf"(?<![0-9A-Za-z])({_NUM})\s*(pF|nF|uF|µF|μF|mF)(?![0-9A-Za-z])",
    re.IGNORECASE,
)
_CAP_SHORT_RE = re.compile(
    rf"(?<![0-9A-Za-z])({_NUM})\s*([pnum])(?![0-9A-Za-z])", re.IGNORECASE
)
_VOLT_RE = re.compile(
    rf"(?<![0-9A-Za-z])({_NUM})\s*(kV|V)(?:\s*DC)?(?![0-9A-Za-z])",
    re.IGNORECASE,
)
_TOL_RE = re.compile(rf"(?:±|\+/-)?\s*({_NUM})\s*%")
_DIELECTRIC_RE = re.compile(
    r"(?<![0-9A-Za-z])(C0G|NP0|NPO|COG|X7R|X6S|X6R|X5R|Y5V|Z5U)(?![0-9A-Za-z])",
    re.IGNORECASE,
)

# 介质稳定性：C0G/NP0 最好，X7R 次之，Y5V/Z5U 最差。
DIELECTRIC_RANK = {
    "C0G": 4.0,
    "X7R": 3.0,
    "X6S": 2.5,
    "X6R": 2.5,
    "X5R": 2.0,
    "Y5V": 1.0,
    "Z5U": 1.0,
}

# 同型号不同包装/编带后缀；只认这些，避免把 SS34A 当成 SS34。
_MODEL_SUFFIXES = (
    "TR",
    "T6",
    "T7",
    "T",
    "R",
    "L",
    "P",
    "U",
    "CT",
    "NOPB",
    "REEL",
    "TUBE",
)
_MODEL_DESIGNATORS = (
    "IC",
    "MCU",
    "LDO",
    "DCDC",
    "MOS",
    "CHIP",
    "CON",
    "CONN",
    "HDR",
    "SW",
    "XTAL",
    "FUSE",
    "IND",
    "BEAD",
)


def _norm(text: str) -> str:
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(text or "").lower())


def _norm_model(text: str) -> str:
    return re.sub(r"[^0-9A-Z]+", "", str(text or "").upper())


def _norm_package(text: str) -> str:
    return re.sub(r"[^0-9A-Z]+", "", str(text or "").upper())


def parse_resistance(text: str) -> float | None:
    """从名称/属性里找电阻值：10kΩ、4K7、0R1、R100、1M。"""
    value = str(text or "")
    match = _RES_OHM_RE.search(value)
    if match:
        return float(match.group(1)) * _SMALL_MULT[
            match.group(2).lower()
        ]
    match = _RES_RE.search(value)
    if match:
        whole = float(match.group(1))
        multiplier = _RES_MULT[match.group(2).upper()]
        fraction = match.group(3)
        if fraction:
            return float(f"{match.group(1)}.{fraction}") * multiplier
        return whole * multiplier
    match = _RES_R_PREFIX_RE.search(value)
    if match:
        digits = match.group(1).replace(".", "")
        return float(f"0.{digits}")
    return None


def parse_capacitance(text: str) -> float | None:
    """从名称/属性里找容值：100nF、4.7uF、22pF、100N。"""
    value = str(text or "")
    match = _CAP_RE.search(value)
    if match:
        unit = match.group(2)[0].lower().replace("µ", "u").replace("μ", "u")
        return float(match.group(1)) * _CAP_MULT[unit]
    match = _CAP_SHORT_RE.search(value)
    if match:
        return float(match.group(1)) * _CAP_MULT[match.group(2).lower()]
    return None


def parse_voltage(text: str) -> float | None:
    """从名称/属性里找耐压：50V、6.3V、1kV、50VDC。"""
    match = _VOLT_RE.search(str(text or ""))
    if not match:
        return None
    value = float(match.group(1))
    return value * 1000 if match.group(2).lower() == "kv" else value


def parse_tolerance(text: str) -> float | None:
    """精度取最差的一侧：±1% → 1，-20%~+80% → 80。"""
    values = [float(match.group(1)) for match in _TOL_RE.finditer(str(text or ""))]
    return max(values) if values else None


def parse_dielectric(text: str) -> str:
    """介质归一化：NP0/NPO/COG 统一成 C0G。"""
    match = _DIELECTRIC_RE.search(str(text or ""))
    if not match:
        return ""
    value = match.group(1).upper()
    return "C0G" if value in ("NP0", "NPO", "COG") else value


def format_resistance(value: float) -> str:
    if value >= 1e6:
        return f"{value / 1e6:g}M"
    if value >= 1e3:
        return f"{value / 1e3:g}K"
    return f"{value:g}R"


def format_capacitance(value: float) -> str:
    if value >= 1e-3:
        return f"{value * 1e3:g}mF"
    if value >= 1e-6:
        return f"{value * 1e6:g}uF"
    if value >= 1e-9:
        return f"{value * 1e9:g}nF"
    return f"{value * 1e12:g}pF"


def _first_value(parser, texts: Iterable[str]) -> float | None:
    for text in texts:
        value = parser(text)
        if value is not None:
            return value
    return None


def _detect_kind(
    category: str, texts: list[str]
) -> tuple[str, float | None]:
    if category == "电阻":
        return KIND_RESISTANCE, _first_value(parse_resistance, texts)
    if category == "电容":
        return KIND_CAPACITANCE, _first_value(parse_capacitance, texts)
    if category == "其他":
        resistance = _first_value(parse_resistance, texts)
        capacitance = _first_value(parse_capacitance, texts)
        if resistance is not None and capacitance is None:
            return KIND_RESISTANCE, resistance
        if capacitance is not None and resistance is None:
            return KIND_CAPACITANCE, capacitance
    return KIND_MODEL, None


@dataclass(frozen=True)
class MatchSpec:
    """一行料的性能要求；值/耐压/精度都已转成数值。"""

    pn: str
    name: str = ""
    package: str = ""
    category: str = ""
    kind: str = ""
    value: float | None = None
    voltage: float | None = None
    dielectric: str = ""
    tolerance: float | None = None
    qty: int = 1


def spec_from_fields(
    pn: str,
    name: str = "",
    spec: str = "",
    voltage: str = "",
    dielectric: str = "",
    tolerance: str = "",
    qty: int = 1,
    category: str = "",
) -> MatchSpec:
    """从料号 + 名称 + 规格构造匹配要求；缺字段就跳过对应检查。"""
    pn = str(pn or "").strip()
    base, suffix = split_spec(pn)
    package = package_of(spec) if spec else ""
    if not package:
        package = suffix
    if not package and name:
        from_name = package_of(name)
        if from_name != name:
            package = from_name
    if not category:
        category = part_group(pn, name)
    texts = [text for text in (name, spec, base, pn) if text]
    kind, value = _detect_kind(category, texts)
    voltage_text = " ".join(
        text for text in (voltage, name, spec, pn) if text
    )
    dielectric_text = " ".join(
        text for text in (dielectric, name, spec, pn) if text
    )
    tolerance_text = " ".join(
        text for text in (tolerance, name, spec, pn) if text
    )
    return MatchSpec(
        pn=pn,
        name=name,
        package=package,
        category=category,
        kind=kind,
        value=value,
        voltage=parse_voltage(voltage_text),
        dielectric=parse_dielectric(dielectric_text),
        tolerance=parse_tolerance(tolerance_text),
        qty=max(1, int(qty or 1)),
    )


def spec_from_line(line) -> MatchSpec:
    """从采购单行构造匹配要求；行里没写的性能项不参与筛选。"""
    name = " ".join(
        text for text in (getattr(line, "name", ""), getattr(line, "note", ""))
        if text
    )
    return spec_from_fields(
        getattr(line, "pn", ""),
        name=name,
        spec=getattr(line, "package", ""),
        voltage=getattr(line, "voltage", ""),
        dielectric=getattr(line, "dielectric", ""),
        tolerance=getattr(line, "tolerance", ""),
        qty=getattr(line, "buy_qty", 1) or 1,
        category=getattr(line, "group", ""),
    )


@dataclass
class ScoredPart:
    """一颗候选 + 是否满足性能 + 按采购数量算出的价格。"""

    part: JlcPart
    compatible: bool
    score: float = 0.0
    reasons: list[str] = field(default_factory=list)
    unit_price: float | None = None
    order_qty: int = 1
    total_price: float | None = None
    # 接口报的库存够不够这一单。单独留一份：``compatible`` 把「库存不足」也算成
    # 不兼容，而待购买页只想把库存当软条件（接口的 stockCount 不等于商城现货）。
    stock_ok: bool = True
    # 纯性能结论（值/封装/耐压/介质/精度/型号），不含库存那一条。
    perf_ok: bool = True

    @property
    def code(self) -> str:
        return self.part.code

    @property
    def price_text(self) -> str:
        if self.unit_price is None:
            return "无价格"
        return f"{self.unit_price:.4f}/个"

    @property
    def label(self) -> str:
        bits = [self.part.code]
        if self.part.model:
            bits.append(self.part.model)
        if self.part.package:
            bits.append(self.part.package)
        if self.unit_price is not None:
            bits.append(self.price_text)
        if not self.compatible:
            bits.append("不兼容")
        return " · ".join(bits)


@dataclass
class MatchResult:
    spec: MatchSpec
    best: ScoredPart | None = None
    candidates: list[ScoredPart] = field(default_factory=list)
    error: str = ""
    queries: list[str] = field(default_factory=list)


def _attr(part: JlcPart, *names: str) -> str:
    wanted: set[str] = set()
    for name in names:
        wanted.add(_norm(name))
        wanted.add(_norm(attr_zh(name)))
    for name, value in part.attrs:
        if _norm(name) in wanted:
            return value
    return ""


def _package_ok(required: str, candidate: str) -> bool:
    req = _norm_package(required)
    got = _norm_package(candidate)
    if not req:
        return True
    if not got:
        return False
    return req == got or req in got or got in req


def _value_equal(left: float | None, right: float | None) -> bool:
    if left is None or right is None:
        return False
    return math.isclose(left, right, rel_tol=1e-6, abs_tol=1e-15)


def _dielectric_key(text: str) -> str:
    value = parse_dielectric(text) or str(text or "").strip().upper()
    return "C0G" if value in ("NP0", "NPO", "COG") else value


def _dielectric_ok(required: str, candidate: str) -> bool:
    req = _dielectric_key(required)
    got = _dielectric_key(candidate)
    if not req:
        return True
    if not got:
        return False
    if req in DIELECTRIC_RANK and got in DIELECTRIC_RANK:
        return DIELECTRIC_RANK[got] >= DIELECTRIC_RANK[req]
    return req == got or req in got or got in req


def _model_key(pn: str) -> str:
    base, _suffix = split_spec(pn)
    designator = "|".join(_MODEL_DESIGNATORS)
    match = re.match(
        rf"^([A-Z]{{1,2}}\d{{0,3}}|{designator})[-_ ]+(.+)$",
        base,
        re.IGNORECASE,
    )
    if match:
        base = match.group(2)
    return _norm_model(base)


def _model_matches(required: str, candidate: str) -> bool:
    if not required or not candidate:
        return False
    if required == candidate:
        return True
    return any(
        candidate == required + suffix for suffix in _MODEL_SUFFIXES
    )


def _evaluate_passive(
    spec: MatchSpec, part: JlcPart, reasons: list[str]
) -> bool:
    compatible = True
    if spec.kind == KIND_RESISTANCE:
        candidate_value = parse_resistance(_attr(part, "Resistance"))
        candidate_voltage = parse_voltage(
            _attr(part, "Voltage-Supply(Max)", "Voltage Rating")
        )
        value_name = "阻值"
    else:
        candidate_value = parse_capacitance(_attr(part, "Capacitance"))
        candidate_voltage = parse_voltage(_attr(part, "Voltage Rating"))
        value_name = "容值"

    if spec.value is None:
        reasons.append(f"未能确定{value_name}")
        return False
    if candidate_value is None:
        reasons.append(f"候选缺{value_name}")
        compatible = False
    elif not _value_equal(spec.value, candidate_value):
        reasons.append(
            f"{value_name}不符：{format_resistance(candidate_value) if spec.kind == KIND_RESISTANCE else format_capacitance(candidate_value)}"
        )
        compatible = False

    if spec.voltage is not None:
        if candidate_voltage is None:
            reasons.append("候选缺耐压")
            compatible = False
        elif candidate_voltage + 1e-9 < spec.voltage:
            reasons.append(
                f"耐压不足：{candidate_voltage:g}V < {spec.voltage:g}V"
            )
            compatible = False

    if spec.kind == KIND_CAPACITANCE and spec.dielectric:
        candidate_dielectric = _attr(part, "Temperature Coefficient")
        if not candidate_dielectric:
            reasons.append("候选缺介质")
            compatible = False
        elif not _dielectric_ok(spec.dielectric, candidate_dielectric):
            reasons.append(
                f"介质不符：{candidate_dielectric} 低于 {spec.dielectric}"
            )
            compatible = False

    if spec.tolerance is not None:
        candidate_tolerance = parse_tolerance(_attr(part, "Tolerance"))
        if candidate_tolerance is None:
            reasons.append("候选缺精度")
            compatible = False
        elif candidate_tolerance > spec.tolerance + 1e-9:
            reasons.append(
                f"精度不足：±{candidate_tolerance:g}% > ±{spec.tolerance:g}%"
            )
            compatible = False

    if compatible:
        bits = []
        if spec.value is not None:
            bits.append(
                f"{value_name} {format_resistance(spec.value) if spec.kind == KIND_RESISTANCE else format_capacitance(spec.value)}"
            )
        if spec.package:
            bits.append(f"封装 {spec.package}")
        if spec.voltage is not None:
            bits.append(f"耐压 ≥{spec.voltage:g}V")
        if spec.dielectric:
            bits.append(spec.dielectric)
        if spec.tolerance is not None:
            bits.append(f"精度 ≤±{spec.tolerance:g}%")
        reasons.append(" · ".join(bits) or "性能匹配")
    return compatible


def _evaluate_model(
    spec: MatchSpec, part: JlcPart, reasons: list[str]
) -> bool:
    required = _model_key(spec.pn)
    candidate = _norm_model(part.model)
    if not required:
        reasons.append("料号为空")
        return False
    if not _model_matches(required, candidate):
        reasons.append(f"型号不符：{part.model or '—'} ≠ {spec.pn}")
        return False
    reasons.append("型号一致")
    return True


def evaluate_part(spec: MatchSpec, part: JlcPart) -> ScoredPart:
    """判断一颗候选是否满足性能，并按采购数量算价。"""
    reasons: list[str] = []
    compatible = True
    if spec.package and not _package_ok(spec.package, part.package):
        reasons.append(f"封装不符：{part.package or '—'} ≠ {spec.package}")
        compatible = False

    if spec.kind in (KIND_RESISTANCE, KIND_CAPACITANCE):
        compatible = _evaluate_passive(spec, part, reasons) and compatible
    else:
        compatible = _evaluate_model(spec, part, reasons) and compatible

    order_qty = max(spec.qty, max(1, part.min_qty))
    unit_price = part.unit_price(order_qty)
    total_price = (
        unit_price * order_qty if unit_price is not None else None
    )

    # 库存判断之前先记一份纯性能结论：待购买页要把库存当软条件，而这里把
    # 「库存不足」也写进了 compatible，事后分不出是哪一项不过关。
    perf_ok = compatible
    if compatible and part.stock < order_qty:
        reasons.append(f"库存不足：{part.stock} < {order_qty}")
        compatible = False

    score = HIGH_MATCH if compatible else 0.0
    return ScoredPart(
        part=part,
        compatible=compatible,
        score=score,
        reasons=reasons,
        unit_price=unit_price,
        order_qty=order_qty,
        total_price=total_price,
        stock_ok=int(part.stock or 0) >= order_qty,
        perf_ok=perf_ok,
    )


def _rank_key(item: ScoredPart) -> tuple:
    return (
        0 if item.compatible else 1,
        0 if item.total_price is not None else 1,
        item.total_price if item.total_price is not None else float("inf"),
        0 if item.part.library == "base" else 1,
        -item.part.stock,
        -item.score,
        item.part.code,
    )


def rank_parts(
    spec: MatchSpec, parts: Iterable[JlcPart]
) -> list[ScoredPart]:
    """性能匹配的排前面，再按总价从低到高；不兼容的排最后。"""
    scored = [evaluate_part(spec, part) for part in parts]
    return sorted(scored, key=_rank_key)


def search_queries(spec: MatchSpec) -> list[str]:
    """最多 3 个关键词；先查「值 + 封装」，再按耐压/精度收窄。"""
    queries: list[str] = []
    if spec.kind == KIND_RESISTANCE and spec.value is not None:
        value_text = format_resistance(spec.value)
        queries.append(f"{value_text} {spec.package}".strip())
        if spec.tolerance is not None:
            queries.append(
                f"{value_text} {spec.package} {spec.tolerance:g}%".strip()
            )
    elif spec.kind == KIND_CAPACITANCE and spec.value is not None:
        value_text = format_capacitance(spec.value)
        queries.append(f"{value_text} {spec.package}".strip())
        if spec.voltage is not None:
            queries.append(
                f"{value_text} {spec.package} {spec.voltage:g}V".strip()
            )
        elif spec.dielectric:
            queries.append(
                f"{value_text} {spec.package} {spec.dielectric}".strip()
            )
    else:
        model = _model_key(spec.pn)
        if model:
            queries.append(model)
            if spec.package:
                queries.append(f"{model} {spec.package}")
    if not queries and spec.name:
        queries.append(spec.name)
    seen: set[str] = set()
    unique: list[str] = []
    for query in queries:
        key = query.casefold()
        if key in seen:
            continue
        seen.add(key)
        unique.append(query)
    return unique[:MAX_QUERIES]


def collect_candidates(
    lookup: JlcLookup,
    spec: MatchSpec,
    *,
    limit: int = 50,
    max_queries: int = MAX_QUERIES,
    stop_on_first: bool = True,
) -> MatchResult:
    """联网查候选并排序。

    ``stop_on_first``：找到兼容候选就停止追加关键词（采购单用，省请求）；
    待购买页要「最便宜」，得把关键词都查完才收手（``stop_on_first=False``），
    否则第一个关键词里那几颗就是全部候选，便宜的那颗可能压根没查到。
    """
    if (
        spec.kind in (KIND_RESISTANCE, KIND_CAPACITANCE)
        and not spec.package
    ):
        return MatchResult(spec, error="缺少封装，无法自动匹配")
    queries = search_queries(spec)[:max_queries]
    if not queries:
        return MatchResult(spec, error="没有可用的搜索关键词")

    found: dict[str, ScoredPart] = {}
    errors: list[str] = []
    for query in queries:
        parts = lookup.search(query, limit=limit)
        if not parts:
            errors.append(lookup.last_error or "未找到")
            continue
        for part in parts:
            scored = evaluate_part(spec, part)
            old = found.get(part.code)
            if old is None or _rank_key(scored) < _rank_key(old):
                found[part.code] = scored
        if stop_on_first and any(
            item.compatible and item.total_price is not None
            for item in found.values()
        ):
            break

    candidates = sorted(found.values(), key=_rank_key)
    best = next(
        (
            item
            for item in candidates
            if item.compatible and item.total_price is not None
        ),
        None,
    )
    if best is not None:
        return MatchResult(spec, best, candidates, "", queries)
    if candidates:
        error = (
            "符合性能的候选没有价格"
            if any(item.compatible for item in candidates)
            else "没有符合性能的候选"
        )
        return MatchResult(spec, None, candidates, error, queries)
    return MatchResult(
        spec,
        None,
        [],
        errors[-1] if errors else "未找到",
        queries,
    )


def find_cheapest(
    lookup: JlcLookup,
    spec: MatchSpec,
    *,
    limit: int = 50,
    max_queries: int = MAX_QUERIES,
) -> MatchResult:
    """找性能匹配且总价最低的候选；没有就返回带原因的 ``MatchResult``。"""
    return collect_candidates(
        lookup, spec, limit=limit, max_queries=max_queries
    )


__all__ = [
    "DIELECTRIC_RANK",
    "HIGH_MATCH",
    "KIND_CAPACITANCE",
    "KIND_MODEL",
    "KIND_RESISTANCE",
    "MAX_QUERIES",
    "MatchResult",
    "MatchSpec",
    "ScoredPart",
    "collect_candidates",
    "evaluate_part",
    "find_cheapest",
    "format_capacitance",
    "format_resistance",
    "parse_capacitance",
    "parse_dielectric",
    "parse_resistance",
    "parse_tolerance",
    "parse_voltage",
    "rank_parts",
    "search_queries",
    "spec_from_fields",
    "spec_from_line",
]
