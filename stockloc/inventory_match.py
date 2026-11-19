"""BOM 需求 → 库存候选匹配（纯逻辑，不依赖 Qt）。

目标不是把 BOM 表格抄漂亮，而是回答「这一行 BOM 对应库里哪颗料、在哪个格位」。
匹配分两段：

* 本地规则先算一遍：料号/同值同封装/型号主体/电气参数，能确定的直接给出；
* AI 只在本地没把握时，从库存清单里挑一颗，结果仍由 :func:`validate_ai_match`
  用本地规则复核；AI 编出来的料号、耐压不够的料都不会被采用。

候选分五档，供界面决定是否默认勾选：

``exact`` 料号一致；``same`` 同值同封装/同型号主体；``alt`` 可替代；
``near`` 封装或参数缺失，只显示、不能直接替换；``bad`` 电气参数不满足，禁止采用。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Iterable, Mapping, Sequence

from .bom import PASSIVE_VALUE_RE, natural_key, package_of, part_group, split_spec
from .electrical_check import RED, check_candidate
from .store import Slot, fmt_qty
from .weld import (
    model_cores,
    norm_token,
    parse_passive_text,
    passive_from_pn,
    pkg_key,
)

EXACT = "exact"
SAME = "same"
ALT = "alt"
NEAR = "near"
BAD = "bad"

LEVEL_ORDER = {EXACT: 0, SAME: 1, ALT: 2, NEAR: 3, BAD: 4}
LEVEL_LABELS = {
    EXACT: "料号一致",
    SAME: "同值同封装",
    ALT: "可替代",
    NEAR: "需确认",
    BAD: "不可用",
}

_VOLTAGE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*([kK]?)\s*V", re.IGNORECASE)
_DEFAULT_VALUE_TOLERANCE = 5.0


@dataclass(frozen=True)
class StockPart:
    """库存里的一颗料；同一料号不同封装拆成不同条目。"""

    pn: str
    package: str
    name: str = ""
    voltage: str = ""
    dielectric: str = ""
    tolerance: str = ""
    lcsc: str = ""
    note: str = ""
    qty: float = 0.0
    counted: bool = True
    slots: tuple[Slot, ...] = ()

    @property
    def key(self) -> tuple[str, str]:
        return (self.pn, self.package.upper())

    @property
    def has_stock(self) -> bool:
        return (not self.counted) or self.qty > 0

    @property
    def qty_text(self) -> str:
        if not self.counted:
            return "?"
        return fmt_qty(self.qty)

    @property
    def bom_child(self) -> str:
        """写回 BOM 的料号：阻容带上封装，芯片/连接器保持原样。"""
        base, spec = split_spec(self.pn)
        if spec:
            return self.pn
        if passive_from_pn(self.pn) is not None and self.package:
            return f"{self.pn}-{package_of(self.package)}"
        return self.pn

    @property
    def location_text(self) -> str:
        if not self.slots:
            return ""
        shown = [f"{slot.box} {slot.label}" for slot in self.slots[:3]]
        text = "；".join(shown)
        if len(self.slots) > 3:
            text += f" +{len(self.slots) - 3} 处"
        return text

    @property
    def group(self) -> str:
        return part_group(self.pn, self.name)


@dataclass(frozen=True)
class Need:
    """一条 BOM 叶子需求。"""

    child: str
    base: str
    package: str = ""
    name: str = ""
    voltage: str = ""
    dielectric: str = ""
    tolerance: str = ""
    qty: float = 0.0

    @property
    def passive(self) -> tuple[str, float] | None:
        return parse_passive_text(self.base) or passive_from_pn(self.base)

    @property
    def group(self) -> str:
        return part_group(self.child, self.name)


@dataclass(frozen=True)
class Candidate:
    """一颗库存候选，带匹配档位和给用户看的原因。"""

    part: StockPart
    level: str
    score: float
    reason: str
    source: str = "local"

    @property
    def label(self) -> str:
        return LEVEL_LABELS.get(self.level, self.level)

    @property
    def auto(self) -> bool:
        """默认勾选：确定的匹配；改值/封装不同都要人工确认。"""
        return self.level in (EXACT, SAME)

    @property
    def applicable(self) -> bool:
        """能不能写回 BOM。封装不同/缺封装/不可用的候选只给人看，不能直接替换。"""
        return self.level in (EXACT, SAME, ALT)

    @property
    def reason_text(self) -> str:
        prefix = "AI 建议" if self.source == "ai" else self.label
        return f"{prefix}：{self.reason}" if self.reason else prefix


def need_from(
    child: str,
    *,
    name: str = "",
    package: str = "",
    voltage: str = "",
    dielectric: str = "",
    tolerance: str = "",
    qty: float = 0.0,
) -> Need:
    """BOM 子件 + 可选属性 → :class:`Need`；阻容的封装从 ``值-封装`` 里取。"""
    text = (child or "").strip()
    base, spec = split_spec(text)
    if spec and base.strip() in {"0", "0R", "0Ω"}:
        base = "0R"
    elif spec and not PASSIVE_VALUE_RE.match(base):
        base, spec = text, ""
    pkg = package_of(spec) if spec else package_of(package)
    return Need(
        child=text,
        base=base,
        package=pkg,
        name=(name or "").strip(),
        voltage=(voltage or "").strip(),
        dielectric=(dielectric or "").strip(),
        tolerance=(tolerance or "").strip(),
        qty=float(qty or 0),
    )


def _slot_package(slot: Slot) -> str:
    package = package_of(slot.spec)
    if package:
        return package
    base, spec = split_spec(slot.pn)
    if spec and PASSIVE_VALUE_RE.match(base):
        return package_of(spec)
    return ""


def build_catalog(
    parts: Mapping[str, Mapping],
    locations: Mapping[str, Sequence[Slot]],
) -> list[StockPart]:
    """把料号档案 + 有货格位聚合成库存清单；没有格位的料不参与匹配。"""
    groups: dict[tuple[str, str], list[Slot]] = {}
    for pn, slots in (locations or {}).items():
        clean_pn = (pn or "").strip()
        if not clean_pn:
            continue
        for slot in slots:
            package = _slot_package(slot)
            groups.setdefault((clean_pn, package), []).append(slot)

    catalog: list[StockPart] = []
    for (pn, package), slots in groups.items():
        info = dict(parts.get(pn) or {})
        counted = all(slot.qty is not None for slot in slots)
        qty = sum(float(slot.qty) for slot in slots if slot.qty is not None)
        first = slots[0]
        catalog.append(
            StockPart(
                pn=pn,
                package=package,
                name=str(info.get("name") or first.name or "").strip(),
                voltage=str(info.get("voltage") or first.voltage or "").strip(),
                dielectric=str(info.get("dielectric") or "").strip(),
                tolerance=str(info.get("tolerance") or "").strip(),
                lcsc=str(info.get("lcsc") or first.lcsc or "").strip(),
                note=str(info.get("note") or "").strip(),
                qty=round(qty, 6),
                counted=counted,
                slots=tuple(slots),
            )
        )
    catalog.sort(
        key=lambda part: (
            part.group,
            package_of(part.package),
            natural_key(part.pn),
        )
    )
    return catalog


def _same_value(left: float, right: float) -> bool:
    return abs(left - right) <= max(1e-12, abs(right) * 1e-9)


def _contained(short: str, long: str) -> bool:
    """短型号是否只是长型号前面的一段，且多出来的是字母开头的包装码。"""
    if len(short) < 5 or short not in long:
        return False
    extra = long.replace(short, "", 1)
    return 0 < len(extra) <= 4 and extra[0].isalpha()


def _deviation(need: float, candidate: float) -> float:
    if need == 0:
        return 0.0 if candidate == 0 else float("inf")
    return abs(candidate - need) / abs(need) * 100.0


def _fmt_value(kind: str, value: float) -> str:
    if kind == "C":
        if value >= 1e-3:
            return f"{value / 1e-3:g}mF"
        if value >= 1e-6:
            return f"{value / 1e-6:g}uF"
        if value >= 1e-9:
            return f"{value / 1e-9:g}nF"
        return f"{value / 1e-12:g}pF"
    if value >= 1e6:
        return f"{value / 1e6:g}MΩ"
    if value >= 1e3:
        return f"{value / 1e3:g}kΩ"
    return f"{value:g}Ω"


def _parse_voltage(text: str) -> float | None:
    match = _VOLTAGE_RE.search(text or "")
    if not match:
        return None
    scale = 1000.0 if match.group(2).lower() == "k" else 1.0
    return float(match.group(1)) * scale


def _check(need: Need, part: StockPart):
    """只比较需求里写了的耐压/精度；没写就不调用，省得橙档淹没确定匹配。"""
    if not (need.voltage or need.tolerance):
        return None
    return check_candidate(
        {
            "value": need.base,
            "voltage": need.voltage,
            "tolerance": need.tolerance,
            "package": need.package,
            "type": need.group,
            "model": need.base,
        },
        {
            "value": part.pn,
            "voltage": part.voltage,
            "tolerance": part.tolerance,
            "package": part.package,
            "type": part.group,
            "model": part.pn,
        },
    )


def _check_notes(result) -> str:
    if result is None:
        return ""
    return "；".join(
        reason
        for reason in result.reasons
        if reason.startswith(("耐压", "精度", "缺参数"))
    )


def _package_match(need: Need, part: StockPart) -> bool:
    if not need.package:
        return True
    if not part.package:
        return False
    return pkg_key(need.package) == pkg_key(part.package)


def _candidate_for_passive(
    need: Need, part: StockPart, need_value: tuple[str, float]
) -> Candidate | None:
    part_value = passive_from_pn(part.pn)
    if part_value is None or part_value[0] != need_value[0]:
        return None

    kind = need_value[0]
    same = _same_value(part_value[1], need_value[1])
    package_match = _package_match(need, part)
    package_known = bool(pkg_key(need.package) and pkg_key(part.package))

    if same and need.package and not part.package:
        return Candidate(part, NEAR, 0.45, "同值；库存未登记封装")
    if same and need.package and not package_match:
        return Candidate(
            part,
            NEAR,
            0.35,
            f"同值但封装不同（BOM {need.package} / 库存 {part.package}）",
        )
    if same:
        result = _check(need, part)
        if result is not None and result.level == RED:
            return Candidate(
                part,
                BAD,
                0.2,
                "；".join(result.reasons) or "电气参数不满足",
            )
        same_pn = (
            norm_token(part.pn) == norm_token(need.base)
            or norm_token(part.pn) == norm_token(need.child)
        )
        if same_pn:
            reason = "料号一致"
        elif not need.package:
            reason = "同值（BOM 未注明封装）"
        else:
            reason = "同值同封装（料号写法不同）"
        note = _check_notes(result)
        if note:
            reason = f"{reason}；{note}"
        return Candidate(part, EXACT if same_pn else SAME, 1.0, reason)

    # 值不完全一致：只接受同封装、且偏差在默认范围内，交人工确认。
    if not package_match or not package_known:
        return None
    deviation = _deviation(need_value[1], part_value[1])
    if deviation > _DEFAULT_VALUE_TOLERANCE:
        return None
    result = _check(need, part)
    if result is not None and result.level == RED:
        return Candidate(
            part,
            BAD,
            0.2,
            "；".join(result.reasons) or "电气参数不满足",
        )
    reason = (
        f"值接近：{_fmt_value(kind, part_value[1])} ≈ "
        f"{_fmt_value(kind, need_value[1])}，偏差 {deviation:.2f}%"
    )
    note = _check_notes(result)
    if note:
        reason = f"{reason}；{note}"
    return Candidate(part, ALT, 0.6, reason)


def _model_voltage_note(need: Need, part: StockPart) -> tuple[bool, str]:
    """芯片的耐压只看明确写出的数值；缺参数只提示，不直接判死。"""
    if not need.voltage:
        return True, ""
    need_v = _parse_voltage(need.voltage)
    part_v = _parse_voltage(part.voltage)
    if need_v is None:
        return True, ""
    if part_v is None:
        return True, "库存未登记耐压"
    if part_v < need_v:
        return False, f"耐压 {part_v:g}V < {need_v:g}V"
    return True, ""


def _candidate_for_model(need: Need, part: StockPart) -> Candidate | None:
    if passive_from_pn(part.pn) is not None:
        return None
    need_token = norm_token(need.base)
    part_token = norm_token(part.pn)
    if not need_token or not part_token:
        return None

    package_match = _package_match(need, part)
    need_cores = model_cores(need.base) | model_cores(need.child)
    part_cores = model_cores(part.pn)
    common = need_cores & part_cores
    contained = any(
        _contained(left, right) or _contained(right, left)
        for left in need_cores
        for right in part_cores
    )

    if need_token == part_token or contained or (common and need_token in part_cores):
        level = EXACT if need_token == part_token else SAME
        reason = "料号一致" if level == EXACT else "型号主体一致"
        if need.package and not part.package:
            level, reason = NEAR, "型号主体一致；库存未登记封装"
        elif need.package and not package_match:
            level = NEAR
            reason = f"型号主体一致，但封装不同（BOM {need.package} / 库存 {part.package}）"
        elif common and part_token not in need_cores:
            reason = "型号主体一致（包装/后缀不同）"
        voltage_ok, note = _model_voltage_note(need, part)
        if not voltage_ok:
            return Candidate(part, BAD, 0.2, note)
        if note:
            reason = f"{reason}；{note}"
        return Candidate(part, level, 1.0, reason)

    if not common:
        return None

    # 主体有交集但不是同一个完整型号：只作可替代建议，不默认勾选。
    if need.package and not part.package:
        return Candidate(part, NEAR, 0.4, "型号相近；库存未登记封装")
    if need.package and not package_match:
        return Candidate(
            part,
            NEAR,
            0.35,
            f"型号相近，但封装不同（BOM {need.package} / 库存 {part.package}）",
        )
    voltage_ok, note = _model_voltage_note(need, part)
    if not voltage_ok:
        return Candidate(part, BAD, 0.2, note)
    reason = "型号相近：" + "/".join(sorted(common)[:2])
    if note:
        reason = f"{reason}；{note}"
    return Candidate(part, ALT, 0.7, reason)


def candidate_for_part(need: Need, part: StockPart) -> Candidate | None:
    """判断一颗库存料能否对应这条需求；不能对应返回 None。"""
    need_value = need.passive
    if need_value is not None:
        return _candidate_for_passive(need, part, need_value)
    if need.group in ("电阻", "电容") or part.group in ("电阻", "电容"):
        return None
    return _candidate_for_model(need, part)


def _sort_key(candidate: Candidate) -> tuple:
    return (
        LEVEL_ORDER.get(candidate.level, 9),
        0 if candidate.part.has_stock else 1,
        -candidate.score,
        natural_key(candidate.part.pn),
        candidate.part.package,
    )


def candidates_for(
    need: Need, catalog: Iterable[StockPart], limit: int = 8
) -> list[Candidate]:
    """在库存里找候选，按「确定 → 可替代 → 需确认」排序。"""
    found: list[Candidate] = []
    for part in catalog:
        candidate = candidate_for_part(need, part)
        if candidate is not None:
            found.append(candidate)
    found.sort(key=_sort_key)
    distinct: list[Candidate] = []
    seen: set[tuple[str, str]] = set()
    for candidate in found:
        if candidate.part.key in seen:
            continue
        seen.add(candidate.part.key)
        distinct.append(candidate)
        if len(distinct) >= limit:
            break
    return distinct


def _find_part(stock_pn: str, catalog: Sequence[StockPart]) -> list[StockPart]:
    token = norm_token(stock_pn)
    if not token:
        return []
    exact = [part for part in catalog if norm_token(part.pn) == token]
    if exact:
        return exact
    by_child = [part for part in catalog if norm_token(part.bom_child) == token]
    if by_child:
        return by_child
    base, _spec = split_spec(stock_pn)
    base_token = norm_token(base)
    if base_token and base_token != token:
        return [part for part in catalog if norm_token(part.pn) == base_token]
    return []


def validate_ai_match(
    need: Need,
    stock_pn: str,
    catalog: Sequence[StockPart],
    reason: str = "",
) -> tuple[Candidate | None, str]:
    """复核 AI 选的库存料号；返回 (候选, 提示)。

    宁可不用，也不能让 AI 把不存在的料号、耐压不够的料带进 BOM。
    """
    parts = _find_part(stock_pn, catalog)
    if not parts:
        return None, f"AI 选的「{stock_pn}」不在库存里，已忽略"
    if len(parts) > 1 and need.package:
        same_package = [
            part
            for part in parts
            if pkg_key(part.package) == pkg_key(need.package)
        ]
        if same_package:
            parts = same_package
    best: Candidate | None = None
    for part in parts:
        candidate = candidate_for_part(need, part)
        if candidate is None:
            continue
        if best is None or _sort_key(candidate) < _sort_key(best):
            best = candidate
    if best is None:
        return None, f"AI 选的「{stock_pn}」和这条需求的参数对不上，已忽略"
    if best.level == BAD:
        return None, f"AI 选的「{stock_pn}」电气参数不满足需求：{best.reason}"
    text = (reason or "").strip()
    if text:
        best = replace(best, reason=f"{best.reason}；AI：{text}"[:240], source="ai")
    else:
        best = replace(best, source="ai")
    return best, ""


def catalog_brief(catalog: Sequence[StockPart], max_chars: int = 18000) -> str:
    """给 AI 看的库存清单；有货的排前面，超长截断。"""
    ordered = sorted(
        catalog,
        key=lambda part: (
            0 if part.has_stock else 1,
            part.group,
            part.package,
            natural_key(part.pn),
        ),
    )
    lines = ["料号 | 名称 | 封装 | 耐压 | 介质 | 精度 | 库存"]
    used = len(lines[0])
    for part in ordered:
        values = (
            part.pn,
            part.name or "-",
            part.package or "-",
            part.voltage or "-",
            part.dielectric or "-",
            part.tolerance or "-",
            part.qty_text,
        )
        line = "- " + " | ".join(values)
        if used + len(line) + 1 > max_chars:
            lines.append("…（库存较多，清单已截断）")
            break
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines)


__all__ = [
    "ALT",
    "BAD",
    "Candidate",
    "EXACT",
    "LEVEL_LABELS",
    "LEVEL_ORDER",
    "NEAR",
    "Need",
    "SAME",
    "StockPart",
    "build_catalog",
    "candidate_for_part",
    "candidates_for",
    "catalog_brief",
    "need_from",
    "validate_ai_match",
]
