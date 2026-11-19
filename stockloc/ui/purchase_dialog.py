"""BOM 采购单弹窗：按需求 − 库存算缺口，补 C 编号，导 CSV / 立创清单。"""

from __future__ import annotations

import math
import re
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import (
    QItemSelectionModel,
    QModelIndex,
    QSettings,
    QThread,
    QTimer,
    Qt,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QFont,
    QFontDatabase,
    QKeySequence,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..bom import Analysis
from ..jlc import JlcLookup
from ..lcsc_match import (
    MatchResult,
    MatchSpec,
    ScoredPart,
    find_cheapest,
    spec_from_line,
)
from ..purchase import (
    FILTER_ALL,
    FILTER_CHECKED,
    FILTER_ORDERABLE,
    FILTER_TODO,
    GROUP_ALL,
    STATE_MISSING_CODE,
    STATE_ORDERABLE,
    STATE_UNARCHIVED,
    STATE_UNKNOWN_STOCK,
    PurchaseLine,
    build_purchase_lines,
    code_conflicts,
    codes_path,
    filter_purchase_lines,
    lcsc_paste_text,
    load_codes,
    normalize_lcsc,
    purchase_csv,
    purchase_stats,
    purchase_warnings,
    save_codes,
)
from ..store import Store, fmt_qty
from .pending_batch_dialog import PendingBatchNameDialog
from .shortcuts import keys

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

HEADER_TIPS = [
    "勾选后进入立创清单 / 待入库",
    "可下单 = 已建档且有 C 编号；待补 = 缺 C 编号 / 库存未知 / 未建档",
    "BOM 分组（电阻 / 电容 / 芯片 / 连接器 / 其他）",
    "BOM 料号；多封装料号按「料号+封装」保存 C 编号",
    "料号档案里的名称",
    "封装（0603 / LQFP48 …）",
    "需求 = 单机用量 × 投入数量",
    "当前库存；数量未知显示 —",
    "缺口 = 需求 − 库存；库存为负时按账面计算",
    "采购数默认缺口向上取整，可逐行改",
    "立创 C 编号，双击编辑；重复使用会标红",
]

# 第一次点数字列时按从大到小排，采购时先看缺口最大的。
_NUMERIC_COLUMNS = (6, 7, 8, 9)
_STATE_RANK = {
    STATE_ORDERABLE: 0,
    STATE_MISSING_CODE: 1,
    STATE_UNKNOWN_STOCK: 2,
    STATE_UNARCHIVED: 3,
}


def _natural_key(text: str) -> list[tuple[int, object]]:
    """料号里的数字按数值比较：1K < 10K < 100nF。"""
    return [
        (0, int(part)) if part.isdigit() else (1, part.casefold())
        for part in re.split(r"(\d+)", text or "")
        if part
    ]


class _AutoMatchWorker(QThread):
    """后台逐行查立创；每行最多 2 次请求，JlcLookup 自己限速。"""

    found = Signal(int, object, object)  # index, line, MatchResult
    progress = Signal(int, int, str)  # done, total, pn

    def __init__(
        self,
        lines: list[PurchaseLine],
        lookup: JlcLookup,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._lines = list(lines)
        self._lookup = lookup

    def run(self) -> None:
        total = len(self._lines)
        for index, line in enumerate(self._lines):
            if self.isInterruptionRequested():
                break
            try:
                spec = spec_from_line(line)
                result = find_cheapest(self._lookup, spec)
            except Exception as exc:  # 不把线程异常抛给 Qt
                result = MatchResult(
                    spec=MatchSpec(pn=line.pn),
                    error=f"查询失败：{exc}",
                )
            self.found.emit(index, line, result)
            self.progress.emit(index + 1, total, line.pn)


_ORPHAN_WORKERS: list[_AutoMatchWorker] = []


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
        self._sort_col: int | None = None
        self._sort_desc = False
        self._sort_click = 0
        self._group_rank = {
            group: index
            for index, group in enumerate(
                dict.fromkeys(line.group for line in self.lines if line.group)
            )
        }
        self._settings = QSettings("stockloc", "purchase")
        self._coverage_text = self._build_coverage_text()
        self._match_worker: _AutoMatchWorker | None = None
        self._match_lookup: JlcLookup | None = None
        self._match_results: dict[int, MatchResult] = {}
        self._match_info: dict[int, ScoredPart] = {}
        self._match_targets: list[PurchaseLine] = []
        self._matching = False
        self._closing = False

        self.setWindowTitle(f"采购单 · {analysis.root}")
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
            keys(
                "采购数默认按缺口向上取整，可逐行改；只有勾选的可下单行进入 CSV 和立创清单。"
                "缺 C 编号的行仍可勾选加入待入库（可以去淘宝买）。\n"
                "「自动匹配 C 编号」会联网按阻值/容值、封装、耐压、介质、精度筛候选，"
                "再按采购数量选最低价，只匹配缺编号的可勾选行。\n"
                "点表头排序（再点反向、第三次恢复分组顺序）；右键可批量勾选、改采购数或打开链接；"
                "Ctrl+F 搜索，Ctrl+Shift+C 复制清单，Ctrl+E 导出。"
            )
        )
        hint.setObjectName("hint")
        hint.setWordWrap(True)

        top = QHBoxLayout()
        top.addWidget(title)
        top.addStretch(1)

        self.search = QLineEdit()
        self.search.setPlaceholderText(
            keys("搜索料号 / 名称 / 封装 / C 编号 / 位置 / 备注（Ctrl+F）")
        )
        self.search.setClearButtonEnabled(True)

        self.status_filter = QComboBox()
        self.status_filter.addItems(
            [FILTER_ALL, FILTER_ORDERABLE, FILTER_TODO, FILTER_CHECKED]
        )
        self.status_filter.setItemData(
            2, "缺 C 编号 / 库存未知 / 未建档", Qt.ToolTipRole
        )
        self.status_filter.setMinimumWidth(96)

        self.group_filter = QComboBox()
        self.group_filter.addItem(GROUP_ALL)
        self.group_filter.addItems(list(self._group_rank))
        self.group_filter.setMinimumWidth(110)

        filter_row = QHBoxLayout()
        filter_row.setSpacing(8)
        filter_row.addWidget(self.search, 1)
        filter_row.addWidget(self.status_filter)
        filter_row.addWidget(self.group_filter)

        self.table = QTableWidget(0, len(HEADERS))
        self.table.setHorizontalHeaderLabels(HEADERS)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(28)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setSortingEnabled(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.setEditTriggers(
            QAbstractItemView.DoubleClicked
            | QAbstractItemView.EditKeyPressed
            | QAbstractItemView.AnyKeyPressed
        )
        header = self.table.horizontalHeader()
        header.setHighlightSections(False)
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(False)
        for col, width in (
            (0, 44),
            (1, 96),
            (2, 64),
            (3, 190),
            (4, 170),
            (5, 78),
            (6, 60),
            (7, 60),
            (8, 60),
            (9, 80),
            (10, 112),
        ):
            header.setSectionResizeMode(col, QHeaderView.Interactive)
            self.table.setColumnWidth(col, width)
        header.setSectionResizeMode(4, QHeaderView.Stretch)
        for col, tip in enumerate(HEADER_TIPS):
            item = self.table.horizontalHeaderItem(col)
            if item is not None:
                item.setToolTip(tip)

        self.empty = QLabel("")
        self.empty.setObjectName("hint")
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setWordWrap(True)
        self.empty.setStyleSheet(
            "QLabel { background: #ffffff; border: 1px solid #e2e7ef;"
            " border-radius: 8px; padding: 24px; }"
        )
        self.empty.hide()

        table_box = QWidget()
        table_layout = QVBoxLayout(table_box)
        table_layout.setContentsMargins(0, 0, 0, 0)
        table_layout.setSpacing(0)
        table_layout.addWidget(self.table, 1)
        table_layout.addWidget(self.empty, 1)

        self.preview_label = QLabel(
            "立创下单清单（Tab 分隔，末尾带换行；只含勾选的可下单行）"
        )
        self.preview_label.setObjectName("hint")
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setMinimumHeight(80)
        self.preview.setLineWrapMode(QPlainTextEdit.NoWrap)
        preview_font = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        preview_font.setPointSize(9)
        self.preview.setFont(preview_font)
        self.preview.setPlaceholderText("（没有可下单的勾选行）")

        preview_box = QWidget()
        preview_layout = QVBoxLayout(preview_box)
        preview_layout.setContentsMargins(0, 0, 0, 0)
        preview_layout.setSpacing(4)
        preview_layout.addWidget(self.preview_label)
        preview_layout.addWidget(self.preview, 1)

        self.splitter = QSplitter(Qt.Vertical)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(7)
        self.splitter.setStyleSheet(
            "QSplitter::handle { background: #e8edf5; border-radius: 3px; }"
        )
        self.splitter.addWidget(table_box)
        self.splitter.addWidget(preview_box)
        self.splitter.setStretchFactor(0, 4)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([560, 120])

        self.status = QLabel("")
        self.status.setObjectName("hint")
        self.status.setWordWrap(True)

        self.select_all = QCheckBox("全选可下单")
        self.select_all.setChecked(True)
        self.select_all.setToolTip(
            "勾选 / 取消当前显示的可下单行；筛选时只影响显示行"
        )

        self.copy_btn = QPushButton("复制立创清单")
        self.copy_btn.setObjectName("accent")

        self.csv_btn = QPushButton("导出 CSV…")

        self.pending_btn = QPushButton("加入待入库")

        self.match_btn = QPushButton("自动匹配 C 编号")
        self.match_btn.setToolTip(
            "联网查询嘉立创：先按阻值/容值、封装、耐压、介质、精度筛候选，"
            "再按采购数量选最低价；只匹配缺 C 编号且可勾选的行。"
            "价格是接口参考单价，仅用于同批比较。"
        )

        close_btn = QPushButton("关闭")

        for button in (
            self.copy_btn,
            self.csv_btn,
            self.pending_btn,
            self.match_btn,
            close_btn,
        ):
            button.setAutoDefault(False)
            button.setDefault(False)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        bottom.addWidget(self.select_all)
        bottom.addWidget(self.copy_btn)
        bottom.addWidget(self.csv_btn)
        bottom.addWidget(self.pending_btn)
        bottom.addWidget(self.match_btn)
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
        layout.addLayout(filter_row)
        layout.addWidget(self.splitter, 1)
        layout.addWidget(self.status)
        layout.addLayout(bottom)

        self.search.textChanged.connect(self._filters_changed)
        self.status_filter.currentIndexChanged.connect(self._filters_changed)
        self.group_filter.currentIndexChanged.connect(self._filters_changed)
        self.table.itemChanged.connect(self._on_item_changed)
        self.table.customContextMenuRequested.connect(self._context_menu)
        header.sectionClicked.connect(self._on_header_clicked)
        self.select_all.toggled.connect(self._toggle_all)
        self.copy_btn.clicked.connect(self._copy)
        self.csv_btn.clicked.connect(self._export_csv)
        self.pending_btn.clicked.connect(self._add_pending)
        self.match_btn.clicked.connect(self._auto_match)
        close_btn.clicked.connect(self.accept)

        self._shortcuts: list[QShortcut] = []
        for sequence, slot in (
            ("Ctrl+F", self._focus_search),
            ("Ctrl+Shift+C", self._copy),
            ("Ctrl+E", self._export_csv),
        ):
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.activated.connect(slot)
            self._shortcuts.append(shortcut)

        self._restore_layout()
        self._restore_widths(header)
        self._fill_table()

    # ---------------- 窗口状态 ----------------

    def _restore_layout(self) -> None:
        try:
            saved = self._settings.value("geometry")
            if saved is None or not self.restoreGeometry(saved):
                self.resize(1240, 800)
        except (TypeError, ValueError):
            self.resize(1240, 800)
        self._pending_splitter_sizes: list[int] | None = None
        saved_split = self._settings.value("splitter")
        restored = False
        if saved_split is not None:
            try:
                restored = self.splitter.restoreState(saved_split)
            except (TypeError, ValueError):
                restored = False
        if not restored:
            # 首次打开：等布局算完再定预览高度，避免 QPlainTextEdit 的
            # 默认 sizeHint 把预览区撑到 200 多像素。
            self._pending_splitter_sizes = [560, 120]

    def showEvent(self, event) -> None:  # noqa: ANN001 - Qt 事件
        super().showEvent(event)
        sizes = self._pending_splitter_sizes
        if sizes:
            self._pending_splitter_sizes = None
            QTimer.singleShot(0, lambda: self.splitter.setSizes(sizes))

    def _restore_widths(self, header: QHeaderView) -> None:
        widths = self._settings.value("widths")
        if not isinstance(widths, (list, tuple)) or len(widths) != len(HEADERS):
            return
        for col, width in enumerate(widths):
            if col == 4:  # 名称列保持 Stretch
                continue
            try:
                header.resizeSection(col, max(36, int(width)))
            except (TypeError, ValueError):
                continue

    def _save_ui_state(self) -> None:
        self._settings.setValue("geometry", self.saveGeometry())
        self._settings.setValue("splitter", self.splitter.saveState())
        header = self.table.horizontalHeader()
        self._settings.setValue(
            "widths", [header.sectionSize(col) for col in range(len(HEADERS))]
        )

    def done(self, result: int) -> None:  # noqa: D401 - Qt 命名
        self._stop_match()
        try:
            self._persist_codes()
        finally:
            try:
                if self.isVisible():
                    self._save_ui_state()
            finally:
                super().done(result)

    # ---------------- 表格 ----------------

    def _fill_table(self, keep_selection: bool = False) -> None:
        selected_ids: set[int] = set()
        scroll = self.table.verticalScrollBar().value()
        if keep_selection:
            for index in self.table.selectionModel().selectedRows():
                row = index.row()
                if 0 <= row < len(self._row_lines):
                    selected_ids.add(id(self._row_lines[row]))

        visible = filter_purchase_lines(
            self.lines,
            self.search.text(),
            self.status_filter.currentText(),
            self.group_filter.currentText(),
        )
        if self._sort_col is not None:
            visible = sorted(
                visible,
                key=lambda line: self._sort_key(line, self._sort_col),
                reverse=self._sort_desc,
            )
        self._row_lines = list(visible)

        previous = self._filling
        self._filling = True
        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(0)
            self.table.setRowCount(len(self._row_lines))
            for row, line in enumerate(self._row_lines):
                self._make_row(row, line)
            self._apply_selection(selected_ids)
        finally:
            self.table.setUpdatesEnabled(True)
            self._filling = previous

        if not self._row_lines:
            self.empty.setText(
                "本次 BOM 没有缺口，库存已满足需求。"
                if not self.lines
                else "没有匹配的行。清空搜索或切换筛选试试。"
            )
        self.table.setVisible(bool(self._row_lines))
        self.empty.setVisible(not self._row_lines)
        self.table.verticalScrollBar().setValue(scroll)

        self._refresh_conflicts()
        self._refresh_summary()
        self._update_preview()

    def _apply_selection(self, selected_ids: set[int]) -> None:
        if not selected_ids:
            return
        selection = self.table.selectionModel()
        selection.clearSelection()
        flags = (
            QItemSelectionModel.SelectionFlag.Select
            | QItemSelectionModel.SelectionFlag.Rows
        )
        model = self.table.model()
        for row, line in enumerate(self._row_lines):
            if id(line) in selected_ids:
                selection.select(model.index(row, 0), flags)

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
        if code is not None:
            code.setToolTip(self._code_tip(line))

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

    def _code_tip(self, line: PurchaseLine) -> str:
        tip = self._row_tip(line)
        info = self._match_info.get(id(line))
        if info is None:
            return tip
        reasons = "；".join(info.reasons)
        min_order = (
            f" · 起订 {info.order_qty}" if info.order_qty > 1 else ""
        )
        return (
            f"{tip}\n自动匹配：{info.price_text}"
            f" · 库存 {info.part.stock}{min_order}"
            + (f"\n{reasons}" if reasons else "")
        )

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
        if state in (STATE_MISSING_CODE, STATE_UNKNOWN_STOCK):
            return C_WARN
        return C_BAD

    def _refresh_row(self, row: int) -> None:
        line = self._row_lines[row]
        previous = self._filling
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
                code.setToolTip(self._code_tip(line))
        finally:
            self._filling = previous

    def _sync_rows(self, lines: list[PurchaseLine]) -> None:
        ids = {id(line) for line in lines}
        previous = self._filling
        self._filling = True
        try:
            for row, line in enumerate(self._row_lines):
                if id(line) in ids:
                    self._refresh_row(row)
        finally:
            self._filling = previous

    def _set_item_text(self, item: QTableWidgetItem, text: str) -> None:
        previous = self._filling
        self._filling = True
        try:
            item.setText(text)
        finally:
            self._filling = previous

    # ---------------- 筛选 / 排序 ----------------

    def _filters_changed(self, *_args: object) -> None:
        self._fill_table(keep_selection=True)

    def _focus_search(self) -> None:
        self.search.setFocus()
        self.search.selectAll()

    def _on_header_clicked(self, col: int) -> None:
        if self._sort_col != col:
            self._sort_col = col
            self._sort_click = 1
            self._sort_desc = col in _NUMERIC_COLUMNS
        elif self._sort_click == 1:
            self._sort_click = 2
            self._sort_desc = not self._sort_desc
        else:
            self._sort_col = None
            self._sort_click = 0
            self._sort_desc = False

        header = self.table.horizontalHeader()
        if self._sort_col is None:
            header.setSortIndicatorShown(False)
        else:
            header.setSortIndicatorShown(True)
            header.setSortIndicator(
                self._sort_col,
                Qt.DescendingOrder
                if self._sort_desc
                else Qt.AscendingOrder,
            )
        self._fill_table(keep_selection=True)

    def _sort_key(self, line: PurchaseLine, col: int) -> object:
        if col == 0:
            return (0 if line.checked else 1, _natural_key(line.pn))
        if col == 1:
            return (_STATE_RANK.get(line.state, 9), _natural_key(line.pn))
        if col == 2:
            return (
                self._group_rank.get(line.group, 99),
                _natural_key(line.pn),
            )
        if col == 3:
            return _natural_key(line.pn)
        if col == 4:
            return _natural_key(line.name)
        if col == 5:
            return _natural_key(line.package)
        if col == 6:
            return line.need
        if col == 7:
            return line.stock if line.counted else float("inf")
        if col == 8:
            return line.shortage if line.shortage is not None else float("inf")
        if col == 9:
            return line.buy_qty if line.buy_qty is not None else float("inf")
        if col == 10:
            return (0 if line.lcsc else 1, line.lcsc)
        return 0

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
            self._set_item_text(
                item,
                str(line.buy_qty) if line.buy_qty is not None else "—",
            )
            self.status.setText("采购数必须是大于 0 的整数")
            return
        if value != line.buy_qty:
            line.buy_qty = value
            self._match_info.pop(id(line), None)
            self._set_item_text(item, str(value))
        self._refresh_summary()
        self._update_preview()

    def _edit_code(
        self, row: int, line: PurchaseLine, item: QTableWidgetItem
    ) -> None:
        raw = item.text().strip()
        code = normalize_lcsc(raw)
        self._match_info.pop(id(line), None)
        if raw and not code:
            # 非法输入不写回档案，单元格恢复成原值，避免留下红色乱码。
            line.code_invalid = False
            previous = self._filling
            self._filling = True
            try:
                item.setText(line.lcsc)
                item.setForeground(
                    C_BAD
                    if line.lcsc and line.lcsc in self._conflicts
                    else C_TEXT
                )
            finally:
                self._filling = previous
            self._refresh_row(row)
            self.status.setText(
                "C 编号格式应为 C 加数字，例如 C25804；已保留原值"
            )
            return
        was_orderable = line.orderable
        line.code_invalid = False
        line.lcsc = code
        line.code_dirty = True
        if not was_orderable and line.orderable:
            line.checked = True
        previous = self._filling
        self._filling = True
        try:
            if code:
                item.setText(code)
            item.setForeground(C_TEXT)
        finally:
            self._filling = previous
        self._refresh_row(row)
        self._refresh_conflicts()
        self._refresh_summary()
        self._update_preview()

    def _toggle_all(self, checked: bool) -> None:
        if self._filling:
            return
        orderable = [line for line in self._row_lines if line.orderable]
        for line in orderable:
            line.checked = bool(checked)
        previous = self._filling
        self._filling = True
        try:
            for row, line in enumerate(self._row_lines):
                item = self.table.item(row, 0)
                if item is not None and line.checkable:
                    item.setCheckState(
                        Qt.Checked if line.checked else Qt.Unchecked
                    )
        finally:
            self._filling = previous
        self._refresh_summary()
        self._update_preview()

    # ---------------- 自动匹配 C 编号 ----------------

    def _auto_match(self) -> None:
        """联网匹配缺 C 编号的行：性能优先，价格最低。"""
        if self._matching:
            return
        targets = [
            line for line in self.lines if line.checkable and not line.lcsc
        ]
        if not targets:
            QMessageBox.information(
                self,
                "没有需要匹配的行",
                "所有可勾选的行都已有 C 编号。",
            )
            return
        answer = QMessageBox.question(
            self,
            "自动匹配 C 编号",
            f"将联网查询嘉立创，为 {len(targets)} 行缺 C 编号的料"
            "匹配性能相符、价格最低的元件。\n"
            "每行最多 2 次请求，每次至少间隔 1 秒，可能需要一些时间。\n"
            "料号/档案里没填的耐压、介质、精度不会参与筛选。\n\n"
            "继续？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return

        if self._match_lookup is None:
            self._match_lookup = JlcLookup(
                self.store.base_dir / "jlc_cache.json",
                timeout=5.0,
                retry_delay=0.0,
            )
        self._matching = True
        self._match_targets = list(targets)
        self._match_results = {}
        self.table.setEnabled(False)
        self.match_btn.setText("匹配中…")
        self.match_btn.setEnabled(False)
        self._refresh_summary()
        self.status.setToolTip("")
        self.status.setText(f"正在匹配 0/{len(targets)}…")

        worker = _AutoMatchWorker(targets, self._match_lookup, self)
        worker.found.connect(self._on_match_found)
        worker.progress.connect(self._on_match_progress)
        worker.finished.connect(self._on_match_finished)
        self._match_worker = worker
        worker.start()

    def _on_match_found(
        self, index: int, line: PurchaseLine, result: MatchResult
    ) -> None:
        if self._closing:
            return
        self._match_results[id(line)] = result
        best = result.best
        if best is None:
            return
        line.lcsc = best.part.code
        line.code_invalid = False
        line.code_dirty = True
        line.has_part = True
        line.checked = True
        self._match_info[id(line)] = best
        self._sync_rows([line])
        self._refresh_conflicts()
        self._refresh_summary()
        self._update_preview()

    def _on_match_progress(self, done: int, total: int, pn: str) -> None:
        if self._closing:
            return
        self.status.setText(f"正在匹配 {done}/{total}：{pn}")

    def _on_match_finished(self) -> None:
        if self._closing:
            return
        self._matching = False
        self.table.setEnabled(True)
        self.match_btn.setText("自动匹配 C 编号")
        self._refresh_summary()
        self._refresh_conflicts()
        self._update_preview()

        matched: list[tuple[PurchaseLine, object]] = []
        failed: list[tuple[PurchaseLine, MatchResult]] = []
        for line in self._match_targets:
            result = self._match_results.get(id(line))
            if result is None:
                continue
            if result.best is not None:
                matched.append((line, result.best))
            else:
                failed.append((line, result))

        if not matched and not failed:
            self.status.setText("自动匹配已取消")
            self._match_worker = None
            return

        text = f"自动匹配完成：{len(matched)} 项已填最低价 C 编号"
        if failed:
            text += f"，{len(failed)} 项没有符合性能的候选"
        self.status.setText(text)
        details: list[str] = []
        for line, best in matched:
            extra = (
                f"，起订 {best.order_qty}"
                if best.order_qty > (line.buy_qty or 0)
                else ""
            )
            total = (
                f"，共 {best.total_price:.4f}"
                if best.total_price is not None
                else ""
            )
            model = f" {best.part.model}" if best.part.model else ""
            details.append(
                f"{line.pn} → {best.part.code}{model}"
                f"（{best.price_text}{total}，库存 {best.part.stock}{extra}）"
            )
        for line, result in failed:
            details.append(f"{line.pn}：{result.error or '未找到'}")
        self.status.setToolTip("\n".join(details))
        message = text
        if details:
            message += "\n\n" + "\n".join(details[:12])
            if len(details) > 12:
                message += f"\n… 另有 {len(details) - 12} 项"
        QMessageBox.information(self, "自动匹配完成", message)
        self._match_worker = None

    def _stop_match(self) -> None:
        """关闭弹窗时停掉后台线程；极端情况下让它自己跑完，不拖住窗口。"""
        self._closing = True
        worker = self._match_worker
        self._match_worker = None
        if worker is None or not worker.isRunning():
            return
        worker.requestInterruption()
        if worker.wait(11000):
            return
        # 网络请求还没返回：断开界面信号，把线程留到自然结束，避免销毁运行中的 QThread。
        for signal in (worker.found, worker.progress, worker.finished):
            try:
                signal.disconnect()
            except (RuntimeError, TypeError):
                pass
        worker.setParent(None)
        _ORPHAN_WORKERS.append(worker)
        worker.finished.connect(
            lambda: (
                _ORPHAN_WORKERS.remove(worker)
                if worker in _ORPHAN_WORKERS
                else None
            )
        )
        if worker.isFinished() and worker in _ORPHAN_WORKERS:
            _ORPHAN_WORKERS.remove(worker)

    # ---------------- 右键菜单 ----------------

    def _selected_lines(self) -> list[PurchaseLine]:
        rows = sorted(
            {index.row() for index in self.table.selectionModel().selectedRows()}
        )
        return [
            self._row_lines[row]
            for row in rows
            if 0 <= row < len(self._row_lines)
        ]

    def _context_menu(self, pos) -> None:  # noqa: ANN001 - Qt 坐标
        index = self.table.indexAt(pos)
        if not index.isValid():
            return
        row = index.row()
        if not self.table.selectionModel().isRowSelected(row, QModelIndex()):
            self.table.clearSelection()
            self.table.selectRow(row)
        lines = self._selected_lines()
        if not lines:
            return

        checkable = [line for line in lines if line.checkable]
        all_checked = bool(checkable) and all(
            line.checked for line in checkable
        )
        counted = [line for line in lines if line.counted]

        menu = QMenu(self)
        toggle = menu.addAction("取消勾选" if all_checked else "勾选")
        toggle.setEnabled(bool(checkable))
        recalc = menu.addAction("采购数按缺口重算")
        recalc.setEnabled(bool(counted))
        set_qty = menu.addAction("采购数设为…")
        set_qty.setEnabled(bool(counted))
        menu.addSeparator()
        copy_pn = menu.addAction(f"复制料号（{len(lines)} 项）")
        copy_code = menu.addAction("复制 C 编号")
        coded = [line for line in lines if line.lcsc]
        copy_code.setEnabled(bool(coded))
        open_lcsc = menu.addAction("打开立创页面")
        open_lcsc.setEnabled(len(lines) == 1 and bool(lines[0].lcsc))
        open_link = menu.addAction("打开资料链接")
        open_link.setEnabled(len(lines) == 1 and bool(lines[0].link))
        menu.addSeparator()
        only = menu.addAction("只显示此料号")
        only.setEnabled(len(lines) == 1)

        action = menu.exec(self.table.viewport().mapToGlobal(pos))
        if action is None:
            return
        if action is toggle:
            self._set_checked(checkable, not all_checked)
        elif action is recalc:
            self._recalc_qty(counted)
        elif action is set_qty:
            self._set_qty(counted)
        elif action is copy_pn:
            QApplication.clipboard().setText(
                "\n".join(line.pn for line in lines)
            )
            self.status.setText(f"已复制 {len(lines)} 个料号")
        elif action is copy_code:
            QApplication.clipboard().setText(
                "\n".join(line.lcsc for line in coded)
            )
            self.status.setText(f"已复制 {len(coded)} 个 C 编号")
        elif action is open_lcsc:
            QDesktopServices.openUrl(QUrl(self._lcsc_url(lines[0].lcsc)))
        elif action is open_link:
            QDesktopServices.openUrl(QUrl(self._web_url(lines[0].link)))
        elif action is only:
            self.search.setText(lines[0].pn)

    def _set_checked(
        self, lines: list[PurchaseLine], checked: bool
    ) -> None:
        lines = [line for line in lines if line.checkable]
        if not lines:
            return
        ids = {id(line) for line in lines}
        for line in lines:
            line.checked = bool(checked)
        previous = self._filling
        self._filling = True
        try:
            for row, line in enumerate(self._row_lines):
                if id(line) in ids:
                    item = self.table.item(row, 0)
                    if item is not None:
                        item.setCheckState(
                            Qt.Checked if line.checked else Qt.Unchecked
                        )
        finally:
            self._filling = previous
        self._refresh_summary()
        self._update_preview()
        self.status.setText(
            f"已{'勾选' if checked else '取消勾选'} {len(lines)} 行"
        )

    def _recalc_qty(self, lines: list[PurchaseLine]) -> None:
        changed = 0
        for line in lines:
            if line.shortage is None:
                continue
            line.buy_qty = int(max(1.0, math.ceil(line.shortage - 1e-9)))
            self._match_info.pop(id(line), None)
            changed += 1
        if not changed:
            return
        self._sync_rows(lines)
        self._refresh_summary()
        self._update_preview()
        self.status.setText(f"已按缺口重算 {changed} 行采购数")

    def _set_qty(self, lines: list[PurchaseLine]) -> None:
        if not lines:
            return
        current = lines[0].buy_qty or 1
        value, ok = QInputDialog.getInt(
            self,
            "设置采购数",
            f"把选中的 {len(lines)} 行采购数设为：",
            current,
            1,
            10_000_000,
            1,
        )
        if not ok:
            return
        for line in lines:
            line.buy_qty = int(value)
            self._match_info.pop(id(line), None)
        self._sync_rows(lines)
        self._refresh_summary()
        self._update_preview()
        self.status.setText(f"已把 {len(lines)} 行采购数设为 {value}")

    @staticmethod
    def _lcsc_url(code: str) -> str:
        code = normalize_lcsc(code)
        if code:
            return f"https://www.lcsc.com/product-detail/{code}.html"
        return "https://www.lcsc.com/"

    @staticmethod
    def _web_url(text: str) -> str:
        text = (text or "").strip()
        if not text:
            return ""
        if not text.lower().startswith(("http://", "https://")):
            text = "https://" + text
        return text

    # ---------------- 汇总 / 预览 ----------------

    def _build_coverage_text(self) -> str:
        parts = self.store.parts()
        with_code = sum(
            1 for part in parts if normalize_lcsc(part.get("lcsc", ""))
        )
        local = len(self.codes)
        return (
            f"档案覆盖：{len(parts)} 个料号 / {with_code} 个有 C 编号"
            + (f"　·　本地多封装编号 {local} 条" if local else "")
        )

    def _refresh_summary(self) -> None:
        stats = purchase_stats(self.lines)
        visible_orderable = [
            line for line in self._row_lines if line.orderable
        ]
        shown = len(self._row_lines)
        text = (
            f"{self.analysis.root} × {fmt_qty(self.analysis.qty)}　·　"
            f"可下单 {stats.orderable} 项（已选 {stats.checked}，共 {stats.checked_qty} 个）"
            f"　·　待补 {stats.todo} 项"
        )
        if shown != stats.total:
            text += f"　·　显示 {shown}/{stats.total}"
        self.summary.setText(text)
        self.coverage.setText(self._coverage_text)

        self.copy_btn.setEnabled(stats.checked > 0 and not self._matching)
        self.csv_btn.setEnabled(bool(self.lines) and not self._matching)
        self.pending_btn.setEnabled(
            not self._matching
            and any(line.checked and line.checkable for line in self.lines)
        )
        self.match_btn.setEnabled(
            not self._matching
            and any(line.checkable and not line.lcsc for line in self.lines)
        )
        all_checked = bool(visible_orderable) and all(
            line.checked for line in visible_orderable
        )
        self.select_all.blockSignals(True)
        self.select_all.setChecked(all_checked)
        self.select_all.blockSignals(False)
        self.select_all.setEnabled(
            bool(visible_orderable) and not self._matching
        )

    def _update_preview(self) -> None:
        stats = purchase_stats(self.lines)
        text = lcsc_paste_text(self.lines)
        self.preview.setPlainText(text)
        visible_ids = {id(line) for line in self._row_lines}
        hidden = sum(
            1
            for line in self.lines
            if line.checked and line.orderable and id(line) not in visible_ids
        )
        suffix = f"　·　另有 {hidden} 行在筛选外" if hidden else ""
        self.preview_label.setText(
            "立创下单清单（Tab 分隔，末尾带换行；"
            f"{stats.codes} 个编号 / {stats.checked_qty} 个{suffix}）"
        )
        if not text:
            self.preview.setPlaceholderText("（没有可下单的勾选行）")

    def _refresh_conflicts(self) -> None:
        self._conflicts = set(code_conflicts(self.lines))
        previous = self._filling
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
            self._filling = previous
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
        changed_part = False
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
                    changed_part = True
            line.code_dirty = False
        if changed_local:
            save_codes(self.codes_path, local)
            self.codes = local
        if changed_local or changed_part:
            self._coverage_text = self._build_coverage_text()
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
        default = f"{safe}_采购单_{datetime.now():%Y%m%d}.csv"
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
