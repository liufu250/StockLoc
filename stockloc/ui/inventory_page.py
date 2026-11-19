"""库存查询页面：按料号 / 名称 / 盒子 / 格位查位置，表头按列筛选（xlsx 式）。"""

from __future__ import annotations

import re

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..bom import display_pn
from ..categories import NAME_PRESETS, category_text
from ..store import Slot, Store, fmt_qty
from . import theme
from .category_picker import show_category_filter_popup
from .panels import Toolbar, page_layout

CELL_RE = re.compile(r"^\d{1,3}-\d{1,3}$")

BLANK_TEXT = "(空白)"

CATEGORY_COL = 1
_TREE_VALUES = {category_text(name) for name in NAME_PRESETS}


class FilterHeader(QHeaderView):
    """列标题即筛选入口：点标题打开列筛选，被筛选的列箭头变蓝。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(Qt.Horizontal, parent)
        self.filtered: set[int] = set()

    def paintSection(self, painter, rect, index) -> None:
        super().paintSection(painter, rect, index)
        painter.save()
        painter.setPen(
            QColor(theme.ACCENT if index in self.filtered else theme.TEXT_FAINT)
        )
        font = QFont(self.font())
        font.setPixelSize(9)
        painter.setFont(font)
        painter.drawText(
            rect.adjusted(0, 0, -6, 0), Qt.AlignVCenter | Qt.AlignRight, "▼"
        )
        painter.restore()

def _value_sort(text: str):
    """值清单排序：数字在前按数值排，文本按字典序，空白最后。"""
    if not text:
        return (2, 0.0, "")
    try:
        return (0, float(text), "")
    except ValueError:
        return (1, 0.0, text)


class ValueFilterPopup(QFrame):
    """xlsx 式列筛选面板：值清单勾选 + 全选 + 确定 / 清除筛选 / 取消。"""

    applied = Signal(object)  # set[str] | None

    def __init__(
        self,
        values: list[str],
        selected: set[str] | None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setWindowFlags(Qt.Popup | Qt.FramelessWindowHint)
        self.setObjectName("valueFilterPopup")
        self.setFrameShape(QFrame.NoFrame)
        self._total = len(values)
        self.setStyleSheet(
            f"""
            QFrame#valueFilterPopup {{
                background: {theme.SURFACE};
                border: 1px solid {theme.BORDER_STRONG};
                border-radius: {theme.RADIUS}px;
            }}
            QLineEdit {{
                border: 1px solid {theme.BORDER_STRONG};
                border-radius: {theme.RADIUS_SM}px;
                padding: 5px 9px;
                background: {theme.SURFACE};
            }}
            QListWidget {{
                border: 1px solid {theme.BORDER};
                border-radius: {theme.RADIUS_SM}px;
                outline: none;
                background: {theme.SURFACE};
            }}
            QListWidget::item {{ padding: 4px 6px; border-radius: 5px; }}
            QListWidget::item:hover {{ background: {theme.SURFACE_HOVER}; }}
            QCheckBox {{ color: {theme.TEXT}; padding: 2px; }}
            QPushButton {{
                border: 1px solid {theme.BORDER_STRONG};
                border-radius: {theme.RADIUS_SM}px;
                padding: 6px 14px;
                background: {theme.SURFACE};
                color: {theme.TEXT};
            }}
            QPushButton:hover {{
                background: {theme.SURFACE_HOVER};
                border-color: {theme.ACCENT_LINE};
            }}
            QPushButton#accent {{
                background: {theme.ACCENT};
                color: #ffffff;
                border: none;
            }}
            QPushButton#accent:hover {{ background: {theme.ACCENT_HOVER}; }}
            """
        )

        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索值")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter_items)

        all_checked = selected is None or all(v in selected for v in values)
        self.select_all = QCheckBox(f"全选（{self._total} 项）")
        self.select_all.setChecked(all_checked)
        self.select_all.stateChanged.connect(self._toggle_all)

        self.listw = QListWidget()
        self.listw.setMinimumHeight(140)
        for value in values:
            item = QListWidgetItem(value if value else BLANK_TEXT)
            item.setData(Qt.UserRole, value)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(
                Qt.Checked
                if (selected is None or value in selected)
                else Qt.Unchecked
            )
            self.listw.addItem(item)
        self.listw.itemChanged.connect(self._sync_select_all)

        ok = QPushButton("确定")
        ok.setObjectName("accent")
        ok.clicked.connect(self._confirm)
        clear = QPushButton("清除筛选")
        clear.clicked.connect(self._clear)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.close)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch(1)
        buttons.addWidget(clear)
        buttons.addWidget(cancel)
        buttons.addWidget(ok)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        layout.addWidget(self.search)
        layout.addWidget(self.select_all)
        layout.addWidget(self.listw, 1)
        layout.addLayout(buttons)
        self.setFixedWidth(280)
        self.resize(280, min(self.sizeHint().height(), 420))

    def _toggle_all(self, state: int) -> None:
        checked = state == Qt.Checked
        self.listw.blockSignals(True)
        for i in range(self.listw.count()):
            self.listw.item(i).setCheckState(Qt.Checked if checked else Qt.Unchecked)
        self.listw.blockSignals(False)

    def _sync_select_all(self) -> None:
        total = self.listw.count()
        checked = sum(
            1
            for i in range(total)
            if self.listw.item(i).checkState() == Qt.Checked
        )
        self.select_all.blockSignals(True)
        self.select_all.setChecked(total > 0 and checked == total)
        self.select_all.blockSignals(False)

    def _filter_items(self, text: str) -> None:
        needle = text.strip().lower()
        for i in range(self.listw.count()):
            item = self.listw.item(i)
            value = item.data(Qt.UserRole)
            item.setHidden(bool(needle) and needle not in value.lower())

    def _confirm(self) -> None:
        selected = {
            self.listw.item(i).data(Qt.UserRole)
            for i in range(self.listw.count())
            if self.listw.item(i).checkState() == Qt.Checked
        }
        self.applied.emit(None if len(selected) == self._total else selected)
        self.close()

    def _clear(self) -> None:
        self.applied.emit(None)
        self.close()


class InventoryPage(QWidget):
    locateRequested = Signal(int, int, int)

    def __init__(self, store: Store, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self._rows: list[Slot] = []
        self.col_filters: dict[int, set[str]] = {}
        self._popup: ValueFilterPopup | None = None

        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索料号 / 名称（大类/小类）/ 盒子 / 备注，或直接输格位（如 1-7）")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._debounce)

        self.summary = QLabel("")
        self.summary.setObjectName("hint")

        self.lcsc_btn = QPushButton("批量补 LCSC")
        self.lcsc_btn.clicked.connect(self._open_lcsc_backfill)

        top = Toolbar()
        top.add(self.search, 1)
        top.add(self.summary)
        top.stretch()
        top.add(self.lcsc_btn)

        self.table = QTableWidget(0, 11)
        self.table.setHorizontalHeader(FilterHeader(self.table))
        self.table.setHorizontalHeaderLabels(
            [
                "料号",
                "名称",
                "数量",
                "单位",
                "封装",
                "耐压",
                "立创编号",
                "盒子",
                "格位",
                "序号",
                "备注",
            ]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(30)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.doubleClicked.connect(self._locate)
        header = self.table.horizontalHeader()
        header.setHighlightSections(False)
        header.setSectionsClickable(True)
        header.sectionClicked.connect(self._open_filter)
        for col, width in (
            (0, 170),
            (2, 70),
            (3, 45),
            (4, 80),
            (5, 60),
            (6, 85),
            (7, 140),
            (8, 60),
            (9, 50),
            (10, 180),
        ):
            header.setSectionResizeMode(col, QHeaderView.Interactive)
            self.table.setColumnWidth(col, width)
        header.setSectionResizeMode(1, QHeaderView.Stretch)

        layout = page_layout(self)
        layout.addWidget(top)
        layout.addWidget(self.table, 1)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(120)
        self._timer.timeout.connect(self.refresh)

        self.refresh()

    def _debounce(self) -> None:
        self._timer.start()

    def _open_lcsc_backfill(self) -> None:
        from .lcsc_backfill_dialog import LcscBackfillDialog

        dialog = LcscBackfillDialog(self.store, self, on_written=self.refresh)
        dialog.exec()
        self.refresh()

    def _open_filter(self, col: int) -> None:
        if self._popup is not None:
            self._popup.close()
            self._popup.deleteLater()
        header = self.table.horizontalHeader()
        pos = header.mapToGlobal(
            QPoint(header.sectionViewportPosition(col), header.height() + 2)
        )
        if col == CATEGORY_COL:
            allowed = self.col_filters.get(col)
            checked = {
                name
                for name in NAME_PRESETS
                if allowed is not None and category_text(name) in allowed
            }
            custom = allowed is not None and bool(self._custom_values() & allowed)
            self._popup = show_category_filter_popup(
                self.table, checked, custom, pos, self._category_picked
            )
            return
        values = sorted(
            {self._cell_texts(s)[col] for s in self._keyword_slots()},
            key=_value_sort,
        )
        popup = ValueFilterPopup(
            values, self.col_filters.get(col), self.table
        )
        popup.applied.connect(
            lambda sel, c=col, p=popup: self._apply_filter(c, sel, p)
        )
        screen = QApplication.screenAt(pos) or QApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            x = min(
                max(area.left() + 8, pos.x()),
                area.right() - popup.width() - 8,
            )
            y = pos.y()
            if y + popup.height() > area.bottom() - 8:
                y = header.mapToGlobal(QPoint(0, 0)).y() - popup.height() - 2
                y = max(area.top() + 8, y)
            popup.move(x, y)
        else:
            popup.move(pos)
        self._popup = popup
        popup.show()

    def _apply_filter(self, col: int, allowed: set[str] | None, popup) -> None:
        self._popup = None
        popup.deleteLater()
        self._set_column_filter(col, allowed)

    def _custom_values(self) -> set[str]:
        """名称列里不在 454 小类目录中的显示值（自定义名称和未填名称）。"""
        return {
            self._cell_texts(s)[CATEGORY_COL]
            for s in self._keyword_slots()
            if self._cell_texts(s)[CATEGORY_COL] not in _TREE_VALUES
        }

    def _category_picked(self, result) -> None:
        if self._popup is not None:
            self._popup.deleteLater()
            self._popup = None
        if result is None:
            self._set_column_filter(CATEGORY_COL, None)
            return
        minors: set[str] = result["minors"]
        if not minors and not result["custom"]:
            self._set_column_filter(CATEGORY_COL, None)
            return
        allowed = {category_text(name) for name in minors}
        if result["custom"]:
            allowed |= self._custom_values()
        self._set_column_filter(CATEGORY_COL, allowed)

    def _set_column_filter(self, col: int, allowed: set[str] | None) -> None:
        if allowed is None:
            self.col_filters.pop(col, None)
        else:
            self.col_filters[col] = allowed
        header = self.table.horizontalHeader()
        header.filtered = set(self.col_filters)
        header.viewport().update()
        self.refresh()

    def _cell_texts(self, slot: Slot) -> list[str]:
        name_text = category_text(slot.name) if slot.name.strip() else ""
        return [
            display_pn(slot.pn),
            name_text,
            fmt_qty(slot.qty),
            slot.unit,
            slot.spec,
            slot.voltage,
            slot.lcsc,
            slot.box,
            slot.label,
            str(slot.number),
            slot.note,
        ]

    def _pass_filters(self, slot: Slot) -> bool:
        if not self.col_filters:
            return True
        texts = self._cell_texts(slot)
        return all(texts[col] in allowed for col, allowed in self.col_filters.items())

    def _keyword_slots(self) -> list[Slot]:
        keyword = self.search.text().strip().replace("Ω", "R").replace("ω", "R")
        is_cell = bool(CELL_RE.match(keyword))
        slots = self.store.search("" if is_cell else keyword)
        if is_cell:
            slots = [s for s in slots if s.label == keyword]
        elif keyword:
            needle = keyword.lower()
            matched = {(s.box_id, s.row, s.col) for s in slots}
            all_slots = self.store.search("")
            slots = [
                s
                for s in all_slots
                if (s.box_id, s.row, s.col) in matched
                or (
                    bool(s.name.strip())
                    and needle in category_text(s.name).lower()
                )
            ]
        return slots

    def refresh(self) -> None:
        slots = self._keyword_slots()
        if self.col_filters:
            slots = [s for s in slots if self._pass_filters(s)]

        self._rows = slots
        self.table.setUpdatesEnabled(False)
        self.table.setRowCount(len(slots))
        bold = QFont(self.font())
        bold.setBold(True)
        pos_color = QColor(theme.ACCENT)
        muted = QColor(theme.TEXT_FAINT)
        for i, slot in enumerate(slots):
            values = self._cell_texts(slot)
            name_text = values[1]
            tooltip = (
                f"{display_pn(slot.pn)}  {name_text}\n"
                f"{slot.box} · 格位 {slot.label} · 序号 {slot.number}"
            )
            extra = " · ".join(
                text
                for text in (
                    f"封装 {slot.spec}" if slot.spec else "",
                    f"耐压 {slot.voltage}" if slot.voltage else "",
                    f"立创 {slot.lcsc}" if slot.lcsc else "",
                )
                if text
            )
            if extra:
                tooltip += f"\n{extra}"
            if slot.note:
                tooltip += f"\n{slot.note}"
            for c, text in enumerate(values):
                item = QTableWidgetItem(text)
                if c == 2:
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                elif c in (3, 8, 9):
                    item.setTextAlignment(Qt.AlignCenter)
                if c == 0:
                    item.setFont(bold)
                if c == 2 and slot.qty is None:
                    item.setForeground(muted)
                if c == 8:
                    item.setForeground(pos_color)
                if c == 9:
                    item.setForeground(muted)
                item.setToolTip(tooltip)
                self.table.setItem(i, c, item)
        self.table.setUpdatesEnabled(True)

        total = sum(s.qty for s in slots if s.qty is not None)
        parts = len({s.pn for s in slots})
        counted = any(s.qty is not None for s in slots)
        total_text = fmt_qty(total) if slots and counted else "—"
        if self.search.text().strip() or self.col_filters:
            self.summary.setText(
                f"命中 {len(slots)} 格 · {parts} 种 · 合计 {total_text}"
            )
        else:
            self.summary.setText(
                f"共 {len(slots)} 格 · {parts} 种物料 · 合计 {total_text}"
            )

    def _locate(self, index) -> None:
        if 0 <= index.row() < len(self._rows):
            slot = self._rows[index.row()]
            self.locateRequested.emit(slot.box_id, slot.row, slot.col)
