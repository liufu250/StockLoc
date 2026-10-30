"""对话框：盒子信息 / 格位录入 / BOM 导入。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QCompleter,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from . import importer
from .ai_client import load_ai_settings
from .bom import (
    PASSIVE_VALUE_RE,
    default_part_name,
    display_pn,
    package_of,
    pending_sort_key,
    split_spec,
)
from .store import Box, Slot, Store, cell_label, fmt_qty, spec_lines
from .ui.ai_thread import AIBomThread
from .categories import (
    NAME_PRESETS,
    OTHER_NAME,
    canonical_minor,
    split_category,
)
from .ui.category_picker import CategoryPicker
from .ui.label import LabelPanel
from .ui.raw_dialogs import AIProgressDialog, RawTextDialog

PRESETS: list[tuple[str, tuple[int, int, int] | None]] = [
    ("自定义", None),
    ("56 格 · 7 行 × 8 列 · 分 2 区", (7, 8, 2)),
    ("28 格 · 7 行 × 4 列", (7, 4, 1)),
    ("28 格 · 4 行 × 7 列", (4, 7, 1)),
]


class _QtySpin(QDoubleSpinBox):
    """数量可以留空，也可以显示自动扣减后的负数。"""

    def textFromValue(self, value: float) -> str:
        if abs(float(value)) < 1e-9:
            return ""
        return super().textFromValue(value)

    def valueFromText(self, text: str) -> float:
        if not text.strip():
            return 0.0
        return super().valueFromText(text)


class BoxDialog(QDialog):
    def __init__(self, parent: QWidget | None = None, box: Box | None = None):
        super().__init__(parent)
        self.setWindowTitle("编辑盒子" if box else "新建盒子")
        self.setMinimumWidth(420)

        self.name = QLineEdit(box.name if box else "")
        self.name.setPlaceholderText("例如：A 盒 · 常用电阻")

        self.preset = QComboBox()
        for label, _ in PRESETS:
            self.preset.addItem(label)

        self.rows = QSpinBox()
        self.rows.setRange(1, 40)
        self.cols = QSpinBox()
        self.cols.setRange(1, 40)
        self.rows.setValue(box.rows if box else 7)
        self.cols.setValue(box.cols if box else 8)
        self.blocks = QSpinBox()
        self.blocks.setRange(1, 4)
        self.blocks.setValue(box.blocks if box else 2)
        self.blocks.setToolTip("56 格盒子从中间分成两半：编号 1-1……2-28")
        self.swap = QPushButton("交换行列")

        self.cell_w = QDoubleSpinBox()
        self.cell_h = QDoubleSpinBox()
        for spin in (self.cell_w, self.cell_h):
            spin.setRange(0.1, 50.0)
            spin.setDecimals(1)
            spin.setSingleStep(0.1)
            spin.setSuffix(" cm")
        self.cell_w.setValue(box.cell_w / 10 if box else 2.5)
        self.cell_h.setValue(box.cell_h / 10 if box else 2.2)
        for spin in (self.cell_w, self.cell_h):
            spin.setToolTip(
                "单个格子的实际尺寸，用来按比例画格子图；例如 2.5 × 2.2 cm 就是 25 × 22 mm"
            )

        size_row = QHBoxLayout()
        size_row.addWidget(QLabel("行"))
        size_row.addWidget(self.rows)
        size_row.addWidget(QLabel("列"))
        size_row.addWidget(self.cols)
        size_row.addWidget(QLabel("分区"))
        size_row.addWidget(self.blocks)
        size_row.addWidget(self.swap)
        size_row.addStretch(1)

        cell_row = QHBoxLayout()
        cell_row.addWidget(QLabel("宽"))
        cell_row.addWidget(self.cell_w)
        cell_row.addWidget(QLabel("高"))
        cell_row.addWidget(self.cell_h)
        cell_row.addStretch(1)

        self.note = QLineEdit(box.note if box else "")
        self.note.setPlaceholderText("位置、层数、备注（可不填）")

        form = QFormLayout()
        form.setSpacing(10)
        form.addRow("名称", self.name)
        form.addRow("预设", self.preset)
        form.addRow("尺寸", size_row)
        form.addRow("格子", cell_row)
        form.addRow("备注", self.note)

        self.total = QLabel()
        self.total.setObjectName("hint")
        self.total.setWordWrap(True)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("保存")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 14)
        layout.setSpacing(12)
        layout.addLayout(form)
        layout.addWidget(self.total)
        layout.addWidget(buttons)

        self.preset.currentIndexChanged.connect(self._apply_preset)
        self.rows.valueChanged.connect(self._update_total)
        self.cols.valueChanged.connect(self._update_total)
        self.blocks.valueChanged.connect(self._update_total)
        self.cell_w.valueChanged.connect(self._update_total)
        self.cell_h.valueChanged.connect(self._update_total)
        self.swap.clicked.connect(self._swap)
        self._update_total()

    def _apply_preset(self) -> None:
        size = PRESETS[self.preset.currentIndex()][1]
        if size:
            self.rows.setValue(size[0])
            self.cols.setValue(size[1])
            self.blocks.setValue(size[2])

    def _swap(self) -> None:
        r, c = self.rows.value(), self.cols.value()
        w, h = self.cell_w.value(), self.cell_h.value()
        self.rows.setValue(c)
        self.cols.setValue(r)
        self.cell_w.setValue(h)
        self.cell_h.setValue(w)

    def _update_total(self) -> None:
        rows, cols, blocks = self.rows.value(), self.cols.value(), self.blocks.value()
        text = f"共 {rows * cols} 格"
        if blocks > 1 and cols % blocks == 0:
            width = cols // blocks
            text += f" · 每区 {rows * width} 格 · 编号 1-1 … {blocks}-{rows * width}"
        elif blocks > 1:
            text += f" · 分区数 {blocks} 不能整除列数 {cols}"
        cell_w = self.cell_w.value()
        cell_h = self.cell_h.value()
        text += f" · 单格 {cell_w:g} × {cell_h:g} cm"
        text += f" · 外框约 {cols * cell_w:g} × {rows * cell_h:g} cm"
        self.total.setText(text)

    def values(self) -> tuple[str, int, int, str, int, float, float]:
        return (
            self.name.text().strip(),
            self.rows.value(),
            self.cols.value(),
            self.note.text().strip(),
            self.blocks.value(),
            round(self.cell_w.value() * 10, 2),
            round(self.cell_h.value() * 10, 2),
        )

    def accept(self) -> None:
        if not self.name.text().strip():
            QMessageBox.warning(self, "缺少名称", "请先填写盒子名称。")
            self.name.setFocus()
            return
        if self.blocks.value() > 1 and self.cols.value() % self.blocks.value():
            QMessageBox.warning(self, "分区不合法", "分区数必须能整除列数。")
            return
        super().accept()


PRESET_BY_CATEGORY = {name: name for name in NAME_PRESETS}


def guess_name_preset(name: str) -> str:
    """把旧的自定义名称归到立创小类；识别不了就留在「其他」。"""
    name = (name or "").strip()
    if not name:
        return OTHER_NAME
    preset = canonical_minor(name)
    if preset in PRESET_BY_CATEGORY:
        return preset
    return OTHER_NAME


class SlotDialog(QDialog):
    def __init__(
        self,
        store: Store,
        box: Box,
        row: int,
        col: int,
        slot: Slot | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.store = store
        self.box = box
        self.row = row
        self.col = col
        self.cleared = False
        label = cell_label(row, col, box.cols, box.blocks)
        self.setWindowTitle(f"{box.name} · 格位 {label}")
        self.setMinimumWidth(1080)
        self.resize(1220, 640)

        self.pn = QComboBox()
        self.pn.setEditable(True)
        self.pn.setInsertPolicy(QComboBox.NoInsert)
        self.pn.addItems([p["pn"] for p in store.parts()])
        completer = self.pn.completer()
        completer.setCaseSensitivity(Qt.CaseInsensitive)
        completer.setFilterMode(Qt.MatchContains)
        self.pn.setCurrentText(slot.pn if slot else "")
        self.pn.lineEdit().setPlaceholderText("料号 / 型号，可直接输入新料号")

        self.name = CategoryPicker()
        self.name.set_current_name(OTHER_NAME)
        self.name.nameChanged.connect(self._name_changed)

        self.name_custom = QLineEdit()
        self.name_custom.setPlaceholderText("输入自定义名称")
        self.name_custom_label = QLabel("自定义")
        self.name_major = QLabel("")
        self.name_major.setObjectName("hint")

        self.spec = QLineEdit()
        self.spec.setPlaceholderText("封装，如 0603")
        self.voltage = QLineEdit()
        self.voltage.setPlaceholderText("耐压，如 50V（可空）")
        self.unit = QComboBox()
        self.unit.setEditable(True)
        self.unit.addItems(["个", "只", "片", "颗", "米", "克", "包", "卷"])

        self.qty = _QtySpin()
        self.qty.setDecimals(2)
        self.qty.setRange(-9_999_999, 9_999_999)
        self.qty.setValue(slot.qty if slot and slot.qty is not None else 0)
        self.qty.setAlignment(Qt.AlignRight)

        self.note = QLineEdit(slot.note if slot else "")

        self.go_next = QCheckBox("保存后跳到下一格")
        self.go_next.setChecked(True)

        if slot:
            name = slot.name
            if slot.pn:
                inferred = default_part_name(slot.pn)
                if inferred != OTHER_NAME and (
                    not name or name == OTHER_NAME or guess_name_preset(name) == OTHER_NAME
                ):
                    name = inferred
            self._set_name(name)
            self.unit.setCurrentText(slot.unit or "个")
            self.spec.setText(slot.spec)
            if (
                ("直插" in slot.name or "插件" in slot.name)
                and not self.spec.text().strip()
            ):
                self.spec.setText("直插")
            self.voltage.setText(slot.voltage)

        form = QFormLayout()
        form.setSpacing(10)
        form.addRow("料号", self.pn)
        form.addRow("大类", self.name_major)
        form.addRow("名称", self.name)
        form.addRow(self.name_custom_label, self.name_custom)
        spec_row = QHBoxLayout()
        spec_row.setSpacing(8)
        spec_row.addWidget(self.spec, 3)
        spec_row.addWidget(self.voltage, 2)
        form.addRow("封装/耐压", spec_row)
        form.addRow("单位", self.unit)
        form.addRow("数量", self.qty)
        form.addRow("备注", self.note)
        self.form = form
        self._name_changed(self.name.current_name())

        clear_btn = QPushButton("清空此格")
        clear_btn.setObjectName("danger")
        clear_btn.clicked.connect(self._clear)

        self.label_panel = LabelPanel(self._preview_slot(), self)

        self.pending_search = QLineEdit()
        self.pending_search.setPlaceholderText("搜索料号 / 名称")
        self.pending_search.setClearButtonEnabled(True)
        self.pending_list = QListWidget()
        self.pending_list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.pending_list.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.pending_list.setStyleSheet(
            "QListWidget { background: #ffffff; border: 1px solid #e2e7ef;"
            " border-radius: 6px; }"
            "QListWidget::item { padding: 5px 8px; }"
            "QListWidget::item:selected { background: #e8f0ff; color: #1b2331; }"
        )
        pending_panel = self._pending_panel()

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        ok = buttons.button(QDialogButtonBox.Ok)
        ok.setText("保存")
        ok.setObjectName("accent")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        bottom = QHBoxLayout()
        bottom.addWidget(clear_btn)
        bottom.addStretch(1)
        bottom.addWidget(buttons)

        left = QVBoxLayout()
        left.setSpacing(10)
        left.addLayout(form)
        left.addWidget(self.go_next)
        left.addStretch(1)

        body = QHBoxLayout()
        body.setSpacing(18)
        body.addLayout(left, 1)
        body.addWidget(self.label_panel)
        body.addWidget(pending_panel)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 14)
        layout.setSpacing(12)
        layout.addLayout(body)
        layout.addLayout(bottom)

        self.pn.currentTextChanged.connect(self._refresh_label)
        self.name.nameChanged.connect(self._refresh_label)
        self.name_custom.textChanged.connect(self._refresh_label)
        self.name.nameChanged.connect(self._update_name_major)
        self.name_custom.textChanged.connect(self._update_name_major)
        self.spec.textChanged.connect(self._refresh_label)
        self.voltage.textChanged.connect(self._refresh_label)
        self.label_panel.set_slot(self._preview_slot())

        self.pn.textActivated.connect(self._fill_from_part)
        self.pn.lineEdit().editingFinished.connect(self._fill_from_part)
        self.pn.setFocus()
        self.pn.lineEdit().selectAll()

    def _current_name(self) -> str:
        text = self.name.current_name()
        if text == OTHER_NAME:
            return self.name_custom.text().strip()
        return text.strip()

    def _update_name_major(self, *_args) -> None:
        text = self._current_name()
        self.name_major.setText(split_category(text)[0] if text else "")

    def _name_changed(self, text: str) -> None:
        custom = text == OTHER_NAME
        if hasattr(self, "form"):
            self.form.setRowVisible(self.name_custom, custom)
        self._update_name_major()
        if custom:
            self.name_custom.setFocus()

    def _set_name(self, name: str) -> None:
        name = (name or "").strip()
        preset = guess_name_preset(name)
        self.name.set_current_name(preset)
        self.name_custom.setText("" if preset != OTHER_NAME else name)
        self._name_changed(preset)
        if hasattr(self, "label_panel"):
            self._refresh_label()

    def _fill_from_part(self, *_args) -> None:
        info = self.store.part(self.pn.currentText())
        if not info:
            return
        if self.name.current_name() == OTHER_NAME and not self.name_custom.text().strip():
            self._set_name(info.get("name", ""))
        if not self.spec.text().strip() and not self.voltage.text().strip():
            lines = spec_lines(info.get("spec", ""))
            if lines:
                self.spec.setText(lines[0])
                if len(lines) > 1:
                    self.voltage.setText(lines[1])
        if info.get("unit"):
            self.unit.setCurrentText(info["unit"])
        if info.get("voltage") and not self.voltage.text().strip():
            self.voltage.setText(info["voltage"])
        meta = self._part_meta(info)
        if meta and not self.note.text().strip():
            self.note.setText(meta)

    def _clear(self) -> None:
        self.cleared = True
        self.accept()

    def _preview_slot(self) -> Slot:
        pn = self.pn.currentText().strip()
        info = self.store.part(pn) or {}
        return Slot(
            box_id=self.box.id,
            box=self.box.name,
            cols=self.box.cols,
            blocks=self.box.blocks,
            row=self.row,
            col=self.col,
            pn=pn,
            qty=None if self.qty.value() == 0 else float(self.qty.value()),
            note=self.note.text().strip(),
            name=self._current_name(),
            unit=self.unit.currentText().strip(),
            spec=self.spec.text().strip(),
            voltage=self.voltage.text().strip(),
            lcsc=info.get("lcsc", "").strip(),
        )

    def _refresh_label(self, *_args) -> None:
        self.label_panel.set_slot(self._preview_slot())

    def _pending_panel(self) -> QWidget:
        panel = QWidget()
        panel.setFixedWidth(280)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        pending = sorted(self.store.pending_parts(), key=pending_sort_key)
        title_row = QHBoxLayout()
        title = QLabel("待入库")
        title.setObjectName("section")
        count = QLabel(f"{len(pending)} 项")
        count.setObjectName("hint")
        title_row.addWidget(title)
        title_row.addStretch(1)
        title_row.addWidget(count)

        hint = QLabel("双击一项填入料号 / 封装 / 名称；有数量时一并填入")
        hint.setObjectName("hint")
        hint.setWordWrap(True)

        if pending:
            qtys = self.store.pending_qtys()
            for pending_pn in pending:
                base, spec = self._pending_part(pending_pn)
                info = self.store.part(base) or {}
                name = info.get("name", "").strip()
                if not name or name == OTHER_NAME or guess_name_preset(name) == OTHER_NAME:
                    name = default_part_name(base)
                shown_pn = display_pn(pending_pn)
                qty = qtys.get(pending_pn)
                text = f"{shown_pn} · {name}" if name and name != OTHER_NAME else shown_pn
                if qty:
                    text += f" ×{fmt_qty(qty)}"
                item = QListWidgetItem(text)
                item.setData(Qt.UserRole, pending_pn)
                item.setToolTip(
                    f"{shown_pn}\n内部料号：{pending_pn}\n{name or '（未建档）'}"
                    + (f"\n封装：{spec}" if spec else "")
                    + (f"\n数量：{fmt_qty(qty)}" if qty else "")
                    + (f"\n耐压：{info['voltage']}" if info.get("voltage") else "")
                    + (f"\n介质：{info['dielectric']}" if info.get("dielectric") else "")
                    + (f"\n精度：{info['tolerance']}" if info.get("tolerance") else "")
                    + (f"\n立创编号：{info['lcsc']}" if info.get("lcsc") else "")
                    + (f"\n链接：{info['link']}" if info.get("link") else "")
                    + (f"\n备注：{info['note']}" if info.get("note") else "")
                )
                self.pending_list.addItem(item)
            self.pending_search.textChanged.connect(self._filter_pending)
            self.pending_list.itemDoubleClicked.connect(self._apply_pending)
        else:
            item = QListWidgetItem("暂无待入库物料")
            item.setFlags(Qt.NoItemFlags)
            self.pending_list.addItem(item)
            self.pending_search.setEnabled(False)
            hint.setText("在 BOM 分析页给采购行打勾后，会出现在这里。")

        layout.addLayout(title_row)
        layout.addWidget(self.pending_search)
        layout.addWidget(self.pending_list, 1)
        layout.addWidget(hint)
        return panel

    @staticmethod
    def _pending_part(pending_pn: str) -> tuple[str, str]:
        base, spec = split_spec(pending_pn)
        if spec and not PASSIVE_VALUE_RE.match(base):
            return pending_pn, ""
        return base, spec

    @staticmethod
    def _part_meta(info: dict) -> str:
        return "；".join(
            x
            for x in (
                info.get("dielectric", ""),
                info.get("tolerance", ""),
                info.get("lcsc", ""),
                info.get("link", ""),
                info.get("note", ""),
            )
            if x
        )

    def _filter_pending(self, text: str) -> None:
        query = text.strip().lower()
        for i in range(self.pending_list.count()):
            item = self.pending_list.item(i)
            haystack = f"{item.text()} {item.toolTip() or ''}".lower()
            item.setHidden(bool(query) and query not in haystack)

    def _apply_pending(self, item: QListWidgetItem) -> None:
        pending_pn = item.data(Qt.UserRole)
        if not pending_pn:
            return
        base, spec = self._pending_part(str(pending_pn))
        self.pn.setCurrentText(base)
        info = self.store.part(base) or {}
        name = info.get("name", "").strip()
        if not name or name == OTHER_NAME or guess_name_preset(name) == OTHER_NAME:
            inferred = default_part_name(base)
            if inferred != OTHER_NAME:
                name = inferred
        if name:
            self._set_name(name)
        if info.get("unit"):
            self.unit.setCurrentText(info["unit"])
        lines = spec_lines(info.get("spec", ""), info.get("voltage", ""))
        self.spec.setText(spec or (lines[0] if lines else ""))
        self.voltage.setText(lines[1] if len(lines) > 1 else "")
        self._fill_from_part()
        if spec:
            self.spec.setText(spec)
        meta = self._part_meta(info)
        if meta:
            self.note.setText(meta)
        qty = self.store.pending_qtys().get(str(pending_pn))
        if qty:
            self.qty.setValue(qty)
        self.qty.setFocus()
        self.qty.lineEdit().selectAll()

    def _clear_pending_matches(self) -> None:
        if self.cleared:
            return
        pn = self.pn.currentText().strip()
        if not pn:
            return
        package = package_of(self.spec.text().strip())
        for pending_pn in self.store.pending_parts():
            base, pending_spec = self._pending_part(pending_pn)
            if base != pn:
                continue
            if pending_spec and pending_spec != package:
                continue
            self.store.set_pending(pending_pn, False)

    def accept(self) -> None:
        if not self.cleared and not self.pn.currentText().strip():
            QMessageBox.warning(self, "缺少料号", "请输入料号，或点「清空此格」。")
            self.pn.setFocus()
            return
        self._clear_pending_matches()
        super().accept()

    def values(self) -> dict:
        return {
            "pn": self.pn.currentText().strip(),
            "name": self._current_name(),
            "spec": self.spec.text().strip(),
            "voltage": self.voltage.text().strip(),
            "unit": self.unit.currentText().strip(),
            "qty": None if self.qty.value() == 0 else float(self.qty.value()),
            "note": self.note.text().strip(),
            "go_next": self.go_next.isChecked(),
        }


class BomImportDialog(QDialog):
    def __init__(self, default_parent: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("导入 BOM")
        self.resize(760, 560)
        self.rows: list[tuple[str, str, float]] = []
        self.meta: dict[str, dict] = {}
        self.errors: list[str] = []
        self.append_mode = False
        self.ai_raw = ""
        self._ai_thread: AIBomThread | None = None
        self._ai_progress: AIProgressDialog | None = None

        hint = QLabel(
            "每行一条：父件, 子件, 用量；后面可选名称、封装、耐压、介质、精度、立创编号、链接、备注（AI 解析会补齐）。\n"
            "也支持两列：料号, 数量（父件取下方填写值）。\n"
            "电阻/电容带封装时把封装写进子件：10K-0603、100nF-0805，分析会按封装匹配库存；"
            "不写封装则按同值合计。\n"
            "可从 Excel / CSV 复制粘贴，或点「读取文件」。格式很乱时点「AI 解析」。"
        )
        hint.setWordWrap(True)
        hint.setObjectName("hint")

        self.parent_edit = QLineEdit(default_parent)
        self.parent_edit.setPlaceholderText("默认父件，例如 PCB-CTRL-V1")

        self.text = QPlainTextEdit()
        self.text.setPlaceholderText(
            "PCB-CTRL-V1, PCBA-CTRL-V1, 1\nPCBA-CTRL-V1, 10K-0603, 6"
        )
        mono = QFont("Consolas")
        mono.setPointSize(9)
        self.text.setFont(mono)

        self.append = QCheckBox("追加到现有 BOM（不勾选则替换）")
        self.info = QLabel("")
        self.info.setObjectName("hint")

        self.ai_info = QLabel("")
        self.ai_info.setObjectName("hint")
        self.ai_info.setWordWrap(True)
        self.raw_btn = QPushButton("查看 AI 原文")
        self.raw_btn.hide()
        self.raw_btn.clicked.connect(self._show_ai_raw)

        file_btn = QPushButton("读取文件…")
        file_btn.clicked.connect(self._load_file)
        self.ai_btn = QPushButton("AI 解析")
        self.ai_btn.setToolTip(
            "把上面的杂乱 BOM 交给 AI 整理成 父件/子件/用量，并补名称、封装、"
            "耐压、电容介质、精度、立创编号、购买链接和特殊备注；"
            "电阻、电容会带上封装。使用「设置 → AI 识图…」里的模型。"
        )
        self.ai_btn.clicked.connect(self._ai_parse)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        ok = buttons.button(QDialogButtonBox.Ok)
        ok.setText("导入")
        ok.setObjectName("accent")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        top = QHBoxLayout()
        top.addWidget(QLabel("父件"))
        top.addWidget(self.parent_edit, 1)
        top.addWidget(file_btn)
        top.addWidget(self.ai_btn)

        ai_row = QHBoxLayout()
        ai_row.setSpacing(8)
        ai_row.addWidget(self.ai_info, 1)
        ai_row.addWidget(self.raw_btn)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 14)
        layout.setSpacing(10)
        layout.addWidget(hint)
        layout.addLayout(top)
        layout.addWidget(self.text, 1)
        layout.addWidget(self.append)
        layout.addWidget(self.info)
        layout.addLayout(ai_row)
        layout.addWidget(buttons)

        self.text.textChanged.connect(self._preview)
        self.parent_edit.textChanged.connect(self._preview)
        self._preview()

    def _load_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择 BOM 文件", "", "表格 (*.csv *.txt *.xlsx *.xlsm);;所有文件 (*)"
        )
        if not path:
            return
        try:
            self.text.setPlainText(importer.read_file(path))
        except Exception as exc:  # noqa: BLE001 - 直接反馈给用户
            QMessageBox.warning(self, "读取失败", str(exc))
            return
        if not self.parent_edit.text().strip():
            self.parent_edit.setText(Path(path).stem)

    def _preview(self) -> None:
        rows, meta, errors = importer.parse_bom_meta(
            self.text.toPlainText(), self.parent_edit.text()
        )
        self.rows, self.meta, self.errors = rows, meta, errors
        parts = [f"{r[0]} → {r[1]} ×{r[2]:g}" for r in rows[:3]]
        text = f"识别 {len(rows)} 行"
        if parts:
            text += "：" + "；".join(parts)
            if len(rows) > 3:
                text += " …"
        if meta:
            text += f"　·　{len(meta)} 项带名称/封装信息"
        if errors:
            text += f"　·　{len(errors)} 行有问题"
        self.info.setText(text)

    # ---------------- AI 解析 ----------------
    def _ai_parse(self) -> None:
        text = self.text.toPlainText().strip()
        if not text:
            QMessageBox.warning(self, "没有 BOM", "先粘贴 BOM 文本或读取文件。")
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
        self.ai_info.setText("正在让 AI 解析…")
        self.ai_info.setToolTip("")
        self.raw_btn.hide()
        self.ai_raw = ""
        self._ai_progress = AIProgressDialog(
            self,
            title="AI 解析 BOM",
            status="正在把 BOM 文本发给 AI… 返回内容会实时显示在下面。",
        )
        self._ai_progress.show()
        thread = AIBomThread(
            text, self.parent_edit.text().strip(), settings, self
        )
        thread.chunk.connect(self._ai_progress.append_chunk)
        thread.reason.connect(self._ai_progress.append_reason)
        thread.done.connect(self._ai_done)
        thread.failed.connect(self._ai_failed)
        thread.finished.connect(self._ai_finished)
        self._ai_thread = thread
        thread.start()

    def _ai_done(self, payload) -> None:
        rows, raw, skipped = payload
        self.ai_raw = raw
        self._close_ai_progress()
        if not rows:
            self._ai_failed("AI 没有解析出有效的 BOM 行。", raw)
            return
        self.text.setPlainText(
            "\n".join(
                ",".join(
                    _csv_cell(x)
                    for x in (
                        parent,
                        child,
                        fmt_qty(qty),
                        name,
                        package,
                        voltage,
                        dielectric,
                        tolerance,
                        lcsc,
                        link,
                        note,
                    )
                )
                for (
                    parent,
                    child,
                    qty,
                    name,
                    package,
                    voltage,
                    dielectric,
                    tolerance,
                    lcsc,
                    link,
                    note,
                ) in rows
            )
        )
        text = (
            f"AI 解析出 {len(rows)} 行，已补名称/封装/耐压/介质/精度/立创编号/"
            "购买链接/备注并替换上方内容；请核对后点「导入」。"
        )
        if skipped:
            text += f"　跳过 {len(skipped)} 行。"
            self.ai_info.setToolTip("\n".join(skipped))
        else:
            self.ai_info.setToolTip("")
        self.ai_info.setText(text)
        self.raw_btn.show()

    def _ai_failed(self, message: str, raw: str = "") -> None:
        self._close_ai_progress()
        self.ai_info.setStyleSheet("color: #c62828;")
        self.ai_info.setText(f"AI 解析失败：{message}")
        self.ai_raw = raw
        if raw:
            self.raw_btn.show()
        QMessageBox.warning(self, "AI 解析失败", message)

    def _ai_finished(self) -> None:
        self._ai_thread = None
        self.ai_btn.setEnabled(True)

    def apply_metadata(self, store: Store) -> None:
        """把 AI 解析出的名称/封装/耐压/介质/精度/立创/链接/备注写进料号档案。"""
        for child, meta in self.meta.items():
            base, spec = split_spec(child)
            if spec and not PASSIVE_VALUE_RE.match(base):
                base, spec = child, ""
            existing = store.part(base) or {}
            name = meta.get("name", "").strip() or existing.get("name", "")
            if not name or guess_name_preset(name) == OTHER_NAME:
                inferred = default_part_name(base)
                if inferred != OTHER_NAME:
                    name = inferred
            package = (
                meta.get("package", "").strip()
                or spec
                or existing.get("spec", "")
            )
            voltage = meta.get("voltage", "").strip() or existing.get("voltage", "")
            dielectric = (
                meta.get("dielectric", "").strip()
                or existing.get("dielectric", "")
            )
            tolerance = (
                meta.get("tolerance", "").strip()
                or existing.get("tolerance", "")
            )
            lcsc = meta.get("lcsc", "").strip() or existing.get("lcsc", "")
            link = meta.get("link", "").strip() or existing.get("link", "")
            note = meta.get("note", "").strip() or existing.get("note", "")
            if not any((name, package, voltage, dielectric, tolerance, lcsc, link, note)):
                continue
            store.upsert_part(
                base,
                name,
                package,
                existing.get("unit", ""),
                voltage,
                note,
                lcsc,
                dielectric,
                tolerance,
                link,
            )

    def _show_ai_raw(self) -> None:
        if self.ai_raw:
            RawTextDialog("AI 解析原文", self.ai_raw, self).exec()

    def _close_ai_progress(self) -> None:
        if self._ai_progress is not None:
            self._ai_progress.finish()
            self._ai_progress.deleteLater()
            self._ai_progress = None

    def accept(self) -> None:
        self.append_mode = self.append.isChecked()
        if not self.rows:
            msg = QMessageBox(self)
            msg.setIcon(QMessageBox.Question)
            msg.setWindowTitle("没有数据")
            msg.setText("没有解析出有效的 BOM 行。")
            if self.errors:
                msg.setInformativeText("\n".join(self.errors[:8]))
            ai_btn = msg.addButton("用 AI 解析", QMessageBox.ActionRole)
            cancel_btn = msg.addButton("取消", QMessageBox.RejectRole)
            msg.setDefaultButton(cancel_btn)
            msg.exec()
            if msg.clickedButton() == ai_btn:
                self._ai_parse()
            return
        if self.errors:
            detail = "\n".join(self.errors[:8])
            if len(self.errors) > 8:
                detail += f"\n… 另有 {len(self.errors) - 8} 行"
            msg = QMessageBox(self)
            msg.setIcon(QMessageBox.Question)
            msg.setWindowTitle("部分行未导入")
            msg.setText(f"{len(self.errors)} 行无法解析，怎么处理？")
            msg.setInformativeText(detail)
            ai_btn = msg.addButton("用 AI 解析", QMessageBox.ActionRole)
            skip_btn = msg.addButton(
                f"仅导入其余 {len(self.rows)} 行", QMessageBox.AcceptRole
            )
            cancel_btn = msg.addButton("取消", QMessageBox.RejectRole)
            msg.setDefaultButton(cancel_btn)
            msg.exec()
            clicked = msg.clickedButton()
            if clicked == ai_btn:
                self._ai_parse()
                return
            if clicked != skip_btn:
                return
        super().accept()


def _csv_cell(value) -> str:
    text = str(value)
    if any(ch in text for ch in ',"\n'):
        return '"' + text.replace('"', '""') + '"'
    return text

