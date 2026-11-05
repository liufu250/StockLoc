"""BOM 需求与库存候选的电气校验：纯逻辑，不依赖 Qt。

输入两份参数（BOM 需求、库存候选），输出三档判定：

* 不可用（红）：耐压不足、精度数值变大、阻容值偏差超限、封装不一致、类型不一致；
* 可替代（绿）：耐压、精度、值偏差、封装都满足或优于需求；
* 仅供参考（橙）：缺参数判不了，或只有型号相近。

参数用 ``Mapping`` 传，键名兼容 BOM/立创/库存几套叫法（见 ``_FIELD_ALIASES``）。
值解析复用 :mod:`stockloc.weld` 的 ``parse_passive_text`` 和 ``pkg_key``：
``100nF`` / ``0.1uF`` / ``4K7`` 都走同一套归一化；本模块只补一个
嘉立创/BOM 常见的 EIA 三位码（``104`` = 100nF）和 ``C0603``/``R0603``
前缀区分（两者封装不算一致）。

判定不做任何静默猜测：需求里写了耐压/精度/封装，候选缺这一项就进橙档。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Mapping

from .weld import parse_passive_text, pkg_key

RED = "red"
GREEN = "green"
ORANGE = "orange"

LEVEL_LABELS = {RED: "不可用", GREEN: "可替代", ORANGE: "仅供参考"}

DEFAULT_VALUE_TOLERANCE = 5.0

_FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "value": ("value", "val", "spec", "值", "参数"),
    "voltage": ("voltage", "vmax", "max_voltage", "voltage_rating", "耐压"),
    "tolerance": ("tolerance", "precision", "accuracy", "tol", "精度"),
    "package": ("package", "footprint", "pkg", "封装"),
    "type": ("type", "kind", "category", "类型"),
    "model": ("model", "pn", "part", "型号"),
}

_TYPE_ALIASES = {
    "电阻": "电阻",
    "resistor": "电阻",
    "res": "电阻",
    "电容": "电容",
    "capacitor": "电容",
    "cap": "电容",
    "电感": "电感",
    "inductor": "电感",
    "芯片": "芯片",
    "ic": "芯片",
    "集成电路": "芯片",
    "mcu": "芯片",
}
_KIND_LABELS = {"R": "电阻", "C": "电容"}
_KIND_VALUE_LABELS = {"R": "阻值", "C": "容值"}

_VOLTAGE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*([kK]?)\s*V(?:DC|AC)?", re.IGNORECASE)
_TOLERANCE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")
_EIA_CODE_RE = re.compile(r"^(\d{2})(\d)$")
_PACKAGE_PREFIX_RE = re.compile(r"^\s*([RCL])[\s_-]*(?=\d)", re.IGNORECASE)


@dataclass
class CheckResult:
    """一次候选判定。``level`` 是 red/green/orange，``reasons`` 逐条给依据。"""

    level: str
    reasons: list[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        return LEVEL_LABELS.get(self.level, self.level)


def _field(part: Mapping, name: str) -> str:
    for key in _FIELD_ALIASES[name]:
        value = part.get(key)
        if value not in (None, ""):
            return str(value).strip()
    return ""


def _type_key(text: str) -> str:
    raw = (text or "").strip()
    if not raw:
        return ""
    key = re.sub(r"[\s_-]+", "", raw).lower()
    return _TYPE_ALIASES.get(key, raw)


def _parse_voltage(text: str) -> float | None:
    match = _VOLTAGE_RE.search(text or "")
    if not match:
        return None
    scale = 1000.0 if match.group(2).lower() == "k" else 1.0
    return float(match.group(1)) * scale


def _parse_tolerance(text: str) -> float | None:
    match = _TOLERANCE_RE.search(text or "")
    return float(match.group(1)) if match else None


def _packages(text: str) -> tuple[str, str]:
    """返回 ``(前缀, 封装键)``；前缀只认 R/C/L（C0603 / R0603 / L0805）。"""
    raw = (text or "").strip()
    if not raw:
        return "", ""
    match = _PACKAGE_PREFIX_RE.match(raw)
    prefix = match.group(1).upper() if match else ""
    return prefix, pkg_key(raw)


def _parse_eia_code(text: str, kind: str) -> tuple[str, float] | None:
    """EIA 三位码：104 → 10×10^4 pF = 100nF；电阻上下文里按欧姆算。"""
    match = _EIA_CODE_RE.fullmatch((text or "").strip())
    if not match or text.strip().startswith("0"):
        return None
    number = int(match.group(1)) * (10 ** int(match.group(2)))
    if kind == "电阻":
        return "R", float(number)
    if kind == "电容":
        return "C", float(number) * 1e-12
    return None


def _parse_value(text: str, type_text: str) -> tuple[str, float] | None:
    parsed = parse_passive_text(text)
    if parsed is not None:
        return parsed
    return _parse_eia_code(text, _type_key(type_text))


def _fmt_number(value: float) -> str:
    text = f"{value:.6f}".rstrip("0").rstrip(".")
    return text or "0"


def _fmt_value(kind: str, value: float) -> str:
    if kind == "C":
        if value >= 1e-3:
            return f"{_fmt_number(value / 1e-3)}mF"
        if value >= 1e-6:
            return f"{_fmt_number(value / 1e-6)}uF"
        if value >= 1e-9:
            return f"{_fmt_number(value / 1e-9)}nF"
        return f"{_fmt_number(value / 1e-12)}pF"
    if value >= 1e6:
        return f"{_fmt_number(value / 1e6)}MΩ"
    if value >= 1e3:
        return f"{_fmt_number(value / 1e3)}kΩ"
    return f"{_fmt_number(value)}Ω"


def _fmt_percent(value: float) -> str:
    return "∞" if value == float("inf") else _fmt_number(value)


def _deviation(need: float, candidate: float) -> float:
    if need == 0:
        return 0.0 if candidate == 0 else float("inf")
    return abs(candidate - need) / abs(need) * 100.0


def _models_similar(left: str, right: str) -> bool:
    def compact(text: str) -> str:
        return re.sub(r"[^A-Za-z0-9]+", "", text or "").upper()

    a, b = compact(left), compact(right)
    if not a or not b:
        return False
    return a == b or a in b or b in a


def check_candidate(
    need: Mapping,
    candidate: Mapping,
    *,
    value_tolerance: float = DEFAULT_VALUE_TOLERANCE,
) -> CheckResult:
    """判定一个库存候选能否替代 BOM 需求。

    ``value_tolerance`` 是阻容值允许的相对误差百分比（默认 5%）。
    需求写了的项，候选缺了就进橙档，不猜。
    """
    if value_tolerance < 0:
        raise ValueError("value_tolerance 不能为负数")

    need = need or {}
    candidate = candidate or {}

    reds: list[str] = []
    greens: list[str] = []
    notes: list[str] = []
    missing: list[str] = []

    need_type = _type_key(_field(need, "type"))
    cand_type = _type_key(_field(candidate, "type"))
    need_value_text = _field(need, "value")
    cand_value_text = _field(candidate, "value")
    need_parsed = _parse_value(need_value_text, need_type)
    cand_parsed = _parse_value(cand_value_text, cand_type)

    need_kind = need_parsed[0] if need_parsed else ""
    cand_kind = cand_parsed[0] if cand_parsed else ""

    # 类型：显式类型优先；没写就用值解析出的阻/容类型兜底。
    if need_type and cand_type:
        if need_type != cand_type:
            reds.append(f"类型 {need_type} ≠ {cand_type}")
    elif need_kind and cand_kind and need_kind != cand_kind:
        reds.append(
            f"类型 {_KIND_LABELS[need_kind]} ≠ {_KIND_LABELS[cand_kind]}"
        )

    # 值：同类才比较，相对误差超限即红。
    if need_parsed and cand_parsed:
        if need_kind == cand_kind:
            deviation = _deviation(need_parsed[1], cand_parsed[1])
            label = _KIND_VALUE_LABELS[need_kind]
            if deviation > value_tolerance:
                reds.append(
                    f"{label}偏差 {_fmt_percent(deviation)}% > "
                    f"{_fmt_number(value_tolerance)}%"
                    f"（需 {_fmt_value(need_kind, need_parsed[1])}，"
                    f"候选 {_fmt_value(cand_kind, cand_parsed[1])}）"
                )
            else:
                greens.append(
                    f"{label} {_fmt_value(cand_kind, cand_parsed[1])} ≈ "
                    f"{_fmt_value(need_kind, need_parsed[1])}，"
                    f"偏差 {_fmt_percent(deviation)}% ≤ "
                    f"{_fmt_number(value_tolerance)}%"
                )
    else:
        if not need_parsed or not cand_parsed:
            missing.append("值")

    # 耐压：需求写了才比较；候选缺/读不出就进橙档。
    need_voltage_text = _field(need, "voltage")
    if need_voltage_text:
        need_voltage = _parse_voltage(need_voltage_text)
        cand_voltage = _parse_voltage(_field(candidate, "voltage"))
        if need_voltage is None or cand_voltage is None:
            missing.append("耐压")
        elif cand_voltage < need_voltage:
            reds.append(
                f"耐压 {_fmt_number(cand_voltage)}V < "
                f"{_fmt_number(need_voltage)}V"
            )
        else:
            greens.append(
                f"耐压 {_fmt_number(cand_voltage)}V ≥ "
                f"{_fmt_number(need_voltage)}V"
            )

    # 精度：数值越小越好；候选精度数值大于需求即红。
    need_tolerance_text = _field(need, "tolerance")
    if need_tolerance_text:
        need_tolerance = _parse_tolerance(need_tolerance_text)
        cand_tolerance = _parse_tolerance(_field(candidate, "tolerance"))
        if need_tolerance is None or cand_tolerance is None:
            missing.append("精度")
        elif cand_tolerance > need_tolerance:
            reds.append(
                f"精度 {_fmt_number(cand_tolerance)}% > "
                f"{_fmt_number(need_tolerance)}%"
            )
        else:
            greens.append(
                f"精度 {_fmt_number(cand_tolerance)}% ≤ "
                f"{_fmt_number(need_tolerance)}%"
            )

    # 封装：C0603 与 R0603 前缀不同即不一致；1608/0603 这类别名算一致。
    need_package_text = _field(need, "package")
    cand_package_text = _field(candidate, "package")
    if not need_package_text or not cand_package_text:
        missing.append("封装")
    else:
        need_prefix, need_package = _packages(need_package_text)
        cand_prefix, cand_package = _packages(cand_package_text)
        if not need_package or not cand_package:
            missing.append("封装")
        elif need_prefix and cand_prefix and need_prefix != cand_prefix:
            reds.append(f"封装 {need_package_text} ≠ {cand_package_text}")
        elif need_package != cand_package:
            reds.append(f"封装 {need_package_text} ≠ {cand_package_text}")
        elif need_package_text == cand_package_text:
            greens.append(f"封装 {need_package_text} = {cand_package_text}")
        else:
            greens.append(
                f"封装 {need_package_text} ≈ {cand_package_text}"
                f"（同为 {need_package}）"
            )

    # 值换算不出来时，型号相近只作参考，不当成可替代。
    if not (need_parsed and cand_parsed):
        need_model = _field(need, "model")
        cand_model = _field(candidate, "model")
        if _models_similar(need_model, cand_model):
            notes.append(f"型号相近：{cand_model} ≈ {need_model}（值无法换算）")

    reasons = reds + greens + notes
    if missing:
        reasons.append("缺参数：" + "/".join(dict.fromkeys(missing)))

    if reds:
        level = RED
    elif missing or notes:
        level = ORANGE
    else:
        level = GREEN
    return CheckResult(level=level, reasons=reasons)


__all__ = [
    "DEFAULT_VALUE_TOLERANCE",
    "GREEN",
    "LEVEL_LABELS",
    "ORANGE",
    "RED",
    "CheckResult",
    "check_candidate",
]
