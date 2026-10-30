"""可拖选多格批量输入的表格基类，识图确认 / 待入库 / 入库订单共用。

- 拖选多格后直接打字、双击或 F2/回车开始编辑，回车或 Tab 填入同一列的所有所选格
- 点「小类」列弹出立创两级分类面板，一次套用到所选行，大类自动跟着变
- 点勾选列的勾选框，一次勾上 / 取消所选行
- Delete / Backspace 清空所选格
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemDelegate,
    QAbstractItemView,
    QInputDialog,
    QTableWidget,
    QTableWidgetSelectionRange,
)

from ..categories import MINOR_TO_MAJOR, OTHER_NAME, split_category
from .category_picker import show_category_popup


class BatchEditTable(QTableWidget):
    def __init__(self, rows: int, cols: int, parent=None):
        super().__init__(rows, cols, parent)
        self.fill_cols: tuple[int, ...] = ()
        self.clear_cols: tuple[int, ...] = ()
        self.category_col: int | None = None
        self.major_col: int | None = None
        self.check_col: int | None = None
        self._fill_cells: set[tuple[int, int]] = set()
        self._fill_text = ""
        self._press_cells: set[tuple[int, int]] = set()
        self._press_rows: set[int] = set()
        self._press_index: tuple[int, int] | None = None
        self._press_pos = None
        self._press_check = None
        self._category_popup = None
        self.itemChanged.connect(self._follow_major)

    # ---------------- 按下时记下选择 ----------------

    def mousePressEvent(self, event) -> None:
        # 点击会收起多选，先记下按下前的选择，批量填文本/设分类/勾选都要用。
        index = self.indexAt(event.position().toPoint())
        cells = {(i.row(), i.column()) for i in self.selectedIndexes()}
        if index.isValid() and (index.row(), index.column()) in cells:
            self._press_cells = cells
            self._press_rows = {row for row, _ in cells}
        else:
            self._press_cells = (
                {(index.row(), index.column())} if index.isValid() else set()
            )
            self._press_rows = {index.row()} if index.isValid() else set()
        self._press_index = (
            (index.row(), index.column()) if index.isValid() else None
        )
        self._press_pos = event.position().toPoint()
        self._press_check = None
        if (
            self.check_col is not None
            and index.isValid()
            and index.column() == self.check_col
        ):
            item = self.item(index.row(), self.check_col)
            if item is not None:
                self._press_check = item.checkState()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        index = self.indexAt(event.position().toPoint())
        pos = event.position().toPoint()
        moved = (
            self._press_pos is not None
            and (pos - self._press_pos).manhattanLength() > 5
        )
        same_cell = (
            self._press_index is not None
            and index.isValid()
            and (index.row(), index.column()) == self._press_index
        )
        # 勾选列：点一个勾选框，所选行一起勾上/取消。
        if (
            self.check_col is not None
            and self._press_check is not None
            and index.isValid()
            and index.column() == self.check_col
        ):
            item = self.item(index.row(), self.check_col)
            if item is not None and item.checkState() != self._press_check:
                rows = self._press_rows or {index.row()}
                for row in rows:
                    other = self.item(row, self.check_col)
                    if other is not None:
                        other.setCheckState(item.checkState())
                if len(rows) > 1:
                    # 批量切换后恢复多选，方便连续勾上/取消。
                    self.clearSelection()
                    for row in rows:
                        self.setRangeSelected(
                            QTableWidgetSelectionRange(
                                row, 0, row, self.columnCount() - 1
                            ),
                            True,
                        )
        self._press_check = None
        # 小类列：点一下弹出两级分类面板，套用到所选行。
        if (
            self.category_col is not None
            and same_cell
            and not moved
            and index.column() == self.category_col
        ):
            rows = sorted(self._press_rows or {index.row()})
            # 等这次鼠标释放处理完再弹，避免面板被同一次释放立即关掉。
            QTimer.singleShot(
                0,
                lambda row=index.row(), targets=rows: self._open_category(
                    row, targets
                ),
            )

    def mouseDoubleClickEvent(self, event) -> None:
        index = self.indexAt(event.position().toPoint())
        if not index.isValid():
            super().mouseDoubleClickEvent(event)
            return
        if self.category_col is not None and index.column() == self.category_col:
            rows = sorted(self._press_rows or {index.row()})
            QTimer.singleShot(
                0,
                lambda row=index.row(), targets=rows: self._open_category(
                    row, targets
                ),
            )
            event.accept()
            return
        if index.column() in self.fill_cols and len(self._press_cells) > 1:
            self._fill_cells = {
                (row, col) for row, col in self._press_cells if col == index.column()
            }
        super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event) -> None:
        if self.state() != QAbstractItemView.EditingState:
            key = event.key()
            if key in (Qt.Key_Delete, Qt.Key_Backspace):
                for i in self.selectedIndexes():
                    if i.column() not in self.clear_cols:
                        continue
                    item = self.item(i.row(), i.column())
                    if item is not None and item.text():
                        item.setText("")
                event.accept()
                return
            start_edit = (
                event.text().isprintable()
                and not event.modifiers()
                & (Qt.ControlModifier | Qt.AltModifier)
            ) or key in (Qt.Key_F2, Qt.Key_Return, Qt.Key_Enter)
            if start_edit:
                col = self.currentColumn()
                self._fill_cells = (
                    self._selection_in_col(col) if col in self.fill_cols else set()
                )
        super().keyPressEvent(event)

    def _selection_in_col(self, col: int) -> set[tuple[int, int]]:
        cells = {(i.row(), col) for i in self.selectedIndexes() if i.column() == col}
        return cells if len(cells) > 1 else set()

    # ---------------- 编辑结束后填入所选格 ----------------

    def commitData(self, editor) -> None:
        self._fill_text = editor.text() if hasattr(editor, "text") else ""
        super().commitData(editor)

    def closeEditor(self, editor, hint) -> None:
        cells, text = self._fill_cells, self._fill_text
        self._fill_cells, self._fill_text = set(), ""
        super().closeEditor(editor, hint)
        if cells and hint in (
            QAbstractItemDelegate.SubmitModelCache,
            QAbstractItemDelegate.EditNextItem,
            QAbstractItemDelegate.EditPreviousItem,
        ):
            for row, col in cells:
                item = self.item(row, col)
                if item is not None:
                    item.setText(text)

    # ---------------- 小类 / 大类 ----------------

    def _open_category(self, clicked_row: int, rows: list[int]) -> None:
        if self.category_col is None:
            return
        item = self.item(clicked_row, self.category_col)
        if item is None:
            return
        if self._category_popup is not None:
            self._category_popup.close()
            self._category_popup.deleteLater()
            self._category_popup = None
        rect = self.visualItemRect(item)
        pos = self.viewport().mapToGlobal(rect.bottomLeft())
        self._category_popup = show_category_popup(
            self,
            item.text().strip(),
            pos,
            lambda name, target_rows=rows, target_row=clicked_row: self._set_category(
                target_rows, name, target_row
            ),
        )

    def _set_category(
        self, rows: list[int], name: str, initial_row: int
    ) -> None:
        popup = self._category_popup
        self._category_popup = None
        if popup is not None:
            popup.close()
            popup.deleteLater()
        if name == OTHER_NAME:
            item = self.item(initial_row, self.category_col)
            current = item.text().strip() if item is not None else ""
            initial = current if current and current not in MINOR_TO_MAJOR else ""
            text, ok = QInputDialog.getText(
                self,
                "其他小类",
                "输入自定义小类名称：",
                text=initial,
            )
            if not ok:
                return
            name = text.strip()
            if not name:
                return
        for row in rows:
            item = self.item(row, self.category_col)
            if item is not None:
                item.setText(name)

    def _follow_major(self, item) -> None:
        if self.major_col is None or item.column() != self.category_col:
            return
        text = item.text().strip()
        major = split_category(text)[0] if text else ""
        major_item = self.item(item.row(), self.major_col)
        if major_item is not None:
            major_item.setText(major)
