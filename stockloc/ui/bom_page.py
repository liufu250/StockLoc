"""备料页面：导入 BOM、展开、齐套与采购清单。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLayout,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .. import assembly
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
from ..purchase import build_purchase_lines, codes_path, load_codes
from . import theme
from .panels import Segmented, Toolbar, WrappedLabel, hairline, page_row
from .purchase_dialog import PurchaseDialog

C_BAD = QColor(theme.DANGER)
C_OK = QColor(theme.OK)
C_WARN = QColor(theme.WARN)
C_MUTED = QColor(theme.TEXT_FAINT)
C_PENDING = QColor(theme.ACCENT)


class BomPage(QWidget):
    locateRequested = Signal(int, int, int)
    pendingChanged = Signal()
    # 把缺口加进「待购买」后通知主窗口切过去（不切也行，只提示条数）
    buyChanged = Signal()
    # 同一次「加入待购买」：带上是哪块板（0 = 不知道）和这次加了多少条，
    # 首页拿它给那块板的「待购买」那一步自动打勾。
    buyAdded = Signal(int, object)
    buyRequested = Signal()
    # 首页模式下改了「要焊几块」：装配记录变了，首页要重算
    assemblyChanged = Signal()

    def __init__(
        self,
        store: Store,
        parent: QWidget | None = None,
        buy_store=None,
    ):
        super().__init__(parent)
        self.store = store
        self.buy_store = buy_store
        self.analysis: Analysis | None = None
        self._matched: list[NeedRow] = []
        self._buy: list[NeedRow] = []
        self._pending: set[str] = set()
        self._filling = False
        self._updating_item = False
        # 「根件料号」框这一下点击要不要开板子库（详见 eventFilter）
        self._root_armed = True
        # 备料有两种入口：跟着首页的板子备（选板 → 改数量 → 分析），
        # 或者自己导入一份 BOM 备。默认看首页那几块板。
        self._mode = "home"
        self._board_rows: list[int] = []
        # 首页模式下改数量要写回这块板的装配记录（首页「要焊几块」跟着变），
        # 程序设置数量时用这个闸挡住，别把刚读出来的值又写回去。
        self._qty_syncing = False
        # 板子表点击是排队的（见 _on_board_activated），这里记住在等哪一块
        self._board_pending = 0

        # ---- 左：参数 ----
        left_box = QFrame()
        title = QLabel("备料")
        title.setObjectName("section")

        # 两种备料入口：跟着首页的板子备 / 自己导入一份 BOM 备
        self.mode = Segmented(["跟着首页", "导入 BOM"])
        self.mode.setToolTip(
            "「跟着首页」：首页摆了哪几块板这里就列哪几块，选一块、填要焊几块就能分析；"
            "「导入 BOM」：自己导入/粘贴一份 BOM 来分析"
        )
        self.mode.changed.connect(self._switch_mode)

        # 首页模式的板子列表（板名 + 用几块 + 有没有 BOM）
        self.board_list = QListWidget()
        self.board_list.setObjectName("boardFilter")
        self.board_list.setToolTip(
            "选一块板：右边立刻按它的 BOM 分析；改下面的数量会写回这块板"
        )
        self.board_list.setMinimumHeight(120)
        self.board_list.itemClicked.connect(self._on_board_activated)
        self.board_list.itemActivated.connect(self._on_board_activated)
        self.board_hint = WrappedLabel("")
        self.board_hint.setObjectName("hint")
        self.board_hint.hide()

        self.root = QComboBox()
        self.root.setEditable(True)
        self.root.setInsertPolicy(QComboBox.NoInsert)
        self.root.lineEdit().setPlaceholderText("根件料号，例如 PCB-CTRL-V1")
        self.root.lineEdit().returnPressed.connect(self.run)
        self.root.currentTextChanged.connect(self._sync_qty_enabled)
        # 点「根件料号」先开板子库挑板子（要手打就直接点第二次 / Tab 进来）
        root_tip = "点一下打开板子库挑一份板子；想手打料号就再点一下或按 Tab 进来"
        self.root.setToolTip(root_tip)
        self.root.lineEdit().setToolTip(root_tip)
        self.root.installEventFilter(self)
        self.root.lineEdit().installEventFilter(self)

        self.qty = QDoubleSpinBox()
        self.qty.setDecimals(0)
        self.qty.setRange(1, 999_999)
        self.qty.setValue(1)
        self.qty.setAlignment(Qt.AlignRight)
        self.qty.valueChanged.connect(self._on_qty_changed)

        self.run_btn = QPushButton("运行分析")
        self.run_btn.setObjectName("accent")
        self.run_btn.clicked.connect(self.run)

        self.qty_label = QLabel("要焊几块")
        qty_row = QHBoxLayout()
        qty_row.addWidget(self.qty_label)
        qty_row.addWidget(self.qty, 1)

        self.bom_info = QLabel("BOM 库为空")
        self.bom_info.setObjectName("hint")
        self.bom_info.setWordWrap(True)

        self.import_btn = QPushButton("导入 BOM…")
        self.import_btn.clicked.connect(self.import_bom)
        self.clear_btn = QPushButton("清空 BOM")
        self.clear_btn.clicked.connect(self.clear_bom)

        self.match_btn = QPushButton("库存匹配…")
        self.match_btn.setToolTip(
            "不重新导入，直接把当前 BOM 的每一行对到库存里的料；"
            "本地没把握或没库存的行会让 AI 从库存清单里挑，确认后替换 BOM 料号"
        )
        self.match_btn.clicked.connect(self.match_inventory)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        actions.addWidget(self.import_btn)
        actions.addWidget(self.match_btn)
        actions.addWidget(self.clear_btn)

        self.library_btn = QPushButton("板子库…")
        self.library_btn.setToolTip(
            "所有存过的板子（备料导入的 + 焊接辅助读到的），点一张卡片就载入分析"
        )
        self.library_btn.clicked.connect(self.open_library)

        # 当前这份 BOM 是档案里的哪一份（0 = 还没存过）
        self._board_id = 0
        self.board_label = QLabel("")
        self.board_label.setObjectName("hint")
        self.board_label.setWordWrap(True)

        tip = WrappedLabel(
            "多层 BOM：父件 → 子件 → 用量；电阻/电容按「值-封装」匹配库存。"
            "有库存的在上，缺料在下面列表；采购行可勾「待入库」。"
        )
        tip.setObjectName("hint")

        left = QVBoxLayout(left_box)
        left.setContentsMargins(theme.PAD, theme.PAD - 4, theme.PAD, theme.PAD - 4)
        left.setSpacing(8)
        left.addWidget(title)
        left.addWidget(self.mode)
        # 首页模式：一块板一张条目，点一下就用它分析
        left.addWidget(self.board_list)
        left.addWidget(self.board_hint)
        left.addWidget(self.root)
        left.addLayout(qty_row)
        data_row = QHBoxLayout()
        data_row.setSpacing(8)
        data_row.addWidget(QLabel("BOM 数据"))
        data_row.addStretch(1)
        data_row.addWidget(self.library_btn)

        left.addWidget(self.run_btn)
        left.addSpacing(6)
        left.addWidget(hairline())
        left.addLayout(data_row)
        left.addWidget(self.board_label)
        left.addWidget(self.bom_info)
        left.addLayout(actions)
        left.addWidget(tip)
        left.addStretch(1)
        left_box.setObjectName("card")
        # 卡片按内容定高，窗口矮的时候让右边表格先让地方；
        # 布局按最小尺寸算（SetMinimumSize），提示文字就不会被压扁切成半行。
        left.setSizeConstraint(QLayout.SetMinimumSize)
        left_box.setFixedWidth(320)
        left_box.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Minimum)
        self._left_box = left_box

        self.panel_toggle = QPushButton("‹ 收起参数")
        self.panel_toggle.setObjectName("ghost")
        self.panel_toggle.setCheckable(True)
        self.panel_toggle.setChecked(True)
        self.panel_toggle.setToolTip(
            "收起左边的分析参数，两个清单就占满整页；再点一下恢复"
        )
        self.panel_toggle.toggled.connect(self._toggle_params)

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

        self.buy_btn = QPushButton("加入待购买")
        self.buy_btn.setToolTip(
            "把本次分析的缺口（含没有位置/库存为 0 的料）加进「待购买」页，"
            "到那里查立创价和淘宝价、下单；到货后从待购买加入待入库"
        )
        self.buy_btn.setEnabled(False)
        self.buy_btn.clicked.connect(self.add_to_buy_list)

        head_card = Toolbar(margins=(10, 8, 10, 8))
        head_card.add(self.panel_toggle)
        # 两个清单二选一：一张表占满右边，比上下各挤一半看得清楚。
        self.lists = Segmented(["已匹配", "需要采购"])
        self.lists.setToolTip("已匹配＝库里有位置/库存；需要采购＝没匹配到或库存为 0")
        self.lists.changed.connect(self._switch_list)
        # 教程按名字取控件：两个标签单独挂出来，点一下就切过去
        self.matched_tab = self.lists.buttons[0]
        self.buy_tab = self.lists.buttons[1]
        head_card.add(self.lists)
        head_card.add(self.summary, 1)
        head_card.add(self.buy_btn)
        head_card.add(self.purchase_btn)
        head_card.add(self.export_btn)
        head = head_card

        self.matched_tree = self._tree(with_pending=False)
        self.buy_tree = self._tree(with_pending=True)
        self.matched_tree.itemDoubleClicked.connect(self._tree_double_click)
        self.buy_tree.itemDoubleClicked.connect(self._tree_double_click)
        self.buy_tree.itemChanged.connect(self._buy_item_changed)

        matched_box = self._section(
            "双击整行改类型/从库存换料；右键可跳库位、复制；双击组名展开/收起",
            self.matched_tree,
        )
        buy_box = self._section(
            "双击整行改类型/换料；打勾标记待入库；右键可跳库位、复制；"
            "双击组名展开/收起；右上「采购单…」按缺口生成完整采购单",
            self.buy_tree,
        )

        self.lists_stack = QStackedWidget()
        self.lists_stack.addWidget(matched_box)
        self.lists_stack.addWidget(buy_box)

        right = QVBoxLayout()
        right.setSpacing(10)
        right.addWidget(head)
        right.addWidget(self.warn)
        right.addWidget(self.lists_stack, 1)
        right_box = QWidget()
        right_box.setLayout(right)

        # 参数卡在左、清单在右：这里必须用横排（page_layout 是竖排，
        # 参数卡会独占整行，表格被挤到下面只剩半屏）。
        layout = page_row(self)
        layout.setSpacing(theme.GAP)
        # 参数卡按内容定高、靠上；别让它被横排拉成整页高的空白白条
        layout.addWidget(left_box, 0, Qt.AlignTop)
        layout.addWidget(right_box, 1)

        # 开局就是「跟着首页」模式：先把首页那几块板列出来，导入按钮先收起来。
        # 这里**不自动载入**：载入会覆盖 BOM 库，得等用户点一块板（或从首页跳进来）。
        self._apply_mode_visibility()
        self.refresh()

    def _apply_mode_visibility(self) -> None:
        """按当前模式显示/隐藏两套控件（不触发载入，开局和切模式都安全）。"""
        home = self._mode == "home"
        self.board_list.setVisible(home)
        self.board_hint.setVisible(home and bool(self.board_hint.text()))
        # 「板子库…」在首页模式下和板子表重复，收起来；根件料号框留着（显示当前父件）
        self.library_btn.setVisible(not home)
        self.import_btn.setVisible(not home)
        self.clear_btn.setVisible(not home)
        self.match_btn.setVisible(not home)
        self.qty_label.setText("要焊几块" if home else "投入数量")

    # ---------------- 组件 ----------------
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
        widths = {0: 190, 2: 70, 3: 70, 4: 70, 5: 88, 6: 190, 7: 170}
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
        tree.setContextMenuPolicy(Qt.CustomContextMenu)
        tree.customContextMenuRequested.connect(
            lambda pos, widget=tree: self._tree_menu(widget, pos)
        )
        copy = QShortcut(QKeySequence.Copy, tree)
        copy.activated.connect(lambda widget=tree: self._copy_cell(widget))
        return tree

    def _tree_menu(self, tree: QTreeWidget, pos) -> None:
        item = tree.itemAt(pos)
        if item is None:
            return
        row = item.data(0, Qt.UserRole)
        menu = QMenu(tree)
        if isinstance(row, NeedRow):
            menu.addAction("定位到库位", lambda: self._locate_row(row))
            menu.addSeparator()
            menu.addAction("改名称/类型…", lambda: self._edit_row(row))
            menu.addAction("从库存选替代…", lambda: self._edit_row(row, replace=True))
            menu.addSeparator()
            menu.addAction("复制料号", lambda: self._copy_text(display_pn(row.pn)))
            menu.addAction("复制名称", lambda: self._copy_text(row.name))
            menu.addAction(
                "复制整行（Tab 分隔）", lambda: self._copy_text(self._row_tsv(row))
            )
        else:
            menu.addAction(
                "收起整组" if item.isExpanded() else "展开整组",
                lambda: item.setExpanded(not item.isExpanded()),
            )
            menu.addAction("复制", lambda: self._copy_text(item.text(0)))
        menu.exec(tree.viewport().mapToGlobal(pos))

    def _copy_text(self, text: str) -> None:
        QApplication.clipboard().setText(text or "")

    def _copy_cell(self, tree: QTreeWidget) -> None:
        item = tree.currentItem()
        if item is None:
            return
        if tree.currentColumn() > 0 and item.text(tree.currentColumn()):
            self._copy_text(item.text(tree.currentColumn()))
            return
        row = item.data(0, Qt.UserRole)
        if isinstance(row, NeedRow):
            self._copy_text(self._row_tsv(row))
        else:
            self._copy_text(item.text(0))

    @staticmethod
    def _row_tsv(row: NeedRow) -> str:
        stock = fmt_qty(row.stock) if row.counted else "未盘点"
        return "\t".join(
            [
                display_pn(row.pn),
                row.name,
                f"{fmt_qty(row.need)}{row.unit}",
                stock,
                row.status,
                row.locations,
            ]
        )

    def _edit_row(self, row: NeedRow, replace: bool = False) -> None:
        from .bom_row_dialog import BomRowDialog

        dlg = BomRowDialog(self.store, row, self, replace_first=replace)
        if dlg.exec() != QDialog.Accepted:
            return
        name = (dlg.name or "").strip()
        target = row.part_pn or row.pn
        changed = False
        if name and name != (row.name or ""):
            self.store.set_part_name(target, name)
            changed = True
        new_child = (dlg.replacement or "").strip()
        if new_child and new_child != row.pn:
            try:
                self.store.replace_bom_child(row.pn, new_child)
            except Exception as exc:  # noqa: BLE001
                QMessageBox.warning(self, "替换失败", str(exc))
                return
            changed = True
        if not changed:
            return
        self.refresh()
        if self.root.currentText().strip():
            self.run()

    @staticmethod
    def _section(hint: str, widget: QWidget) -> QWidget:
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        row = QHBoxLayout()
        note = QLabel(hint)
        note.setObjectName("hint")
        row.addWidget(note)
        row.addStretch(1)
        layout.addLayout(row)
        layout.addWidget(widget, 1)
        return box

    def _switch_list(self, index: int) -> None:
        if hasattr(self, "lists_stack") and self.lists_stack is not None:
            self.lists_stack.setCurrentIndex(max(0, min(index, 1)))

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 —— Qt 命名
        """「根件料号」框：点一下先开板子库，取消后就在这里手打料号。

        ``_root_armed`` 是「这一下点击要不要开库」的闸：
        - 焦点从别处点进来时重新开闸（FocusIn 落在 QComboBox 上，不是 lineEdit）；
        - 开过一次就关闸：焦点还在框里时再点文字区只是普通编辑，不会连着弹窗；
        - 弹窗关掉后焦点被还回来（不是鼠标点进来的），不重新开闸，接着就能打字。
        焦点在框里时，点最右边那截（原下拉箭头的区域）仍然可以再开库——那里本来
        也就只是个空箭头；点文字区才是编辑。这样「想换板子」随时有入口。
        为什么要等 MouseButtonRelease：按下就 exec() 的话，连着的松手事件会落到
        刚弹出的弹窗上（弹窗正中恰好压在鼠标处），有概率顺手点中一张卡片。
        """
        if obj is self.root.lineEdit():
            etype = event.type()
            if etype == QEvent.Type.MouseButtonRelease:
                line = self.root.lineEdit()
                in_arrow = event.position().x() >= line.width() - 24
                if self._root_armed or (line.hasFocus() and in_arrow):
                    self._root_armed = False
                    # 排队到事件循环下一轮：这次点击彻底走完再 exec()，焦点也稳了
                    QTimer.singleShot(0, self.open_library)
        elif obj is self.root:
            etype = event.type()
            if etype == QEvent.Type.FocusIn:
                # 焦点是落在整个 QComboBox 上的：点文字区也只到这里
                if event.reason() == Qt.FocusReason.MouseFocusReason:
                    self._root_armed = True
            elif etype == QEvent.Type.MouseButtonPress:
                # 原生箭头区按下会弹「只有根件名」的小下拉列表，先吃掉这次按下，
                # 松手时再统一换成板子库（下面 Release 分支）
                return True
            elif etype == QEvent.Type.MouseButtonRelease:
                self._root_armed = False
                QTimer.singleShot(0, self.open_library)
                return True
        return super().eventFilter(obj, event)

    def _toggle_params(self, open_: bool) -> None:
        self._left_box.setVisible(open_)
        self.panel_toggle.setText("‹ 收起参数" if open_ else "› 显示参数")

    def _sync_qty_enabled(self) -> None:
        self.qty.setEnabled(bool(self.store.bom_count()))

    # ---------------- 两种备料入口 ----------------
    def _switch_mode(self, index: int) -> None:
        """0 = 跟着首页的板子备；1 = 自己导入一份 BOM 备。

        切回「跟着首页」**不自动载入**：载入会覆盖 BOM 库，那得是用户点了某块板
        才算数；这里只把板子表摆出来，选中项仍是当前这份 BOM 对应的板。
        """
        self._mode = "import" if index else "home"
        self._apply_mode_visibility()
        self.refresh()

    def _home_boards(self) -> list:
        """首页上摆着的板（``None`` = 还没挑过，全都算）；读不到就全都不算。"""
        from .home_page import home_board_ids

        shown = home_board_ids()
        boards = self.store.bom_boards()
        if shown is None:
            return boards
        by_id = {board.id: board for board in boards}
        return [by_id[i] for i in shown if i in by_id]

    def _sync_boards(self) -> None:
        """重画「跟着首页」那张板子表：板名、要焊几块、有没有父件/子件 BOM。"""
        boards = self._home_boards()
        self._board_rows = [board.id for board in boards]
        current = self._selected_board_id()
        self.board_list.blockSignals(True)
        self.board_list.clear()
        for board in boards:
            qty = assembly.board_qty(self.store.bom_board_assembly(board.id))
            rows = len(self.store.bom_board_rows(board.id))
            if rows:
                label = f"{board.name}　×{qty}　{rows} 行"
            else:
                label = f"{board.name}　×{qty}　只有焊接位号"
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, board.id)
            if not rows:
                item.setForeground(C_MUTED)
                item.setToolTip("这块板只存了焊接位号，没有父件/子件用料，没法在备料页分析")
            self.board_list.addItem(item)
            if board.id == current:
                # 选中必须在 addItem 之后：还没进列表的 item 选不上
                item.setSelected(True)
                self.board_list.setCurrentItem(item)
        self.board_list.blockSignals(False)

    def _selected_board_id(self) -> int:
        """板子表里选中的那块（没选中就退回当前正在分析的板，且它得还在表里）。"""
        for row in range(self.board_list.count()):
            item = self.board_list.item(row)
            if item is not None and item.isSelected():
                return int(item.data(Qt.UserRole) or 0)
        current = int(self._board_id or 0)
        return current if current in self._board_rows else 0

    def _on_board_activated(self, item: QListWidgetItem) -> None:
        """点板子表里的一块：排队载入。

        必须延到下轮事件循环：载入里会 ``_sync_boards()`` 重建这张表，
        正在被处理的 ``item`` 当场就被销毁（PySide 里再碰它直接 RuntimeError）。
        """
        board_id = int(item.data(Qt.UserRole) or 0)
        if not board_id or board_id == self._board_pending:
            return
        self._board_pending = board_id
        QTimer.singleShot(0, lambda: self._activate_board(board_id))

    def _activate_board(self, board_id: int) -> None:
        self._board_pending = 0
        if board_id == self._board_id and self.analysis is not None:
            return  # 双击时 itemClicked + itemActivated 会各来一次，第二次就别重载了
        self._load_home_board(board_id, run=True)

    def _load_home_board(self, board_id: int, *, run: bool = True) -> bool:
        """首页模式下选了一块板：载入它的 BOM、数量取「要焊几块」，然后分析。

        和「板子库…」不同，这里不弹「要不要替换当前 BOM」：用户是在左边的板子表
        里点的，切板就是这个意思。只有一块板、或刚切到这一页时也会自动走这里。
        """
        board = self.store.bom_board(int(board_id))
        if board is None:
            return False
        if not self.store.bom_board_rows(int(board_id)):
            self.board_hint.setText(
                f"「{board.name}」只有焊接位号，没有父件/子件用料，不能在备料页分析；"
                "去焊接页看它要焊什么"
            )
            self.board_hint.show()
            return False
        self.board_hint.hide()
        try:
            written = self.store.load_bom_board(int(board_id))
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "载入失败", str(exc))
            return False
        if not written:
            return False
        self._board_id = int(board_id)
        count = assembly.board_qty(self.store.bom_board_assembly(board.id))
        self._qty_syncing = True
        try:
            self.qty.setValue(max(1, int(count or 1)))
        finally:
            self._qty_syncing = False
        self.refresh()
        root = (board.root or board.name or "").strip()
        if root:
            self.root.setCurrentText(root)
        self._sync_board_label()
        self._sync_boards()
        if run:
            self.run()
        return True

    def _on_qty_changed(self, value: float) -> None:
        """首页模式下改「要焊几块」：写回这块板的装配记录，首页跟着变。"""
        if self._qty_syncing or self._mode != "home":
            return
        board_id = int(self._board_id or 0)
        if not board_id:
            return
        record = self.store.bom_board_assembly(board_id)
        self.store.set_bom_board_assembly(
            board_id, assembly.set_qty(record, int(value or 1))
        )
        self._sync_boards()
        self.assemblyChanged.emit()
        if self.analysis is not None:
            self.run()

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
        if self._mode == "home":
            self._sync_boards()

        count = self.store.bom_count()
        if count:
            self.bom_info.setText(f"{count} 行 · {len(parents)} 个父件")
        else:
            self.bom_info.setText("BOM 库为空，先导入或粘贴")
        self.clear_btn.setEnabled(bool(count))
        self.match_btn.setEnabled(bool(count))
        self.run_btn.setEnabled(bool(count))
        self.qty.setEnabled(bool(count))
        self.buy_btn.setEnabled(bool(count) and self.buy_store is not None)
        self._sync_board_label()
        self.refresh_pending()

    def import_bom(self) -> None:
        dlg = BomImportDialog(
            self.root.currentText().strip(), self, store=self.store
        )
        if dlg.exec() != BomImportDialog.Accepted:
            return
        try:
            added = self.store.add_bom_rows(dlg.rows, replace=not dlg.append_mode)
            dlg.apply_metadata(self.store)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "导入失败", str(exc))
            return
        # 每次导入都留一份档案：名字可以重复，靠时间区分
        board_id = self._archive_board(
            name=dlg.board_name,
            source=Path(dlg.source_name).name if dlg.source_name else "粘贴导入",
            root=dlg.parent_edit.text().strip(),
        )
        self.refresh()
        parents = self.store.bom_parents()
        if parents and not self.root.currentText().strip():
            self.root.setCurrentText(parents[0])
        board = self.store.bom_board(board_id) if board_id else None
        saved = f"\n已存进板子库：「{board.name}」{board.created_at}" if board else ""
        matched = (
            f"\n{int(dlg.matched_count)} 行已按库存料号匹配导入。"
            if getattr(dlg, "matched_count", 0)
            else ""
        )
        QMessageBox.information(
            self,
            "导入完成",
            f"已写入 {added} 行 BOM。{matched}{saved}\n现在点「运行分析」。",
        )

    # ---------------- 库存匹配 ----------------
    def match_inventory(self) -> None:
        """把当前 BOM 的每一行重新对到库存；确认后直接替换 BOM 料号。"""
        children = self.store.bom_children()
        if not children:
            QMessageBox.information(self, "没有 BOM", "BOM 库为空，先导入或粘贴。")
            return
        lines = [
            f"{parent}\t{child}\t{fmt_qty(qty)}"
            for parent, rows in children.items()
            for child, qty in rows
        ]
        dlg = BomImportDialog(
            self.root.currentText().strip(), self, store=self.store
        )
        dlg.setWindowTitle("BOM 库存匹配")
        dlg.text.setPlainText("\n".join(lines))
        dlg._preview()
        dlg._start_match(dlg.rows, dlg.meta, use_ai=True)
        if dlg.exec() != BomImportDialog.Accepted:
            return
        try:
            added = self.store.add_bom_rows(dlg.rows, replace=True)
            dlg.apply_metadata(self.store)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "更新失败", str(exc))
            return
        self._board_id = 0
        self.refresh()
        if self.root.currentText().strip():
            self.run()
        matched = int(getattr(dlg, "matched_count", 0))
        text = f"已更新 {added} 行 BOM。"
        if matched:
            text += f"\n其中 {matched} 行已按库存料号替换。"
        QMessageBox.information(self, "库存匹配完成", text)

    # ---------------- 板子库 ----------------
    def _archive_board(self, name: str, source: str = "", root: str = "") -> int:
        """把当前 BOM 表整份存进档案库，返回档案 id（失败返回 0）。"""
        rows = [
            (parent, child, qty)
            for parent, children in self.store.bom_children().items()
            for child, qty in children
        ]
        if not rows:
            return 0
        try:
            board_id = self.store.add_bom_board(
                name, rows, root=root or self.root.currentText().strip(), source=source
            )
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "存档案失败", str(exc))
            return 0
        self._board_id = board_id
        self._sync_board_label()
        return board_id

    def _sync_board_label(self) -> None:
        board = self.store.bom_board(self._board_id) if self._board_id else None
        if board is None:
            self.board_label.setText("还没存档案（导入时会自动存一份）")
            return
        self.board_label.setText(f"当前：{board.name} · {board.created_at}")

    def open_library(self) -> None:
        from .bom_library import BomLibraryDialog

        dlg = BomLibraryDialog(
            self.store,
            current_id=self._board_id,
            parent=self,
            save_current=self._save_current_board,
        )
        dlg.changed.connect(self._sync_board_label)
        if dlg.exec() != BomLibraryDialog.Accepted or not dlg.chosen:
            return
        if not self._load_board(dlg.chosen):
            return
        if self.root.currentText().strip():
            self.run()
        else:
            QMessageBox.information(
                self, "已载入", "BOM 已换成这份档案；在「根件料号」里选一下要分析的板块。"
            )

    def _save_current_board(self, parent: QWidget) -> int:
        name, ok = QInputDialog.getText(
            parent,
            "存进板子库",
            "给这份 BOM 起个名字（可以重名，会记导入时间）：",
            text=self.root.currentText().strip() or "未命名 BOM",
        )
        if not ok or not name.strip():
            return 0
        return self._archive_board(name, source="手动存档")

    def _load_board(self, board_id: int) -> bool:
        board = self.store.bom_board(board_id)
        if board is None:
            return False
        if self.store.bom_count():
            answer = QMessageBox.question(
                self,
                "载入板子",
                f"用「{board.name}」（{board.created_at}）替换当前 BOM？\n"
                "当前 BOM 表会被这份档案覆盖；档案本身不动。",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return False
        written = self.store.load_bom_board(board_id)
        if not written:
            QMessageBox.warning(
                self, "载入失败", "这份档案里没有能分析的父件/子件行（可能只存了焊接位号）。"
            )
            return False
        self._board_id = board_id
        self.refresh()
        if board.root:
            self.root.setCurrentText(board.root)
        self._sync_board_label()
        return True

    # ---------------- 首页跳过来：自动导入 ----------------
    @property
    def board_id(self) -> int:
        """现在这份 BOM 是档案里的哪一份（0 = 没对应档案）。"""
        return int(self._board_id or 0)

    def load_for_home(self, board_id: int, qty: int = 1) -> bool:
        """首页「备料」那一步跳过来：切到「跟着首页」并载入这块板、跑一次分析。

        和「板子库…」载入的区别只有一点：**不弹「要不要替换当前 BOM」**——
        这是用户在首页明确点的这一步，问一句反而多一次点击。
        没有 BOM 行的档案（只存了焊接位号的）不载入，返回 False 让调用方提示。
        """
        board = self.store.bom_board(int(board_id))
        if board is None:
            return False
        if not self.store.bom_board_rows(int(board_id)):
            return False
        # 从首页跳过来时左边那栏也该停在「跟着首页」，并选中这块板
        if self._mode != "home":
            self.mode.set_index(0)
            self._mode = "home"
            self._apply_mode_visibility()
        record = self.store.bom_board_assembly(board.id)
        count = assembly.board_qty(record)
        target = max(1, int(qty or 1))
        if target != count:
            # 首页那边给的数量和档案里记的不一样（例如别处改过）：以调用的为准写回去
            self.store.set_bom_board_assembly(board.id, assembly.set_qty(record, target))
            self.assemblyChanged.emit()
        return self._load_home_board(int(board_id), run=True)

    def clear_bom(self) -> None:
        if not self.store.bom_count():
            return
        answer = QMessageBox.question(self, "清空 BOM", "删除 BOM 库中的全部行？")
        if answer != QMessageBox.Yes:
            return
        self.store.clear_bom()
        self.analysis = None
        self._board_id = 0
        self._matched.clear()
        self._buy.clear()
        self.matched_tree.clear()
        self.buy_tree.clear()
        self.summary.setText("导入 BOM 后运行分析")
        self.warn.hide()
        self.export_btn.setEnabled(False)
        self.purchase_btn.setEnabled(False)
        self._sync_list_tabs()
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
        self.buy_btn.setEnabled(self.buy_store is not None)

    def add_to_buy_list(self) -> None:
        """把这次分析的缺口加进「待购买」清单（同料号合并，不覆盖已有价格）。"""
        if self.buy_store is None:
            QMessageBox.information(
                self, "没有待购买清单", "这一版程序没有配置待购买清单文件。"
            )
            return
        analysis = self.analysis
        if analysis is None:
            self.run()
            analysis = self.analysis
            if analysis is None:
                return
        codes = load_codes(codes_path(self.store.path))
        lines = build_purchase_lines(
            analysis,
            self.store.part_map(),
            self.store.locations_map(),
            codes,
        )
        if not lines:
            QMessageBox.information(
                self,
                "没有缺料",
                f"{analysis.root} × {fmt_qty(analysis.qty)} 这次分析没有缺口，"
                "不需要加入待购买。",
            )
            return
        source = f"BOM · {analysis.root}"
        # 采购数/编号在待购买页还要改，这里只带「缺口」和已有档案信息。
        # 带上板子 id：待购买页左边按板子分组，就是这个用它归类的。
        added, updated = self.buy_store.add_lines(
            lines, source, board=int(self._board_id or 0)
        )
        total_qty = sum(int(line.buy_qty or 0) for line in lines)
        # 首页的「待购买」那一步跟着自动打勾：带了哪块板一起发出去
        self.buyChanged.emit()
        self.buyAdded.emit(
            int(self._board_id or 0),
            {"added": added, "updated": updated, "total": total_qty},
        )
        QMessageBox.information(
            self,
            "已加入待购买",
            f"新增 {added} 项、更新 {updated} 项，共 {len(lines)} 项 / {total_qty} 个。\n"
            "到「待购买」页查立创价和淘宝价；到货后从那里加入待入库。",
        )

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
        self._sync_list_tabs()
        warnings = list(analysis.warnings)
        debt = self._negative_warning()
        if debt:
            warnings.append(debt)
        if warnings:
            self.warn.setText("　".join(f"⚠ {w}" for w in warnings))
            self.warn.show()
        else:
            self.warn.hide()

    def _sync_list_tabs(self) -> None:
        """两个切换按钮上带条数；全缺料时自动切到「需要采购」，省得点一下才发现。"""
        self.lists.set_text(0, f"已匹配 {len(self._matched)}")
        self.lists.set_text(1, f"需要采购 {len(self._buy)}")
        if not self._matched and self._buy:
            self.lists.set_index(1)
        self._switch_list(self.lists.index())

    def _negative_warning(self) -> str:
        """负库存提示：缺口是「需求 − 库存」算出来的，库存是负数时数字会明显偏大。"""
        rows = [
            row
            for row in [*self._matched, *self._buy]
            if row.counted and row.stock < 0
        ]
        if not rows:
            return ""
        rows.sort(key=lambda row: row.stock)
        head = "、".join(
            f"{display_pn(row.pn)} {fmt_qty(row.stock)}" for row in rows[:4]
        )
        more = f" 等 {len(rows)} 个料" if len(rows) > 4 else ""
        return (
            f"{len(rows)} 个料是负库存（焊接/出库扣得比库存多）：{head}{more}；"
            "缺口按「需求 − 库存」算，所以看着偏大，先对一下账"
        )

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
        negative = row.counted and row.stock < 0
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
        if negative:
            # 负库存不是「算错了」：焊接/出库扣得比库里多，缺口因此变大，标红提醒先对账
            item.setForeground(3, C_BAD)
            item.setFont(3, bold)
        elif not row.counted:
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
        if negative:
            tip += f"\n库存是负数：库里记着欠 {-row.stock:g}{row.unit}，缺口 = 需求 − 库存"
        if row.meta_text:
            tip += f"\n属性：{row.meta_text}"
        if row.part_pn and row.part_pn != row.pn:
            # 同值不同写法（10µF-0402 ↔ 库存 10uF）时，告诉用户落在哪个料号上
            tip += f"\n库存料号：{row.part_pn}"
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
        if not isinstance(row, NeedRow):
            item.setExpanded(not item.isExpanded())
            return
        # 双击整行都进编辑窗（改类型/换料）；跳库位挪到右键，免得手一抖就跳走
        self._edit_row(row)

    def _buy_item_changed(self, item: QTreeWidgetItem, column: int) -> None:
        if self._filling or self._updating_item or column != 8:
            return
        row = item.data(0, Qt.UserRole)
        if not isinstance(row, NeedRow):
            return
        pending = item.checkState(8) == Qt.Checked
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
