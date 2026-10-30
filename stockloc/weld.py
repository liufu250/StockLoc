"""焊接辅助：从嘉立创焊接 HTML 取 BOM，并把每行匹配到本机库位。

这里只做纯数据逻辑，不依赖 Qt；页面负责读 HTML、显示和联动。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .bom import natural_key
from .store import Slot, fmt_qty

PKG_RE = re.compile(
    r"(?<!\d)(0201|0402|0603|0805|1206|1210|1812|2010|2512)(?!\d)"
)
REF_RE = re.compile(r"^[A-Za-z]{1,4}\d{1,4}$")
REF_RANGE_RE = re.compile(
    r"^([A-Za-z]{1,4})(\d+)\s*[-~]\s*(?:([A-Za-z]{1,4}))?(\d+)$"
)
FOOTPRINT_REF_RE = re.compile(r"^(?:R|C|L)\d{4}$", re.IGNORECASE)
PACKAGE_PREFIXES = {
    "LQFP", "TQFP", "QFP", "QFN", "SOP", "SSOP", "TSSOP", "MSOP", "DIP",
    "SOT", "TO", "BGA", "LGA", "DFN", "HDR", "USB", "SMA", "SMB", "SMC",
    "DO", "SC", "DPAK", "SOIC", "SOD", "MELF", "PLCC", "LCC", "CSP",
    "WLCSP", "BQFP", "PQFP", "MQFP",
}
RES_FULL_RE = re.compile(r"^(\d+(?:\.\d+)?)([RKM])(\d+)?$", re.IGNORECASE)
CAP_FULL_RE = re.compile(r"^(\d+(?:\.\d+)?)([pnum])F?$", re.IGNORECASE)
RES_ANY_RE = re.compile(
    r"(?<![A-Za-z0-9_])(\d+(?:\.\d+)?)([RKM])(\d+)?(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
CAP_ANY_RE = re.compile(
    r"(?<![A-Za-z0-9_])(\d+(?:\.\d+)?)([pnum])F?(?![A-Za-z0-9_])",
    re.IGNORECASE,
)

RES_MULT = {"R": 1.0, "K": 1e3, "M": 1e6}
CAP_MULT = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3}

NON_PASSIVE_PREFIXES = {
    "L", "D", "LED", "XTAL", "FUSE", "SW", "CON", "HDR", "USB", "MOS",
    "IC", "MCU", "RELAY", "BUZZER", "FAN", "DC", "WIRE", "CABLE", "CASE",
    "TAPE", "HEAT", "THERMO", "BAT", "NUT", "WASH", "STDOFF", "SCR",
    "MAGNET", "SPRING", "SOCKET", "FOAM", "LABEL", "TIE", "SHRINK",
    "KNURL", "PIN", "ANT", "MODULE", "MIC", "SPK", "MOTOR", "FPC", "KEY",
    "TP", "TEST", "MH", "HOLE",
}
SKIP_MODELS = {"GND", "NC", "DNP", "NA", "N/A", "测试点"}


def clean(text: object) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def norm_token(text: object) -> str:
    """比较用的紧凑形式：只留字母数字，统一大写。"""
    return re.sub(r"[^A-Za-z0-9]+", "", str(text or "")).upper()


def pkg_key(text: object) -> str:
    """封装比较键：优先取常见四位封装，否则去掉 - _ 空格后大写。"""
    raw = str(text or "").strip()
    if not raw:
        return ""
    match = PKG_RE.search(raw)
    if match:
        return match.group(1)
    key = re.sub(r"[^A-Za-z0-9]+", "", raw).upper()
    if len(key) < 2 or re.fullmatch(r"\d+", key):
        return ""
    return key


def _res_value(num: str, unit: str, frac: str | None) -> float:
    if frac is None:
        return float(num) * RES_MULT[unit.upper()]
    return float(f"{num}.{frac}") * RES_MULT[unit.upper()]


def parse_passive_text(text: object) -> tuple[str, float] | None:
    """从 BOM 的参数列读电阻/电容值；只接受完整的一个值，避免误读型号。"""
    raw = str(text or "").replace("Ω", "R").replace("Ω", "R")
    raw = raw.replace("µ", "u").replace("μ", "u").replace("Ω", "R")
    for token in re.split(r"[\s,，;；]+", raw.strip()):
        token = token.strip("()（）[]【】")
        if not token:
            continue
        match = RES_FULL_RE.fullmatch(token)
        if match:
            num, unit, frac = match.groups()
            return "R", _res_value(num, unit, frac)
        match = CAP_FULL_RE.fullmatch(token)
        if match:
            num, unit = match.groups()
            return "C", float(num) * CAP_MULT[unit.lower()]
    return None


def _prefix_of(pn: str) -> str:
    match = re.match(r"^\s*([A-Za-z]+)\s*[-_]", pn or "")
    return match.group(1).upper() if match else ""


def passive_from_pn(pn: str) -> tuple[str, float] | None:
    """从料号里读电阻/电容值和类型；带 L-/IC- 等前缀的料不按阻容处理。"""
    prefix = _prefix_of(pn)
    if prefix in NON_PASSIVE_PREFIXES:
        return None
    if prefix in ("R", "C"):
        kind = prefix
    else:
        kind = ""
    text = (pn or "").replace("Ω", "R").replace("Ω", "R")
    text = text.replace("µ", "u").replace("μ", "u")
    res = RES_ANY_RE.search(text)
    cap = CAP_ANY_RE.search(text)
    if res:
        value = _res_value(*res.groups())
        if not kind or kind == "R":
            return "R", value
    if cap:
        value = float(cap.group(1)) * CAP_MULT[cap.group(2).lower()]
        if not kind or kind == "C":
            return "C", value
    return None


def split_refs(text: object) -> list[str]:
    """把「R1,R2 / R3」或「R1-4」拆成位号列表。"""
    raw = str(text or "").replace("，", ",").replace("、", ",")
    raw = raw.replace("；", ",").replace(";", ",").replace("|", ",")
    raw = raw.replace("\n", ",")
    refs: list[str] = []
    for token in re.split(r"[\s,]+", raw.strip()):
        token = token.strip("()（）[]【】")
        if not token:
            continue
        match = REF_RANGE_RE.fullmatch(token)
        if match:
            prefix, start, end_prefix, end = match.groups()
            prefix = prefix.upper()
            if end_prefix and end_prefix.upper() != prefix:
                continue
            try:
                first, last = int(start), int(end)
            except ValueError:
                continue
            if 0 <= last - first <= 200:
                refs.extend(f"{prefix}{i}" for i in range(first, last + 1))
            continue
        if REF_RE.fullmatch(token) and not FOOTPRINT_REF_RE.fullmatch(token):
            prefix = re.match(r"[A-Za-z]+", token).group(0).upper()
            if prefix in PACKAGE_PREFIXES:
                continue
            refs.append(token.upper())
    return list(dict.fromkeys(refs))


def looks_like_refs(text: object) -> bool:
    refs = split_refs(text)
    return bool(refs)


def _layer(text: object, default: str = "") -> str:
    value = str(text or "").strip().upper()
    if value in {"F", "T", "TOP", "FRONT", "1"}:
        return "top"
    if value in {"B", "BOTTOM", "BACK", "2"}:
        return "bottom"
    return default


def _flatten_extra(extra: object) -> list[str]:
    if isinstance(extra, dict):
        values = list(extra.values())
    elif isinstance(extra, (list, tuple)):
        values = list(extra)
    else:
        values = [extra]
    result: list[str] = []
    for value in values:
        text = clean(value)
        if text:
            result.append(text)
    return result


@dataclass
class WeldRow:
    top_refs: list[str] = field(default_factory=list)
    bottom_refs: list[str] = field(default_factory=list)
    value: str = ""
    model: str = ""
    footprint: str = ""
    checked: bool = False
    has_check: bool = False
    separate_layers: bool = False
    key: str = ""
    slots: list[Slot] = field(default_factory=list)
    match_note: str = ""

    @property
    def refs(self) -> list[str]:
        return self.top_refs + self.bottom_refs

    @property
    def need(self) -> int:
        return len(self.refs)

    @property
    def location_text(self) -> str:
        if not self.slots:
            return "—"
        return " / ".join(f"{slot.label} · {slot.box}" for slot in self.slots)

    @property
    def stock_text(self) -> str:
        counted = [slot.qty for slot in self.slots if slot.qty is not None]
        if not counted:
            return ""
        total = sum(counted)
        suffix = "?" if any(slot.qty is None for slot in self.slots) else ""
        return fmt_qty(total) + suffix


@dataclass
class PartEntry:
    pn: str
    slots: list[Slot]
    kind: str
    value: float | None
    package: str
    cores: set[str]


def _entry(pn: str, slots: list[Slot], package: str) -> PartEntry:
    parsed = passive_from_pn(pn)
    kind, value = parsed if parsed else ("", None)
    raw = norm_token(pn)
    cores = {raw}
    for prefix in ("IC", "MCU", "MOS", "D", "LED", "SW", "XTAL", "HDR",
                   "CON", "FUSE", "USB"):
        if raw.startswith(prefix) and len(raw) > len(prefix) + 2:
            cores.add(raw[len(prefix):])
    return PartEntry(pn, slots, kind, value, package, cores)


class InventoryIndex:
    """把库存格位按料号聚合，按参数/封装或型号找最可能的库位。"""

    def __init__(self, slots: list[Slot]):
        groups: dict[tuple[str, str], list[Slot]] = {}
        for slot in slots:
            if not slot.pn.strip():
                continue
            package = pkg_key(slot.spec) or pkg_key(slot.pn)
            groups.setdefault((slot.pn, package), []).append(slot)
        self.entries = [
            _entry(pn, items, package)
            for (pn, package), items in groups.items()
        ]

    @classmethod
    def from_store(cls, store) -> "InventoryIndex":
        return cls(store.search(""))

    def match(self, row: WeldRow) -> tuple[list[Slot], str]:
        passive = parse_passive_text(row.value)
        if passive is None and clean(row.value) in {"0", "0Ω"}:
            if re.match(r"^\s*R", row.footprint, re.IGNORECASE):
                passive = ("R", 0.0)
        if passive is None:
            passive = parse_passive_text(row.model)
        if passive is not None:
            kind, value = passive
            candidates = [
                entry for entry in self.entries
                if entry.kind == kind and entry.value is not None
                and abs(entry.value - value) <= max(1e-12, abs(value) * 1e-9)
            ]
            package = pkg_key(row.footprint)
            if package:
                exact = [e for e in candidates if e.package == package]
                if exact:
                    candidates = exact
                else:
                    candidates = [e for e in candidates if not e.package]
            if not candidates:
                return [], ""
            packages = {e.package for e in candidates if e.package}
            note = "同值多封装" if len(packages) > 1 else ""
            return [slot for entry in candidates for slot in entry.slots], note

        models: list[str] = []
        for text in (row.model, row.value):
            model = norm_token(text)
            if len(model) >= 3 and model not in SKIP_MODELS:
                models.append(model)
        if not models:
            return [], ""
        package = pkg_key(row.footprint)
        best_score = 0
        best: list[PartEntry] = []
        for entry in self.entries:
            if not entry.kind:
                score = 0
                for model in models:
                    if model in entry.cores:
                        score = max(score, 100)
                    for core in entry.cores:
                        if len(model) >= 5 and len(core) >= 5 and (
                            model in core or core in model
                        ):
                            score = max(score, 70)
                if not score:
                    continue
                if package and entry.package and entry.package != package:
                    if score < 100:
                        continue
                    score = 85
                if score > best_score:
                    best_score, best = score, [entry]
                elif score == best_score:
                    best.append(entry)
        if best_score < 70:
            return [], ""
        note = "同型号多料号" if len(best) > 1 else ""
        return [slot for entry in best for slot in entry.slots], note


def rows_from_pcbdata(data: dict) -> list[WeldRow]:
    """从离线 HTML 里的 pcbdata（只含 bom / footprints.layer）还原 BOM 行。"""
    bom = data.get("bom") or {}
    layers = [
        _layer(item.get("layer") if isinstance(item, dict) else item)
        for item in (data.get("footprints") or [])
    ]
    raw_entries: list[tuple[object, str]] = []
    both = bom.get("both") if isinstance(bom, dict) else None
    if both:
        raw_entries.extend((entry, "") for entry in both)
    else:
        for layer in ("F", "B"):
            for entry in bom.get(layer, []) if isinstance(bom, dict) else []:
                raw_entries.append((entry, layer))

    rows: list[WeldRow] = []
    seen: set[tuple] = set()
    for entry, default_layer in raw_entries:
        if isinstance(entry, dict):
            value = clean(entry.get("value") or entry.get("comment") or "")
            footprint = clean(entry.get("footprint") or entry.get("package") or "")
            refs_raw = entry.get("refs") or entry.get("designators") or []
            extra = entry.get("extra") or entry.get("fields") or []
        elif isinstance(entry, (list, tuple)):
            value = clean(entry[1]) if len(entry) > 1 else ""
            footprint = clean(entry[2]) if len(entry) > 2 else ""
            refs_raw = entry[3] if len(entry) > 3 else []
            extra = entry[4] if len(entry) > 4 else []
        else:
            continue

        top: list[str] = []
        bottom: list[str] = []
        for ref in refs_raw if isinstance(refs_raw, (list, tuple)) else [refs_raw]:
            index = None
            name = ""
            if isinstance(ref, (list, tuple)):
                name = clean(ref[0]) if ref else ""
                if len(ref) > 1 and isinstance(ref[1], int):
                    index = ref[1]
            else:
                name = clean(ref)
            if not REF_RE.fullmatch(name):
                continue
            layer = default_layer
            if index is not None and 0 <= index < len(layers) and layers[index]:
                layer = layers[index]
            layer = _layer(layer, "top")
            (bottom if layer == "bottom" else top).append(name.upper())

        if not top and not bottom:
            continue
        extras = _flatten_extra(extra)
        model = ""
        for item in extras:
            if norm_token(item) not in {
                norm_token(value), norm_token(footprint), ""
            }:
                model = item
                break
        key = (tuple(top), tuple(bottom), value, model, footprint)
        if key in seen:
            continue
        seen.add(key)
        rows.append(
            WeldRow(
                top_refs=top,
                bottom_refs=bottom,
                value=value,
                model=model,
                footprint=footprint,
                separate_layers=True,
            )
        )
    rows.sort(key=lambda row: natural_key(row.refs[0] if row.refs else row.value))
    return rows


def _find_col(headers: list[str], *needles: str) -> int | None:
    for index, header in enumerate(headers):
        low = header.lower()
        if any(needle in low for needle in needles):
            return index
    return None


def _rows_from_table(table: dict) -> list[WeldRow]:
    headers = [clean(item) for item in table.get("headers") or []]
    raw_rows = table.get("rows") or []
    if not raw_rows:
        return []

    top_i = _find_col(headers, "顶层", "top", "front")
    bottom_i = _find_col(headers, "底层", "bottom", "back")
    ref_i = _find_col(headers, "位号", "designator", "reference")
    value_i = _find_col(headers, "参数", "value", "comment", "值")
    model_i = _find_col(headers, "型号", "mpn", "part")
    footprint_i = _find_col(headers, "封装", "footprint", "package")

    if ref_i is not None and ref_i in (top_i, bottom_i):
        ref_i = None
    if top_i is not None and top_i == bottom_i:
        bottom_i = None

    rows: list[WeldRow] = []
    for raw in raw_rows:
        if not isinstance(raw, dict):
            continue
        cells = [clean(cell) for cell in raw.get("cells") or []]
        if not cells:
            continue

        top: list[str] = []
        bottom: list[str] = []
        generic: list[str] = []
        separate = False
        if top_i is not None or bottom_i is not None:
            separate = True
            if top_i is not None and top_i < len(cells):
                top = split_refs(cells[top_i])
            if bottom_i is not None and bottom_i < len(cells):
                bottom = split_refs(cells[bottom_i])
        elif ref_i is not None and ref_i < len(cells):
            generic = split_refs(cells[ref_i])
        else:
            ref_cells = [
                split_refs(cell) for cell in cells if looks_like_refs(cell)
            ]
            ref_cells = [refs for refs in ref_cells if refs]
            if len(ref_cells) >= 2:
                separate = True
                top, bottom = ref_cells[0], ref_cells[1]
            elif ref_cells:
                generic = ref_cells[0]

        if not (top or bottom or generic):
            # 位号被立创 UI 截断成「SW…」时仍保留这一行，靠参数/型号匹配。
            if not raw.get("has_check"):
                continue

        def cell(index: int | None) -> str:
            return cells[index] if index is not None and index < len(cells) else ""

        value = cell(value_i)
        model = cell(model_i)
        footprint = cell(footprint_i)
        if value == "详情":
            value = ""
        if model == "详情":
            model = ""
        if not value and not model and not footprint:
            # 没有表头时，用非位号、非空白的单元格兜底。
            ref_indexes = {
                i for i, text in enumerate(cells) if looks_like_refs(text)
            }
            rest = [
                text for i, text in enumerate(cells)
                if i not in ref_indexes and text and text != "详情"
            ]
            if rest:
                value = rest[0]
            if len(rest) >= 2:
                footprint = rest[-1]

        rows.append(
            WeldRow(
                top_refs=top if separate else generic,
                bottom_refs=bottom,
                value=value,
                model=model,
                footprint=footprint,
                checked=bool(raw.get("checked")),
                has_check=bool(raw.get("has_check", False)),
                separate_layers=separate,
                key=clean(raw.get("key")) or "\u0001".join(cells),
            )
        )
    return rows


def rows_from_scraped(tables: list[dict]) -> list[WeldRow]:
    """从页面表格文本还原；选位号行最多的一张表。"""
    best: list[WeldRow] = []
    for table in tables:
        if not isinstance(table, dict):
            continue
        rows = _rows_from_table(table)
        if len(rows) > len(best):
            best = rows
    best.sort(key=lambda row: natural_key(row.refs[0] if row.refs else row.value))
    return best

