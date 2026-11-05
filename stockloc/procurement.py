"""采购单核心逻辑：缺口计算与导出（纯逻辑，不依赖 Qt）。"""

from __future__ import annotations

import csv
from collections.abc import Iterable, Mapping
from pathlib import Path

from .bom import PACKAGE_RE, split_spec
from .store import fmt_qty

CSV_HEADER = ("型号", "参数", "封装", "需求", "库存", "缺口", "LCSC", "单价", "备注")

# 分组数据来自 stockloc.bom.group_needs()：[(分组名, [行, ...]), ...]。
# 行可以是 dict，也可以是带同名属性的对象（如 bom.NeedRow）。
BomGroups = Iterable[tuple[str, Iterable[object]]]


def _value(row: object, key: str, default: object = "") -> object:
    if isinstance(row, Mapping):
        value = row.get(key, default)
    else:
        value = getattr(row, key, default)
    return default if value is None else value


def build_purchase_rows(
    bom_groups: BomGroups, stock_lookup: Mapping[str, float]
) -> list[dict]:
    """按 BOM 需求算缺口，只返回缺料行。

    bom_groups 每项是 (分组名, 行列表)；行至少要有 pn、need，可选 spec、
    package、lcsc。行里没写 spec/package 时从「值-封装」料号里拆。
    stock_lookup 是 {料号: 可用库存}，负数按 0 算。
    """
    rows: list[dict] = []
    for _group, items in bom_groups:
        for item in items:
            pn = str(_value(item, "pn")).strip()
            if not pn:
                continue
            need = float(_value(item, "need", 0) or 0)
            raw_stock = float(stock_lookup.get(pn, 0) or 0)
            stock = max(0.0, raw_stock)
            gap = round(need - stock, 6)
            if gap <= 0:
                continue
            spec = str(_value(item, "spec")).strip()
            package = str(_value(item, "package")).strip()
            if not spec or not package:
                base, suffix = split_spec(pn)
                spec = spec or base
                package = package or suffix
            if spec and not package:
                match = PACKAGE_RE.search(spec)
                if match:
                    package = match.group(1).upper()
            rows.append(
                {
                    "pn": pn,
                    "spec": spec,
                    "package": package,
                    "need": need,
                    "stock": stock,
                    "gap": gap,
                    "lcsc": str(_value(item, "lcsc")).strip(),
                }
            )
    return rows


def export_csv(rows: Iterable[Mapping], path: str | Path) -> None:
    """导出采购单 CSV（UTF-8 BOM，Excel 直接打开不乱码）。"""
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(CSV_HEADER)
        for row in rows:
            writer.writerow(
                [
                    row.get("pn", ""),
                    row.get("spec", ""),
                    row.get("package", ""),
                    fmt_qty(row.get("need")),
                    fmt_qty(row.get("stock")),
                    fmt_qty(row.get("gap")),
                    row.get("lcsc", ""),
                    "",
                    "",
                ]
            )


def export_jlc_text(rows: Iterable[Mapping], path: str | Path) -> None:
    """导出立创商城下单文本：每行「C编号,数量」，没 LCSC 的行跳过。"""
    lines = []
    for row in rows:
        lcsc = str(row.get("lcsc", "") or "").strip()
        if not lcsc:
            continue
        lines.append(f"{lcsc},{fmt_qty(row.get('gap'))}")
    text = "\n".join(lines)
    if text:
        text += "\n"
    Path(path).write_text(text, encoding="utf-8")
