"""识图结果确认：每格显示实图 + OCR 建议，确认后才写库。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QStyledItemDelegate,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..categories import canonical_minor, split_category
from ..ocr import CellResult
from ..store import Box, cell_label
from .batch_table import BatchEditTable
from .raw_dialogs import RawTextDialog

PLACEHOLDERS = {
    2: "识别到的料号，可改",
    4: "点击选择小类",
    5: "可留空",
    6: "可留空",
    7: "可留空",
}


def _cell_key(label: str) -> tuple[int, ...]:
    """按格位编号数值排序：1-1 … 1-28，再 2-1 …"""
    try:
        return tuple(int(part) for part in label.split("-"))
    except ValueError:
        return (10**9,)


class _PlaceholderDelegate(QStyledItemDelegate):
    """空格子里画灰色提示，和原来的输入框占位文字一致。"""

    def paint(self, painter, option, index) -> None:
        super().paint(painter, option, index)
        if index.data(Qt.DisplayRole):
            return
        text = index.data(Qt.UserRole)
        if not text:
            return
        painter.save()
        painter.setPen(QColor("#9aa3b2"))
        painter.drawText(
            option.rect.adjusted(6, 0, -6, 0),
            Qt.AlignLeft | Qt.AlignVCenter,
            text,
        )
        painter.restore()


class _ReviewTable(BatchEditTable):
    """识图确认表格：批量填文本/设小类/清空 + 点勾选框批量勾选「写入」。"""

    def __init__(self, rows: int, cols: int, parent=None):
        super().__init__(rows, cols, parent)
        self.fill_cols = (2, 5, 6, 7)
        self.clear_cols = (2, 4, 5, 6, 7)
        self.category_col = 4
        self.major_col = 3


class OcrReviewDialog(QDialog):
    def __init__(
        self,
        box: Box,
        results: list[CellResult],
        parent=None,
        raw_response: str = "",
    ):
        super().__init__(parent)
        self.box = box
        self.raw_response = raw_response
        self.setWindowTitle(f"识图确认 · {box.name}")
        self.resize(1240, 760)
        self._rows = []
        self._values: list[tuple] = []
        self._changing = False
        self.retry_align = False

        results = sorted(
            results,
            key=lambda item: _cell_key(
                cell_label(item.row, item.col, box.cols, box.blocks)
            ),
        )

        hint = QLabel(
            "OCR 只作建议：请对照每格实图修正料号、类型和特殊标注；"
            "类型分「大类 / 小类」，小类点击选择，大类会自动跟着变；"
            "只有选「其他」时才需要输入自定义名称。"
            "数量不会被识别，已有数量会保留。置信度低的格子默认不勾选。"
            "可拖选多格批量操作：直接打字、双击或 F2/回车开始编辑，"
            "回车或 Tab 一次填入所有所选格；点小类列一次套用到所选行；"
            "点「写入」勾选框一次勾上/取消所选行；Delete 清空所选格。"
        )
        hint.setObjectName("hint")
        hint.setWordWrap(True)

        self.table = _ReviewTable(len(results), 10, self)
        self.table.setHorizontalHeaderLabels(
            [
                "格位",
                "实图",
                "料号 / 型号",
                "大类",
                "小类",
                "规格",
                "耐压 / 标注",
                "备注",
                "置信度",
                "写入",
            ]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setSelectionBehavior(QAbstractItemView.SelectItems)
        self.table.setEditTriggers(
            QAbstractItemView.DoubleClicked
            | QAbstractItemView.EditKeyPressed
            | QAbstractItemView.AnyKeyPressed
        )
        self.table.setItemDelegate(_PlaceholderDelegate(self.table))
        header = self.table.horizontalHeader()
        widths = (64, 120, 180, 210, 190, 76, 110, 140, 56, 52)
        for col, width in enumerate(widths):
            self.table.setColumnWidth(col, width)
        header.setSectionResizeMode(0, QHeaderView.Fixed)
        header.setSectionResizeMode(1, QHeaderView.Fixed)
        header.setSectionResizeMode(2, QHeaderView.Interactive)
        header.setSectionResizeMode(3, QHeaderView.Interactive)
        header.setSectionResizeMode(4, QHeaderView.Interactive)
        header.setSectionResizeMode(5, QHeaderView.Fixed)
        header.setSectionResizeMode(6, QHeaderView.Fixed)
        header.setSectionResizeMode(7, QHeaderView.Interactive)
        header.setSectionResizeMode(8, QHeaderView.Fixed)
        header.setSectionResizeMode(9, QHeaderView.Fixed)

        for i, res in enumerate(results):
            self.table.setRowHeight(i, 78)
            label = QTableWidgetItem(
                cell_label(res.row, res.col, box.cols, box.blocks)
            )
            label.setFlags(label.flags() & ~Qt.ItemIsEditable)
            label.setToolTip(f"OCR 原文：{res.raw or '（空）'}")
            self.table.setItem(i, 0, label)

            image = QLabel()
            pixmap = QPixmap(res.crop)
            if not pixmap.isNull():
                image.setPixmap(
                    pixmap.scaled(
                        112,
                        64,
                        Qt.KeepAspectRatio,
                        Qt.SmoothTransformation,
                    )
                )
            image.setAlignment(Qt.AlignCenter)
            image.setAttribute(Qt.WA_TransparentForMouseEvents)
            shot = QTableWidgetItem()
            shot.setFlags(shot.flags() & ~Qt.ItemIsEditable)
            shot.setToolTip(
                f"{res.source or 'OCR'} · 置信度 {res.confidence:.0%}\n"
                f"原文：{res.raw or '（空）'}"
            )
            self.table.setItem(i, 1, shot)
            self.table.setCellWidget(i, 1, image)

            major, minor = split_category(res.name)
            for col, text in (
                (2, res.pn),
                (4, minor),
                (5, res.spec),
                (6, res.voltage),
                (7, res.note),
            ):
                item = QTableWidgetItem(text)
                item.setData(Qt.UserRole, PLACEHOLDERS[col])
                if col == 2 and not text.strip():
                    item.setBackground(QColor("#fff7e6"))
                if col == 4:
                    item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                    item.setToolTip("点击打开分类选择；选「其他」可输入自定义名称")
                self.table.setItem(i, col, item)

            major_item = QTableWidgetItem(major if minor else "")
            major_item.setFlags(major_item.flags() & ~Qt.ItemIsEditable)
            major_item.setToolTip(
                f"立创大类：{major}\n由小类自动决定"
                if major
                else "立创大类，由小类自动决定"
            )
            self.table.setItem(i, 3, major_item)

            confidence = QTableWidgetItem(
                f"{res.confidence:.0%}" if res.confidence > 0 else "—"
            )
            confidence.setFlags(confidence.flags() & ~Qt.ItemIsEditable)
            confidence.setTextAlignment(Qt.AlignCenter)
            confidence.setToolTip(
                f"{res.source or 'OCR'} · {res.raw or '（空）'}"
            )
            if res.confidence and res.confidence < 0.5:
                confidence.setForeground(Qt.GlobalColor.darkYellow)
            self.table.setItem(i, 8, confidence)

            check = QCheckBox()
            check.setChecked(
                bool(res.pn.strip())
                and (res.source != "AI" or res.confidence >= 0.5)
            )
            check.clicked.connect(
                lambda _checked=False, row=i: self._check_clicked(row)
            )
            holder = QWidget()
            holder_layout = QHBoxLayout(holder)
            holder_layout.setContentsMargins(0, 0, 0, 0)
            holder_layout.setAlignment(Qt.AlignCenter)
            holder_layout.addWidget(check)
            self.table.setCellWidget(i, 9, holder)

            self._rows.append((res, check))

        self.table.itemChanged.connect(self._item_changed)

        buttons = QDialogButtonBox(self)
        apply_btn = buttons.addButton("写入勾选格位", QDialogButtonBox.AcceptRole)
        retry_btn = buttons.addButton("重新对格", QDialogButtonBox.ActionRole)
        buttons.addButton("取消", QDialogButtonBox.RejectRole)
        apply_btn.clicked.connect(self._accept)
        retry_btn.clicked.connect(self._retry_align)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        hint_row = QHBoxLayout()
        hint_row.setSpacing(8)
        hint_row.addWidget(hint, 1)
        if raw_response:
            raw_btn = QPushButton("查看 AI 原文")
            raw_btn.setToolTip("显示模型这次返回的完整内容")
            raw_btn.clicked.connect(
                lambda: RawTextDialog(
                    f"AI 原文 · {self.box.name}", self.raw_response, self
                ).exec()
            )
            hint_row.addWidget(raw_btn)
        layout.addLayout(hint_row)
        layout.addWidget(self.table, 1)
        layout.addWidget(buttons)

    def values(self) -> list[tuple]:
        return self._values

    def _retry_align(self) -> None:
        self.retry_align = True
        self.reject()

    def _item_changed(self, item: QTableWidgetItem) -> None:
        if self._changing:
            return
        if item.column() == 2:
            self._changing = True
            try:
                empty = not item.text().strip()
                item.setBackground(QColor("#fff7e6") if empty else QBrush())
                if not empty:
                    self._rows[item.row()][1].setChecked(True)
            finally:
                self._changing = False

    def _check_clicked(self, row: int) -> None:
        checked = self._rows[row][1].isChecked()
        rows = {row} | {i.row() for i in self.table.selectedIndexes()}
        if len(rows) <= 1:
            return
        for r in rows:
            self._rows[r][1].setChecked(checked)

    def _accept(self) -> None:
        values = []
        blank = []
        for i, (res, check) in enumerate(self._rows):
            if not check.isChecked():
                continue
            pn_text = self.table.item(i, 2).text().strip()
            if not pn_text:
                blank.append(cell_label(res.row, res.col, self.box.cols, self.box.blocks))
                continue
            values.append(
                (
                    res.row,
                    res.col,
                    pn_text,
                    canonical_minor(self.table.item(i, 4).text().strip()),
                    self.table.item(i, 5).text().strip(),
                    self.table.item(i, 6).text().strip(),
                    self.table.item(i, 7).text().strip(),
                )
            )
        if blank:
            QMessageBox.warning(
                self,
                "还有空料号",
                "这些勾选的格位没有料号，请填写或取消勾选：\n" + "、".join(blank),
            )
            return
        if not values:
            QMessageBox.information(self, "没有选择", "没有勾选要写入的格位。")
            return
        self._values = values
        self.accept()
