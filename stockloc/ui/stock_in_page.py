"""入库页：导入立创 / 淘宝订单，AI 解析后选择加入待入库。"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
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
from ..store import Store, fmt_qty
from .ai_thread import AIOrderThread
from .batch_table import BatchEditTable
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


class StockInPage(QWidget):
    dataChanged = Signal()

    def __init__(self, store: Store, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self._ai_thread: AIOrderThread | None = None
        self._ai_progress: AIProgressDialog | None = None
        self._ai_raw = ""

        title = QLabel("入库 / 采购订单")
        title.setObjectName("section")
        self.hint = QLabel(
            "粘贴立创商城或淘宝订单文本，或读取 CSV / Excel；点「AI 解析」提取元件。\n"
            "解析后勾选真正到货的料，点「加入待入库」，数量会一起带过去；再双击库位图格子完成入库。\n"
            "结果表可拖选多格批量改：直接打字/双击/F2 开始编辑，回车或 Tab 填入所选格，"
            "点「小类」列弹出大类/小类面板一次套用，点「入库」勾选框一次勾上/取消所选行，Delete 清空所选格。\n"
            "立创编号和淘宝链接会保留到料号档案，方便复购；价格和订单号不保存。"
        )
        self.hint.setObjectName("hint")
        self.hint.setWordWrap(True)

        self.text = QPlainTextEdit()
        self.text.setPlaceholderText(
            "例如：\n"
            "立创订单：C25804  1.2Ω 1206 1%  100只\n"
            "淘宝订单：100nF 0805 50V C0G ±5% 100只  https://item.taobao.com/..."
        )
        mono = QFont("Consolas")
        mono.setPointSize(9)
        self.text.setFont(mono)

        file_btn = QPushButton("读取文件…")
        file_btn.clicked.connect(self._load_file)
        self.ai_btn = QPushButton("AI 解析")
        self.ai_btn.setObjectName("accent")
        self.ai_btn.setToolTip(
            "把订单文本交给 AI 提取料号、名称、封装、数量、介质、精度、"
            "立创编号和购买链接。使用「设置 → AI 识图…」里的模型。"
        )
        self.ai_btn.clicked.connect(self._ai_parse)
        self.raw_btn = QPushButton("查看 AI 原文")
        self.raw_btn.hide()
        self.raw_btn.clicked.connect(self._show_raw)

        self.ai_info = QLabel("")
        self.ai_info.setObjectName("hint")
        self.ai_info.setWordWrap(True)

        buttons = QHBoxLayout()
        buttons.addWidget(file_btn)
        buttons.addWidget(self.ai_btn)
        buttons.addStretch(1)
        buttons.addWidget(self.raw_btn)

        input_box = QWidget()
        input_layout = QVBoxLayout(input_box)
        input_layout.setContentsMargins(0, 0, 0, 0)
        input_layout.setSpacing(8)
        input_layout.addWidget(title)
        input_layout.addWidget(self.hint)
        input_layout.addWidget(self.text, 1)
        input_layout.addLayout(buttons)
        input_layout.addWidget(self.ai_info)

        result_title = QLabel("解析结果")
        result_title.setObjectName("section")
        self.result_info = QLabel("先粘贴订单并点「AI 解析」")
        self.result_info.setObjectName("hint")
        self.all_btn = QPushButton("全选")
        self.all_btn.clicked.connect(lambda: self._set_all(Qt.Checked))
        self.none_btn = QPushButton("全不选")
        self.none_btn.clicked.connect(lambda: self._set_all(Qt.Unchecked))
        self.add_btn = QPushButton("加入待入库（选中）")
        self.add_btn.setObjectName("accent")
        self.add_btn.setEnabled(False)
        self.add_btn.clicked.connect(self._add_selected)

        head = QHBoxLayout()
        head.addWidget(result_title)
        head.addWidget(self.result_info, 1)
        head.addWidget(self.all_btn)
        head.addWidget(self.none_btn)
        head.addWidget(self.add_btn)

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
        header = self.table.horizontalHeader()
        header.setHighlightSections(False)
        for col, width in (
            (0, 46),
            (1, 150),
            (2, 90),
            (3, 110),
            (4, 75),
            (5, 65),
            (6, 65),
            (7, 65),
            (8, 65),
            (9, 95),
            (10, 260),
            (11, 130),
        ):
            header.setSectionResizeMode(col, QHeaderView.Interactive)
            self.table.setColumnWidth(col, width)
        header.setSectionResizeMode(10, QHeaderView.Stretch)

        self.skipped_title = QLabel("已排除（不会入库，0 行）")
        self.skipped_title.setObjectName("hint")
        self.skipped = QListWidget()
        self.skipped.setMaximumHeight(96)
        self.skipped.setSelectionMode(QAbstractItemView.NoSelection)
        self.skipped.setStyleSheet(
            "QListWidget { background: #f8fafd; border: 1px solid #e2e7ef;"
            " border-radius: 6px; color: #6b7688; }"
            "QListWidget::item { padding: 3px 8px; }"
        )

        self.status = QLabel("")
        self.status.setObjectName("hint")
        self.status.setWordWrap(True)

        result_box = QWidget()
        result_layout = QVBoxLayout(result_box)
        result_layout.setContentsMargins(0, 0, 0, 0)
        result_layout.setSpacing(8)
        result_layout.addLayout(head)
        result_layout.addWidget(self.table, 1)
        result_layout.addWidget(self.skipped_title)
        result_layout.addWidget(self.skipped)
        result_layout.addWidget(self.status)

        split = QSplitter(Qt.Vertical)
        split.addWidget(input_box)
        split.addWidget(result_box)
        split.setSizes([240, 430])
        split.setChildrenCollapsible(False)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)
        layout.addWidget(split)

    # ---------------- 文件 / AI ----------------
    def _load_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择订单文件",
            "",
            "订单 (*.csv *.txt *.xlsx *.xlsm);;所有文件 (*)",
        )
        if not path:
            return
        try:
            self.text.setPlainText(importer.read_file(path))
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "读取失败", str(exc))

    def _ai_parse(self) -> None:
        text = self.text.toPlainText().strip()
        if not text:
            QMessageBox.warning(self, "没有订单", "先粘贴订单文本或读取文件。")
            return
        settings = load_ai_settings()
        if not settings.configured:
            QMessageBox.warning(
                self,
                "AI 未配置",
                "先在主窗口「设置 → AI 识图…」填接口地址、模型和 API Key，"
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

    # ---------------- 表格 ----------------
    def _fill_rows(self, rows, skipped=None) -> None:
        skipped = skipped or []
        self.skipped.clear()
        if skipped:
            for text in skipped:
                item = QListWidgetItem(str(text))
                item.setToolTip(str(text))
                self.skipped.addItem(item)
        else:
            item = QListWidgetItem("本次没有排除项")
            item.setFlags(Qt.NoItemFlags)
            self.skipped.addItem(item)
        self.skipped_title.setText(f"已排除（不会入库，{len(skipped)} 行）")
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
                item = QTableWidgetItem(str(value or ""))
                if col in (2, 3):
                    item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                    if col == 3:
                        item.setToolTip("点击打开分类选择；选「其他」可输入自定义名称")
                if col == 5:
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.table.setItem(i, col, item)
        self.table.resizeRowsToContents()
        self.add_btn.setEnabled(bool(rows))
        self.result_info.setText(f"{len(rows)} 行 · 勾选后加入待入库")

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
            self.dataChanged.emit()
        if errors:
            QMessageBox.warning(
                self,
                "部分行未加入",
                "\n".join(errors[:8]) + ("\n…" if len(errors) > 8 else ""),
            )
