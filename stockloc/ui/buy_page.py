"""待购买页：BOM 缺料比价、下单、到货进待入库。

数据在 ``stockloc/buylist.py``（``data/buy_list.json``），价格规则在
``stockloc/lcsc_cny.py``（阶梯价、起订量、小计），读立创商城价的浏览器采集在
``stockloc/ui/lcsc_fetch.py``。这一页负责：

* 列出待购买清单（状态 / 需求库存缺口 / 采购数 / 立创编号与阶梯价 / 淘宝价）；
* 查立创编号（公开选料接口，按值+封装、型号主体对到同值同封装的料）；
* 读立创商城人民币阶梯价和起订量（内嵌浏览器打开 szlcsc 商品页，1~2 秒一颗）；
* 淘宝询价（内嵌搜索页读价；「淘宝自动询价」逐行批量跑，开始前先过登录
  闸门——没登录就扫码或账号密码登录；读不到就手填，整包价可按包数换算）。
  搜索页的价格可能只是首件价：选中点「填选中价」写回，双击一条打开商品页，
  按要买的数量看单价和运费，回来填运费就算出「实付 = 小计 + 运费」；
  查得慢、同词只查一次、每几行歇一会儿都是为了少跳验证码，连续 3 次验证会自动停；
* 按「实买数量 × 落档单价」算每行小计，比价取两侧更便宜的那一侧
  （淘宝知道运费时按含运费比）；
* 改数量/编号/淘宝价/备注后保存，标记已下单/已到货，加入待入库或导出 CSV。

金额一律是「买这么多要花多少钱」：起订量大于缺口时按起订量买，淘宝整包卖时
按包数向上取整。价格都带查询时间，超过 7 天显示成灰色。
"""

from __future__ import annotations

import re
import time
from datetime import datetime

from PySide6.QtCore import QSettings, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..buylist import (
    BuyItem,
    BuyListStore,
    STATUS_ARRIVED,
    STATUS_ORDERED,
    STATUS_TODO,
    TaobaoOffer,
    board_keys,
    cheapest_offer,
    export_csv,
    fmt_money,
    fmt_total,
    is_stale,
    items_of_board,
    lcsc_url,
    now_text,
    parse_price,
    parse_ship,
    source_board_name,
    taobao_query,
    taobao_url,
    total_amount,
)
from ..buy_cheapest import (
    CheapestOption,
    CheapestPlan,
    apply_option,
    compare_text,
    miss_text,
    plan_for_item,
    plan_from_cards,
    plan_text,
    spec_for_item,
    total_of,
)
from ..buy_search import summarize
from ..jlc import JlcLookup
from ..lcsc_cny import LcscQuote, normalize_code, taobao_total
from ..lcsc_match import search_queries
from ..purchase import normalize_lcsc
from ..store import Store, fmt_qty
from . import theme
from .lcsc_fetch import CACHE_NAME, CARD_PAGE_SIZE, CARD_PAGES, LcscFetcher
from .panels import Toolbar, page_layout, page_row
from .pending_batch_dialog import PendingBatchNameDialog
from .taobao_panel import NO_WEB_TEXT, PanelBrowser, TaobaoPanel
from .taobao_runner import TaobaoAutoRunner

HEADERS = [
    "选",
    "状态",
    "料号",
    "名称",
    "封装",
    "需求",
    "库存",
    "缺口",
    "采购数",
    "立创编号",
    "立创单价",
    "立创实买",
    "立创小计",
    "淘宝单价",
    "淘宝实买",
    "淘宝小计",
    "淘宝实付",
    "选用",
    "小计",
    "查询",
    "备注",
]

COL_CHECK = 0
COL_STATUS = 1
COL_PN = 2
COL_NAME = 3
COL_PACKAGE = 4
COL_NEED = 5
COL_STOCK = 6
COL_GAP = 7
COL_QTY = 8
COL_LCSC = 9
COL_LCSC_UNIT = 10
COL_LCSC_BUY = 11
COL_LCSC_TOTAL = 12
COL_TAOBAO_PRICE = 13
COL_TAOBAO_BUY = 14
COL_TAOBAO_TOTAL = 15
COL_TAOBAO_PAY = 16
COL_BEST = 17
COL_AMOUNT = 18
COL_STAMP = 19
COL_NOTE = 20

C_TEXT = QColor(theme.TEXT)
C_MUTED = QColor(theme.TEXT_FAINT)
C_OK = QColor(theme.OK)
C_WARN = QColor(theme.WARN)
C_BAD = QColor(theme.DANGER)
C_ACCENT = QColor(theme.ACCENT)

# 运费参数：不传 = 保留原来的；传 None = 没读到；传 0 = 包邮
_SHIP_KEEP = object()


def _offer_price_warning(offer: TaobaoOffer) -> str:
    """搜索页的「低价」可能只是首件价/最低规格，区间差太大就提醒核对。"""
    if offer.price is None or offer.price <= 0:
        return ""
    high = offer.price_high
    if high is not None and high >= offer.price * 3 and high - offer.price >= 0.01:
        return (
            f"价格区间 ¥{fmt_money(offer.price)}–¥{fmt_money(high)}，"
            "低价可能只是首件/低价规格；双击商品页按要买数量核对"
        )
    if offer.price < 0.02:
        return (
            f"¥{fmt_money(offer.price)} 低得可疑（可能是首件价）；"
            "双击商品页按要买数量核对"
        )
    return ""
C_STALE = QColor(theme.TEXT_FAINT)


_PACK_RE = re.compile(
    r"(\d+)\s*(?:只|个|pcs|PCS)\s*(?:/|每)?\s*(?:包|份|盒|袋|盘)?|"
    r"(?:一|每)\s*(?:份|包)\s*(\d+)\s*(?:只|个)"
)


def _tier_label(item: BuyItem, buy: int | None) -> str:
    """「100+ ￥0.0102」这样的档位文字，做提示用。"""
    if not item.lcsc_tiers:
        return "—"
    start, price = item.lcsc_tiers[0]
    for s, p in item.lcsc_tiers:
        if buy is not None and s <= buy:
            start, price = s, p
    return f"{start}+ ¥{fmt_money(price)}"


def _pack_from_text(text: str) -> int | None:
    """从「1.20 100只/包」里读整包数；读不到返回 None（单买=1）。"""
    body = text or ""
    match = _PACK_RE.search(body)
    if not match:
        return None
    raw = match.group(1) or match.group(2) or ""
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if value > 1 else None


# 淘宝询价入口是否显示。当前只用立创比价，淘宝这一套先收起来（数据仍保留，
# 老清单里有淘宝价照样参与「小计/合计」）；想恢复就把这里改回 True。
SHOW_TAOBAO = False


class _PlanWorker(QThread):
    """后台逐行查立创候选（多候选 + 性能筛选 + 参考价排序）。

    只查编号、不写清单：写哪颗由页面决定（``JlcLookup`` 自带限速和缓存）。
    """

    planDone = Signal(object)     # CheapestPlan
    finishedAll = Signal()

    def __init__(self, items: list[BuyItem], lookup: JlcLookup, parent=None):
        super().__init__(parent)
        self._items = list(items)
        self._lookup = lookup

    def run(self) -> None:
        for item in self._items:
            if self.isInterruptionRequested():
                break
            # plan_for_item 自己兜住异常，返回带 error 的方案，不往 Qt 里抛
            self.planDone.emit(plan_for_item(item, self._lookup))
        self.finishedAll.emit()


class BuyPage(QWidget):
    dataChanged = Signal()      # 清单变动（主要给主窗口刷新状态栏）
    pendingChanged = Signal()   # 新加入了待入库，让 BOM/待入库页刷勾选
    goPendingRequested = Signal()

    def __init__(self, store: Store, buy_store: BuyListStore, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self.buy = buy_store
        self._filling = False
        self._rows: list[BuyItem] = []
        # 每行的立创比价方案（编号 + 候选 + 参考价/商城价），「看立创候选…」直接用
        self._plans: dict[str, CheapestPlan] = {}
        self._lookup: JlcLookup | None = None
        self._worker: _PlanWorker | None = None
        self._fetcher: LcscFetcher | None = None
        self._pending_pns: set[str] = set()
        # 刷新表格（查价结束、切状态…）时保住用户手工勾选/取消的行：
        # {料号: 用户勾没勾}；没记录过的行按默认规则算。
        self._checked: dict[str, bool] = {}
        # 这一批「等价格」的料号：编号查完后交给 LcscFetcher
        self._awaiting: set[str] = set()
        # 这一轮在干什么："codes"（查编号+读价）/ "cheapest"（比价挑最便宜）
        self._mode = ""
        self._stop_requested = False
        # 「找最便宜」这一轮的行，和每个关键词搜回来的整页候选（料号 → 卡片）
        self._cheapest_pns: list[str] = []
        self._cheapest_cards: dict[str, list[dict]] = {}
        self._query_pns: dict[str, list[str]] = {}
        # 搜索页这一轮是否已经走完（走完了才不会再用选料接口补一遍）
        self._cards_done = False
        self._quotes: dict[str, LcscQuote] = {}
        # 这一轮联网的起跑时刻 + 心跳：浏览器一步要几十秒，光换文字不够明显，
        # 所以按钮上再挂一个「已等多久」，让人知道程序在干活而不是卡死。
        self._t0 = 0.0
        self._step = ""
        self._tick = QTimer(self)
        self._tick.setInterval(1000)
        self._tick.timeout.connect(self._on_tick)
        # 左边按板子筛选：0 = 全部；非 0 时只显示这块板的行
        self._focus_board = 0
        self._focus_name = ""
        self._board_rows: list[tuple[int, str]] = []

        title = QLabel("待购买")
        title.setObjectName("section")
        hint_text = (
            "BOM 缺口会进这一页（备料页「加入待购买」），左边按板子分组。\n"
            "「查立创价」定编号并读商城阶梯价；「找最便宜（立创）」按销量搜候选，"
            "在性能对得上的料里挑真花钱最少的那颗。金额一律按「实买数量 × 落档单价」，"
            "买不够起订量就按起订量买。勾选后可加入待入库、标记已下单或导出 CSV。"
        )
        if SHOW_TAOBAO:
            hint_text += "\n淘宝价用「淘宝自动询价」批量读，「小计」取两侧更便宜的那一侧。"
        hint = QLabel(hint_text)
        hint.setObjectName("hint")
        hint.setWordWrap(True)

        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索料号 / 名称 / 封装 / 立创编号 / 备注")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.refresh)

        self.status_filter = QComboBox()
        self.status_filter.addItems(["全部状态", STATUS_TODO, STATUS_ORDERED, STATUS_ARRIVED])
        self.status_filter.currentIndexChanged.connect(self.refresh)

        self.lcsc_btn = QPushButton("查立创价（选中）")
        self.lcsc_btn.setToolTip(
            "对勾选的行定立创编号并读立创商城人民币阶梯价（含起订量）；再点一次可停"
        )
        self.lcsc_btn.clicked.connect(lambda: self.query_lcsc())

        self.batch_btn = QPushButton("查全部没查过的")
        self.batch_btn.setToolTip("只查还没有立创价的行")
        self.batch_btn.clicked.connect(lambda: self.query_lcsc(all_rows=True))

        self.cheapest_btn = QPushButton("找最便宜（立创）")
        self.cheapest_btn.setToolTip(
            "勾选行 → 按阻值/容值、封装、耐压、介质、精度、型号筛出性能对得上的候选，"
            "搜立创结果页连商城阶梯价一起拿回来，按「这一行真要花多少钱」挑最便宜的那颗；"
            "会覆盖行里已有的 C 编号（右键可以只查一颗）"
        )
        self.cheapest_btn.clicked.connect(lambda: self.find_cheapest())

        # 淘宝询价先隐藏：按钮照建不加到工具栏（数据/方法留着，SHOW_TAOBAO 一开就回来）
        self.taobao_btn = QPushButton("淘宝询价…")
        self.taobao_btn.setToolTip(
            "对选中/勾选的行打开内嵌淘宝搜索页（先登录一次），读页面上的商品价格；"
            "选中一条点「填选中价」，双击打开商品页看实际价和运费"
        )
        self.taobao_btn.clicked.connect(self.open_taobao)
        self.taobao_btn.setVisible(SHOW_TAOBAO)

        self.auto_btn = QPushButton("淘宝自动询价")
        self.auto_btn.setObjectName("accent")
        self.auto_btn.setToolTip(
            "对勾选的行（没勾就所有还缺淘宝价的行）逐行打开淘宝搜索结果页自动读价；"
            "开始前没登录淘宝会先让你扫码或输账号密码。搜索页价可能是首件价，"
            "双击商品页按要买数量核对，回来填运费算实付"
        )
        self.auto_btn.clicked.connect(self.open_taobao_auto)
        self.auto_btn.setVisible(SHOW_TAOBAO)

        self.save_btn = QPushButton("保存修改")
        self.save_btn.setObjectName("accent")
        self.save_btn.clicked.connect(self._save_edits)

        self.pending_btn = QPushButton("加入待入库（勾选）")
        self.pending_btn.setToolTip("把勾选行按实际要买的数量带进待入库，并标记为已到货")
        self.pending_btn.clicked.connect(self.add_to_pending)

        self.export_btn = QPushButton("导出 CSV…")
        self.export_btn.clicked.connect(self._export_csv)

        self.remove_btn = QPushButton("删除（勾选）")
        self.remove_btn.setObjectName("danger")
        self.remove_btn.clicked.connect(self._remove_rows)

        toolbar = Toolbar()
        toolbar.add(self.search, 1)
        toolbar.add(self.status_filter)
        toolbar.add(self.lcsc_btn)
        toolbar.add(self.batch_btn)
        toolbar.add(self.cheapest_btn)
        if SHOW_TAOBAO:
            toolbar.add(self.taobao_btn)
            toolbar.add(self.auto_btn)
        toolbar.add(self.save_btn)
        toolbar.add(self.pending_btn)
        toolbar.add(self.export_btn)
        toolbar.add(self.remove_btn)

        self.summary = QLabel("")
        self.summary.setObjectName("summary")
        self.summary.setWordWrap(True)

        self.warn = QLabel("")
        self.warn.setObjectName("warn")
        self.warn.setWordWrap(True)
        self.warn.hide()

        self.table = QTableWidget(0, len(HEADERS))
        self.table.setHorizontalHeaderLabels(HEADERS)
        head = QTableWidgetItem("")
        head.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
        head.setCheckState(Qt.Unchecked)
        head.setToolTip("全选 / 取消全选（只影响当前筛选出来的行）")
        self.table.setHorizontalHeaderItem(COL_CHECK, head)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(28)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectItems)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(
            QAbstractItemView.DoubleClicked
            | QAbstractItemView.EditKeyPressed
            | QAbstractItemView.AnyKeyPressed
        )
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._open_menu)
        self.table.itemChanged.connect(self._on_item_changed)
        self.table.cellDoubleClicked.connect(self._cell_double_clicked)
        header = self.table.horizontalHeader()
        header.setHighlightSections(False)
        header.sectionClicked.connect(self._header_clicked)
        for col, width in (
            (COL_CHECK, 38),
            (COL_STATUS, 70),
            (COL_PN, 158),
            (COL_NAME, 132),
            (COL_PACKAGE, 74),
            (COL_NEED, 50),
            (COL_STOCK, 50),
            (COL_GAP, 50),
            (COL_QTY, 60),
            (COL_LCSC, 84),
            (COL_LCSC_UNIT, 76),
            (COL_LCSC_BUY, 68),
            (COL_LCSC_TOTAL, 80),
            (COL_TAOBAO_PRICE, 78),
            (COL_TAOBAO_BUY, 68),
            (COL_TAOBAO_TOTAL, 80),
            (COL_TAOBAO_PAY, 84),
            (COL_BEST, 54),
            (COL_AMOUNT, 78),
            (COL_STAMP, 88),
            (COL_NOTE, 140),
        ):
            header.setSectionResizeMode(col, QHeaderView.Interactive)
            self.table.setColumnWidth(col, width)
        header.setSectionResizeMode(COL_NAME, QHeaderView.Stretch)
        if not SHOW_TAOBAO:
            # 只隐藏、不删列：列号/数据/已有淘宝价都不动，SHOW_TAOBAO 一开就恢复。
            for col in (
                COL_TAOBAO_PRICE,
                COL_TAOBAO_BUY,
                COL_TAOBAO_TOTAL,
                COL_TAOBAO_PAY,
                COL_BEST,
            ):
                self.table.setColumnHidden(col, True)

        self.status = QLabel("")
        self.status.setObjectName("hint")
        self.status.setWordWrap(True)

        # ---- 左边：按板子筛选（首页摆着的板 + 清单里出现过的板） ----
        self.board_list = QListWidget()
        self.board_list.setObjectName("boardFilter")
        self.board_list.setToolTip(
            "点一块板只看它的缺口；「全部板子」是整张清单。"
            "首页上摆了哪几块板，这里就列哪几块（加了板会自动出现）"
        )
        self.board_list.setFixedWidth(188)
        self.board_list.setMinimumHeight(160)
        self.board_list.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Maximum
        )
        self.board_list.itemClicked.connect(self._on_board_clicked)
        board_title = QLabel("板子")
        board_title.setObjectName("cardSection")
        board_hint = QLabel("跟着首页走：首页加的板会自动出现在这里")
        board_hint.setObjectName("hint")
        board_hint.setWordWrap(True)
        left = QVBoxLayout()
        left.setContentsMargins(10, 8, 10, 8)
        left.setSpacing(6)
        left.addWidget(board_title)
        left.addWidget(self.board_list, 1)
        left.addWidget(board_hint)
        left_box = QWidget()
        left_box.setObjectName("card")
        left_box.setLayout(left)
        left_box.setFixedWidth(208)

        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(theme.GAP)
        right.addWidget(hint)
        right.addWidget(toolbar)
        right.addWidget(self.summary)
        right.addWidget(self.warn)
        right.addWidget(self.table, 1)
        right.addWidget(self.status)
        right_box = QWidget()
        right_box.setLayout(right)

        # 页面：上面一行标题，下面左边板子栏、右边清单
        layout = page_row(self)
        layout.setSpacing(theme.GAP)
        outer = QVBoxLayout()
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(8)
        outer.addWidget(title)
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(theme.GAP)
        body.addWidget(left_box, 0, Qt.AlignTop)
        body.addWidget(right_box, 1)
        outer.addLayout(body, 1)
        layout.addLayout(outer)

        self.refresh()

    # ---------------- 数据 ----------------
    def showEvent(self, event) -> None:
        super().showEvent(event)
        # 别的页面可能刚改过待入库（到货勾选要跟着变），回到本页时重画一次。
        # 这里刻意不重读磁盘：编辑是直接改内存里的行，重读会丢掉还没保存的输入。
        self.refresh()

    def refresh(self) -> None:
        self._sync_boards()
        keyword = self.search.text().strip().lower()
        status = self.status_filter.currentText()
        self._pending_pns = self.store.pending_parts()
        rows = []
        for item in self.buy.items:
            if self._focus_board or self._focus_name:
                if item not in items_of_board(
                    [item], self._focus_board, self._focus_name
                ):
                    continue
            if status != "全部状态" and item.status != status:
                continue
            if keyword and keyword not in self._haystack(item):
                continue
            rows.append(item)
        self._rows = rows
        self._filling = True
        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(0)
            self.table.setRowCount(len(rows))
            for row, item in enumerate(rows):
                self._fill_row(row, item)
        finally:
            self.table.setUpdatesEnabled(True)
            self._filling = False
        self._update_summary()
        self._update_header_check()

    # ---------------- 左边板子栏 ----------------
    def _home_board_ids(self) -> list[int]:
        """首页上摆着哪几块板（读首页那份设置）。

        首页还没挑过时返回的是 ``None``（意思是全都摆），但这一页只关心
        「清单里有料的板」，所以空着就行，别把整库的板都列出来。
        """
        try:
            from .home_page import home_board_ids

            return list(home_board_ids() or [])
        except Exception:  # noqa: BLE001 —— 读不到设置不影响本页
            return []

    def _sync_boards(self) -> None:
        """按「首页摆着的板 + 清单里出现过的板」重画左边那栏。

        首页加了板，这一页下次刷新就会多出一行——用户要的就是「待购买跟着首页」。
        没有首页记录的（老清单只有 ``source`` 文本）按板名单独列一条，不丢行。
        """
        home_ids = self._home_board_ids()
        boards = {board.id: board for board in self.store.bom_boards()}
        groups = board_keys(self.buy.items)
        counts = dict(groups)
        entries: list[tuple[int, str]] = []
        seen: set[tuple[int, str]] = set()
        # 先首页上的板（按首页顺序）；首页没摆但清单里有缺口的也跟上
        for board_id in home_ids:
            if board_id not in boards:
                continue
            key = (board_id, "")  # 有 id 的板只用 id 归类，名字现查
            if key not in seen:
                seen.add(key)
                entries.append(key)
        for (board_id, name), count in groups.items():
            if not count or board_id not in boards and board_id:
                continue
            key = (board_id, name if not board_id else "")
            if key not in seen:
                seen.add(key)
                entries.append(key)
        # 只剩一块板且没选时默认选它，省得人一进来看到「全部」以为没分类
        if not self._focus_board and not self._focus_name and len(entries) == 1:
            self._focus_board, self._focus_name = entries[0]
        if (self._focus_board, self._focus_name) not in seen and (
            self._focus_board or self._focus_name
        ):
            self._focus_board, self._focus_name = 0, ""
        self._board_rows = [(0, "")] + entries
        self.board_list.blockSignals(True)
        self.board_list.clear()
        total = sum(counts.values())
        for board_id, name in self._board_rows:
            if not board_id and not name:
                label = f"全部板子　{total} 项"
            else:
                count = counts.get((board_id, name), 0)
                title = boards[board_id].name if board_id in boards else name
                created = boards[board_id].created_at if board_id in boards else ""
                label = f"{title}　{count} 项"
                if created:
                    label += f"　{created[:10]}"
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, (int(board_id), name))
            if board_id == self._focus_board and name == self._focus_name:
                item.setSelected(True)
            if not board_id and not name:
                item.setData(Qt.UserRole + 1, total)
            self.board_list.addItem(item)
        self.board_list.blockSignals(False)

    def _on_board_clicked(self, item: QListWidgetItem) -> None:
        """点左边某块板：只显示它的行（再点「全部板子」回到整张清单）。

        ``refresh()`` 会重建整个列表，把正在处理的这个 item 删掉；所以先把要用的
        信息读出来，再推迟到事件循环下一圈刷新，别在它自己的信号里删它。
        """
        payload = item.data(Qt.UserRole) or (0, "")
        self._focus_board, self._focus_name = int(payload[0]), str(payload[1])
        name = "全部板子" if not self._focus_board and not self._focus_name else (
            item.text().split("　")[0]
        )
        QTimer.singleShot(0, lambda: self._apply_board_focus(name))

    def _apply_board_focus(self, name: str) -> None:
        self.refresh()
        if not self._rows:
            self.status.setText(f"{name}：清单里这块板还没有缺口")
            return
        self.status.setText(f"{name}：{len(self._rows)} 项")

    def focus_board(self, board_id: int) -> None:
        """外部指定只看某块板（首页「去待购买」跳过来时用）。"""
        self._focus_board = int(board_id or 0)
        self._focus_name = ""
        self.refresh()

    def _default_checked(self, item: BuyItem) -> bool:
        """勾选状态：用户点过的按用户的，没点过的按「待购买、有采购数、不在待入库里」。

        库存未知的行（数量为空）没有采购数，不能直接进待入库，所以默认不勾，
        等填了采购数再勾（否则「加入待入库」会被缺采购数拦下）。
        """
        if item.pn in self._checked:
            if item.status == STATUS_ARRIVED or item.pn in self._pending_pns:
                return False
            return self._checked[item.pn]
        return (
            item.status == STATUS_TODO
            and item.pn not in self._pending_pns
            and item.qty is not None
        )

    @staticmethod
    def _haystack(item: BuyItem) -> str:
        return " ".join(
            (
                item.pn,
                item.display,
                item.name,
                item.package,
                item.voltage,
                item.lcsc,
                item.lcsc_model,
                item.taobao_title,
                item.note,
                item.source,
            )
        ).lower()

    def _fill_row(self, row: int, item: BuyItem) -> None:
        check = QTableWidgetItem("")
        check.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
        check.setCheckState(
            Qt.Checked if self._default_checked(item) else Qt.Unchecked
        )
        check.setTextAlignment(Qt.AlignCenter)
        self.table.setItem(row, COL_CHECK, check)

        status = QTableWidgetItem(item.status)
        status.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        status.setTextAlignment(Qt.AlignCenter)
        status.setForeground(
            C_OK if item.status == STATUS_ARRIVED
            else C_ACCENT if item.status == STATUS_ORDERED
            else C_TEXT
        )
        font = QFont(self.font())
        font.setBold(item.status != STATUS_TODO)
        status.setFont(font)
        self.table.setItem(row, COL_STATUS, status)

        plain = [
            (COL_PN, item.display),
            (COL_NAME, item.name or "（未建档）"),
            (COL_PACKAGE, item.package),
            (COL_NEED, fmt_qty(item.need)),
            (COL_STOCK, fmt_qty(item.stock) if item.counted else "—"),
            (COL_GAP, fmt_qty(item.gap) if item.gap is not None else "—"),
        ]
        for col, text in plain:
            cell = QTableWidgetItem(str(text))
            cell.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            if col in (COL_NEED, COL_STOCK, COL_GAP):
                cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            if col == COL_NAME and not item.name:
                cell.setForeground(C_MUTED)
            if col == COL_GAP and item.gap and item.gap > 0:
                cell.setForeground(C_BAD)
            if col == COL_STOCK and item.counted and item.stock < 0:
                cell.setForeground(C_BAD)
            self.table.setItem(row, col, cell)

        self._qty_cell(row, item)
        self._code_cell(row, item)
        self._lcsc_unit_cell(row, item)
        self._lcsc_buy_cell(row, item)
        self._lcsc_total_cell(row, item)
        self._taobao_price_cell(row, item)
        self._taobao_buy_cell(row, item)
        self._taobao_total_cell(row, item)
        self._taobao_pay_cell(row, item)
        self._best_cell(row, item)
        self._amount_cell(row, item)
        self._stamp_cell(row, item)

        note = QTableWidgetItem(item.note)
        note.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsEditable)
        self.table.setItem(row, COL_NOTE, note)

        tip = self._row_tip(item)
        for col in range(len(HEADERS)):
            cell = self.table.item(row, col)
            if cell is not None:
                cell.setToolTip(tip)

    def _qty_cell(self, row: int, item: BuyItem) -> None:
        cell = QTableWidgetItem("" if item.qty is None else str(item.qty))
        cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        flags = Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsEditable
        if not item.counted:
            flags = Qt.ItemIsEnabled | Qt.ItemIsSelectable
            cell.setForeground(C_MUTED)
        cell.setFlags(flags)
        self.table.setItem(row, COL_QTY, cell)

    def _code_cell(self, row: int, item: BuyItem) -> None:
        cell = QTableWidgetItem(item.lcsc)
        cell.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsEditable)
        cell.setForeground(C_TEXT if item.lcsc else C_MUTED)
        self.table.setItem(row, COL_LCSC, cell)

    # ---- 立创：单价（落档）/ 实买 ----
    def _lcsc_unit_cell(self, row: int, item: BuyItem) -> None:
        buy, unit, _total = item.lcsc_buy
        cell = QTableWidgetItem()
        if unit is None:
            # 有编号不等于有价：阶梯价得去商城读一次，别拿旧参考价顶上去
            cell.setText("待读价" if item.lcsc else "—")
            cell.setToolTip(
                "点了「查立创价」还没读到这一颗的阶梯价；"
                "没有阶梯价就不算钱，也不参与比价"
                if item.lcsc
                else ""
            )
            cell.setForeground(C_MUTED)
        else:
            cell.setText(f"¥{fmt_money(unit)}")
            cell.setForeground(C_STALE if is_stale(item.lcsc_at) else C_TEXT)
            cell.setToolTip(
                f"{buy} 个落在「{_tier_label(item, buy)}」这一档"
                f"（起订量 {item.lcsc_moq or 1} 个）"
            )
        cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        cell.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        self.table.setItem(row, COL_LCSC_UNIT, cell)

    def _lcsc_buy_cell(self, row: int, item: BuyItem) -> None:
        """立创实买数量：起订量把缺口顶上去时高亮，提醒「这一行不是按缺口买」。"""
        buy, unit, total = item.lcsc_buy
        priced = total is not None
        cell = QTableWidgetItem("—" if not priced or buy is None else f"{buy} 个")
        cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        cell.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        if not priced or buy is None:
            cell.setForeground(C_MUTED)
        elif item.qty is not None and buy > int(item.qty):
            cell.setForeground(C_WARN)
            cell.setToolTip(
                f"起订量 {item.lcsc_moq} 个，按起订量买 {buy} 个（缺口只有 {int(item.qty)} 个）"
            )
        else:
            cell.setForeground(C_TEXT)
        self.table.setItem(row, COL_LCSC_BUY, cell)

    def _lcsc_total_cell(self, row: int, item: BuyItem) -> None:
        _buy, _unit, total = item.lcsc_buy
        cell = QTableWidgetItem("—" if total is None else f"¥{fmt_total(total)}")
        cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        cell.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        cell.setForeground(C_MUTED if total is None else C_TEXT)
        self.table.setItem(row, COL_LCSC_TOTAL, cell)

    # ---- 淘宝：单价（整包）/ 份数 / 小计 ----
    def _taobao_price_cell(self, row: int, item: BuyItem) -> None:
        cell = QTableWidgetItem(
            "—" if item.taobao_price is None else f"¥{fmt_money(item.taobao_price)}"
        )
        cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        cell.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsEditable)
        if item.taobao_price is None:
            cell.setForeground(C_MUTED)
        elif is_stale(item.taobao_at):
            cell.setForeground(C_STALE)
        else:
            cell.setForeground(C_TEXT)
        self.table.setItem(row, COL_TAOBAO_PRICE, cell)

    def _taobao_buy_cell(self, row: int, item: BuyItem) -> None:
        """淘宝实买数量（整包卖时按包数向上取整后的总数）。"""
        buy, total = item.taobao_buy
        pack = int(item.taobao_pack or 1)
        text = "—"
        if buy is not None:
            text = f"{buy}" if pack == 1 else f"{buy} ({pack}/份)"
        cell = QTableWidgetItem(text)
        cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        cell.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        cell.setForeground(C_MUTED if total is None else C_TEXT)
        if pack > 1:
            cell.setToolTip(f"淘宝一份 {pack} 个，按份数向上取整：一共 {buy} 个")
        self.table.setItem(row, COL_TAOBAO_BUY, cell)

    def _taobao_total_cell(self, row: int, item: BuyItem) -> None:
        buy, total = item.taobao_buy
        if total is None:
            text = "—"
        else:
            text = f"{buy} 个 = ¥{fmt_total(total)}"
        cell = QTableWidgetItem(text)
        cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        cell.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        cell.setForeground(C_MUTED if total is None else C_TEXT)
        self.table.setItem(row, COL_TAOBAO_TOTAL, cell)

    def _taobao_pay_cell(self, row: int, item: BuyItem) -> None:
        """淘宝实付 = 小计 + 运费；运费没填时加 * 提醒（不假装包邮）。"""
        buy, total = item.taobao_buy
        if total is None:
            text = "—"
        elif item.taobao_ship is None:
            text = f"¥{fmt_total(total)}*"
        else:
            text = f"¥{fmt_total(total + item.taobao_ship)}"
        cell = QTableWidgetItem(text)
        cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        cell.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        if total is None:
            cell.setForeground(C_MUTED)
        elif item.taobao_ship is None:
            cell.setForeground(C_WARN)
            cell.setToolTip(
                "运费还没填，先按不含运费的小计算（*）；"
                "双击商品页看运费，再在询价窗口里填上"
            )
        else:
            cell.setForeground(C_TEXT)
            cell.setToolTip(
                f"淘宝实付：{buy} 个合计 ¥{fmt_total(total)}"
                f" + 运费 ¥{fmt_total(item.taobao_ship)}"
                f" = ¥{fmt_total(item.taobao_pay)}"
            )
        self.table.setItem(row, COL_TAOBAO_PAY, cell)

    def _best_cell(self, row: int, item: BuyItem) -> None:
        source = item.best_price_source
        cell = QTableWidgetItem(source or "—")
        cell.setTextAlignment(Qt.AlignCenter)
        cell.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        if source:
            cell.setForeground(C_OK)
            font = QFont(self.font())
            font.setBold(True)
            cell.setFont(font)
        else:
            cell.setForeground(C_MUTED)
        self.table.setItem(row, COL_BEST, cell)

    def _amount_cell(self, row: int, item: BuyItem) -> None:
        amount = item.amount
        cell = QTableWidgetItem("—" if amount is None else f"¥{fmt_total(amount)}")
        cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        cell.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        cell.setForeground(C_TEXT if amount is not None else C_MUTED)
        self.table.setItem(row, COL_AMOUNT, cell)

    def _stamp_cell(self, row: int, item: BuyItem) -> None:
        """最近一次查价/编辑的时间；格子里只放短格式，完整时间放 tooltip。"""
        full = max(
            [s for s in (item.lcsc_at, item.taobao_at, item.updated_at) if s]
            or [""]
        )
        short = full[5:16] if len(full) >= 16 else full
        cell = QTableWidgetItem(short)
        cell.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        cell.setForeground(C_MUTED)
        if full:
            cell.setToolTip(f"最近一次查价/编辑：{full}")
        self.table.setItem(row, COL_STAMP, cell)

    def _row_tip(self, item: BuyItem) -> str:
        parts = [
            f"{item.display}  {item.name or '（未建档）'}",
            f"需求 {fmt_qty(item.need)} · 库存 "
            f"{fmt_qty(item.stock) if item.counted else '未知'} · 缺口 "
            f"{fmt_qty(item.gap) if item.gap is not None else '—'}",
            f"状态：{item.status}",
        ]
        if item.package:
            parts.append(f"封装：{item.package}")
        if item.voltage:
            parts.append(f"耐压：{item.voltage}")
        if item.meta_text:
            parts.append(f"属性：{item.meta_text}")
        if item.lcsc:
            buy, unit, total = item.lcsc_buy
            line = f"立创：{item.lcsc}"
            if item.lcsc_model:
                line += f"（{item.lcsc_model}"
                if item.lcsc_package:
                    line += f" · {item.lcsc_package}"
                line += "）"
            parts.append(line)
            if item.lcsc_tiers:
                parts.append(
                    f"阶梯：" + " / ".join(
                        f"{start}+¥{fmt_money(price)}"
                        for start, price in item.lcsc_tiers
                    )
                )
            if item.lcsc_moq:
                parts.append(f"起订量：{item.lcsc_moq} 个")
            if item.lcsc_stock is not None:
                parts.append(f"立创现货：{item.lcsc_stock}")
            if buy is not None:
                if unit is not None:
                    parts.append(
                        f"按采购数要买 {buy} 个 · 落档 ¥{fmt_money(unit)}"
                        f" · 小计 ¥{fmt_total(total)}"
                    )
                else:
                    parts.append(
                        f"按采购数要买 {buy} 个（还没有商城阶梯价，点「查立创价」去读）"
                    )
            if item.lcsc_at:
                parts.append(f"价格查询：{item.lcsc_at}")
        if item.taobao_price is not None:
            buy, total = item.taobao_buy
            parts.append(
                f"淘宝：¥{fmt_money(item.taobao_price)}/个 · "
                f"{int(item.taobao_pack or 1)} 个/份"
                + (f" · 要买 {buy} 个 = ¥{fmt_total(total)}" if buy else "")
                + (f" · {item.taobao_at} 录入" if item.taobao_at else "")
            )
            if total is not None:
                if item.taobao_ship is not None:
                    parts.append(
                        f"淘宝实付：小计 ¥{fmt_total(total)}"
                        f" + 运费 ¥{fmt_total(item.taobao_ship)}"
                        f" = ¥{fmt_total(item.taobao_pay)}"
                    )
                else:
                    parts.append("淘宝运费还没填，实付款 = 小计 + 运费（双击商品页看运费）")
        if item.taobao_title:
            parts.append(f"淘宝标题：{item.taobao_title}")
        if item.taobao_url:
            parts.append("双击「淘宝实付」打开商品页，核对要买数量的单价和运费")
        if item.best_price_source:
            parts.append(
                f"选用：{item.best_price_source}（取两侧更低；淘宝知道运费时按含运费比）"
            )
        if item.source:
            parts.append(f"来源：{item.source}")
        if item.locations:
            parts.append(f"位置：{item.locations}")
        if item.note:
            parts.append(f"备注：{item.note}")
        if item.pn in self._pending_pns:
            parts.append("已在待入库里（勾选已清除）")
        return "\n".join(parts)

    def _update_summary(self) -> None:
        stats = summarize(self._rows)
        amount = total_amount(self._rows)
        text = (
            f"{stats['items']:g} 项 · 缺口 {stats['qty']:g} 个 · "
            f"实买 {stats['buy_qty']:g} 个 · "
            f"有价 {stats['priced']:g}/{stats['items']:g} 项 · "
            f"已下单/到货 {stats['ordered']:g} 项 · "
            f"合计 ¥{fmt_total(amount)}"
        )
        if self.buy.updated_at:
            text += f"　·　清单更新 {self.buy.updated_at}"
        self.summary.setText(text)
        if stats["unpriced"]:
            self.warn.setText(
                f"⚠ {stats['unpriced']:g} 项还没有价格：点「查立创价」读立创商城阶梯价，"
                "或点「找最便宜（立创）」挑一颗便宜的；合计只按已有价格估算"
            )
            self.warn.show()
        elif self.buy.last_error:
            self.warn.setText(f"⚠ 清单文件写入失败：{self.buy.last_error}")
            self.warn.show()
        else:
            self.warn.hide()
        self.pending_btn.setEnabled(bool(self._checked_items()))
        self.remove_btn.setEnabled(bool(self._checked_items()))

    # ---------------- 编辑 ----------------
    def _checked_items(self) -> list[BuyItem]:
        items: list[BuyItem] = []
        for row in range(self.table.rowCount()):
            cell = self.table.item(row, COL_CHECK)
            if cell is None or cell.checkState() != Qt.Checked:
                continue
            if 0 <= row < len(self._rows):
                items.append(self._rows[row])
        return items

    def _selected_items(self) -> list[BuyItem]:
        rows = sorted({index.row() for index in self.table.selectedIndexes()})
        return [self._rows[row] for row in rows if 0 <= row < len(self._rows)]

    def _header_clicked(self, section: int) -> None:
        """点表头最左边的勾选框：全选 / 取消全选。"""
        if section != COL_CHECK or not self._rows:
            return
        head = self.table.horizontalHeaderItem(COL_CHECK)
        if head is None:
            return
        # 全选再点一下取消；部分勾选/未勾选点一下全选
        self._set_all_checked(head.checkState() != Qt.Checked)

    def _set_all_checked(self, checked: bool) -> None:
        if not self._rows:
            return
        self._filling = True
        try:
            for row, line in enumerate(self._rows):
                self._checked[line.pn] = checked
                cell = self.table.item(row, COL_CHECK)
                if cell is not None:
                    cell.setCheckState(Qt.Checked if checked else Qt.Unchecked)
        finally:
            self._filling = False
        self._update_summary()
        self._update_header_check()
        self.status.setText(
            f"已全选 {len(self._rows)} 行。" if checked else "已取消全选。"
        )

    def _update_header_check(self) -> None:
        """表头勾选框跟着行变化：全勾 = 勾上，部分勾 = 半选，没勾 = 空。"""
        head = self.table.horizontalHeaderItem(COL_CHECK)
        if head is None:
            return
        total = len(self._rows)
        checked = 0
        for row in range(total):
            cell = self.table.item(row, COL_CHECK)
            if cell is not None and cell.checkState() == Qt.Checked:
                checked += 1
        self._filling = True
        try:
            if total and checked == total:
                head.setCheckState(Qt.Checked)
            elif checked:
                head.setCheckState(Qt.PartiallyChecked)
            else:
                head.setCheckState(Qt.Unchecked)
        finally:
            self._filling = False

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._filling:
            return
        row = item.row()
        if not (0 <= row < len(self._rows)):
            return
        line = self._rows[row]
        col = item.column()
        if col == COL_CHECK:
            self._checked[line.pn] = item.checkState() == Qt.Checked
            self._update_summary()
            self._update_header_check()
            return
        if col == COL_QTY:
            text = item.text().strip()
            try:
                value = int(float(text)) if text else None
            except ValueError:
                value = None
            if text and (value is None or value < 1):
                self._filling = True
                try:
                    item.setText("" if line.qty is None else str(line.qty))
                finally:
                    self._filling = False
                self.status.setText("采购数必须是大于 0 的整数")
                return
            line.qty = value
            self._refresh_row(row, line)
        elif col == COL_LCSC:
            code = normalize_lcsc(item.text())
            if item.text().strip() and not code:
                self.status.setText("C 编号格式应为 C 加数字，例如 C25804")
                self._filling = True
                try:
                    item.setText(line.lcsc)
                finally:
                    self._filling = False
                return
            if code != line.lcsc:
                # 换了编号：旧的阶梯价作废，要重新读
                line.lcsc = code
                line.lcsc_tiers = []
                line.lcsc_moq = 0
                line.lcsc_price = None
                line.lcsc_stock = None
                line.lcsc_at = ""
            self._refresh_row(row, line)
        elif col == COL_TAOBAO_PRICE:
            raw = item.text().strip()
            text = raw.replace("¥", "").replace("￥", "")
            value = parse_price(text) if text else None
            if raw and value is None:
                self.status.setText("淘宝单价填数字，例如 0.0123（整包价填一份的钱）")
                self._filling = True
                try:
                    item.setText(
                        "" if line.taobao_price is None
                        else f"¥{fmt_money(line.taobao_price)}"
                    )
                finally:
                    self._filling = False
                return
            # 「1.20 100只/包」这种写法：顺手把整包数也记下来，小计按包算
            pack = _pack_from_text(raw)
            if pack:
                line.taobao_pack = pack
            if value != line.taobao_price:
                line.taobao_price = value
                line.taobao_at = now_text() if value is not None else ""
            if not raw:
                line.taobao_at = ""
            self._refresh_row(row, line)
        elif col == COL_NOTE:
            line.note = item.text().strip()
        self._update_summary()

    def _refresh_row(self, row: int, line: BuyItem) -> None:
        """单价/数量/编号变了：重算这一行的钱和提示（不重建整张表）。"""
        self._filling = True
        try:
            self.table.item(row, COL_QTY).setText(
                "" if line.qty is None else str(line.qty)
            )
            self.table.item(row, COL_LCSC).setText(line.lcsc)
            self._lcsc_unit_cell(row, line)
            self._lcsc_buy_cell(row, line)
            self._lcsc_total_cell(row, line)
            self._taobao_price_cell(row, line)
            self._taobao_buy_cell(row, line)
            self._taobao_total_cell(row, line)
            self._taobao_pay_cell(row, line)
            self._best_cell(row, line)
            self._amount_cell(row, line)
            self._stamp_cell(row, line)
            tip = self._row_tip(line)
            for col in range(len(HEADERS)):
                cell = self.table.item(row, col)
                if cell is not None:
                    cell.setToolTip(tip)
        finally:
            self._filling = False
        self._update_summary()

    def _cell_double_clicked(self, row: int, col: int) -> None:
        if not (0 <= row < len(self._rows)):
            return
        line = self._rows[row]
        if col == COL_LCSC and line.lcsc:
            QDesktopServices.openUrl(lcsc_url(line.lcsc))
            return
        if SHOW_TAOBAO and col == COL_PN:
            self._open_inquiry([line], auto_start=False)
            return
        if col == COL_TAOBAO_PAY and line.taobao_url:
            # 想核对实付（数量价/运费）时，双击实付列直接打开商品页
            QDesktopServices.openUrl(QUrl(line.taobao_url))
            return
        item = self.table.item(row, col)
        if item is not None and item.flags() & Qt.ItemIsEditable:
            self.table.editItem(item)

    # ---------------- 保存 / 删除 ----------------
    def _save_edits(self) -> None:
        """把表格里改过的采购数/编号/淘宝价/备注写进清单文件。"""
        if not self._rows:
            self.status.setText("清单是空的，没有要保存的行。")
            return
        stamp = now_text()
        for line in self._rows:
            if line.note or line.lcsc or line.qty:
                line.updated_at = stamp
        ok = self.buy.save()
        if not ok:
            self.status.setText(f"保存失败：{self.buy.last_error}")
        else:
            self.status.setText(f"已保存 {len(self._rows)} 行到 {self.buy.path.name}。")
        self.refresh()
        self.dataChanged.emit()

    def _remove_rows(self) -> None:
        items = self._checked_items() or self._selected_items()
        if not items:
            QMessageBox.information(self, "没有选中", "先勾选或选中要删除的行。")
            return
        answer = QMessageBox.question(
            self,
            "从待购买删除",
            f"删除选中的 {len(items)} 项？\n"
            "只删这份待购买清单，库存和其他页面不受影响。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        removed = self.buy.remove(item.pn for item in items)
        self.status.setText(f"已删除 {removed} 项。")
        self.refresh()
        self.dataChanged.emit()

    def set_status(self, items: list[BuyItem], status: str) -> None:
        if status not in (STATUS_TODO, STATUS_ORDERED, STATUS_ARRIVED):
            return
        stamp = now_text()
        for line in items:
            line.status = status
            line.updated_at = stamp
        self.buy.save()
        self.refresh()
        self.dataChanged.emit()
        self.status.setText(f"已把 {len(items)} 项标记为「{status}」。")

    # ---------------- 立创查价 ----------------
    def _lookup_for_queries(self) -> JlcLookup:
        if self._lookup is None:
            self._lookup = JlcLookup(self.store.base_dir / "jlc_cache.json")
        return self._lookup

    def _fetcher_for_prices(self) -> LcscFetcher:
        if self._fetcher is None:
            self._fetcher = LcscFetcher(
                self, cache_path=self.store.base_dir / CACHE_NAME
            )
            self._fetcher.quoteReady.connect(self._on_quote)
            self._fetcher.statusText.connect(self.status.setText)
            self._fetcher.progress.connect(self._on_progress)
            self._fetcher.finished.connect(self._on_fetch_done)
            self._fetcher.cardsReady.connect(self._on_cards)
        return self._fetcher

    def _busy(self) -> bool:
        """这一页是不是正在联网（查编号的线程 / 读价的浏览器）。"""
        return (self._worker is not None and self._worker.isRunning()) or (
            self._fetcher is not None and self._fetcher.is_running
        )

    def query_lcsc(self, *, all_rows: bool = False) -> None:
        """查立创价：先定编号（缺的），再读商城阶梯价。

        正在跑的时候再点一次就是「停下」：编号线程和读价都会收手，已经出的
        结果照常写进清单。
        """
        if self._busy():
            self.stop_lookup()
            self._say("正在停：当前这一颗读完就收手。")
            return

        items = list(self._rows) if all_rows else (self._checked_items() or self._selected_items())
        if not items:
            self.status.setText("没有要查的行（先勾选或选中几行）。")
            return
        if all_rows:
            items = [item for item in items if not (item.lcsc and item.lcsc_tiers)]
        if not items:
            self.status.setText("没有要查的行（这些行都已经有立创阶梯价了）。")
            return

        self._awaiting = {item.pn for item in items}
        self._mode = "codes"
        self._stop_requested = False
        # 已经有编号的不必再走搜索接口（手填的编号不该被搜索结果改掉）
        need_code = [item for item in items if not item.lcsc]
        self._begin()
        if need_code:
            self._step = f"查编号（0/{len(need_code)} 项）"
            self._start_plans(
                need_code,
                f"正在对 {len(need_code)} 项查立创候选（性能筛选 + 参考价排序，"
                "1 次/秒；再点一次可以停）…",
            )
            return
        self._start_price_fetch()

    def query_lcsc_one(self, line: BuyItem) -> None:
        """只查这一行的立创价：已有编号就只读价（不覆盖），没有才去搜编号。"""
        if self._busy():
            self._say("正在查别的行，等这一轮结束再查这颗。")
            return
        self._awaiting = {line.pn}
        self._mode = "codes"
        self._stop_requested = False
        self._begin()
        if line.lcsc:
            self._start_price_fetch()
            return
        self._step = "查编号（1 项）"
        self._start_plans([line], f"正在查 {line.display} 的立创候选…")

    def find_cheapest(self, items: list[BuyItem] | None = None) -> None:
        """找最便宜：搜一页候选连价一起拿，按「这一行真要花多少钱」挑最便宜的。

        为什么不用一颗颗开商品页：立创搜索结果页的每张卡片本身就带完整价格梯度
        （见 :mod:`stockloc.lcsc_card`），一页就有整页候选的真价，几秒出结果；只有
        卡片漏了某颗料时，才退回「选料接口 + 逐颗读价」那条路。已有编号的行也会
        重新挑——这个按钮就是干这个的。
        """
        if self._busy():
            self.stop_lookup()
            self._say("正在停：当前这一颗读完就收手。")
            return
        targets = (
            list(items)
            if items is not None
            else (self._checked_items() or self._selected_items())
        )
        if not targets:
            self.status.setText("没有要找最便宜的行（先勾选或选中几行）。")
            return
        self._mode = "cheapest"
        self._stop_requested = False
        self._cheapest_pns = [item.pn for item in targets]
        self._cheapest_cards = {}
        self._query_pns = {}
        self._cards_done = False
        self._quotes = {}
        self._awaiting = set(self._cheapest_pns)
        self._begin()
        self._step = f"搜立创（0/{len(self._cheapest_pns)} 行）"
        self._busy_hint()
        self._start_card_search(targets)

    def _begin(self) -> None:
        """开始一轮联网：按过的那个按钮变成「停止」，另一个联网按钮先关掉。"""
        self._t0 = time.monotonic()
        self._step = ""
        if self._mode == "cheapest":
            self.cheapest_btn.setEnabled(True)  # 再点一次就是停
            self.lcsc_btn.setEnabled(False)
        else:
            self.lcsc_btn.setEnabled(True)
            self.lcsc_btn.setText("停止查价")
            self.cheapest_btn.setEnabled(False)
        self.batch_btn.setEnabled(False)
        self._busy_hint()
        self._tick.start()

    def _end(self) -> None:
        """一轮联网结束（跑完或被停）：按钮复原、状态清干净。"""
        self._mode = ""
        self._stop_requested = False
        self._tick.stop()
        self._restore_buttons()

    # ---------------- 进度提示 ----------------
    def _elapsed(self) -> str:
        seconds = int(time.monotonic() - self._t0) if self._t0 else 0
        return f"{seconds // 60} 分 {seconds % 60} 秒" if seconds >= 60 else f"{seconds} 秒"

    def _say(self, text: str, step: str = "") -> None:
        """写状态栏，同时把「这一步」记下来给心跳用。"""
        if step:
            self._step = step
        self.status.setText(text)
        self._busy_hint()

    def _busy_hint(self) -> None:
        """联网期间按钮上持续显示「在干什么 + 等了多久」。

        立创搜索页一次要十几秒、读单颗商品页一颗 1~2 秒，光换状态栏文字很容易
        让人以为按钮没反应；这里把进度直接挂在按过的那个按钮上，并且按钮一直
        可点（再点就是停），不会出现「灰着不动」的假死观感。
        """
        if not self._t0:
            return
        label = self._step or "正在查"
        if self._mode == "cheapest":
            self.cheapest_btn.setText(f"停止 · {label} · {self._elapsed()}")
            self.cheapest_btn.setToolTip(
                "正在找最便宜，按钮上显示进度和已等时间；再点一次就停，"
                "已经查到的结果会保留"
            )
            return
        self.lcsc_btn.setText(f"停止查价 · {label} · {self._elapsed()}")
        self.lcsc_btn.setToolTip("再点一次就停：已经查到的结果会保留")

    def _restore_buttons(self) -> None:
        self.cheapest_btn.setText("找最便宜（立创）")
        self.cheapest_btn.setToolTip(
            "勾选行 → 按阻值/容值、封装、耐压、介质、精度、型号筛出性能对得上的候选，"
            "搜立创结果页连商城阶梯价一起拿回来，按「这一行真要花多少钱」挑最便宜的那颗；"
            "会覆盖行里已有的 C 编号（右键可以只查一颗）"
        )
        self.lcsc_btn.setText("查立创价（选中）")
        self.lcsc_btn.setToolTip(
            "对勾选的行定立创编号并读立创商城人民币阶梯价（含起订量）；再点一次可停"
        )
        self.lcsc_btn.setEnabled(True)
        self.batch_btn.setEnabled(True)
        self.cheapest_btn.setEnabled(True)
        self._t0 = 0.0
        self._step = ""

    def _on_tick(self) -> None:
        """每秒刷一次按钮上的等待时间（跑完了会自动停）。"""
        if not self._t0 or not self._mode:
            self._tick.stop()
            return
        self._busy_hint()
        # 状态栏也跟着走，免得只盯状态栏的人以为停在第一句
        if self._step:
            self.status.setText(f"{self._step}……已等 {self._elapsed()}")

    def _start_plans(self, items: list[BuyItem], text: str) -> None:
        if text:
            self._say(text)
        self._worker = _PlanWorker(items, self._lookup_for_queries(), self)
        self._worker.planDone.connect(self._on_plan)
        self._worker.finishedAll.connect(self._on_codes_done)
        self._worker.start()

    def _start_price_fetch(self) -> None:
        codes = [
            item.lcsc
            for item in self.buy.items
            if item.pn in self._awaiting and item.lcsc and not item.lcsc_tiers
        ]
        if not codes:
            self._on_fetch_done()
            return
        self._say(
            f"正在读立创商城阶梯价：{len(codes)} 颗（每颗 1~2 秒，可随时再点一次停）",
            step=f"读商城价（0/{len(codes)} 颗）",
        )
        self._fetcher_for_prices().start(codes)

    def stop_lookup(self) -> None:
        """停下这一轮查价（编号线程 / 读价浏览器都收手）。"""
        self._stop_requested = True
        if self._worker is not None and self._worker.isRunning():
            self._worker.requestInterruption()
        if self._fetcher is not None and self._fetcher.is_running:
            self._fetcher.stop()

    def _on_plan(self, plan: CheapestPlan) -> None:
        """一行候选查回来了：查编号模式直接定编号，比价模式先攒着等商城价。"""
        if not isinstance(plan, CheapestPlan):
            return
        self._plans[plan.pn] = plan
        line = self.buy.get(plan.pn)
        if line is None:
            return
        if self._mode == "cheapest":
            if plan.compatible:
                self._say(
                    f"{plan.pn}：{len(plan.compatible)} 个候选性能对得上，"
                    f"接着读最便宜的 {len(plan.shortlist)} 个的商城价"
                )
            else:
                self._say(plan_text(plan))
            return
        best = plan.best
        if best is not None and apply_option(line, best, now_text()):
            self.buy.save()
            row = self._row_for(plan.pn)
            if row >= 0:
                self._refresh_row(row, line)
            self._say(
                f"{plan.pn} → {line.lcsc}（{len(plan.compatible)} 个兼容候选里"
                "参考价最低的一颗），接着读商城价"
            )
        else:
            self._say(plan_text(plan))

    def _on_codes_done(self) -> None:
        self._worker = None
        if self._stop_requested:
            self._finish_stopped()
            return
        if self._mode == "cheapest":
            self._start_cheapest_prices()
            return
        self._start_price_fetch()

    def _finish_stopped(self) -> None:
        """用户点了停：这一轮到此为止，不再往下读价。"""
        self._end()
        self._awaiting = set()
        self.status.setText("已停：这一轮查到的编号已经写进清单，没查的下次再来。")
        self.refresh()
        self.dataChanged.emit()

    def _start_card_search(self, items: list[BuyItem]) -> None:
        """把每行的搜索关键词（值+封装等）凑成一批，一次搜完整页卡片连价拿回来。"""
        queries: list[str] = []
        seen: set[str] = set()
        self._query_pns = {}
        for item in items:
            try:
                spec = spec_for_item(item)
            except Exception:  # noqa: BLE001 —— 关键词取不到就这行跳过
                continue
            for query in search_queries(spec)[:1]:
                key = query.casefold()
                self._query_pns.setdefault(key, []).append(item.pn)
                if key not in seen:
                    seen.add(key)
                    queries.append(query)
        if not queries:
            self._say("这些行没有可用的搜索关键词（检查封装是否填了）。")
            self._finalize_cheapest(partial=True)
            return
        self._say(
            f"正在搜立创候选：{len(queries)} 个关键词，"
            f"按销量取前 {CARD_PAGES * CARD_PAGE_SIZE} 个（一页卡片就带商城阶梯价）。"
            "每页要几秒，请看按钮上的计时",
            step=f"搜立创（第 1/{len(queries)} 个词）",
        )
        self._fetcher_for_prices().search(queries)

    def _on_cards(self, payload) -> None:
        """一个关键词的整页卡片回来了：按行归位，等全部搜完再一次性挑。"""
        if self._mode != "cheapest" or not isinstance(payload, dict):
            return
        query = str(payload.get("query") or "")
        cards = payload.get("cards") or []
        for pn in self._query_pns.get(query.casefold(), []):
            self._cheapest_cards.setdefault(pn, []).extend(cards)
        priced = sum(1 for card in cards if card.get("tiers"))
        done = len(self._cheapest_cards)
        self._say(
            f"「{query}」拿到 {len(cards)} 个候选（{priced} 个带商城价），"
            f"已覆盖 {done}/{len(self._cheapest_pns)} 行",
            step=f"搜立创（已覆盖 {done}/{len(self._cheapest_pns)} 行）",
        )

    def _start_cheapest_prices(self) -> None:
        """把每行最便宜的几颗候选凑成一批，交给读价浏览器。"""
        codes: list[str] = []
        seen: set[str] = set()
        for pn in self._cheapest_pns:
            plan = self._plans.get(pn)
            if plan is None:
                continue
            for code in plan.shortlist:
                if code and code not in seen:
                    seen.add(code)
                    codes.append(code)
        if not codes:
            self._finalize_cheapest()
            return
        self._say(
            f"正在读 {len(codes)} 个候选的立创商城价（每颗 1~2 秒）；"
            "读完按「这一行真要花多少钱」挑最便宜的那颗",
            step=f"读商城价（0/{len(codes)} 颗）",
        )
        self._fetcher_for_prices().start(codes)

    def _row_for(self, pn: str) -> int:
        for row, item in enumerate(self._rows):
            if item.pn == pn:
                return row
        return -1

    def _on_progress(self, done: int, total: int, code: str) -> None:
        """读价进度。同样一个 ``progress`` 信号在比价阶段表示「第几个搜索词」，
        所以要先看清这一轮走到哪一步，别把搜立创说成读单价。"""
        if self._mode == "cheapest" and not self._cards_done:
            self._say(
                f"正在搜立创候选 {done + 1}/{total}：{code}",
                step=f"搜立创（{done + 1}/{total} 个词）",
            )
            return
        self._say(
            f"正在读立创商城价 {done + 1}/{total}：{code}",
            step=f"读商城价（{done}/{total} 颗）",
        )

    def _on_quote(self, quote: LcscQuote) -> None:
        """拿到一颗料的阶梯价：写进所有引用这个编号的行（可能多行同编号）。"""
        if not isinstance(quote, LcscQuote):
            return
        if self._mode == "cheapest":
            # 比价阶段先攒着：这一行的编号还没定，不能直接写进行
            if quote.ok:
                key = normalize_code(quote.code) or quote.code.upper()
                self._quotes[key] = quote
            elif quote.error:
                self.status.setText(f"{quote.code}：{quote.error}")
            return
        changed = False
        for item in self.buy.items:
            if item.lcsc and item.lcsc.upper() == quote.code.upper():
                if quote.ok:
                    item.lcsc_tiers = list(quote.tiers)
                    item.lcsc_moq = int(quote.moq or 0)
                    item.lcsc_stock = int(quote.stock or 0)
                    item.lcsc_price = item.lcsc_buy[1]
                    item.lcsc_at = quote.fetched_at or now_text()
                    item.updated_at = now_text()
                else:
                    item.lcsc_at = quote.fetched_at or now_text()
                    item.updated_at = now_text()
                changed = True
                row = self._row_for(item.pn)
                if row >= 0:
                    self._refresh_row(row, item)
        if changed:
            self.buy.save()
        if not quote.ok:
            self.status.setText(f"{quote.code}：{quote.error}")

    def _on_fetch_done(self) -> None:
        if self._mode == "cheapest":
            if not self._cards_done:
                # 搜索页这一轮走完了：没搜到卡片的行再用选料接口补一遍（少数情况）
                self._cards_done = True
                missing = [
                    item
                    for item in (self.buy.get(pn) for pn in self._cheapest_pns)
                    if item is not None and not self._cheapest_cards.get(item.pn)
                ]
                if missing and not self._stop_requested:
                    self._say(
                        f"搜索页没覆盖 {len(missing)} 行，改用选料接口补候选…",
                        step=f"补查候选（{len(missing)} 行）",
                    )
                    self._start_plans(missing, "")
                    return
            self._finalize_cheapest(partial=self._stop_requested)
            return
        stopped = self._stop_requested
        self._end()
        self._awaiting = set()
        if stopped:
            self.status.setText("已停：这一轮查到的结果已经写进清单，没查的下次再来。")
        else:
            priced = sum(1 for item in self.buy.items if item.lcsc_tiers)
            self.status.setText(
                f"查价结束：已有立创阶梯价 {priced} 项。"
                "没读到的可以重查，或「找最便宜（立创）」挑一颗便宜的。"
            )
        self.refresh()
        self.dataChanged.emit()

    def _finalize_cheapest(self, partial: bool = False) -> None:
        """候选连价都到手了：每行按「真要花多少钱」挑最便宜的那颗写进清单。

        ``partial``：用户中途点了停（或者某个关键词没搜到）。这时只给「搜到了
        候选」的行下结论——没搜到候选的行不动，免得拿半页结果当成全部候选。

        候选优先来自搜索页卡片（卡片自带商城阶梯价）；某一行一张卡片都没搜到
        才退回「选料接口 + 逐颗读价」，那条路的结果在 ``_plans`` / ``_quotes`` 里。
        """
        stamp = now_text()
        quotes = dict(self._quotes)
        applied: list[CheapestPlan] = []
        skipped: list[tuple[str, str]] = []
        for pn in list(self._cheapest_pns):
            line = self.buy.get(pn)
            if line is None:
                continue
            cards = self._cheapest_cards.get(pn) or []
            plan = (
                plan_from_cards(line, cards)
                if cards
                else self._plans.get(pn)
            )
            if plan is None:
                skipped.append((pn, "这一轮没搜到候选（换个关键词或手填编号）"))
                continue
            final = plan.with_quotes(quotes)
            self._plans[pn] = final
            if partial and not cards and any(
                (normalize_code(code) or code) not in quotes for code in plan.shortlist
            ):
                skipped.append((pn, "没读完候选的商城价，这次没改编号"))
                continue
            best = final.best
            if best is None or not apply_option(line, best, stamp):
                skipped.append((pn, miss_text(final) or "没有性能对得上的候选"))
                continue
            applied.append(final)
        if applied:
            self.buy.save()
        self._end()
        self._awaiting = set()
        self._cheapest_pns = []
        self._cheapest_cards = {}
        self._query_pns = {}
        self.refresh()
        if applied:
            money = total_of(applied)
            text = f"找最便宜：{len(applied)} 行已定编号"
            if money:
                text += f"，商城价合计 ¥{fmt_total(money)}"
            text += "。"
            if skipped:
                text += f"另有 {len(skipped)} 行没改（见下方提示）。"
            self.status.setText(text)
        else:
            self.status.setText("找最便宜：这一轮没有一行能定编号（原因见下方提示）。")
        if skipped:
            self.warn.setText(
                "⚠ 没改的行：" + "；".join(f"{pn}：{why}" for pn, why in skipped)
            )
            self.warn.show()
        self.dataChanged.emit()

    def candidates_dialog(self, pn: str) -> None:
        """看这一行的立创候选（带参考价/商城价）并手动采用一条。"""
        line = self.buy.get(pn)
        if line is None:
            return
        plan = self._plans.get(pn)
        if plan is None:
            self.status.setText(f"正在查 {line.display} 的立创候选…")
            plan = plan_for_item(line, self._lookup_for_queries())
            self._plans[pn] = plan
            self.status.setText(plan_text(plan))
        dlg = _CandidateDialog(plan, line, self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.chosen is not None:
            stamp = now_text()
            if not apply_option(line, dlg.chosen, stamp):
                self.status.setText("这条候选性能对不上，没有写进清单。")
                return
            self.buy.save()
            row = self._row_for(pn)
            if row >= 0:
                self._refresh_row(row, line)
            self.status.setText(
                f"{pn} → 采用 {dlg.chosen.code}"
                + (
                    "（已带商城阶梯价）"
                    if dlg.chosen.priced
                    else "；点「查立创价」读它的商城阶梯价"
                )
            )
            self.dataChanged.emit()

    # ---------------- 淘宝 ----------------
    def open_taobao(self) -> None:
        """对选中/勾选的行打开淘宝询价（开着自动询价按钮，但先不跑）。"""
        items = self._selected_items() or self._checked_items()
        if not items:
            QMessageBox.information(
                self, "先选一行", "先选中（或勾选）几行，再打开淘宝询价。"
            )
            return
        self._open_inquiry(items, auto_start=False)

    def open_taobao_auto(self) -> None:
        """批量自动询价：勾选的行优先，没勾就所有还缺淘宝价的行。"""
        items = self._checked_items()
        if not items:
            items = [item for item in self.buy.items if item.taobao_price is None]
            if not items:
                self.status.setText(
                    "没有要自动询价的行：所有行都有淘宝价了。"
                    "要重查某几行就先勾选，再点「淘宝自动询价」。"
                )
                return
        self._open_inquiry(items, auto_start=True)

    def _open_inquiry(self, items: list[BuyItem], *, auto_start: bool) -> None:
        # 没有内嵌浏览器也能用：那时弹窗里只有「浏览器打开」和手动填价。
        dlg = _TaobaoInquiryDialog(self, self.store, items, auto_start=auto_start)
        dlg.exec()

    def apply_taobao_offer(
        self,
        line: BuyItem,
        offer: TaobaoOffer,
        *,
        source: str = "auto",
        pack: int | None = None,
        ship: float | None | object = _SHIP_KEEP,
    ) -> bool:
        """把一条候选价写进清单（自动询价和双击候选共用同一套规则）。

        ``pack`` 只有手动填写时才传：那是用户明确写了「一份几个」，连 1 也要
        写回去；自动读到的整包数只在 >1 时覆盖，免得把用户填过的包数改掉。

        ``ship`` 是运费（0 = 包邮，None = 没读到）。不传就保留原来的运费；
        但商品链接换了，旧运费作废，要重新看。
        """
        if offer is None or offer.price is None:
            return False
        stamp = now_text()
        old_url = line.taobao_url
        line.taobao_price = offer.price
        line.taobao_url = offer.url or line.taobao_url
        line.taobao_title = offer.title or line.taobao_title
        line.taobao_at = stamp
        line.updated_at = stamp
        if ship is not _SHIP_KEEP:
            line.taobao_ship = ship  # type: ignore[assignment]
        elif offer.url and old_url and offer.url != old_url:
            line.taobao_ship = None
        if pack is not None:
            line.taobao_pack = max(1, int(pack))
        elif offer.pack and offer.pack > 1:
            line.taobao_pack = int(offer.pack)
        self.buy.save()
        row = self._row_for(line.pn)
        if row >= 0:
            self._refresh_row(row, line)
        buy, total = line.taobao_buy
        text = f"{line.pn} 淘宝价 ¥{fmt_money(line.taobao_price)}"
        if line.taobao_pack > 1:
            text += f"（{line.taobao_pack} 个/份）"
        if buy:
            text += f" · 要买 {buy} 个 = ¥{fmt_total(total)}"
            if line.taobao_ship is None:
                text += "（运费没填，实付还没算）"
            else:
                text += f" + 运费 ¥{fmt_total(line.taobao_ship)} = 实付 ¥{fmt_total(line.taobao_pay)}"
        self.status.setText(text)
        self.dataChanged.emit()
        return True

    # ---------------- 待入库 ----------------
    def add_to_pending(self) -> None:
        items = self._checked_items()
        if not items:
            QMessageBox.information(self, "没有勾选", "先勾选要加入待入库的行。")
            return
        missing_qty = [item for item in items if not item.qty]
        if missing_qty:
            QMessageBox.information(
                self,
                "缺采购数",
                "这些行还没有采购数，先填再加入待入库：\n"
                + "\n".join(item.display for item in missing_qty[:8]),
            )
            return
        # 带进待入库的是「实际要买的数量」：起订量把数量顶上去时按起订量算。
        entries = []
        for item in items:
            buy = item.lcsc_buy[0] if item.lcsc_tiers else None
            entries.append((item.pn, float(buy or item.qty)))
        suggested = f"待购买 · {datetime.now().strftime('%Y-%m-%d %H:%M')}"
        dlg = PendingBatchNameDialog(
            self.store, self, source="待购买", default_name=suggested
        )
        if dlg.exec() != PendingBatchNameDialog.DialogCode.Accepted:
            return
        name = dlg.chosen_name()
        batch_id = self.store.create_pending_batch(name, "待购买", entries)
        stamp = now_text()
        for item in items:
            item.status = STATUS_ARRIVED
            item.updated_at = stamp
        self.buy.save()
        batch = self.store.pending_batch(batch_id)
        shown = batch.name if batch is not None else name
        self.status.setText(
            f"已把 {len(items)} 项加入待入库「{shown}」，状态改为已到货。"
            " 到「待入库」页核对后去库位图入库。"
        )
        self.refresh()
        self.dataChanged.emit()
        self.pendingChanged.emit()

    # ---------------- 导出 ----------------
    def _export_csv(self) -> None:
        if not self._rows:
            QMessageBox.information(self, "清单是空的", "先加入要买的料。")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "导出待购买清单", "待购买清单.csv", "CSV (*.csv)"
        )
        if not path:
            return
        try:
            export_csv(self._rows, path)
        except OSError as exc:
            QMessageBox.warning(self, "导出失败", str(exc))
            return
        self.status.setText(f"已导出：{path}")

    # ---------------- 收尾 ----------------
    def closeEvent(self, event) -> None:  # noqa: N802 —— Qt 命名
        if self._worker is not None and self._worker.isRunning():
            self._worker.requestInterruption()
            self._worker.wait(3000)
        if self._fetcher is not None:
            self._fetcher.close()
            self._fetcher = None
        super().closeEvent(event)

    # ---------------- 右键菜单 ----------------
    def _open_menu(self, pos) -> None:
        row = self.table.rowAt(pos.y())
        if row < 0 or row >= len(self._rows):
            return
        line = self._rows[row]
        menu = QMenu(self.table)
        menu.addAction(
            "找这颗最便宜的立创料…",
            lambda: self.find_cheapest([line]),
        )
        menu.addAction("看立创候选…", lambda: self.candidates_dialog(line.pn))
        menu.addAction(
            "查这颗的立创价",
            lambda: self.query_lcsc_one(line),
        )
        menu.addAction(
            "读这颗的立创商城价",
            lambda: self._read_one(line),
        )
        menu.addAction(
            "打开立创页",
            lambda: QDesktopServices.openUrl(lcsc_url(line.lcsc))
            if line.lcsc
            else self.status.setText("这一行还没有立创编号，先查价或手填"),
        )
        if SHOW_TAOBAO:
            menu.addAction(
                "淘宝搜索",
                lambda: QDesktopServices.openUrl(taobao_url(taobao_query(line))),
            )
            if line.taobao_url:
                menu.addAction(
                    "打开已存的淘宝链接",
                    lambda: QDesktopServices.openUrl(line.taobao_url),
                )
        menu.addSeparator()
        menu.addAction("标记已下单", lambda: self.set_status([line], STATUS_ORDERED))
        menu.addAction("标记已到货", lambda: self.set_status([line], STATUS_ARRIVED))
        menu.addAction("改回待购买", lambda: self.set_status([line], STATUS_TODO))
        menu.addSeparator()
        menu.addAction("复制料号", lambda: self._copy(line.display))
        menu.addAction(
            "复制立创清单行（C编号\\t实买数）",
            lambda: self._copy(
                f"{line.lcsc}\t{line.lcsc_buy[0] or ''}" if line.lcsc
                else "这一行还没有立创编号"
            ),
        )
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _read_one(self, line: BuyItem) -> None:
        """只读这一颗的商城价（不等其它行）。"""
        if not line.lcsc:
            self.status.setText(
                "这一行还没有立创编号：先「查立创价」或「找最便宜（立创）」。"
            )
            return
        if self._busy():
            self.status.setText("正在查别的行，等这一轮结束再读这颗。")
            return
        self._mode = "codes"
        self._stop_requested = False
        self._awaiting = {line.pn}
        self._begin()
        self._start_price_fetch()

    def _copy(self, text: str) -> None:
        from PySide6.QtWidgets import QApplication

        QApplication.clipboard().setText(text or "")


_CAND_COLS = (
    "选",
    "立创编号",
    "型号",
    "封装",
    "现货",
    "参考单价",
    "商城单价",
    "实买",
    "小计",
    "说明",
)


class _CandidateDialog(QDialog):
    """一行的立创候选：性能对不对得上、参考价、商城价，勾一条「采用这条」。

    两种价分开显示是这个弹窗的重点：``参考单价`` 只是选料接口的参考价（只用来
    排序，差中文站 3 倍多），``商城单价/小计`` 才是按这一行采购数落档算出来的钱。
    没读过商城价的候选显示「待读价」，不参与「最便宜」的结论。
    """

    def __init__(self, plan: CheapestPlan, line: BuyItem, parent=None):
        super().__init__(parent)
        self.plan = plan
        self.line = line
        self.chosen: CheapestOption | None = None
        self.setWindowTitle(f"立创候选 · {line.display}")
        self.resize(980, 420)

        title = QLabel(f"{line.display}  {line.name or ''} {line.package or ''}".strip())
        title.setObjectName("section")
        tip = QLabel(
            "先按阻值/容值、封装、耐压、介质、精度、型号筛候选，再比价。"
            "「参考单价」是选料接口的参考价，只用来排序，不是成交价；"
            "「商城单价 / 小计」是立创商城中文站的阶梯价按这一行采购数（含起订量）"
            "落档算出来的。想让它读商城价挑最便宜的那颗，回页面点「找最便宜（立创）」。"
            "性能对不上的候选只列出来对照，勾不上也写不进去。"
        )
        tip.setObjectName("hint")
        tip.setWordWrap(True)

        self.table = QTableWidget(0, len(_CAND_COLS))
        self.table.setHorizontalHeaderLabels(list(_CAND_COLS))
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setShowGrid(False)
        header = self.table.horizontalHeader()
        for col, width in (
            (0, 38),
            (1, 92),
            (3, 96),
            (4, 78),
            (5, 84),
            (6, 84),
            (7, 60),
            (8, 78),
            (9, 250),
        ):
            header.setSectionResizeMode(col, QHeaderView.Interactive)
            self.table.setColumnWidth(col, width)
        header.setSectionResizeMode(2, QHeaderView.Stretch)

        info = QLabel("")
        info.setObjectName("hint")
        info.setWordWrap(True)
        if plan.error:
            queries = "、".join(plan.queries)
            info.setText(f"⚠ {plan.error}" + (f"（查询：{queries}）" if queries else ""))

        self.table.setRowCount(len(plan.options))
        first_ok = -1
        for row, option in enumerate(plan.options):
            check = QTableWidgetItem("")
            flags = Qt.ItemIsEnabled | Qt.ItemIsSelectable
            if option.compatible:
                flags |= Qt.ItemIsUserCheckable
            check.setFlags(flags)
            check.setCheckState(Qt.Unchecked)
            check.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(row, 0, check)
            texts = (
                option.code,
                option.model,
                option.package,
                "" if not option.stock else f"{option.stock:,}",
                "—" if option.ref_price is None else f"¥{fmt_money(option.ref_price)}",
                f"¥{fmt_money(option.unit)}" if option.priced else "待读价",
                "" if not option.buy_qty else str(option.buy_qty),
                f"¥{fmt_total(option.total)}" if option.priced else "—",
                self._why_text(option, row),
            )
            for col, text in enumerate(texts, start=1):
                cell = QTableWidgetItem(str(text))
                cell.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                if col in (4, 5, 6, 7, 8):
                    cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if not option.compatible:
                    cell.setForeground(C_MUTED)
                elif col == 8 and option.priced:
                    cell.setForeground(C_OK if row == 0 else C_TEXT)
                if col == 4 and option.stock_short:
                    cell.setForeground(C_WARN)
                    cell.setToolTip(
                        "接口报的库存不够这一行要买的数量（商城现货可能不一样，"
                        "下单前核对）"
                    )
                self.table.setItem(row, col, cell)
            if option.compatible and first_ok < 0:
                first_ok = row
        if first_ok >= 0:
            self.table.item(first_ok, 0).setCheckState(Qt.Checked)
        self.table.itemChanged.connect(self._single_check)

        self.status = QLabel("")
        self.status.setObjectName("hint")
        self.status.setWordWrap(True)
        compare = compare_text(plan)
        if compare:
            self.status.setText(compare + "（按这一行要买的数量算的商城小计）")
        elif not plan.priced:
            self.status.setText(
                "还没有商城价：勾一条点「采用这条」只定编号，回页面点「查立创价」"
                "才会读它的阶梯价。"
            )

        use_btn = QPushButton("采用这条")
        use_btn.setObjectName("accent")
        use_btn.clicked.connect(self._use)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.reject)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(close_btn)
        buttons.addWidget(use_btn)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 12)
        layout.setSpacing(9)
        layout.addWidget(title)
        layout.addWidget(tip)
        layout.addWidget(info)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.status)
        layout.addLayout(buttons)

    @staticmethod
    def _why_text(option: CheapestOption, row: int) -> str:
        bits: list[str] = []
        if not option.compatible:
            bits.append("性能不符")
        elif row == 0:
            bits.append("最便宜" if option.priced else "参考价最低")
        elif option.stock_short:
            bits.append("接口报库存不够")
        why = option.why
        if why:
            bits.append(why)
        return " · ".join(bits)

    def _single_check(self, item: QTableWidgetItem) -> None:
        if item.column() != 0 or item.checkState() != Qt.Checked:
            return
        self.table.blockSignals(True)
        try:
            for row in range(self.table.rowCount()):
                if row != item.row():
                    self.table.item(row, 0).setCheckState(Qt.Unchecked)
        finally:
            self.table.blockSignals(False)

    def _use(self) -> None:
        for row in range(self.table.rowCount()):
            cell = self.table.item(row, 0)
            if cell is None or cell.checkState() != Qt.Checked:
                continue
            option = self.plan.options[row]
            if not option.compatible:
                self.status.setText("这条性能对不上，换一条再采用。")
                return
            self.chosen = option
            self.accept()
            return
        self.status.setText("先勾选一条候选。")


class _TaobaoInquiryDialog(QDialog):
    """内嵌淘宝搜索页 + 自动询价控制条 + 候选价格；读到的价直接写回清单。

    ``items`` 是要询价的行；``auto_start=True`` 时打开就开跑（先过登录闸门：
    没登录淘宝就先停在登录页，扫码或账号密码登录成功后自动继续）。
    """

    def __init__(
        self,
        page: BuyPage,
        store: Store,
        items: list[BuyItem],
        *,
        auto_start: bool = False,
    ):
        super().__init__(page)
        self.page = page
        self.items = [item for item in items if item is not None]
        self._active = self.items[0] if self.items else None
        self._running = False
        count = len(self.items)
        self.setWindowTitle(f"淘宝询价 · {count} 行")
        self.resize(1240, 900)
        self.setMinimumSize(980, 700)

        title = QLabel(f"淘宝询价 · {count} 行")
        title.setObjectName("section")
        tip = QLabel(
            "自动询价一行一行打开淘宝搜索结果页，只写「值和封装都对得上」的那条；"
            "对不上就留空，原来的价不动。没登录淘宝会先停在登录页："
            "扫码或点「账号密码登录」都行（账号密码只输入到淘宝页面里，程序不保存）。"
            "同一个词只查一次；验证码太勤就把「节奏」调慢，或分几行查。"
            "读到商品后，选中点「填选中价」写回；双击一条打开商品页，"
            "按要买的数量看单价和运费，回来填上运费就能算出实付款。"
        )
        tip.setObjectName("hint")
        tip.setWordWrap(True)

        self.banner = QLabel("")
        self.banner.setWordWrap(True)
        self.banner.hide()

        self.panel = TaobaoPanel(store, self)
        if self._active is not None:
            self.panel.set_keyword(taobao_query(self._active))
        self.panel.offerSelected.connect(self._take_offer)

        self.start_btn = QPushButton("开始自动询价")
        self.start_btn.setObjectName("accent")
        self.start_btn.clicked.connect(self.start_auto)
        self.stop_btn = QPushButton("停止")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(lambda: self.runner.stop("用户点了停止"))
        self.retry_btn = QPushButton("重试失败的")
        self.retry_btn.hide()
        self.retry_btn.clicked.connect(self._retry_failed)
        self.check_btn = QPushButton("重新检测登录")
        self.check_btn.setEnabled(False)
        self.check_btn.clicked.connect(lambda: self.runner.check_now())
        self.password_btn = QPushButton("账号密码登录")
        self.password_btn.setToolTip("切到淘宝的账号密码登录页；密码只输入在淘宝页面里")
        self.password_btn.clicked.connect(self._password_login)
        self.pace = QComboBox()
        self.pace.setObjectName("pace")
        self.pace.addItem("稳妥 · 8–15 秒/行", "safe")
        self.pace.addItem("正常 · 4–8 秒/行", "normal")
        self.pace.addItem("快 · 2.5–5 秒/行", "fast")
        self.pace.setToolTip(
            "查得越慢越不容易跳验证码。稳妥：每 6 行再歇 45~90 秒；"
            "正常：每 10 行歇 30~60 秒；快：不歇，只适合两三行。"
        )
        self.pace.setMaximumWidth(190)
        saved_pace = str(QSettings("stockloc", "taobao").value("pace", "safe") or "safe")
        pace_index = self.pace.findData(saved_pace)
        self.pace.setCurrentIndex(max(0, pace_index))
        self.pace.currentIndexChanged.connect(self._pace_changed)

        self.strategy = QComboBox()
        self.strategy.addItem("价格优先", "price")
        self.strategy.addItem("少快递（同店优先）", "shop")
        self.strategy.setToolTip(
            "价格优先：每行都选最便宜的一条。\n"
            "少快递：优先选前面已经选过的店铺，尽量在一家买、少付几次运费；"
            "没有同店候选时再按价格。"
        )
        self.strategy.setMaximumWidth(170)
        saved_strategy = str(
            QSettings("stockloc", "taobao").value("strategy", "price") or "price"
        )
        strategy_index = self.strategy.findData(saved_strategy)
        self.strategy.setCurrentIndex(max(0, strategy_index))
        self.strategy.currentIndexChanged.connect(self._strategy_changed)

        self.progress_label = QLabel("")
        self.progress_label.setObjectName("hint")
        self.active_label = QLabel(
            f"当前：{self._active.display}" if self._active is not None else ""
        )
        self.active_label.setObjectName("hint")
        self.status = QLabel(
            "点「开始自动询价」批量读价；也可以自己在上面搜索、读这一页价格。"
        )
        self.status.setObjectName("hint")
        self.status.setWordWrap(True)

        self.log = QListWidget()
        self.log.setAlternatingRowColors(True)
        self.log.setMaximumHeight(140)
        self.log.setMinimumHeight(84)
        self.log.setToolTip("每行的结果：读到的价（绿）和失败原因（红）")

        self.pay_label = QLabel("")
        self.pay_label.setObjectName("hint")
        self.pay_label.setWordWrap(True)

        self.manual = QLineEdit()
        self.manual.setPlaceholderText("淘宝单价（一份的钱），例如 1.20")
        self.manual.returnPressed.connect(self._manual_fill)
        self.manual.textChanged.connect(self._update_pay_hint)
        self.pack_edit = QLineEdit()
        self.pack_edit.setPlaceholderText("整包数（单买填 1）")
        self.pack_edit.setMaximumWidth(150)
        self.pack_edit.textChanged.connect(self._update_pay_hint)
        if self._active is not None:
            self.pack_edit.setText(str(int(self._active.taobao_pack or 1)))
        self.ship_edit = QLineEdit()
        self.ship_edit.setPlaceholderText("运费（包邮填 0）")
        self.ship_edit.setMaximumWidth(120)
        self.ship_edit.setToolTip(
            "淘宝实付 = 单价 × 要买数量 + 运费；包邮填 0，没读到就留空"
        )
        self.ship_edit.textChanged.connect(self._update_pay_hint)
        if self._active is not None and self._active.taobao_ship is not None:
            self.ship_edit.setText(fmt_total(self._active.taobao_ship))
        self.guess_btn = QPushButton("按最便宜的一条填")
        self.guess_btn.setToolTip("把面板里读到的候选里价格最低那条填进当前行")
        self.guess_btn.clicked.connect(self._guess_offer)
        self.manual_btn = QPushButton("用这个价")
        self.manual_btn.clicked.connect(self._manual_fill)
        self.close_btn = QPushButton("完成")
        self.close_btn.clicked.connect(self.reject)

        controls = QHBoxLayout()
        controls.setSpacing(8)
        controls.addWidget(self.pace)
        controls.addWidget(self.start_btn)
        controls.addWidget(self.stop_btn)
        controls.addWidget(self.retry_btn)
        controls.addSpacing(6)
        controls.addWidget(self.progress_label)
        controls.addWidget(self.active_label, 1)
        controls.addWidget(self.check_btn)
        controls.addWidget(self.password_btn)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        bottom.addWidget(self.manual, 1)
        bottom.addWidget(self.pack_edit)
        bottom.addWidget(self.ship_edit)
        bottom.addWidget(self.manual_btn)
        bottom.addWidget(self.guess_btn)
        bottom.addWidget(self.close_btn)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        layout.addWidget(title)
        layout.addWidget(tip)
        layout.addWidget(self.banner)
        layout.addLayout(controls)
        layout.addWidget(self.status)
        layout.addWidget(self.panel, 1)
        layout.addWidget(self.log)
        layout.addWidget(self.pay_label)
        layout.addLayout(bottom)

        self.runner = TaobaoAutoRunner(PanelBrowser(self.panel), self)
        self._apply_pace()
        runner = self.runner
        runner.statusText.connect(self._on_status)
        runner.progress.connect(self._on_progress)
        runner.loginRequired.connect(self._on_login_required)
        runner.verifyRequired.connect(self._on_verify_required)
        runner.gaveUp.connect(self._on_gave_up)
        runner.loginReady.connect(self._on_login_ready)
        runner.offerReady.connect(self._on_offer)
        runner.itemFailed.connect(self._on_failed)
        runner.finished.connect(self._on_finished)

        self._update_pay_hint()

        if auto_start:
            QTimer.singleShot(250, self._auto_start_if_visible)

    def _auto_start_if_visible(self) -> None:
        """打开就开跑；窗口没真正显示（测试/被立刻关掉）就不动浏览器。"""
        if self.isVisible():
            self.start_auto()

    # ---------------- 自动询价 ----------------
    def start_auto(self) -> None:
        if not self.items:
            self._banner("这一页没有要询价的行。", theme.WARN_SOFT, theme.WARN)
            return
        if self.runner.is_running:
            return
        if not self.panel.has_browser:
            self._banner(NO_WEB_TEXT, theme.WARN_SOFT, theme.WARN)
            return
        self.log.clear()
        if len(self.items) > 20:
            self._log(
                f"ℹ 这一段有 {len(self.items)} 行：分 10~15 行一批查，"
                "被要验证码的概率会小很多。",
                ok=True,
            )
        self.retry_btn.hide()
        self._set_running(True)
        self._banner(
            "先确认淘宝登录：没登录就停在登录页，扫码或输账号密码后自动开始。",
            theme.ACCENT_SOFT,
            theme.ACCENT,
        )
        self.runner.start(self.items)

    def _retry_failed(self) -> None:
        failed = self.runner.failed_items
        if not failed:
            # 被验证码/用户停下的：没查到的行也算「要接着查的」
            failed = [item for item in self.items if item.taobao_price is None]
        if not failed:
            return
        self.items = failed
        self._active = failed[0] if failed else None
        self.log.clear()
        self.retry_btn.hide()
        self._set_running(True)
        self.runner.start(failed)

    def _set_running(self, running: bool) -> None:
        self._running = running
        self.panel.allow_page_open = not running
        self.start_btn.setEnabled(not running)
        self.stop_btn.setEnabled(running)
        self.check_btn.setEnabled(running)

    # ---------------- 信号 ----------------
    def _on_status(self, text: str) -> None:
        self.status.setText(text)

    def _on_progress(self, done: int, total: int, pn: str) -> None:
        self.progress_label.setText(f"{done + 1}/{total}")
        item = next((line for line in self.items if line.pn == pn), None)
        if item is None:
            return
        self._active = item
        self.panel.set_keyword(taobao_query(item))
        self.active_label.setText(f"当前：{item.display}  {item.name or ''}".strip())
        self.pack_edit.setText(str(int(item.taobao_pack or 1)))
        if item.taobao_ship is None:
            self.ship_edit.clear()
        else:
            self.ship_edit.setText(fmt_total(item.taobao_ship))
        self._update_pay_hint()

    def _on_login_required(self, state) -> None:
        self._banner(
            "还没登录淘宝：在下面窗口里扫码（推荐，账号密码登录容易再要滑块），"
            "或点「账号密码登录」自己输。登录成功后会自动开始询价。",
            theme.WARN_SOFT,
            theme.WARN,
        )
        self.check_btn.setEnabled(True)

    def _on_verify_required(self, state) -> None:
        self._banner(
            "淘宝要安全验证：在下面窗口里把滑块/验证码做完，程序会自动接着询价"
            "（不绕过验证）。过完验证会先等几秒再查，连续 3 次会先停下来。",
            theme.DANGER_SOFT,
            theme.DANGER,
        )

    def _on_gave_up(self, text: str) -> None:
        self._banner(text, theme.WARN_SOFT, theme.WARN)
        self._log(f"⚠ {text}", ok=False)

    # ---------------- 节奏 ----------------
    def _pace_changed(self) -> None:
        QSettings("stockloc", "taobao").setValue("pace", str(self.pace.currentData()))
        self._apply_pace()
        self.status.setText(
            f"{self.pace.currentText()}：查得越慢越不容易跳验证码；下一行开始生效。"
        )

    def _apply_pace(self) -> None:
        """把「稳妥 / 正常 / 快」换成状态机的间隔和歇脚设置。"""
        key = str(self.pace.currentData())
        if key == "fast":
            self.runner.delay_range = (2500, 5200)
            self.runner.cooldown_every = 0
            self.runner.cooldown_range = (0, 0)
        elif key == "normal":
            self.runner.delay_range = (4000, 8000)
            self.runner.cooldown_every = 10
            self.runner.cooldown_range = (30000, 60000)
        else:
            self.runner.delay_range = (8000, 15000)
            self.runner.cooldown_every = 6
            self.runner.cooldown_range = (45000, 90000)

    def _on_login_ready(self, state) -> None:
        self._banner(
            f"{state.label or '已登录淘宝'}，开始自动询价…", theme.OK_SOFT, theme.OK
        )

    def _on_offer(self, item: BuyItem, offer: TaobaoOffer) -> None:
        if not self.page.apply_taobao_offer(item, offer):
            self._log(f"✗ {item.display}：这条没有价格，跳过", ok=False)
            return
        text = f"✓ {item.display}  ¥{fmt_money(offer.price)}"
        if offer.pack and offer.pack > 1:
            text += f"（{offer.pack} 个/份）"
        if offer.title:
            text += f"  {offer.title[:50]}"
        self._log(text, ok=True)
        warning = _offer_price_warning(offer)
        if warning:
            self._log(f"⚠ {item.display}：{warning}", ok=False)
        self._update_pay_hint()

    def _on_failed(self, item: BuyItem, reason: str) -> None:
        self._log(f"✗ {item.display}：{reason}", ok=False)

    def _on_finished(self, ok: int, failed: int) -> None:
        self._set_running(False)
        self.progress_label.setText(f"成功 {ok} · 失败 {failed}")
        has_failed = bool(self.runner.failed_items)
        if self.runner.stage != TaobaoAutoRunner.STAGE_DONE:
            # 中途停下（用户点停 / 连续验证自动停）：没查到的行也要能接着查
            has_failed = has_failed or any(
                item.taobao_price is None for item in self.items
            )
        self.retry_btn.setVisible(has_failed)
        self.retry_btn.setEnabled(has_failed)
        if self.runner.stage != TaobaoAutoRunner.STAGE_DONE:
            return  # 中途停的：保留原来的提示条
        if failed:
            self._banner(
                f"询价结束：成功 {ok} 行，失败 {failed} 行。失败的行可以点「重试失败的」，"
                "也可以双击「淘宝单价」手动填。读到的价是搜索页最低价，可能是首件价；"
                "双击商品页按要买的数量核对，回来填运费就能算实付。",
                theme.WARN_SOFT,
                theme.WARN,
            )
        else:
            self._banner(
                f"询价完成：{ok} 行都读到价了。搜索页价可能是首件价，"
                "双击商品页按要买的数量核对，回来填运费就算出实付。",
                theme.OK_SOFT,
                theme.OK,
            )

    # ---------------- 手动填 ----------------
    def _password_login(self) -> None:
        """「账号密码登录」：询价跑着就让状态机切，没跑就直接开登录页。"""
        if self.runner.is_running:
            self.runner.switch_to_password()
        else:
            self.panel.open_login(password=True)
        self._banner(
            "在下面淘宝登录页点「账号密码登录」或扫码；密码只输入在淘宝页面里，程序不保存。",
            theme.ACCENT_SOFT,
            theme.ACCENT,
        )

    def _ship_value(self) -> float | None:
        """运费：空 = 没读到；0 = 包邮；数字 = 运费。"""
        return parse_ship(self.ship_edit.text())

    def _update_pay_hint(self) -> None:
        """按当前单价/整包数/运费，把「要买多少个、实付多少」算给用户看。"""
        item = self._active or (self.items[0] if self.items else None)
        if item is None:
            self.pay_label.setText("")
            return
        price = parse_price(self.manual.text().strip())
        if price is None:
            price = item.taobao_price
        pack = self._pack_value()
        buy, total = taobao_total(item.qty, price, pack)
        if buy is None or total is None:
            self.pay_label.setText(
                "要买多少：先在清单里填采购数；单价手填或用候选价，"
                "运费按商品页填，就能算出实付款。"
            )
            return
        text = f"按要买 {buy} 个算：单价 ¥{fmt_money(price)}"
        if pack > 1:
            text += f"（{pack} 个/份）"
        ship = self._ship_value()
        if ship is None:
            text += f" · 商品小计 ¥{fmt_total(total)} · 运费没填，实付还没算"
        elif ship == 0:
            text += f" · 包邮，实付 ¥{fmt_total(total)}"
        else:
            text += (
                f" · 小计 ¥{fmt_total(total)} + 运费 ¥{fmt_total(ship)}"
                f" = 实付 ¥{fmt_total(total + ship)}"
            )
        self.pay_label.setText(text)

    def _pack_value(self) -> int:
        try:
            value = int(float(self.pack_edit.text().strip() or "1"))
        except ValueError:
            return 1
        return value if value >= 1 else 1

    def _take_offer(self, offer: TaobaoOffer | None) -> None:
        """双击候选 / 按最便宜的一条：把这条填到当前行（不关窗口）。"""
        item = self._active or (self.items[0] if self.items else None)
        if item is None or offer is None or offer.price is None:
            return
        pack = self._pack_value()
        if pack > 1 or not offer.pack:
            offer.pack = pack
        if self.page.apply_taobao_offer(item, offer, ship=self._ship_value()):
            self._log(
                f"✓ {item.display}  ¥{fmt_money(offer.price)}（手动选的候选）", ok=True
            )
            warning = _offer_price_warning(offer)
            if warning:
                self._log(f"⚠ {item.display}：{warning}", ok=False)
            self._update_pay_hint()

    def _guess_offer(self) -> None:
        offer = cheapest_offer(self.panel.offers)
        if offer is None:
            self._banner(
                "面板里还没有候选价：先点「读这一页价格」，或在上面搜索一次。",
                theme.WARN_SOFT,
                theme.WARN,
            )
            return
        self._take_offer(offer)

    def _manual_fill(self) -> None:
        item = self._active or (self.items[0] if self.items else None)
        if item is None:
            return
        price = parse_price(self.manual.text().strip())
        if price is None:
            self.manual.setText("")
            self.manual.setPlaceholderText("这里要填数字价，例如 1.20")
            return
        offer = TaobaoOffer(title="手动填价", url="", price=price, pack=self._pack_value())
        if self.page.apply_taobao_offer(
            item,
            offer,
            pack=self._pack_value(),
            source="manual",
            ship=self._ship_value(),
        ):
            self._log(f"✓ {item.display}  ¥{fmt_money(price)}（手动填）", ok=True)
            self._update_pay_hint()
            self.manual.clear()

    def _banner(self, text: str, background: str, color: str) -> None:
        if not text:
            self.banner.hide()
            return
        self.banner.setText(text)
        self.banner.setStyleSheet(
            f"background: {background}; color: {color};"
            " border-radius: 6px; padding: 6px 10px;"
        )
        self.banner.show()

    def _log(self, text: str, ok: bool) -> None:
        entry = QListWidgetItem(text)
        entry.setForeground(QColor(theme.OK if ok else theme.DANGER))
        self.log.addItem(entry)
        self.log.scrollToBottom()

    def done(self, result: int) -> None:
        # 关窗口时把状态机停掉并摘掉浏览器引用：挂起的定时器到点只看到 idle，
        # 不会再去碰已经销毁的页面。
        try:
            self.runner.detach()
        except Exception:
            pass
        super().done(result)


__all__ = ["BuyPage", "HEADERS"]
