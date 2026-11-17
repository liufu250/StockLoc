"""库存变动记录：每次数量变动记一笔，可按批撤销回原数量。"""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..bom import display_pn
from ..store import Store, fmt_qty
from .shortcuts import keys

HEADERS = [
    "次",
    "时间",
    "操作",
    "料号",
    "名称",
    "盒子",
    "格位",
    "原数量",
    "新数量",
    "变动",
    "状态",
]


class StockLogPage(QWidget):
    dataChanged = Signal()
    locateRequested = Signal(int, int, int)

    def __init__(self, store: Store, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self._rows: list[dict] = []

        title = QLabel("库存变动记录")
        title.setObjectName("section")
        hint = QLabel(
            keys(
                "格位数量或料号变动都记在这里：入库录入、编辑格位、焊接扣减/恢复、删格、换料号。\n"
                "相邻 60 秒内的记录合并为「一次」，每次默认收起成一行汇总，双击展开看明细。"
                "选中整行（或展开后 Ctrl/Shift 多选几条）点「撤销选中」，把这些记录所在批次的格位"
                "改回变动前的状态：新增的删掉，删掉的连规格/备注一起恢复；"
                "格位之后又被改过（料号或数量变了）的会跳过。纯移动格位不记，仍用库位图的 Ctrl+Z。"
                "双击明细行跳到库位图对应格子。"
            )
        )
        hint.setObjectName("hint")
        hint.setWordWrap(True)

        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索料号 / 名称 / 盒子 / 格位 / 操作")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._debounce)

        self.refresh_btn = QPushButton("刷新")
        self.refresh_btn.clicked.connect(self.refresh)
        self.undo_btn = QPushButton("撤销选中")
        self.undo_btn.setObjectName("danger")
        self.undo_btn.clicked.connect(self._undo_selected)
        self.undo_btn.setEnabled(False)

        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(self.search, 1)
        top.addWidget(self.refresh_btn)
        top.addWidget(self.undo_btn)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(len(HEADERS))
        self.tree.setHeaderLabels(HEADERS)
        self.tree.setRootIsDecorated(True)
        self.tree.setItemsExpandable(True)
        self.tree.setExpandsOnDoubleClick(False)
        self.tree.setAlternatingRowColors(True)
        self.tree.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tree.setUniformRowHeights(True)
        self.tree.setIndentation(16)
        self.tree.doubleClicked.connect(self._locate)
        self.tree.itemSelectionChanged.connect(self._on_selection)
        header = self.tree.header()
        header.setHighlightSections(False)
        for col, width in (
            (0, 56),
            (1, 140),
            (2, 110),
            (3, 150),
            (4, 90),
            (5, 110),
            (6, 50),
            (7, 65),
            (8, 65),
            (9, 65),
            (10, 60),
        ):
            header.setSectionResizeMode(col, QHeaderView.Interactive)
            self.tree.setColumnWidth(col, width)
        header.setSectionResizeMode(4, QHeaderView.Stretch)

        self.status = QLabel("")
        self.status.setObjectName("hint")
        self.status.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)
        layout.addWidget(title)
        layout.addWidget(hint)
        layout.addLayout(top)
        layout.addWidget(self.tree, 1)
        layout.addWidget(self.status)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(120)
        self._timer.timeout.connect(self.refresh)

        self.refresh()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()

    def _debounce(self) -> None:
        self._timer.start()

    def refresh(self) -> None:
        self._rows = self.store.stock_log(self.search.text().strip())
        # 按「次」分组（列表新的在前，每组内也保持新的在前）
        groups: dict[int, list[dict]] = {}
        for e in self._rows:
            groups.setdefault(e["group"], []).append(e)
        bold = QFont(self.font())
        bold.setBold(True)
        self.tree.setUpdatesEnabled(False)
        self.tree.clear()
        for group, entries in groups.items():
            item = self._group_item(group, entries, bold)
            for e in entries:
                item.addChild(self._entry_item(e))
            self.tree.addTopLevelItem(item)
        self.tree.setUpdatesEnabled(True)

        undone = sum(1 for e in self._rows if e["undone"])
        text = f"{len(self._rows)} 条变动 · {len(groups)} 次"
        if undone:
            text += f"（其中 {undone} 条已撤销）"
        self.status.setText(text)
        self._on_selection()

    @staticmethod
    def _qty_texts(entry: dict) -> tuple[str, str, str]:
        old, new = entry["old_qty"], entry["new_qty"]
        old_text = fmt_qty(old)
        new_text = fmt_qty(new)
        if entry["old_empty"]:
            old_text = "空"
        elif old is None:
            old_text = "—"
        if entry["new_empty"]:
            new_text = "空"
        elif new is None:
            new_text = "—"
        delta = ""
        if entry["old_empty"] and new is not None:
            delta = "+" + fmt_qty(new)
        elif entry["new_empty"] and old is not None:
            delta = "-" + fmt_qty(old)
        elif old is not None and new is not None:
            diff = float(new) - float(old)
            if diff > 0:
                delta = "+" + fmt_qty(diff)
            elif diff < 0:
                delta = fmt_qty(diff)
            else:
                delta = "±0"
        return old_text, new_text, delta

    def _group_item(
        self, group: int, entries: list[dict], bold: QFont
    ) -> QTreeWidgetItem:
        start = min(e["ts"] for e in entries)
        end = max(e["ts"] for e in entries)
        actions = list(dict.fromkeys(e["action"] for e in entries))
        if len(actions) == 1:
            action_text = (
                actions[0] if len(entries) == 1 else f"{actions[0]} ×{len(entries)}"
            )
        else:
            action_text = "、".join(actions)
        pns = list(dict.fromkeys(display_pn(e["pn"]) for e in entries))
        pn_text = pns[0] if len(pns) == 1 else f"{len(pns)} 种料号"
        names = list(dict.fromkeys(e["name"] for e in entries if e["name"]))
        name_text = names[0] if len(names) == 1 else ""
        boxes = list(dict.fromkeys(e["box"] for e in entries))
        box_text = boxes[0] if len(boxes) == 1 else f"{len(boxes)} 个盒子"
        slots = {(e["box_id"], e["row"], e["col"]) for e in entries}
        undone = sum(1 for e in entries if e["undone"])
        if undone == 0:
            state = ""
        elif undone == len(entries):
            state = "已撤销"
        else:
            state = f"{undone}/{len(entries)} 已撤销"
        if len(entries) == 1:
            old_text, new_text, delta = self._qty_texts(entries[0])
        else:
            old_text = new_text = delta = "—"
        item = QTreeWidgetItem(
            [
                str(group),
                start,
                action_text,
                pn_text,
                name_text,
                box_text,
                f"{len(slots)}格",
                old_text,
                new_text,
                delta,
                state,
            ]
        )
        item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        item.setData(0, Qt.UserRole, entries)
        for c in range(len(HEADERS)):
            item.setFont(c, bold)
            item.setForeground(c, QColor("#55607a"))
            item.setBackground(c, QColor("#f3f6fb"))
            if c in (0, 1, 6, 10):
                item.setTextAlignment(c, Qt.AlignCenter)
            elif c in (7, 8, 9):
                item.setTextAlignment(c, Qt.AlignRight | Qt.AlignVCenter)
        item.setToolTip(
            0,
            f"第 {group} 次 · 共 {len(entries)} 条（{start} ~ {end}）\n"
            f"操作：{'、'.join(actions)}\n"
            "单击选中整次一起撤销，双击展开/收起",
        )
        return item

    def _entry_item(self, entry: dict) -> QTreeWidgetItem:
        old_text, new_text, delta = self._qty_texts(entry)
        values = [
            "",
            entry["ts"],
            entry["action"],
            display_pn(entry["pn"]),
            entry["name"],
            entry["box"],
            entry["label"],
            old_text,
            new_text,
            delta,
            "已撤销" if entry["undone"] else "",
        ]
        tooltip = (
            f"{entry['ts']} · {entry['action']}\n"
            f"{display_pn(entry['pn'])}  {entry['name']}\n"
            f"{entry['box']} · 格位 {entry['label']}\n"
            f"数量 {old_text} → {new_text}"
        )
        if entry["old_pn"] and entry["old_pn"] != entry["pn"]:
            tooltip += f"\n原料号 {display_pn(entry['old_pn'])}"
        item = QTreeWidgetItem(values)
        item.setData(0, Qt.UserRole, entry)
        for c in range(len(HEADERS)):
            item.setToolTip(c, tooltip)
            if c in (1, 6, 10):
                item.setTextAlignment(c, Qt.AlignCenter)
            elif c in (7, 8, 9):
                item.setTextAlignment(c, Qt.AlignRight | Qt.AlignVCenter)
        if entry["undone"]:
            muted = QColor("#8b95a7")
            for c in range(len(HEADERS)):
                item.setForeground(c, muted)
        elif delta and delta != "±0":
            item.setForeground(
                9, QColor("#2e7d32" if delta.startswith("+") else "#c62828")
            )
        return item

    def _selected_entries(self) -> list[dict]:
        entries: list[dict] = []
        seen: set[int] = set()
        for item in self.tree.selectedItems():
            if item.parent() is None:
                picked = item.data(0, Qt.UserRole) or []
            else:
                picked = [item.data(0, Qt.UserRole)]
            for e in picked:
                if e and id(e) not in seen:
                    seen.add(id(e))
                    entries.append(e)
        return entries

    def _on_selection(self) -> None:
        enabled = any(not e["undone"] for e in self._selected_entries())
        self.undo_btn.setEnabled(enabled)

    def _undo_selected(self) -> None:
        entries = [e for e in self._selected_entries() if not e["undone"]]
        if not entries:
            QMessageBox.information(
                self, "没有选中", "先选中要撤销的变动（选中整行就是整次，Ctrl/Shift 可以多选）。"
            )
            return
        batches = list(dict.fromkeys(e["batch"] for e in entries))
        count = sum(
            1 for e in self._rows if e["batch"] in batches and not e["undone"]
        )
        if len(batches) == 1:
            text = (
                f"撤销「{entries[0]['action']}」（{entries[0]['ts']}）这批变动？\n"
                f"会把 {count} 个格位改回变动前的状态：新增的删掉，删掉的恢复。"
            )
        else:
            text = (
                f"撤销选中的 {len(batches)} 次操作（{count} 条变动）？\n"
                f"会把 {count} 个格位改回变动前的状态：新增的删掉，删掉的恢复。"
            )
        answer = QMessageBox.question(self, "撤销变动", text)
        if answer != QMessageBox.Yes:
            return
        restored, skipped = self.store.undo_stock_batches(batches)
        self.refresh()
        if restored:
            self.status.setText(
                f"已恢复 {restored} 个格位"
                + (f"，{skipped} 条因格位之后又被改过而跳过" if skipped else "")
            )
            self.dataChanged.emit()
        else:
            self.status.setText(
                "没有可恢复的格位："
                + ("格位之后又被改过。" if skipped else "这些变动已经撤销过了。")
            )

    def _locate(self, index) -> None:
        item = self.tree.itemFromIndex(index)
        if item is None:
            return
        if item.parent() is None:
            item.setExpanded(not item.isExpanded())
            return
        entry = item.data(0, Qt.UserRole)
        box_id = int(entry["box_id"])
        if self.store.box(box_id) is None:
            self.status.setText("这个盒子已经删除，无法定位。")
            return
        self.locateRequested.emit(box_id, int(entry["row"]), int(entry["col"]))
