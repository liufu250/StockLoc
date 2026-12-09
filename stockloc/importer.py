"""BOM 文本 / 文件解析。"""

from __future__ import annotations

import csv
import io
import re
from pathlib import Path

HEADER_WORDS = {
    "父件", "父项", "父件料号", "上级", "上级件", "母件",
    "parent", "parent_pn", "parentpn",
}

# 订单导出的表头常见词：第一行命中一半以上就当表头，预览表格里固定成列名。
HEADER_HINTS = (
    "料号", "物料", "型号", "器件", "名称", "描述", "规格", "封装", "数量",
    "单价", "价格", "金额", "合计", "小计", "编号", "立创", "淘宝", "链接", "备注",
    "订单", "商品", "品牌", "类别", "大类", "小类", "位号", "用量",
    "pn", "part", "qty", "package", "name", "price", "lcsc", "link", "note",
    # 立创 / 嘉立创 BOM 导出的英文表头
    "comment", "designator", "footprint", "quantity", "manufacturer",
    "supplier", "description", "value", "reference", "unit price", "total",
)

# 这些后缀读出来就是表格（CSV / Excel），入库页按行列预览而不是贴成一屏文本。
TABLE_SUFFIXES = (".csv", ".xlsx", ".xlsm")


def parse_bom_text(
    text: str, default_parent: str = ""
) -> tuple[list[tuple[str, str, float]], list[str]]:
    """解析 BOM 文本，返回 (父件, 子件, 用量) 行和错误。"""
    rows, _meta, errors = parse_bom_meta(text, default_parent)
    return rows, errors


def parse_bom_meta(
    text: str, default_parent: str = ""
) -> tuple[list[tuple[str, str, float]], dict[str, dict], list[str]]:
    """解析 BOM 文本。

    每行三列：父件, 子件, 用量；两列时按第二列是否为数字判断是
    「子件, 用量」（父件取 default_parent）还是「父件, 子件」（用量 1）。
    第 4~11 列可选：名称、封装、耐压、介质、精度、立创编号、链接、备注
    （AI 解析会写在这几列）。
    """
    rows: list[tuple[str, str, float]] = []
    meta: dict[str, dict] = {}
    errors: list[str] = []

    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        raw_cells = _split(line)
        cells = [c for c in raw_cells if c != ""]
        if not cells:
            continue
        if cells[0].lower() in HEADER_WORDS:
            continue

        parent = child = ""
        qty = 1.0
        try:
            if len(cells) >= 3:
                parent, child, qty = cells[0], cells[1], _num(cells[2])
            elif len(cells) == 2:
                if _is_num(cells[1]):
                    parent, child, qty = default_parent.strip(), cells[0], _num(cells[1])
                else:
                    parent, child = cells[0], cells[1]
            else:
                errors.append(f"第 {lineno} 行：列数不足")
                continue
        except ValueError:
            errors.append(f"第 {lineno} 行：用量「{cells[-1]}」不是数字")
            continue

        if not parent:
            errors.append(f"第 {lineno} 行：缺少父件")
            continue
        if not child:
            errors.append(f"第 {lineno} 行：缺少子件")
            continue
        if qty <= 0:
            errors.append(f"第 {lineno} 行：用量必须大于 0")
            continue
        parent, child = parent.strip(), child.strip()
        rows.append((parent, child, qty))

        fields = {
            "name": raw_cells[3].strip() if len(raw_cells) > 3 else "",
            "package": raw_cells[4].strip() if len(raw_cells) > 4 else "",
            "voltage": raw_cells[5].strip() if len(raw_cells) > 5 else "",
            "dielectric": raw_cells[6].strip() if len(raw_cells) > 6 else "",
            "tolerance": raw_cells[7].strip() if len(raw_cells) > 7 else "",
            "lcsc": raw_cells[8].strip() if len(raw_cells) > 8 else "",
            "link": raw_cells[9].strip() if len(raw_cells) > 9 else "",
            "note": raw_cells[10].strip() if len(raw_cells) > 10 else "",
        }
        if any(fields.values()):
            current = meta.setdefault(
                child,
                {
                    "name": "",
                    "package": "",
                    "voltage": "",
                    "dielectric": "",
                    "tolerance": "",
                    "lcsc": "",
                    "link": "",
                    "note": "",
                },
            )
            for key, value in fields.items():
                if value and not current[key]:
                    current[key] = value
            if fields["note"] and fields["note"] not in current["note"]:
                current["note"] = (
                    f"{current['note']}；{fields['note']}"
                    if current["note"]
                    else fields["note"]
                )

    return rows, meta, errors


def read_file(path: str | Path) -> str:
    """读文件变成文本：Excel 转制表符分隔，CSV 原样解码。"""
    rows = read_table(path)
    if rows is None:
        return _decode(Path(path).read_bytes(), Path(path))
    return table_to_text(rows)


def read_board_bom(path: Path, default_parent: str):
    """板子库附件：有位号表头时按列建档，否则沿用备料表格式。"""
    table = read_table(path)
    if not table:
        text = read_file(path) if table is None else ""
        return parse_bom_text(text, default_parent)

    headers = {h.strip().casefold(): i for i, h in enumerate(table[0])}

    def column(*names):
        return next((headers[name] for name in names if name in headers), None)

    refs = column("designator", "designators", "reference designator", "reference", "references", "refdes", "位号")
    top = column("顶面位号", "顶层位号", "正面位号", "top designator", "top refs", "top")
    bottom = column("底面位号", "底层位号", "反面位号", "bottom designator", "bottom refs", "bottom")
    if refs is None and top is None and bottom is None:
        return parse_bom_text(table_to_text(table), default_parent)

    from .weld import WeldRow, row_to_dict, split_refs

    parent = column(*HEADER_WORDS)
    child = column("child", "child_pn", "子件", "子件料号", "料号", "物料编码", "lcsc part #", "lcsc", "立创编号")
    value = column("value", "comment", "val", "值", "参数", "元件值")
    model = column("mpn", "manufacturer part number", "manufacturer part", "model", "型号", "制造商料号", "制造商型号")
    footprint = column("footprint", "package", "封装")
    qty = column("quantity", "qty", "数量", "用量")
    rows = []
    errors = []
    for number, cells in enumerate(table[1:], 2):
        def cell(i):
            return cells[i] if i is not None and i < len(cells) else ""

        bottom_refs = split_refs(cell(bottom))
        top_refs = split_refs(cell(top))
        for ref in split_refs(cell(refs)):
            if ref not in top_refs and ref not in bottom_refs:
                top_refs.append(ref)
        row = WeldRow(top_refs=top_refs, bottom_refs=bottom_refs, value=cell(value),
                      model=cell(model), footprint=cell(footprint))
        item = row_to_dict(row)
        item["parent"] = cell(parent) or default_parent
        item["child"] = cell(child) or item["child"]
        if cell(qty):
            try:
                item["qty"] = float(cell(qty))
            except ValueError:
                errors.append(f"第 {number} 行：用量不是数字")
                continue
        if item["qty"] > 0 and (item["refs"] or item["child"]):
            rows.append(item)
    return rows, errors


def is_table_file(path: str | Path) -> bool:
    """这个后缀读完是不是天然二维的（CSV / Excel），入库页据此决定怎么显示。"""
    return Path(path).suffix.lower() in TABLE_SUFFIXES


def read_table(path: str | Path) -> list[list[str]] | None:
    """把 CSV / Excel 读成二维单元格；不是这类文件返回 ``None``。

    空行丢掉、每行去掉尾部空列，但中间的空白保留，行内列数不齐也照原样留着——
    预览表格的列数按最长一行算，短行补空格，不做猜测性的重排。
    """
    p = Path(path)
    suffix = p.suffix.lower()
    if suffix in (".xlsx", ".xlsm"):
        return _xlsx_table(p)
    if suffix == ".csv":
        return _csv_table(p.read_bytes())
    return None


def table_to_text(rows: list[list[str]]) -> str:
    """二维单元格 → 制表符分隔文本（AI 解析、导入流程仍按文本走）。"""
    out = []
    for cells in rows:
        cells = [str(cell).replace("\t", " ").strip() for cell in cells]
        while cells and cells[-1] == "":
            cells.pop()
        if cells:
            out.append("\t".join(cells))
    return "\n".join(out)


def looks_like_header(cells: list[str]) -> bool:
    """这一行像不像表头：命中 ``HEADER_HINTS`` 里的词多于一半、且没有数字格子。

    订单 CSV / Excel 第一行常是「商品名称, 规格, 数量, 单价」这类表头；认出来当列名，
    没认出来就当成数据行，不打乱原表顺序。
    """
    values = [str(cell).strip() for cell in cells if str(cell).strip()]
    if len(values) < 2:
        return False
    hits = 0
    for value in values:
        lowered = value.lower()
        if any(hint in lowered for hint in HEADER_HINTS):
            hits += 1
    return hits >= max(2, len(values) // 2 + 1) and not any(_is_num(v) for v in values)


def text_to_table(text: str, max_rows: int = 400, max_cols: int = 40) -> list[list[str]]:
    """纯文本 → 二维单元格：按分隔符切列，给入库页的「表格」视图用。

    只用明确的分隔符（制表符、半角/全角逗号、分号）切；整段都是一列（例如淘宝
    复制的商品标题）时整行算一格，不按空格硬切，免得把「100nF 0805 50V」拆成好几列。
    """
    rows: list[list[str]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        cells = _split_cells(line, whitespace=False)[:max_cols]
        while cells and cells[-1] == "":
            cells.pop()
        if cells:
            rows.append(cells)
        if len(rows) >= max_rows:
            break
    return rows


def _csv_table(data: bytes) -> list[list[str]]:
    text = _decode(data, Path("."))
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",\t;，；")
    except csv.Error:
        dialect = csv.excel
    rows = []
    for raw in csv.reader(io.StringIO(text), dialect):
        cells = [cell.strip() for cell in raw]
        while cells and cells[-1] == "":
            cells.pop()
        if any(cell for cell in cells):
            rows.append(cells)
    return rows


def _xlsx_table(path: Path) -> list[list[str]]:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise ValueError("缺少 openpyxl，无法读取 Excel：pip install openpyxl") from exc

    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        ws = wb.active
        rows: list[list[str]] = []
        for row in ws.iter_rows(values_only=True):
            cells = ["" if v is None else str(v).strip() for v in row]
            while cells and cells[-1] == "":
                cells.pop()
            if any(cell for cell in cells):
                rows.append(cells)
        return rows
    finally:
        wb.close()




def _decode(data: bytes, path: Path) -> str:
    for enc in ("utf-8-sig", "gb18030", "utf-16"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def _split(line: str) -> list[str]:
    return _split_cells(line, whitespace=True)


def _split_cells(line: str, *, whitespace: bool) -> list[str]:
    """按分隔符切格；``whitespace`` 允许退回按空白切（BOM 文本一直这么解析）。"""
    for sep in ("\t", ",", "；", ";", "，"):
        if sep in line:
            cells = next(csv.reader(io.StringIO(line), delimiter=sep))
            return [c.strip().strip('"') for c in cells]
    if whitespace:
        return re.split(r"\s{2,}|\s+", line.strip())
    return [line.strip()]


def _is_num(text: str) -> bool:
    try:
        float(text)
        return True
    except ValueError:
        return False


def _num(text: str) -> float:
    return float(text.replace("，", "").replace(" ", ""))
