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
    p = Path(path)
    suffix = p.suffix.lower()
    if suffix in (".xlsx", ".xlsm"):
        return _xlsx_to_tsv(p)
    if suffix == ".csv":
        return _decode(p.read_bytes(), p)
    return _decode(p.read_bytes(), p)


def _xlsx_to_tsv(path: Path) -> str:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise ValueError("缺少 openpyxl，无法读取 Excel：pip install openpyxl") from exc

    wb = load_workbook(path, read_only=True, data_only=True)
    ws = wb.active
    out: list[str] = []
    for row in ws.iter_rows(values_only=True):
        cells = ["" if v is None else str(v).strip() for v in row]
        while cells and cells[-1] == "":
            cells.pop()
        if cells:
            out.append("\t".join(cells))
    wb.close()
    return "\n".join(out)


def _decode(data: bytes, path: Path) -> str:
    for enc in ("utf-8-sig", "gb18030", "utf-16"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def _split(line: str) -> list[str]:
    for sep in ("\t", ",", "；", ";", "，"):
        if sep in line:
            cells = next(csv.reader(io.StringIO(line), delimiter=sep))
            return [c.strip().strip('"') for c in cells]
    return re.split(r"\s{2,}|\s+", line.strip())


def _is_num(text: str) -> bool:
    try:
        float(text)
        return True
    except ValueError:
        return False


def _num(text: str) -> float:
    return float(text.replace("，", "").replace(" ", ""))
