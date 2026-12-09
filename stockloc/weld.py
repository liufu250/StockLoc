"""焊接辅助：从嘉立创焊接 HTML 取 BOM，并把每行匹配到本机库位。

这里只做纯数据逻辑，不依赖 Qt；页面负责读 HTML、显示和联动。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from .bom import natural_key
from .store import Slot, fmt_qty

PKG_RE = re.compile(
    r"(?<!\d)(0201|0402|0603|0805|1206|1210|1812|2010|2512)(?!\d)"
)
# 封装别名：同一封装的不同写法（公制尺寸、二极管/三极管官方名）合并成一个键。
# 以后遇到新写法只往这张表里加，别改判断逻辑。
PKG_ALIASES = {
    # 贴片尺寸：公制 → 英制
    "1005": "0402",
    "1608": "0603",
    "2012": "0805",
    "3216": "1206",
    "3225": "1210",
    "4532": "1812",
    "5025": "2010",
    "6432": "2512",
    # 二极管 / 三极管 / 小外形封装
    "SMA": "SMA",
    "DO214AC": "SMA",
    "SMB": "SMB",
    "DO214AA": "SMB",
    "SMC": "SMC",
    "DO214AB": "SMC",
    "SOD123": "SOD123",
    "SOD323": "SOD323",
    "SOD523": "SOD523",
    "LL34": "LL34",
    "SOT23": "SOT23",
    "SOT233": "SOT23",
    "SOT235": "SOT235",
    "SOT236": "SOT236",
    "SOT223": "SOT223",
    "SOT89": "SOT89",
    "SOT893": "SOT89",
    "SC70": "SC70",
    "SC705": "SC705",
    "SC706": "SC706",
    "MSOP10": "MSOP10",
    "VSSOP10": "MSOP10",
    "SOIC8": "SOIC8",
    "SOIC16": "SOIC16",
}
# 型号末尾的包装/封装代码：只在这些写法上剥，剥完还要留够长度（见 model_cores）。
# 顺序不重要，比较时按长度从长到短试。
MODEL_PKG_SUFFIXES = (
    "NOPB", "ROHS", "PBF", "REEL", "TRAY", "TUBE", "13F", "TRT", "TR",
    "WT", "WS", "DR", "W", "T", "R", "D", "LF",
)
_MODEL_SUFFIX_ORDER = tuple(sorted(MODEL_PKG_SUFFIXES, key=len, reverse=True))
# 品牌/前缀不是型号主体，比较前剥掉
MODEL_BRAND_PREFIXES = ("JLCPCB", "SZLCSC", "LCSC", "JLC")
# 立创编号（C12345）不是型号
LCSC_CODE_RE = re.compile(r"^C\d{4,}$")
# 「C1591,100nF」这种「立创编号+参数」也不是型号
LCSC_PREFIX_RE = re.compile(r"^C\d{4,}\s*,")
# 表格里跟着参数一起截下来的链接文字
_NOISE_SUFFIX_RE = re.compile(r"(详情|查看|更多)+$")
# 介质/容差：不影响匹配，只在说明里提一句
DIELECTRIC_RE = re.compile(r"\b(X5R|X6S|X7R|X7S|X8R|C0G|NP0|Y5V|Z5U)\b", re.IGNORECASE)
TOLERANCE_RE = re.compile(
    r"(?:±|\+/-|\+-)\s*\d+(?:\.\d+)?\s*%|(?<![A-Za-z0-9])\d+(?:\.\d+)?\s*%"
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
RES_FULL_RE = re.compile(r"^(\d+(?:\.\d+)?)([RKM])(\d+)?R?$", re.IGNORECASE)
CAP_FULL_RE = re.compile(r"^(\d+(?:\.\d+)?)([pnum])F?$", re.IGNORECASE)
RES_ANY_RE = re.compile(
    # 末尾的可选 R 让 20mR、1K5R 这类写法也能取到值；必须整串边界干净，
    # 这样 24MHz、4.7uH 不会被当成电阻。
    r"(?<![A-Za-z0-9_])(\d+(?:\.\d+)?)([RKM])(\d+)?R?(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
CAP_ANY_RE = re.compile(
    r"(?<![A-Za-z0-9_])(\d+(?:\.\d+)?)([pnum])F?(?![A-Za-z0-9_])",
    re.IGNORECASE,
)

# 大小写有别：20mR 是毫欧，20M 是兆欧，不能统一 upper。
RES_MULT = {"R": 1.0, "r": 1.0, "K": 1e3, "k": 1e3, "M": 1e6, "m": 1e-3}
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


def plain(text: object) -> str:
    """去掉表格单元格里跟着内容截下来的链接文字（「10kΩ详情」→「10kΩ」）。"""
    return _NOISE_SUFFIX_RE.sub("", clean(text)).strip()


def norm_token(text: object) -> str:
    """比较用的紧凑形式：只留字母数字，统一大写。"""
    return re.sub(r"[^A-Za-z0-9]+", "", str(text or "")).upper()


def digit_key(text: object) -> str:
    """型号里的数字骨架：小数点留成 d，别让 4.7 和 47 混成一个。

    SS14/SS34、LM358/LM393、SS34/SS56、4.7uH/47uH 都靠它挡住。
    """
    parts = re.findall(r"\d+(?:\.\d+)?", str(text or ""))
    return "".join(part.replace(".", "d") for part in parts)


def digits_ok(left: str, right: str) -> bool:
    """两个数字骨架是否算同一颗料：完全相同，或只差一段包装码。"""
    if not left or not right:
        return False
    if left == right:
        return True
    short, long = (left, right) if len(left) <= len(right) else (right, left)
    if len(long) - len(short) > 4:
        return False
    return long.startswith(short) or long.endswith(short)


def pkg_lookup(text: object) -> str:
    """从一段文字里认出标准封装键；认不出来返回空串。

    `SOD-323_L1.8-W1.3`、`SMA(DO-214AC)`、`1608`、`SOT-23-3_L2.9` 都能认出来；
    `4.7uH` 这种不是封装的串认不出来，交给调用方决定要不要宽松处理。
    """
    raw = re.sub(r"[（(][^）)]*[）)]", "", str(text or "")).strip()
    if not raw:
        return ""
    match = PKG_RE.search(raw)
    if match:
        size = match.group(1)
        return PKG_ALIASES.get(size, size)
    key = re.sub(r"[^A-Za-z0-9]+", "", raw).upper()
    if key in PKG_ALIASES:
        return PKG_ALIASES[key]
    # 结构化封装串（SMA_L4.3-W2.6…、SOD-323_L1.8…）只看第一段
    head = re.sub(r"[^A-Za-z0-9]+", "", re.split(r"[_/,\s]+", raw)[0]).upper()
    if head in PKG_ALIASES:
        return PKG_ALIASES[head]
    return ""


def pkg_key(text: object) -> str:
    """封装比较键：优先封装别名（SOD-323/SOD323、0603/1608、SMA/DO-214AC），
    认不出来时退回「去掉分隔符的大写串」，保持原来的宽松行为。"""
    key = pkg_lookup(text)
    if key:
        return key
    raw = re.sub(r"[（(][^）)]*[）)]", "", str(text or "")).strip()
    compact = re.sub(r"[^A-Za-z0-9]+", "", raw).upper()
    if len(compact) < 2 or re.fullmatch(r"\d+", compact):
        return ""
    return compact


def pkg_from_pn(pn: object) -> str:
    """料号里带的封装：只认标准写法，别把 `4.7uH`、`HT7333A-1` 当成封装。"""
    return pkg_lookup(pn)


def _res_value(num: str, unit: str, frac: str | None) -> float:
    mult = RES_MULT.get(unit) or RES_MULT[unit.upper()]
    if frac is None:
        return float(num) * mult
    return float(f"{num}.{frac}") * mult


def parse_passive_text(text: object) -> tuple[str, float] | None:
    """从 BOM 的参数列读电阻/电容值；只接受完整的一个值，避免误读型号。

    认这些写法：`2.7K` `4K7` `4.7K` `10kΩ` `0R` `0.1uF` `100nF` `100N` `22P`，
    以及带后缀的 `1uF/0603/25V`、`3.3nF@1kHz`。容差/介质（X7R、±5%）不参与。
    """
    raw = plain(text).replace("Ω", "R").replace("Ω", "R")
    raw = raw.replace("µ", "u").replace("μ", "u").replace("Ω", "R")
    for token in re.split(r"[\s,，;；/@]+", raw.strip()):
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


def passive_traits(*texts: object) -> list[str]:
    """参数里写了但不参与匹配的信息：介质、容差。只用来在说明里提一句。"""
    blob = " ".join(str(text or "") for text in texts)
    traits: list[str] = []
    match = DIELECTRIC_RE.search(blob)
    if match:
        traits.append("介质 " + match.group(1).upper())
    match = TOLERANCE_RE.search(blob)
    if match:
        traits.append("容差 " + match.group(0).replace(" ", ""))
    return traits


def _prefix_of(pn: str) -> str:
    match = re.match(r"^\s*([A-Za-z]+)\s*[-_]", pn or "")
    return match.group(1).upper() if match else ""


def strip_model_suffixes(core: str) -> list[str]:
    """型号末尾的包装/封装码逐级剥掉，返回中间结果（含最后一层）。

    `1N4148WS`→`1N4148`、`LM358DR`→`LM358`；`SS14`/`SS34` 这种长度不够的不动，
    避免把电流/电压等级剥没了。
    """
    out: list[str] = []
    cur = core
    while True:
        for suffix in _MODEL_SUFFIX_ORDER:
            if cur.endswith(suffix) and len(cur) - len(suffix) >= 5:
                cur = cur[: -len(suffix)]
                out.append(cur)
                break
        else:
            return out


def model_cores(text: object) -> set[str]:
    """型号主体：原样 + 去品牌前缀 + 去包装后缀，所有变体都留着做比较。

    立创编号（C12345）、`JLC-` 这类前缀不算型号主体，直接丢掉。
    """
    text = plain(text)
    if LCSC_PREFIX_RE.match(text):
        return set()
    raw = norm_token(re.sub(r",\s*\d+$", "", text))
    if not raw or LCSC_CODE_RE.fullmatch(raw):
        return set()
    base = raw
    for brand in MODEL_BRAND_PREFIXES:
        if base.startswith(brand) and len(base) > len(brand) + 2:
            base = base[len(brand):]
            break
    variants = {base}
    for prefix in ("IC", "MCU", "MOS", "D", "LED", "SW", "XTAL", "HDR",
                   "CON", "FUSE", "USB"):
        if base.startswith(prefix) and len(base) > len(prefix) + 2:
            variants.add(base[len(prefix):])
    cores = set(variants)
    for item in variants:
        cores.update(strip_model_suffixes(item))
    return {core for core in cores if len(core) >= 3}


def _contained(short: str, long: str) -> bool:
    """短型号是否只是长型号的前半段（末尾多出的必须先是字母，也就是包装码）。

    `1N4148` ⊂ `1N4148WS`、`STM32F103C8` ⊂ `STM32F103C8T6` 成立；
    `AMS1117` ⊄ `AMS1117-5.0`（多出来的是数字，可能是电压），不自动认。
    """
    if len(short) < 5 or short not in long:
        return False
    extra = long.replace(short, "", 1)
    return 0 < len(extra) <= 4 and extra[0].isalpha()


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
    # 立创表格「用量」列（使用:N）；位号被截断时比 len(refs) 可靠
    bom_qty: int | None = None
    # 没匹配上时的候选库位（库位, 相似度, 理由）；只给用户点，不进 slots
    suggestions: list[tuple[Slot, float, str]] = field(default_factory=list)
    # 跨正反面的 BOM 行会被拆成两份（各自一面）来做踢料/扣库存；这时
    # face 记这一份是哪一面，parent_key 记它原来那一行的立创表格 key
    face: str = ""
    parent_key: str = ""

    @property
    def refs(self) -> list[str]:
        return self.top_refs + self.bottom_refs

    @property
    def need(self) -> int:
        return len(self.refs)

    @property
    def usage(self) -> int:
        """这一行实际要焊几颗：优先 BOM「用量」列，没有就用位号数量。"""
        if self.bom_qty is not None and self.bom_qty > 0:
            return int(self.bom_qty)
        return self.need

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


def row_passive(row: WeldRow) -> tuple[str, float] | None:
    """一行 BOM 的阻容值和类型；「0」按封装是 R 开头的当 0Ω。"""
    passive = parse_passive_text(row.value)
    if passive is None and plain(row.value) in {"0", "0R", "0Ω", "0Ω"}:
        if re.match(r"^\s*R", row.footprint, re.IGNORECASE):
            passive = ("R", 0.0)
    if passive is None:
        passive = parse_passive_text(row.model)
    return passive


def row_board_pn(row: WeldRow) -> str:
    """焊接行 → 备料用的料号：阻容写「值-封装」，其它用型号。"""
    value = plain(row.value)
    package = pkg_lookup(row.footprint) or pkg_from_pn(value)
    if value and package:
        return f"{value}-{package}"
    return value or plain(row.model)


def row_to_dict(row: WeldRow) -> dict:
    """焊接行 → BOM 档案行（位号/值/封装，另带分析用的 child/qty）。"""
    return {
        "parent": "",
        "child": row_board_pn(row),
        "qty": float(row.usage),
        "refs": list(row.refs),
        "top": list(row.top_refs),
        "bottom": list(row.bottom_refs),
        "value": plain(row.value),
        "model": plain(row.model),
        "footprint": plain(row.footprint),
        "name": "",
    }


def rows_from_dicts(
    items: list[dict], *, face_by_ref: dict[str, str] | None = None
) -> list[WeldRow]:
    """BOM 档案行 → 焊接行；位号全丢的行直接跳过。

    ``face_by_ref`` 用制版坐标校正档案行的面别；仅当一行里的每个位号都有
    唯一面别时才重分配，避免把不完整的坐标表当成完整 BOM。
    """
    faces = {
        clean(ref).upper(): clean(side).lower()
        for ref, side in (face_by_ref or {}).items()
        if clean(ref) and clean(side).lower() in {"top", "bottom"}
    }
    rows: list[WeldRow] = []
    for item in items:
        top = [clean(ref) for ref in (item.get("top") or []) if clean(ref)]
        bottom = [clean(ref) for ref in (item.get("bottom") or []) if clean(ref)]
        generic: list[str] = []
        if not top and not bottom:
            generic = [clean(ref) for ref in (item.get("refs") or []) if clean(ref)]
            top = list(generic)
        if not top and not bottom:
            continue
        try:
            qty = int(float(item.get("qty") or 0))
        except (TypeError, ValueError):
            qty = 0
        row = WeldRow(
            top_refs=top,
            bottom_refs=bottom,
            value=clean(item.get("value")),
            model=clean(item.get("model")),
            footprint=clean(item.get("footprint")),
            bom_qty=qty if qty > 0 else None,
            face=clean(item.get("face")),
            parent_key=clean(item.get("parent_key")),
        )
        refs_for_face = generic or top + bottom
        if refs_for_face and faces and not row.face:
            sides = [faces.get(ref.upper()) for ref in refs_for_face]
            if all(side in {"top", "bottom"} for side in sides):
                row.top_refs = [ref for ref, side in zip(refs_for_face, sides) if side == "top"]
                row.bottom_refs = [ref for ref, side in zip(refs_for_face, sides) if side == "bottom"]
                row.separate_layers = True
        rows.append(row)
    rows.sort(key=lambda row: natural_key(row.refs[0] if row.refs else row.value))
    return rows


def split_faces(rows: list[WeldRow]) -> list[WeldRow]:
    """把「一行里正反面都有位号」的贴片行拆成两行，一面一行。

    立创 BOM 的一行可能是 C10（顶面）+ C8（底面）这种。以前按整行算：点顶面
    那颗也把底面那颗算进同一组、卡片写「正反面 2 颗」、扣料也按整行扣。拆开
    以后，点亮、已焊标记、扣库存、卡片都各认各的一面。

    不拆的两种情况：单面行（只有一面）；直插件 / 同一位号两面都是它自己
    （那是同一颗元件的两个面，拆开会重复计数）。两个面的 `key` 仍是原来
    那一行的立创表格 key，点原生「已焊接」勾选框还是点同一行。
    """
    out: list[WeldRow] = []
    for row in rows:
        top = [clean(ref) for ref in row.top_refs if clean(ref)]
        bottom = [clean(ref) for ref in row.bottom_refs if clean(ref)]
        if not top or not bottom or is_through_hole(row):
            out.append(row)
            continue
        if {item.upper() for item in top} & {item.upper() for item in bottom}:
            out.append(row)
            continue
        parent = row.key
        total_refs = len(top) + len(bottom)
        shares = [len(top), len(bottom)]
        qty = row.bom_qty
        if qty is None or qty <= 0:
            qty = total_refs
        # 把用量按位号数摊到两面，余数按「小数部分大的先拿」补给，保证两面加起来
        # 还是原来那一行的用量（不然总数会多一颗或少一颗）。
        exact = [qty * share / max(1, total_refs) for share in shares]
        base = [int(value) for value in exact]
        left = int(qty) - sum(base)
        order = sorted(range(2), key=lambda i: exact[i] - base[i], reverse=True)
        for i in order[: max(0, left)]:
            base[i] += 1
        faces = []
        for index, (face, refs) in enumerate(
            ((SIDE_TOP, top), (SIDE_BOTTOM, bottom))
        ):
            faces.append(
                WeldRow(
                    top_refs=refs if face == SIDE_TOP else [],
                    bottom_refs=refs if face == SIDE_BOTTOM else [],
                    value=row.value,
                    model=row.model,
                    footprint=row.footprint,
                    checked=row.checked,
                    has_check=row.has_check,
                    separate_layers=row.separate_layers,
                    key=parent,
                    bom_qty=max(1, base[index]),
                    face=face,
                    parent_key=parent,
                )
            )
        out.extend(faces)
    out.sort(key=lambda row: natural_key(row.refs[0] if row.refs else row.value))
    return out


def row_package(row: WeldRow) -> str:
    """一行的封装组键：0603 / 0603S / R0603 / 1608 都归到 0603。"""
    return (
        pkg_key(row.footprint)
        or pkg_from_pn(row.value)
        or pkg_from_pn(row.model)
    )


def row_value_key(row: WeldRow) -> tuple:
    """同封装里再按「值」分组：100nF 与 0.1uF 算同一个值，挨在一起。"""
    passive = row_passive(row)
    if passive is not None:
        kind, value = passive
        # 12 位有效数字：去掉解析时的浮点尾差，1e-7 与 0.1uF 仍然相等
        return (0, kind, float(f"{value:.12g}"))
    text = plain(row.value) or plain(row.model)
    return (1, text.upper())


def row_type_key(row: WeldRow) -> tuple:
    """「同类型」判定键：同值（阻容按阻值/容值，其它按型号）+ 同封装。"""
    return (row_value_key(row), row_package(row))


def same_type_refs(
    rows: list[WeldRow], row: WeldRow
) -> tuple[list[str], list[str]]:
    """所有和 row 同类型的位号，按顶层 / 底层分开（去重、保持 BOM 顺序）。

    立创 BOM 的一行本来就是一组同值同封装，所以多数时候就是 row 自己的
    位号；同一个值被拆成两行（写法不同、或者一顶一底）时也算同类，合并
    进来才知道「这一面还有哪些同类」。没有值也没有型号的行不参与合并，
    免得把一堆空行算成同一类。
    """
    if not (plain(row.value) or plain(row.model)):
        return list(row.top_refs), list(row.bottom_refs)
    key = row_type_key(row)
    top: list[str] = []
    bottom: list[str] = []
    seen_top: set[str] = set()
    seen_bottom: set[str] = set()
    for item in rows:
        if row_type_key(item) != key:
            continue
        for bucket, seen, refs in (
            (top, seen_top, item.top_refs),
            (bottom, seen_bottom, item.bottom_refs),
        ):
            for ref in refs:
                text = clean(ref)
                if not text or text.upper() in seen:
                    continue
                seen.add(text.upper())
                bucket.append(text)
    return top, bottom


@dataclass
class PartEntry:
    pn: str
    slots: list[Slot]
    kind: str
    value: float | None
    package: str
    cores: set[str]
    digits: str


def _entry(pn: str, slots: list[Slot], package: str) -> PartEntry:
    parsed = passive_from_pn(pn)
    kind, value = parsed if parsed else ("", None)
    return PartEntry(
        pn,
        slots,
        kind,
        value,
        package,
        model_cores(pn),
        digit_key(plain(pn)),
    )


class InventoryIndex:
    """把库存格位按料号聚合，按参数/封装或型号找最可能的库位。"""

    def __init__(self, slots: list[Slot]):
        groups: dict[tuple[str, str], list[Slot]] = {}
        for slot in slots:
            if not slot.pn.strip():
                continue
            package = pkg_key(slot.spec) or pkg_from_pn(slot.pn)
            groups.setdefault((slot.pn, package), []).append(slot)
        self.entries = [
            _entry(pn, items, package)
            for (pn, package), items in groups.items()
        ]
        # 候选排序的结果缓存；索引一次构建只读，按 (参数,型号,封装) 记
        self._suggest_cache: dict[tuple[str, str, str], list[tuple[Slot, float, str]]] = {}

    @classmethod
    def from_store(cls, store) -> "InventoryIndex":
        return cls(store.search(""))

    @staticmethod
    def _row_passive(row: WeldRow) -> tuple[str, float] | None:
        return row_passive(row)

    @staticmethod
    def _same_value(left: float, right: float) -> bool:
        return abs(left - right) <= max(1e-12, abs(right) * 1e-9)

    def match(self, row: WeldRow) -> tuple[list[Slot], str]:
        slots, note = self._match_passive(row)
        if slots:
            return slots, note
        if self._row_passive(row) is not None:
            # 参数是阻容值：封装对不上就是没货，别退到型号匹配乱认
            return [], note
        return self._match_model(row)

    def _match_passive(self, row: WeldRow) -> tuple[list[Slot], str]:
        passive = self._row_passive(row)
        if passive is None:
            return [], ""
        kind, value = passive
        candidates = [
            entry for entry in self.entries
            if entry.kind == kind and entry.value is not None
            and self._same_value(entry.value, value)
        ]
        if not candidates:
            return [], ""
        package = pkg_key(row.footprint)
        if package:
            exact = [entry for entry in candidates if entry.package == package]
            if exact:
                candidates = exact
            else:
                candidates = [entry for entry in candidates if not entry.package]
        if not candidates:
            return [], ""
        packages = {entry.package for entry in candidates if entry.package}
        notes = ["同值多封装"] if len(packages) > 1 else []
        traits = passive_traits(row.value, row.model)
        if traits:
            notes.append("、".join(traits) + "（未参与匹配）")
        return [slot for entry in candidates for slot in entry.slots], "；".join(notes)

    def _match_model(self, row: WeldRow) -> tuple[list[Slot], str]:
        variants: list[tuple[str, set[str], str]] = []
        for text in (row.model, row.value):
            origin = norm_token(plain(text))
            if len(origin) < 3 or origin in SKIP_MODELS:
                continue
            cores = model_cores(text)
            if cores:
                variants.append((origin, cores, digit_key(plain(text))))
        if not variants:
            return [], ""
        package = pkg_key(row.footprint)
        best_score = 0
        best: list[PartEntry] = []
        reason = ""
        for entry in self.entries:
            if entry.kind:
                # 阻容走值匹配；万一参数没读出来，也别把电阻当芯片认
                continue
            if not any(digits_ok(entry.digits, digits) for _o, _c, digits in variants):
                # 数字骨架对不上（SS14/SS34、LM358/LM393、1A/3A…）一律不认
                continue
            if package and entry.package and entry.package != package:
                # 封装不同：只作为候选给用户确认，不自动匹配
                continue
            score = 0
            why = ""
            for origin, cores, _digits in variants:
                # 原样的主体先试，命中时不写「型号归一」，note 更干净
                for core in sorted(cores, key=lambda item: (item != origin, len(item))):
                    if core in entry.cores:
                        if score < 100:
                            score = 100
                            why = "" if core == origin else f"型号归一 {origin}→{core}"
                        continue
                    if score >= 100:
                        continue
                    for other in entry.cores:
                        if _contained(core, other) or _contained(other, core):
                            if score < 70:
                                score = 70
                                why = f"型号相近 {core}/{other}"
            if not score:
                continue
            if score > best_score:
                best_score, best, reason = score, [entry], why
            elif score == best_score:
                best.append(entry)
        if best_score < 70:
            return [], ""
        base = "同型号多料号" if len(best) > 1 else ""
        note = "；".join(item for item in (base, reason) if item)
        return [slot for entry in best for slot in entry.slots], note

    def suggest(
        self, row: WeldRow, limit: int | None = None
    ) -> list[tuple[Slot, float, str]]:
        """没匹配上的行：在库存里找最像的库位，只给用户点，不自动用。

        阻容按「同值」找（封装不同会写明）；芯片按型号相似度找，
        但数字骨架不一致的一律不出现，免得把 SS14 推成 SS34。
        默认不设上限：悬停浮层要把备选全部列出来做对比（limit 传数字才截断）。
        """
        key = (plain(row.value), plain(row.model), plain(row.footprint))
        cached = self._suggest_cache.get(key)
        if cached is not None:
            return cached if limit is None else cached[:limit]
        if self._row_passive(row) is not None:
            found = self._suggest_passive(row)
        else:
            found = self._suggest_model(row)
        self._suggest_cache[key] = found
        return found if limit is None else found[:limit]

    def _suggest_passive(self, row: WeldRow) -> list[tuple[Slot, float, str]]:
        passive = self._row_passive(row)
        if passive is None:
            return []
        kind, value = passive
        package = pkg_key(row.footprint)
        out: list[tuple[Slot, float, str]] = []
        seen: set[str] = set()
        for entry in self.entries:
            if entry.kind != kind or entry.value is None:
                continue
            if not self._same_value(entry.value, value):
                continue
            if entry.pn in seen:
                continue
            if package and entry.package and entry.package == package:
                # 封装也对得上，正常匹配就该命中，不该走到这里
                continue
            if package and entry.package:
                why = f"同值但封装不同（BOM {row.footprint} / 库存 {entry.package}）"
                score = 0.60
            else:
                why = "同值，库存没登记封装"
                score = 0.70
            seen.add(entry.pn)
            out.append((entry.slots[0], score, why))
        out.sort(key=lambda item: -item[1])
        return out

    def _suggest_model(self, row: WeldRow) -> list[tuple[Slot, float, str]]:
        variants: list[tuple[str, set[str], str]] = []
        for text in (row.model, row.value):
            origin = norm_token(plain(text))
            cores = {core for core in model_cores(text) if len(core) >= 4}
            if not cores or origin in SKIP_MODELS:
                continue
            variants.append((origin, cores, digit_key(plain(text))))
        if not variants:
            return []
        package = pkg_key(row.footprint)
        ranked: dict[str, tuple[Slot, float, float, str]] = {}
        for entry in self.entries:
            if entry.kind or not entry.cores:
                continue
            if not any(digits_ok(entry.digits, digits) for _o, _c, digits in variants):
                continue
            score = 0.0
            for _origin, cores, _digits in variants:
                for core in cores:
                    for other in entry.cores:
                        if len(other) < 4:
                            continue
                        score = max(score, SequenceMatcher(None, core, other).ratio())
            if score < 0.80:
                continue
            if package and entry.package:
                pkg_ok = entry.package == package
                why = (
                    f"型号相似 {score:.2f}，封装一致"
                    if pkg_ok
                    else f"型号相似 {score:.2f}，封装不同（BOM {row.footprint} / 库存 {entry.package}）"
                )
                rank = score + (0.03 if pkg_ok else -0.03)
            else:
                why = f"型号相似 {score:.2f}，封装未登记"
                rank = score
            old = ranked.get(entry.pn)
            if old is None or rank > old[1]:
                ranked[entry.pn] = (entry.slots[0], rank, score, why)
        ordered = sorted(ranked.values(), key=lambda item: (-item[1], -item[2]))
        return [(slot, round(score, 2), why) for slot, _rank, score, why in ordered]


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
    qty_i = _find_col(headers, "用量", "qty", "quantity")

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

        bom_qty = None
        if qty_i is not None and qty_i < len(cells):
            match = re.search(r"\d+", cells[qty_i])
            if match:
                bom_qty = int(match.group())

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
                bom_qty=bom_qty,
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


# ---------------- 电脑端：推荐顺序 / 卡片文案 / 搜索 ----------------
# 与手机端 weld_order.dart、weld_search.dart 同一套语义；页面只负责画。

VOLTAGE_RE = re.compile(
    r"(?<![A-Za-z0-9])(\d+(?:\.\d+)?)\s*V(?![A-Za-z])", re.IGNORECASE
)

_SIZE_ORDER = ("0201", "0402", "0603", "0805", "1206", "1210", "1812", "2010", "2512")
_METRIC_TO_IMPERIAL = {
    "1005": "0402",
    "1608": "0603",
    "2012": "0805",
    "3216": "1206",
    "3225": "1210",
    "4532": "1812",
    "5025": "2010",
    "6432": "2512",
}
# 最后焊：BGA / 屏蔽罩 / 大连接器 / 模组
_RANK_13 = (
    "BGA", "WLCSP", "CSP", "LGA", "SHIELD", "屏蔽", "MODULE", "WIRELM",
    "PWRM", "WROOM", "模组", "TFT", "LCD", "OLED", "HDMI", "RJ45", "SIM",
    "USBC", "TYPEC", "DCJACK", "SDCARD",
)
# 插件 / 通孔 / 端子。注意：不能写裸 "SW"/"FPC"/"CAPSMD"，它们常出现在贴片封装名里
# （SW-SMD_4P / FPC-SMD_6P / CAP-SMD_BD6.3），会把贴片误判成直插。
_RANK_12 = (
    "DIP", "SIP", "TO220", "TO247", "TO92", "CONNTH", "CONN", "HDR", "HEADER",
    "PWRMTH", "CAPTH", "RESTH", "TERMINAL", "SCREW", "端子", "排针", "直插",
    "THT", "RELAY", "BUZZER", "SWTH", "DIPSW", "FPCTH", "BAT",
)
_RANK_11 = ("LQFP", "TQFP", "PQFP", "MQFP", "QFP", "TO252", "TO263", "DPAK", "D2PAK")
_RANK_10 = (
    "MSOP", "TSSOP", "VSSOP", "ESSOP", "HSOP", "QSOP", "LFCSP",
    "SOT89", "SOT223", "SOT227",
)
_RANK_9 = (
    "SOT23", "SOT323", "SOT523", "SOT363", "SOT416", "SOT563", "SOD123",
    "SOD323", "SOD523", "SOD923", "SMA", "SMB", "SMC", "DO214", "LL34",
    "MELF", "SC70", "SC88", "SC75", "MINIMELF",
)
# 判贴片 / 直插只看「能不能上回流焊台」：能回流的封装族一律算贴片，
# 明确的通孔/直插封装才算直插，认不出的交给直插关键词兜底。
_REFLOW_FAMILIES = (
    "SMD", "SMT", "SMTD", "SMDT",
    "SOT", "SOD", "SC70", "SC88", "SC75", "MELF", "LL34",
    "SMA", "SMB", "SMC", "DO214",
    "SOIC", "SOP", "SSOP", "MSOP", "TSSOP", "VSSOP", "ESSOP", "HSOP", "QSOP",
    "LFCSP", "QFN", "DFN", "VQFN", "WQFN", "TDFN",
    "QFP", "LQFP", "TQFP", "PQFP", "MQFP",
    "BGA", "WLCSP", "CSP", "LGA",
    "TO252", "TO263", "DPAK", "D2PAK",
)
_REFLOW_TEXT = ("贴片", "表面贴装", "表面安装", "片式")
_SMD_SEGMENTS = {"SMD", "SMT", "SMTD", "SMDT"}
_TH_SEGMENTS = {"TH", "THT", "PTH"}
_TH_HINTS_TEXT = ("直插", "插件", "通孔")


def _footprint_segments(raw: str) -> set[str]:
    """按 - _ / 空格 切段并大写；`SMD_4P` → {"SMD", "4P"}。"""
    return {
        segment
        for segment in re.split(r"[^A-Za-z0-9]+", raw.upper())
        if segment
    }


def _reflow_capable(raw: str) -> bool | None:
    """能不能上回流焊台：True 能 / False 不能 / None 认不出。"""
    upper = raw.upper()
    if _footprint_segments(raw) & _SMD_SEGMENTS:
        return True
    if any(hint in upper for hint in _REFLOW_TEXT):
        return True
    if _has_any(_compact(raw), _REFLOW_FAMILIES):
        return True
    if _footprint_segments(raw) & _TH_SEGMENTS:
        return False
    if any(hint in upper for hint in _TH_HINTS_TEXT):
        return False
    return None


def _compact(text: object) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "", str(text or "")).upper()


def _pin_count(compact: str) -> int | None:
    found = re.findall(r"\d{1,3}", compact)
    if not found:
        return None
    try:
        return int(found[-1])
    except ValueError:
        return None


def _has_any(text: str, needles: tuple[str, ...]) -> bool:
    return any(needle in text for needle in needles)


def package_rank(footprint: object) -> int:
    """封装 → 推荐焊接顺序（0 最小，13 最后焊）。认不出当大 IC。"""
    raw = re.sub(r"[（(][^）)]*[）)]", " ", str(footprint or "")).strip()
    if not raw:
        return 11
    full = _compact(raw)
    match = PKG_RE.search(raw)
    if match:
        code = _METRIC_TO_IMPERIAL.get(match.group(1), match.group(1))
        if code in _SIZE_ORDER:
            return _SIZE_ORDER.index(code)
    # 结构化封装串只看第一段
    head = re.sub(r"[^A-Za-z0-9]+", "", re.split(r"[_/,\s]+", raw)[0]).upper()
    head = _METRIC_TO_IMPERIAL.get(head, head)
    if head in _SIZE_ORDER:
        return _SIZE_ORDER.index(head)
    # 最后焊的模组优先：WIRELM-SMD / USB-C_SMD 这类虽然是贴片，仍排在最后
    if _has_any(full, _RANK_13):
        return 13
    # 能上回流焊台的封装族一律按贴片；明确通孔/直插的才排 12
    reflow = _reflow_capable(raw)
    if reflow is False:
        return 12
    if reflow is None and _has_any(full, _RANK_12):
        return 12
    if _has_any(full, _RANK_11):
        return 11
    if _has_any(full, _RANK_10):
        return 10
    if _has_any(full, ("SOIC", "SOP", "SSOP")):
        pins = _pin_count(full)
        return 11 if pins is not None and pins >= 14 else 10
    if _has_any(full, ("QFN", "DFN", "VQFN", "WQFN", "TDFN")):
        pins = _pin_count(full)
        return 11 if pins is not None and pins > 32 else 10
    if _has_any(full, _RANK_9):
        return 9
    return 11


def is_through_hole(row: WeldRow) -> bool:
    """这一行能不能上回流焊台：不能回流的（真直插/通孔）返回 True。

    直插必须排在所有贴片之后焊；推荐卡遇到第一行直插时先让用户确认贴片已焊完。
    """
    reflow = _reflow_capable(
        re.sub(r"[（(][^）)]*[）)]", " ", str(row.footprint or "")).strip()
    )
    if reflow is not None:
        return not reflow
    return package_rank(row.footprint) == 12


SIDE_TOP = "top"
SIDE_BOTTOM = "bottom"
SIDE_BOTH = "both"
PHASE_FIRST = 0
PHASE_SECOND = 1
PHASE_THROUGH = 2


def row_side(row: WeldRow) -> str:
    """这一行的位号在哪一面：top / bottom / both / 空（没有位号）。"""
    top = bool(row.top_refs)
    bottom = bool(row.bottom_refs)
    if top and bottom:
        return SIDE_BOTH
    if bottom:
        return SIDE_BOTTOM
    if top:
        return SIDE_TOP
    return ""


def side_label(row: WeldRow) -> str:
    """卡片上显示的贴装面：正面 / 反面 / 正反面 / 直插。"""
    if is_through_hole(row):
        return "直插"
    return {
        SIDE_TOP: "正面",
        SIDE_BOTTOM: "反面",
        SIDE_BOTH: "正反面",
    }.get(row_side(row), "")


def row_phase(row: WeldRow, first_side: str = SIDE_TOP) -> int:
    """推荐阶段：0 先贴的面 / 1 另一面 / 2 直插。

    正反两面都有位号的行放在第二面做（第一面做完再翻板）。
    """
    if is_through_hole(row):
        return PHASE_THROUGH
    side = row_side(row)
    if side == SIDE_BOTH:
        return PHASE_SECOND
    first = SIDE_BOTTOM if first_side == SIDE_BOTTOM else SIDE_TOP
    if not side or side == first:
        return PHASE_FIRST
    return PHASE_SECOND


def recommend_sorted(rows, first_side: str = SIDE_TOP) -> list[WeldRow]:
    """推荐焊接顺序：先贴一面，再贴另一面，最后焊直插。

    - 第一段：先贴的那一面（正面/反面由用户选），阻容小件按「整组用量」从多到少，
      其余按封装档位；组内同值相邻，值组也按用量从多到少；
    - 第二段：另一面的贴片，规则同上；
    - 第三段：不能回流的直插/通孔件，保持原来的工艺顺序。
    """
    items = list(rows)
    families = {id(row): row_package(row) for row in items}
    values = {id(row): row_value_key(row) for row in items}
    totals: dict[str, int] = {}
    value_totals: dict[tuple[str, tuple], int] = {}
    for row in items:
        family = families[id(row)]
        value_key = values[id(row)]
        if family in _SIZE_ORDER:
            totals[family] = totals.get(family, 0) + row.usage
        group = (family, value_key)
        value_totals[group] = value_totals.get(group, 0) + row.usage

    def key(row: WeldRow):
        family = families[id(row)]
        value_key = values[id(row)]
        ref = row.refs[0] if row.refs else row.value
        value_total = -value_totals.get((family, value_key), 0)
        # 先按「先贴面 / 另一面 / 直插」分三段。
        phase = row_phase(row, first_side)
        if family in _SIZE_ORDER:
            return (
                phase,
                0,
                -totals.get(family, 0),
                _SIZE_ORDER.index(family),
                family,
                value_total,
                value_key,
                -row.usage,
                natural_key(ref),
            )
        return (
            phase,
            1,
            package_rank(row.footprint),
            family,
            value_total,
            value_key,
            -row.usage,
            natural_key(ref),
        )

    return sorted(items, key=key)


def tolerance_text(*texts: object) -> str:
    blob = " ".join(str(text or "") for text in texts)
    match = TOLERANCE_RE.search(blob)
    return match.group(0).replace(" ", "") if match else ""


def voltage_text(*texts: object) -> str:
    for text in texts:
        match = VOLTAGE_RE.search(str(text or ""))
        if match:
            return match.group(1) + "V"
    return ""


def value_column(row: WeldRow) -> str:
    """卡片/表头第二列：电容容值、电阻阻值、电感感值，其它型号。"""
    parsed = parse_passive_text(row.value) or parse_passive_text(row.model)
    if parsed:
        return {"C": "容值", "R": "阻值", "L": "感值"}.get(parsed[0], "型号")
    prefix = re.sub(r"\d.*$", "", (row.refs[0] if row.refs else "")).upper()
    return {"C": "容值", "R": "阻值", "L": "感值"}.get(prefix, "型号")


def spec_line(row: WeldRow) -> str:
    """卡片次行：封装 · 精度 · 耐压 · 型号（没有的项不占位）。"""
    parts: list[str] = []
    if row.footprint.strip():
        parts.append(row.footprint.strip())
    tolerance = tolerance_text(row.value, row.model)
    if tolerance:
        parts.append(tolerance)
    voltage = voltage_text(row.value, row.model)
    if voltage:
        parts.append(voltage)
    model = row.model.strip()
    if model and model != row.value.strip() and model not in row.value:
        parts.append(model)
    return " · ".join(parts)


def refs_summary(row: WeldRow, keep: int = 8) -> str:
    refs = row.refs
    if not refs:
        return "（无位号）"
    if len(refs) <= keep:
        return " ".join(refs)
    return " ".join(refs[:keep]) + f" … 等 {len(refs)} 个"


def search_hit(row: WeldRow, query: str) -> list[str]:
    """搜索命中原因；空列表 = 不命中。空查询不调用（页面直接全收）。"""
    text = query.strip()
    if not text:
        return []
    upper = text.upper()
    compact = _compact(upper)
    reasons: list[str] = []
    for ref in row.refs:
        if upper in ref.upper():
            reasons.append(f"位号 {ref}")
            break
    if row.model and upper in row.model.upper():
        reasons.append(f"型号 {row.model.strip()}")
    if compact and compact in _compact(row.footprint):
        reasons.append(f"封装 {row.footprint.strip()}")
    blob = (row.value + " " + row.model).strip()
    if blob:
        parsed = parse_passive_text(text) or passive_from_pn(text)
        ours = parse_passive_text(row.value) or passive_from_pn(row.model or row.value)
        if parsed and ours and parsed[0] == ours[0]:
            if abs(parsed[1] - ours[1]) <= max(abs(ours[1]) * 5e-4, 1e-15):
                reasons.append(f"值 {row.value.strip() or row.model.strip()}")
        elif upper in blob.upper():
            reasons.append(f"值 {row.value.strip() or row.model.strip()}")
    return reasons

