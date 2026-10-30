"""把一个盒子的格位批量写入数据库（配合拍照转录）。

用法：
  py tools/load_box.py --name "贴片元件盒" --rows 7 --cols 8 --csv data/box1.csv
  py tools/load_box.py --name "贴片元件盒" --csv data/box1.csv --replace --photo 照片.jpg

CSV 表头：格位,料号,名称,规格,单位,数量,备注
  格位可写 A1 / 序号 1..N；数量留空 = 待盘点。
"""

from __future__ import annotations

import argparse
import csv
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from stockloc.store import Store, spec_lines  # noqa: E402

ALIASES = {
    "格位": "cell", "格子": "cell", "cell": "cell",
    "序号": "number", "编号": "number", "no": "number", "number": "number",
    "料号": "pn", "型号": "pn", "pn": "pn", "part": "pn",
    "名称": "name", "name": "name",
    "规格": "spec", "spec": "spec",
    "单位": "unit", "unit": "unit",
    "数量": "qty", "用量": "qty", "qty": "qty", "quantity": "qty",
    "备注": "note", "note": "note", "remark": "note",
}


def parse_cell(
    text: str, number: str, rows: int, cols: int, blocks: int = 1
) -> tuple[int, int] | None:
    text = (text or "").strip().upper()
    block_match = re.fullmatch(r"(\d{1,2})-(\d{1,3})", text)
    letter_match = re.fullmatch(r"([A-Z]{1,2})[-\s]?(\d{1,2})", text)
    if block_match and blocks > 1 and cols % blocks == 0:
        block = int(block_match.group(1)) - 1
        index = int(block_match.group(2)) - 1
        width = cols // blocks
        row, offset = divmod(index, width)
        col = block * width + offset
    elif letter_match:
        letters, digits = letter_match.group(1), int(letter_match.group(2))
        col = 0
        for ch in letters:
            col = col * 26 + (ord(ch) - 64)
        col -= 1
        row = digits - 1
    else:
        try:
            n = int(number or text)
        except ValueError:
            return None
        row, col = divmod(n - 1, cols)
    if 0 <= row < rows and 0 <= col < cols:
        return row, col
    return None


def read_rows(path: Path) -> list[dict]:
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    reader = csv.DictReader(text.splitlines())
    if not reader.fieldnames:
        return []
    mapping = {}
    for field in reader.fieldnames:
        key = ALIASES.get((field or "").strip().lower()) or ALIASES.get((field or "").strip())
        if key:
            mapping[field] = key
    if "pn" not in mapping.values():
        # 无表头：按 格位,料号,名称,规格,单位,数量,备注 解析
        rows = []
        for line in text.splitlines():
            cells = next(csv.reader([line]))
            if len(cells) < 2:
                continue
            rows.append(
                dict(
                    zip(
                        ["cell", "pn", "name", "spec", "unit", "qty", "note"],
                        [c.strip() for c in cells],
                    )
                )
            )
        return rows
    return [{mapping[f]: (row[f] or "").strip() for f in mapping} for row in reader]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="批量导入盒子格位")
    parser.add_argument("--db", default=str(ROOT / "data" / "stock.db"))
    parser.add_argument("--name", required=True, help="盒子名称，不存在则创建")
    parser.add_argument("--rows", type=int, default=7)
    parser.add_argument("--cols", type=int, default=8)
    parser.add_argument("--blocks", type=int, default=1, help="分区数，56 格盒填 2")
    parser.add_argument("--note", default="")
    parser.add_argument("--csv", required=True)
    parser.add_argument("--photo", help="同时导入盒子照片")
    parser.add_argument("--replace", action="store_true", help="先清空该盒已有格位")
    args = parser.parse_args(argv)

    store = Store(args.db)
    box = next((b for b in store.boxes() if b.name == args.name), None)
    if box is None:
        box_id = store.add_box(args.name, args.rows, args.cols, args.note, args.blocks)
        rows, cols, blocks = args.rows, args.cols, args.blocks
    else:
        box_id = box.id
        rows, cols, blocks = box.rows, box.cols, box.blocks
        if (rows, cols) != (args.rows, args.cols):
            print(f"盒子已存在，沿用 {rows}×{cols}（传入 {args.rows}×{args.cols} 被忽略）")

    if args.replace:
        store.clear_box(box_id)

    if args.photo:
        src = Path(args.photo)
        dest_dir = store.base_dir / "photos"
        dest_dir.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^\w\u4e00-\u9fff.-]+", "_", args.name)
        dest = dest_dir / f"{safe}_{datetime.now():%Y%m%d%H%M%S}{src.suffix.lower()}"
        shutil.copy2(src, dest)
        try:
            stored = dest.resolve().relative_to(store.base_dir.resolve()).as_posix()
        except ValueError:
            stored = str(dest.resolve())
        store.set_box_photo(box_id, stored)
        store.set_box_rect(box_id, (0.02, 0.03, 0.98, 0.97))

    written = skipped = 0
    for item in read_rows(Path(args.csv)):
        pn = (item.get("pn") or "").strip()
        if not pn:
            continue
        cell = parse_cell(item.get("cell", ""), item.get("number", ""), rows, cols, blocks)
        if cell is None:
            skipped += 1
            print(f"跳过无法定位的行：{item}")
            continue
        raw_qty = (item.get("qty") or "").strip()
        qty = None
        if raw_qty:
            try:
                qty = float(raw_qty)
            except ValueError:
                qty = None
        lines = spec_lines(item.get("spec", ""))
        package = lines[0] if lines else ""
        voltage = lines[1] if len(lines) > 1 else ""
        store.upsert_part(pn, item.get("name", ""), package, item.get("unit", ""))
        store.set_slot(
            box_id,
            cell[0],
            cell[1],
            pn,
            qty,
            item.get("note", ""),
            package,
            voltage,
        )
        written += 1

    filled = len(store.slots(box_id))
    print(
        f"{args.name}：写入 {written} 格，跳过 {skipped} 行，当前共 {filled}/{rows * cols} 格有料"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
