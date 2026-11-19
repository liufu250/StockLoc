"""库存页「批量补 LCSC」对话框：逐条匹配、确认后写回、整批撤销。"""

from __future__ import annotations

from typing import Callable, Iterable

from PySide6.QtCore import QSignalBlocker, Qt, QThread, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..bom import display_pn
from ..jlc import JlcLookup
from ..lcsc_backfill import (
    BackfillItem,
    BackfillSession,
    find_candidates,
    high_confidence_choices,
    is_valid_code,
    normalize_code,
    pending_items,
)
from ..store import Store

COLUMNS = (
    "料号",
    "名称",
    "封装",
    "候选（最低价优先）",
    "状态",
    "手工 C 编号",
)

C_OK = "#1a7f37"
C_WARN = "#9a5b00"
C_ERROR = "#c62828"
C_MUTED = "#7a8497"


class _SearchWorker(QThread):
    """后台逐条匹配；``JlcLookup`` 自己限速和重试，这里只按顺序跑。"""

    found = Signal(int, object)

    def __init__(self, items: list[BackfillItem], lookup: JlcLookup, parent=None):
        super().__init__(parent)
        self._items = list(items)
        self._lookup = lookup

    def run(self) -> None:
        for index, item in enumerate(self._items):
            if self.isInterruptionRequested():
                break
            try:
                find_candidates(item, self._lookup)
            except Exception as exc:  # 不把线程异常抛给 Qt
                item.status = "error"
                item.error = f"查询失败：{exc}"
            self.found.emit(index, item)


class LcscBackfillDialog(QDialog):
    """列出 ``parts.lcsc`` 为空的零件，匹配后逐条确认写入。"""

    def __init__(
        self,
        store: Store,
        parent: QWidget | None = None,
        *,
        lookup: JlcLookup | None = None,
        items: Iterable[BackfillItem] | None = None,
        auto_search: bool = True,
        on_written: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("批量补 LCSC 编号")
        self.resize(1180, 600)
        self.store = store
        self.lookup = lookup
        self.on_written = on_written
        self.session = BackfillSession(store)
        self._items = list(items) if items is not None else pending_items(store)
        self._originals = {item.pn: item for item in self._items}
        self._rows: list[dict] = []
        self._worker: _SearchWorker | None = None
        self._building = False
        self._searched = 0

        self._build_ui()
        self._build_rows()

        if auto_search and any(item.status == "pending" for item in self._items):
            self._start_search()

    # ---------------- 界面 ----------------
    def _build_ui(self) -> None:
        title = QLabel("批量补 LCSC 编号")
        title.setObjectName("section")
        tip = QLabel(
            "按料号和规格逐条查询嘉立创，每次请求至少间隔 1 秒。"
            "先按阻值/容值、封装、耐压、介质、精度筛掉不兼容的候选，"
            "再按参考价从低到高排序；性能匹配且价格最低的候选默认选中，"
            "不兼容的候选只供对比，不会自动选中。价格是接口返回的参考单价，"
            "仅用于同批比较，未换算币种。搜不到可以在最后一列手工填 C 编号，"
            "写入后可用「撤销本次」恢复。"
        )
        tip.setObjectName("hint")
        tip.setWordWrap(True)

        self.summary = QLabel("")
        self.summary.setObjectName("hint")

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(list(COLUMNS))
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(42)
        self.table.verticalHeader().setMinimumSectionSize(38)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionMode(QTableWidget.NoSelection)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        header = self.table.horizontalHeader()
        header.setHighlightSections(False)
        header.setSectionResizeMode(0, QHeaderView.Interactive)
        self.table.setColumnWidth(0, 160)
        header.setSectionResizeMode(1, QHeaderView.Interactive)
        self.table.setColumnWidth(1, 120)
        header.setSectionResizeMode(2, QHeaderView.Interactive)
        self.table.setColumnWidth(2, 100)
        header.setSectionResizeMode(3, QHeaderView.Stretch)
        header.setSectionResizeMode(4, QHeaderView.Interactive)
        self.table.setColumnWidth(4, 210)
        header.setSectionResizeMode(5, QHeaderView.Interactive)
        self.table.setColumnWidth(5, 118)

        self.apply_btn = QPushButton("写入 0 条")
        self.apply_btn.setObjectName("accent")
        self.apply_btn.clicked.connect(self._write)
        self.high_btn = QPushButton("全选可自动匹配")
        self.high_btn.clicked.connect(self._select_high_confidence)
        self.undo_btn = QPushButton("撤销本次")
        self.undo_btn.setObjectName("danger")
        self.undo_btn.setEnabled(False)
        self.undo_btn.clicked.connect(self._undo)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.accept)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addWidget(self.high_btn)
        buttons.addWidget(self.undo_btn)
        buttons.addStretch(1)
        buttons.addWidget(close_btn)
        buttons.addWidget(self.apply_btn)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        layout.addWidget(title)
        layout.addWidget(tip)
        layout.addWidget(self.summary)
        layout.addWidget(self.table, 1)
        layout.addLayout(buttons)

    def _build_rows(self) -> None:
        self._building = True
        self.table.setUpdatesEnabled(False)
        self.table.clearContents()
        self.table.setRowCount(len(self._items))
        self._rows = []
        for row, item in enumerate(self._items):
            for col, text in ((0, display_pn(item.pn)), (1, item.name), (2, item.spec)):
                cell = QTableWidgetItem(str(text or ""))
                cell.setFlags(cell.flags() & ~Qt.ItemIsEditable)
                self.table.setItem(row, col, cell)

            candidate_box = QWidget()
            candidate_layout = QVBoxLayout(candidate_box)
            candidate_layout.setContentsMargins(4, 3, 4, 3)
            candidate_layout.setSpacing(1)
            self.table.setCellWidget(row, 3, candidate_box)

            status = QTableWidgetItem("")
            status.setFlags(status.flags() & ~Qt.ItemIsEditable)
            status.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(row, 4, status)

            manual = QLineEdit()
            manual.setPlaceholderText("C12345")
            manual.setMaxLength(12)
            self.table.setCellWidget(row, 5, manual)

            self._rows.append(
                {
                    "item": item,
                    "box": candidate_box,
                    "layout": candidate_layout,
                    "group": None,
                    "radios": {},
                    "status": status,
                    "manual": manual,
                }
            )
            manual.textChanged.connect(
                lambda _text, r=row: self._manual_changed(r)
            )

        for row, item in enumerate(self._items):
            self._fill_row(row, item)
        self.table.setUpdatesEnabled(True)
        self.table.resizeRowsToContents()
        self._building = False
        self._update_buttons()

    @staticmethod
    def _clear_layout(layout: QVBoxLayout) -> None:
        while layout.count():
            child = layout.takeAt(0)
            widget = child.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def _fill_row(self, row: int, item: BackfillItem) -> None:
        if 0 <= row < len(self._items):
            self._items[row] = item
        widgets = self._rows[row]
        widgets["item"] = item

        layout: QVBoxLayout = widgets["layout"]
        self._clear_layout(layout)
        old_group = widgets.get("group")
        if old_group is not None:
            old_group.deleteLater()
        group = QButtonGroup(widgets["box"])
        group.setExclusive(True)
        widgets["group"] = group
        widgets["radios"] = {}

        none_btn = QRadioButton("不采用")
        none_btn.setProperty("code", "")
        group.addButton(none_btn)
        layout.addWidget(none_btn)
        widgets["none"] = none_btn

        bold = QFont(self.font())
        bold.setBold(True)
        best = item.best
        for candidate in item.candidates:
            text = candidate.label
            if item.status == "error" and not item.candidates:
                text = f"{candidate.code} · {candidate.model} · {candidate.confidence:.0%}"
            radio = QRadioButton(text)
            radio.setProperty("code", candidate.code)
            radio.setToolTip(
                "；".join(
                    part
                    for part in (text, candidate.reason)
                    if part
                )
            )
            if candidate is best:
                radio.setFont(bold)
            group.addButton(radio)
            layout.addWidget(radio)
            widgets["radios"][candidate.code] = radio
            radio.toggled.connect(
                lambda checked, r=row, c=candidate.code: self._candidate_toggled(
                    r, c, checked
                )
            )

        manual: QLineEdit = widgets["manual"]
        with QSignalBlocker(manual):
            manual.clear()
        manual.setEnabled(item.status != "pending")

        target = (
            widgets["radios"][best.code]
            if item.high_confidence and best is not None
            else none_btn
        )
        with QSignalBlocker(target):
            target.setChecked(True)

        if item.status == "pending":
            self._set_status(row, "等待查询…", C_MUTED)
        elif item.status == "error":
            self._set_status(row, item.error or "请求失败", C_ERROR)
        elif item.status == "not_found" or not item.candidates:
            self._set_status(
                row, item.error or "未找到，可手工填编号", C_ERROR
            )
        elif item.high_confidence:
            self._set_status(row, "最低价匹配，已默认选中", C_OK)
        elif item.has_compatible:
            self._set_status(
                row, item.error or "有匹配候选，请手动点选", C_WARN
            )
        else:
            self._set_status(row, "没有符合性能的候选，可手工填编号", C_WARN)
        self.table.resizeRowToContents(row)
        self._update_buttons()

    def _set_status(self, row: int, text: str, color: str = C_MUTED) -> None:
        item = self._rows[row]["status"]
        item.setText(text)
        item.setForeground(QColor(color))
        item.setToolTip(text)

    # ---------------- 用户操作 ----------------
    def _candidate_toggled(self, row: int, code: str, checked: bool) -> None:
        if self._building or not checked or row >= len(self._rows):
            return
        widgets = self._rows[row]
        manual: QLineEdit = widgets["manual"]
        if code:
            with QSignalBlocker(manual):
                manual.clear()
            candidate = next(
                (
                    item
                    for item in widgets["item"].candidates
                    if item.code == code
                ),
                None,
            )
            if candidate is not None and not candidate.compatible:
                self._set_status(
                    row, f"已选 {code}（不兼容，请确认）", C_WARN
                )
            else:
                self._set_status(row, f"已选 {code}", C_OK)
        else:
            with QSignalBlocker(manual):
                manual.clear()
            self._set_status(row, "未选择候选", C_WARN)
        self._update_buttons()

    def _manual_changed(self, row: int) -> None:
        if self._building or row >= len(self._rows):
            return
        widgets = self._rows[row]
        text = widgets["manual"].text().strip()
        group: QButtonGroup = widgets["group"]
        if not text:
            button = group.checkedButton() if group is not None else None
            code = str(button.property("code") or "") if button is not None else ""
            if code:
                self._set_status(row, f"已选 {code}", C_OK)
            else:
                self._set_status(row, "未选择候选", C_WARN)
            self._update_buttons()
            return

        with QSignalBlocker(group):
            group.setExclusive(False)
            for button in group.buttons():
                button.setChecked(False)
            group.setExclusive(True)
        if is_valid_code(text):
            self._set_status(row, f"手工编号 {normalize_code(text)}", C_OK)
        else:
            self._set_status(row, "C 编号格式不对（应为 C12345）", C_ERROR)
        self._update_buttons()

    def _select_high_confidence(self) -> None:
        choices = high_confidence_choices(self._items)
        for row, widgets in enumerate(self._rows):
            item = self._items[row]
            code = choices.get(item.pn)
            if not code:
                continue
            radio = widgets["radios"].get(code)
            if radio is None:
                continue
            with QSignalBlocker(radio):
                radio.setChecked(True)
            manual: QLineEdit = widgets["manual"]
            with QSignalBlocker(manual):
                manual.clear()
            self._set_status(row, f"已选 {code}", C_OK)
        if not choices:
            self.summary.setText(
                "没有性能匹配且价格可用的候选，请逐条手动确认。"
            )
        self._update_buttons()

    # ---------------- 收集与写入 ----------------
    def _row_code(self, row: int) -> str:
        """本行当前选中的编号；未选或格式非法返回空串。"""
        widgets = self._rows[row]
        manual = widgets["manual"].text().strip()
        if manual:
            return normalize_code(manual) if is_valid_code(manual) else ""
        group: QButtonGroup = widgets["group"]
        button = group.checkedButton() if group is not None else None
        return str(button.property("code") or "") if button is not None else ""

    def _selected_choices(self) -> dict[str, str]:
        """已选中的行 → {料号: C 编号}。"""
        choices: dict[str, str] = {}
        for row, widgets in enumerate(self._rows):
            code = self._row_code(row)
            if code:
                choices[widgets["item"].pn] = code
        return choices

    def _update_buttons(self) -> None:
        count = len(self._selected_choices())
        self.apply_btn.setText(f"写入 {count} 条")
        self.apply_btn.setEnabled(count > 0)
        if self._items:
            found = sum(1 for item in self._items if item.has_compatible)
            high = len(high_confidence_choices(self._items))
            self.summary.setText(
                f"待补 {len(self._items)} 种 · 已匹配 {found} 种 · "
                f"可自动匹配 {high} 种 · 当前选择 {count} 种"
            )
        else:
            self.summary.setText("没有缺少 LCSC 编号的零件。")

    def _write(self) -> None:
        choices = self._selected_choices()
        if not choices:
            QMessageBox.information(self, "没有选择", "请先点选候选或填入手工编号。")
            return

        preview = "\n".join(
            f"{pn} → {code}" for pn, code in list(choices.items())[:12]
        )
        if len(choices) > 12:
            preview += f"\n… 另有 {len(choices) - 12} 条"
        answer = QMessageBox.question(
            self,
            "确认写入 LCSC 编号",
            f"将写入 {len(choices)} 个零件的 LCSC 编号，其它字段不变：\n\n"
            f"{preview}\n\n写入后可用「撤销本次」恢复。",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return

        try:
            applied = self.session.apply(choices)
        except ValueError as exc:
            QMessageBox.warning(self, "编号格式不对", str(exc))
            return
        if not applied:
            QMessageBox.information(self, "没有改动", "选中的编号已经存在。")
            return

        written = {change.pn for change in applied}
        self._items = [item for item in self._items if item.pn not in written]
        self._build_rows()
        self.undo_btn.setEnabled(bool(self.session.changes))
        if callable(self.on_written):
            self.on_written()
        self.summary.setText(
            f"已写入 {len(applied)} 条，剩余 {len(self._items)} 种待补。"
        )

    def _undo(self) -> None:
        if not self.session.changes:
            return
        restored = self.session.undo()
        pending = pending_items(self.store)
        self._items = [self._originals.get(item.pn, item) for item in pending]
        for item in self._items:
            self._originals[item.pn] = item
        self._build_rows()
        self.undo_btn.setEnabled(False)
        if callable(self.on_written):
            self.on_written()
        self.summary.setText(f"已撤销 {restored} 条，编号恢复为写入前的值。")

    # ---------------- 查询 ----------------
    def _start_search(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        lookup = self.lookup
        if lookup is None:
            lookup = JlcLookup(self.store.base_dir / "jlc_cache.json")
            self.lookup = lookup
        self._searched = 0
        self.apply_btn.setEnabled(False)
        self.high_btn.setEnabled(False)
        self._worker = _SearchWorker(self._items, lookup, self)
        self._worker.found.connect(self._on_found)
        self._worker.finished.connect(self._on_search_done)
        self._worker.start()

    def _on_found(self, index: int, item: BackfillItem) -> None:
        self._searched += 1
        if 0 <= index < len(self._rows):
            self._items[index] = item
            self._fill_row(index, item)
        self.summary.setText(
            f"正在查询 {self._searched}/{len(self._items)}：{item.pn}"
        )

    def _on_search_done(self) -> None:
        self.high_btn.setEnabled(True)
        self._update_buttons()

    def closeEvent(self, event) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.requestInterruption()
            self._worker.wait()
        super().closeEvent(event)


__all__ = ["LcscBackfillDialog"]
