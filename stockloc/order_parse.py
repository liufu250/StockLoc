"""离线解析采购订单文本：不调 AI，用本地规则把每一行拆成元件。

入库页的「离线解析」按钮走这里：立创 / 淘宝订单贴进来，按行认出料号、名称、封装、
数量、耐压、介质、精度、立创编号、购买链接；同一颗料在订单里出现多次（值 + 封装 +
耐压 + 精度都一样）就合并成一行、数量相加。

纯逻辑，不依赖 Qt，方便单测。
"""

from __future__ import annotations

import re

from .bom import default_part_name, package_of, value_key
from .categories import canonical_minor, split_category
from .importer import looks_like_header

# 订单开头那几行标题：以这些词开头就整行跳过（「淘宝订单 7788990011」不是料）。
_TITLE_PREFIXES = (
    "立创商城订单",
    "立创订单",
    "淘宝订单",
    "天猫订单",
    "1688订单",
    "订单编号",
    "订单号",
    "订单时间",
    "下单时间",
    "订单详情",
)

# 订单里的「行尾废话」：出现这些词就整行跳过（金额、地址之类）。
_NOISE_WORDS = (
    "订单号",
    "订单编号",
    "订单时间",
    "下单时间",
    "合计",
    "小计",
    "运费",
    "优惠",
    "应付",
    "实付",
    "支付",
    "金额",
    "地址",
    "收货人",
    "收件人",
    "联系电话",
    "手机号",
    "物流",
    "快递",
    "发票",
    "税号",
    "客服",
    "售后",
    "温馨提示",
)

URL_RE = re.compile(r"(?:https?://|www\.)[^\s，。；;、）)]+", re.IGNORECASE)
# 订单里也常有省了 scheme 的地址：item.taobao.com/item.htm?id=...
BARE_URL_RE = re.compile(
    r"\b(?:[a-z0-9-]+\.)*(?:taobao|tmall|1688|lcsc|szlcsc)\.[a-z.]+/[^\s，。；;、）)]*",
    re.IGNORECASE,
)
_TB_HOST_RE = re.compile(r"\b(?:[a-z0-9-]+\.)*(?:taobao|tmall|1688|lcsc|szlcsc)\.com\b", re.I)
LCSC_RE = re.compile(r"(?<![A-Za-z0-9])C(\d{4,8})(?![A-Za-z0-9])")
QTY_UNIT_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(?:只|个|件|片|颗|套|卷|米|pcs|pc)", re.IGNORECASE
)
QTY_TIMES_RE = re.compile(r"[×xX*]\s*(\d+(?:\.\d+)?)\b")
QTY_LABEL_RE = re.compile(r"(?:数量|QTY|Qty|qty)\s*[:：]?\s*(\d+(?:\.\d+)?)")
DIELECTRIC_RE = re.compile(
    r"(?<![A-Za-z0-9])(X7R|X7S|X5R|X6S|C0G|NP0|NPO|Y5V|Z5U)(?![A-Za-z0-9])", re.IGNORECASE
)
TOLERANCE_RE = re.compile(r"(?:±|\+/-|\+-)\s*(\d+(?:\.\d+)?)\s*%")
TOLERANCE_PLAIN_RE = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*%")
VOLTAGE_RE = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*(k?V)(?![A-Za-z])", re.IGNORECASE)
CURRENT_RE = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*(m?A)(?![A-Za-z])", re.IGNORECASE)
FREQ_RE = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*([kmg]?Hz)(?![A-Za-z])", re.IGNORECASE)
_PURE_NUMBER_RE = re.compile(r"^\d+(?:\.\d+)?$")

# 封装写法：从长到短排，先认 SOT-23-6 这种带后缀的。
_PACKAGE_RES = (
    re.compile(r"(?<![A-Za-z0-9])(?:SOT|SOD)-?\d{2,4}(?:-\d)?(?![A-Za-z0-9])", re.I),
    re.compile(r"(?<![A-Za-z0-9])(?:SOP|SOIC|SSOP|TSSOP|MSOP|ESOP|HSOP|QFN|DFN|VQFN|WQFN|LQFP|TQFP|QFP|BGA|LGA|PLCC|DIP|DIL)-?\d{1,3}(?![A-Za-z0-9])", re.I),
    re.compile(r"(?<![A-Za-z0-9])(?:DO|TO)-(?:214[A-C]?|41|201|220|247|252|263|92|126|277)(?![A-Za-z0-9])", re.I),
    re.compile(r"(?<![A-Za-z0-9])(?:SMA|SMB|SMC|SMD|DIP)(?![A-Za-z0-9])", re.I),
    re.compile(r"(?<![A-Za-z0-9])(?:01005|0201|0402|0603|0805|1206|1210|1812|2010|2512)(?![0-9])"),
    re.compile(r"(?<![A-Za-z0-9])(?:USB-?C|TYPE-?C|MICRO-?USB|MINI-?USB|XH\d\.\d+-\d+P?)(?![A-Za-z0-9])", re.I),
)

# 整个词就是一个封装（R0402 / C0603 / SOT-23-6），比在整行里乱搜可靠。
_PACKAGE_TOKEN_RE = re.compile(
    r"(?:[A-Za-z]{1,2})?(?:01005|0201|0402|0603|0805|1206|1210|1812|2010|2512)",
    re.IGNORECASE,
)

# 名称里出现这些中文词，就当它已经说了「这颗是啥」。
_NAME_HINTS = (
    "电阻",
    "电容",
    "电感",
    "磁珠",
    "二极管",
    "三极管",
    "MOS",
    "场效应",
    "稳压",
    "LDO",
    "单片机",
    "芯片",
    "晶振",
    "连接器",
    "插座",
    "端子",
    "排针",
    "排母",
    "开关",
    "按键",
    "光耦",
    "继电器",
    "保险丝",
    "蜂鸣器",
    "LED",
    "灯",
    "运放",
    "比较器",
    "ADC",
    "DAC",
    "存储器",
    "Flash",
    "EEPROM",
    "模块",
    "天线",
    "传感器",
    "变压器",
    "数码管",
    "屏",
    "电池",
    "风扇",
    "散热",
    "螺丝",
    "杜邦线",
)

# 名称后面常见的修饰词，合并时用来判断哪边名称更「完整」。
_FILLER_RE = re.compile(
    r"(贴片|直插|插件|功率|高压|进口|原装|现货|低阻|高压|耐压|全新|正品|无卤)", re.IGNORECASE
)


def _clean_token(text: str) -> str:
    """去掉首尾的空格和常见分隔符。"""
    return (text or "").strip(" \t,，;；:：|/、()（）[]【】")


def _match_first(text: str, regex: re.Pattern) -> re.Match | None:
    return regex.search(text)


def _take(text: str, match: re.Match | None) -> tuple[str, str]:
    """取出匹配到的内容并把它从行里删掉，返回（剩下的行, 取到的原文）。"""
    if match is None:
        return text, ""
    return text[: match.start()] + " " + text[match.end() :], match.group(0)


def _norm_voltage(text: str) -> str:
    """3.3v / 3.3 V / 3300mV 统一成大写带单位的写法。"""
    value = (text or "").strip().replace(" ", "")
    match = re.match(r"(\d+(?:\.\d+)?)(k?V)", value, re.IGNORECASE)
    if not match:
        return value.upper()
    return f"{match.group(1)}{match.group(2).upper()}"


def _norm_tolerance(text: str) -> str:
    """±10% / +-10% / 10% 统一成「±10%」。"""
    match = re.search(r"(\d+(?:\.\d+)?)", text or "")
    return f"±{match.group(1)}%" if match else (text or "").strip()


def _norm_dielectric(text: str) -> str:
    value = (text or "").strip().upper()
    return "C0G" if value in ("NP0", "NPO") else value


def _guess_name(pn: str, spelled: str) -> str:
    """优先用订单里写的中文名（归到标准小类），没有就按料号推断。"""
    text = canonical_minor(_clean_token(spelled))
    if text:
        return text
    guessed = default_part_name(pn)
    return canonical_minor(guessed) or guessed


def _looks_spelled_name(token: str) -> bool:
    upper = token.upper()
    return any(hint.upper() in upper for hint in _NAME_HINTS)


# C0402 / C0603 这种是封装列，不是立创编号。
_FOOTPRINT_CODES = {
    "01005",
    "0201",
    "0402",
    "0603",
    "0805",
    "1206",
    "1210",
    "1812",
    "2010",
    "2512",
}


def _pick_lcsc(text: str) -> re.Match | None:
    """挑立创编号：C0402 / C0603 这种是封装写法，不算货号；多个时取最后一个。"""
    matches = [m for m in LCSC_RE.finditer(text) if m.group(1) not in _FOOTPRINT_CODES]
    return matches[-1] if matches else None


def _split_tokens(text: str) -> list[str]:
    return [token for token in re.split(r"[\s\t,，;；|、:：]+", text) if token.strip()]


def _take_package(text: str) -> tuple[str, str]:
    """摘封装：先找单独成词的（R0402 / SOT-23-6_L2.9-W1.6-P0.95-LS2.8-BL），
    找不到再退回整行搜索。返回（封装, 剩下的行）。"""
    for token in _split_tokens(text):
        clean = _clean_token(token)
        if not clean:
            continue
        if _PACKAGE_TOKEN_RE.fullmatch(clean):
            return package_of(clean), _drop_token(text, token)
        for pattern in _PACKAGE_RES:
            match = pattern.match(clean)
            if not match:
                continue
            rest = clean[match.end() :]
            # 「SOT-23-6_L2.9-W1.6-…」后面跟的是焊盘尺寸，整词一起丢掉
            if not rest or re.fullmatch(r"[_\-][A-Za-z0-9.\-]+", rest):
                return package_of(match.group(0)), _drop_token(text, token)
    for pattern in _PACKAGE_RES:
        match = pattern.search(text)
        if match:
            package = package_of(_clean_token(match.group(0)))
            return package, _take(text, match)[0]
    return "", text


def _drop_token(text: str, token: str) -> str:
    """把某个整词从行里删掉（只删一处）。"""
    index = text.find(token)
    return text if index < 0 else text[:index] + " " + text[index + len(token) :]


def _parse_line(line: str) -> tuple[list[str] | None, str]:
    """解析一行；认出来返回（10 个字段），认不出返回 (None, 原因)。"""
    text = line.strip()
    if not text:
        return None, ""
    lower = text.lower()
    # 「立创订单：C25804 1.2Ω 1206 100只」带数量，是料行，不能当标题扔掉
    if text.startswith(_TITLE_PREFIXES) and not QTY_UNIT_RE.search(text):
        return None, "订单标题"
    if any(word.lower() in lower for word in _NOISE_WORDS):
        return None, "订单信息行"
    if looks_like_header(_split_tokens(text)):
        return None, "表头"

    link = ""
    voltage = ""
    current = ""
    freq = ""
    dielectric = ""
    tolerance = ""
    lcsc = ""
    package = ""
    qty = 0.0
    spelled = ""
    leftovers: list[str] = []

    # 1) 链接和立创编号先摘掉，免得里面的数字被当成数量。
    match = URL_RE.search(text) or BARE_URL_RE.search(text) or _TB_HOST_RE.search(text)
    if match:
        text, link = _take(text, match)

    match = _pick_lcsc(text)
    if match:
        text, _raw = _take(text, match)
        lcsc = f"C{match.group(1)}"

    # 2) 介质、精度、耐压、电流、频率：都是「数字 + 单位」的短字段。
    match = DIELECTRIC_RE.search(text)
    if match:
        text, raw = _take(text, match)
        dielectric = _norm_dielectric(raw)

    match = TOLERANCE_RE.search(text)
    if match:
        text, raw = _take(text, match)
        tolerance = _norm_tolerance(raw)

    match = VOLTAGE_RE.search(text)
    if match:
        # 立创订单里「1kV」这种也算耐压
        text, raw = _take(text, match)
        voltage = _norm_voltage(raw)

    match = CURRENT_RE.search(text)
    if match:
        text, raw = _take(text, match)
        current = raw.replace(" ", "").upper()

    match = FREQ_RE.search(text)
    if match:
        text, raw = _take(text, match)
        freq = raw.replace(" ", "").upper()

    # 3) 封装：先看有没有单独成词的封装，再退回去在整行里找。
    package, text = _take_package(text)

    # 4) 数量：优先「100只」，其次 ×100 / 数量：100，最后一行里单独的数字。
    match = QTY_UNIT_RE.search(text)
    if match:
        text, _raw = _take(text, match)
        qty = float(match.group(1))
    else:
        match = QTY_TIMES_RE.search(text) or QTY_LABEL_RE.search(text)
        if match:
            text, _raw = _take(text, match)
            qty = float(match.group(1))

    if not tolerance:
        match = TOLERANCE_PLAIN_RE.search(text)
        if match:
            text, raw = _take(text, match)
            tolerance = _norm_tolerance(raw)

    # 5) 剩下的词里挑料号和名称。
    tokens = [tok for tok in _split_tokens(text) if _clean_token(tok)]
    for token in tokens:
        token = _clean_token(token)
        if not token:
            continue
        if _PURE_NUMBER_RE.match(token):
            if not qty:
                qty = float(token)
                continue
            leftovers.append(token)
            continue
        if _looks_spelled_name(token) and not spelled:
            spelled = token
            continue
        leftovers.append(token)

    pn = _pick_pn(leftovers)
    if not pn:
        if spelled:
            pn = spelled
            spelled = ""
        elif lcsc:
            pn = lcsc
        else:
            return None, "没认出料号"

    name = _guess_name(pn, spelled)
    if not qty:
        return None, "没看出数量"
    note_parts = [part for part in (current, freq) if part]
    note = " ".join(note_parts)
    return (
        [
            pn,
            name,
            package,
            int(qty) if float(qty).is_integer() else qty,
            voltage,
            dielectric,
            tolerance,
            lcsc,
            link,
            note,
        ],
        "",
    )


def _looks_like_pn(token: str) -> bool:
    """像料号：字母数字混排，或者带 - / _ 的型号。"""
    if not token or len(token) < 3:
        return False
    if value_key(token):
        return True
    has_digit = any(ch.isdigit() for ch in token)
    has_alpha = any(ch.isalpha() for ch in token)
    if has_digit and has_alpha:
        return True
    return bool(re.search(r"[A-Za-z]{2,}[-_]\w+", token))


# 立创 BOM 导出的「L2.9-W1.6-P0.95-LS2.8-BL」是焊盘尺寸，不是料号。
_DIMENSION_RE = re.compile(r"^[A-Za-z]{1,3}\d+(?:\.\d+)?(?:-[A-Za-z]{1,3}\d+(?:\.\d+)?)+$")


def _pn_score(token: str) -> int:
    """给候选料号打分：越像型号分越高，尺寸串、价格串压到负数。"""
    if not token or len(token) < 2:
        return -9
    if _DIMENSION_RE.match(token):
        return -5
    score = 0
    if value_key(token):
        score += 4  # 10K / 100nF 这种阻容值
    if re.match(r"^[A-Za-z]{1,4}\d", token):
        score += 3  # SY8301ABC / HT7533 / FRC0402F1001TS
    elif re.match(r"^\d+[A-Za-z]", token):
        score += 2  # SS34 / 1N4148
    if re.search(r"\d", token) and re.search(r"[A-Za-z]", token):
        score += 1
    if token.upper().count("-") >= 3:
        score -= 2
    if len(token) > 24:
        score -= 1
    return score


def _pick_pn(tokens: list[str]) -> str:
    """从剩下的词里挑最像料号的那个；都不像就返回空。"""
    best, best_score = "", 0
    for token in tokens:
        if not _looks_like_pn(token) and not value_key(token):
            continue
        score = _pn_score(token)
        if score > best_score:
            best, best_score = token, score
    if best:
        return best
    for token in tokens:
        if _DIMENSION_RE.match(token) or not _looks_like_pn(token):
            continue
        return token
    # 实在没有像料号的，就拿第一个不是中文的短词（「LED」「NC」这种），
    # 中文词更可能是说明文字，留给「没认出料号」。
    for token in tokens:
        if token.isascii() and 2 <= len(token) <= 24:
            return token
    return ""


def _merge_key(row: list) -> tuple:
    """「值 + 封装 + 耐压 + 精度」一样就合并（写法先归一：10K/10kΩ、±10%/10%）。"""
    pn, _name, package, _qty, voltage, _dielectric, tolerance = row[:7]
    key = value_key(pn) or ("S", (pn or "").strip().upper())
    return (
        key,
        (package or "").strip().upper(),
        _norm_voltage(voltage),
        _norm_tolerance(tolerance),
    )


def _merge(rows: list[list]) -> tuple[list[list], int]:
    """把同一颗料的多行合成一行，数量相加；返回（合并后的行, 合并掉的行数）。"""
    order: list[tuple] = []
    bucket: dict[tuple, list] = {}
    merged = 0
    for row in rows:
        key = _merge_key(row)
        kept = bucket.get(key)
        if kept is None:
            bucket[key] = list(row)
            order.append(key)
            continue
        merged += 1
        kept[3] = _add_qty(kept[3], row[3])
        for idx in (5, 6, 7, 8):
            if not kept[idx] and row[idx]:
                kept[idx] = row[idx]
        kept[1] = _better_name(kept[1], row[1])
        if row[9] and row[9] not in kept[9]:
            kept[9] = f"{kept[9]} {row[9]}".strip()
    return [bucket[key] for key in order], merged


def _add_qty(left, right) -> float:
    total = float(left or 0) + float(right or 0)
    return int(total) if float(total).is_integer() else total


def _better_name(left: str, right: str) -> str:
    """两边名字不一样时，留更像「分类」的那个：短、且在标准小类里。"""
    if not right or right == left:
        return left
    if not left:
        return right
    left_ok = bool(canonical_minor(left))
    right_ok = bool(canonical_minor(right))
    if left_ok != right_ok:
        return left if left_ok else right
    return left if len(_FILLER_RE.sub("", left)) >= len(_FILLER_RE.sub("", right)) else right


def parse_order_text(text: str) -> tuple[list[list], list[str], int]:
    """解析订单文本，返回（结果行, 跳过的行, 合并掉的重复行数）。

    结果行和 AI 解析的输出同构：
    ``[料号, 名称, 封装, 数量, 耐压, 介质, 精度, 立创编号, 链接, 备注]``。
    """
    rows: list[list] = []
    skipped: list[str] = []
    for line in (text or "").splitlines():
        if not line.strip():
            continue
        row, reason = _parse_line(line)
        if row is not None:
            rows.append(row)
        elif reason:
            skipped.append(f"{line.strip()}（{reason}）")
    merged_rows, merged = _merge(rows)
    return merged_rows, skipped, merged


def describe(text: str) -> str:
    """给状态栏用的一句话小结，例如「离线解析 6 行 · 合并 2 行重复」。"""
    rows, _skipped, merged = parse_order_text(text)
    if not rows:
        return "没认出元件行，看看是不是把订单文本贴全了"
    parts = [f"离线解析 {len(rows)} 行"]
    if merged:
        parts.append(f"合并 {merged} 行重复")
    return " · ".join(parts)
