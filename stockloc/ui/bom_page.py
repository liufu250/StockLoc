"""BOM 分析页面：导入、展开、齐套与采购清单。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..bom import (
    Analysis,
    NeedRow,
    analyze,
    display_pn,
    group_needs,
    needs_csv,
    package_of,
    split_needs,
    split_spec,
)
from ..categories import category_text
from ..dialogs import BomImportDialog
from ..store import Store, fmt_qty
from .purchase_dialog import PurchaseDialog

C_BAD = QColor("#c62828")
C_OK = QColor("#197a45")
C_WARN = QColor("#b26a00")
C_MUTED = QColor("#8b95a7")
C_PENDING = QColor("#2f6fed")


class BomPage(QWidget):
    locateRequested = Signal(int, int, int)
    pendingChanged = Signal()

    def __init__(self, store: Store, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self.analysis: Analysis | None = None
        self._matched: list[NeedRow] = []
        self._buy: list[NeedRow] = []
        self._pending: set[str] = set()
        self._filling = False
        self._updating_item = False

        # ---- 左：参数 ----
        title = QLabel("分析参数")
        title.setObjectName("section")

        self.root = QComboBox()
        self.root.setEditable(True)
        self.root.setInsertPolicy(QComboBox.NoInsert)
        self.root.lineEdit().setPlaceholderText("根件料号，例如 PCB-CTRL-V1")
        self.root.lineEdit().returnPressed.connect(self.run)
        self.root.currentTextChanged.connect(self._sync_qty_enabled)

        self.qty = QDoubleSpinBox()
        self.qty.setDecimals(0)
        self.qty.setRange(1, 999_999)
        self.qty.setValue(1)
        self.qty.setAlignment(Qt.AlignRight)

        self.run_btn = QPushButton("运行分析")
        self.run_btn.setObjectName("accent")
        self.run_btn.clicked.connect(self.run)

        qty_row = QHBoxLayout()
        qty_row.addWidget(QLabel("投入数量"))
        qty_row.addWidget(self.qty, 1)

        self.bom_info = QLabel("BOM 库为空")
        self.bom_info.setObjectName("hint")
        self.bom_info.setWordWrap(True)

        self.import_btn = QPushButton("导入 BOM…")
        self.import_btn.clicked.connect(self.import_bom)
        self.clear_btn = QPushButton("清空 BOM")
        self.clear_btn.clicked.connect(self.clear_bom)

        tip = QLabel(
            "支持多层 BOM：父件 → 子件 → 用量；电阻/电容按「值-封装」匹配库存。\n"
            "有位置/库存的料在上，没匹配到或库存为 0 的料在下面；"
            "按电阻、电容、芯片、连接器、其他分组，电阻/电容先按封装再按值升序；"
            "采购行可打勾标记待入库。"
        )
        tip.setObjectName("hint")
        tip.setWordWrap(True)

        left = QVBoxLayout()
        left.setSpacing(10)
        left.addWidget(title)
        left.addWidget(self.root)
        left.addLayout(qty_row)
        left.addWidget(self.run_btn)
        left.addSpacing(10)
        left.addWidget(QLabel("BOM 数据"))
        left.addWidget(self.bom_info)
        left.addLayout(self._hbox(self.import_btn, self.clear_btn))
        left.addWidget(tip)
        left.addStretch(1)
        left_box = QWidget()
        left_box.setLayout(left)
        left_box.setFixedWidth(300)

        # ---- 右：结果 ----
        self.summary = QLabel("导入 BOM 后运行分析")
        self.summary.setObjectName("summary")
        self.summary.setWordWrap(True)

        self.warn = QLabel("")
        self.warn.setObjectName("warn")
        self.warn.setWordWrap(True)
        self.warn.hide()

        self.purchase_btn = QPushButton("采购单…")
        self.purchase_btn.setToolTip(
            "按需求 − 库存列出所有缺口（含部分缺料），生成 CSV 和立创 C 编号清单"
        )
        self.purchase_btn.setEnabled(False)
        self.purchase_btn.clicked.connect(self.open_purchase)

        self.export_btn = QPushButton("导出 CSV")
        self.export_btn.setEnabled(False)
        self.export_btn.clicked.connect(self.export_csv)

        head = QHBoxLayout()
        head.addWidget(self.summary, 1)
        head.addWidget(self.purchase_btn, 0, Qt.AlignTop)
        head.addWidget(self.export_btn, 0, Qt.AlignTop)

        self.matched_tree = self._tree(with_pending=False)
        self.buy_tree = self._tree(with_pending=True)
        self.matched_tree.itemDoubleClicked.connect(self._tree_double_click)
        self.buy_tree.itemDoubleClicked.connect(self._tree_double_click)
        self.buy_tree.itemChanged.connect(self._buy_item_changed)

        matched_box = self._section(
            "已匹配（有位置/库存）",
            "双击一行跳到该物料的第一个库位；双击组名展开/收起",
            self.matched_tree,
        )
        buy_box = self._section(
            "需要采购（无位置或库存为 0）",
            "打勾标记待入库；双击组名展开/收起；右上「采购单…」按缺口生成完整采购单",
            self.buy_tree,
        )

        split = QSplitter(Qt.Vertical)
        split.addWidget(matched_box)
        split.addWidget(buy_box)
        split.setSizes([400, 320])
        split.setChildrenCollapsible(False)

        right = QVBoxLayout()
        right.setSpacing(10)
        right.addLayout(head)
        right.addWidget(self.warn)
        right.addWidget(split, 1)
        right_box = QWidget()
        right_box.setLayout(right)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(16)
        layout.addWidget(left_box)
        layout.addWidget(right_box, 1)

        self.refresh()

    # ---------------- 组件 ----------------
    @staticmethod
    def _hbox(a: QWidget, b: QWidget) -> QHBoxLayout:
        box = QHBoxLayout()
        box.setSpacing(8)
        box.addWidget(a)
        box.addWidget(b)
        return box

    def _tree(self, with_pending: bool) -> QTreeWidget:
        headers = ["料号", "名称", "需求", "库存", "缺口", "状态", "位置", "备注"]
        if with_pending:
            headers.append("待入库")
        tree = QTreeWidget()
        tree.setColumnCount(len(headers))
        tree.setHeaderLabels(headers)
        tree.setRootIsDecorated(True)
        tree.setItemsExpandable(True)
        tree.setExpandsOnDoubleClick(False)
        tree.setAlternatingRowColors(True)
        tree.setSelectionBehavior(QAbstractItemView.SelectRows)
        tree.setSelectionMode(QAbstractItemView.SingleSelection)
        tree.setEditTriggers(QAbstractItemView.NoEditTriggers)
        tree.setUniformRowHeights(True)
        tree.setIndentation(16)
        header = tree.header()
        header.setHighlightSections(False)
        widths = {0: 180, 2: 70, 3: 70, 4: 70, 5: 60, 6: 180, 7: 170}
        if with_pending:
            widths[8] = 70
            tree.headerItem().setTextAlignment(8, Qt.AlignCenter)
            tree.headerItem().setToolTip(
                8, "打勾表示已下单/等待来料；保存匹配的格位后会自动清除"
            )
        for col, width in widths.items():
            header.setSectionResizeMode(col, QHeaderView.Interactive)
            tree.setColumnWidth(col, width)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        return tree

    @staticmethod
    def _section(title: str, hint: str, widget: QWidget) -> QWidget:
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        row = QHBoxLayout()
        label = QLabel(title)
        label.setObjectName("section")
        note = QLabel(hint)
        note.setObjectName("hint")
        row.addWidget(label)
        row.addStretch(1)
        row.addWidget(note)
        layout.addLayout(row)
        layout.addWidget(widget, 1)
        return box

    def _sync_qty_enabled(self) -> None:
        self.qty.setEnabled(bool(self.store.bom_count()))

    # ---------------- 数据 ----------------
    def refresh(self) -> None:
        parents = self.store.bom_parents()
        current = self.root.currentText().strip()
        self.root.blockSignals(True)
        self.root.clear()
        self.root.addItems(parents)
        if current:
            self.root.setCurrentText(current)
        elif parents:
            self.root.setCurrentIndex(0)
        self.root.blockSignals(False)

        count = self.store.bom_count()
        if count:
            self.bom_info.setText(f"{count} 行 · {len(parents)} 个父件")
        else:
            self.bom_info.setText("BOM 库为空，先导入或粘贴")
        self.clear_btn.setEnabled(bool(count))
        self.run_btn.setEnabled(bool(count))
        self.qty.setEnabled(bool(count))
        self.refresh_pending()

    def import_bom(self) -> None:
        dlg = BomImportDialog(self.root.currentText().strip(), self)
        if dlg.exec() != BomImportDialog.Accepted:
            return
        try:
            added = self.store.add_bom_rows(dlg.rows, replace=not dlg.append_mode)
            dlg.apply_metadata(self.store)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "导入失败", str(exc))
            return
        self.refresh()
        parents = self.store.bom_parents()
        if parents and not self.root.currentText().strip():
            self.root.setCurrentText(parents[0])
        QMessageBox.information(
            self, "导入完成", f"已写入 {added} 行 BOM。\n现在点「运行分析」。"
        )

    def clear_bom(self) -> None:
        if not self.store.bom_count():
            return
        answer = QMessageBox.question(self, "清空 BOM", "删除 BOM 库中的全部行？")
        if answer != QMessageBox.Yes:
            return
        self.store.clear_bom()
        self.analysis = None
        self._matched.clear()
        self._buy.clear()
        self.matched_tree.clear()
        self.buy_tree.clear()
        self.summary.setText("导入 BOM 后运行分析")
        self.warn.hide()
        self.export_btn.setEnabled(False)
        self.purchase_btn.setEnabled(False)
        self.refresh()

    # ---------------- 分析 ----------------
    def run(self) -> None:
        root = self.root.currentText().strip()
        if not root:
            QMessageBox.warning(self, "缺少根件", "请填写要做分析的根件料号。")
            return
        children = self.store.bom_children()
        if root not in children:
            QMessageBox.warning(
                self,
                "没有 BOM",
                f"BOM 库里没有以「{root}」为父件的行。\n"
                "请确认料号，或先导入该产品的 BOM。",
            )
            return

        analysis = analyze(
            root=root,
            qty=self.qty.value(),
            children=children,
            parts=self.store.part_map(),
            stock=self.store.stock_map(),
            locations=self.store.locations_map(),
            uncounted=self.store.uncounted_set(),
        )
        self.analysis = analysis
        self._fill(analysis)
        self.export_btn.setEnabled(True)
        self.purchase_btn.setEnabled(True)

    def open_purchase(self) -> None:
        """打开采购单弹窗；数据来自当前分析结果。"""
        if self.analysis is None:
            self.run()
            if self.analysis is None:
                return
        dlg = PurchaseDialog(self.store, self.analysis, self)
        dlg.pendingChanged.connect(self.pendingChanged.emit)
        dlg.exec()
        self.refresh_pending()

    def _fill(self, analysis: Analysis) -> None:
        self._matched, self._buy = split_needs(analysis.needs)

        pending = self.store.pending_parts()
        stale = {row.pn for row in self._matched if row.pn in pending}
        for pn in stale:
            self.store.set_pending(pn, False)
        self._pending = pending - stale
        if stale:
            self.pendingChanged.emit()

        self._filling = True
        try:
            self._fill_tree(self.matched_tree, self._matched, with_pending=False)
            self._fill_tree(self.buy_tree, self._buy, with_pending=True)
        finally:
            self._filling = False

        self.summary.setText(self._summary_text())
        if analysis.warnings:
            self.warn.setText("　".join(f"⚠ {w}" for w in analysis.warnings))
            self.warn.show()
        else:
            self.warn.hide()

    def _fill_tree(
        self, tree: QTreeWidget, rows: list[NeedRow], with_pending: bool
    ) -> None:
        tree.clear()
        bold = QFont(self.font())
        bold.setBold(True)
        for group, items in group_needs(rows):
            group_item = QTreeWidgetItem([f"{group}（{len(items)}）"])
            group_item.setFirstColumnSpanned(True)
            group_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            group_font = QFont(self.font())
            group_font.setBold(True)
            group_item.setFont(0, group_font)
            group_item.setForeground(0, QColor("#55607a"))
            group_item.setBackground(0, QColor("#f3f6fb"))
            group_item.setToolTip(0, "双击展开/收起")
            for row in items:
                group_item.addChild(self._need_item(row, with_pending, bold))
            tree.addTopLevelItem(group_item)
            group_item.setExpanded(True)

    def _need_item(
        self, row: NeedRow, with_pending: bool, bold: QFont
    ) -> QTreeWidgetItem:
        bad = row.counted and row.shortage > 1e-9
        name_text = category_text(row.name) if row.name else ""
        values = [
            display_pn(row.pn),
            name_text or "（未建档）",
            fmt_qty(row.need),
            fmt_qty(row.stock) if row.counted else "—",
            fmt_qty(row.shortage) if bad else "—",
            row.status,
            row.locations or "—",
            row.meta_text or "—",
        ]
        if with_pending:
            values.append("")
        item = QTreeWidgetItem(values)
        item.setFlags(item.flags() & ~Qt.ItemIsEditable)
        item.setData(0, Qt.UserRole, row)
        item.setFont(0, bold)
        for col in (2, 3, 4):
            item.setTextAlignment(col, Qt.AlignRight | Qt.AlignVCenter)
        if bad:
            item.setForeground(4, C_BAD)
            item.setFont(4, bold)
        if not row.counted:
            item.setForeground(3, C_MUTED)
        item.setForeground(5, self._status_color(row))
        if not row.name:
            item.setForeground(1, C_MUTED)
        if not row.locations:
            item.setForeground(6, C_MUTED)
        tip = (
            f"{display_pn(row.pn)} {name_text or '（未建档）'}\n"
            f"需求 {fmt_qty(row.need)}{row.unit} · "
            f"库存 {fmt_qty(row.stock)}\n状态：{row.status}　"
            f"位置：{row.locations or '无'}"
        )
        if row.meta_text:
            tip += f"\n属性：{row.meta_text}"
        for col in range(len(values)):
            item.setToolTip(col, tip)

        if with_pending:
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(
                8, Qt.Checked if row.pn in self._pending else Qt.Unchecked
            )
            item.setTextAlignment(8, Qt.AlignCenter)
            if row.pn in self._pending:
                self._apply_pending_style(item, row, True)
        return item

    @staticmethod
    def _status_color(row: NeedRow) -> QColor:
        if not row.counted:
            return C_WARN
        return C_BAD if row.shortage > 1e-9 else C_OK

    def _apply_pending_style(
        self, item: QTreeWidgetItem, row: NeedRow, pending: bool
    ) -> None:
        if pending:
            item.setText(5, "待入库")
            item.setForeground(5, C_PENDING)
            font = QFont(self.font())
            font.setBold(True)
            item.setFont(5, font)
        else:
            item.setText(5, row.status)
            item.setForeground(5, self._status_color(row))
            font = QFont(self.font())
            item.setFont(5, font)

    def refresh_pending(self) -> None:
        """库位保存后同步待入库勾选，不必重跑整次分析。"""
        self._pending = self.store.pending_parts()
        if self.analysis is None:
            return
        self._filling = True
        try:
            for i in range(self.buy_tree.topLevelItemCount()):
                group = self.buy_tree.topLevelItem(i)
                for j in range(group.childCount()):
                    item = group.child(j)
                    row = item.data(0, Qt.UserRole)
                    if not isinstance(row, NeedRow):
                        continue
                    pending = row.pn in self._pending
                    item.setCheckState(8, Qt.Checked if pending else Qt.Unchecked)
                    self._apply_pending_style(item, row, pending)
        finally:
            self._filling = False
        self.summary.setText(self._summary_text())

    def _summary_text(self) -> str:
        analysis = self.analysis
        if analysis is None:
            return "导入 BOM 后运行分析"
        rate = analysis.ready_rate
        rate_text = "—" if rate is None else f"{rate:.0%}"
        pending_count = sum(1 for row in self._buy if row.pn in self._pending)
        return (
            f"{analysis.root} × {fmt_qty(analysis.qty)}　·　"
            f"物料 {len(analysis.needs)} 项　·　"
            f"已匹配 {len(self._matched)} 项　·　"
            f"待采购 {len(self._buy)} 项（待入库 {pending_count}）　·　"
            f"缺料 {analysis.shortage_lines} 项　·　齐套率 {rate_text}"
        )

    # ---------------- 交互 ----------------
    def _tree_double_click(self, item: QTreeWidgetItem, _column: int) -> None:
        row = item.data(0, Qt.UserRole)
        if isinstance(row, NeedRow):
            self._locate_row(row)
        else:
            item.setExpanded(not item.isExpanded())

    def _buy_item_changed(self, item: QTreeWidgetItem, column: int) -> None:
        if self._filling or self._updating_item or column != 8:
            return
        row = item.data(0, Qt.UserRole)
        if not isinstance(row, NeedRow):
            return
        pending = item.checkState(7) == Qt.Checked
        self.store.set_pending(row.pn, pending)
        if pending:
            self._pending.add(row.pn)
        else:
            self._pending.discard(row.pn)
        self._updating_item = True
        try:
            self._apply_pending_style(item, row, pending)
        finally:
            self._updating_item = False
        self.summary.setText(self._summary_text())
        self.pendingChanged.emit()

    def _locate_row(self, row: NeedRow) -> None:
        locs = self.store.locations(row.part_pn or row.pn)
        if row.part_pn and row.part_pn != row.pn:
            _base, spec = split_spec(row.pn)
            if spec:
                locs = [slot for slot in locs if package_of(slot.spec) == spec]
        if locs:
            self.locateRequested.emit(locs[0].box_id, locs[0].row, locs[0].col)

    def export_csv(self) -> None:
        if not self.analysis:
            return
        default = f"{self.analysis.root}_BOM分析.csv"
        path, _ = QFileDialog.getSaveFileName(self, "导出分析结果", default, "CSV (*.csv)")
        if not path:
            return
        try:
            Path(path).write_text(
                needs_csv(self.analysis, self._pending), encoding="utf-8-sig"
            )
        except OSError as exc:
            QMessageBox.warning(self, "导出失败", str(exc))
            return
        QMessageBox.information(self, "已导出", f"已保存到：\n{path}")
