"""库位图页面：盒子切换、照片、格子录入。"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QCursor, QKeySequence, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QMenu,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from PIL import Image, ImageOps

from ..ai_client import load_ai_settings
from ..bom import display_pn
from ..dialogs import BoxDialog, SlotDialog
from ..geometry import Quad, quad_bbox, quad_from_rect
from ..rectify import RectifyResult, rectify_photo
from ..store import Box, Slot, Store, cell_label, fmt_qty
from .ai_settings import AISettingsDialog
from .ai_thread import AIReorderThread, AIOcrThread
from .ocr_review import OcrReviewDialog
from .ocr_thread import OcrThread
from .panels import Toolbar, page_layout
from .quad_dialog import QuadDialog
from .raw_dialogs import AIFailureDialog, AIProgressDialog
from .reorder_review import ReorderReviewDialog, ReorderRow
from .shortcuts import keys
from .slotgrid import SlotGrid

MAP_HINT = keys(
    "单击选中 · 双击编辑 · 拖拽移动 · Ctrl+X/C/V 剪切/复制/粘贴 · Delete 删除 · "
    "Ctrl+Z/Y 撤销/重做 · 方向键移动 · 滚轮缩放 · 中键拖动平移　|　"
    "行列数和格子尺寸以盒子实际为准，可在「⋯ → 编辑盒子信息」里改"
)


@dataclass(frozen=True)
class SlotState:
    pn: str
    qty: float | None
    note: str
    spec: str
    voltage: str

    @classmethod
    def from_slot(cls, slot: Slot) -> "SlotState":
        return cls(slot.pn, slot.qty, slot.note, slot.spec, slot.voltage)


def _state_dict(state: SlotState | None) -> dict | None:
    if state is None:
        return None
    return {
        "pn": state.pn,
        "qty": state.qty,
        "note": state.note,
        "spec": state.spec,
        "voltage": state.voltage,
    }


@dataclass
class SlotChange:
    label: str
    cells: list[tuple[int, int, int, SlotState | None, SlotState | None]]


class BoxCombo(QComboBox):
    """盒子下拉：列表底部直接放「重命名」「删除」两个按钮。"""

    renameRequested = Signal()
    deleteRequested = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._popup: QFrame | None = None
        self._list: QListWidget | None = None
        self._rename_btn: QPushButton | None = None
        self._delete_btn: QPushButton | None = None
        self._ignore_show = False
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

    def eventFilter(self, obj, event) -> bool:
        if self._popup is None or not self._popup.isVisible():
            return super().eventFilter(obj, event)
        etype = event.type()
        if etype == QEvent.KeyPress and event.key() == Qt.Key_Escape:
            self._popup.hide()
            return True
        if etype == QEvent.MouseButtonPress and isinstance(obj, QWidget):
            if obj is self._popup or self._popup.isAncestorOf(obj):
                return super().eventFilter(obj, event)
            self._popup.hide()
            if obj is self or self.isAncestorOf(obj):
                self._ignore_show = True
                QTimer.singleShot(0, self._clear_ignore_show)
        return super().eventFilter(obj, event)

    def _clear_ignore_show(self) -> None:
        self._ignore_show = False

    def showPopup(self) -> None:
        if self._ignore_show or self.count() == 0:
            return
        if self._popup is not None and self._popup.isVisible():
            self._popup.hide()
            return
        if self._popup is None:
            self._build_popup()
        self._sync_items()

        self._popup.setFixedWidth(self.width())
        self._popup.adjustSize()
        pos = self.mapToGlobal(QPoint(0, self.height()))
        width, height = self._popup.width(), self._popup.height()
        x, y = pos.x(), pos.y()
        screen = self.screen().availableGeometry()
        if x + width > screen.right() + 1:
            x = max(screen.left(), screen.right() - width + 1)
        if y + height > screen.bottom() + 1:
            y = max(screen.top(), self.mapToGlobal(QPoint(0, 0)).y() - height)
        self._popup.move(x, y)
        self._popup.show()
        self._popup.raise_()
        if self._list is not None:
            self._list.setFocus()

    def hidePopup(self) -> None:
        if self._popup is not None:
            self._popup.hide()
        super().hidePopup()

    def _build_popup(self) -> None:
        popup = QFrame(self, Qt.Popup)
        popup.setObjectName("boxPopup")
        popup.setStyleSheet(
            "QFrame#boxPopup { background: #ffffff; border: 1px solid #e2e7ef;"
            " border-radius: 8px; }"
        )

        layout = QVBoxLayout(popup)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        lst = QListWidget(popup)
        lst.setFrameShape(QFrame.NoFrame)
        lst.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        lst.setTextElideMode(Qt.ElideRight)
        lst.setStyleSheet(
            "QListWidget { background: #ffffff; border: 0; outline: 0; }"
            "QListWidget::item { padding: 5px 8px; border-radius: 5px; }"
            "QListWidget::item:selected { background: #2f6fed; color: #ffffff; }"
        )
        layout.addWidget(lst)

        row = QHBoxLayout()
        row.setContentsMargins(2, 0, 2, 2)
        row.setSpacing(6)
        rename_btn = QPushButton("重命名", popup)
        delete_btn = QPushButton("删除", popup)
        delete_btn.setObjectName("danger")
        row.addWidget(rename_btn, 1)
        row.addWidget(delete_btn, 1)
        layout.addLayout(row)

        lst.currentRowChanged.connect(self._list_row_changed)
        rename_btn.clicked.connect(self._request_rename)
        delete_btn.clicked.connect(self._request_delete)

        self._popup = popup
        self._list = lst
        self._rename_btn = rename_btn
        self._delete_btn = delete_btn

    def _sync_items(self) -> None:
        if self._popup is None or self._list is None:
            return
        self._list.blockSignals(True)
        self._list.clear()
        for i in range(self.count()):
            self._list.addItem(self.itemText(i))
        self._list.setCurrentRow(self.currentIndex())
        self._list.blockSignals(False)

        rows = min(max(self.count(), 1), 8)
        self._list.setFixedHeight(rows * 30 + 4)
        self._popup.adjustSize()

    def _list_row_changed(self, row: int) -> None:
        if row >= 0 and row != self.currentIndex():
            self.setCurrentIndex(row)

    def _request_rename(self) -> None:
        if self._popup is not None:
            self._popup.hide()
        self.renameRequested.emit()

    def _request_delete(self) -> None:
        if self._popup is not None:
            self._popup.hide()
        self.deleteRequested.emit()


class MapPage(QWidget):
    dataChanged = Signal()

    def __init__(self, store: Store, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self._boxes: list[Box] = []
        self._slot_clip: Slot | None = None
        self._cut_from: tuple[int, int, int] | None = None
        self._undo_stack: list[SlotChange] = []
        self._redo_stack: list[SlotChange] = []
        self._ocr_thread: OcrThread | None = None
        self._ai_ocr_thread: AIOcrThread | None = None
        self._ocr_progress: QProgressDialog | None = None
        self._ai_progress: AIProgressDialog | None = None
        self._ocr_box: Box | None = None
        self._reorder_box: Box | None = None
        self._recognize_after_align = False

        self.new_btn = QPushButton("新建盒子")
        self.new_btn.setObjectName("accent")
        self.new_btn.clicked.connect(self.new_box)

        self.combo = BoxCombo()
        self.combo.setMinimumWidth(230)
        self.combo.currentIndexChanged.connect(self._on_combo)
        self.combo.renameRequested.connect(self.rename_box)
        self.combo.deleteRequested.connect(self.delete_box)

        self.meta = QLabel("")
        self.meta.setObjectName("hint")

        self.offline_btn = QPushButton("离线识图")
        self.offline_btn.setToolTip("用本地系统 OCR（Windows OCR / macOS Vision）按网格识别，不需要 AI")
        self.offline_btn.clicked.connect(self.offline_recognize)

        self.photo_btn = QPushButton("AI 识图")
        self.photo_btn.setToolTip("先自动纠正照片，再交给 AI 读每格元件值")
        self.photo_btn.clicked.connect(self.ai_recognize)

        self.reorder_btn = QPushButton("AI 重排")
        self.reorder_btn.setToolTip(
            keys("AI 按照片把被打乱的格位对回正确位置；先出对照表逐格确认再写入，可 Ctrl+Z 撤销")
        )
        self.reorder_btn.clicked.connect(self.ai_reorder)

        self.delete_photo_btn = QPushButton("删除图片")
        self.delete_photo_btn.setObjectName("danger")
        self.delete_photo_btn.setToolTip(
            "删除这个盒子的照片，只保留格位数据；删除后按单格尺寸横平竖直显示"
        )
        self.delete_photo_btn.clicked.connect(self.remove_photo)

        self.think_combo = QComboBox()
        self.think_combo.addItem("思考:关", "off")
        self.think_combo.addItem("思考:低", "low")
        self.think_combo.addItem("思考:高", "high")
        self.think_combo.setFixedWidth(96)
        self.think_combo.setToolTip(
            "AI 识图的思考等级。关最省 token；低适合复杂/模糊标签；"
            "高最准，但输出 token 会明显增加。和「AI 设置」里的思考等级是同一项，选择会记住。"
        )
        saved_think = str(QSettings("stockloc", "ai").value("thinking", "off") or "off")
        if saved_think not in ("off", "low", "high"):
            saved_think = "off"
        self.think_combo.setCurrentIndex(max(0, self.think_combo.findData(saved_think)))
        self.think_combo.currentIndexChanged.connect(self._thinking_changed)

        self.ai_settings_btn = QPushButton("AI 设置")
        self.ai_settings_btn.setToolTip("配置 AI 接口地址、API Key 和模型")
        self.ai_settings_btn.clicked.connect(self.ai_settings)

        self.more_btn = QToolButton()
        self.more_btn.setObjectName("menuButton")
        self.more_btn.setText("⋯")
        self.more_btn.setToolTip("更多：识图设置、照片纠正、缩放、盒子信息")
        self.more_btn.setFixedWidth(40)
        self.more_btn.setPopupMode(QToolButton.InstantPopup)
        menu = QMenu(self.more_btn)
        menu.addAction("AI 识图设置…", self.ai_settings)
        menu.addAction("自动纠正照片…", self.auto_rectify)
        menu.addAction("照片转 180°（方向反了）", self.flip_photo)
        menu.addAction("四角对格…", self.manual_quad)
        menu.addAction("更换照片…", lambda: self.import_photo(False))
        menu.addAction("删除图片（只留格子）", self.remove_photo)
        menu.addSeparator()
        menu.addAction("重置缩放", self.reset_zoom)
        menu.addAction("编辑盒子信息", self.edit_box)
        menu.addAction("清空此盒全部格位", self.clear_box)
        menu.addAction("删除此盒", self.delete_box)
        self.more_btn.setMenu(menu)

        top = Toolbar(margins=(10, 8, 10, 8))
        top.add(self.new_btn)
        top.add(self.combo)
        top.add(self.meta)
        top.stretch()
        top.add(self.offline_btn)
        top.add(self.think_combo)
        top.add(self.photo_btn)
        top.add(self.reorder_btn)
        top.add(self.delete_photo_btn)
        top.add(self.ai_settings_btn)
        top.add(self.more_btn)

        self.grid = SlotGrid()
        self.grid.slotActivated.connect(self.edit_slot)
        self.grid.slotMoveRequested.connect(self.move_slot, Qt.QueuedConnection)
        self.grid.rectPicked.connect(self._rect_picked)
        self.grid.contextMenuRequested.connect(self._slot_menu)
        self.grid.selectionChanged.connect(self._on_grid_selection)
        self.grid.photoDropped.connect(self.handle_photo_drop)

        self.cut_action = QAction("剪切", self)
        self.cut_action.setShortcut(QKeySequence.Cut)
        self.cut_action.setShortcutContext(Qt.WidgetWithChildrenShortcut)
        self.cut_action.triggered.connect(lambda: self.copy_slot(True))
        self.grid.addAction(self.cut_action)

        self.copy_action = QAction("复制", self)
        self.copy_action.setShortcut(QKeySequence.Copy)
        self.copy_action.setShortcutContext(Qt.WidgetWithChildrenShortcut)
        self.copy_action.triggered.connect(lambda: self.copy_slot())
        self.grid.addAction(self.copy_action)

        self.paste_action = QAction("粘贴", self)
        self.paste_action.setShortcut(QKeySequence.Paste)
        self.paste_action.setShortcutContext(Qt.WidgetWithChildrenShortcut)
        self.paste_action.triggered.connect(lambda: self.paste_slot())
        self.grid.addAction(self.paste_action)

        self.delete_action = QAction("删除格位", self)
        self.delete_action.setShortcut(QKeySequence("Delete"))
        self.delete_action.setShortcutContext(Qt.WidgetWithChildrenShortcut)
        self.delete_action.triggered.connect(lambda: self.delete_slot())
        self.grid.addAction(self.delete_action)

        self.undo_action = QAction("撤销", self)
        self.undo_action.setShortcut(QKeySequence("Ctrl+Z"))
        self.undo_action.setShortcutContext(Qt.WidgetWithChildrenShortcut)
        self.undo_action.triggered.connect(lambda: self.undo())
        self.grid.addAction(self.undo_action)

        self.redo_action = QAction("重做", self)
        self.redo_action.setShortcut(QKeySequence("Ctrl+Y"))
        self.redo_action.setShortcutContext(Qt.WidgetWithChildrenShortcut)
        self.redo_action.triggered.connect(lambda: self.redo())
        self.grid.addAction(self.redo_action)

        self._update_history_actions()

        self.footer = QLabel(MAP_HINT)
        self.footer.setObjectName("hint")

        layout = page_layout(self)
        layout.addWidget(top)
        layout.addWidget(self.grid, 1)
        layout.addWidget(self.footer)

        self.refresh()

    # ---------------- 状态 ----------------
    def current_box(self) -> Box | None:
        box_id = self.combo.currentData()
        return self.store.box(int(box_id)) if isinstance(box_id, int) else None

    def _update_enabled(self) -> None:
        has = bool(self._boxes)
        for w in (
            self.offline_btn,
            self.photo_btn,
            self.reorder_btn,
            self.delete_photo_btn,
            self.more_btn,
        ):
            w.setEnabled(has)

    def refresh(self, select_id: int | None = None) -> None:
        current = self.combo.currentData()
        keep = select_id or (current if isinstance(current, int) else None)
        self._boxes = self.store.boxes()
        self.combo.blockSignals(True)
        self.combo.clear()
        for box in self._boxes:
            self.combo.addItem(box.name, box.id)
        if self._boxes:
            index = 0
            if keep:
                for i, box in enumerate(self._boxes):
                    if box.id == int(keep):
                        index = i
                        break
            self.combo.setCurrentIndex(index)
        self.combo.blockSignals(False)
        self._update_enabled()
        self._load()

    def _on_combo(self, _index: int) -> None:
        self._load()

    def _load(self) -> None:
        box = self.current_box()
        if box is None:
            self.grid.set_box(None, {})
            self.grid.set_cut_cell(None)
            self.meta.setText("")
            self._update_slot_actions()
            return
        cells = self.store.slots(box.id)
        photo = self.store.photo_path(box)
        self.delete_photo_btn.setEnabled(bool(photo))
        self.reorder_btn.setEnabled(bool(photo) and bool(cells))
        self.grid.set_box(box, cells, str(photo) if photo else None)
        if self._cut_from and self._cut_from[0] == box.id:
            self.grid.set_cut_cell((self._cut_from[1], self._cut_from[2]))
        else:
            self.grid.set_cut_cell(None)
        self.meta.setText(
            f"{box.rows}×{box.cols} = {box.cells} 格"
            + (f" · {box.blocks} 区" if box.blocks > 1 else "")
            + f" · 单格 {box.cell_w / 10:g}×{box.cell_h / 10:g} cm"
            + f" · 已用 {len(cells)}"
            + f" · 存储：{box.storage_type}"
        )
        self._update_slot_actions()

    def _on_grid_selection(self, _row: int, _col: int) -> None:
        self._update_slot_actions()

    def _selected_slot(self) -> Slot | None:
        box = self.current_box()
        if box is None:
            return None
        return self.store.slots(box.id).get(self.grid.selected_cell())

    def _update_slot_actions(self) -> None:
        has_slot = self._selected_slot() is not None
        self.cut_action.setEnabled(has_slot)
        self.copy_action.setEnabled(has_slot)
        self.paste_action.setEnabled(self._slot_clip is not None and self.current_box() is not None)
        self.delete_action.setEnabled(has_slot)

    def _update_history_actions(self) -> None:
        self.undo_action.setEnabled(bool(self._undo_stack))
        self.redo_action.setEnabled(bool(self._redo_stack))

    def _reset_history(self) -> None:
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._slot_clip = None
        self._cut_from = None
        self._update_history_actions()

    def _capture_slot(self, box_id: int, row: int, col: int) -> SlotState | None:
        slot = self.store.slots(box_id).get((row, col))
        return SlotState.from_slot(slot) if slot else None

    def _write_slot_state(
        self, box_id: int, row: int, col: int, state: SlotState | None
    ) -> None:
        if state is None:
            self.store.clear_slot(box_id, row, col)
        else:
            self.store.set_slot(
                box_id, row, col, state.pn, state.qty, state.note, state.spec, state.voltage
            )

    def _record(self, label: str, cells, mutate) -> None:
        cells = list(dict.fromkeys(cells))
        before = {cell: self._capture_slot(*cell) for cell in cells}
        mutate()
        changes = [
            (box_id, row, col, before[(box_id, row, col)], self._capture_slot(box_id, row, col))
            for box_id, row, col in cells
        ]
        if all(old == new for _, _, _, old, new in changes):
            return
        self._undo_stack.append(SlotChange(label, changes))
        self._redo_stack.clear()
        if len(self._undo_stack) > 100:
            del self._undo_stack[0]
        self._log_stock(label, changes)
        self._update_history_actions()

    def _log_stock(self, label: str, changes) -> None:
        """料号或数量变动写进库存变动记录；纯移动/交换由 store 过滤掉。"""
        self.store.log_stock(
            label,
            [
                (box_id, row, col, _state_dict(before), _state_dict(after))
                for box_id, row, col, before, after in changes
            ],
        )

    def _after_history(self, change: SlotChange) -> None:
        box = self.current_box()
        selected = self.grid.selected_cell()
        affected = [cell for cell in change.cells if box and cell[0] == box.id]
        self._load()
        if box:
            if affected:
                self.grid.select(affected[0][1], affected[0][2])
                self.grid.setFocus()
            else:
                self.grid.select(*selected)
        self.dataChanged.emit()
        self._update_history_actions()

    def undo(self) -> None:
        if not self._undo_stack:
            return
        change = self._undo_stack.pop()
        self._slot_clip = None
        self._cut_from = None
        self.grid.set_cut_cell(None)
        for box_id, row, col, before, _after in change.cells:
            self._write_slot_state(box_id, row, col, before)
        self._redo_stack.append(change)
        self._after_history(change)

    def redo(self) -> None:
        if not self._redo_stack:
            return
        change = self._redo_stack.pop()
        self._slot_clip = None
        self._cut_from = None
        self.grid.set_cut_cell(None)
        for box_id, row, col, _before, after in change.cells:
            self._write_slot_state(box_id, row, col, after)
        self._undo_stack.append(change)
        self._after_history(change)

    def delete_slot(self) -> None:
        box = self.current_box()
        if not box:
            return
        slots = self.store.slots(box.id)
        r, c = self.grid.selected_cell()
        if (r, c) not in slots:
            return
        cells = [(box.id, r, c)]
        if self._cut_from in cells:
            self._slot_clip = None
            self._cut_from = None
            self.grid.set_cut_cell(None)
        self._record(
            "删除格位",
            cells,
            lambda: [self.store.clear_slot(*cell) for cell in cells],
        )
        self._load()
        self.grid.select(*cells[0][1:])
        self.dataChanged.emit()

    def focus_cell(self, box_id: int, row: int, col: int) -> None:
        self.refresh(select_id=box_id)
        self.grid.select(row, col)
        self.grid.setFocus()

    def reset_zoom(self) -> None:
        self.grid.reset_zoom()

    # ---------------- 操作 ----------------
    def new_box(self) -> None:
        dlg = BoxDialog(self)
        if dlg.exec() != BoxDialog.Accepted:
            return
        name, rows, cols, note, blocks, cell_w, cell_h, storage_type = dlg.values()
        try:
            box_id = self.store.add_box(
                name, rows, cols, note, blocks, cell_w, cell_h, storage_type
            )
        except ValueError as exc:
            QMessageBox.warning(self, "无法创建", str(exc))
            return
        self.refresh(select_id=box_id)
        self.dataChanged.emit()

    def edit_box(self) -> None:
        box = self.current_box()
        if not box:
            return
        dlg = BoxDialog(self, box)
        if dlg.exec() != BoxDialog.Accepted:
            return
        name, rows, cols, note, blocks, cell_w, cell_h, storage_type = dlg.values()
        try:
            self.store.update_box(
                box.id, name, rows, cols, note, blocks, cell_w, cell_h, storage_type
            )
        except ValueError as exc:
            QMessageBox.warning(self, "无法保存", str(exc))
            return
        self._reset_history()
        self.refresh(select_id=box.id)
        self.dataChanged.emit()

    def rename_box(self) -> None:
        box = self.current_box()
        if not box:
            return
        name, ok = QInputDialog.getText(
            self, "重命名盒子", "盒子名称：", text=box.name
        )
        if not ok:
            return
        name = name.strip()
        if not name or name == box.name:
            return
        try:
            self.store.update_box(
                box.id,
                name,
                box.rows,
                box.cols,
                box.note,
                box.blocks,
                box.cell_w,
                box.cell_h,
            )
        except ValueError as exc:
            QMessageBox.warning(self, "无法重命名", str(exc))
            return
        self.refresh(select_id=box.id)
        self.dataChanged.emit()

    def delete_box(self) -> None:
        box = self.current_box()
        if not box:
            return
        msg = QMessageBox(self)
        msg.setIcon(QMessageBox.Warning)
        msg.setWindowTitle("删除盒子")
        msg.setText(f"删除「{box.name}」及其全部格位数据？")
        msg.setInformativeText("此操作不可撤销。")
        msg.addButton("删除", QMessageBox.DestructiveRole)
        cancel = msg.addButton("取消", QMessageBox.RejectRole)
        msg.setDefaultButton(cancel)
        msg.exec()
        clicked = msg.clickedButton()
        if clicked is None or msg.buttonRole(clicked) != QMessageBox.DestructiveRole:
            return
        self.store.delete_box(box.id)
        self._reset_history()
        self.refresh()
        self.dataChanged.emit()

    def clear_box(self) -> None:
        box = self.current_box()
        if not box:
            return
        answer = QMessageBox.question(self, "清空格位", f"清空「{box.name}」中所有格位？")
        if answer != QMessageBox.Yes:
            return
        cells = [(box.id, row, col) for row, col in self.store.slots(box.id)]
        if not cells:
            return
        self._record("清空盒子", cells, lambda: self.store.clear_box(box.id))
        self._load()
        self.dataChanged.emit()

    def _busy(self) -> bool:
        return any(
            t is not None and t.isRunning()
            for t in (self._ocr_thread, self._ai_ocr_thread)
        )

    def _thinking_changed(self, _index: int) -> None:
        QSettings("stockloc", "ai").setValue("thinking", self._thinking_level())

    def sync_thinking_setting(self) -> None:
        """AI 设置里改了思考等级后，把识图页顶部这一项同步过来。"""
        level = load_ai_settings().thinking
        index = self.think_combo.findData(level)
        if index >= 0 and index != self.think_combo.currentIndex():
            self.think_combo.setCurrentIndex(index)

    def _thinking_level(self) -> str:
        level = str(self.think_combo.currentData() or "off")
        return level if level in ("off", "low", "high") else "off"

    def _ai(self):
        return load_ai_settings()

    def ai_settings(self) -> bool:
        dlg = AISettingsDialog(self)
        if dlg.exec() != QDialog.Accepted:
            return False
        self.sync_thinking_setting()
        self.footer.setText("AI 设置已保存")
        return True

    def _stored_photo_path(self, path: Path) -> str:
        try:
            return path.resolve().relative_to(self.store.base_dir.resolve()).as_posix()
        except (ValueError, OSError):
            return str(path.resolve())

    def _delete_stored_photo(self, path: Path | None) -> None:
        """只删 data/photos 里的副本，不动用户自己选的原图。"""
        if path is None:
            return
        try:
            path.resolve().relative_to((self.store.base_dir / "photos").resolve())
        except (ValueError, OSError):
            return
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass

    def _apply_rectified(
        self, box: Box, source: Path, fixed: RectifyResult
    ) -> Path:
        if fixed.path.resolve() != source.resolve():
            self._delete_stored_photo(source)
        self.store.set_box_photo(box.id, self._stored_photo_path(fixed.path))
        self.store.set_box_quad(box.id, quad_from_rect((0.0, 0.0, 1.0, 1.0)))
        self.store.set_box_rect(box.id, (0.0, 0.0, 1.0, 1.0))
        return fixed.path

    def _ensure_rectified(
        self, box: Box, photo: Path
    ) -> tuple[Box, Path, Quad | None]:
        """识图前先纠正：裁到盒子、拉直、按行列转正 90°。"""
        if photo.stem.endswith("_fix"):
            return box, photo, box.quad_values() or quad_from_rect(
                (0.0, 0.0, 1.0, 1.0)
            )
        target = photo.with_name(f"{photo.stem}_fix.jpg")
        fixed = rectify_photo(
            photo, target, box.rows, box.cols, box.cell_w, box.cell_h
        )
        if fixed is None:
            return box, photo, box.quad_values()
        self._apply_rectified(box, photo, fixed)
        refreshed = self.store.box(box.id) or box
        if self.current_box() and self.current_box().id == box.id:
            self._load()
        self.footer.setText(
            "照片已自动纠正"
            + ("（转正 90°）" if fixed.rotated else "")
            + "；正在读标签…"
        )
        return (
            refreshed,
            fixed.path,
            quad_from_rect((0.0, 0.0, 1.0, 1.0)),
        )

    def auto_rectify(self) -> None:
        """找盒子四角、拉直、裁到盒子，并按行列转正 90°。"""
        box = self.current_box()
        if not box:
            return
        photo = self.store.photo_path(box)
        if not photo:
            self.import_photo(False)
            return
        if self._busy():
            return
        target = (
            photo
            if photo.stem.endswith("_fix")
            else photo.with_name(f"{photo.stem}_fix.jpg")
        )
        fixed = rectify_photo(
            photo, target, box.rows, box.cols, box.cell_w, box.cell_h
        )
        if fixed is None:
            QMessageBox.information(
                self,
                "没找到盒子",
                "没找到完整的盒子边缘，照片保持不变。\n"
                "可以点「四角对格」手动拖四个角。",
            )
            return
        self._apply_rectified(box, photo, fixed)
        self._load()
        self.dataChanged.emit()
        self.footer.setText(
            "照片已自动纠正"
            + ("（转正 90°）" if fixed.rotated else "")
            + "；原始照片副本已删除，只保留纠正后的图"
        )
        QMessageBox.information(
            self,
            "照片已纠正",
            "已裁到盒子、拉直"
            + ("，并转正 90°" if fixed.rotated else "")
            + f"（{box.rows} 行 × {box.cols} 列）。\n"
            "原始照片副本已删除，只保留纠正后的图；现在可以直接识图。",
        )

    def flip_photo(self) -> None:
        """自动纠正后如果上下反了，把照片转 180°；格位编号不变。"""
        box = self.current_box()
        if not box:
            return
        photo = self.store.photo_path(box)
        if not photo:
            self.import_photo(False)
            return
        if self._busy():
            return
        slots = self.store.slots(box.id)
        if slots:
            msg = QMessageBox(self)
            msg.setIcon(QMessageBox.Warning)
            msg.setWindowTitle("照片转 180°")
            msg.setText(f"这个盒子已有 {len(slots)} 个格位有数据。")
            msg.setInformativeText(
                "转 180° 后，已有数据会对到相反的格子；确认方向真的反了再继续。"
            )
            msg.addButton("转 180°", QMessageBox.DestructiveRole)
            cancel = msg.addButton("取消", QMessageBox.RejectRole)
            msg.setDefaultButton(cancel)
            msg.exec()
            clicked = msg.clickedButton()
            if (
                clicked is None
                or msg.buttonRole(clicked) != QMessageBox.DestructiveRole
            ):
                return
        try:
            with Image.open(photo) as image:
                rotated = ImageOps.exif_transpose(image).rotate(180, expand=True)
                rotated = rotated.convert("RGB")
                if photo.suffix.lower() in (".jpg", ".jpeg"):
                    rotated.save(photo, quality=95, subsampling=0)
                else:
                    rotated.save(photo)
        except Exception as exc:
            QMessageBox.warning(self, "无法旋转", f"旋转照片失败：{exc}")
            return
        self.store.set_box_quad(box.id, quad_from_rect((0.0, 0.0, 1.0, 1.0)))
        self.store.set_box_rect(box.id, (0, 0, 1, 1))
        self._load()
        self.dataChanged.emit()
        self.footer.setText("照片已转 180°；格位编号保持不变")

    def remove_photo(self) -> None:
        """照片用完就删：格位数据保留，库位图改成纯格子图。"""
        box = self.current_box()
        if not box:
            return
        photo = self.store.photo_path(box)
        if not photo:
            self.footer.setText("当前盒子没有图片")
            return
        msg = QMessageBox(self)
        msg.setIcon(QMessageBox.Warning)
        msg.setWindowTitle("删除图片")
        msg.setText("删除这个盒子的图片？")
        msg.setInformativeText(
            "格位数据保留；删除后库位图按单格尺寸横平竖直显示。"
        )
        msg.addButton("删除", QMessageBox.DestructiveRole)
        cancel = msg.addButton("取消", QMessageBox.RejectRole)
        msg.setDefaultButton(cancel)
        msg.exec()
        clicked = msg.clickedButton()
        if clicked is None or msg.buttonRole(clicked) != QMessageBox.DestructiveRole:
            return
        self._set_align_mode(False)
        self._delete_stored_photo(photo)
        self.store.set_box_photo(box.id, None)
        self.store.set_box_quad(box.id, None)
        self.store.set_box_rect(box.id, (0, 0, 1, 1))
        self._load()
        self.grid.reset_zoom()
        self.dataChanged.emit()
        self.footer.setText("图片已删除；格位图按单格尺寸横平竖直显示")

    def manual_quad(self, auto_recognize: bool = False) -> None:
        box = self.current_box()
        if not box:
            return
        photo = self.store.photo_path(box)
        if not photo:
            self.import_photo(False)
            return
        quad = box.quad_values() or quad_from_rect((0.03, 0.03, 0.97, 0.97))
        dlg = QuadDialog(str(photo), quad, box.rows, box.cols, self)
        if dlg.exec() != QDialog.Accepted:
            return
        quad = dlg.quad()
        if quad is None:
            return
        self.store.set_box_quad(box.id, quad)
        self.store.set_box_rect(box.id, quad_bbox(quad))
        self._load()
        self.dataChanged.emit()
        self.footer.setText("四角网格已保存；可点「AI 识图」或「离线识图」")
        if auto_recognize:
            target = self.ai_recognize if self._ai().configured else self.offline_recognize
            QTimer.singleShot(0, target)

    def offline_recognize(self) -> None:
        """本地系统 OCR；不检查、不提示 AI 配置。"""
        box = self.current_box()
        if not box:
            return
        photo = self.store.photo_path(box)
        if not photo:
            self.import_photo(False)
            return
        if self._busy():
            return
        box, photo, quad = self._ensure_rectified(box, photo)

        x0, y0, x1, y1 = box.rect_values()
        if quad is None and (x1 - x0) >= 0.98 and (y1 - y0) >= 0.98:
            self._set_align_mode(True, recognize_after=True)
            QMessageBox.information(
                self,
                "先对齐网格",
                "现在在照片上拖框框住全部格子区域（含最外圈标签），"
                "或用「⋯ → 四角对格」拖四个角；拖好松开后会自动识图。",
            )
            return
        area = (x1 - x0) * (y1 - y0)
        if quad is None and area < 0.30:
            msg = QMessageBox(self)
            msg.setIcon(QMessageBox.Warning)
            msg.setWindowTitle("网格可能没框全")
            msg.setText(f"当前网格只覆盖照片的 {area:.0%}，很可能只框住了盒子中间一部分。")
            msg.setInformativeText(
                "重新对齐时要把盒子的全部行列框进去（含最外圈格子的标签），"
                "不要只框中间几格。"
            )
            retry = msg.addButton("重新对齐", QMessageBox.AcceptRole)
            proceed = msg.addButton("仍然识图", QMessageBox.DestructiveRole)
            cancel = msg.addButton("取消", QMessageBox.RejectRole)
            msg.setDefaultButton(retry)
            msg.exec()
            clicked = msg.clickedButton()
            if clicked is retry:
                self._set_align_mode(True, recognize_after=True)
                return
            if clicked is not proceed:
                return
        self._start_local_ocr(box, str(photo), quad)

    def ai_recognize(self) -> None:
        """AI 整图识图；未配置时直接打开 AI 设置。"""
        box = self.current_box()
        if not box:
            return
        photo = self.store.photo_path(box)
        if not photo:
            self.import_photo(False)
            return
        if self._busy():
            return
        settings = self._ai()
        if not settings.configured:
            if not self.ai_settings():
                return
            settings = self._ai()
            if not settings.configured:
                return
        box, photo, quad = self._ensure_rectified(box, photo)
        self._start_ai_ocr(box, str(photo), quad, self._thinking_level())

    def ai_reorder(self) -> None:
        """按照片核对当前盒子，把已有格位挪回照片里的正确位置。"""
        box = self.current_box()
        if not box:
            return
        photo = self.store.photo_path(box)
        if not photo:
            QMessageBox.information(
                self, "没有照片", "AI 重排要对照盒子照片；先导入照片或点「AI 识图」。"
            )
            return
        if self._busy():
            return
        cells = self.store.slots(box.id)
        if not cells:
            QMessageBox.information(self, "没有格位数据", "当前盒子还没有格位数据可重排。")
            return
        settings = self._ai()
        if not settings.configured:
            if not self.ai_settings():
                return
            settings = self._ai()
            if not settings.configured:
                return
        box, photo, _quad = self._ensure_rectified(box, photo)
        entries = [
            {
                "id": f"{slot.row},{slot.col}",
                "label": slot.label,
                "pn": display_pn(slot.pn),
                "name": slot.name,
                "spec": slot.spec,
                "voltage": slot.voltage,
                "qty": fmt_qty(slot.qty),
                "note": slot.note,
            }
            for slot in sorted(
                self.store.slots(box.id).values(), key=lambda s: (s.row, s.col)
            )
        ]
        self._reorder_box = box
        self._ai_progress = AIProgressDialog(
            self,
            title="AI 重排",
            status="正在按照片核对当前盒子的格位… 返回内容会实时显示在下面。",
        )
        self._ai_progress.show()
        thread = AIReorderThread(
            str(photo),
            box.rows,
            box.cols,
            entries,
            settings,
            QApplication.instance(),
            thinking=self._thinking_level(),
        )
        thread.chunk.connect(self._ai_progress.append_chunk)
        thread.reason.connect(self._ai_progress.append_reason)
        thread.done.connect(self._ai_reorder_done)
        thread.failed.connect(self._ai_reorder_failed)
        thread.finished.connect(self._ai_reorder_finished)
        self._ai_ocr_thread = thread
        thread.start()

    def _ai_reorder_done(self, payload) -> None:
        moves, _raw = payload
        self._close_ocr_progress()
        box = self._reorder_box or self.current_box()
        self._reorder_box = None
        if box is None:
            return
        cells = self.store.slots(box.id)
        proposed: dict[tuple[int, int], tuple[tuple[int, int], str]] = {}
        for item in moves:
            try:
                src = tuple(int(v) for v in str(item["id"]).split(","))
            except (ValueError, KeyError):
                continue
            if len(src) == 2 and src in cells:
                proposed[src] = ((int(item["row"]), int(item["col"])), item.get("photo", ""))
        blocked = self._free_moves(
            cells, {src: dst for src, (dst, _photo) in proposed.items() if dst != src}
        )
        rows: list[ReorderRow] = []
        for src, slot in cells.items():
            if src not in proposed:
                rows.append(ReorderRow(src=src, dst=None, photo="", slot=slot))
                continue
            dst, photo = proposed[src]
            status = ""
            if dst != src and src not in blocked:
                status = "目标被占用"
            rows.append(ReorderRow(src=src, dst=dst, photo=photo, slot=slot, status=status))
        movable = [r for r in rows if r.status == "" and r.dst is not None and r.dst != r.src]
        if not movable:
            self._load()
            QMessageBox.information(
                self,
                "AI 重排",
                f"AI 按照片核对了 {len(rows)} 个格位：没有需要移动的。",
            )
            self.footer.setText("AI 重排：格位顺序已经正确")
            return
        dlg = ReorderReviewDialog(box, rows, self)
        if dlg.exec() != QDialog.Accepted:
            self.footer.setText("AI 重排已取消，格位数据没有变化")
            return
        accepted = dlg.accepted_moves()
        moved = len(accepted)
        if not moved:
            self.footer.setText("AI 重排：没有勾选任何格位，未移动")
            return

        affected = [(box.id, *src) for src in accepted]
        affected += [(box.id, *dst) for dst in accepted.values()]

        def apply() -> None:
            states = {src: self._capture_slot(box.id, *src) for src in accepted}
            for src in accepted:
                self.store.clear_slot(box.id, *src)
            for src, dst in accepted.items():
                self._write_slot_state(box.id, *dst, states[src])

        self._record("AI 重排", affected, apply)
        self._load()
        first = next(iter(accepted.values()))
        self.grid.select(*first)
        self.grid.setFocus()
        self.dataChanged.emit()
        notes = [f"AI 重排：按照片移动 {moved} 个格位"]
        unmatched = sum(1 for r in rows if r.dst is None)
        if unmatched > 0:
            notes.append(f"{unmatched} 格没对上，保持原位")
        if moved < len(movable):
            notes.append(f"{len(movable) - moved} 格取消勾选，未移动")
        blocked_n = sum(1 for r in rows if r.status)
        if blocked_n > 0:
            notes.append(f"{blocked_n} 格目标被占用")
        self.footer.setText("；".join(notes))

    @staticmethod
    def _free_moves(cells, moves):
        """只保留目标空格或目标格自身也会挪走的移动，避免覆盖别人的数据。"""
        accepted = dict(moves)
        while accepted:
            used: set[tuple[int, int]] = set()
            bad: list[tuple[int, int]] = []
            for src, dst in accepted.items():
                if dst in used or (dst in cells and dst not in accepted):
                    bad.append(src)
                used.add(dst)
            if not bad:
                break
            for src in bad:
                accepted.pop(src, None)
        return accepted

    def _ai_reorder_failed(self, message: str, raw: str = "") -> None:
        self._close_ocr_progress()
        self._reorder_box = None
        dlg = AIFailureDialog(
            message, raw, self, title="AI 重排失败", offline=False
        )
        dlg.exec()
        if dlg.action == "settings":
            self.ai_settings()

    def _ai_reorder_finished(self) -> None:
        self._ai_ocr_thread = None

    def _start_ai_ocr(
        self, box: Box, photo: str, quad, thinking: str = "off"
    ) -> None:
        if self._busy():
            return
        settings = self._ai()
        if not settings.configured:
            return
        self._ocr_box = box
        self._ai_progress = AIProgressDialog(self)
        self._ai_progress.show()
        thread = AIOcrThread(
            photo,
            quad,
            box.rows,
            box.cols,
            settings,
            QApplication.instance(),
            thinking=thinking,
        )
        thread.chunk.connect(self._ai_progress.append_chunk)
        thread.reason.connect(self._ai_progress.append_reason)
        thread.done.connect(self._ai_ocr_done)
        thread.failed.connect(self._ai_ocr_failed)
        thread.finished.connect(self._ai_ocr_finished)
        self._ai_ocr_thread = thread
        thread.start()

    def _ai_ocr_done(self, payload) -> None:
        results, workdir, quad, confidence, raw_response = payload
        box = self._ocr_box or self.current_box()
        if box is not None and quad is not None:
            self.store.set_box_quad(box.id, quad)
            self.store.set_box_rect(box.id, quad_bbox(quad))
            box = self.store.box(box.id) or box
            if self.current_box() and self.current_box().id == box.id:
                self._load()
            self.footer.setText(f"AI 整图识图完成（网格置信度 {confidence:.0%}）")
        self._show_review(box, results, workdir, raw_response)

    def _ai_ocr_failed(self, message: str, raw: str = "") -> None:
        self._close_ocr_progress()
        box = self._ocr_box or self.current_box()
        self._ocr_box = None
        text = message
        if box is not None and box.quad_values() is None:
            x0, y0, x1, y1 = box.rect_values()
            if (x1 - x0) >= 0.98 and (y1 - y0) >= 0.98:
                text += "\n\n还没有可用的网格，可以先「四角对格」手动对格。"
        dlg = AIFailureDialog(text, raw, self)
        dlg.exec()
        if dlg.action == "settings":
            self.ai_settings()
        elif dlg.action == "offline":
            self.offline_recognize()

    def _ai_ocr_finished(self) -> None:
        self._ai_ocr_thread = None

    def _start_local_ocr(self, box: Box, photo: str, quad=None) -> None:
        self._ocr_box = box
        self._ocr_progress = QProgressDialog("正在识图…", "", 0, box.cells, self)
        self._ocr_progress.setWindowTitle("识图")
        self._ocr_progress.setWindowModality(Qt.WindowModal)
        self._ocr_progress.setCancelButton(None)
        self._ocr_progress.setMinimumDuration(0)
        self._ocr_progress.setValue(0)
        self._ocr_progress.show()
        thread = OcrThread(
            photo, box.rect_values(), box.rows, box.cols, self, quad=quad
        )
        thread.progress.connect(self._ocr_progress_update)
        thread.done.connect(self._ocr_done)
        thread.failed.connect(self._ocr_failed)
        thread.finished.connect(self._ocr_finished)
        self._ocr_thread = thread
        thread.start()

    def _ocr_progress_update(self, done: int, total: int) -> None:
        if self._ocr_progress is not None:
            self._ocr_progress.setMaximum(total)
            self._ocr_progress.setValue(done)

    def _ocr_done(self, payload) -> None:
        results, workdir = payload
        box = self._ocr_box or self.current_box()
        self._show_review(box, results, workdir)

    def _show_review(self, box, results, workdir, raw_response: str = "") -> None:
        self._close_ocr_progress()
        try:
            if box is None:
                return
            dlg = OcrReviewDialog(
                box, results, self, raw_response=raw_response
            )
            result = dlg.exec()
            if result == QDialog.Accepted:
                self._apply_ocr(box, dlg.values())
            elif dlg.retry_align:
                if self._ai().configured:
                    self.manual_quad(auto_recognize=True)
                else:
                    self._set_align_mode(True, recognize_after=True)
                    self.footer.setText(
                        "重新对齐：框住盒子全部行列，松开后自动重新识图"
                    )
        finally:
            if workdir:
                shutil.rmtree(workdir, ignore_errors=True)
            self._ocr_box = None

    def _ocr_failed(self, message: str) -> None:
        self._close_ocr_progress()
        QMessageBox.warning(
            self,
            "识图失败",
            f"{message}\n\n识图需要系统 OCR 组件（Windows OCR / macOS Vision）；可重新执行 pip install -r requirements.txt。",
        )
        self._ocr_box = None

    def _ocr_finished(self) -> None:
        self._ocr_thread = None

    def _close_ocr_progress(self) -> None:
        if self._ocr_progress is not None:
            self._ocr_progress.close()
            self._ocr_progress.deleteLater()
            self._ocr_progress = None
        if self._ai_progress is not None:
            self._ai_progress.finish()
            self._ai_progress.deleteLater()
            self._ai_progress = None

    def _apply_ocr(self, box: Box, values: list[tuple]) -> None:
        if not values:
            return
        current = self.store.slots(box.id)
        existing = [(row, col) for row, col, *_ in values if (row, col) in current]
        if existing:
            msg = QMessageBox(self)
            msg.setIcon(QMessageBox.Warning)
            msg.setWindowTitle("覆盖已有格位")
            msg.setText(f"有 {len(existing)} 个格位已有数据，要更新吗？")
            msg.setInformativeText("料号、规格、耐压和备注会被识别结果替换；数量保留。")
            msg.addButton("更新", QMessageBox.DestructiveRole)
            cancel = msg.addButton("取消", QMessageBox.RejectRole)
            msg.setDefaultButton(cancel)
            msg.exec()
            clicked = msg.clickedButton()
            if clicked is None or msg.buttonRole(clicked) != QMessageBox.DestructiveRole:
                return

        quantities = {(row, col): slot.qty for (row, col), slot in current.items()}
        cells = [(box.id, row, col) for row, col, *_ in values]

        def apply() -> None:
            for row, col, pn, name, spec, voltage, note in values:
                if name:
                    self.store.upsert_part(pn, name, "", "个")
                self.store.set_slot(
                    box.id,
                    row,
                    col,
                    pn,
                    quantities.get((row, col)),
                    note,
                    spec,
                    voltage,
                )

        self._record("识图写入", cells, apply)
        self._load()
        first = values[0]
        self.grid.select(first[0], first[1])
        self.grid.setFocus()
        self.dataChanged.emit()

    def handle_photo_drop(self, path: str) -> None:
        src = Path(path)
        if not src.is_file() or src.suffix.lower() not in {
            ".png",
            ".jpg",
            ".jpeg",
            ".webp",
            ".bmp",
        }:
            QMessageBox.warning(self, "无法导入", "请拖入 PNG / JPG / WEBP / BMP 图片。")
            return
        if QPixmap(str(src)).isNull():
            QMessageBox.warning(self, "无法导入", "这个文件不是可读取的图片。")
            return

        box = self.current_box()
        msg = QMessageBox(self)
        msg.setWindowTitle("导入照片")
        msg.setText(f"把「{src.name}」导入到哪里？")
        if box:
            msg.setInformativeText(
                f"新建：按当前「{box.name}」的 {box.rows}×{box.cols} 尺寸新建一个盒子。\n"
                f"覆盖当前：替换「{box.name}」的照片，格位数据保留。"
            )
            new_btn = msg.addButton("新建盒子", QMessageBox.AcceptRole)
            overwrite_btn = msg.addButton("覆盖当前", QMessageBox.DestructiveRole)
        else:
            msg.setInformativeText("当前没有盒子；会按 7×8 新建一个盒子并导入照片。")
            new_btn = msg.addButton("新建盒子", QMessageBox.AcceptRole)
            overwrite_btn = None
        cancel = msg.addButton("取消", QMessageBox.RejectRole)
        msg.setDefaultButton(new_btn)
        msg.exec()
        clicked = msg.clickedButton()
        if clicked is new_btn:
            self._new_box_from_photo(src)
        elif overwrite_btn is not None and clicked is overwrite_btn and box:
            self._import_photo_file(src, box, True, notify=False)

    def _new_box_from_photo(self, src: Path) -> None:
        current = self.current_box()
        if current:
            rows, cols, blocks = current.rows, current.cols, current.blocks
            cell_w, cell_h = current.cell_w, current.cell_h
        else:
            rows, cols, blocks = 7, 8, 2
            cell_w, cell_h = 25.0, 22.0
        base = src.stem.strip() or "照片导入"
        names = {box.name.casefold() for box in self.store.boxes()}
        name = base
        index = 2
        while name.casefold() in names:
            name = f"{base} ({index})"
            index += 1
        try:
            box_id = self.store.add_box(
                name,
                rows,
                cols,
                f"照片导入 {datetime.now():%Y-%m-%d %H:%M}",
                blocks,
                cell_w,
                cell_h,
            )
        except ValueError as exc:
            QMessageBox.warning(self, "无法新建", str(exc))
            return
        self.refresh(select_id=box_id)
        box = self.store.box(box_id)
        if box is not None:
            self._import_photo_file(src, box, True, notify=False)
        self.dataChanged.emit()

    def _import_photo_file(
        self,
        src: Path,
        box: Box,
        auto_recognize: bool,
        notify: bool,
    ) -> None:
        if not src.is_file() or QPixmap(str(src)).isNull():
            QMessageBox.warning(self, "无法导入", "这个文件不是可读取的图片。")
            return
        dest_dir = self.store.base_dir / "photos"
        dest_dir.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^\w\u4e00-\u9fff.-]+", "_", box.name)
        dest = dest_dir / f"{safe}_{datetime.now():%Y%m%d%H%M%S}{src.suffix.lower()}"
        try:
            shutil.copy2(src, dest)
        except OSError as exc:
            QMessageBox.warning(self, "无法导入", f"复制照片失败：{exc}")
            return
        old_photo = self.store.photo_path(box)
        fixed = rectify_photo(
            dest,
            dest.with_name(f"{dest.stem}_fix.jpg"),
            box.rows,
            box.cols,
            box.cell_w,
            box.cell_h,
        )
        if fixed is not None:
            self._apply_rectified(box, dest, fixed)
            dest = fixed.path
        else:
            self.store.set_box_photo(box.id, self._stored_photo_path(dest))
            self.store.set_box_quad(box.id, None)
            self.store.set_box_rect(box.id, (0, 0, 1, 1))
        if old_photo and old_photo.resolve() != dest.resolve():
            self._delete_stored_photo(old_photo)
        if self.current_box() and self.current_box().id == box.id:
            self._load()
        else:
            self.refresh(select_id=box.id)
        if fixed is not None:
            quad = quad_from_rect((0.0, 0.0, 1.0, 1.0))
            tail = (
                "照片已自动纠正：裁到盒子、拉直"
                + ("、转正 90°" if fixed.rotated else "")
                + f"（{box.rows} 行 × {box.cols} 列）。原始照片副本已删除。"
            )
            self._set_align_mode(False)
            if auto_recognize:
                if self._ai().configured:
                    self.footer.setText(tail + " AI 正在读标签。")
                    self._start_ai_ocr(
                        box, str(dest), quad, self._thinking_level()
                    )
                else:
                    self.footer.setText(tail + " 正在用本地 OCR 读标签。")
                    self._start_local_ocr(box, str(dest), quad)
            else:
                self.footer.setText(tail + " 点「离线识图」或「AI 识图」读标签。")
                if notify:
                    QMessageBox.information(
                        self,
                        "照片已导入",
                        tail
                        + "\n识图只读盒子里的格子，盒子外的标签不会读；"
                        "结果只作建议，确认后才写入。",
                    )
            self.dataChanged.emit()
            return
        settings = load_ai_settings()
        if settings.configured:
            self._set_align_mode(False)
            if auto_recognize:
                tail = "没找到盒子边缘，AI 正在看整张照片，自动对格并读元件值。"
                if notify:
                    QMessageBox.information(
                        self,
                        "照片已导入",
                        f"{tail}\n如果不准，可以在确认页点「重新对格」，或用「⋯ → 四角对格」微调。\n"
                        "识图结果只作建议，确认后才写入。",
                    )
                else:
                    self.footer.setText(f"照片已导入：{tail}")
                self.dataChanged.emit()
                self._start_ai_ocr(box, str(dest), None, self._thinking_level())
                return
            tail = "照片已导入（没找到盒子边缘，未自动纠正）；点「AI 识图」会自动对格并读元件值。"
            if notify:
                QMessageBox.information(
                    self,
                    "照片已导入",
                    f"{tail}\n如果只想本地 OCR，点「离线识图」后按提示拖框对齐即可。\n"
                    "识图结果只作建议，确认后才写入。",
                )
            else:
                self.footer.setText(tail)
            self.dataChanged.emit()
            return
        self._set_align_mode(True, recognize_after=auto_recognize)
        tail = (
            "在照片上拖框对齐，松开后会自动识图。"
            if auto_recognize
            else "在照片上拖框对齐；之后点上方「离线识图」。"
        )
        if notify:
            QMessageBox.information(
                self,
                "照片已导入",
                f"先在这个照片上从左上角拖到右下角，框住全部格子区域。\n{tail}"
                "识图只给建议，所有格子都要你对照实图确认；手写/反光标签可能识别错。",
            )
        else:
            self.footer.setText(f"照片已导入：{tail}")
        self.dataChanged.emit()

    def import_photo(self, auto_recognize: bool = False) -> None:
        box = self.current_box()
        if not box:
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "选择盒子照片", "", "图片 (*.png *.jpg *.jpeg *.webp *.bmp)"
        )
        if not path:
            return
        self._import_photo_file(Path(path), box, auto_recognize, notify=True)

    def _set_align_mode(self, on: bool, recognize_after: bool = False) -> None:
        """手动对格只在自动对不齐时进入；关闭时清掉挂起的自动识图。"""
        self._recognize_after_align = recognize_after and on
        self.grid.set_align_mode(on)
        if on:
            tail = (
                "松开后自动识图"
                if self._recognize_after_align
                else "之后点上方「离线识图」"
            )
            self.footer.setText(
                f"手动对格：框住盒子全部行列（含最外圈标签），{tail}；斜拍建议用「⋯ → 四角对格」"
            )
        else:
            self.footer.setText(MAP_HINT)

    def _rect_picked(self, rect) -> None:
        box = self.current_box()
        if not box:
            return
        self.store.set_box_quad(box.id, None)
        self.store.set_box_rect(box.id, rect)
        recognize = self._recognize_after_align
        self._set_align_mode(False)
        self._load()
        self.dataChanged.emit()
        if recognize:
            QTimer.singleShot(0, self.offline_recognize)

    def _slot_menu(self, row: int, col: int) -> None:
        box = self.current_box()
        if not box:
            return
        menu = QMenu(self)
        menu.addAction("编辑 / 打印标签…", lambda: self.edit_slot(row, col))
        menu.addSeparator()
        self._update_slot_actions()
        self._update_history_actions()
        menu.addAction(self.cut_action)
        menu.addAction(self.copy_action)
        menu.addAction(self.paste_action)
        menu.addAction(self.delete_action)
        menu.addSeparator()
        menu.addAction(self.undo_action)
        menu.addAction(self.redo_action)
        menu.exec(QCursor.pos())

    def _confirm_replace(self, box: Box, row: int, col: int) -> bool:
        target = self.store.slots(box.id).get((row, col))
        if target is None:
            return True
        label = cell_label(row, col, box.cols, box.blocks)
        msg = QMessageBox(self)
        msg.setIcon(QMessageBox.Warning)
        msg.setWindowTitle("覆盖格位")
        msg.setText(f"格位 {label} 已有「{target.pn}」，要覆盖吗？")
        msg.setInformativeText("原格位的数量、规格、耐压和备注都会被替换。")
        msg.addButton("覆盖", QMessageBox.DestructiveRole)
        cancel = msg.addButton("取消", QMessageBox.RejectRole)
        msg.setDefaultButton(cancel)
        msg.exec()
        clicked = msg.clickedButton()
        return clicked is not None and msg.buttonRole(clicked) == QMessageBox.DestructiveRole

    def copy_slot(self, cut: bool = False) -> None:
        box = self.current_box()
        if not box:
            return
        row, col = self.grid.selected_cell()
        slot = self.store.slots(box.id).get((row, col))
        if not slot:
            return
        self._slot_clip = slot
        if cut:
            self._cut_from = (box.id, row, col)
            self.grid.set_cut_cell((row, col))
        else:
            self._cut_from = None
            self.grid.set_cut_cell(None)
        self._update_slot_actions()

    def paste_slot(self) -> None:
        slot = self._slot_clip
        box = self.current_box()
        if not slot or not box:
            return
        row, col = self.grid.selected_cell()
        if (slot.box_id, slot.row, slot.col) == (box.id, row, col):
            return
        if not self._confirm_replace(box, row, col):
            return
        cut_from = self._cut_from
        cells = [(box.id, row, col)]
        if cut_from:
            cells.append(cut_from)

        def apply() -> None:
            self.store.set_slot(
                box.id, row, col, slot.pn, slot.qty, slot.note, slot.spec, slot.voltage
            )
            if cut_from:
                self.store.clear_slot(*cut_from)

        self._record("粘贴格位", cells, apply)
        if cut_from:
            self._cut_from = None
            self._slot_clip = None
            self.grid.set_cut_cell(None)
        self._load()
        self.grid.select(row, col)
        self.dataChanged.emit()

    def move_slot(self, src_row: int, src_col: int, dst_row: int, dst_col: int) -> None:
        box = self.current_box()
        if not box or (src_row, src_col) == (dst_row, dst_col):
            return
        source = self.store.slots(box.id).get((src_row, src_col))
        if not source:
            return
        if not self._confirm_replace(box, dst_row, dst_col):
            return

        def apply() -> None:
            self.store.set_slot(
                box.id,
                dst_row,
                dst_col,
                source.pn,
                source.qty,
                source.note,
                source.spec,
                source.voltage,
            )
            self.store.clear_slot(box.id, src_row, src_col)

        self._record(
            "移动格位",
            [(box.id, src_row, src_col), (box.id, dst_row, dst_col)],
            apply,
        )
        if self._cut_from and self._cut_from[0] == box.id:
            if self._cut_from[1:] in ((src_row, src_col), (dst_row, dst_col)):
                self._cut_from = None
                self._slot_clip = None
                self.grid.set_cut_cell(None)
        self._load()
        self.grid.select(dst_row, dst_col)
        self.dataChanged.emit()

    def edit_slot(self, row: int, col: int) -> None:
        box = self.current_box()
        if not box:
            return
        slot = self.store.slots(box.id).get((row, col))
        dlg = SlotDialog(self.store, box, row, col, slot, self)
        if dlg.exec() != SlotDialog.Accepted:
            return
        values = dlg.values()

        def apply() -> None:
            if dlg.cleared:
                self.store.clear_slot(box.id, row, col)
            else:
                self.store.upsert_part(values["pn"], values["name"], "", values["unit"])
                self.store.set_slot(
                    box.id,
                    row,
                    col,
                    values["pn"],
                    values["qty"],
                    values["note"],
                    values["spec"],
                    values["voltage"],
                )

        self._record("编辑格位", [(box.id, row, col)], apply)
        self._load()
        if values.get("go_next"):
            self.grid.select_next()
        else:
            self.grid.select(row, col)
        self.grid.setFocus()
        self.dataChanged.emit()
