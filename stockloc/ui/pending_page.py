"""待入库管理：汇总 BOM / 采购订单加入的待入库料。"""

from __future__ import annotations

from urllib.parse import quote

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..bom import (
    PASSIVE_VALUE_RE,
    default_part_name,
    display_pn,
    package_of,
    pending_sort_key,
    split_spec,
)
from ..categories import split_category
from ..store import Store, fmt_qty, spec_lines
from .batch_table import BatchEditTable

HEADERS = [
    "料号",
    "数量",
    "大类",
    "小类",
    "封装",
    "耐压",
    "介质",
    "精度",
    "立创编号",
    "淘宝链接",
    "备注",
]


class PendingPage(QWidget):
    dataChanged = Signal()
    goMapRequested = Signal()

    def __init__(self, store: Store, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self._pns: list[str] = []
        self._collapsed: set[int] = set()
        self._group_rows: dict[int, int] = {}

        title = QLabel("待入库管理")
        title.setObjectName("section")
        hint = QLabel(
            "每次导入的料按批次分组；点组头左侧的箭头折叠，右侧可以重命名或删除整组。\n"
            "双击链接/立创编号打开网页；其他单元格直接打字、双击或 F2 开始编辑，"
            "回车或 Tab 一次填入所有所选格，Delete 清空所选格；"
            "点「小类」列弹出大类/小类面板，多选行后一次套用。改完点「保存修改」。\n"
            "选中后可取消待入库；去库位图双击格子，右侧待入库清单里选料并保存，成功后会自动消失。"
        )
        hint.setObjectName("hint")
        hint.setWordWrap(True)

        self.search = QLineEdit()
        self.search.setPlaceholderText(
            "搜索组名 / 料号 / 名称 / 封装 / 立创编号 / 链接"
        )
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.refresh)

        self.refresh_btn = QPushButton("刷新")
        self.refresh_btn.clicked.connect(self.refresh)
        self.open_btn = QPushButton("打开链接")
        self.open_btn.clicked.connect(self._open_link)
        self.save_btn = QPushButton("保存修改")
        self.save_btn.setObjectName("accent")
        self.save_btn.clicked.connect(self._save_edits)
        self.remove_btn = QPushButton("取消待入库（选中）")
        self.remove_btn.setObjectName("danger")
        self.remove_btn.clicked.connect(self._remove_selected)
        self.go_btn = QPushButton("去库位图入库")
        self.go_btn.setObjectName("accent")
        self.go_btn.clicked.connect(self.goMapRequested.emit)

        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(self.search, 1)
        top.addWidget(self.refresh_btn)
        top.addWidget(self.open_btn)
        top.addWidget(self.save_btn)
        top.addWidget(self.remove_btn)
        top.addWidget(self.go_btn)

        self.table = BatchEditTable(0, len(HEADERS))
        self.table.fill_cols = (0, 1, 4, 5, 6, 7, 8, 9, 10)
        self.table.clear_cols = (0, 1, 3, 4, 5, 6, 7, 8, 9, 10)
        self.table.category_col = 3
        self.table.major_col = 2
        self.table.setHorizontalHeaderLabels(HEADERS)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectItems)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(
            QAbstractItemView.EditKeyPressed | QAbstractItemView.AnyKeyPressed
        )
        self.table.cellDoubleClicked.connect(self._cell_double_clicked)
        header = self.table.horizontalHeader()
        header.setHighlightSections(False)
        for col, width in (
            (0, 160),
            (1, 60),
            (2, 90),
            (3, 110),
            (4, 75),
            (5, 65),
            (6, 65),
            (7, 65),
            (8, 95),
            (9, 260),
            (10, 150),
        ):
            header.setSectionResizeMode(col, QHeaderView.Interactive)
            self.table.setColumnWidth(col, width)
        header.setSectionResizeMode(9, QHeaderView.Stretch)

        self.status = QLabel("")
        self.status.setObjectName("hint")
        self.status.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)
        layout.addWidget(title)
        layout.addWidget(hint)
        layout.addLayout(top)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.status)

        self.refresh()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()

    def refresh(self) -> None:
        keyword = self.search.text().strip().lower()
        batches = self.store.pending_batches()
        self.table.setUpdatesEnabled(False)
        self.table.clearSpans()
        self.table.setRowCount(0)
        self._group_rows = {}
        shown_parts = 0
        total_parts = 0
        shown_groups = 0
        row = 0
        for batch in batches:
            pns = sorted(
                self.store.pending_parts(batch.id), key=pending_sort_key
            )
            qtys = self.store.pending_qtys(batch.id)
            total_parts += len(pns)
            parts = [self._part_values(pn, qtys) for pn in pns]
            group_match = bool(keyword and keyword in batch.name.lower())
            visible = parts
            if keyword and not group_match:
                visible = [
                    part for part in parts if keyword in self._part_haystack(part)
                ]
                if not visible:
                    continue
            shown_groups += 1
            total_qty = sum(
                float(qtys.get(pn) or 0) for pn in pns
            )
            self.table.insertRow(row)
            self._add_group_header(row, batch, len(pns), total_qty)
            self._group_rows[row] = batch.id
            self.table.setRowHeight(row, 32)
            header_row = row
            row += 1
            for part in visible:
                self.table.insertRow(row)
                self._fill_part_row(row, part, batch.id)
                self.table.setRowHeight(row, 28)
                row += 1
                shown_parts += 1
            if batch.id in self._collapsed:
                for hidden in range(header_row + 1, row):
                    self.table.setRowHidden(hidden, True)
        self.table.setUpdatesEnabled(True)
        self._pns = sorted(
            self.store.pending_parts(), key=pending_sort_key
        )
        self.remove_btn.setEnabled(bool(shown_parts))
        text = f"{shown_groups} 组 / {shown_parts} 项待入库"
        if keyword:
            text += f"（共 {len(batches)} 组 / {total_parts} 项）"
        self.status.setText(text)

    def _part_values(self, pn: str, qtys: dict[str, float]) -> dict:
        base, spec = split_spec(pn)
        if spec and not PASSIVE_VALUE_RE.match(base):
            base, spec = pn, ""
        info = self.store.part(base) or {}
        name = info.get("name", "").strip() or default_part_name(base)
        lines = spec_lines(info.get("spec", ""), info.get("voltage", ""))
        package = package_of(
            spec or (lines[0] if len(lines) > 1 else info.get("spec", ""))
        )
        voltage = (
            lines[1] if len(lines) > 1 else info.get("voltage", "").strip()
        )
        return {
            "pn": pn,
            "display": display_pn(pn),
            "base": base,
            "name": name,
            "package": package,
            "voltage": voltage,
            "dielectric": info.get("dielectric", "").strip(),
            "tolerance": info.get("tolerance", "").strip(),
            "lcsc": info.get("lcsc", "").strip(),
            "link": info.get("link", "").strip(),
            "note": info.get("note", "").strip(),
            "qty": qtys.get(pn),
        }

    @staticmethod
    def _part_haystack(part: dict) -> str:
        return " ".join(
            (
                part["pn"],
                part["display"],
                part["base"],
                part["name"],
                part["package"],
                part["voltage"],
                part["dielectric"],
                part["tolerance"],
                part["lcsc"],
                part["link"],
                part["note"],
            )
        ).lower()

    def _add_group_header(self, row: int, batch, count: int, total: float) -> None:
        cell = QWidget(self.table)
        cell.setObjectName("pendingGroup")
        cell.setStyleSheet(
            "QWidget#pendingGroup{background:#f3f7ff;border-radius:6px;}"
            "QLabel{color:#3d4657;font-weight:600;background:transparent;}"
            "QPushButton{background:transparent;border:0;color:#2f6fed;"
            "padding:2px 6px;}"
            "QPushButton:hover{background:#e6efff;border-radius:4px;}"
        )
        line = QHBoxLayout(cell)
        line.setContentsMargins(6, 2, 6, 2)
        line.setSpacing(6)
        collapsed = batch.id in self._collapsed
        toggle = QPushButton("▸" if collapsed else "▾", cell)
        toggle.setFixedSize(20, 20)
        toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        toggle.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        toggle.clicked.connect(
            lambda _checked=False, batch_id=batch.id: self._toggle_batch(batch_id)
        )
        when = batch.created_at[5:16] if len(batch.created_at) >= 16 else batch.created_at
        label = QLabel(
            f"{batch.name} · {count} 种 / {fmt_qty(total) or '0'} 个 · {when}",
            cell,
        )
        label.setToolTip(
            f"{batch.name}\n{count} 种 / {fmt_qty(total) or '0'} 个\n"
            f"导入时间 {batch.created_at}\n来源 {batch.source or '—'}"
        )
        rename = QPushButton("重命名", cell)
        rename.setCursor(Qt.CursorShape.PointingHandCursor)
        rename.clicked.connect(
            lambda _checked=False, batch_id=batch.id: self._rename_batch(batch_id)
        )
        delete = QPushButton("删除", cell)
        delete.setCursor(Qt.CursorShape.PointingHandCursor)
        delete.clicked.connect(
            lambda _checked=False, batch_id=batch.id: self._delete_batch(batch_id)
        )
        line.addWidget(toggle)
        line.addWidget(label, 1)
        line.addWidget(rename)
        line.addWidget(delete)
        self.table.setCellWidget(row, 0, cell)
        self.table.setSpan(row, 0, 1, len(HEADERS))
        item = QTableWidgetItem("")
        item.setFlags(Qt.ItemFlag.NoItemFlags)
        self.table.setItem(row, 0, item)

    def _fill_part_row(self, row: int, part: dict, batch_id: int) -> None:
        pn_item = QTableWidgetItem(part["display"])
        pn_item.setData(Qt.UserRole, part["pn"])
        pn_item.setData(Qt.UserRole + 1, batch_id)
        pn_item.setToolTip(part["display"])
        self.table.setItem(row, 0, pn_item)
        major, minor = split_category(part["name"])
        major_item = QTableWidgetItem(major if minor else "")
        major_item.setFlags(major_item.flags() & ~Qt.ItemIsEditable)
        self.table.setItem(row, 2, major_item)
        minor_item = QTableWidgetItem(minor)
        minor_item.setFlags(minor_item.flags() & ~Qt.ItemIsEditable)
        minor_item.setToolTip("点击打开分类选择；选「其他」可输入自定义名称")
        self.table.setItem(row, 3, minor_item)
        qty_text = fmt_qty(part["qty"]) if part["qty"] else ""
        for col, value in (
            (1, qty_text),
            (4, part["package"]),
            (5, part["voltage"]),
            (6, part["dielectric"]),
            (7, part["tolerance"]),
            (8, part["lcsc"]),
            (9, part["link"]),
            (10, part["note"]),
        ):
            item = QTableWidgetItem(str(value or ""))
            item.setToolTip(str(value or ""))
            if col == 4:
                item.setData(Qt.UserRole, str(value or ""))
            self.table.setItem(row, col, item)

    def _toggle_batch(self, batch_id: int) -> None:
        if batch_id in self._collapsed:
            self._collapsed.discard(batch_id)
        else:
            self._collapsed.add(batch_id)
        self.refresh()

    def _rename_batch(self, batch_id: int) -> None:
        batch = self.store.pending_batch(batch_id)
        if batch is None:
            return
        name, ok = QInputDialog.getText(
            self, "重命名批次", "批次名", text=batch.name
        )
        if not ok:
            return
        try:
            self.store.rename_pending_batch(batch_id, name)
        except ValueError as exc:
            QMessageBox.warning(self, "没有重命名", str(exc))
            return
        self.refresh()
        self.dataChanged.emit()

    def _delete_batch(self, batch_id: int) -> None:
        batch = self.store.pending_batch(batch_id)
        if batch is None:
            return
        answer = QMessageBox.question(
            self,
            "删除这一组待入库？",
            f"「{batch.name}」里的待入库零件会一起删除。\n"
            "已焊接记录和库存不受影响。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.store.delete_pending_batch(batch_id)
        self.refresh()
        self.dataChanged.emit()

    def _selected_pns(self) -> list[str]:
        pns = []
        for row in sorted({i.row() for i in self.table.selectedIndexes()}):
            item = self.table.item(row, 0)
            if item is not None:
                pn = item.data(Qt.UserRole)
                if pn:
                    pns.append(str(pn))
        return list(dict.fromkeys(pns))

    def _remove_selected(self) -> None:
        pns = self._selected_pns()
        if not pns:
            QMessageBox.information(self, "没有选中", "先选中要取消的待入库项。")
            return
        for pn in pns:
            self.store.set_pending(pn, False)
        self.refresh()
        self.dataChanged.emit()

    def _cell(self, row: int, col: int) -> str:
        item = self.table.item(row, col)
        return item.text().strip() if item is not None else ""

    @staticmethod
    def _lcsc_url(lcsc: str) -> str:
        lcsc = lcsc.strip().upper()
        if lcsc.startswith("C") and lcsc[1:].isdigit():
            return f"https://www.lcsc.com/product-detail/{lcsc}.html"
        return "https://www.lcsc.com/search?q=" + quote(lcsc)

    @staticmethod
    def _web_url(text: str) -> str:
        text = text.strip()
        if not text:
            return ""
        if not text.lower().startswith(("http://", "https://")):
            text = "https://" + text
        return text

    def _cell_double_clicked(self, row: int, col: int) -> None:
        if row in self._group_rows:
            return
        if col in (8, 9) and self._cell(row, col):
            self._open_text(row, col)
            return
        item = self.table.item(row, col)
        if item is not None:
            self.table.editItem(item)

    def _open_text(self, row: int, col: int) -> None:
        text = self._cell(row, col)
        if not text:
            QMessageBox.information(self, "没有内容", "这一格没有可打开的链接或编号。")
            return
        url = self._lcsc_url(text) if col == 8 else self._web_url(text)
        QDesktopServices.openUrl(QUrl(url))

    def _open_link(self) -> None:
        pns = self._selected_pns()
        if not pns:
            QMessageBox.information(self, "没有选中", "先选中一项。")
            return
        row = next(
            (
                i
                for i in range(self.table.rowCount())
                if self.table.item(i, 0) is not None
                and self.table.item(i, 0).data(Qt.UserRole) == pns[0]
            ),
            None,
        )
        if row is None:
            return
        if self._cell(row, 9):
            self._open_text(row, 9)
        elif self._cell(row, 8):
            self._open_text(row, 8)
        else:
            QMessageBox.information(self, "没有链接", "这一项没有保存链接或立创编号。")

    def _save_edits(self) -> None:
        records: list[tuple] = []
        errors: list[str] = []
        for i in range(self.table.rowCount()):
            if i in self._group_rows:
                continue
            pn_item = self.table.item(i, 0)
            if pn_item is None:
                continue
            old_pn = str(pn_item.data(Qt.UserRole) or "").strip()
            batch_id = int(pn_item.data(Qt.UserRole + 1) or 0)
            pn_text = (
                pn_item.text().strip().replace("Ω", "R").replace("ω", "R")
            )
            if not pn_text:
                errors.append(f"第 {i + 1} 行没有料号")
                continue
            qty_text = self._cell(i, 1)
            try:
                qty = float(qty_text) if qty_text else None
            except ValueError:
                errors.append(f"{pn_text}：数量「{qty_text}」不是数字")
                continue
            if qty is not None and qty < 0:
                errors.append(f"{pn_text}：数量不能小于 0")
                continue
            name = self._cell(i, 3)
            package = package_of(self._cell(i, 4))
            voltage = self._cell(i, 5)
            dielectric = self._cell(i, 6)
            tolerance = self._cell(i, 7)
            lcsc = self._cell(i, 8).upper()
            link = self._cell(i, 9)
            note = self._cell(i, 10)

            package_item = self.table.item(i, 4)
            initial_package = (
                str(package_item.data(Qt.UserRole) or "") if package_item else ""
            )
            pn_changed = pn_text != display_pn(old_pn)
            package_changed = package != initial_package
            old_base, old_spec = split_spec(old_pn)
            if old_spec and not PASSIVE_VALUE_RE.match(old_base):
                old_spec = ""
            base, pn_spec = split_spec(pn_text)
            if pn_spec and not PASSIVE_VALUE_RE.match(base):
                base, pn_spec = pn_text, ""
            if PASSIVE_VALUE_RE.match(base):
                if package_changed:
                    spec = package
                elif pn_changed:
                    spec = pn_spec or package
                else:
                    spec = old_spec
                display = f"{base}-{spec}" if spec else base
                save_spec = (
                    spec if pn_changed or package_changed or old_spec else package
                )
            else:
                display = pn_text
                save_spec = package
            if not name:
                name = default_part_name(base)
            records.append(
                (old_pn, display, base, save_spec, qty, name,
                 voltage, note, lcsc, dielectric, tolerance, link, batch_id)
            )

        if errors:
            QMessageBox.warning(
                self,
                "未保存修改",
                "以下行有问题，所有修改都没有保存：\n"
                + "\n".join(errors[:8])
                + ("\n…" if len(errors) > 8 else ""),
            )
            return
        if not records:
            return

        for (
            old_pn,
            display,
            base,
            save_spec,
            qty,
            name,
            voltage,
            note,
            lcsc,
            dielectric,
            tolerance,
            link,
            batch_id,
        ) in records:
            self.store.save_part_meta(
                base,
                name,
                save_spec,
                voltage,
                note,
                lcsc,
                dielectric,
                tolerance,
                link,
            )
            if old_pn and old_pn != display:
                self.store.set_pending(old_pn, False)
            self.store.set_pending(
                display, True, qty, batch_id=batch_id or None
            )
            self.store.set_pending_qty(display, qty)

        self.refresh()
        self.dataChanged.emit()
        self.status.setText(f"已保存 {len(records)} 项修改。")
