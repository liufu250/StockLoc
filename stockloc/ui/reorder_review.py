"""AI 重排对照表：逐格确认后再移动。"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from ..bom import display_pn
from ..store import Box, Slot, cell_label
from .shortcuts import keys

C_MOVE = QColor("#1a7f37")
C_SKIP = QColor("#8b95a7")

COLUMNS = ("写入", "原格位", "料号", "名称 / 规格", "数量", "备注", "照片上的标签", "新格位")


@dataclass
class ReorderRow:
    src: tuple[int, int]
    dst: tuple[int, int] | None  # None = AI 没对上
    photo: str  # 照片上那一格的标签原文
    slot: Slot
    status: str = ""  # 「目标被占用」等不能移动的原因


def _label_key(label: str) -> tuple[int, ...]:
    numbers = [int(p) for p in label.replace("-", " ").split() if p.isdigit()]
    return tuple(numbers) if numbers else (10**9,)


class ReorderReviewDialog(QDialog):
    """显示「现在在哪 / 照片上是什么 / 应该去哪」，勾选要移动的格位。"""

    def __init__(self, box: Box, rows: list[ReorderRow], parent=None):
        super().__init__(parent)
        self.setWindowTitle("AI 重排对照表")
        self.resize(980, 560)
        self._moves: dict[tuple[int, int], tuple[int, int]] = {}

        rows = sorted(rows, key=lambda r: _label_key(r.slot.label))
        movable = [r for r in rows if r.status == "" and r.dst is not None and r.dst != r.src]

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        tip = QLabel(
            keys(
                "AI 按照片给出的对位结果：勾选的格位会把料号、数量、备注一起移到「新格位」；"
                "取消勾选就跳过。没对上的保持原位。确认后可 Ctrl+Z 撤销。"
            )
        )
        tip.setWordWrap(True)
        layout.addWidget(tip)

        self.summary = QLabel("")
        self.summary.setObjectName("hint")
        layout.addWidget(self.summary)

        table = QTableWidget(len(rows), len(COLUMNS), self)
        table.setHorizontalHeaderLabels(COLUMNS)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.setSelectionMode(QTableWidget.NoSelection)
        table.verticalHeader().setVisible(False)
        header = table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.Stretch)
        header.setSectionResizeMode(6, QHeaderView.Stretch)
        layout.addWidget(table, 1)

        for row_index, item in enumerate(rows):
            movable_row = item in movable
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            check.setCheckState(Qt.Checked if movable_row else Qt.Unchecked)
            if not movable_row:
                check.setFlags(Qt.ItemIsUserCheckable)
            table.setItem(row_index, 0, check)
            values = (
                item.slot.label,
                display_pn(item.slot.pn),
                " / ".join(
                    text
                    for text in (
                        item.slot.name,
                        " ".join(t for t in (item.slot.spec, item.slot.voltage) if t),
                    )
                    if text
                ),
                "" if item.slot.qty is None else f"{item.slot.qty:g}",
                item.slot.note,
                item.photo or "—",
            )
            for col, text in enumerate(values, start=1):
                cell = QTableWidgetItem(str(text))
                if not movable_row:
                    cell.setForeground(C_SKIP)
                table.setItem(row_index, col, cell)
            dst_label = (
                cell_label(item.dst[0], item.dst[1], box.cols, box.blocks)
                if item.dst
                else "没对上"
            )
            if item.dst == item.src:
                dst_label = f"{dst_label}（已在正确位置）"
            elif item.status:
                dst_label = f"{dst_label}（{item.status}）"
            dst_cell = QTableWidgetItem(dst_label)
            dst_cell.setForeground(C_MOVE if movable_row else C_SKIP)
            table.setItem(row_index, 7, dst_cell)
            check.setData(Qt.UserRole, item.src)
            check.setData(Qt.UserRole + 1, item.dst)

        table.resizeColumnToContents(4)
        table.resizeColumnToContents(5)

        buttons = QDialogButtonBox(self)
        self.apply_btn = buttons.addButton(f"写入 {len(movable)} 格", QDialogButtonBox.AcceptRole)
        buttons.addButton("取消", QDialogButtonBox.RejectRole)
        self.apply_btn.clicked.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        table.itemChanged.connect(self._update_summary)
        self._table = table
        self._movable = len(movable)
        self._update_summary()

    def _update_summary(self, _item=None) -> None:
        checked = 0
        for row in range(self._table.rowCount()):
            check = self._table.item(row, 0)
            if check is not None and check.checkState() == Qt.Checked:
                checked += 1
        self.apply_btn.setText(f"写入 {checked} 格")
        self.apply_btn.setEnabled(checked > 0)
        self.summary.setText(f"AI 对上 {self._movable} 个需要移动的格位，当前勾选 {checked} 个。")

    def accepted_moves(self) -> dict[tuple[int, int], tuple[int, int]]:
        """勾选且确实要移动的 {原格位: 新格位}。"""
        moves: dict[tuple[int, int], tuple[int, int]] = {}
        for row in range(self._table.rowCount()):
            check = self._table.item(row, 0)
            if check is None or check.checkState() != Qt.Checked:
                continue
            src = check.data(Qt.UserRole)
            dst = check.data(Qt.UserRole + 1)
            if src is not None and dst is not None and tuple(src) != tuple(dst):
                moves[tuple(src)] = tuple(dst)
        return moves
