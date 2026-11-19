"""采购单：按 BOM 需求 − 库存算缺口，生成 CSV 和立创 C 编号清单。

纯逻辑，不依赖 Qt。弹窗在 ``stockloc/ui/purchase_dialog.py``。

规则：
* 只收录缺口 > 0 的料（含部分缺料）；库存数量未知的也列出，但不参与下单。
* 采购数默认 ``ceil(缺口)``，界面可逐行改。
* C 编号优先读本地「料号+封装」映射，再回退料号档案的 ``parts.lcsc``。
  同一基础料号有多个封装时（如 10uF 的 0603/1206），不用单一料号编号，
  必须按封装填，避免下错封装。
* 立创清单是 Tab 两列 ``C25804\\t100``，按 C 编号合并数量，末尾带换行。
* 弹窗支持搜索、按状态/分组筛选和三态排序；筛选只影响显示，不改勾选和导出。
"""

from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable, Mapping

from .bom import (
    PASSIVE_VALUE_RE,
    Analysis,
    NeedRow,
    group_needs,
    package_of,
    split_spec,
)
from .store import Slot, fmt_qty

LCSC_RE = re.compile(r"(?<![A-Z0-9])C\d+", re.IGNORECASE)
CODES_SUFFIX = "_purchase_codes.json"

STATE_ORDERABLE = "可下单"
STATE_MISSING_CODE = "缺 C 编号"
STATE_UNKNOWN_STOCK = "库存未知"
STATE_UNARCHIVED = "未建档"

FILTER_ALL = "全部"
FILTER_ORDERABLE = "可下单"
FILTER_TODO = "待补"
FILTER_CHECKED = "已勾选"
GROUP_ALL = "全部分组"


def normalize_lcsc(text: str) -> str:
    """从「C25804」「立创 C25804」「…?q=C25804」里取出标准 C 编号。"""
    value = (text or "").strip()
    if not value:
        return ""
    if re.fullmatch(r"C\d+", value, re.IGNORECASE):
        return value.upper()
    match = LCSC_RE.search(value)
    return match.group(0).upper() if match else ""


def codes_path(store_path: str | Path) -> Path:
    """正式库 data/stock.db → data/stock_purchase_codes.json。"""
    path = Path(store_path)
    return path.with_name(path.stem + CODES_SUFFIX)


def load_codes(path: str | Path) -> dict[str, str]:
    """读本地「料号+封装 → C 编号」映射；损坏或格式不对按空处理。"""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    result: dict[str, str] = {}
    for key, value in data.items():
        name = str(key or "").strip()
        code = normalize_lcsc(str(value or ""))
        if name and code:
            result[name] = code
    return result


def save_codes(path: str | Path, codes: Mapping[str, str]) -> None:
    """原子写本地映射，只保留有效的 C 编号。"""
    clean = {
        str(key or "").strip(): normalize_lcsc(str(value or ""))
        for key, value in codes.items()
    }
    clean = {key: code for key, code in clean.items() if key and code}
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(clean, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    tmp = target.with_name(target.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, target)


@dataclass
class PurchaseLine:
    """采购单里的一行；状态由字段实时算，改 C 编号后不用手动同步。"""

    pn: str
    part_pn: str
    name: str
    unit: str
    package: str
    voltage: str
    group: str
    need: float
    stock: float
    shortage: float | None
    buy_qty: int | None
    lcsc: str = ""
    counted: bool = True
    has_part: bool = True
    multi_package: bool = False
    locations: str = ""
    note: str = ""
    dielectric: str = ""
    tolerance: str = ""
    link: str = ""
    checked: bool = False
    code_dirty: bool = False
    code_invalid: bool = False

    @property
    def state(self) -> str:
        if not self.counted:
            return STATE_UNKNOWN_STOCK
        if self.code_invalid or not self.lcsc:
            return STATE_MISSING_CODE
        if not self.has_part:
            return STATE_UNARCHIVED
        return STATE_ORDERABLE

    @property
    def orderable(self) -> bool:
        """能进立创清单：库存已计数、有 C 编号、已建档。"""
        return self.state == STATE_ORDERABLE

    @property
    def checkable(self) -> bool:
        """缺口能算出来，就能勾选加入待入库（缺 C 编号的可以走淘宝）。"""
        return self.counted and self.buy_qty is not None

    @property
    def meta_text(self) -> str:
        return " · ".join(
            x for x in (self.dielectric, self.tolerance, self.note) if x
        )

    @property
    def search_text(self) -> str:
        """搜索用的小写文本：料号、名称、封装、C 编号、位置、备注都能命中。"""
        return " ".join(
            part
            for part in (
                self.pn,
                self.name,
                self.package,
                self.lcsc,
                self.group,
                self.unit,
                self.voltage,
                self.dielectric,
                self.tolerance,
                self.locations,
                self.note,
                self.link,
                self.state,
            )
            if part
        ).casefold()


def _line_package(need: NeedRow, info: Mapping) -> str:
    """BOM 料号里的封装优先，其次料号档案的 spec。"""
    base, spec = split_spec(need.pn)
    if spec and PASSIVE_VALUE_RE.match(base):
        return package_of(spec)
    spec_text = str(info.get("spec") or "").strip()
    return package_of(spec_text) if spec_text else ""


def _ambiguous_bases(
    needs: Iterable[NeedRow],
    parts: Mapping[str, Mapping],
    locations: Mapping[str, list[Slot]],
) -> set[str]:
    """同一基础料号出现多个封装的基础料号集合。"""
    packages: dict[str, set[str]] = {}
    for need in needs:
        base = need.part_pn or need.pn
        info = parts.get(base, {})
        pkg = _line_package(need, info)
        if pkg:
            packages.setdefault(base, set()).add(pkg)
    for base, slots in locations.items():
        found = {
            package_of(slot.spec) for slot in slots if package_of(slot.spec)
        }
        if found:
            packages.setdefault(base, set()).update(found)
    return {base for base, found in packages.items() if len(found) > 1}


def build_purchase_lines(
    analysis: Analysis,
    parts: Mapping[str, Mapping],
    locations: Mapping[str, list[Slot]],
    codes: Mapping[str, str] | None = None,
) -> list[PurchaseLine]:
    """把一次 BOM 分析结果变成采购行，按电阻/电容/芯片/连接器/其他排序。"""
    codes = codes or {}
    ambiguous = _ambiguous_bases(analysis.needs, parts, locations)
    lines: list[PurchaseLine] = []
    for _group, rows in group_needs(analysis.needs):
        for need in rows:
            counted = need.counted
            if counted and need.shortage <= 1e-9:
                continue
            if not counted and need.need <= 1e-9:
                continue

            base = need.part_pn or need.pn
            info = parts.get(base, {})
            package = _line_package(need, info)
            multi = base in ambiguous
            local_code = normalize_lcsc(codes.get(need.pn, ""))
            part_code = normalize_lcsc(
                str(info.get("lcsc") or need.lcsc or "")
            )
            if local_code:
                lcsc = local_code
            elif multi:
                lcsc = ""
            else:
                lcsc = part_code

            shortage = None
            buy_qty = None
            if counted:
                shortage = max(0.0, float(need.shortage))
                buy_qty = int(max(1.0, math.ceil(shortage - 1e-9)))

            line = PurchaseLine(
                pn=need.pn,
                part_pn=base,
                name=need.name or str(info.get("name") or ""),
                unit=need.unit or str(info.get("unit") or ""),
                package=package,
                voltage=str(info.get("voltage") or ""),
                group=need.group,
                need=float(need.need),
                stock=float(need.stock),
                shortage=shortage,
                buy_qty=buy_qty,
                lcsc=lcsc,
                counted=counted,
                has_part=bool(info),
                multi_package=multi,
                locations=need.locations,
                note=need.note or str(info.get("note") or ""),
                dielectric=need.dielectric
                or str(info.get("dielectric") or ""),
                tolerance=need.tolerance or str(info.get("tolerance") or ""),
                link=need.link or str(info.get("link") or ""),
            )
            line.checked = line.orderable
            lines.append(line)
    return lines


def filter_purchase_lines(
    lines: Iterable[PurchaseLine],
    query: str = "",
    status: str = FILTER_ALL,
    group: str = GROUP_ALL,
) -> list[PurchaseLine]:
    """按搜索词、状态和分组筛行；搜索词用空格分隔时要求全部命中。"""
    tokens = [token for token in (query or "").casefold().split() if token]
    result: list[PurchaseLine] = []
    for line in lines:
        if group != GROUP_ALL and line.group != group:
            continue
        if status == FILTER_ORDERABLE and not line.orderable:
            continue
        if status == FILTER_TODO and line.orderable:
            continue
        if status == FILTER_CHECKED and not line.checked:
            continue
        if tokens:
            haystack = line.search_text
            if not all(token in haystack for token in tokens):
                continue
        result.append(line)
    return result


@dataclass(frozen=True)
class PurchaseStats:
    """弹窗顶部汇总和预览标题共用的一份计数。"""

    total: int
    orderable: int
    checked: int
    checked_qty: int
    todo: int
    codes: int


def purchase_stats(lines: Iterable[PurchaseLine]) -> PurchaseStats:
    """统计可下单、已勾选、待补和去重后的 C 编号数量。"""
    lines = list(lines)
    orderable = [line for line in lines if line.orderable]
    checked = [line for line in orderable if line.checked]
    return PurchaseStats(
        total=len(lines),
        orderable=len(orderable),
        checked=len(checked),
        checked_qty=sum(int(line.buy_qty or 0) for line in checked),
        todo=len(lines) - len(orderable),
        codes=len({line.lcsc for line in checked if line.lcsc}),
    )


def code_conflicts(
    lines: Iterable[PurchaseLine],
) -> dict[str, list[PurchaseLine]]:
    """同一个 C 编号被不同料号/封装复用；复制清单会合并数量，先提示。"""
    grouped: dict[str, list[PurchaseLine]] = {}
    for line in lines:
        if line.lcsc and line.orderable:
            grouped.setdefault(line.lcsc, []).append(line)
    result: dict[str, list[PurchaseLine]] = {}
    for code, items in grouped.items():
        if len({(item.pn, item.package) for item in items}) > 1:
            result[code] = items
    return result


def purchase_warnings(lines: Iterable[PurchaseLine]) -> list[str]:
    """弹窗顶部的提醒，不改数据，只让人看见风险。"""
    lines = list(lines)
    warnings: list[str] = []
    conflicts = code_conflicts(lines)
    for code, items in list(conflicts.items())[:3]:
        names = "、".join(dict.fromkeys(item.pn for item in items))
        warnings.append(f"{code} 同时用于 {names}，复制清单会合并数量")
    if len(conflicts) > 3:
        warnings.append(f"还有 {len(conflicts) - 3} 个 C 编号重复")
    missing_multi = [l for l in lines if l.multi_package and not l.lcsc]
    if missing_multi:
        names = "、".join(
            dict.fromkeys(l.part_pn for l in missing_multi)
        )
        warnings.append(f"{names} 有多个封装，请按封装补 C 编号")
    negative = [l for l in lines if l.counted and l.stock < 0]
    if negative:
        names = "、".join(l.pn for l in negative[:3])
        tail = "…" if len(negative) > 3 else ""
        warnings.append(f"库存为负：{names}{tail}，缺口按账面计算")
    return warnings


def lcsc_paste_text(
    lines: Iterable[PurchaseLine], delimiter: str = "\t"
) -> str:
    """立创下单清单：只含勾选的可下单行，按 C 编号合并数量，末尾带换行。"""
    totals: dict[str, int] = {}
    order: list[str] = []
    for line in lines:
        if (
            not line.checked
            or not line.orderable
            or not line.lcsc
            or not line.buy_qty
        ):
            continue
        code = line.lcsc
        if code not in totals:
            totals[code] = 0
            order.append(code)
        totals[code] += int(line.buy_qty)
    if not order:
        return ""
    return "\n".join(
        f"{code}{delimiter}{totals[code]}" for code in order
    ) + "\n"


def purchase_csv(analysis: Analysis, lines: Iterable[PurchaseLine]) -> str:
    """详细采购单 CSV：可下单只写勾选行，待补区写缺编号/库存未知/未建档。"""
    lines = list(lines)
    order = [line for line in lines if line.orderable and line.checked]
    todo = [line for line in lines if not line.orderable]
    total_qty = sum(int(line.buy_qty or 0) for line in order)
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    out = [
        f"# 采购单  根件={analysis.root}  数量={fmt_qty(analysis.qty)}  生成={stamp}",
        f"# 可下单 {len(order)} 项 / {fmt_qty(total_qty)} 个（只含勾选行）",
        f"# 待补 {len(todo)} 项（缺 C 编号 / 库存未知 / 未建档）",
        "",
        "# 可下单",
        "分组,料号,名称,封装,耐压,介质,精度,需求,库存,缺口,"
        "采购数,立创编号,位置,备注",
    ]
    for line in order:
        out.append(
            ",".join(
                _csv(value)
                for value in (
                    line.group,
                    line.pn,
                    line.name,
                    line.package,
                    line.voltage,
                    line.dielectric,
                    line.tolerance,
                    fmt_qty(line.need),
                    fmt_qty(line.stock) if line.counted else "",
                    fmt_qty(line.shortage)
                    if line.shortage is not None
                    else "",
                    str(line.buy_qty or ""),
                    line.lcsc,
                    line.locations,
                    line.note,
                )
            )
        )
    out.extend(["", "# 待补"])
    out.append(
        "状态,分组,料号,名称,封装,耐压,介质,精度,需求,库存,缺口,"
        "建议采购,立创编号,位置,备注,加入待入库"
    )
    for line in todo:
        out.append(
            ",".join(
                _csv(value)
                for value in (
                    line.state,
                    line.group,
                    line.pn,
                    line.name,
                    line.package,
                    line.voltage,
                    line.dielectric,
                    line.tolerance,
                    fmt_qty(line.need),
                    fmt_qty(line.stock) if line.counted else "",
                    fmt_qty(line.shortage)
                    if line.shortage is not None
                    else "",
                    str(line.buy_qty or ""),
                    line.lcsc,
                    line.locations,
                    line.note,
                    "是" if line.checked and line.checkable else "",
                )
            )
        )
    return "\n".join(out).rstrip() + "\n"


def _csv(value: object) -> str:
    text = str(value)
    if any(ch in text for ch in ',;"\n'):
        return '"' + text.replace('"', '""') + '"'
    return text


__all__ = [
    "CODES_SUFFIX",
    "FILTER_ALL",
    "FILTER_CHECKED",
    "FILTER_ORDERABLE",
    "FILTER_TODO",
    "GROUP_ALL",
    "LCSC_RE",
    "PurchaseLine",
    "PurchaseStats",
    "STATE_MISSING_CODE",
    "STATE_ORDERABLE",
    "STATE_UNARCHIVED",
    "STATE_UNKNOWN_STOCK",
    "build_purchase_lines",
    "code_conflicts",
    "codes_path",
    "filter_purchase_lines",
    "lcsc_paste_text",
    "load_codes",
    "normalize_lcsc",
    "purchase_csv",
    "purchase_stats",
    "purchase_warnings",
    "save_codes",
]
