"""生成焊接匹配对拍向量 ``tests/vectors/weld_match_vectors.json``。

    py tests/vectors/build_weld_vectors.py
    py tests/vectors/build_weld_vectors.py --db data/demo.db --out other.json

规则来源：``stockloc/weld.py``（唯一实现）。生成器不自己判断规则，只负责
「给一行 BOM + 本机库存 → 问实现要匹配库位与候选」，所以 Dart 端跑同一份 JSON
时，匹配集合 / 候选顺序 / 说明文字有任何差别都是规则漂移。

向量包含两部分：
1. ``board``：从真实立创 InteractiveBOM HTML 里读出来的行（默认
   ``data/exports/InteractiveBOM_PCB1_2026-10-30.html``）。HTML 是 gitignored 的
   导出文件，不存在时这一段为空，其余用例照常生成。
2. ``cases``：手工构造的行（阻容值写法、封装别名、型号后缀、数字骨架硬闸、
   同值多封装、候选 Top-3、没匹配 …），跑在真实库存库上。

输出稳定字节：``sort_keys=True``、``ensure_ascii=False``、LF 换行、不带时间戳。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:  # 直接 py tests/vectors/build_weld_vectors.py 时也能 import stockloc
    sys.path.insert(0, str(REPO))

from stockloc.store import Store  # noqa: E402
from stockloc.weld import InventoryIndex, WeldRow  # noqa: E402

OUT = Path(__file__).resolve().parent / "weld_match_vectors.json"
DEFAULT_DB = REPO / "data" / "stock.db"
DEFAULT_HTML = REPO / "data" / "exports" / "InteractiveBOM_PCB1_2026-10-30.html"

# 立创导出的 HTML 把 BOM 放在 window.files 里，参数是一个「字符串套字符串」的 JSON。
FILES_RE = re.compile(r"window\.files\s*=\s*")


def _object_end(text: str, start: int) -> int:
    """从 ``{`` 开始找配对的 ``}``；跳过字符串里的括号。"""
    depth = 0
    quote = ""
    escape = False
    for index in range(start, len(text)):
        char = text[index]
        if quote:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == quote:
                quote = ""
            continue
        if char in "\"'":
            quote = char
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index + 1
    raise ValueError("window.files 没有闭合")


def _jlc_layers(data: dict) -> list[tuple[str, list[dict]]]:
    """把 designator_info 里的顶层/底层列表摊平：[(layer, designator), ...]。"""
    out: list[tuple[str, list[dict]]] = []
    for info in data.get("designator_info") or []:
        if not isinstance(info, dict):
            continue
        for layer in ("top", "bottom"):
            items = [item for item in (info.get(layer) or []) if isinstance(item, dict)]
            out.append((layer, items))
    return out


def _jlc_rows(html: str) -> tuple[str, list[dict]]:
    """从立创离线 HTML 还原 BOM 行（只取字段，不评价匹配结果）。

    口径与 PC 端页面表格一致：按 (立创编号, 封装名) 聚合成一行，
    位号分顶层/底层；参数取 ``cm``（没有就用 ``value``），
    型号取 ``Manufacturer Part``，封装取位号自带的 ``ft_name``。
    """
    match = FILES_RE.search(html)
    if not match:
        return "", []
    raw = html[match.end(): _object_end(html, match.end())]
    files = json.loads(raw)
    merge = files.get("bom_merge")
    if not isinstance(merge, str):
        raise ValueError("window.files 里没有 bom_merge")
    payload = json.loads(merge)
    inner = payload.get("data")
    if isinstance(inner, str):
        inner = json.loads(inner)
    if not isinstance(inner, dict):
        raise ValueError("bom_merge.data 不是对象")

    info = inner.get("file_info") or {}
    title = str(info.get("pcb_name") or info.get("board") or "").strip()
    comps = inner.get("comp_info") or {}
    rows: list[dict] = []
    seen: dict[tuple[str, str], dict] = {}
    for layer, items in _jlc_layers(inner):
        for item in items:
            des = str(item.get("des") or "").strip()
            if not des:
                continue
            code = str(item.get("lc_code") or "").strip()
            footprint = str(item.get("ft_name") or "").strip()
            key = (code, footprint)
            row = seen.get(key)
            if row is None:
                comp = comps.get(code) or {}
                value = str(
                    item.get("cm") or comp.get("value") or comp.get("Value") or ""
                ).strip()
                model = str(comp.get("Manufacturer Part") or "").strip()
                row = {
                    "refs": [],
                    "top": [],
                    "bottom": [],
                    "value": value,
                    "model": model,
                    "footprint": footprint,
                }
                seen[key] = row
                rows.append(row)
            row["refs"].append(des)
            (row["bottom"] if layer == "bottom" else row["top"]).append(des)
    return title, rows


def _slot_doc(slot) -> dict:
    return {
        "box": str(slot.box_id),
        "box_name": slot.box,
        "row": int(slot.row),
        "col": int(slot.col),
        "label": slot.label,
        "pn": slot.pn,
        "qty": None if slot.qty is None else float(slot.qty),
        "spec": slot.spec or "",
        "name": slot.name or "",
        "unit": slot.unit or "",
        "note": slot.note or "",
        "voltage": slot.voltage or "",
    }


def _row_obj(row: dict) -> WeldRow:
    top = [str(ref) for ref in row.get("top") or []]
    bottom = [str(ref) for ref in row.get("bottom") or []]
    if not top and not bottom:
        top = [str(ref) for ref in row.get("refs") or []]
    return WeldRow(
        top_refs=top,
        bottom_refs=bottom,
        value=str(row.get("value") or ""),
        model=str(row.get("model") or ""),
        footprint=str(row.get("footprint") or ""),
    )


def _case_doc(name: str, row: dict, index: InventoryIndex) -> dict:
    weld_row = _row_obj(row)
    slots, note = index.match(weld_row)
    suggestions = index.suggest(weld_row)
    return {
        "name": name,
        "row": {
            "refs": list(weld_row.refs),
            "value": weld_row.value,
            "model": weld_row.model,
            "footprint": weld_row.footprint,
        },
        "matched": [_slot_doc(slot) for slot in slots],
        "note": note,
        "suggestions": [
            {"slot": _slot_doc(slot), "score": round(score, 2), "why": why}
            for slot, score, why in suggestions
        ],
    }


CONSTRUCTED = [
    # ---- 阻容：值写法 ----
    ("阻容-贴片封装英制", {"value": "100nF", "footprint": "C0603"}),
    ("阻容-公制封装别名", {"value": "100nF", "footprint": "1608"}),
    ("阻容-四环写法", {"value": "4K7", "footprint": "0603"}),
    ("阻容-Ω与详情后缀", {"value": "10kΩ详情", "footprint": "R0603"}),
    ("阻容-容差介质", {"value": "100nF ±10% 50V X7R", "footprint": "0603"}),
    ("阻容-带频率后缀", {"value": "4.3nF@1kHz", "footprint": "0603"}),
    ("阻容-0欧", {"value": "0", "footprint": "R0603"}),
    ("阻容-0R", {"value": "0R", "footprint": "0805"}),
    ("阻容-同值多封装", {"value": "10uF", "footprint": ""}),
    ("阻容-封装对不上", {"value": "100nF", "footprint": "1206"}),
    ("阻容-库里没有的值", {"value": "47uF", "footprint": "0603"}),
    # ---- 型号：后缀 / 骨架 / 包含 ----
    ("型号-原样", {"model": "1N4148WS", "footprint": "SOD-323"}),
    ("型号-去掉包装后缀", {"model": "1N4148", "footprint": "SOD-323"}),
    ("型号-后缀归一", {"model": "W25Q64FVSIG", "footprint": ""}),
    ("型号-数字骨架挡住", {"model": "W25Q32FVSIG", "footprint": ""}),
    ("型号-电感值相近但不认", {"value": "47uH", "model": "47uH", "footprint": ""}),
    ("型号-4.7uH 也不认 47uH", {"value": "4.7uH", "footprint": ""}),
    ("型号-立创编号不是型号", {"model": "C1591", "footprint": "0603"}),
    ("型号-测试点不匹配", {"model": "测试点", "footprint": ""}),
    ("型号-品牌前缀", {"model": "JLC-SGM61410XN6G/TR", "footprint": "SOT-23-6"}),
    ("型号-型号相近给候选", {"model": "SGM61410", "footprint": ""}),
    ("型号-封装不同不自动认", {"model": "SGM61410XN6G/TR", "footprint": "SOP-8"}),
    # ---- 空 / 异常 ----
    ("空行", {}),
    ("只有位号", {"refs": ["R99"], "footprint": ""}),
]


def build(db_path: Path, html_path: Path | None) -> dict:
    store = Store(db_path)
    slots = store.search("")
    store.conn.close()
    index = InventoryIndex(slots)

    board: dict = {"title": "", "file": "", "rows": []}
    if html_path is not None and html_path.exists():
        title, rows = _jlc_rows(html_path.read_text(encoding="utf-8"))
        board = {
            "title": title,
            "file": html_path.name,
            "rows": [_case_doc(row["refs"][0] if row["refs"] else "", row, index) for row in rows],
        }
        board["row_count"] = len(rows)
        board["matched_rows"] = sum(1 for item in board["rows"] if item["matched"])
        board["suggestion_rows"] = sum(
            1 for item in board["rows"] if not item["matched"] and item["suggestions"]
        )

    return {
        "version": 1,
        "source_db": db_path.name,
        "slots": [_slot_doc(slot) for slot in slots],
        "board": board,
        "cases": [
            _case_doc(name, row, index) for name, row in CONSTRUCTED
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--html", type=Path, default=DEFAULT_HTML)
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--no-board", action="store_true", help="不读真实 HTML")
    args = parser.parse_args()

    if not args.db.exists():
        raise SystemExit(
            f"找不到库存库 {args.db}；先把电脑上的 data/stock.db 放好，或用 --db 指定"
        )
    data = build(args.db, None if args.no_board else args.html)
    text = json.dumps(data, ensure_ascii=False, sort_keys=True, indent=1) + "\n"
    args.out.write_text(text, encoding="utf-8", newline="\n")
    board = data["board"]
    print(
        f"写入 {args.out}：{len(data['slots'])} 个库位、"
        f"{len(data['cases'])} 条构造用例、"
        f"{board.get('row_count', 0)} 条真实 BOM 行（匹配 {board.get('matched_rows', 0)}，"
        f"有候选 {board.get('suggestion_rows', 0)}）"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
