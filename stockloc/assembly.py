"""装配台：一块板从备料到焊完的进度，和「这次要用哪些元件盒」。

分两半：

* **进度**（哪些步已经做完）存在板子档案里（``bom_boards.assembly_json``），
  跟着板子快照一起进同步 —— 换台电脑、手机上看到的是同一份，断网也在。
* **数字**（齐套几行、缺什么、要几个盒子）每次现算，不落盘：库存一变，
  列表跟着变，不会显示上次的旧数字。

这里只有纯逻辑（不依赖 Qt），页面上一步一个卡片，数字和状态都由
:func:`plan_for` 算好后交给 ``ui/home_page.py`` 画。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime

from .bom import analyze, value_key
from .store import Slot, fmt_qty
from .weld import (
    InventoryIndex,
    norm_token,
    pkg_key,
    plain,
    row_board_pn,
    row_passive,
    rows_from_dicts,
)

# 四步的顺序就是它真正的流程：先把 BOM 备出来 → 缺口进「待购买」下单 →
# 到货进「待入库」上架 → 照着元件盒焊。四步记的是「做完了没」，
# 数字却是现算的（备料/待购买看缺口，待入库看成败，元件盒看库位）。
STEPS: tuple[tuple[str, str], ...] = (
    ("prepare", "备料"),
    ("buy", "待购买"),
    ("pending", "待入库"),
    ("boxes", "元件盒"),
    ("weld", "焊接"),
)
STEP_KEYS = tuple(key for key, _title in STEPS)
STEP_TITLES = dict(STEPS)

SAMPLE_CELLS = 6  # 每一步下面最多列几个料号 / 格位，多了就「+N」


# ---------------- 进度（写进板子档案） ----------------
def _stamp(now: datetime | None = None) -> str:
    return (now or datetime.now()).strftime("%Y-%m-%d %H:%M")


def clean_record(record: object) -> dict:
    """只留结构正确的字段：坏数据丢掉，不抛异常。

    ``marks`` 是「步 → 做完的时间」；``completed`` 是装配完成时间；
    ``qty`` 是这块板要焊几块（同一份 BOM 焊 3 块就填 3，需求数量跟着 ×3）。
    老版本 / 别的设备写进来的东西一律按这个形状读，读不出来的键直接不要。
    """
    if not isinstance(record, dict):
        return {}
    clean: dict = {}
    marks = record.get("marks")
    if isinstance(marks, dict):
        kept = {
            str(key): str(value)
            for key, value in marks.items()
            if key in STEP_KEYS and isinstance(value, str) and value
        }
        if kept:
            clean["marks"] = kept
    for name in ("completed", "updated"):
        text = record.get(name)
        if isinstance(text, str) and text:
            clean[name] = text
    qty = record.get("qty")
    if isinstance(qty, bool):
        qty = None
    if isinstance(qty, (int, float)) and float(qty) > 1:
        clean["qty"] = int(round(float(qty)))
    return clean


def board_qty(record: dict | None) -> int:
    """这块板要焊几块（1 = 就一块；老记录没写就当 1）。"""
    value = (record or {}).get("qty")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 1
    return max(1, int(round(float(value))))


def set_qty(record: dict, qty: int, now: datetime | None = None) -> dict:
    """改「要焊几块」；返回新记录。数量为 1 时不写这个键（老格式一样）。"""
    item = clean_record(record)
    count = max(1, int(qty or 1))
    if count > 1:
        item["qty"] = count
    else:
        item.pop("qty", None)
    item["updated"] = _stamp(now)
    return item


def parse(text: object) -> dict:
    """JSON 文本 / dict → 干净的进度记录。"""
    if isinstance(text, str):
        try:
            data = json.loads(text or "{}")
        except ValueError:
            return {}
    else:
        data = text
    return clean_record(data)


def dump(record: dict) -> str:
    """进度记录 → 规范化 JSON 文本（键排序，同步两边写出来的字节一致）。"""
    return json.dumps(clean_record(record), ensure_ascii=False, sort_keys=True)


def is_marked(record: dict, step: str) -> bool:
    return str(step) in (record.get("marks") or {})


def marked_at(record: dict, step: str) -> str:
    return str((record.get("marks") or {}).get(str(step), ""))


def set_mark(
    record: dict, step: str, on: bool, now: datetime | None = None
) -> dict:
    """打勾 / 取消某一步；返回新的记录（不改传进来的那份）。"""
    item = clean_record(record)
    marks = dict(item.get("marks") or {})
    if str(step) not in STEP_KEYS:
        return item
    if on:
        marks[str(step)] = _stamp(now)
    else:
        marks.pop(str(step), None)
    if marks:
        item["marks"] = marks
    else:
        item.pop("marks", None)
    item["updated"] = _stamp(now)
    return item


def mark_complete(record: dict, now: datetime | None = None) -> dict:
    """装配完成：四步一起打勾，并记下完成时间。"""
    stamp = _stamp(now)
    item = clean_record(record)
    item["marks"] = {key: stamp for key in STEP_KEYS}
    item["completed"] = stamp
    item["updated"] = stamp
    return item


def reset(_record: dict | None = None) -> dict:
    """装配重置：勾选和完成时间全部清掉（库存、档案、板子都不动）。

    「要焊几块」是设置不是进度，重置时留着（清完还能接着按同样的数量算）。
    """
    qty = board_qty(_record)
    return {"qty": qty} if qty > 1 else {}


def completed_at(record: dict) -> str:
    return str((record or {}).get("completed") or "")


def progress_count(record: dict) -> int:
    """做完了几步（0…4，不含「装配完成」这个总结）。"""
    marks = (record or {}).get("marks") or {}
    return sum(1 for key in STEP_KEYS if key in marks)


# ---------------- 现金算式 ----------------
@dataclass(frozen=True)
class Line:
    """一行物料：这块板要几颗、库里有多少、待入库有多少。"""

    pn: str
    need: float
    have: float = 0.0
    pending: float = 0.0
    refs: str = ""
    package: str = ""

    @property
    def covered(self) -> bool:
        """库存 + 待入库够不够这一行（够就是「不用再等料」）。"""
        return self.have + self.pending >= self.need - 1e-9

    @property
    def short(self) -> float:
        return max(0.0, round(self.need - self.have - self.pending, 6))

    @property
    def label(self) -> str:
        text = self.pn or "（未命名）"
        return f"{text} × {fmt_qty(self.need)}" if self.need else text


@dataclass(frozen=True)
class Cell:
    """元件盒里的一个格位：跳库位图 / 悬浮提示都要这三样。"""

    box_id: int
    row: int
    col: int
    label: str
    pn: str
    qty: float | None = None


@dataclass(frozen=True)
class BoxNeed:
    """这次焊接要用到的一个元件盒，以及要拿的那几格。"""

    box_id: int
    box: str
    cells: tuple[Cell, ...]

    @property
    def parts(self) -> int:
        return len({cell.pn for cell in self.cells if cell.pn})

    @property
    def text(self) -> str:
        return f"{len(self.cells)} 格 · {self.parts} 种料"

    def labels(self, limit: int = SAMPLE_CELLS) -> str:
        shown = [cell.label for cell in self.cells[:limit]]
        tail = f" 等 {len(self.cells)} 格" if len(self.cells) > limit else ""
        return "、".join(shown) + tail


@dataclass(frozen=True)
class StepView:
    """一步该显示什么：标题、一行数字、状态。

    ``auto`` 是「数字上已经达成」（有 BOM 行 / 料全齐），``marked`` 是人手动
    打的勾；``done`` 是两者取或 —— 自动达成的显示成绿灯，但按钮仍可「标完成」
    留个时间戳。
    """

    key: str
    title: str
    text: str
    detail: str
    done: bool
    auto: bool = False
    marked: bool = False


@dataclass
class Plan:
    """一块板的装配现状（现算，不落盘）。"""

    board_id: int = 0
    name: str = ""
    root: str = ""
    lines: list[Line] = field(default_factory=list)
    boxes: list[BoxNeed] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    kind: str = "bom"
    count: int = 1  # 这块板要焊几块（需求数量按它 ×N）
    missing: bool = False  # 这份档案里有没有可分析的 BOM 行（决定「备料」能不能跳）

    # ---- 数字 ----
    @property
    def parts(self) -> int:
        return len(self.lines)

    @property
    def pieces(self) -> float:
        return round(sum(line.need for line in self.lines), 6)

    @property
    def covered_lines(self) -> int:
        return sum(1 for line in self.lines if line.covered)

    @property
    def short_lines(self) -> int:
        return sum(1 for line in self.lines if not line.covered)

    @property
    def short(self) -> list[Line]:
        return [line for line in self.lines if not line.covered]

    @property
    def short_pieces(self) -> float:
        """缺口合计（不含库存/待入库已经够的）。"""
        return round(sum(line.short for line in self.short), 6)

    @property
    def short_names(self) -> list[str]:
        """缺口料号（同一料号只列一次）。"""
        seen: list[str] = []
        for line in self.short:
            if line.pn and line.pn not in seen:
                seen.append(line.pn)
        return seen

    @property
    def covered(self) -> list[Line]:
        return [line for line in self.lines if line.covered]

    @property
    def box_count(self) -> int:
        return len(self.boxes)

    @property
    def cell_count(self) -> int:
        return sum(len(box.cells) for box in self.boxes)

    @property
    def empty(self) -> bool:
        return not self.lines

    # ---- 状态 ----
    def auto_done(self, step: str) -> bool:
        """这一步「数字上已经做到」了吗。

        * 备料：这份档案里能算出 BOM 行，就算备出来了；
        * 待购买 / 待入库 / 元件盒 / 焊接：都要人动手，只有手动打勾才算
          （「加入待购买」「装配完成」会自动打勾，见 ``main_window``）。
        """
        if step == "prepare":
            return bool(self.lines)
        return False

    def done(self, record: dict, step: str) -> bool:
        return self.auto_done(step) or is_marked(record, step)

    def can_prepare(self) -> bool:
        """能不能跳去备料（有 BOM 行才跳；只有位号的焊接档案跳过去没意义）。"""
        return bool(self.lines) and not self.missing

    def steps(self, record: dict) -> list[StepView]:
        """五步的显示内容（顺序 = :data:`STEPS`）。"""
        out: list[StepView] = []
        for key, title in STEPS:
            auto = self.auto_done(key)
            marked = is_marked(record, key)
            out.append(
                StepView(
                    key=key,
                    title=title,
                    text=self._step_text(key),
                    detail=self._step_detail(key),
                    done=auto or marked,
                    auto=auto,
                    marked=marked,
                )
            )
        return out

    def _step_text(self, key: str) -> str:
        if self.empty:
            return "这份档案里没有可焊的物料行"
        if key == "prepare":
            text = f"需求 {self.parts} 行 · 齐套 {self.covered_lines}"
            if self.count > 1:
                text += f"（{self.count} 块板）"
            if self.short_lines:
                text += f" · 缺 {self.short_lines}"
            return text
        if key == "buy":
            if not self.short_lines:
                return "没有缺口，不用买"
            return (
                f"缺 {self.short_lines} 行 · {fmt_qty(self.short_pieces)} 颗要买"
            )
        if key == "pending":
            missing = [line for line in self.short if line.pending <= 0]
            if not missing:
                if not self.short_lines:
                    return "不用再等料，库存都够"
                return "缺口都在待入库，等上架进盒"
            pieces = sum(line.short - line.pending for line in missing)
            return (
                f"{len(missing)} 行还没到 · "
                f"{fmt_qty(round(pieces, 6))} 颗"
            )
        if key == "boxes":
            if not self.box_count:
                return "还没对上库位，去焊接页匹配一下"
            return f"需要 {self.box_count} 个盒子 · {self.cell_count} 个格位"
        if key == "weld":
            text = f"要焊 {self.parts} 行 · {fmt_qty(self.pieces)} 颗"
            if self.count > 1:
                text = f"要焊 {self.count} 块 · {self.parts} 行 · {fmt_qty(self.pieces)} 颗"
            return text
        return ""

    def _step_detail(self, key: str) -> str:
        if key == "prepare" and self.short_lines:
            names = self.short_names
            return "缺：" + "、".join(names[:3]) + (
                f" 等 {len(names)} 项" if len(names) > 3 else ""
            )
        if key == "buy" and self.short_lines:
            names = self.short_names
            return (
                "点击「↗」去备料页，确认后点「加入待购买」这一步会自动打勾："
                + "、".join(names[:3])
                + (f" 等 {len(names)} 项" if len(names) > 3 else "")
            )
        if key == "pending" and self.short_lines:
            missing = [line for line in self.short if line.pending <= 0]
            names = [pn for pn in (line.pn for line in missing) if pn]
            names = list(dict.fromkeys(names))
            if names:
                return "待入库里还没有：" + "、".join(names[:3]) + (
                    f" 等 {len(names)} 项" if len(names) > 3 else ""
                )
            return "缺口都已在待入库，去库位图入盒"
        if key == "boxes" and self.boxes:
            names = [box.box for box in self.boxes[:3]]
            tail = f" 等 {len(self.boxes)} 个" if len(self.boxes) > 3 else ""
            return "、".join(names) + tail
        if key == "weld" and self.boxes:
            return "对着元件位置表焊，勾「已焊接」会自动扣库存"
        return ""


def _pending_tokens(qty_map: dict[str, float]) -> dict[str, float]:
    """待入库清单再来一份按「归一料号」索引的，写法不同也能对上。"""
    tokens: dict[str, float] = {}
    for pn, qty in qty_map.items():
        token = norm_token(pn)
        if token:
            tokens[token] = tokens.get(token, 0.0) + float(qty or 0)
    return tokens


def _pending_for(pn: str, qty_map: dict[str, float], tokens: dict[str, float]) -> float:
    if not pn:
        return 0.0
    if pn in qty_map:
        return float(qty_map[pn] or 0)
    token = norm_token(pn)
    if token and token in tokens:
        return tokens[token]
    vk = value_key(pn)
    if vk is not None:
        for other, qty in qty_map.items():
            if value_key(other) == vk:
                return float(qty or 0)
    return 0.0


def _cells(slots) -> list[Cell]:
    seen: set[tuple[int, int, int]] = set()
    out: list[Cell] = []
    for slot in slots:
        if not isinstance(slot, Slot):
            continue
        key = (slot.box_id, slot.row, slot.col)
        if key in seen:
            continue
        seen.add(key)
        out.append(
            Cell(
                box_id=slot.box_id,
                row=slot.row,
                col=slot.col,
                label=slot.label,
                pn=slot.pn,
                qty=slot.qty,
            )
        )
    return out


def _group_boxes(lines: list[tuple[str, list[Slot]]]) -> list[BoxNeed]:
    """料号 → 库位格 → 按盒子归拢（盒子名排序，格位按编号排）。"""
    groups: dict[int, list[Cell]] = {}
    names: dict[int, str] = {}
    for _pn, slots in lines:
        for cell in _cells(slots):
            groups.setdefault(cell.box_id, []).append(cell)
            for slot in slots:
                if slot.box_id == cell.box_id:
                    names[cell.box_id] = slot.box
                    break
    boxes: list[BoxNeed] = []
    for box_id, cells in groups.items():
        unique: list[Cell] = []
        seen: set[tuple[int, int, int]] = set()
        for cell in cells:
            key = (cell.box_id, cell.row, cell.col)
            if key in seen:
                continue
            seen.add(key)
            unique.append(cell)
        unique.sort(key=lambda cell: (cell.row, cell.col))
        boxes.append(
            BoxNeed(
                box_id=box_id,
                box=names.get(box_id) or f"盒子 #{box_id}",
                cells=tuple(unique),
            )
        )
    boxes.sort(key=lambda box: box.box)
    return boxes


def _row_keys(item: dict) -> tuple[str, str, str, str]:
    """档案行 → 和 ``WeldRow`` 一样的行 token 键（用来把 child 认回来）。

    ``rows_from_dicts`` 会把位号/值/封装过一遍 ``plain()``，但不带 ``child``；
    这里按同样的规则重算一遍键，好把档案里存的料号挂回匹配出来的那几行。
    """
    refs = [str(ref) for ref in (item.get("refs") or [])]
    top = [str(ref) for ref in (item.get("top") or [])]
    bottom = [str(ref) for ref in (item.get("bottom") or [])]
    if not top and not bottom:
        top = refs
    return (
        ",".join(top) + "|" + ",".join(bottom),
        plain(item.get("value")),
        plain(item.get("model")),
        plain(item.get("footprint")),
    )


def _row_key(row) -> tuple[str, str, str, str]:
    return (
        ",".join(row.top_refs) + "|" + ",".join(row.bottom_refs),
        plain(row.value),
        plain(row.model),
        plain(row.footprint),
    )


def _weld_path(
    store,
    board,
    index: InventoryIndex | None = None,
    pending: dict[str, float] | None = None,
    tokens: dict[str, float] | None = None,
    count: int = 1,
) -> tuple[list[Line], list[BoxNeed], list[str], bool]:
    """焊接档案（带位号）：按参数/封装、型号匹配库存，拿到的就是这次要拿的格位。

    ``index`` / ``pending`` 可以传进来复用：首页一次算很多块板时只建一次库存索引
    （``InventoryIndex`` 要读全库，每块板重建一遍会很慢）。``count`` 是这块板焊几块：
    每行的需求 ×N，库存/待入库照原样算（缺口自然跟着放大）。
    """
    items = store.bom_board_items(board.id)
    rows = rows_from_dicts(items)
    if not rows:
        return [], [], ["这份档案没有位号，按 BOM 行算"], False
    # 位号 + 值 + 封装 → 档案里写的料号（child）：匹配不上库存时也能显示名字
    child_by_key = {_row_keys(item): str(item.get("child") or "") for item in items}
    index = index if index is not None else InventoryIndex.from_store(store)
    pending = pending if pending is not None else store.pending_qtys()
    tokens = tokens if tokens is not None else _pending_tokens(pending)
    lines: list[Line] = []
    box_lines: list[tuple[str, list[Slot]]] = []
    warnings: list[str] = []
    times = max(1, int(count or 1))
    for row in rows:
        slots, _note = index.match(row)
        pn = (
            child_by_key.get(_row_key(row), "")
            or row_board_pn(row)
            or plain(row.value)
            or plain(row.model)
        )
        need = float(row.usage) * times
        package = pkg_key(row.footprint) if row_passive(row) is not None else ""
        counted = [slot.qty for slot in slots if slot.qty is not None]
        have = round(sum(float(qty) for qty in counted), 6)
        line = Line(
            pn=pn,
            need=need,
            have=have,
            pending=_pending_for(pn, pending, tokens),
            refs="、".join(row.refs[:4]) + ("…" if len(row.refs) > 4 else ""),
            package=package,
        )
        lines.append(line)
        if slots:
            box_lines.append((pn, list(slots)))
    lines = [line for line in lines if line.pn or line.need]
    missing = [line for line in lines if not line.covered]
    if missing:
        warnings.append(f"{len(missing)} 行还没料")
    return lines, _group_boxes(box_lines), warnings, True


def _bom_path(
    store,
    board,
    parts: dict | None = None,
    stock: dict | None = None,
    locations: dict | None = None,
    uncounted: set | None = None,
    pending: dict[str, float] | None = None,
    tokens: dict[str, float] | None = None,
    count: int = 1,
) -> tuple[list[Line], list[BoxNeed], list[str], bool]:
    """只有父件/子件/用量的档案：走备料页那套分析，取它的需求行。

    ``parts`` / ``stock`` / ``locations`` / ``uncounted`` / ``pending`` 可以传进来
    复用：首页一次算很多块板时，这些全库快照只取一次。``count`` 是这块板焊几块
    （作为投入数量交给 :func:`analyze`）。
    """
    items = store.bom_board_items(board.id)
    children: dict[str, list[tuple[str, float]]] = {}
    parents: list[str] = []
    for item in items:
        parent = str(item.get("parent") or "").strip()
        child = str(item.get("child") or "").strip()
        if not child:
            continue
        parent = parent or (board.root or board.name or "").strip()
        if parent not in parents:
            parents.append(parent)
        children.setdefault(parent, []).append((child, float(item.get("qty") or 0)))
    if not children:
        return [], [], ["这份档案里没有 BOM 行"], False
    root = (board.root or "").strip()
    if root not in children:
        # 根件没有自己的父件行时，取第一个父件当根（备料页导入的档案大多如此）
        root = parents[0] if parents else ""
    if not root:
        return [], [], ["认不出根件料号"], False
    analysis = analyze(
        root=root,
        qty=float(max(1, int(count or 1))),
        children=children,
        parts=parts if parts is not None else store.part_map(),
        stock=stock if stock is not None else store.stock_map(),
        locations=locations if locations is not None else store.locations_map(),
        uncounted=uncounted if uncounted is not None else store.uncounted_set(),
    )
    pending = pending if pending is not None else store.pending_qtys()
    tokens = tokens if tokens is not None else _pending_tokens(pending)
    if locations is None:
        locations = store.locations_map()
    lines: list[Line] = []
    box_lines: list[tuple[str, list[Slot]]] = []
    for row in analysis.needs:
        pn = row.part_pn or row.pn
        line = Line(
            pn=pn or row.pn,
            need=float(row.need),
            have=float(row.stock),
            pending=_pending_for(row.pn, pending, tokens),
            refs="",
        )
        lines.append(line)
        slots = locations.get(pn) or locations.get(row.pn) or []
        if slots:
            box_lines.append((pn, list(slots)))
    return lines, _group_boxes(box_lines), list(analysis.warnings), True


def root_for(board) -> str:
    """这块板分析的根件料号：档案里记的就用它，没记就沿用档案名。"""
    return str(getattr(board, "root", "") or "").strip() or str(
        getattr(board, "name", "") or ""
    ).strip()


def has_bom_rows(store, board) -> bool:
    """这份档案里有没有可分析的父件/子件行（没有就不能跳备料页）。"""
    if board is None:
        return False
    return any(
        str(item.get("child") or "").strip()
        for item in store.bom_board_items(board.id)
        if str(item.get("parent") or "").strip()
    )


def plan_for(
    store, board, *, context: "Context | None" = None, record: dict | None = None
) -> Plan:
    """算一块板现在的装配现状；``board`` 是 ``store.BomBoard``。

    ``context`` 见 :func:`plans_for`：算多块板时共用一份全库快照。
    ``record`` 是这块板的装配进度（里面有「要焊几块」）；不给就现读一遍。
    """
    if board is None:
        return Plan()
    if record is None:
        record = (
            store.bom_board_assembly(board.id)
            if hasattr(store, "bom_board_assembly")
            else {}
        )
    count = board_qty(record)
    plan = Plan(
        board_id=int(getattr(board, "id", 0) or 0),
        name=str(getattr(board, "name", "") or ""),
        root=str(getattr(board, "root", "") or ""),
        kind=str(getattr(board, "kind", "") or "bom"),
        count=count,
    )
    items = store.bom_board_items(plan.board_id)
    has_refs = any(item.get("refs") for item in items)
    ctx = context if context is not None else Context(store)
    if has_refs:
        lines, boxes, warnings, ok = _weld_path(
            store,
            board,
            index=ctx.index,
            pending=ctx.pending,
            tokens=ctx.tokens,
            count=count,
        )
    else:
        lines, boxes, warnings, ok = _bom_path(
            store,
            board,
            parts=ctx.parts,
            stock=ctx.stock,
            locations=ctx.locations,
            uncounted=ctx.uncounted,
            pending=ctx.pending,
            tokens=ctx.tokens,
            count=count,
        )
    plan.lines = lines
    plan.boxes = boxes
    plan.warnings = warnings
    plan.missing = not ok
    return plan


class Context:

    __slots__ = (
        "index",
        "parts",
        "pending",
        "stock",
        "tokens",
        "uncounted",
        "locations",
    )

    def __init__(self, store):
        self.index = InventoryIndex.from_store(store)
        self.parts = store.part_map()
        self.stock = store.stock_map()
        self.locations = store.locations_map()
        self.uncounted = store.uncounted_set()
        self.pending = store.pending_qtys()
        self.tokens = _pending_tokens(self.pending)


def plans_for(store, boards, context: "Context | None" = None) -> list[Plan]:
    """一次算多块板（库存快照 / 匹配索引共用一份）。"""
    ctx = context if context is not None else Context(store)
    records = {
        board.id: store.bom_board_assembly(board.id) for board in boards
    }
    return [
        plan_for(store, board, context=ctx, record=records.get(board.id) or {})
        for board in boards
    ]


def latest_board(store, preferred_id: int = 0):
    """首页默认显示哪块板：上次选的还在就用它，否则最近导入的那块。"""
    if preferred_id:
        board = store.bom_board(int(preferred_id))
        if board is not None:
            return board
    boards = store.bom_boards()
    return boards[0] if boards else None


__all__ = [
    "BoxNeed",
    "Cell",
    "Context",
    "Line",
    "Plan",
    "SAMPLE_CELLS",
    "STEP_KEYS",
    "STEP_TITLES",
    "STEPS",
    "StepView",
    "board_qty",
    "clean_record",
    "completed_at",
    "dump",
    "has_bom_rows",
    "is_marked",
    "latest_board",
    "mark_complete",
    "marked_at",
    "parse",
    "plan_for",
    "plans_for",
    "progress_count",
    "reset",
    "root_for",
    "set_mark",
    "set_qty",
]
