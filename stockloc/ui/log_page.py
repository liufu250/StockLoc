"""库存变动记录：按「一次」折叠成一行，展开看逐条明细，整批撤销。"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QWidget,
)

from ..bom import display_pn
from ..history_batch import Batch, batch_refs, group_history, summarize
from ..store import Store, fmt_qty
from . import theme
from .panels import Toolbar, page_layout

HISTORY_LIMIT = 5000  # 一次读够（列表分批渲染，滚到底再要下一批）
PAGE_ROWS = 100  # 每批画多少行


def _delta(entry: dict) -> float:
    old, new = entry.get("old_qty"), entry.get("new_qty")
    if old is None and new is None:
        return 0.0
    if old is None:
        return float(new or 0)
    if new is None:
        return -float(old or 0)
    return float(new) - float(old)


def _signed(value: float) -> str:
    value = float(value or 0)
    if abs(value) < 1e-9:
        return "±0"
    return ("+" if value > 0 else "−") + fmt_qty(abs(value))


def _matches(entry: dict, keyword: str) -> bool:
    for key in ("pn", "name", "box", "label", "action"):
        if keyword in str(entry.get(key) or "").lower():
            return True
    return False


@dataclass
class _ViewBatch:
    """页面上的一行批次：batch 是完整数据，hits 是当前筛选下要显示的明细。"""

    batch: Batch
    hits: list[dict]
    filtered: bool
    undone: int
    undoable: bool

    @property
    def all_undone(self) -> bool:
        return self.undone >= len(self.batch.items)


class StockLogPage(QWidget):
    dataChanged = Signal()
    locateRequested = Signal(int, int, int)

    def __init__(self, store: Store, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self._rows: list[dict] = []
        self._view: list[_ViewBatch] = []
        self._total_batches = 0
        self._rendered = 0
        self._keyword = ""

        title = QLabel("库存变动记录")
        title.setObjectName("section")
        hint = QLabel(
            "格位数量或料号变动都记在这里：入库录入、编辑格位、焊接扣减/恢复、删格、换料号。\n"
            "同一批次的变动折叠成一行，点行前的箭头展开看逐条明细；展开后右上「撤销这一批」"
            "把整批反向写回库存，只留一条合并的撤销记录，这一批标记为「已撤销」，不能再撤第二次。"
            "搜索框按位号 / 料号 / 名称 / 盒子 / 格位 / 操作找批次，命中会自动展开并高亮那条明细。"
            "双击明细行跳到库位图对应格子。"
        )
        hint.setObjectName("hint")
        hint.setWordWrap(True)

        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索位号 / 料号 / 名称 / 盒子 / 格位 / 操作")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._debounce)

        self.refresh_btn = QPushButton("刷新")
        self.refresh_btn.clicked.connect(self.refresh)

        top = Toolbar()
        top.add(self.search, 1)
        top.add(self.refresh_btn)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(1)
        self.tree.setHeaderHidden(True)
        self.tree.setRootIsDecorated(True)
        self.tree.setItemsExpandable(True)
        self.tree.setExpandsOnDoubleClick(False)
        self.tree.setAlternatingRowColors(True)
        self.tree.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tree.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tree.setEditTriggers(QAbstractItemView.NoEditTriggers)
        # 展开后的「撤销这一批」按钮比文字行高，行高不能统一
        self.tree.setUniformRowHeights(False)
        self.tree.setIndentation(18)
        self.tree.setTextElideMode(Qt.ElideRight)
        self.tree.doubleClicked.connect(self._locate)
        self.tree.itemExpanded.connect(self._on_expanded)
        self.tree.verticalScrollBar().valueChanged.connect(self._on_scroll)

        self.status = QLabel("")
        self.status.setObjectName("hint")
        self.status.setWordWrap(True)

        layout = page_layout(self)
        layout.addWidget(title)
        layout.addWidget(hint)
        layout.addWidget(top)
        layout.addWidget(self.tree, 1)
        layout.addWidget(self.status)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(120)
        self._timer.timeout.connect(self.refresh)

        self.refresh()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()

    def _debounce(self) -> None:
        self._timer.start()

    # ---------------- 加载 / 筛选 / 分页 ----------------
    def refresh(self) -> None:
        self._keyword = self.search.text().strip()
        self._rows = self.store.stock_log("", limit=HISTORY_LIMIT)
        batches = group_history(self._rows)
        self._total_batches = len(batches)
        self._view = self._build_view(batches, self._keyword)
        self._rendered = 0
        self.tree.setUpdatesEnabled(False)
        self.tree.clear()
        self.tree.setUpdatesEnabled(True)
        self._load_more()
        self._update_status()

    def _build_view(self, batches: list[Batch], keyword: str) -> list[_ViewBatch]:
        kw = keyword.lower()
        view: list[_ViewBatch] = []
        for batch in batches:
            # stock_log 新的在前；明细按时间正序看着顺
            items = sorted(
                batch.items,
                key=lambda item: (str(item.get("ts") or ""), int(item.get("id") or 0)),
            )
            if kw:
                # batch_refs 让位号命中整批；行内字段再补充料号 / 名称 / 盒子 / 格位
                refs = [ref.lower() for ref in batch_refs(batch)]
                batch_hit = bool(batch.board and kw in batch.board.lower()) or any(
                    kw in ref for ref in refs
                )
                hits = [item for item in items if _matches(item, kw)]
                if batch_hit and not hits:
                    hits = list(items)
                if not hits:
                    continue
            else:
                hits = items
            undone = sum(1 for item in items if item.get("undone"))
            undoable = undone < len(items) and any(
                item.get("before_json") or item.get("after_json") for item in items
            )
            view.append(
                _ViewBatch(
                    batch=batch,
                    hits=hits,
                    filtered=bool(kw) and len(hits) < len(items),
                    undone=undone,
                    undoable=undoable,
                )
            )
        return view

    def _load_more(self) -> None:
        """再画一批（最多 PAGE_ROWS 行）；滚到底时由滚动条触发。"""
        if self._rendered >= len(self._view):
            return
        rows = 0
        start = self.tree.topLevelItemCount()
        self.tree.setUpdatesEnabled(False)
        while self._rendered < len(self._view) and rows < PAGE_ROWS:
            vb = self._view[self._rendered]
            self.tree.addTopLevelItem(self._batch_item(vb))
            self._rendered += 1
            rows += max(1, len(vb.hits))
        self.tree.setUpdatesEnabled(True)
        if self._keyword:
            for index in range(start, self.tree.topLevelItemCount()):
                item = self.tree.topLevelItem(index)
                if not item.isExpanded():
                    item.setExpanded(True)
        self._update_status()

    def _on_scroll(self, value: int) -> None:
        bar = self.tree.verticalScrollBar()
        if bar.maximum() > 0 and value >= bar.maximum() - 2:
            self._load_more()

    def _update_status(self) -> None:
        text = f"{len(self._rows)} 条变动 · {len(self._view)} 次"
        if len(self._view) != self._total_batches:
            text += "（筛选后）"
        if self._rendered < len(self._view):
            text += f" · 已显示 {self._rendered} 次，滚到底继续加载"
        undone = sum(1 for entry in self._rows if entry.get("undone"))
        if undone:
            text += f" · 其中 {undone} 条已撤销"
        self.status.setText(text)

    # ---------------- 行 ----------------
    def _batch_text(self, vb: _ViewBatch) -> str:
        if vb.filtered:
            text = f"{vb.batch.board or '—'} · 命中 {len(vb.hits)} 处"
        else:
            text = summarize(vb.batch)
        if vb.all_undone:
            text += " · 已撤销"
        elif vb.undone:
            text += f" · {vb.undone}/{len(vb.batch.items)} 已撤销"
        return text

    def _batch_item(self, vb: _ViewBatch) -> QTreeWidgetItem:
        item = QTreeWidgetItem([self._batch_text(vb)])
        item.setData(0, Qt.UserRole, vb)
        item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        # 明细展开时才建，先给个箭头
        item.setChildIndicatorPolicy(
            QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator
        )
        bold = QFont(self.font())
        bold.setBold(True)
        item.setFont(0, bold)
        item.setForeground(
            0, QColor(theme.TEXT_FAINT if vb.all_undone else theme.TEXT_MUTED)
        )
        item.setBackground(0, QColor(theme.SURFACE_SOFT))
        refs = batch_refs(vb.batch)
        first = vb.batch.items[0] if vb.batch.items else {}
        tooltip = (
            f"{len(vb.batch.items)} 条明细 · {vb.batch.started_at or '—'}"
            f"\n操作：{first.get('action') or '—'}"
        )
        if refs:
            tooltip += "\n位号：" + "、".join(refs[:16]) + ("…" if len(refs) > 16 else "")
        tooltip += "\n点箭头展开；展开后右上可整批撤销。"
        item.setToolTip(0, tooltip)
        return item

    def _on_expanded(self, item: QTreeWidgetItem) -> None:
        self._fill_children(item)

    def _fill_children(self, item: QTreeWidgetItem) -> None:
        """展开单批时才建明细行。"""
        vb = item.data(0, Qt.UserRole)
        if not isinstance(vb, _ViewBatch) or item.childCount():
            return
        self.tree.setUpdatesEnabled(False)
        action_row = QTreeWidgetItem([""])
        action_row.setFlags(Qt.ItemIsEnabled)
        action_row.setSizeHint(0, QSize(0, 34))
        item.addChild(action_row)
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(8, 2, 12, 2)
        row.setSpacing(8)
        row.addStretch(1)
        if vb.undoable:
            button = QPushButton("撤销这一批")
            button.setObjectName("danger")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFixedHeight(26)
            button.clicked.connect(lambda _=False, batch=vb: self._undo_batch(batch))
            row.addWidget(button)
        else:
            note = QLabel("已撤销" if vb.undone else "合并撤销记录，不能再撤销")
            note.setObjectName("hint")
            row.addWidget(note)
        self.tree.setItemWidget(action_row, 0, holder)
        for entry in vb.hits:
            item.addChild(self._entry_item(entry, bool(self._keyword)))
        self.tree.setUpdatesEnabled(True)

    def _entry_text(self, entry: dict) -> str:
        if not entry.get("before_json") and not entry.get("after_json"):
            # 多格撤销合并成的一条汇总记录
            return (
                f"合并撤销 · {entry.get('label') or '—'} · "
                f"{_signed(_delta(entry))} 个"
            )
        ref = str(entry.get("label") or "—")
        pn = display_pn(entry.get("pn") or "") or "—"
        box = str(entry.get("box") or "—")
        text = f"{ref} · {pn} · {box} · {_signed(_delta(entry))}"
        if entry.get("undone"):
            text += " · 已撤销"
        return text

    def _entry_tooltip(self, entry: dict) -> str:
        old, new = entry.get("old_qty"), entry.get("new_qty")
        old_text = "空" if entry.get("old_empty") else fmt_qty(old)
        new_text = "空" if entry.get("new_empty") else fmt_qty(new)
        lines = [
            f"{entry.get('ts') or '—'} · {entry.get('action') or '—'}",
            f"{display_pn(entry.get('pn') or '')}  {entry.get('name') or ''}".strip(),
            f"{entry.get('box') or '—'} · 格位 {entry.get('label') or '—'}",
            f"数量 {old_text} → {new_text}",
        ]
        if entry.get("old_pn") and entry.get("old_pn") != entry.get("pn"):
            lines.append(f"原料号 {display_pn(entry.get('old_pn') or '')}")
        return "\n".join(lines)

    def _entry_item(self, entry: dict, highlight: bool) -> QTreeWidgetItem:
        item = QTreeWidgetItem([self._entry_text(entry)])
        item.setData(0, Qt.UserRole, entry)
        item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        item.setToolTip(0, self._entry_tooltip(entry))
        if entry.get("undone"):
            item.setForeground(0, QColor(theme.TEXT_FAINT))
        if highlight:
            item.setBackground(0, QColor(theme.ACCENT_SOFT))
            bold = QFont(self.font())
            bold.setBold(True)
            item.setFont(0, bold)
        return item

    # ---------------- 整批撤销 ----------------
    def _undo_batch(self, vb: _ViewBatch) -> None:
        targets = [item for item in vb.batch.items if not item.get("undone")]
        if not targets or not vb.undoable:
            self.status.setText("这一批已经撤销过了。")
            return
        if not self._confirm_undo(vb, targets):
            return
        ids = [int(item["id"]) for item in targets if item.get("id") is not None]
        restored, skipped = self.store.undo_stock_rows(ids)
        self.refresh()
        if restored:
            suffix = f"，{skipped} 条因格位之后又被改过而跳过" if skipped else ""
            self.status.setText(
                f"已恢复 {restored} 个格位{suffix}；这一批已标记为「已撤销」。"
            )
            self.dataChanged.emit()
        else:
            self.status.setText(
                "没有可恢复的格位："
                + ("格位之后又被改过。" if skipped else "这些变动已经撤销过了。")
            )

    def _confirm_undo(self, vb: _ViewBatch, targets: list[dict]) -> bool:
        net = sum(_delta(item) for item in targets)
        text = (
            f"撤销「{vb.batch.board or '—'}」这一批的 {len(targets)} 条变动？\n"
            f"影响 {len(targets)} 处，净数量 {_signed(net)} 个；"
            f"撤销后这些格位回到变动前。\n"
            "只写一条合并的撤销记录，这一批标记为「已撤销」，不能再撤销第二次。"
        )
        return QMessageBox.question(self, "撤销这一批", text) == QMessageBox.Yes

    def _locate(self, index) -> None:
        item = self.tree.itemFromIndex(index)
        if item is None:
            return
        if item.parent() is None:
            item.setExpanded(not item.isExpanded())
            return
        entry = item.data(0, Qt.UserRole)
        if not isinstance(entry, dict) or "box_id" not in entry:
            return
        box_id = int(entry["box_id"])
        if self.store.box(box_id) is None:
            self.status.setText("这个盒子已经删除，无法定位。")
            return
        self.locateRequested.emit(box_id, int(entry["row"]), int(entry["col"]))
