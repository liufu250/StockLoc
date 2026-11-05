"""BOM 采购单弹窗：按需求 − 库存算缺口，补 C 编号，导 CSV / 立创清单。"""

from __future__ import annotations

import math
import re
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..bom import Analysis
from ..purchase import (
    STATE_ORDERABLE,
    STATE_UNKNOWN_STOCK,
    PurchaseLine,
    build_purchase_lines,
    code_conflicts,
    codes_path,
    lcsc_paste_text,
    load_codes,
    normalize_lcsc,
    purchase_csv,
    purchase_warnings,
    save_codes,
)
from ..store import Store, fmt_qty
from .pending_batch_dialog import PendingBatchNameDialog

C_BAD = QColor("#c62828")
C_OK = QColor("#197a45")
C_WARN = QColor("#b26a00")
C_MUTED = QColor("#8b95a7")
C_TEXT = QColor("#1b2331")

HEADERS = [
    "选",
    "状态",
    "分组",
    "料号",
    "名称",
    "封装",
    "需求",
    "库存",
    "缺口",
    "采购数",
    "立创编号",
]


class PurchaseDialog(QDialog):
    """从 BOM 分析结果生成采购单；关闭后不改 BOM 页现有分组。"""

    pendingChanged = Signal()

    def __init__(
        self, store: Store, analysis: Analysis, parent: QWidget | None = None
    ):
        super().__init__(parent)
        self.store = store
        self.analysis = analysis
        self.codes_path = codes_path(store.path)
        self.codes = load_codes(self.codes_path)
        self.lines = build_purchase_lines(
            analysis,
            store.part_map(),
            store.locations_map(),
            self.codes,
        )
        self._row_lines: list[PurchaseLine] = []
        self._conflicts: set[str] = set()
        self._filling = False

        self.setWindowTitle(f"采购单 · {analysis.root}")
        self.resize(1240, 800)
        self.setMinimumSize(980, 640)

        title = QLabel("采购单")
        title.setObjectName("section")

        self.summary = QLabel("")
        self.summary.setObjectName("summary")
        self.summary.setWordWrap(True)

        self.coverage = QLabel("")
        self.coverage.setObjectName("hint")
        self.coverage.setWordWrap(True)

        self.warn = QLabel("")
        self.warn.setObjectName("warn")
        self.warn.setWordWrap(True)
        self.warn.hide()

        hint = QLabel(
            "采购数默认按缺口向上取整，可逐行改；只有勾选的可下单行进入 CSV 和立创清单。"
            "缺 C 编号的行仍可勾选加入待入库（可以去淘宝买）。"
        )
        hint.setObjectName("hint")
        hint.setWordWrap(True)

        top = QHBoxLayout()
        top.addWidget(title)
        top.addStretch(1)
        top.addWidget(self.coverage)

        self.table = QTableWidget(0, len(HEADERS))
        self.table.setHorizontalHeaderLabels(HEADERS)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(27)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(
            QAbstractItemView.DoubleClicked
            | QAbstractItemView.EditKeyPressed
            | QAbstractItemView.AnyKeyPressed
        )
        header = self.table.horizontalHeader()
        header.setHighlightSections(False)
        for col, width in (
            (0, 42),
            (1, 94),
            (2, 58),
            (3, 180),
            (4, 160),
            (5, 76),
            (6, 58),
            (7, 58),
            (8, 58),
            (9, 76),
            (10, 104),
        ):
            header.setSectionResizeMode(col, QHeaderView.Interactive)
            self.table.setColumnWidth(col, width)
        header.setSectionResizeMode(4, QHeaderView.Stretch)
        self.table.itemChanged.connect(self._on_item_changed)

        preview_label = QLabel(
            "立创下单清单（Tab 分隔，末尾带换行；只含勾选的可下单行）"
        )
        preview_label.setObjectName("hint")
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setFixedHeight(124)
        self.preview.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.preview.setFont(QFont("Consolas", 9))
        self.preview.setPlaceholderText("（没有可下单的勾选行）")

        self.status = QLabel("")
        self.status.setObjectName("hint")
        self.status.setWordWrap(True)

        self.select_all = QCheckBox("全选可下单")
        self.select_all.setChecked(True)
        self.select_all.toggled.connect(self._toggle_all)

        self.copy_btn = QPushButton("复制立创清单")
        self.copy_btn.setObjectName("accent")
        self.copy_btn.clicked.connect(self._copy)

        self.csv_btn = QPushButton("导出 CSV…")
        self.csv_btn.clicked.connect(self._export_csv)

        self.pending_btn = QPushButton("加入待入库")
        self.pending_btn.clicked.connect(self._add_pending)

        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.accept)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        bottom.addWidget(self.select_all)
        bottom.addWidget(self.copy_btn)
        bottom.addWidget(self.csv_btn)
        bottom.addWidget(self.pending_btn)
        bottom.addStretch(1)
        bottom.addWidget(close_btn)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 12)
        layout.setSpacing(9)
        layout.addLayout(top)
        layout.addWidget(self.summary)
        layout.addWidget(self.coverage)
        layout.addWidget(hint)
        layout.addWidget(self.warn)
        layout.addWidget(self.table, 1)
        layout.addWidget(preview_label)
        layout.addWidget(self.preview)
        layout.addWidget(self.status)
        layout.addLayout(bottom)

        self.finished.connect(lambda _result: self._persist_codes())
        self._fill_table()

    # ---------------- 表格 ----------------

    def _fill_table(self) -> None:
        self._row_lines = list(self.lines)
        self._filling = True
        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(0)
            self.table.setRowCount(len(self._row_lines))
            for row, line in enumerate(self._row_lines):
                self._make_row(row, line)
        finally:
            self.table.setUpdatesEnabled(True)
            self._filling = False
        self._refresh_conflicts()
        self._refresh_summary()
        self._update_preview()

    def _make_row(self, row: int, line: PurchaseLine) -> None:
        check = QTableWidgetItem("")
        check.setTextAlignment(Qt.AlignCenter)
        self._apply_check_flags(check, line)
        self.table.setItem(row, 0, check)

        state = QTableWidgetItem(line.state)
        state.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        state.setForeground(self._state_color(line.state))
        font = QFont(self.font())
        font.setBold(True)
        state.setFont(font)
        self.table.setItem(row, 1, state)

        values = [
            line.group,
            line.pn,
            line.name or "（未建档）",
            line.package,
            fmt_qty(line.need),
            fmt_qty(line.stock) if line.counted else "—",
            fmt_qty(line.shortage) if line.shortage is not None else "—",
        ]
        for offset, text in enumerate(values, start=2):
            item = QTableWidgetItem(text)
            item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            if offset in (6, 7, 8):
                item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            if offset == 4 and not line.name:
                item.setForeground(C_MUTED)
            if offset == 7 and line.counted and line.stock < 0:
                item.setForeground(C_BAD)
            self.table.setItem(row, offset, item)

        qty = QTableWidgetItem(
            str(line.buy_qty) if line.buy_qty is not None else "—"
        )
        qty.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        flags = Qt.ItemIsEnabled | Qt.ItemIsSelectable
        if line.checkable:
            flags |= Qt.ItemIsEditable
        qty.setFlags(flags)
        self.table.setItem(row, 9, qty)

        code = QTableWidgetItem(line.lcsc)
        code.setFlags(
            Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsEditable
        )
        code.setForeground(
            C_BAD if line.lcsc and line.lcsc in self._conflicts else C_TEXT
        )
        self.table.setItem(row, 10, code)

        tip = self._row_tip(line)
        for col in range(len(HEADERS)):
            item = self.table.item(row, col)
            if item is not None:
                item.setToolTip(tip)

    def _apply_check_flags(
        self, item: QTableWidgetItem, line: PurchaseLine
    ) -> None:
        flags = Qt.ItemIsEnabled | Qt.ItemIsSelectable
        if line.checkable:
            flags |= Qt.ItemIsUserCheckable
            item.setFlags(flags)
            item.setCheckState(Qt.Checked if line.checked else Qt.Unchecked)
            item.setText("")
            item.setForeground(C_TEXT)
        else:
            item.setFlags(flags)
            item.setCheckState(Qt.Unchecked)
            item.setText("—")
            item.setForeground(C_MUTED)

    @staticmethod
    def _row_tip(line: PurchaseLine) -> str:
        parts = [
            f"{line.pn}  {line.name or '（未建档）'}",
            f"需求 {fmt_qty(line.need)} · 库存 "
            f"{fmt_qty(line.stock) if line.counted else '未知'} · 缺口 "
            f"{fmt_qty(line.shortage) if line.shortage is not None else '—'}",
            f"状态：{line.state}",
        ]
        if line.package:
            parts.append(f"封装：{line.package}")
        if line.voltage:
            parts.append(f"耐压：{line.voltage}")
        if line.meta_text:
            parts.append(f"属性：{line.meta_text}")
        if line.locations:
            parts.append(f"位置：{line.locations}")
        if line.link:
            parts.append(f"链接：{line.link}")
        if line.multi_package:
            parts.append("同一料号有多个封装，C 编号按「料号+封装」保存")
        if line.unit:
            parts.append(f"单位：{line.unit}")
        return "\n".join(parts)

    @staticmethod
    def _state_color(state: str) -> QColor:
        if state == STATE_ORDERABLE:
            return C_OK
        if state == STATE_UNKNOWN_STOCK:
            return C_WARN
        return C_BAD

    def _refresh_row(self, row: int) -> None:
        line = self._row_lines[row]
        self._filling = True
        try:
            check = self.table.item(row, 0)
            if check is not None:
                self._apply_check_flags(check, line)
            state = self.table.item(row, 1)
            if state is not None:
                state.setText(line.state)
                state.setForeground(self._state_color(line.state))
            qty = self.table.item(row, 9)
            if qty is not None:
                qty.setText(
                    str(line.buy_qty) if line.buy_qty is not None else "—"
                )
                flags = Qt.ItemIsEnabled | Qt.ItemIsSelectable
                if line.checkable:
                    flags |= Qt.ItemIsEditable
                qty.setFlags(flags)
            code = self.table.item(row, 10)
            if code is not None:
                code.setForeground(
                    C_BAD
                    if line.code_invalid
                    or (line.lcsc and line.lcsc in self._conflicts)
                    else C_TEXT
                )
        finally:
            self._filling = False

    # ---------------- 交互 ----------------

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._filling:
            return
        row = item.row()
        if not (0 <= row < len(self._row_lines)):
            return
        line = self._row_lines[row]
        col = item.column()
        if col == 0:
            if line.checkable:
                line.checked = item.checkState() == Qt.Checked
            self._refresh_summary()
            self._update_preview()
        elif col == 9:
            self._edit_qty(row, line, item)
        elif col == 10:
            self._edit_code(row, line, item)

    def _edit_qty(
        self, row: int, line: PurchaseLine, item: QTableWidgetItem
    ) -> None:
        text = item.text().strip()
        try:
            value = int(math.ceil(float(text)))
        except ValueError:
            value = None
        if value is None or value < 1:
            self._filling = True
            try:
                item.setText(
                    str(line.buy_qty) if line.buy_qty is not None else "—"
                )
            finally:
                self._filling = False
            self.status.setText("采购数必须是大于 0 的整数")
            return
        if value != line.buy_qty:
            line.buy_qty = value
            self._filling = True
            try:
                item.setText(str(value))
            finally:
                self._filling = False
        self._refresh_summary()
        self._update_preview()

    def _edit_code(
        self, row: int, line: PurchaseLine, item: QTableWidgetItem
    ) -> None:
        raw = item.text().strip()
        code = normalize_lcsc(raw)
        was_orderable = line.orderable
        if raw and not code:
            # 非法输入不写回档案，避免把原来的正确编号清掉。
            line.code_invalid = True
            line.code_dirty = False
            self.status.setText("C 编号格式应为 C 加数字，例如 C25804")
        else:
            line.code_invalid = False
            line.lcsc = code
            line.code_dirty = True
            if not was_orderable and line.orderable:
                line.checked = True
        self._filling = True
        try:
            if code:
                item.setText(code)
            item.setForeground(C_BAD if line.code_invalid else C_TEXT)
        finally:
            self._filling = False
        self._refresh_row(row)
        self._refresh_conflicts()
        self._refresh_summary()
        self._update_preview()

    def _toggle_all(self, checked: bool) -> None:
        if self._filling:
            return
        for line in self.lines:
            if line.orderable:
                line.checked = bool(checked)
        self._filling = True
        try:
            for row, line in enumerate(self._row_lines):
                item = self.table.item(row, 0)
                if item is not None and line.checkable:
                    item.setCheckState(
                        Qt.Checked if line.checked else Qt.Unchecked
                    )
        finally:
            self._filling = False
        self._refresh_summary()
        self._update_preview()

    # ---------------- 汇总 / 预览 ----------------

    def _refresh_summary(self) -> None:
        order = [line for line in self.lines if line.orderable]
        checked = [line for line in order if line.checked]
        todo = [line for line in self.lines if not line.orderable]
        pending = [
            line for line in self.lines if line.checked and line.checkable
        ]
        total_qty = sum(int(line.buy_qty or 0) for line in checked)
        self.summary.setText(
            f"{self.analysis.root} × {fmt_qty(self.analysis.qty)}　·　"
            f"可下单 {len(order)} 项（已选 {len(checked)}，共 {total_qty} 个）"
            f"　·　待补 {len(todo)} 项"
        )

        parts = self.store.parts()
        with_code = sum(
            1 for part in parts if normalize_lcsc(part.get("lcsc", ""))
        )
        local = len(self.codes)
        self.coverage.setText(
            f"档案覆盖：{len(parts)} 个料号 / {with_code} 个有 C 编号"
            + (f"　·　本地多封装编号 {local} 条" if local else "")
        )

        self.copy_btn.setEnabled(bool(checked))
        self.pending_btn.setEnabled(bool(pending))
        all_checked = bool(order) and all(line.checked for line in order)
        self.select_all.blockSignals(True)
        self.select_all.setChecked(all_checked)
        self.select_all.blockSignals(False)
        self.select_all.setEnabled(bool(order))

    def _update_preview(self) -> None:
        text = lcsc_paste_text(self.lines)
        self.preview.setPlainText(text)
        if not text:
            self.preview.setPlaceholderText("（没有可下单的勾选行）")

    def _refresh_conflicts(self) -> None:
        self._conflicts = set(code_conflicts(self.lines))
        self._filling = True
        try:
            for row, line in enumerate(self._row_lines):
                item = self.table.item(row, 10)
                if item is not None:
                    item.setForeground(
                        C_BAD
                        if line.code_invalid
                        or (line.lcsc and line.lcsc in self._conflicts)
                        else C_TEXT
                    )
        finally:
            self._filling = False
        warnings = purchase_warnings(self.lines)
        if warnings:
            self.warn.setText(
                "　".join(f"⚠ {text}" for text in warnings[:3])
            )
            self.warn.setToolTip("\n".join(warnings))
            self.warn.show()
        else:
            self.warn.setToolTip("")
            self.warn.hide()

    # ---------------- 导出 / 待入库 ----------------

    def _persist_codes(self) -> None:
        """把弹窗里改过的 C 编号写回料号档案或本地多封装映射。"""
        local = dict(self.codes)
        changed_local = False
        for line in self.lines:
            if not line.code_dirty or line.code_invalid:
                continue
            if line.multi_package:
                if line.lcsc:
                    if local.get(line.pn) != line.lcsc:
                        local[line.pn] = line.lcsc
                        changed_local = True
                elif line.pn in local:
                    del local[line.pn]
                    changed_local = True
            else:
                current = normalize_lcsc(
                    (self.store.part(line.part_pn) or {}).get("lcsc", "")
                )
                if current != line.lcsc:
                    self.store.set_part_lcsc(line.part_pn, line.lcsc)
            line.code_dirty = False
        if changed_local:
            save_codes(self.codes_path, local)
            self.codes = local
        self._refresh_summary()

    def _copy(self) -> None:
        self._persist_codes()
        text = lcsc_paste_text(self.lines)
        if not text:
            QMessageBox.information(
                self,
                "没有可复制的行",
                "先勾选可下单的行，或补上 C 编号。",
            )
            return
        QApplication.clipboard().setText(text)
        count = len(text.rstrip("\n").splitlines())
        self.status.setText(
            f"已复制 {count} 个 C 编号（Tab 分隔，末尾带换行）到剪贴板"
        )

    def _export_csv(self) -> None:
        self._persist_codes()
        safe = re.sub(r'[<>:"/\\|?*]', "_", self.analysis.root)
        default = f"{safe}_采购单.csv"
        path, _ = QFileDialog.getSaveFileName(
            self, "导出采购单", default, "CSV (*.csv)"
        )
        if not path:
            return
        try:
            Path(path).write_text(
                purchase_csv(self.analysis, self.lines),
                encoding="utf-8-sig",
            )
        except OSError as exc:
            QMessageBox.warning(self, "导出失败", str(exc))
            return
        self.status.setText(f"已导出：{path}")
        QMessageBox.information(self, "已导出", f"已保存到：\n{path}")

    def _add_pending(self) -> None:
        self._persist_codes()
        items = [
            (line.pn, line.buy_qty)
            for line in self.lines
            if line.checked and line.checkable and line.buy_qty is not None
        ]
        if not items:
            QMessageBox.information(
                self, "没有可加入的行", "先勾选要加入待入库的行。"
            )
            return
        existing = self.store.pending_parts()
        already = sorted({pn for pn, _qty in items if pn in existing})
        suggested = (
            f"采购单 · {self.analysis.root} · "
            f"{datetime.now().strftime('%Y-%m-%d %H:%M')}"
        )
        dlg = PendingBatchNameDialog(
            self.store, self, source="采购单", default_name=suggested
        )
        if dlg.exec() != PendingBatchNameDialog.DialogCode.Accepted:
            return
        name = dlg.chosen_name()
        batch_id = self.store.create_pending_batch(name, "采购单", items)
        batch = self.store.pending_batch(batch_id)
        shown = batch.name if batch is not None else name
        text = f"已把 {len(items)} 项加入待入库「{shown}」"
        if already:
            text += f"；{len(already)} 项原本已在待入库，已按现有规则处理"
            self.status.setToolTip("原本已在待入库：\n" + "\n".join(already))
        else:
            self.status.setToolTip("")
        self.status.setText(text)
        self.pendingChanged.emit()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._persist_codes()
        super().closeEvent(event)
