"""BOM 行编辑：改名称/类型、从库存挑替代料、从立创补全。

BOM 页双击任意一行的料号/名称列都打开这里；改完的写法是
``store.set_part_name``（改类型）和 ``store.replace_bom_child``（换料号），
再跑一次分析就能看到结果。
"""

from __future__ import annotations

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..bom import NeedRow, display_pn, join_pn, package_of, split_spec
from ..categories import OTHER_NAME, canonical_minor
from ..jlc import JlcLookup
from ..store import Store, fmt_qty
from .category_picker import show_category_popup


class PartPickerDialog(QDialog):
    """从库存里挑一颗料当替代品：按料号/名称/盒子搜，双击即选。"""

    def __init__(
        self, store: Store, keyword: str = "", parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("从库存选替代料")
        self.resize(780, 540)
        self.store = store
        # (料号, 封装)：封装可能为空（芯片按整号匹配）
        self.chosen: tuple[str, str] | None = None

        self.search = QLineEdit(keyword)
        self.search.setPlaceholderText("搜料号 / 名称 / 盒子；双击一行选中")
        self.search.textChanged.connect(self._reload)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["料号", "名称", "封装", "库存", "位置"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.itemDoubleClicked.connect(lambda *_: self._pick())
        header = self.table.horizontalHeader()
        for col, width in {0: 190, 1: 200, 2: 90, 3: 90, 4: 220}.items():
            header.setSectionResizeMode(col, QHeaderView.Interactive)
            self.table.setColumnWidth(col, width)
        header.setSectionResizeMode(1, QHeaderView.Stretch)

        self.info = QLabel("")
        self.info.setObjectName("hint")

        self.ok = QPushButton("用这个替代")
        self.ok.setObjectName("accent")
        self.ok.clicked.connect(self._pick)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        buttons = QHBoxLayout()
        buttons.addWidget(self.info, 1)
        buttons.addWidget(self.ok)
        buttons.addWidget(cancel)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        layout.addWidget(self.search)
        layout.addWidget(self.table, 1)
        layout.addLayout(buttons)

        self.search.returnPressed.connect(self._pick)
        self._reload()

    # ---- 数据 ----
    def _reload(self) -> None:
        keyword = self.search.text().strip()
        buckets: dict[tuple[str, str], list[Slot]] = {}
        for slot in self.store.search(keyword):
            package = package_of(slot.spec) or split_spec(slot.pn)[1]
            buckets.setdefault((slot.pn, package), []).append(slot)

        self.table.setRowCount(0)
        for (pn, package), slots in sorted(
            buckets.items(), key=lambda kv: (kv[0][0].lower(), kv[0][1])
        ):
            row = self.table.rowCount()
            self.table.insertRow(row)
            counted = [s for s in slots if s.counted]
            stock = sum(float(s.qty or 0) for s in counted)
            stock_text = fmt_qty(stock) if counted else "未盘点"
            if any(not s.counted for s in slots):
                stock_text += "?"
            where = "、".join(f"{s.box}-{s.label}" for s in slots[:3])
            if len(slots) > 3:
                where += f" 等{len(slots)}格"
            name = next((s.name for s in slots if s.name), "")
            values = [display_pn(pn), name, package, stock_text, where]
            for col, text in enumerate(values):
                item = QTableWidgetItem(text)
                item.setData(Qt.UserRole, (pn, package))
                if col == 3:
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.table.setItem(row, col, item)
        total = self.table.rowCount()
        self.info.setText(
            f"共 {total} 种有库存记录的料" if total else "没搜到：换个关键词，或先把料放进格子"
        )
        if total:
            self.table.setCurrentCell(0, 0)
        self.ok.setEnabled(bool(total))

    # ---- 选择 ----
    def _current(self) -> tuple[str, str] | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        item = self.table.item(row, 0)
        if item is None:
            return None
        data = item.data(Qt.UserRole)
        return tuple(data) if data else None

    def _pick(self) -> None:
        chosen = self._current()
        if chosen is None:
            return
        pn, package = chosen
        stock = 0.0
        for slot in self.store.locations(pn):
            if slot.counted:
                stock += float(slot.qty or 0)
        if stock <= 0:
            answer = QMessageBox.question(
                self,
                "这颗没库存",
                f"「{display_pn(pn)}」{package} 现在库存是 0，还要用它替换吗？",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.chosen = chosen
        self.accept()


class BomRowDialog(QDialog):
    """改一行的类型，或从库存里换一颗料。"""

    def __init__(
        self,
        store: Store,
        row: NeedRow,
        parent: QWidget | None = None,
        replace_first: bool = False,
    ) -> None:
        super().__init__(parent)
        self.store = store
        self.row = row
        self._replace_first = replace_first
        self.setWindowTitle(f"BOM 行：{display_pn(row.pn)}")
        self.resize(560, 260)
        self.name = row.name
        self.replacement = ""
        self._popup = None
        self._lookup: JlcLookup | None = None

        info = QLabel(
            f"{display_pn(row.pn)}　需求 {fmt_qty(row.need)}{row.unit}　"
            f"库存 {fmt_qty(row.stock) if row.counted else '未盘点'}　"
            f"位置 {row.locations or '无'}"
        )
        info.setWordWrap(True)
        # 料号可以选中复制（改采购单/立创搜索时常用）
        info.setTextInteractionFlags(Qt.TextSelectableByMouse)

        self.name_edit = QLineEdit(row.name)
        self.name_edit.setPlaceholderText("例如：线性稳压器(LDO)、NOR FLASH、贴片电阻")
        self.name_edit.selectAll()
        self.cat_btn = QPushButton("分类…")
        self.cat_btn.setToolTip("从 454 个小类里挑一个")
        self.cat_btn.clicked.connect(self._open_categories)
        name_row = QHBoxLayout()
        name_row.addWidget(QLabel("名称/类型"))
        name_row.addWidget(self.name_edit, 1)
        name_row.addWidget(self.cat_btn)

        self.lcsc_btn = QPushButton("从立创补全")
        self.lcsc_btn.setToolTip("按立创编号或型号查一次，把类目填到名称里")
        self.lcsc_btn.clicked.connect(self._lcsc_fill)
        self.lcsc_info = QLabel("")
        self.lcsc_info.setObjectName("hint")
        lcsc_row = QHBoxLayout()
        lcsc_row.addWidget(self.lcsc_btn)
        lcsc_row.addWidget(self.lcsc_info, 1)

        self.replace_label = QLabel("替代料：不替换")
        self.replace_label.setObjectName("hint")
        self.replace_label.setWordWrap(True)
        self.pick_btn = QPushButton("从库存选…")
        self.pick_btn.setToolTip("在库里有位置的料中挑一颗，替换掉这一行的料号")
        self.pick_btn.clicked.connect(self._pick_replacement)
        self.clear_btn = QPushButton("不替换")
        self.clear_btn.setEnabled(False)
        self.clear_btn.clicked.connect(self._clear_replacement)
        replace_row = QHBoxLayout()
        replace_row.addWidget(QLabel("替代料"))
        replace_row.addWidget(self.replace_label, 1)
        replace_row.addWidget(self.pick_btn)
        replace_row.addWidget(self.clear_btn)

        note = QLabel(
            "改类型会写进料号档案（同一料号的所有 BOM 一起变）；"
            "换料号只动 BOM 里这一行，用量不变。"
        )
        note.setObjectName("hint")
        note.setWordWrap(True)

        box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        box.button(QDialogButtonBox.Ok).setText("确定")
        box.button(QDialogButtonBox.Cancel).setText("取消")
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 12)
        layout.setSpacing(9)
        layout.addWidget(info)
        layout.addLayout(name_row)
        layout.addLayout(lcsc_row)
        layout.addLayout(replace_row)
        layout.addWidget(note)
        layout.addStretch(1)
        layout.addWidget(box)

    # ---- 分类面板 ----
    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        if self._replace_first:
            self._replace_first = False
            QTimer.singleShot(0, self._pick_replacement)

    def _open_categories(self) -> None:
        if self._popup is not None:
            self._popup.close()
            self._popup.deleteLater()
            self._popup = None
        pos = self.cat_btn.mapToGlobal(QPoint(0, self.cat_btn.height() + 2))
        self._popup = show_category_popup(
            self, self.name_edit.text().strip(), pos, self._category_picked
        )

    def _category_picked(self, name: str) -> None:
        popup = self._popup
        self._popup = None
        self.name_edit.setText(name)
        self.name_edit.setFocus()
        if popup is not None:
            popup.deleteLater()

    # ---- 立创补全 ----
    def _lcsc_fill(self) -> None:
        keyword = (self.row.lcsc or "").strip() or display_pn(self.row.pn)
        if not keyword:
            return
        if self._lookup is None:
            self._lookup = JlcLookup(self.store.base_dir / "jlc_cache.json")
        QGuiApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            part = self._lookup.get(keyword)
        finally:
            QGuiApplication.restoreOverrideCursor()
        if part is None:
            self.lcsc_info.setText(self._lookup.last_error or "没查到")
            return
        minor = ""
        for text in (part.category, part.name, part.describe):
            if not text:
                continue
            candidate = canonical_minor(text)
            if candidate != OTHER_NAME:
                minor = candidate
                break
        if minor:
            self.name_edit.setText(minor)
        detail = " · ".join(
            x for x in (part.code, part.brand, part.package, f"库存 {part.stock}") if x
        )
        if minor:
            self.lcsc_info.setText(detail)
        else:
            self.lcsc_info.setText(f"{detail}（没认出类目，手动选一下）")
        # 整号料顺手把立创编号记进档案，采购单就能直接用；带封装的子件不记
        if part.code and not self.row.lcsc and self.row.part_pn in ("", self.row.pn):
            try:
                self.store.set_part_lcsc(self.row.part_pn or self.row.pn, part.code)
            except Exception:  # noqa: BLE001 - 编号补不上不影响改名
                pass

    # ---- 替代料 ----
    def _pick_replacement(self) -> None:
        dlg = PartPickerDialog(self.store, display_pn(self.row.pn), self)
        accepted = dlg.exec()
        chosen = dlg.chosen
        dlg.deleteLater()
        if accepted != QDialog.Accepted or not chosen:
            return
        pn, package = chosen
        new_child = join_pn(pn, package)
        if not new_child or new_child == self.row.pn:
            self._clear_replacement()
            return
        self.replacement = new_child
        self.replace_label.setText(
            f"替代料：{display_pn(new_child)}（用量 {fmt_qty(self.row.need)}{self.row.unit} 不变）"
        )
        self.clear_btn.setEnabled(True)

    def _clear_replacement(self) -> None:
        self.replacement = ""
        self.replace_label.setText("替代料：不替换")
        self.clear_btn.setEnabled(False)

    # ---- 结果 ----
    def accept(self) -> None:
        self.name = self.name_edit.text().strip()
        super().accept()


__all__ = ["BomRowDialog", "PartPickerDialog"]
