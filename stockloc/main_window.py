"""主窗口：顶栏胶囊导航 + 各功能页（最后是「设置」页）+ 状态栏。"""

from __future__ import annotations

import csv
import io
import sys
from pathlib import Path

from PySide6.QtCore import Qt, QThreadPool, QTimer, QProcess
from PySide6.QtGui import QAction, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QFileDialog,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import assembly, control
from .ui.titlebar import (
    NavGroupButton,
    NavMenuItem,
    TitleBar,
    handle_native,
    native_ok,
    toggle_maximize,
)

from .buylist import BuyListStore
from .dav.config import DavSettings, clear_credentials, load_settings
from .dialogs import BoxDialog
from .store import Store, fmt_qty
from .ui.bom_page import BomPage
from .ui.buy_page import BuyPage
from .ui.control_watch import ControlWatcher
from .ui.home_page import HomePage
from .ui.inventory_page import InventoryPage
from .ui.log_page import StockLogPage
from .ui.map_page import MapPage
from .ui.mobile_dialog import autostart_mobile
from .ui.online_page import OnlinePage
from .ui.pending_page import PendingPage
from .ui.printer_link import PrinterLinkWidget
from .ui.settings_page import SettingsPage
from .ui.stock_in_page import StockInPage
from .ui.tour import TourController, already_seen, mark_seen
from .ui.weld_page import WeldPage

HELP_HTML = """
<h3>三步用起来</h3>
<p><b>首页（装配台）</b>：打开软件先看这块板焊到哪了。顶上下拉选板子（板子库里的每一份都能选），
左边是板图和现状，右边四步：备料 → 待入库元件 → 元件盒 → 焊接。每一步都有「去这一步」直接跳过去、
「标完成」手动打勾，不必按顺序来（先做后面那一步再回头也行）；「备料」「待入库元件」在数字上达成
（有 BOM 行、库存 + 待入库够用）时会自己变绿。下面「这次焊接要用的元件盒」按盒子列出这次要拿的每一格，
点格位跳到库位图那一格，点盒名看整个盒子。焊完点「装配完成」四步一起打勾并记时间；
「装配重置」只清勾选和完成时间，库存、焊接进度和板子档案都不动。进度存在板子档案里，跟着同步走。
<ol>
<li><b>建盒子</b>：库位图 → 新建盒子。56 格盒：7 行 × 8 列、分 2 区，编号 1-1…2-28；
    28 格盒：7 行 × 4 列或 4 行 × 7 列，编号 1…28。建盒子时填单格实际尺寸（默认 2.5 × 2.2 cm = 25 × 22 mm），
    没有照片时格子图会按这个比例画；格子数以盒子实际印刷的编号为准，对不上就点「交换行列」。</li>
<li><b>拍照/识图</b>：把照片直接拖进库位图，选「新建盒子」或「覆盖当前」；也可以 ⋯ → 更换照片。导入后先自动找盒子四角、拉直、裁到盒子，并按行列转正 90°；原始照片副本删除，只留纠正后的图，识图只读盒子里的格子，盒子外的标签不会读。顶部有两个识图按钮：<b>离线识图</b>用本地系统 OCR（Windows OCR / macOS Vision），<b>AI 识图</b>把纠正后的整张照片发给视觉模型读每格元件值；左边「思考:关/低/高」控制 AI 思考量，关最省 token，复杂/模糊标签用低或高。类型按立创商城元器件目录的 33 个大类分「大类 / 小类」，小类存库、大类自动显示；格位对话框点名称会打开两级分类面板：左侧选择商城导航组，右侧按大类分区显示小类，不会一次展开全部小类；连接器会按标签系列/结构词本地校正（FPC→FFC / FPC连接器、Type-C→USB连接器、MX1.25胶壳→胶壳(...)、压接端子→胶壳端子、2.54母座→排母）；料号/显示名会保留公母口、立贴/卧贴、超短长度（如 `TypeC 6Pin 母口 超短 5.1mm`），类型仍是对应立创小类。模型把 6pin 线对板猜成 USB 会被覆盖，只有针数/分不清时归「连接器」，不硬猜具体小类。优先用标签上写的具体类型并归到实际小类（可调电阻 / 电位器、触摸芯片、DC-DC电源芯片、线性稳压器(LDO)、场效应管(MOSFET)等；触摸芯片/NTC/PTC/光敏电阻在「传感器」，压敏电阻在「TVS / 保险丝 / 板级保护」）；只有型号的芯片会再批量查一次类型。分不清具体小类的旧泛称保留原名，不硬塞具体小类。AI 配置在「设置」页的 AI 识图卡片或顶部「AI 设置」；确认页逐格对照实图后再写入，表格分「大类 / 小类」两列，小类点击打开与格位对话框相同的两级分类面板，大类自动跟着变，只有选「其他」时才输入自定义名称（可拖选多格批量填入文本、点小类列一次套用、勾选框一次勾上/取消所选行、Delete 清空所选格），并可查看完整 AI 原文；AI 请求中会实时显示思考过程（灰色引用块）和排版好的结果（完整原文可点「查看 AI 原文」），失败弹窗显示完整返回；第一次返回被截断、为空或没有 cells 时会自动用「关思考 + 短提示」重试一次。盒子格位顺序被打乱时点顶部「AI 重排」：AI 按照片把每条格位数据对回正确格位，跑完先弹对照表（原格位 / 照片上的标签 / 新格位），勾选确认后才写入；没对上的保持原位，移动后可 Ctrl+Z 撤销。没找到盒子边缘时才需要手动对格；⋯ →「自动纠正照片…」可对已有照片重做，「四角对格…」手动微调；纠正后上下反了用「照片转 180°（方向反了）」翻回来。识图确认后不想留照片就点顶部「删除图片」按钮（没有图片时灰色不可用），格位数据保留，删除后按单格实际尺寸横平竖直显示；也可以从「⋯ → 删除图片（只留格子）」删除。识图只给建议，手写/反光可能错。
    单击选中、双击打开格子录料号/数量；拖拽移动整格，Ctrl+X/C/V 剪切/复制/粘贴，Delete 删除，Ctrl+Z/Y 撤销/重做。方向键移动，回车打开，保存后自动跳下一格。滚轮缩放，中键拖动平移；⋯ → 重置缩放。</li>
<li><b>查 / 算</b>：库存查询页搜料号或格位；备料页导入父件-子件-用量的表，
    设投入数量后运行：表格上方两个标签二选一，「已匹配」是有位置/库存的料，「需要采购」是无位置或库存为 0 的料；
    按电阻、电容、芯片、连接器、其他分组，组可展开，电阻/电容先按封装再按值升序。采购行可以打勾标记待入库。
    双击任意一行打开行编辑窗：改名称/类型（写进料号档案）、从库存选一颗替代料（用量不变）、
    按立创编号补全类目；右键菜单可跳到该物料第一个库位，或复制料号/名称/整行。
    左边参数栏点「‹ 收起参数」可以收起，清单就占满整页。
    每次导入都会按「板子名」（默认文件名）存一份档案，名字可重复、按导入时间区分；
    点「根件料号」框就直接打开板子库（取消后仍可手打料号），或点「板子库…」看卡片列表，双击载入接着分析，焊接辅助读到的板子也在里面。
    右上「采购单…」按需求 − 库存列出所有缺口（含部分缺料），可搜索、按状态/分组筛选、点表头排序；可补 C 编号、改采购数，点「自动匹配 C 编号」按性能筛候选再按采购数量取最低价；右键批量勾选或打开链接，复制 Tab 两列的立创下单清单或导出 CSV，勾选行还能按采购数加入待入库。
    点「加入待购买」把缺口带到「待购买」页：那里查立创价（公开接口，自动对同值同封装的料并写 C 编号和参考价）和淘宝价（内嵌淘宝搜索页读价，读不到就手填），两个价都标查询时间，按最低价估金额；到货后从待购买加入待入库，再走库位图入库。
    表格很乱时在导入窗口点「AI 解析」，让 AI 整理成完整字段；电阻/电容写成「值-封装」（如 10K-0603），
    分析会按封装匹配库存。到货后在「购买订单入库」页导入立创/淘宝订单，AI 解析后勾选需要入库的料，
    点「加入待入库」，再双击库位图格子保存入库。</li>
</ol>
<p><b>BOM 格式</b>：每行「父件, 子件, 用量」，支持多层；也可以两列「料号, 数量」，
父件填在导入窗口里。Excel / CSV 可直接读取。电阻/电容建议带封装后缀，避免 0603 和 0805 互相顶用。
AI 解析还会补名称、封装、耐压、电容介质（C0G/X7R）、精度、立创编号、淘宝链接和特殊备注；
后四列可空，导入时写入料号档案。</p>
<p><b>购买订单入库 / 待入库 / 待购买</b>：购买订单入库页左边是输入区、右边是结果表，各占一半（中间分隔条可拖，左边的输入区也能整块收起；点「‹ 收起输入」）。里面粘贴立创/淘宝订单文本，或「读取文件…」读 CSV / Excel——表格文件按原样显示成表格，列对不上可以直接改格子，纯文本仍显示成文本框，两栏随时用「文本 / 表格」切换。解析有两个按钮：「离线解析」走本地规则，不联网不花 token，值 + 封装 + 耐压 + 精度都相同的行会合并成一行、数量相加；「AI 解析」交给模型，写法乱的订单也能认。两者都按当前看到的那份内容解析，拆出料号、封装、数量、C0G/X7R、精度、立创编号和淘宝链接，勾选后加入待入库，数量一起带过去。结果表列宽按内容给，宽了右边留白、不会被某一列吸满；窄了先收长文本列，再窄才横向滚动。入库结果表和待入库表分「大类 / 小类」两列（存小类，点小类列弹两级分类面板，多选行后一次套用），可拖选多格批量改：打字/双击/F2 编辑后回车或 Tab 填入所选格，点勾选框一次勾上/取消所选行，Delete 清空所选格。
待购买是下单前那一页（清单存 data/buy_list.json，不进库存库、不进同步）：备料页「加入待购买」把缺口带过来；勾选后「查立创价」自动补 C 编号和人民币参考价（阻容按值+封装、芯片按型号主体，低置信度只列候选不自动写），「淘宝询价…」在内嵌淘宝搜索页里登录后读商品价格（「淘宝自动询价」可以勾选多行批量跑，开始前没登录会先让用户扫码或账号密码登录），选中点「填选中价」写回，双击一条打开商品页按要买数量看单价和运费，读不到就双击淘宝价格手填；填上运费就按「小计 + 运费」算实付，运费没填不假装包邮。两个价都标查询时间，最低价估金额（淘宝知道运费时按含运费比）；状态分待购买/已下单/已到货，到货后「加入待入库」把数量和状态一起交给入库流程。
待入库页汇总所有待入库料，可搜索、直接修改信息/数量（改完点「保存修改」）、取消待入库；双击淘宝链接或立创编号打开对应网页，链接和编号按 F2 编辑；去库位图双击格子后数量自动填入，保存后自动移除。</p>
<p><b>立创在线 / 焊接</b>：软件内嵌嘉立创在线编辑器（pro.lceda.cn），在「立创在线」页扫码登录、打开 PCB；再在原生「工具 → 焊接辅助工具 → 导出 → 离线 Html」。程序会自动接收下载的 HTML，切到「焊接」页，在「已焊接」勾选框旁加上「元件位置」列，并把顶层位号、底层位号移到表格最后。页面仍是立创原生界面（3D/简图、已焊接勾选、搜索、顶层/底层）；按参数+封装（阻容）或型号（芯片）匹配本机库存，所有匹配库位和盒子都列在格子里，并显示「用量 N」；双击库位跳到库位图并选中格子；鼠标停在某个库位上会浮出盒子缩略图并只高亮这一个格位，图下显示它的详情（名称、封装、耐压、立创编号等），多个库位各自独立；未匹配显示「—」。元件位置列不会超出格子。勾选「已焊接」会按用量自动扣匹配库位库存，取消勾选恢复；库存为 0 或不足时允许扣成负数。焊接页在 Windows 默认用 Edge 内核（qtwebview2/WebView2）、macOS 用 Qt WebEngine 内嵌渲染，3D 绘图走 GPU；没有 qtwebview2 时自动退回 Qt 内嵌页（3D 无 GPU 加速，板子大时会卡）。也可以手动导出 HTML 后点「打开立创焊接 HTML…」。读到一块板后会自动存进「板子库…」（名字 + 导入时间，名字可重复）；下次点焊接页的「板子库…」挑一份就能不开立创页面直接看这块板要焊什么，备料页和焊接辅助读的是同一个库。</p>
<p><b>标签</b>：格子对话框右侧直接显示标签预览，点「打印」直接打；连接可选蓝牙（BLE）或 USB，打印机、分辨率、偏移、间隙和份数在「打印设置…」里设置并记住。默认 20×15mm。长料号会自动折行；封装和耐压同一行印；料号档案有立创编号时在规格下方印 `立创 Cxxxxx`。
封装/耐压留空不印；右下角按立创常见分类印短角标（贴片电阻 / MLCC / NTC / ECAP / 肖特基 / TVS / MOS / DCDC / LDO / OPAMP / SENSOR / BUZZER…）。</p>
<p><b>连接</b>：窗口右上角可以选择蓝牙或 USB，显示已连接/未连接；可在那里点「连接 / 断开」。</p>
<p><b>变动记录</b>：格位数量或料号变动都记一笔（入库录入、编辑格位、焊接扣减/恢复、删格、换料号），相邻 60 秒内的记录合并为「一次」，每次默认收起成一行汇总，双击展开看明细。选中整行（或展开后多选几条）点「撤销选中」，这些记录所在批次的格位会改回变动前的状态：新增的删掉，删掉的连规格/备注一起恢复；之后又被改过的格位会跳过。纯移动格位不记，仍用库位图的 Ctrl+Z。</p>
<p><b>快捷</b>：Ctrl+F 聚焦搜索；双击结果跳到对应格子。</p>
"""


_AUTO_CHECK_WORKERS: set = set()

# 「焊接」页在页签里的位置；被全局开关停用时会从页签里摘掉，恢复时插回原位。
# 页签：[0] 首页、[1] 库存查询、[2] 库位图、[3] 变动记录、[4] 备料、[5] 待购买、
# [6] 立创在线、[7] 焊接、[8] 购买订单入库、[9] 待入库、[10] 设置。
WELD_TAB = 7
# 顶栏导航分组：(分组标题, 组内页面属性名)。
# 页面多的功能收进下拉，鼠标停上去才展开，顶栏就只剩三个分组 + 备料 + 设置。
NAV_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("库存", ("inventory", "map", "stock_log")),
    ("待入库 / 购买", ("pending", "buy", "stock_in")),
    ("焊接", ("online", "weld")),
)
# 不属于任何分组的页面：直接摆在顶栏上（首页在最左边：一块板从备料到焊完）。
NAV_SINGLES: tuple[str, ...] = ("home", "bom", "settings_page")
# 顶栏从左到右的排法：分组标题、或单页的属性名。
# 首页打头，备料摆在「待入库 / 购买」前面：先算缺什么料，再去买。
NAV_ORDER: tuple[str, ...] = (
    "home",
    "库存",
    "bom",
    "待入库 / 购买",
    "焊接",
    "settings_page",
)
# 下拉里每一行的小字说明：说清这一页是干什么的，别只留一个词干瞪眼。
NAV_HINTS: dict[str, str] = {
    "inventory": "搜料号 / 格位，按列筛选",
    "map": "格子图里看料、入库、改格位",
    "stock_log": "每次变动记一笔，能撤销",
    "pending": "到货了、还没上架入库的料",
    "buy": "比价、凑单、下单前那一页",
    "stock_in": "粘贴立创 / 淘宝订单，解析后待入库",
    "online": "内嵌立创 EDA 编辑器",
    "weld": "元件位置、勾选扣库存",
}
# 首页上某一步「↗」跳到哪儿：步 → 页面属性名。
#   prepare = 备料：跳过去之前先把这块板自动导入并跑一次分析；
#   buy     = 待购买（缺口在那里下单）；
#   pending = 待入库（到货后上架进盒）；
#   boxes   = 库位图（照元件盒把料备出来）；
#   weld    = 焊接。
STEP_TARGETS: dict[str, str] = {
    "prepare": "bom",
    "buy": "buy",
    "pending": "pending",
    "boxes": "map",
    "weld": "weld",
}


class MainWindow(QMainWindow):
    def __init__(self, store: Store, dav_settings: DavSettings | None = None):
        super().__init__()
        self.store = store
        self.dav_settings = dav_settings or load_settings()
        self._sync_job = None
        self._sync_running = False
        self._sync_gen = 0
        self._sync_note = ""
        self._home_dirty = False
        self.setWindowTitle("库位与 BOM 分析")
        self.resize(1380, 880)
        self.setMinimumSize(1120, 720)
        # 整窗无边框：顶栏自己就是标题栏（见 ui/titlebar.py）。macOS 保留系统标题栏，
        # 只把窗口按钮交给我们画的那一组（TitleBar 会自动隐藏它）。
        if native_ok(self):
            self.setWindowFlags(Qt.Window | Qt.FramelessWindowHint | Qt.WindowMinMaxButtonsHint)

        self.inventory = InventoryPage(store)
        self.map = MapPage(store)
        self.stock_log = StockLogPage(store)
        self.buy_store = BuyListStore(store.path)
        self.buy = BuyPage(store, self.buy_store)
        self.bom = BomPage(store, buy_store=self.buy_store)
        self.online = OnlinePage(store)
        self.weld = WeldPage(store)
        self.stock_in = StockInPage(store)
        self.pending = PendingPage(store)
        self.settings_page = SettingsPage(store)
        # 首页（装配台）放在最前：打开软件先看这块板焊到哪了。
        self.home = HomePage(store)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        # 页签条本身藏起来：导航改由顶栏的胶囊按钮控制，页面内容占满整窗。
        self.tabs.tabBar().hide()
        self.tabs.addTab(self.home, "首页")
        self.tabs.addTab(self.inventory, "库存查询")
        self.tabs.addTab(self.map, "库位图")
        self.tabs.addTab(self.stock_log, "变动记录")
        self.tabs.addTab(self.bom, "备料")
        self.tabs.addTab(self.buy, "待购买")
        self.tabs.addTab(self.online, "立创在线")
        self.tabs.addTab(self.weld, "焊接")
        self.tabs.addTab(self.stock_in, "购买订单入库")
        self.tabs.addTab(self.pending, "待入库")
        self.tabs.addTab(self.settings_page, "设置")

        self.link_widget = PrinterLinkWidget(self)
        self._tour = TourController(self)
        # 先建菜单（保留快捷键与动作对象），再把顶栏的「⋯」复用同一个「检查更新」动作。
        self._build_menu()
        self._build_shell()

        self.inventory.locateRequested.connect(self._goto_cell)
        self.stock_log.locateRequested.connect(self._goto_cell)
        self.stock_log.dataChanged.connect(self._on_data_changed)
        self.stock_log.dataChanged.connect(self._reload_map)
        self.bom.locateRequested.connect(self._goto_cell)
        self.weld.locateRequested.connect(self._goto_cell)
        self.weld.stockChanged.connect(self._on_data_changed)
        self.weld.onlineRequested.connect(
            lambda: self.tabs.setCurrentWidget(self.online)
        )
        self.online.htmlReady.connect(self._open_weld_html)
        self.map.dataChanged.connect(self._on_data_changed)
        self.stock_in.dataChanged.connect(self._on_data_changed)
        self.pending.dataChanged.connect(self._on_data_changed)
        self.bom.pendingChanged.connect(self.pending.refresh)
        self.pending.goMapRequested.connect(lambda: self.tabs.setCurrentWidget(self.map))
        # 首页（装配台）：每一步的「↗」跳到对应页面，格位跳到库位图。
        self.home.stepRequested.connect(self._goto_step)
        self.home.locateRequested.connect(self._goto_cell)
        self.home.completedChanged.connect(self._on_assembly_changed)
        self.home.stepDetailClosed.connect(self._on_step_detail)
        # 备料页「加入待购买」之后，首页那块板的「待购买」那一步自动打勾。
        self.bom.buyAdded.connect(self._on_buy_added)
        # 首页换了板 / 加了板：待购买页左边那栏跟着变（它读首页同一份设置）
        self.home.completedChanged.connect(self.buy.refresh)
        # 备料页走了「跟着首页」那一栏：改了「要焊几块」首页要重算
        self.bom.assemblyChanged.connect(self.home.refresh)
        # 待购买：备料页把缺口加进来后切过去；到货加入待入库后两边都刷新。
        self.bom.buyChanged.connect(self._on_buy_changed)
        self.buy.pendingChanged.connect(self.pending.refresh)
        self.buy.pendingChanged.connect(self.bom.refresh_pending)
        self.buy.dataChanged.connect(self._update_status)
        self.settings_page.dataChanged.connect(self._on_settings_resync)
        self.settings_page.accountChanged.connect(self._on_settings_account)
        self.settings_page.loginRequested.connect(self._login_and_sync)
        self.settings_page.reloginRequested.connect(self._logout)

        self._tour = TourController(self)
        # 状态栏：左边是临时提示（同步失败、手机访问地址等），右边是常驻统计和账号。
        self.msg_label = QLabel("")
        self.msg_label.setObjectName("hint")
        self.statusBar().addWidget(self.msg_label, 1)
        self.stats_label = QLabel("")
        self.stats_label.setObjectName("hint")
        self.statusBar().addPermanentWidget(self.stats_label)
        self.account_label = QLabel("")
        self.account_label.setObjectName("chip")
        self.statusBar().addPermanentWidget(self.account_label)
        self.statusBar().setSizeGripEnabled(False)
        self._status_timer = QTimer(self)
        self._status_timer.setSingleShot(True)
        self._status_timer.timeout.connect(lambda: self.msg_label.clear())
        self._update_status()
        self._refresh_account_label()
        self.settings_page.set_dav_settings(self.dav_settings)

        if not store.boxes():
            self.tabs.setCurrentWidget(self.map)
        else:
            self.tabs.setCurrentWidget(self.home)

        # 手机访问：上次开关是开的就在窗口显示后自动监听，不拖慢启动、失败不弹窗。
        # 排在引导教程弹窗之前，免得有模态框挡着迟迟起不来。
        QTimer.singleShot(0, self._autostart_mobile)
        # 登录成功后自动同步一次：远端有变化时主窗口直接刷新。
        QTimer.singleShot(0, self._auto_sync)

        self.tabs.currentChanged.connect(self._maybe_tour)
        QTimer.singleShot(0, lambda: self._maybe_tour(self.tabs.currentIndex()))

        # 全局开关：先用本地缓存定一次界面，6 秒后再联网确认（见 stockloc/control.py）。
        self._weld_available: bool | None = None
        self._control = ControlWatcher(self)
        self._control.checked.connect(self._apply_control)
        self._apply_control()
        self._control.start()

        # 启动 5 秒后静默检查一次更新：失败不提示，只有手动检查才报错。
        QTimer.singleShot(5000, self._auto_check_update)

        QShortcut(QKeySequence.Find, self, activated=self._focus_search)

    # ---------------- 窗口骨架 ----------------
    def _build_shell(self) -> None:
        """顶栏（品牌 + 导航胶囊 + 工具区 + 窗口按钮）+ 页面区 + 状态栏。

        顶栏就是窗口自己的标题栏（见 ``ui/titlebar.py``）：Windows 上整窗无边框、
        系统能力由 native 消息补回，拖动/双击最大化/缩放都是系统原生手感。

        导航分两层：页面多的功能收进分组（``NAV_GROUPS``），鼠标停上去弹下拉、
        点下面的页面切过去；首页、备料和设置页面少，直接摆在顶栏上。

        左右顺序由 ``NAV_ORDER`` 定（首页打头，备料在「待入库 / 购买」组前面：
        先看这块板焊到哪，再算缺什么料，然后去买）。页签顺序：[0] 首页、
        [1] 库存查询、[2] 库位图 …，``WELD_TAB`` 是按
        「焊接」页在这里的位置算的；在末尾追加「设置」页不会影响它。
        """
        self.nav_buttons: dict[QWidget, QPushButton] = {}  # 直接摆在顶栏上的页
        self.nav_items: dict[QWidget, NavMenuItem] = {}  # 下拉里的页面行
        self.nav_groups: list[NavGroupButton] = []
        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)

        self._titlebar = TitleBar(self)
        top = self._titlebar

        def page_title(page: QWidget) -> str:
            return self.tabs.tabText(self.tabs.indexOf(page))

        # 先建好控件（还不往顶栏里放），再按 NAV_ORDER 从左到右摆。
        built: dict[str, QWidget] = {}
        for title, names in NAV_GROUPS:
            group = NavGroupButton(title)
            group.setToolTip(f"{title}：鼠标停上来，点下面的页面")
            for name in names:
                page = getattr(self, name)
                item = group.add_page(page, page_title(page), NAV_HINTS.get(name, ""))
                # 点的正好是当前页时 currentChanged 不会发，勾选状态得自己再对一次
                # （否则「已打开的那一项」打勾的行点一下会丢掉勾）。
                item.clicked.connect(self._sync_nav_current)
                self.nav_items[page] = item
            # 点了分组本身（不是下拉项）：按钮的勾选状态由 _sync_nav 按当前页重算。
            group.clicked.connect(self._sync_nav_current)
            self._nav_group.addButton(group)
            self.nav_groups.append(group)
            built[title] = group

        for name in NAV_SINGLES:
            page = getattr(self, name)
            title = page_title(page)
            button = QPushButton(title)
            button.setObjectName("navButton")
            button.setCheckable(True)
            button.setCursor(Qt.PointingHandCursor)
            button.setToolTip(f"切到「{title}」页")
            button.clicked.connect(
                lambda _=False, target=page: self.tabs.setCurrentWidget(target)
            )
            self._nav_group.addButton(button)
            self.nav_buttons[page] = button
            built[name] = button

        for key in NAV_ORDER:
            top.add_nav(built[key])

        self.restart_btn = QPushButton("重启")
        self.restart_btn.setObjectName("ghost")
        self.restart_btn.setToolTip("关闭并重新启动程序（数据已保存时可直接用）")
        self.restart_btn.clicked.connect(self._restart)

        self.tour_btn = QPushButton("教程")
        self.tour_btn.setObjectName("ghost")
        self.tour_btn.setToolTip("本页引导教程：逐个高亮提示怎么用")
        self.tour_btn.clicked.connect(self._tour_current)

        self.more_btn = QToolButton()
        self.more_btn.setObjectName("menuButton")
        self.more_btn.setText("⋯")
        self.more_btn.setToolTip("更多：新建盒子、打开数据文件夹、打开设置、使用说明")
        self.more_btn.setPopupMode(QToolButton.InstantPopup)
        more_menu = QMenu(self.more_btn)
        for index, group in enumerate(self._menu_groups):
            if index:
                more_menu.addSeparator()
            for action in group:
                if action is not None:
                    more_menu.addAction(action)
        self.more_btn.setMenu(more_menu)

        # 右侧顺序：重启 → 教程 → 连接 → 更多（重启先 add，排在教程左边）
        top.add_right(self.restart_btn)
        top.keep_for_width(self.restart_btn, min_width=1080)
        top.add_right(self.tour_btn)
        top.keep_for_width(self.tour_btn, min_width=1240)
        top.add_right(self.link_widget)
        top.add_right(self.more_btn)
        top.add_separator()

        # 窗口按钮自己画、自己接：不再依赖系统标题栏（它已经被去掉了）。
        top.caption.min_btn.clicked.connect(self.showMinimized)
        top.caption.max_btn.clicked.connect(lambda: toggle_maximize(self))
        top.caption.close_btn.clicked.connect(self.close)

        body = QWidget()
        body_l = QVBoxLayout(body)
        body_l.setContentsMargins(0, 0, 0, 0)
        body_l.setSpacing(0)
        body_l.addWidget(self.tabs, 1)

        central = QWidget()
        central_l = QVBoxLayout(central)
        central_l.setContentsMargins(0, 0, 0, 0)
        central_l.setSpacing(0)
        central_l.addWidget(top)
        central_l.addWidget(body, 1)
        self.setCentralWidget(central)
        # 老的菜单栏留着会让顶栏上多出一条「文件 盒子 设置 帮助」，功能已收进「⋯」。
        self.menuBar().hide()

        self.tabs.currentChanged.connect(self._sync_nav)
        self._sync_nav(self.tabs.currentIndex())

    def _sync_nav(self, index: int) -> None:
        """当前页 → 顶栏状态：它所属的分组浮成白色块，下拉里那一项打勾。

        顶栏上的胶囊（分组 + 直接摆着的页面）在同一个互斥组里，所以分组和
        单页之间永远只有一个高亮。
        """
        page = self.tabs.widget(index)
        for group in self.nav_groups:
            group.setChecked(page in group.pages)
        for item, entry in self.nav_items.items():
            entry.set_checked(item is page)
        button = self.nav_buttons.get(page)
        if button is not None:
            button.setChecked(True)
        # 首页的数字是现算的：不在眼前时先记脏，切回来再算一次
        if page is self.home and getattr(self, "_home_dirty", False):
            self.home.refresh()
            self._home_dirty = False

    def _sync_nav_current(self, *_args) -> None:
        """顶栏被点了一下 / 下拉项被选中：勾选状态按当前页重算，不跟着点击乱跳。"""
        self._sync_nav(self.tabs.currentIndex())

    def _autostart_mobile(self) -> None:
        """按上次保存的开关状态恢复手机访问监听，结果只写在状态栏。"""
        text, error = autostart_mobile(self.store)
        if text:
            # 失败那条一直留着，直到下一次数据变动刷新状态栏。
            self._show_status(text, sticky=error)

    def _show_status(self, text: str, *, sticky: bool = False) -> None:
        """状态栏左侧的临时提示；``sticky`` 时一直留到下次显式清除。"""
        self.msg_label.setText(text)
        self.msg_label.setProperty("error", "1" if sticky else "0")
        self.msg_label.style().unpolish(self.msg_label)
        self.msg_label.style().polish(self.msg_label)
        if sticky:
            self._status_timer.stop()
        else:
            self._status_timer.start(8000)

    def clear_status_message(self) -> None:
        """清掉状态栏左侧的提示（截图工具、测试用；右侧统计不动）。"""
        self._status_timer.stop()
        self.msg_label.clear()
        self.msg_label.setProperty("error", "0")
        self.msg_label.style().unpolish(self.msg_label)
        self.msg_label.style().polish(self.msg_label)

    def _build_menu(self) -> None:
        """建全部动作；菜单栏本身隐藏，顶栏「⋯」菜单由这些动作拼出来。

        动作都挂在窗口上（``self.addAction``），所以快捷键不依赖菜单可见。
        账号 / AI / 手机 / 打印 / 更新这些入口都收进了「设置」页，这里只留
        「打开设置」和不需要配置的动作，免得同一件事有两个入口。
        """
        export = QAction("导出库存 CSV…", self)
        export.triggered.connect(self._export_inventory)

        open_dir = QAction("打开数据文件夹", self)
        open_dir.triggered.connect(self._open_data_dir)

        new_box = QAction("新建盒子…", self)
        new_box.triggered.connect(self._new_box)

        settings_action = QAction("打开设置", self)
        settings_action.setShortcut(QKeySequence("Ctrl+,"))
        settings_action.setToolTip("账号、同步库、AI、手机访问、打印与在线更新")
        settings_action.triggered.connect(self._open_settings)

        tour_all = QAction("引导教程（按操作顺序）", self)
        tour_all.triggered.connect(self._tour.start_full)

        help_action = QAction("使用说明", self)
        help_action.triggered.connect(
            lambda: QMessageBox.information(self, "使用说明", HELP_HTML)
        )

        update_action = QAction("检查更新…", self)
        update_action.setToolTip("从 Gitee 检查新版本并下载安装包")
        update_action.triggered.connect(self._check_update)
        self.update_action = update_action

        quit_action = QAction("退出", self)
        quit_action.setShortcut(QKeySequence.Quit)
        quit_action.triggered.connect(self.close)

        self._menu_groups: list[list[QAction | None]] = [
            [new_box],
            [open_dir, export],
            [settings_action],
            [help_action, tour_all],
            [quit_action],
        ]
        for group in self._menu_groups:
            for action in group:
                if action is not None:
                    self.addAction(action)

    # ---------------- 全局开关 ----------------
    def _apply_control(self) -> None:
        """按 ``control.json`` 的开关决定「焊接」页能不能用。

        关掉时整页从页签里摘掉（不是禁用控件：焊接页嵌的是 WebView2 原生子窗口，
        ``setEnabled(False)`` 拦不住它），顶栏「焊接」分组下拉里的那一项变灰，
        并把原因挂在 tooltip 上。
        """
        available = control.weld_enabled()
        previous = self._weld_available
        if available == previous:
            return
        self._weld_available = available
        item = self.nav_items.get(self.weld)

        if available:
            if self.tabs.indexOf(self.weld) < 0:
                self.tabs.insertTab(WELD_TAB, self.weld, "焊接")
            if item is not None:
                item.set_enabled(True)
            if previous is False:  # 只有「关 → 开」才提示，别每次启动都弹一句
                self._show_status("焊接辅助已恢复使用。")
            return

        index = self.tabs.indexOf(self.weld)
        if index >= 0:
            self.tabs.removeTab(index)
        message = control.weld_message() or "焊接辅助已暂停使用，其他功能不受影响。"
        if item is not None:
            item.set_enabled(False, message)
        self._tour.finish()
        self._show_status(message)

    def _check_update(self) -> None:
        from .ui.update_dialog import UpdateDialog

        UpdateDialog(self).exec()
        self.settings_page.refresh_update()

    def _auto_check_update(self) -> None:
        """启动后的静默检查：失败不弹窗，只在菜单项上挂个点。"""
        from . import update

        if not update.auto_check_enabled():
            return
        from .ui.update_dialog import CheckWorker

        worker = CheckWorker()
        worker.done.connect(self._on_auto_update)
        worker.failed.connect(lambda _message: None)
        worker.finished.connect(worker.deleteLater)
        worker.finished.connect(lambda: _AUTO_CHECK_WORKERS.discard(worker))
        _AUTO_CHECK_WORKERS.add(worker)
        worker.start()

    def _on_auto_update(self, manifest) -> None:
        from . import update

        if not manifest.published:
            return
        if update.compare_version(update.current_version(), manifest.version) >= 0:
            return
        self.update_action.setText(f"检查更新（有新版本 {manifest.version}）")
        self.update_action.setToolTip(
            f"发现新版本 {manifest.version}，点这里查看更新说明并下载"
        )
        self.settings_page.refresh_update()

    # ---------------- 槽 ----------------
    def _restart(self) -> None:
        """重启程序：先拉起新实例，再关掉当前窗口走正常的退出清理。

        ``startDetached`` 用当前程序自己的路径（冻结后就是那个 exe），不会随
        当前进程退出而被带走；先起新实例再退出旧的，避免出现「关了却没起来」。
        """
        frozen = getattr(sys, "frozen", False)
        # 打包后 sys.executable 就是那个 exe；源码运行时它是 python(w)，
        # 第一参数得是 main.py 这个脚本本身。
        program = sys.executable
        args = list(sys.argv[1:] if frozen else [])
        if not frozen:
            args.insert(0, str(Path(__file__).resolve().parent.parent / "main.py"))
        # 去掉 --shot / --tab 这类只在首次启动用的参数，别让重启后又去截图退出
        filtered: list[str] = []
        walk = iter(args)
        for arg in walk:
            if arg == "--shot":  # 截图参数连同它的路径值一起丢掉
                next(walk, None)
                continue
            if arg.startswith("--tab"):
                continue
            filtered.append(arg)
            if arg == "--db":  # --db 的值也要一起留着
                filtered.append(next(walk, ""))
        if not QProcess.startDetached(program, filtered):
            QMessageBox.warning(
                self, "重启失败", f"没能启动新实例：\n{program}\n请手动重新打开程序。"
            )
            return
        # close() 走正常退出清理（closeEvent 停同步/控制/设置），最后一个窗口关掉，
        # app.exec() 自然返回，旧进程退出。
        self.close()

    def _tour_current(self) -> None:
        self._tour.start_page(self.tabs.currentWidget())

    def _maybe_tour(self, index: int) -> None:
        """页面第一次打开时逐页提示，问要不要看引导教程（每页只问一次）。"""
        page = self.tabs.widget(index)
        if page is None or self._tour.active:
            return
        if not self._tour.has_steps(page):
            return  # 设置页是纯配置页，没有操作步骤可讲
        name = self.tabs.tabText(index)
        if already_seen(name):
            return
        box = QMessageBox(self)
        box.setWindowTitle("引导教程")
        box.setIcon(QMessageBox.Question)
        box.setText(
            f"「{name}」页第一次打开。\n要开始引导教程吗？会按操作顺序逐个高亮提示每一步怎么用。"
        )
        start = box.addButton("开始教程", QMessageBox.AcceptRole)
        box.addButton("不再提示", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is start:
            self._tour.start_page(page)
        else:
            mark_seen(name)

    def _focus_search(self) -> None:
        self.tabs.setCurrentWidget(self.inventory)
        self.inventory.search.setFocus()
        self.inventory.search.selectAll()

    def _new_box(self) -> None:
        self.tabs.setCurrentWidget(self.map)
        dlg = BoxDialog(self)
        if dlg.exec() != BoxDialog.Accepted:
            return
        name, rows, cols, note, blocks, cell_w, cell_h, storage_type = dlg.values()
        try:
            box_id = self.store.add_box(
                name, rows, cols, note, blocks, cell_w, cell_h, storage_type
            )
        except ValueError as exc:
            QMessageBox.warning(self, "无法创建", str(exc))
            return
        self.map.refresh(select_id=box_id)
        self._on_data_changed()

    def _ai_settings(self) -> None:
        from .ui.ai_settings import AISettingsDialog

        if AISettingsDialog(self).exec() == QDialog.DialogCode.Accepted:
            self.map.sync_thinking_setting()
            self.settings_page.refresh()

    def _sync_settings(self) -> None:
        """多设备同步面板：第一次打开时把「远端有变化」接回主窗口刷新。"""
        self.open_sync_dialog()

    # 给设置页用的公开入口（不叫 _xxx 是为了让它能直接按名字取）。
    def open_sync_dialog(self) -> None:
        from .ui.sync_dialog import show_sync_dialog

        dialog = show_sync_dialog(self)
        if not getattr(self, "_sync_wired", False):
            dialog.dataChanged.connect(self._on_data_changed)
            dialog.dataChanged.connect(self._reload_map)
            dialog.settingsSaved.connect(self._on_dav_settings_saved)
            self._sync_wired = True

    def open_ai_settings(self) -> bool:
        """设置页的「AI 识图设置」：和顶部「AI 设置」同一个对话框。"""
        from .ui.ai_settings import AISettingsDialog

        accepted = AISettingsDialog(self).exec() == QDialog.DialogCode.Accepted
        if accepted:
            self.map.sync_thinking_setting()
        self.settings_page.refresh()
        return accepted

    def sync_thinking_setting(self) -> None:
        """设置页改了思考等级：识图页顶部那一项跟着变。"""
        self.map.sync_thinking_setting()

    def export_inventory(self) -> None:
        """设置页「导出库存 CSV…」：复用「⋯」菜单里的同一段逻辑。"""
        self._export_inventory()

    def _open_settings(self) -> None:
        self.tabs.setCurrentWidget(self.settings_page)
        self.settings_page.refresh()

    def _on_settings_account(self, settings) -> None:
        """设置页切换了库：沿用同一份账号，换库后重新同步一次。"""
        self.dav_settings = settings
        self._sync_note = ""
        self._refresh_account_label()
        self._start_sync(settings)

    def _on_settings_resync(self) -> None:
        """设置页改了思考等级之类：不联网，只刷新页面上的数字和状态。"""
        self._on_data_changed()
        self.settings_page.refresh()

    # ---------------- 登录态 / 同步 ----------------
    def _refresh_account_label(self) -> None:
        settings = self.dav_settings
        if settings.local_only or not settings.enabled:
            self.account_label.setText("本机模式（未同步）")
            self.account_label.setToolTip(
                "没有登录 WebDAV，库存只保存在本机；"
                "「设置」页的「登录并同步…」可随时启用跨设备同步。"
            )
            return
        if not settings.configured:
            self.account_label.clear()
            return
        text = f"已登录 · 库 {settings.library}"
        if self._sync_note:
            text += f" · {self._sync_note}"
        self.account_label.setText(text)
        self.account_label.setToolTip(settings.display())

    def _on_dav_settings_saved(self, settings) -> None:
        """设置面板保存后沿用同一份配置；当前会话仍保留已输入的密码。"""
        password = settings.password or self.dav_settings.password
        self.dav_settings = DavSettings(
            enabled=settings.enabled,
            base_url=settings.base_url,
            username=settings.username,
            password=password,
            library=settings.library,
            remember=settings.remember,
            local_only=False,
        )
        self._refresh_account_label()
        self.settings_page.set_dav_settings(self.dav_settings)

    def _auto_sync(self) -> None:
        settings = self.dav_settings
        if settings.local_only or not settings.enabled:
            return
        if not settings.configured or not settings.password:
            return
        self._start_sync(settings)

    def _start_sync(self, settings: DavSettings | None = None) -> None:
        if self._sync_running:
            return
        settings = settings or self.dav_settings
        if settings.local_only or not settings.enabled:
            return
        if not settings.configured or not settings.password:
            return
        from .ui.sync_dialog import _SyncJob, _WorkerSignals

        self._sync_gen += 1
        generation = self._sync_gen
        signals = _WorkerSignals()
        signals.done.connect(lambda result: self._on_sync_done(generation, result))
        signals.failed.connect(
            lambda message: self._on_sync_failed(generation, message)
        )
        self._sync_job = _SyncJob(self.store.path, settings, signals)
        self._sync_running = True
        self._sync_note = "同步中…"
        self._refresh_account_label()
        QThreadPool.globalInstance().start(self._sync_job)

    def _on_sync_done(self, generation: int, result) -> None:
        if generation != self._sync_gen:
            return
        self._sync_running = False
        self._sync_job = None
        applied = int(getattr(result, "applied_ops", 0) or 0)
        errors = list(getattr(result, "errors", []) or [])
        if applied:
            self._on_data_changed()
            self._reload_map()
        if errors:
            self._sync_note = f"同步完成（{len(errors)} 个错误）"
        elif applied:
            self._sync_note = f"同步完成（应用 {applied} 条）"
        else:
            self._sync_note = "同步完成"
        self._refresh_account_label()

    def _on_sync_failed(self, generation: int, message: str) -> None:
        if generation != self._sync_gen:
            return
        self._sync_running = False
        self._sync_job = None
        self._sync_note = "同步失败"
        self._refresh_account_label()
        self.account_label.setToolTip(message)

    def _login_and_sync(self) -> None:
        """从本机模式（或已登录状态）重新打开登录窗；成功后启用同步。"""
        from .ui.login_dialog import LoginDialog

        dialog = LoginDialog(self.dav_settings, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            self.settings_page.refresh()
            return
        settings = dialog.result_settings()
        if settings is None:
            return
        self.dav_settings = settings
        self._sync_note = ""
        self._refresh_account_label()
        self.settings_page.set_dav_settings(settings)
        self._start_sync(settings)

    def _logout(self) -> None:
        """清凭据并回到登录窗；本地库存库原样保留。

        设置页的「退出登录」也走这里：那边已经确认过一次（并发了
        ``reloginRequested``），所以这里只在「⋯」菜单直接点退出登录时才再问。
        """
        confirmed = bool(getattr(self.settings_page, "_confirmed_logout", False))
        if not confirmed and (
            QMessageBox.question(
                self,
                "退出登录",
                "退出登录会清除本机保存的 WebDAV 密码，并回到登录界面。\n"
                f"本地库存库不会被删除，数据仍在：\n{self.store.path}\n\n"
                "手机访问服务会一起停掉（登录后按原来的开关恢复）。\n\n继续退出登录？",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            != QMessageBox.Yes
        ):
            return

        self._sync_gen += 1  # 让还在路上的旧同步结果不再改状态栏
        if self._sync_job is not None:
            self._sync_job.cancel()
        self._sync_job = None
        self._sync_running = False
        self._sync_note = ""
        clear_credentials()
        # 手机端配对/证书不随库切换，但退出登录是「换人用这台电脑」，
        # 连接页继续开着会让上一个人还能读库存，所以先停掉。
        try:
            from .ui.mobile_dialog import stop_mobile_service

            stop_mobile_service()
        except Exception:  # 停服务失败也不能挡住登录流程
            pass
        self.hide()

        from .ui.login_dialog import LoginDialog

        dialog = LoginDialog(load_settings())
        if dialog.exec() != QDialog.DialogCode.Accepted:
            self.close()
            return
        self.dav_settings = dialog.result_settings()
        self.show()
        self.raise_()
        self.activateWindow()
        self._refresh_account_label()
        self.settings_page.set_dav_settings(self.dav_settings)
        self._start_sync(self.dav_settings)

    def closeEvent(self, event) -> None:
        if self._sync_job is not None:
            self._sync_job.cancel()
        self._control.stop()
        self.settings_page.shutdown()
        super().closeEvent(event)

    def nativeEvent(self, event_type, message):  # noqa: N802 —— Qt 命名
        """Windows 原生消息：顶栏当标题栏、四边缩放、最大化贴工作区（见 ui/titlebar.py）。"""
        handled = handle_native(self, event_type, message)
        if handled is not None:
            return handled
        return super().nativeEvent(event_type, message)

    def _toggle_maximize(self) -> None:
        """「最大化 ↔ 还原」；按钮图标由 TitleBar 跟着窗口状态同步。"""
        toggle_maximize(self)

    def _on_buy_changed(self) -> None:
        """备料页把缺口加进待购买：刷新那一页并切过去，顺手提示条数。"""
        self.buy.refresh()
        self.tabs.setCurrentWidget(self.buy)
        count = len(self.buy_store.items)
        self._show_status(f"待购买清单现有 {count} 项。")

    def _reload_map(self) -> None:
        box = self.map.current_box()
        self.map.refresh(select_id=box.id if box else None)

    def _goto_cell(self, box_id: int, row: int, col: int) -> None:
        self.tabs.setCurrentWidget(self.map)
        self.map.focus_cell(box_id, row, col)
        self.raise_()
        self.activateWindow()

    def _open_weld_html(self, path: str) -> None:
        if not self._weld_available:
            self._show_status(
                control.weld_message() or "焊接辅助已暂停使用，暂时不能打开焊接文件。"
            )
            return
        self.tabs.setCurrentWidget(self.weld)
        self.weld.open_path(path)

    def _on_assembly_changed(self) -> None:
        """首页打完勾 / 装配完成 / 重置：刷新状态栏和需要跟着变的页面。"""
        self._update_status()
        self._show_status(self.home.sub.text())

    def _on_buy_added(self, board_id: int, info) -> None:
        """备料页把缺口加进了「待购买」：首页那块板的「待购买」那一步自动打勾。"""
        board_id = int(board_id or 0)
        if not board_id:
            # 备料页里这份 BOM 没对应档案（手打的 / 刚导入还没存档）：不动首页
            return
        count = int((info or {}).get("added", 0) or 0) + int(
            (info or {}).get("updated", 0) or 0
        )
        reason = f"已加入待购买 {count} 项" if count else "已加入待购买"
        self.home.mark_step_for(board_id, "buy", reason=reason)

    def _on_step_detail(self, action: int, board_id: int, step: str, target) -> None:
        """详细页点了「跳转」：去这一步，或去某个盒子 / 某一格。

        ``action`` 2 是点了格位（``target`` = 盒子 id, 行, 列），1 是点了盒名
        （``target`` = 盒子 id, -1, -1）或直接「跳转到这一步」。
        """
        self.home.select_board(board_id)
        if action == 2 and target:
            box_id, row, col = target
            if row >= 0 and col >= 0:
                self._goto_cell(int(box_id), int(row), int(col))
                return
            step = "box:" + str(int(box_id))
        self._goto_step(board_id, step)

    def _goto_step(self, board_id: int, step: str) -> None:
        """首页某一步的「↗」：切到对应页面。

        * ``prepare``（备料）：先把这块板的 BOM **自动导入**并跑一次分析，
          没有 BOM 行的档案不跳（只提示一句），免得跳过去是一张空表；
        * ``box:<id>`` 是点了元件盒的盒名：切到库位图并把那个盒子选出来。
        """
        if step.startswith("box:"):
            try:
                box_id = int(step.split(":", 1)[1])
            except ValueError:
                return
            self.tabs.setCurrentWidget(self.map)
            self.map.refresh(select_id=box_id)
            return
        name = STEP_TARGETS.get(step)
        if not name:
            return
        page = getattr(self, name, None)
        if page is None:
            return
        if page is self.weld and not self._weld_available:
            self._show_status(
                control.weld_message() or "焊接辅助已暂停使用，其他功能不受影响。"
            )
            return
        if page is self.bom and board_id:
            if not self._open_bom_for_board(int(board_id), step):
                return
        self.home.select_board(board_id)
        self.tabs.setCurrentWidget(page)
        if page is self.map:
            self._reload_map()

    def _open_bom_for_board(self, board_id: int, step: str) -> bool:
        """首页跳到备料：把这块板自动导入（不弹「要不要替换」）再跑分析。"""
        board = self.store.bom_board(int(board_id))
        if board is None:
            return False
        qty = assembly.board_qty(self.store.bom_board_assembly(board.id))
        if self.bom.load_for_home(board.id, qty):
            self._show_status(f"已把「{board.name}」导入备料，按 {qty} 块跑了一次分析")
            return True
        # 没有父件/子件行（只存了焊接位号）：告诉用户为什么没导进来
        title = assembly.STEP_TITLES.get(step, "备料")
        self._show_status(
            f"「{board.name}」里没有父件/子件/用量，没法在「{title}」页分析；"
            "它只有焊接位号，去焊接页看它要焊什么"
        )
        return False

    def _on_data_changed(self) -> None:
        # 首页要现算齐套和元件盒（走一次库存匹配），只在它露在眼前时才算：
        # 在库位图里连点几十个格子不该每次都重算一遍。切回首页时补算（见 _sync_nav）。
        if self.tabs.currentWidget() is self.home:
            self.home.refresh()
            self._home_dirty = False
        else:
            self._home_dirty = True
        self.inventory.refresh()
        self.stock_log.refresh()
        self.bom.refresh()
        self.weld.refresh_stock()
        self.pending.refresh()
        self._status_timer.stop()
        self.msg_label.clear()
        self._update_status()

    def _update_status(self) -> None:
        stats = self.store.stats()
        text = (
            f"盒子 {stats['boxes']} 个 · 有料格位 {stats['filled']} 个 · "
            f"物料 {stats['parts']} 种"
        )
        self.stats_label.setText(text)
        self.stats_label.setToolTip(f"数据库：{self.store.path}")

    # ---------------- 文件 ----------------
    def _export_inventory(self) -> None:
        rows = self.store.search("")
        path, _ = QFileDialog.getSaveFileName(
            self, "导出库存", "库存明细.csv", "CSV (*.csv)"
        )
        if not path:
            return
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(["料号", "名称", "数量", "单位", "盒子", "格位", "序号", "备注"])
        for slot in rows:
            writer.writerow(
                [
                    slot.pn,
                    slot.name,
                    fmt_qty(slot.qty),
                    slot.unit,
                    slot.box,
                    slot.label,
                    slot.number,
                    slot.note,
                ]
            )
        try:
            Path(path).write_text(buffer.getvalue(), encoding="utf-8-sig")
        except OSError as exc:
            QMessageBox.warning(self, "导出失败", str(exc))

    def _open_data_dir(self) -> None:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.store.path.parent.resolve())))
