"""入库页：导入立创 / 淘宝订单，离线或 AI 解析后选择加入待入库。

左边输入区和右边结果表各占一半（输入区可整块收起）：读 CSV / Excel 时按原样显示成
表格，粘贴纯文本时显示成文本框；两栏都能改，解析用的是当前看到的那份内容。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .. import importer
from ..ai_client import load_ai_settings
from ..bom import (
    PASSIVE_VALUE_RE,
    default_part_name,
    display_pn,
    package_of,
    split_spec,
)
from ..categories import split_category
from ..order_parse import parse_order_text
from ..store import Store, fmt_qty
from . import theme
from .ai_thread import AIOrderThread
from .batch_table import BatchEditTable
from .fonts import mono_font
from .panels import Segmented, Toolbar, WrappedLabel, page_row
from .pending_batch_dialog import PendingBatchNameDialog
from .raw_dialogs import AIProgressDialog, RawTextDialog

HEADERS = [
    "入库",
    "料号",
    "大类",
    "小类",
    "封装",
    "数量",
    "耐压",
    "介质",
    "精度",
    "立创编号",
    "淘宝链接",
    "备注",
]

# 侧栏表格预览最多铺这么多行，再多就只留文本（真遇上也用 AI 解析，不需要一屏全是格子）
MAX_TABLE_ROWS = 1000
# 输入侧栏默认和结果表各占一半；最窄 / 最宽挡一下，别把结果表挤没
INPUT_WIDTH = 520
INPUT_WIDTH_MIN = 320
INPUT_WIDTH_MAX = 1400


class StockInPage(QWidget):
    dataChanged = Signal()

    def __init__(self, store: Store, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self._ai_thread: AIOrderThread | None = None
        self._ai_progress: AIProgressDialog | None = None
        self._ai_raw = ""
        self._mode = "text"  # text / table：侧栏当前显示哪种
        self._table_header: list[str] = []
        self._table_rows: list[list[str]] = []
        self._table_dirty = False
        self._syncing = False  # 程序改文本时不要当成用户输入
        self._filling = False  # 程序填预览表时不要写回数据
        self._fitting = False  # 调列宽期间别被 resize 事件递归触发
        self._source_name = ""
        self._input_width = 0  # 0 = 用户还没拖过分隔条，两边各占一半
        self._split_balanced = False  # 第一次显示时把分隔条摆到中间

        self._build_sidebar()
        self._build_result()

        # 输入侧栏和结果表各占一半，中间可拖动：CSV 列多的时候往右拉宽侧栏。
        self.split = QSplitter(Qt.Horizontal)
        self.split.setObjectName("stockInSplit")
        self.split.setChildrenCollapsible(False)
        self.split.setHandleWidth(6)
        self.split.setStyleSheet(
            "#stockInSplit::handle:horizontal{background:#e6ebf4;"
            "border-radius:3px;margin:10px 0;}"
            "#stockInSplit::handle:horizontal:hover{background:#c7d3e8;}"
        )
        self.split.addWidget(self._left_box)
        self.split.addWidget(self._result_box)
        # 两边 stretch 都设成 1，窗口缩放时各占一半。
        self.split.setStretchFactor(0, 1)
        self.split.setStretchFactor(1, 1)
        self.split.setSizes([INPUT_WIDTH, INPUT_WIDTH])
        self.split.splitterMoved.connect(self._split_moved)

        layout = page_row(self)
        # 输入侧栏按内容走、固定宽；结果表占满剩下的宽度。
        layout.addWidget(self.split, 1)
        self._update_view_switch()
        # 侧栏收起、拖分隔条、窗口缩放都会改表格宽度：跟着重新分配列宽。
        self.table.viewport().installEventFilter(self)
        self._fit_columns()

    def showEvent(self, event) -> None:  # noqa: N802 —— Qt 命名
        super().showEvent(event)
        # 第一次显示时按实际宽度对半分；之后交给 stretch 比例，用户拖过就听用户的。
        if not self._split_balanced and self.split.width() > 0:
            self._split_balanced = True
            if not self._input_width and self._left_box.isVisible():
                half = self.split.width() // 2
                self.split.setSizes([half, half])

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 —— Qt 命名
        if obj is self.table.viewport() and event.type() == QEvent.Resize:
            self._fit_columns()
        return super().eventFilter(obj, event)

    def resizeEvent(self, event) -> None:  # noqa: N802 —— Qt 命名
        super().resizeEvent(event)
        # 窗口变宽变窄时链接列跟着长/缩，其他列保持内容宽度。
        self._fit_columns()

    # ---------------- 左：订单输入 ----------------
    def _build_sidebar(self) -> None:
        self._left_box = QFrame()
        self._left_box.setObjectName("card")
        self._left_box.setMinimumWidth(INPUT_WIDTH_MIN)
        self._left_box.setMaximumWidth(INPUT_WIDTH_MAX)
        self._left_box.setSizePolicy(
            QSizePolicy.Preferred, QSizePolicy.Expanding
        )

        title = QLabel("入库 / 采购订单")
        title.setObjectName("section")
        self.hint = WrappedLabel(
            "粘贴立创 / 淘宝订单文本，或读取 CSV / Excel，"
            "点「离线解析」按规则拆、点「AI 解析」交给模型。"
        )
        self.hint.setObjectName("hint")
        self.hint.setToolTip(
            "读 CSV / Excel 会按原样显示成表格，列对不上可以直接改格子；\n"
            "粘贴纯文本仍显示成文本框。两种视图随时可以切换，解析用当前看到的那份内容。"
        )

        input_label = QLabel("输入内容")
        input_label.setObjectName("hint")
        self.view_switch = Segmented(["文本", "表格"])
        self.view_switch.setToolTip(
            "文本＝按粘贴的原文显示；表格＝按行列显示（读 CSV / Excel 自动切到表格）"
        )
        self.view_switch.changed.connect(self._switch_view)
        self.view_row = QWidget()
        view_row = QHBoxLayout(self.view_row)
        view_row.setContentsMargins(0, 0, 0, 0)
        view_row.setSpacing(8)
        view_row.addWidget(input_label)
        view_row.addStretch(1)
        view_row.addWidget(self.view_switch)

        self.text = QPlainTextEdit()
        self.text.setPlaceholderText(
            "例如：\n"
            "立创订单：C25804  1.2Ω 1206 1%  100只\n"
            "淘宝订单：100nF 0805 50V C0G ±5% 100只  https://item.taobao.com/..."
        )
        mono = mono_font(9)
        self.text.setFont(mono)
        # 表格切回文本时是制表符分隔，把跳位间距定成 8 个字符宽，列才对得齐。
        metrics = QFontMetrics(mono)
        self.text.setTabStopDistance(metrics.horizontalAdvance("0") * 8)
        self.text.textChanged.connect(self._on_text_changed)

        self.preview = QTableWidget(0, 0)
        self.preview.setAlternatingRowColors(True)
        self.preview.setShowGrid(False)
        self.preview.setWordWrap(False)
        self.preview.setSelectionBehavior(QAbstractItemView.SelectItems)
        self.preview.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.preview.setEditTriggers(
            QAbstractItemView.DoubleClicked
            | QAbstractItemView.EditKeyPressed
            | QAbstractItemView.AnyKeyPressed
        )
        self.preview.verticalHeader().setVisible(False)
        self.preview.horizontalHeader().setHighlightSections(False)
        self.preview.horizontalHeader().setSectionResizeMode(
            QHeaderView.Interactive
        )
        self.preview.setToolTip("读到的表格原样显示，双击格子可以直接改，解析用改后的内容")
        self.preview.itemChanged.connect(self._preview_changed)

        self.input_view = QStackedWidget()
        self.input_view.addWidget(self.text)
        self.input_view.addWidget(self.preview)

        self.file_label = QLabel("")
        self.file_label.setObjectName("hint")
        self.file_label.setSizePolicy(
            QSizePolicy.Ignored, QSizePolicy.Preferred
        )

        self.file_btn = QPushButton("读取文件…")
        self.file_btn.setToolTip("读取 CSV / Excel（显示成表格）或 TXT（显示成文本）")
        self.file_btn.clicked.connect(self._load_file)
        self.offline_btn = QPushButton("离线解析")
        self.offline_btn.setToolTip(
            "不调用 AI：用本地规则把每行拆成料号 / 名称 / 封装 / 数量 / 耐压 / 精度，\n"
            "值 + 封装 + 耐压 + 精度都相同的行会合并成一行、数量相加"
        )
        self.offline_btn.clicked.connect(self._offline_parse)
        self.ai_btn = QPushButton("AI 解析")
        self.ai_btn.setObjectName("accent")
        self.ai_btn.setToolTip(
            "把订单文本交给 AI 提取料号、名称、封装、数量、介质、精度、"
            "立创编号和购买链接。使用「设置」页里 AI 识图卡片的模型。"
        )
        self.ai_btn.clicked.connect(self._ai_parse)
        self.clear_btn = QPushButton("清空")
        self.clear_btn.setObjectName("ghost")
        self.clear_btn.setToolTip("清空输入和解析结果")
        self.clear_btn.clicked.connect(self._clear_all)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addWidget(self.file_btn)
        buttons.addWidget(self.offline_btn)
        buttons.addWidget(self.ai_btn)
        buttons.addStretch(1)
        buttons.addWidget(self.clear_btn)

        self.ai_info = WrappedLabel("")
        self.ai_info.setObjectName("hint")
        self.ai_info.setSizePolicy(
            QSizePolicy.Ignored, QSizePolicy.Minimum
        )
        self.raw_btn = QPushButton("查看 AI 原文")
        self.raw_btn.hide()
        self.raw_btn.clicked.connect(self._show_raw)

        ai_row = QHBoxLayout()
        ai_row.setSpacing(8)
        ai_row.addWidget(self.ai_info, 1)
        ai_row.addWidget(self.raw_btn, 0, Qt.AlignTop)

        side = QVBoxLayout(self._left_box)
        side.setContentsMargins(theme.PAD, theme.PAD - 4, theme.PAD, theme.PAD - 4)
        side.setSpacing(8)
        side.addWidget(title)
        side.addWidget(self.hint)
        side.addWidget(self.view_row)
        side.addWidget(self.input_view, 1)
        side.addWidget(self.file_label)
        side.addLayout(buttons)
        side.addLayout(ai_row)

    # ---------------- 右：解析结果 ----------------
    def _build_result(self) -> None:
        self.panel_toggle = QPushButton("‹ 收起输入")
        self.panel_toggle.setObjectName("ghost")
        self.panel_toggle.setCheckable(True)
        self.panel_toggle.setChecked(True)
        self.panel_toggle.setToolTip(
            "收起左边的订单输入，结果表占满整页；再点一下展开"
        )
        self.panel_toggle.toggled.connect(self._toggle_input)

        self.result_title = QLabel("解析结果")
        self.result_title.setObjectName("section")
        self.result_info = QLabel("先粘贴订单，再点「离线解析」或「AI 解析」")
        self.result_info.setObjectName("hint")
        self.result_info.setSizePolicy(
            QSizePolicy.Ignored, QSizePolicy.Preferred
        )
        self.all_btn = QPushButton("全选")
        self.all_btn.clicked.connect(lambda: self._set_all(Qt.Checked))
        self.none_btn = QPushButton("全不选")
        self.none_btn.clicked.connect(lambda: self._set_all(Qt.Unchecked))
        self.add_btn = QPushButton("加入待入库（选中）")
        self.add_btn.setObjectName("accent")
        self.add_btn.setEnabled(False)
        self.add_btn.setToolTip(
            "勾选的料按数量加入待入库；之后去库位图双击格子，"
            "在右侧待入库清单里选料并保存"
        )
        self.add_btn.clicked.connect(self._add_selected)

        head = Toolbar(margins=(10, 8, 10, 8))
        head.add(self.panel_toggle)
        head.add(self.result_title)
        head.add(self.result_info, 1)
        head.add(self.all_btn)
        head.add(self.none_btn)
        head.add(self.add_btn)

        self.table = BatchEditTable(0, len(HEADERS))
        self.table.fill_cols = (1, 4, 5, 6, 7, 8, 9, 10, 11)
        self.table.clear_cols = (1, 3, 4, 5, 6, 7, 8, 9, 10, 11)
        self.table.category_col = 3
        self.table.major_col = 2
        self.table.check_col = 0
        self.table.setHorizontalHeaderLabels(HEADERS)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectItems)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(
            QAbstractItemView.DoubleClicked
            | QAbstractItemView.EditKeyPressed
            | QAbstractItemView.AnyKeyPressed
        )
        self.table.setShowGrid(False)
        # 链接列窄的时候 Qt 自己省略成「…」，行高不要跟着折行变高，悬停看完整链接。
        self.table.setWordWrap(False)
        self.table.setToolTip(
            "结果表可拖选多格批量改：直接打字 / 双击 / F2 开始编辑，回车或 Tab 填入所选格；"
            "点「小类」列弹出大类 / 小类面板一次套用，点「入库」勾选框一次勾上 / 取消所选行，"
            "Delete 清空所选格。立创编号和淘宝链接会保留到料号档案，价格和订单号不保存。"
        )
        header = self.table.horizontalHeader()
        header.setHighlightSections(False)
        # 列宽在填完数据后按实际文字量算（见 _fit_columns）：分类名长的时候不被
        # 省略号截掉，淘宝链接列吃掉剩下的宽度。这里只定下限和可拖动的模式。
        header.setMinimumSectionSize(40)
        for col in range(len(HEADERS)):
            header.setSectionResizeMode(col, QHeaderView.Interactive)

        self.table_hint = QLabel(
            "拖选多格可批量改 · 点「小类」弹分类面板 · 勾选框一次勾选所选行 · Delete 清空"
        )
        self.table_hint.setObjectName("hint")
        self.skipped_title = QLabel("已排除（不会入库，0 行）")
        self.skipped_title.setObjectName("hint")
        self.skipped_title.hide()
        self.skipped = QListWidget()
        self.skipped.setMaximumHeight(84)
        self.skipped.setSelectionMode(QAbstractItemView.NoSelection)
        self.skipped.setStyleSheet(
            f"QListWidget {{ background: {theme.SURFACE_SOFT};"
            f" border: 1px solid {theme.BORDER};"
            f" border-radius: {theme.RADIUS_SM}px; color: {theme.TEXT_MUTED}; }}"
            "QListWidget::item { padding: 3px 8px; }"
        )
        self.skipped.hide()

        self.status = QLabel("")
        self.status.setObjectName("hint")
        self.status.setWordWrap(True)
        self.status.hide()

        self._result_box = QWidget()
        right = QVBoxLayout(self._result_box)
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(8)
        right.addWidget(head)
        right.addWidget(self.table, 1)
        right.addWidget(self.table_hint)
        right.addWidget(self.skipped_title)
        right.addWidget(self.skipped)
        right.addWidget(self.status)

    # ---------------- 侧栏：视图切换 ----------------
    def _update_view_switch(self) -> None:
        has_input = bool(
            self.text.toPlainText().strip()
            or self._table_rows
            or self._table_header
        )
        self.view_row.setVisible(has_input)
        self.view_switch.setEnabled(has_input)
        self.view_switch.set_index(1 if self._mode == "table" else 0)

    def _on_text_changed(self) -> None:
        if self._syncing:
            return
        # 文本改了，之前读进来的表格就过期了；再切「表格」会按当前文本重新分列。
        self._table_header = []
        self._table_rows = []
        self._table_dirty = False
        if self._source_name:
            self._source_name = ""
            self.file_label.clear()
            self.file_label.setToolTip("")
        self._update_view_switch()

    def _switch_view(self, index: int) -> None:
        if index == 1:
            self._enter_table_view()
        else:
            self._enter_text_view()
        self._sync_hint()
        self._update_view_switch()

    def _sync_hint(self) -> None:
        """侧栏那句说明跟着当前视图走：表格视图说能改格子，文本视图说能切表格。"""
        if self._mode == "table":
            self.hint.setText(
                "表格按读到的行列显示，双击格子可以直接改；"
                "点「离线解析」按规则拆、点「AI 解析」交给模型。"
            )
            return
        if self._table_rows or self._table_header:
            self.hint.setText(
                "文本按原文显示；点「表格」能按分隔符分列，改完再切回来。"
            )
            return
        self.hint.setText(
            "粘贴立创 / 淘宝订单文本，或读取 CSV / Excel，"
            "点「离线解析」按规则拆、点「AI 解析」交给模型。"
        )

    def _enter_table_view(self) -> None:
        if not self._table_rows and not self._table_header:
            rows = importer.text_to_table(
                self.text.toPlainText(), max_rows=MAX_TABLE_ROWS
            )
            if not rows:
                self._mode = "text"
                self.input_view.setCurrentIndex(0)
                self.view_switch.set_index(0)
                return
            header = rows[0] if importer.looks_like_header(rows[0]) else []
            body = rows[1:] if header else rows
            self._table_header = [str(c) for c in header]
            self._table_rows = [[str(c) for c in row] for row in body]
            self._table_dirty = False
        self._render_table()
        self._mode = "table"
        self.input_view.setCurrentIndex(1)

    def _enter_text_view(self) -> None:
        if self._mode == "table" and self._table_dirty:
            self._set_text(self._table_text())
            self._table_dirty = False
        self._mode = "text"
        self.input_view.setCurrentIndex(0)

    def _table_text(self) -> str:
        rows = ([self._table_header] if self._table_header else []) + self._table_rows
        return importer.table_to_text(rows)

    def _order_text(self) -> str:
        """AI 解析 / 读取用的当前内容：表格模式下按格子拼回制表符文本。"""
        if self._mode == "table":
            return self._table_text()
        return self.text.toPlainText()

    def _set_text(self, text: str) -> None:
        # 表格切回来的内容是制表符分隔，自动换行会把列拆散，这时改成不换行 + 横向滚动。
        tabs = "\t" in text
        self.text.setLineWrapMode(
            QPlainTextEdit.LineWrapMode.NoWrap
            if tabs
            else QPlainTextEdit.LineWrapMode.WidgetWidth
        )
        self._syncing = True
        try:
            self.text.setPlainText(text)
        finally:
            self._syncing = False

    # ---------------- 侧栏：表格预览 ----------------
    def _set_table(self, header: list[str], rows: list[list[str]]) -> None:
        self._table_header = [str(c) for c in header]
        self._table_rows = [[str(c) for c in row] for row in rows]
        self._table_dirty = False

    def _render_table(self) -> None:
        header = self._table_header
        rows = self._table_rows
        ncols = max([len(header)] + [len(row) for row in rows] + [1])
        labels = [str(c) for c in header] + [""] * (ncols - len(header))
        for col in range(ncols):
            if not labels[col].strip():
                labels[col] = f"列 {col + 1}"
        self._filling = True
        try:
            self.preview.clearContents()
            self.preview.setColumnCount(ncols)
            self.preview.setRowCount(len(rows))
            self.preview.setHorizontalHeaderLabels(labels)
            for row, cells in enumerate(rows):
                for col in range(min(ncols, len(cells))):
                    item = QTableWidgetItem(str(cells[col]))
                    self.preview.setItem(row, col, item)
            self.preview.horizontalHeader().setResizeContentsPrecision(30)
            self.preview.resizeColumnsToContents()
            for col in range(ncols):
                width = self.preview.columnWidth(col)
                self.preview.setColumnWidth(col, max(56, min(width + 12, 200)))
        finally:
            self._filling = False
        self._sync_hint()

    def _preview_changed(self, item: QTableWidgetItem) -> None:
        if self._filling or self._mode != "table":
            return
        row, col = item.row(), item.column()
        while len(self._table_rows) <= row:
            self._table_rows.append([])
        cells = self._table_rows[row]
        while len(cells) <= col:
            cells.append("")
        cells[col] = item.text()
        self._table_dirty = True

    # ---------------- 文件 / AI ----------------
    def _load_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择订单文件",
            "",
            "订单表格 (*.csv *.xlsx *.xlsm);;文本 (*.txt);;所有文件 (*)",
        )
        if path:
            self._apply_path(path)

    def _apply_path(self, path: str) -> None:
        """读一个文件进来：CSV / Excel 走表格视图，其他按文本。（入口留给测试）"""
        try:
            if importer.is_table_file(path):
                rows = importer.read_table(path) or []
                if not rows:
                    QMessageBox.information(
                        self, "文件是空的", "这个表格里没有读到内容。"
                    )
                    return
                header = rows[0] if importer.looks_like_header(rows[0]) else []
                body = rows[1:] if header else rows
                truncated = len(body) > MAX_TABLE_ROWS
                body = body[:MAX_TABLE_ROWS]
                self._set_table(header, body)
                self._set_text(self._table_text())
                self._enter_table_view()
                size = f"{len(body)} 行 × {max(len(r) for r in body) if body else 0} 列"
                if truncated:
                    size += f"（只显示前 {MAX_TABLE_ROWS} 行）"
                self._show_source(Path(path), size)
            else:
                self._table_header = []
                self._table_rows = []
                self._table_dirty = False
                self._set_text(importer.read_file(path))
                self._enter_text_view()
                self._show_source(Path(path), "文本")
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "读取失败", str(exc))
            return
        self.ai_info.setStyleSheet("")
        self.ai_info.setText("")
        self._sync_hint()
        self._update_view_switch()

    def _show_source(self, path: Path, detail: str) -> None:
        self._source_name = str(path)
        name = path.name
        if len(name) > 30:
            name = name[:28] + "…"
        self.file_label.setText(f"已读入 {name} · {detail}")
        self.file_label.setToolTip(str(path))

    def _clear_all(self) -> None:
        self._source_name = ""
        self.file_label.clear()
        self.file_label.setToolTip("")
        self._enter_text_view()
        self._set_text("")
        self._table_header = []
        self._table_rows = []
        self._table_dirty = False
        self._mode = "text"
        self.input_view.setCurrentIndex(0)
        self.preview.clearContents()
        self.preview.setRowCount(0)
        self.preview.setColumnCount(0)
        self._sync_hint()
        self._update_view_switch()
        self.ai_info.setStyleSheet("")
        self.ai_info.setText("")
        self.ai_info.setToolTip("")
        self.raw_btn.hide()
        self._ai_raw = ""
        self._fill_rows([], [])
        self.result_info.setText("先粘贴订单，再点「离线解析」或「AI 解析」")
        self.status.clear()
        self.status.hide()

    def _offline_parse(self) -> None:
        """本地规则解析：不联网、不花 token，值/封装/耐压/精度相同的行自动合并。"""
        text = self._order_text().strip()
        if not text:
            QMessageBox.warning(self, "没有订单", "先粘贴订单文本或读取文件。")
            return
        rows, skipped, merged = parse_order_text(text)
        self.raw_btn.hide()
        self._ai_raw = ""
        if not rows:
            self._fill_rows([], skipped)
            self.ai_info.setText(
                "离线解析没认出元件行：订单一般是「料号 封装 数量」每行一条，"
                "检查下有没有带数量（只 / 个 / pcs）。"
            )
            self.ai_info.setToolTip("\n".join(skipped) if skipped else "")
            return
        self._fill_rows(rows, skipped)
        text_info = f"离线解析 {len(rows)} 行"
        if merged:
            text_info += f"，合并 {merged} 行重复（值 + 封装 + 耐压 + 精度相同）"
        text_info += "，已全部勾选；请核对后勾选真正到货的料。"
        if skipped:
            text_info += f"　跳过 {len(skipped)} 行。"
            self.ai_info.setToolTip("\n".join(skipped))
        else:
            self.ai_info.setToolTip("")
        self.ai_info.setText(text_info)
        self.ai_info.setStyleSheet("")
        self.status.setText(f"离线解析完成 · {len(rows)} 行")
        self.status.show()

    def _ai_parse(self) -> None:
        text = self._order_text().strip()
        if not text:
            QMessageBox.warning(self, "没有订单", "先粘贴订单文本或读取文件。")
            return
        settings = load_ai_settings()
        if not settings.configured:
            QMessageBox.warning(
                self,
                "AI 未配置",
                "先在主窗口「设置」页的 AI 识图卡片填接口地址、模型和 API Key，"
                "再回来点「AI 解析」。",
            )
            return
        if self._ai_thread is not None and self._ai_thread.isRunning():
            return
        self.ai_btn.setEnabled(False)
        self.ai_info.setStyleSheet("")
        self.ai_info.setText("正在让 AI 解析订单…")
        self.ai_info.setToolTip("")
        self.raw_btn.hide()
        self._ai_raw = ""
        self._ai_progress = AIProgressDialog(
            self,
            title="AI 解析采购订单",
            status="正在把订单文本发给 AI… 返回内容会实时显示在下面。",
        )
        self._ai_progress.show()
        thread = AIOrderThread(text, settings, self)
        thread.chunk.connect(self._ai_progress.append_chunk)
        thread.reason.connect(self._ai_progress.append_reason)
        thread.done.connect(self._ai_done)
        thread.failed.connect(self._ai_failed)
        thread.finished.connect(self._ai_finished)
        self._ai_thread = thread
        thread.start()

    def _close_progress(self) -> None:
        if self._ai_progress is not None:
            self._ai_progress.finish()
            self._ai_progress.deleteLater()
            self._ai_progress = None

    def _ai_done(self, payload) -> None:
        rows, raw, skipped = payload
        self._ai_raw = raw
        self._close_progress()
        if not rows:
            self._ai_failed("AI 没有解析出有效的订单行。", raw)
            return
        self._fill_rows(rows, skipped)
        text = f"AI 解析出 {len(rows)} 行，已全部勾选；请核对后勾选真正到货的料。"
        if skipped:
            text += f"　跳过 {len(skipped)} 行。"
            self.ai_info.setToolTip("\n".join(skipped))
        else:
            self.ai_info.setToolTip("")
        self.ai_info.setText(text)
        self.raw_btn.show()

    def _ai_failed(self, message: str, raw: str = "") -> None:
        self._close_progress()
        self.ai_info.setStyleSheet("color: #c62828;")
        self.ai_info.setText(f"AI 解析失败：{message}")
        self._ai_raw = raw
        if raw:
            self.raw_btn.show()
        QMessageBox.warning(self, "AI 解析失败", message)

    def _ai_finished(self) -> None:
        self._ai_thread = None
        self.ai_btn.setEnabled(True)

    def _show_raw(self) -> None:
        if self._ai_raw:
            RawTextDialog("AI 解析原文", self._ai_raw, self).exec()

    # ---------------- 侧栏收起 ----------------
    def _toggle_input(self, open_: bool) -> None:
        self._left_box.setVisible(open_)
        self.panel_toggle.setText("‹ 收起输入" if open_ else "› 展开输入")
        if open_:
            total = max(self.split.width(), INPUT_WIDTH_MIN + 1)
            # 没拖过分隔条就还是一人一半
            wanted = self._input_width or total // 2
            self.split.setSizes([wanted, max(total - wanted, 1)])

    def _split_moved(self, _pos: int, _index: int) -> None:
        # 收起 / 展开时也会触发 splitterMoved，那时宽度不是用户拖的，别记。
        if not self._left_box.isVisible():
            return
        width = self._left_box.width()
        if INPUT_WIDTH_MIN <= width <= INPUT_WIDTH_MAX:
            self._input_width = width

    # ---------------- 结果表 ----------------
    def _fill_rows(self, rows, skipped=None) -> None:
        skipped = skipped or []
        self.skipped.clear()
        for text in skipped:
            item = QListWidgetItem(str(text))
            item.setToolTip(str(text))
            self.skipped.addItem(item)
        self.skipped_title.setText(f"已排除（不会入库，{len(skipped)} 行）")
        self.skipped_title.setVisible(bool(skipped))
        self.skipped.setVisible(bool(skipped))
        self.table.setRowCount(0)
        self.table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            pn, name, package, qty, voltage, dielectric, tolerance, lcsc, link, note = row
            check = QTableWidgetItem()
            check.setFlags(
                Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable
            )
            check.setCheckState(Qt.Checked)
            self.table.setItem(i, 0, check)
            major, minor = split_category(name)
            values = [
                display_pn(pn),
                major if minor else "",
                minor,
                package,
                fmt_qty(qty),
                voltage,
                dielectric,
                tolerance,
                lcsc,
                link,
                note,
            ]
            for col, value in enumerate(values, 1):
                text = str(value or "")
                item = QTableWidgetItem(text)
                if col in (2, 3):
                    item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                if col == 5:
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                # 列窄了会被省略号截断，悬停能看到原文
                if col == 3:
                    tip = "点击打开分类选择；选「其他」可输入自定义名称"
                    item.setToolTip(f"{text}\n{tip}" if text else tip)
                elif text:
                    item.setToolTip(text)
                self.table.setItem(i, col, item)
        self.table.resizeRowsToContents()
        for i in range(self.table.rowCount()):
            self.table.setRowHeight(i, 32)
        self._fit_columns()
        self.add_btn.setEnabled(bool(rows))
        self.result_info.setText(
            f"{len(rows)} 行 · 勾选后加入待入库"
            if rows
            else "先粘贴订单，再点「离线解析」或「AI 解析」"
        )
        self.status.clear()
        self.status.hide()

    # 结果表各列的宽度上限：分类名长一点优先给宽，备注/链接这类长文本列别无限涨。
    COL_MAX = {
        0: 44,
        1: 180,
        2: 84,
        3: 160,
        4: 110,
        5: 64,
        6: 64,
        7: 64,
        8: 60,
        9: 100,
        10: 220,
        11: 130,
    }
    COL_MIN = 40
    # 挤压时的保底宽度：编码/参数这类短字段至少留够常见内容（C25804、±10%、SOT-223）。
    COL_FLOOR = {
        0: 40,
        1: 110,
        2: 60,
        3: 104,
        4: 74,
        5: 44,
        6: 50,
        7: 52,
        8: 58,
        9: 86,
        10: 110,
        11: 80,
    }
    # 位置不够时先收这些列（都是长文本，省略一点不影响认料）；大类 / 小类 / 封装
    # 保持内容宽度不动，否则「线性稳压器(LDO)」会被截成「线性稳压器(L…」。
    SHRINKABLE = (1, 6, 7, 8, 9, 10, 11)

    def _fit_columns(self) -> None:
        """按实际内容定列宽：宽就留白，窄了才收，任何时候都不去「吸」满整行。

        用表格自己的 ``sizeHintForColumn``（它算上了单元格内边距），所以「贴片电容(MLCC)」
        「线性稳压器(LDO)」「SOT-223」这类长字不会被省略号截掉；备注、料号这种可能很长的
        列有上限，避免一列吃光整张表。窗口比内容宽时右边留白（不把多出来的宽度塞给某一
        列），窗口比内容窄时先把长文本列收到保底宽度，还放不下才出现横向滚动条——不会
        为了塞进一行把每列都挤成「…」。
        """
        if self._fitting:
            return
        self._fitting = True
        try:
            header = self.table.horizontalHeader()
            metrics = QFontMetrics(self.table.font())
            wants: dict[int, int] = {}
            for col in range(len(HEADERS)):
                head_w = metrics.horizontalAdvance(HEADERS[col]) + 24
                body_w = self.table.sizeHintForColumn(col) + 12
                wants[col] = max(
                    self.COL_MIN,
                    min(max(head_w, body_w), self.COL_MAX[col]),
                    self.COL_FLOOR.get(col, self.COL_MIN),
                )
            floors = {
                col: min(width, self.COL_FLOOR.get(col, self.COL_MIN))
                for col, width in wants.items()
            }
            limit = self.table.viewport().width() - 2
            self._shrink(wants, limit, self.SHRINKABLE, floors)
            # 只差几十像素就再挤一点长文本列，不为这点地方出横向滚动条。
            slack = max(24, self.table.viewport().width() // 16)
            if sum(wants.values()) - limit <= slack:
                # 只差一点时再挤，但同样不能低于各列的保底宽度；挤不下就让它出
                # 横向滚动条，也不把「分类 / 封装」压成省略号。
                self._shrink(wants, limit, self.SHRINKABLE, floors)
            for col, width in wants.items():
                header.resizeSection(col, width)
        finally:
            self._fitting = False

    def _shrink(
        self, wants: dict[int, int], limit: int, cols, floors: dict[int, int]
    ) -> None:
        """把 ``cols`` 里的列按比例收到 ``limit`` 以内，最窄到 ``floors``。"""
        total = sum(wants.values())
        if total <= limit or limit <= 0:
            return
        fixed = sum(w for c, w in wants.items() if c not in cols)
        room = max(limit - fixed, sum(floors[c] for c in cols))
        shrink = sum(wants[c] for c in cols)
        if shrink <= room:
            return
        ratio = room / shrink
        for col in cols:
            wants[col] = max(floors[col], int(wants[col] * ratio))
        total = sum(wants.values())
        while total > limit:
            col = max(
                (c for c in cols if wants[c] > floors[c]),
                key=lambda c: wants[c],
                default=None,
            )
            if col is None:
                break
            wants[col] -= 1
            total -= 1

    def _set_all(self, state: Qt.CheckState) -> None:
        for i in range(self.table.rowCount()):
            item = self.table.item(i, 0)
            if item is not None:
                item.setCheckState(state)

    def _cell(self, row: int, col: int) -> str:
        item = self.table.item(row, col)
        return item.text().strip() if item is not None else ""

    @staticmethod
    def _split_pn(pn: str, package: str) -> tuple[str, str, str]:
        pn = pn.replace("Ω", "R").replace("ω", "R").strip()
        package = package_of(package) if package else ""
        base, spec = split_spec(pn)
        if spec and not PASSIVE_VALUE_RE.match(base):
            base, spec = pn, ""
        if not spec and package and PASSIVE_VALUE_RE.match(pn):
            spec = package
        if spec and not pn.endswith(f"-{spec}"):
            display = f"{pn}-{spec}"
        else:
            display = pn
        if spec:
            base = base or pn
        else:
            base = pn
        return display, base, spec

    def _add_selected(self) -> None:
        selected = []
        for i in range(self.table.rowCount()):
            check = self.table.item(i, 0)
            if check is not None and check.checkState() == Qt.Checked:
                selected.append(i)
        if not selected:
            QMessageBox.information(self, "没有选中", "先勾选要进入待入库的料。")
            return

        parts_by_lcsc = {
            p["lcsc"].upper(): p
            for p in self.store.parts()
            if p.get("lcsc")
        }
        added = 0
        items: list[tuple[str, float]] = []
        errors: list[str] = []
        for i in selected:
            pn_text = self._cell(i, 1)
            name = self._cell(i, 3)
            package = self._cell(i, 4)
            qty_text = self._cell(i, 5)
            voltage = self._cell(i, 6)
            dielectric = self._cell(i, 7)
            tolerance = self._cell(i, 8)
            lcsc = self._cell(i, 9).upper()
            link = self._cell(i, 10)
            note = self._cell(i, 11)
            if not pn_text:
                errors.append(f"第 {i + 1} 行没有料号")
                continue
            try:
                qty = float(qty_text) if qty_text else 1.0
            except ValueError:
                errors.append(f"{pn_text}：数量「{qty_text}」不是数字")
                continue
            if qty <= 0:
                errors.append(f"{pn_text}：数量必须大于 0")
                continue

            display, base, spec = self._split_pn(pn_text, package)
            part = parts_by_lcsc.get(lcsc, {}) if lcsc else {}
            if part:
                base = part.get("pn", base)
                name = name or part.get("name", "")
                package = package or part.get("spec", "")
                voltage = voltage or part.get("voltage", "")
                dielectric = dielectric or part.get("dielectric", "")
                tolerance = tolerance or part.get("tolerance", "")
                link = link or part.get("link", "")
                note = note or part.get("note", "")
                display, _base2, _spec2 = self._split_pn(base, package)
            if not name:
                name = default_part_name(base)
            self.store.upsert_part(
                base,
                name,
                package,
                "",
                voltage,
                note,
                lcsc,
                dielectric,
                tolerance,
                link,
            )
            items.append((display, qty))
            self.table.item(i, 0).setCheckState(Qt.Unchecked)
            added += 1

        if added:
            dialog = PendingBatchNameDialog(
                self.store, self, source="入库页"
            )
            name = dialog.default_name
            if dialog.exec() == PendingBatchNameDialog.DialogCode.Accepted:
                name = dialog.chosen_name()
            batch_id = self.store.create_pending_batch(
                name, "入库页", items
            )
            batch = self.store.pending_batch(batch_id)
            shown = batch.name if batch is not None else name
            self.status.setText(
                f"已把 {added} 项加入待入库「{shown}」；去库位图双击格子，"
                "在右侧待入库清单里选择并保存。"
            )
            self.status.show()
            self.dataChanged.emit()
        if errors:
            QMessageBox.warning(
                self,
                "部分行未加入",
                "\n".join(errors[:8]) + ("\n…" if len(errors) > 8 else ""),
            )
