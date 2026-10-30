"""BOM 展开与齐套分析（纯逻辑，不依赖 Qt）。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .store import Slot, fmt_qty

# 电阻/电容的 BOM 子件写成「值-封装」，例如 10K-0603、100nF-0805。
PACKAGE_RE = re.compile(
    r"(?<!\d)(0201|0402|0603|0805|1206|1210|2512)(?!\d)", re.IGNORECASE
)
SPEC_SUFFIX_RE = re.compile(
    r"^(?P<pn>.+?)[-_\s/]+(?P<spec>0201|0402|0603|0805|1206|1210|2512)$",
    re.IGNORECASE,
)
PASSIVE_VALUE_RE = re.compile(
    r"^(?:\d+(?:\.\d+)?(?:[RKM]|[pnum]F)|\d+[RKM]\d+)$", re.IGNORECASE
)
GROUP_ORDER = ("电阻", "电容", "芯片", "连接器", "其他")
RES_MULT = {"R": 1.0, "K": 1e3, "M": 1e6}
CAP_MULT = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3}


def package_of(spec: str) -> str:
    """从「0805」「0805 50V」里取出封装；没有就原样返回。"""
    text = (spec or "").strip()
    match = PACKAGE_RE.search(text)
    return match.group(1).upper() if match else text


RES_R_UNIT = re.compile(r"^(\d+(?:\.\d+)?)R(?=$|[-_/\s])", re.IGNORECASE)


def display_pn(pn: str) -> str:
    """把电阻料号末尾的 R 单位显示成 Ω；内部仍保留 R 做匹配。"""
    return RES_R_UNIT.sub(r"\1Ω", (pn or "").strip())


def split_spec(pn: str) -> tuple[str, str]:
    """10K-0603 → (10K, 0603)；没有封装后缀时返回 (pn, "")。"""
    text = (pn or "").strip()
    match = SPEC_SUFFIX_RE.match(text)
    if not match:
        return text, ""
    return match.group("pn").strip(), match.group("spec").upper()


def _resistance(text: str) -> float | None:
    """把 51R / 1K / 4K7 / 0R1 解析成欧姆数；不是电阻值就返回 None。"""
    value = (text or "").strip().replace("Ω", "R").replace("Ω", "R")
    value = re.sub(r"(?i)\s*OHMS?\s*$", "R", value)
    match = re.match(r"^(\d+)([RKM])(\d+)", value, re.IGNORECASE)
    if match:
        return float(f"{match.group(1)}.{match.group(3)}") * RES_MULT[match.group(2).upper()]
    match = re.match(r"^(\d+(?:\.\d+)?)\s*([RKM])", value, re.IGNORECASE)
    if match:
        return float(match.group(1)) * RES_MULT[match.group(2).upper()]
    return None


def _capacitance(text: str) -> float | None:
    """把 100nF / 4.7uF / 15pF 解析成法拉数；不是电容值就返回 None。"""
    value = (text or "").strip().replace("µ", "u").replace("μ", "u")
    match = re.match(r"^(\d+(?:\.\d+)?)\s*(pF|nF|uF|mF)", value, re.IGNORECASE)
    if match:
        return float(match.group(1)) * CAP_MULT[match.group(2)[0].lower()]
    return None


def part_group(pn: str, name: str = "") -> str:
    """按名称和料号把物料归到 电阻/电容/芯片/连接器/其他。"""
    n = (name or "").strip()
    upper_name = n.upper()
    base, _spec = split_spec(pn)
    upper = base.upper()

    if "电阻" in n or "RESISTOR" in upper_name:
        return "电阻"
    if "电容" in n or "MLCC" in upper_name or "CAPACITOR" in upper_name:
        return "电容"
    if any(
        key in n
        for key in (
            "芯片", "集成电路", "单片机", "转串口", "运放", "比较器",
            "ADC", "DAC", "存储", "逻辑", "驱动", "基准", "光耦",
        )
    ):
        return "芯片"
    if "稳压" in n and "二极管" not in n:
        return "芯片"
    if "MCU" in upper_name or "LDO" in upper_name:
        return "芯片"
    if any(key in upper_name for key in ("DCDC", "DC-DC")):
        return "芯片"
    if any(key in n for key in ("连接器", "插座", "端子", "排针", "排母", "母座")):
        return "连接器"
    if any(key in upper_name for key in ("USB", "TYPE-C", "CONNECTOR", "HEADER", "SOCKET")):
        return "连接器"

    if _resistance(base) is not None:
        return "电阻"
    if _capacitance(base) is not None:
        return "电容"
    if upper.startswith(("IC-", "MCU-")):
        return "芯片"
    if any(
        key in upper
        for key in (
            "STM32", "CH340", "AMS1117", "LM358", "NE555", "ESP32",
            "NRF", "TPS", "MP1584", "LDO",
        )
    ):
        return "芯片"
    if (
        any(key in upper for key in ("USB", "TYPE-C", "CONN", "HEADER", "SOCKET", "PLUG"))
        or upper.startswith(("XH", "PH"))
    ):
        return "连接器"
    return "其他"


def default_part_name(pn: str) -> str:
    """没有料号档案时，按阻容值/料号推断一个固定的名称类型。"""
    return {
        "电阻": "贴片电阻",
        "电容": "MLCC",
        "芯片": "芯片",
        "连接器": "连接器",
    }.get(part_group(pn), "其他")


def sort_value(pn: str, group: str = "") -> float | None:
    """分组内排序值：电阻是欧姆数，电容是法拉数，其他返回 None。"""
    base, _spec = split_spec(pn)
    if group == "电阻":
        value = _resistance(base)
        if value is None and re.fullmatch(r"\d+(?:\.\d+)?", base):
            value = float(base)
        return value
    if group == "电容":
        return _capacitance(base)
    return None


def natural_key(text: str) -> tuple:
    return tuple(
        int(part) if part.isdigit() else part.lower()
        for part in re.split(r"(\d+)", text or "")
    )


@dataclass
class NeedRow:
    pn: str
    name: str
    unit: str
    need: float
    stock: float
    shortage: float
    locations: str
    counted: bool = True
    part_pn: str = ""
    group: str = "其他"
    sort_value: float | None = None
    note: str = ""
    dielectric: str = ""
    tolerance: str = ""
    lcsc: str = ""
    link: str = ""

    @property
    def meta_text(self) -> str:
        return " · ".join(
            x
            for x in (
                self.dielectric,
                self.tolerance,
                self.lcsc,
                self.link,
                self.note,
            )
            if x
        )

    @property
    def status(self) -> str:
        if not self.counted:
            return ""
        return "缺料" if self.shortage > 1e-9 else "齐套"


@dataclass
class Analysis:
    root: str
    qty: float
    needs: list[NeedRow] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def shortage_lines(self) -> int:
        return sum(1 for n in self.needs if n.counted and n.shortage > 1e-9)

    @property
    def uncounted_lines(self) -> int:
        return sum(1 for n in self.needs if not n.counted)

    @property
    def counted_lines(self) -> int:
        return sum(1 for n in self.needs if n.counted)

    @property
    def ready_rate(self) -> float | None:
        if not self.counted_lines:
            return None
        return 1 - self.shortage_lines / self.counted_lines


def group_needs(rows: list[NeedRow]) -> list[tuple[str, list[NeedRow]]]:
    """按固定分类分组；电阻/电容先按封装、再按值升序，其他按料号自然序。"""
    buckets: dict[str, list[NeedRow]] = {group: [] for group in GROUP_ORDER}
    for row in rows:
        group = row.group if row.group in buckets else "其他"
        buckets[group].append(row)
    result: list[tuple[str, list[NeedRow]]] = []
    for group in GROUP_ORDER:
        items = buckets[group]
        if not items:
            continue
        if group in ("电阻", "电容"):
            def key(row: NeedRow) -> tuple:
                _base, spec = split_spec(row.pn)
                package = package_of(spec) if spec else ""
                return (
                    not package,
                    package,
                    row.sort_value is None,
                    row.sort_value if row.sort_value is not None else 0.0,
                    natural_key(row.pn),
                )

            items.sort(key=key)
        else:
            items.sort(
                key=lambda row: (
                    row.sort_value is None,
                    row.sort_value if row.sort_value is not None else 0.0,
                    natural_key(row.pn),
                )
            )
        result.append((group, items))
    return result


def pending_sort_key(display_pn: str) -> tuple:
    """待入库清单排序：按分组，电阻/电容先封装再值，其他按自然序。"""
    base, spec = split_spec(display_pn)
    if spec and not PASSIVE_VALUE_RE.match(base):
        base, spec = display_pn, ""
    group = part_group(display_pn)
    index = GROUP_ORDER.index(group)
    if group in ("电阻", "电容"):
        package = package_of(spec) if spec else ""
        value = sort_value(display_pn, group)
        return (
            index,
            not package,
            package,
            value is None,
            value if value is not None else 0.0,
            natural_key(display_pn),
        )
    return (index, False, "", True, 0.0, natural_key(display_pn))


def explode(
    root: str, qty: float, children: dict[str, list[tuple[str, float]]], max_depth: int = 32
) -> tuple[dict[str, float], list[str]]:
    """把多层 BOM 展开成叶子物料需求 {料号: 数量}。"""
    needs: dict[str, float] = {}
    warnings: list[str] = []

    def walk(pn: str, need: float, path: list[str], depth: int) -> None:
        if depth > max_depth:
            warnings.append(f"BOM 超过 {max_depth} 层，已截断：{pn}")
            return
        if pn in path:
            cycle = path[path.index(pn):] + [pn]
            warnings.append("BOM 存在循环引用：" + " → ".join(cycle))
            return
        kids = children.get(pn)
        if not kids:
            needs[pn] = needs.get(pn, 0.0) + need
            return
        for child, per in kids:
            if per <= 0:
                warnings.append(f"{pn} → {child} 的用量为 {fmt_qty(per)}，已跳过")
                continue
            walk(child, need * per, path + [pn], depth + 1)

    walk(root.strip(), float(qty), [], 0)
    return {k: round(v, 6) for k, v in needs.items()}, warnings


def analyze(
    root: str,
    qty: float,
    children: dict[str, list[tuple[str, float]]],
    parts: dict[str, dict],
    stock: dict[str, float],
    locations: dict[str, list[Slot]],
    uncounted: set[str] | None = None,
) -> Analysis:
    uncounted = uncounted or set()
    requirements, warnings = explode(root, qty, children)
    result = Analysis(root=root.strip(), qty=float(qty), warnings=warnings)

    # 库存按「料号 + 封装」再拆一份。BOM 子件带封装后缀时只匹配同封装，
    # 不带后缀（旧格式）仍按料号合计，避免老 BOM 突然全部缺料。
    spec_stock: dict[tuple[str, str], float] = {}
    spec_locations: dict[tuple[str, str], list[Slot]] = {}
    spec_uncounted: set[tuple[str, str]] = set()
    pn_specs: dict[str, set[str]] = {}
    for pn, slots in locations.items():
        for slot in slots:
            spec = package_of(slot.spec)
            if not spec:
                continue
            key = (pn, spec)
            spec_locations.setdefault(key, []).append(slot)
            pn_specs.setdefault(pn, set()).add(spec)
            if slot.qty is None:
                spec_uncounted.add(key)
            else:
                spec_stock[key] = spec_stock.get(key, 0.0) + float(slot.qty)

    resolved: dict[str, tuple[str, str, list[Slot], float, bool]] = {}
    missing: list[str] = []
    mismatches: list[str] = []
    unspecified: list[str] = []
    split_pns: dict[str, str] = {}

    for key in requirements:
        part, spec = split_spec(key)
        # 库存里已有同名料号时优先按整号匹配，避免误拆真实的带横杠料号。
        exact = key in locations or key in parts
        if spec and not exact and PASSIVE_VALUE_RE.match(part):
            spec_key = (part, spec)
            slots = spec_locations.get(spec_key, [])
            have = spec_stock.get(spec_key, 0.0)
            counted = spec_key not in spec_uncounted
            resolved[key] = (key, part, slots, have, counted)
            split_pns[part] = key
            if part not in parts:
                missing.append(part)
            if not slots:
                other = sorted(pn_specs.get(part, set()) - {spec})
                if other:
                    mismatches.append(f"{key}（库存 {'/'.join(other)}）")
                elif part in locations:
                    mismatches.append(f"{key}（库存未填封装）")
        else:
            slots = locations.get(key, [])
            have = float(stock.get(key, 0.0))
            counted = key not in uncounted
            resolved[key] = (key, key, slots, have, counted)
            if key not in parts:
                missing.append(key)
            if len(pn_specs.get(key, set())) > 1:
                unspecified.append(key)

    missing = sorted(set(missing))
    mismatches = sorted(set(mismatches))
    unspecified = sorted(set(unspecified))
    mixed = sorted(set(split_pns) & set(requirements))

    if missing:
        shown = "、".join(missing[:5]) + ("…" if len(missing) > 5 else "")
        warnings.append(f"{len(missing)} 项物料未建档（无名称/单位）：{shown}")
    if mismatches:
        shown = "、".join(mismatches[:5]) + ("…" if len(mismatches) > 5 else "")
        warnings.append(f"封装与库存不匹配：{shown}")
    if unspecified:
        shown = "、".join(
            f"{pn}（{'/'.join(sorted(pn_specs[pn]))}）" for pn in unspecified[:5]
        ) + ("…" if len(unspecified) > 5 else "")
        warnings.append(f"BOM 未注明封装，库存按封装合计：{shown}")
    if mixed:
        shown = "、".join(mixed[:5]) + ("…" if len(mixed) > 5 else "")
        warnings.append(f"同一料号同时有带封装和不带封装的行，库存可能重复计算：{shown}")

    for key in sorted(requirements):
        need = requirements[key]
        display, part, slots, have, counted = resolved[key]
        info = parts.get(part, {})
        name = info.get("name", "")
        group = part_group(display, name)
        loc_text = "；".join(_loc_text(s) for s in slots[:3])
        if len(slots) > 3:
            loc_text += f" +{len(slots) - 3} 处"
        result.needs.append(
            NeedRow(
                pn=display,
                name=name,
                unit=info.get("unit", ""),
                need=need,
                stock=have,
                shortage=round(max(0.0, need - have), 6),
                locations=loc_text,
                counted=counted,
                part_pn=part,
                group=group,
                sort_value=sort_value(display, group),
                note=info.get("note", ""),
                dielectric=info.get("dielectric", ""),
                tolerance=info.get("tolerance", ""),
                lcsc=info.get("lcsc", ""),
                link=info.get("link", ""),
            )
        )

    return result


def split_needs(rows: list[NeedRow]) -> tuple[list[NeedRow], list[NeedRow]]:
    """已匹配 = 有位置且（数量未知或库存 > 0）；其余都进采购清单。"""
    matched: list[NeedRow] = []
    buy: list[NeedRow] = []
    for row in rows:
        available = bool(row.locations) and (not row.counted or row.stock > 0)
        (matched if available else buy).append(row)
    return matched, buy


def needs_csv(
    analysis: Analysis, pending: set[str] | None = None
) -> str:
    pending = pending or set()
    matched, buy = split_needs(analysis.needs)
    lines = [
        f"# BOM 分析  根件={analysis.root}  数量={fmt_qty(analysis.qty)}",
        f"# 已匹配 {len(matched)} 项 · 需要采购 {len(buy)} 项",
        "",
    ]
    for title, rows in (
        ("已匹配（有位置/库存）", matched),
        ("需要采购（无位置或库存为 0）", buy),
    ):
        lines.append(f"# {title}")
        lines.append(
            "分组,料号,名称,需求,库存,缺口,状态,单位,位置,待入库,"
            "介质,精度,立创编号,链接,备注"
        )
        for group, items in group_needs(rows):
            for n in items:
                lines.append(
                    ",".join(
                        _csv(x)
                        for x in (
                            group,
                            n.pn,
                            n.name,
                            fmt_qty(n.need),
                            fmt_qty(n.stock) if n.counted else "",
                            fmt_qty(n.shortage) if n.counted else "",
                            n.status,
                            n.unit,
                            n.locations,
                            "是" if n.pn in pending else "",
                            n.dielectric,
                            n.tolerance,
                            n.lcsc,
                            n.link,
                            n.note,
                        )
                    )
                )
        lines.append("")
    return "\n".join(lines).rstrip()


def _loc_text(slot: Slot) -> str:
    if slot.qty is None:
        return f"{slot.box} {slot.label} ?"
    return f"{slot.box} {slot.label}×{fmt_qty(slot.qty)}"


def _csv(value: str) -> str:
    text = str(value)
    if any(ch in text for ch in ',;"\n'):
        return '"' + text.replace('"', '""') + '"'
    return text
