"""BOM 展开与齐套分析（纯逻辑，不依赖 Qt）。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .categories import MINOR_TO_MAJOR, OTHER_NAME, canonical_minor, split_category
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
    r"^(?:"
    r"\d+(?:\.\d+)?(?:[RKM]|[pnumµμ]F)"  # 10K / 100nF / 10µF
    r"|\d+(?:\.\d+)?[RKM]?(?:Ω|OHMS?)"  # 330Ω / 20mΩ / 100kΩ
    r"|\d+[RKM]\d+(?:Ω)?"  # 4K7 / 4K7Ω
    r")$",
    re.IGNORECASE,
)
# 24MHz / 32.768kHz 这类晶振值。必须带 Hz，否则 16M 会被当成 16MΩ 电阻。
FREQ_RE = re.compile(r"^\d+(?:\.\d+)?\s*[km]?hz$", re.IGNORECASE)
GROUP_ORDER = ("电阻", "电容", "芯片", "连接器", "其他")
# 大小写有别：20mΩ 是毫欧，20M 是兆欧。
RES_MULT = {"R": 1.0, "K": 1e3, "M": 1e6, "m": 1e-3}
CAP_MULT = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3}


def package_of(spec: str) -> str:
    """从「0805」「0805 50V」里取出封装；没有就原样返回。"""
    text = (spec or "").strip()
    match = PACKAGE_RE.search(text)
    return match.group(1).upper() if match else text


RES_R_UNIT = re.compile(r"^(\d+(?:\.\d+)?)R(?=$|[-_/\s])", re.IGNORECASE)
_RES_VALUE_RE = re.compile(
    r"^(\d+(?:\.\d+)?)\s*([RrKkMm])(\d+)?R?(?=$|[-_/\s])"
)
_CAP_VALUE_RE = re.compile(
    r"^(\d+(?:\.\d+)?)\s*([pnum])\s*F(?=$|[-_/\s])", re.IGNORECASE
)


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


def join_pn(base: str, spec: str = "") -> str:
    """split_spec 的反向：值 + 封装 → BOM 子件键（10K + 0603 → 10K-0603）。

    spec 不是封装（如芯片的 SOP-8）时不拼后缀，避免造出 HT7533-3V-SOP-8。
    """
    base = (base or "").strip()
    if not base:
        return ""
    match = PACKAGE_RE.search(spec or "")
    if not match or match.group(1).upper() in base.upper():
        return base
    return f"{base}-{match.group(1).upper()}"


def _res_mult(unit: str) -> float:
    """R/K/M 不分大小写，但 m 必须是毫（20mΩ）；不能一律 upper。"""
    return RES_MULT.get(unit) or RES_MULT[unit.upper()]


def _resistance(text: str) -> float | None:
    """把 51R / 1K / 4K7 / 0R1 / 20mΩ 解析成欧姆数；不是电阻值就返回 None。

    必须整串是电阻值，所以 24MHz、32.768KHz、4.7uH 都不会再被当成电阻。
    """
    value = (text or "").strip().replace("Ω", "R").replace("Ω", "R")
    value = re.sub(r"(?i)\s*OHMS?\s*$", "R", value)
    match = _RES_VALUE_RE.match(value)
    if not match:
        return None
    number = float(match.group(1))
    if match.group(3):
        number += float(f"0.{match.group(3)}")
    return number * _res_mult(match.group(2))


def _capacitance(text: str) -> float | None:
    """把 100nF / 4.7uF / 10µF / 15pF 解析成法拉数；不是电容值就返回 None。"""
    value = (text or "").strip().replace("µ", "u").replace("μ", "u")
    match = _CAP_VALUE_RE.match(value)
    if not match:
        return None
    return float(match.group(1)) * CAP_MULT[match.group(2).lower()]


def value_key(pn: str) -> tuple[str, str] | None:
    """阻容的「同值」比较键：10µF / 10uF / 10000nF 同键，1kΩ / 1K 同键。

    只用来把 BOM 里的写法和库存料号对上，不改写料号本身。
    """
    base, _spec = split_spec(pn)
    value = _resistance(base)
    if value is not None:
        return ("R", f"{value:.6g}")
    value = _capacitance(base)
    if value is not None:
        return ("C", f"{value:.6g}")
    return None


def part_group(pn: str, name: str = "") -> str:
    """按名称和料号把物料归到 电阻/电容/芯片/连接器/其他。"""
    n = (name or "").strip()
    upper_name = n.upper()
    base, _spec = split_spec(pn)
    upper = base.upper()

    if FREQ_RE.match(base):
        # 24MHz 是晶振的值，不能掉进下面「电阻」分支（24M → 24000000Ω）。
        return _GROUP_BY_MAJOR.get(split_category(n)[0], "其他")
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

    by_major = _GROUP_BY_MAJOR.get(split_category(n)[0])
    if by_major:
        return by_major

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


# 已经归到具体小类的名称，按大类落进 BOM 的五个分组。
# 分立器件（二极管/三极管/电感/开关/光电器件）不塞进“芯片”，仍算“其他”。
_GROUP_BY_MAJOR = {
    "电阻": "电阻",
    "电容": "电容",
    "连接器": "连接器",
    "端子": "连接器",
    "电源管理": "芯片",
    "单片机 / 微控制器": "芯片",
    "存储器": "芯片",
    "逻辑器件": "芯片",
    "时钟和定时": "芯片",
    "运算放大器 / 比较器": "芯片",
    "通信接口芯片": "芯片",
    "ADC / DAC / 数据转换": "芯片",
    "信号隔离器件": "芯片",
    "数码管驱动 / LED驱动": "芯片",
    "射频芯片 / 天线": "芯片",
    "碳化硅(SiC)器件": "芯片",
    "氮化镓(GaN)器件": "芯片",
    "光耦": "芯片",
    "显示屏": "芯片",
}


def default_part_name(pn: str) -> str:
    """没有料号档案时，按型号/阻容值推断一个固定的名称小类。"""
    base, _spec = split_spec(pn)
    if FREQ_RE.match(base):
        return "无源晶振"
    minor = canonical_minor(base)
    if minor in MINOR_TO_MAJOR:
        return minor
    return {
        "电阻": "贴片电阻",
        "电容": "MLCC",
        "芯片": "芯片",
        "连接器": "连接器",
    }.get(part_group(pn), OTHER_NAME)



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


def _resolve_alias(
    pn: str,
    spec: str,
    parts: dict[str, dict],
    locations: dict[str, list[Slot]],
    spec_locations: dict[tuple[str, str], list[Slot]],
    value_pns: dict[tuple[str, str], list[str]],
) -> str:
    """把 BOM 里的 10µF-0402 / 1kΩ-0402 换成库存里同值的真实料号。

    只认「同值且同封装」的别名，且别名必须唯一；有歧义时保持原样，
    交给后面的缺料/封装提示，不猜。
    """
    if pn in parts or pn in locations:
        return pn
    vk = value_key(pn)
    if vk is None:
        return pn
    known = set(parts) | set(locations)
    hits = [alias for alias in value_pns.get(vk, []) if alias in known]
    if not hits:
        return pn
    if spec:
        same_pkg = [a for a in hits if (a, spec) in spec_locations]
        if same_pkg:
            hits = same_pkg
        else:
            # 都没格位时，料号里写着封装的那个更像（20mR-R1206_Kelvin）。
            named = [a for a in hits if spec in a.upper()]
            if named:
                hits = named
    # 多个同值料号仍有歧义时不猜，留给缺料/封装提示。
    return hits[0] if len(hits) == 1 else pn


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

    # BOM 里常写 10µF-0402、1kΩ-0402，库存存的是 10uF、1K。按「同值」给一份
    # 别名表，让这些行也能落到真实料号上，而不是整列报缺料。
    value_pns: dict[tuple[str, str], list[str]] = {}
    for pn in sorted(set(parts) | set(locations)):
        vk = value_key(pn)
        if vk is not None:
            value_pns.setdefault(vk, []).append(pn)

    for key in requirements:
        part, spec = split_spec(key)
        # 库存里已有同名料号时优先按整号匹配，避免误拆真实的带横杠料号。
        exact = key in locations or key in parts
        if spec and not exact and PASSIVE_VALUE_RE.match(part):
            part = _resolve_alias(
                part, spec, parts, locations, spec_locations, value_pns
            )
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
            found = key if exact else _resolve_alias(
                key, "", parts, locations, spec_locations, value_pns
            )
            slots = locations.get(found, [])
            have = float(stock.get(found, 0.0))
            counted = found not in uncounted
            resolved[key] = (key, found, slots, have, counted)
            if found not in parts:
                missing.append(key)
            if len(pn_specs.get(found, set())) > 1:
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
        if not name or name == OTHER_NAME:
            # 档案里没名称（或被导成“其他”）时按型号/阻容值给个小类，
            # 免得整表都是“其他”；认不出来仍留原样。
            derived = default_part_name(display)
            if derived != OTHER_NAME:
                name = derived
        if FREQ_RE.match(split_spec(display)[0]) and (
            not name or name == OTHER_NAME
            or split_category(name)[0] in ("电阻", "电容")
        ):
            # 晶振的值（24MHz）常被档案误标成“贴片电阻/MLCC”，这里只改显示。
            name = "无源晶振"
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
