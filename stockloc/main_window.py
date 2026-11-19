"""主窗口：三个页签 + 状态栏。"""

from __future__ import annotations

import csv
import io
from pathlib import Path

from PySide6.QtCore import Qt, QThreadPool, QTimer
from PySide6.QtGui import QAction, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QTabWidget,
    QWidget,
)

from .dav.config import DavSettings, clear_credentials, load_settings
from .dialogs import BoxDialog
from .store import Store, fmt_qty
from .ui.bom_page import BomPage
from .ui.inventory_page import InventoryPage
from .ui.log_page import StockLogPage
from .ui.map_page import MapPage
from .ui.mobile_dialog import autostart_mobile, show_mobile_dialog
from .ui.online_page import OnlinePage
from .ui.pending_page import PendingPage
from .ui.printer_link import PrinterLinkWidget
from .ui.stock_in_page import StockInPage
from .ui.tour import TourController, already_seen, mark_seen
from .ui.weld_page import WeldPage

HELP_HTML = """
<h3>三步用起来</h3>
<ol>
<li><b>建盒子</b>：库位图 → 新建盒子。56 格盒：7 行 × 8 列、分 2 区，编号 1-1…2-28；
    28 格盒：7 行 × 4 列或 4 行 × 7 列，编号 1…28。建盒子时填单格实际尺寸（默认 2.5 × 2.2 cm = 25 × 22 mm），
    没有照片时格子图会按这个比例画；格子数以盒子实际印刷的编号为准，对不上就点「交换行列」。</li>
<li><b>拍照/识图</b>：把照片直接拖进库位图，选「新建盒子」或「覆盖当前」；也可以 ⋯ → 更换照片。导入后先自动找盒子四角、拉直、裁到盒子，并按行列转正 90°；原始照片副本删除，只留纠正后的图，识图只读盒子里的格子，盒子外的标签不会读。顶部有两个识图按钮：<b>离线识图</b>用本地系统 OCR（Windows OCR / macOS Vision），<b>AI 识图</b>把纠正后的整张照片发给视觉模型读每格元件值；左边「思考:关/低/高」控制 AI 思考量，关最省 token，复杂/模糊标签用低或高。类型按立创商城元器件目录的 33 个大类分「大类 / 小类」，小类存库、大类自动显示；格位对话框点名称会打开两级分类面板：左侧选择商城导航组，右侧按大类分区显示小类，不会一次展开全部小类；连接器会按标签系列/结构词本地校正（FPC→FFC / FPC连接器、Type-C→USB连接器、MX1.25胶壳→胶壳(...)、压接端子→胶壳端子、2.54母座→排母）；料号/显示名会保留公母口、立贴/卧贴、超短长度（如 `TypeC 6Pin 母口 超短 5.1mm`），类型仍是对应立创小类。模型把 6pin 线对板猜成 USB 会被覆盖，只有针数/分不清时归「连接器」，不硬猜具体小类。优先用标签上写的具体类型并归到实际小类（可调电阻 / 电位器、触摸芯片、DC-DC电源芯片、线性稳压器(LDO)、场效应管(MOSFET)等；触摸芯片/NTC/PTC/光敏电阻在「传感器」，压敏电阻在「TVS / 保险丝 / 板级保护」）；只有型号的芯片会再批量查一次类型。分不清具体小类的旧泛称保留原名，不硬塞具体小类。AI 配置在「设置 → AI 识图…」或顶部「AI 设置」；确认页逐格对照实图后再写入，表格分「大类 / 小类」两列，小类点击打开与格位对话框相同的两级分类面板，大类自动跟着变，只有选「其他」时才输入自定义名称（可拖选多格批量填入文本、点小类列一次套用、勾选框一次勾上/取消所选行、Delete 清空所选格），并可查看完整 AI 原文；AI 请求中会实时显示思考过程（灰色引用块）和排版好的结果（完整原文可点「查看 AI 原文」），失败弹窗显示完整返回；第一次返回被截断、为空或没有 cells 时会自动用「关思考 + 短提示」重试一次。盒子格位顺序被打乱时点顶部「AI 重排」：AI 按照片把每条格位数据对回正确格位，跑完先弹对照表（原格位 / 照片上的标签 / 新格位），勾选确认后才写入；没对上的保持原位，移动后可 Ctrl+Z 撤销。没找到盒子边缘时才需要手动对格；⋯ →「自动纠正照片…」可对已有照片重做，「四角对格…」手动微调；纠正后上下反了用「照片转 180°（方向反了）」翻回来。识图确认后不想留照片就点顶部「删除图片」按钮（没有图片时灰色不可用），格位数据保留，删除后按单格实际尺寸横平竖直显示；也可以从「⋯ → 删除图片（只留格子）」删除。识图只给建议，手写/反光可能错。
    单击选中、双击打开格子录料号/数量；拖拽移动整格，Ctrl+X/C/V 剪切/复制/粘贴，Delete 删除，Ctrl+Z/Y 撤销/重做。方向键移动，回车打开，保存后自动跳下一格。滚轮缩放，中键拖动平移；⋯ → 重置缩放。</li>
<li><b>查 / 算</b>：库存查询页搜料号或格位；BOM 分析页导入父件-子件-用量的表，
    设投入数量后运行：上半是已匹配（有位置/库存）的料，下半是需要采购（无位置或库存为 0）的料；
    按电阻、电容、芯片、连接器、其他分组，组可展开，电阻/电容先按封装再按值升序。采购行可以打勾标记待入库。
    右上「采购单…」按需求 − 库存列出所有缺口（含部分缺料），可搜索、按状态/分组筛选、点表头排序；可补 C 编号、改采购数，点「自动匹配 C 编号」按性能筛候选再按采购数量取最低价；右键批量勾选或打开链接，复制 Tab 两列的立创下单清单或导出 CSV，勾选行还能按采购数加入待入库。
    表格很乱时在导入窗口点「AI 解析」，让 AI 整理成完整字段；电阻/电容写成「值-封装」（如 10K-0603），
    分析会按封装匹配库存。到货后在「入库」页导入立创/淘宝订单，AI 解析后勾选需要入库的料，
    点「加入待入库」，再双击库位图格子保存入库。</li>
</ol>
<p><b>BOM 格式</b>：每行「父件, 子件, 用量」，支持多层；也可以两列「料号, 数量」，
父件填在导入窗口里。Excel / CSV 可直接读取。电阻/电容建议带封装后缀，避免 0603 和 0805 互相顶用。
AI 解析还会补名称、封装、耐压、电容介质（C0G/X7R）、精度、立创编号、淘宝链接和特殊备注；
后四列可空，导入时写入料号档案。</p>
<p><b>入库 / 待入库</b>：入库页导入立创/淘宝订单，AI 解析料号、封装、数量、C0G/X7R、精度、立创编号和淘宝链接；勾选后加入待入库，数量一起带过去。结果表和待入库表分「大类 / 小类」两列（存小类，点小类列弹两级分类面板，多选行后一次套用），可拖选多格批量改：打字/双击/F2 编辑后回车或 Tab 填入所选格，点勾选框一次勾上/取消所选行，Delete 清空所选格。待入库页汇总所有待入库料，可搜索、直接修改信息/数量（改完点「保存修改」）、取消待入库；双击淘宝链接或立创编号打开对应网页，链接和编号按 F2 编辑；去库位图双击格子后数量自动填入，保存后自动移除。</p>
<p><b>立创在线 / 焊接</b>：软件内嵌嘉立创在线编辑器（pro.lceda.cn），在「立创在线」页扫码登录、打开 PCB；再在原生「工具 → 焊接辅助工具 → 导出 → 离线 Html」。程序会自动接收下载的 HTML，切到「焊接」页，在「已焊接」勾选框旁加上「元件位置」列，并把顶层位号、底层位号移到表格最后。页面仍是立创原生界面（3D/简图、已焊接勾选、搜索、顶层/底层）；按参数+封装（阻容）或型号（芯片）匹配本机库存，所有匹配库位和盒子都列在格子里，并显示「用量 N」；双击库位跳到库位图并选中格子；鼠标停在某个库位上会浮出盒子缩略图并只高亮这一个格位，图下显示它的详情（名称、封装、耐压、立创编号等），多个库位各自独立；未匹配显示「—」。元件位置列不会超出格子。勾选「已焊接」会按用量自动扣匹配库位库存，取消勾选恢复；库存为 0 或不足时允许扣成负数。焊接页在 Windows 默认用 Edge 内核（qtwebview2/WebView2）、macOS 用 Qt WebEngine 内嵌渲染，3D 绘图走 GPU；没有 qtwebview2 时自动退回 Qt 内嵌页（3D 无 GPU 加速，板子大时会卡）。也可以手动导出 HTML 后点「打开立创焊接 HTML…」。</p>
<p><b>标签</b>：格子对话框右侧直接显示标签预览，点「打印」直接打；连接可选蓝牙（BLE）或 USB，打印机、分辨率、偏移、间隙和份数在「打印设置…」里设置并记住。默认 20×15mm。长料号会自动折行；封装和耐压同一行印；料号档案有立创编号时在规格下方印 `立创 Cxxxxx`。
封装/耐压留空不印；右下角按立创常见分类印短角标（贴片电阻 / MLCC / NTC / ECAP / 肖特基 / TVS / MOS / DCDC / LDO / OPAMP / SENSOR / BUZZER…）。</p>
<p><b>连接</b>：窗口右上角可以选择蓝牙或 USB，显示已连接/未连接；可在那里点「连接 / 断开」。</p>
<p><b>变动记录</b>：格位数量或料号变动都记一笔（入库录入、编辑格位、焊接扣减/恢复、删格、换料号），相邻 60 秒内的记录合并为「一次」，每次默认收起成一行汇总，双击展开看明细。选中整行（或展开后多选几条）点「撤销选中」，这些记录所在批次的格位会改回变动前的状态：新增的删掉，删掉的连规格/备注一起恢复；之后又被改过的格位会跳过。纯移动格位不记，仍用库位图的 Ctrl+Z。</p>
<p><b>快捷</b>：Ctrl+F 聚焦搜索；双击结果跳到对应格子。</p>
"""


_AUTO_CHECK_WORKERS: set = set()


class MainWindow(QMainWindow):
    def __init__(self, store: Store, dav_settings: DavSettings | None = None):
        super().__init__()
        self.store = store
        self.dav_settings = dav_settings or load_settings()
        self._sync_job = None
        self._sync_running = False
        self._sync_gen = 0
        self._sync_note = ""
        self.setWindowTitle("库位与 BOM 分析")
        self.resize(1360, 860)
        self.setMinimumSize(1080, 700)

        self.inventory = InventoryPage(store)
        self.map = MapPage(store)
        self.stock_log = StockLogPage(store)
        self.bom = BomPage(store)
        self.online = OnlinePage(store)
        self.weld = WeldPage(store)
        self.stock_in = StockInPage(store)
        self.pending = PendingPage(store)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(self.inventory, "库存查询")
        self.tabs.addTab(self.map, "库位图")
        self.tabs.addTab(self.stock_log, "变动记录")
        self.tabs.addTab(self.bom, "BOM 分析")
        self.tabs.addTab(self.online, "立创在线")
        self.tabs.addTab(self.weld, "焊接")
        self.tabs.addTab(self.stock_in, "入库")
        self.tabs.addTab(self.pending, "待入库")
        self.setCentralWidget(self.tabs)

        # 右上角（截图红框）：蓝牙 / USB 连接状态和连接/断开 + 本页引导教程。
        self.link_widget = PrinterLinkWidget(self)
        corner = QWidget()
        corner_l = QHBoxLayout(corner)
        corner_l.setContentsMargins(0, 0, 0, 0)
        corner_l.setSpacing(8)
        tour_btn = QPushButton("教程")
        tour_btn.setToolTip("本页引导教程：逐个高亮提示怎么用")
        tour_btn.clicked.connect(self._tour_current)
        corner_l.addWidget(tour_btn)
        corner_l.addWidget(self.link_widget)
        self.tabs.setCornerWidget(corner, Qt.TopRightCorner)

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

        self._tour = TourController(self)
        self._build_menu()
        self.account_label = QLabel("")
        self.account_label.setObjectName("hint")
        self.statusBar().addPermanentWidget(self.account_label)
        self._update_status()
        self._refresh_account_label()

        if not store.boxes():
            self.tabs.setCurrentWidget(self.map)

        # 手机访问：上次开关是开的就在窗口显示后自动监听，不拖慢启动、失败不弹窗。
        # 排在引导教程弹窗之前，免得有模态框挡着迟迟起不来。
        QTimer.singleShot(0, self._autostart_mobile)
        # 登录成功后自动同步一次：远端有变化时主窗口直接刷新。
        QTimer.singleShot(0, self._auto_sync)

        self.tabs.currentChanged.connect(self._maybe_tour)
        QTimer.singleShot(0, lambda: self._maybe_tour(self.tabs.currentIndex()))

        # 启动 5 秒后静默检查一次更新：失败不提示，只有手动检查才报错。
        QTimer.singleShot(5000, self._auto_check_update)

        QShortcut(QKeySequence.Find, self, activated=self._focus_search)

    def _autostart_mobile(self) -> None:
        """按上次保存的开关状态恢复手机访问监听，结果只写在状态栏。"""
        text, error = autostart_mobile(self.store)
        if text:
            # 失败那条一直留着，直到下一次数据变动刷新状态栏。
            self.statusBar().showMessage(text, 0 if error else 8000)

    def _build_menu(self) -> None:
        file_menu = self.menuBar().addMenu("文件")

        export = QAction("导出库存 CSV…", self)
        export.triggered.connect(self._export_inventory)
        file_menu.addAction(export)

        open_dir = QAction("打开数据文件夹", self)
        open_dir.triggered.connect(self._open_data_dir)
        file_menu.addAction(open_dir)

        file_menu.addSeparator()
        quit_action = QAction("退出", self)
        quit_action.setShortcut(QKeySequence.Quit)
        quit_action.triggered.connect(self.close)
        file_menu.addAction(quit_action)

        box_menu = self.menuBar().addMenu("盒子")
        new_box = QAction("新建盒子…", self)
        new_box.triggered.connect(self._new_box)
        box_menu.addAction(new_box)

        settings_menu = self.menuBar().addMenu("设置")
        ai_action = QAction("AI 识图…", self)
        ai_action.triggered.connect(self._ai_settings)
        settings_menu.addAction(ai_action)

        mobile_action = QAction("手机访问…", self)
        mobile_action.triggered.connect(lambda: show_mobile_dialog(self))
        settings_menu.addAction(mobile_action)

        login_action = QAction("登录并同步…", self)
        login_action.triggered.connect(self._login_and_sync)
        settings_menu.addAction(login_action)

        sync_action = QAction("多设备同步…", self)
        sync_action.triggered.connect(self._sync_settings)
        settings_menu.addAction(sync_action)

        settings_menu.addSeparator()
        logout_action = QAction("退出登录…", self)
        logout_action.triggered.connect(self._logout)
        settings_menu.addAction(logout_action)

        help_menu = self.menuBar().addMenu("帮助")
        tour_all = QAction("引导教程（按操作顺序）", self)
        tour_all.triggered.connect(self._tour.start_full)
        help_menu.addAction(tour_all)

        tour_page = QAction("本页引导教程", self)
        tour_page.triggered.connect(self._tour_current)
        help_menu.addAction(tour_page)
        help_menu.addSeparator()

        help_action = QAction("使用说明", self)
        help_action.triggered.connect(
            lambda: QMessageBox.information(self, "使用说明", HELP_HTML)
        )
        help_menu.addAction(help_action)

        help_menu.addSeparator()
        update_action = QAction("检查更新…", self)
        update_action.setToolTip("从 Gitee 检查新版本并下载安装包")
        update_action.triggered.connect(self._check_update)
        help_menu.addAction(update_action)
        self.update_action = update_action

    def _check_update(self) -> None:
        from .ui.update_dialog import UpdateDialog

        UpdateDialog(self).exec()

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

    # ---------------- 槽 ----------------
    def _tour_current(self) -> None:
        self._tour.start_page(self.tabs.currentWidget())

    def _maybe_tour(self, index: int) -> None:
        """页面第一次打开时逐页提示，问要不要看引导教程（每页只问一次）。"""
        page = self.tabs.widget(index)
        if page is None or self._tour.active:
            return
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
        name, rows, cols, note, blocks, cell_w, cell_h = dlg.values()
        try:
            box_id = self.store.add_box(
                name, rows, cols, note, blocks, cell_w, cell_h
            )
        except ValueError as exc:
            QMessageBox.warning(self, "无法创建", str(exc))
            return
        self.map.refresh(select_id=box_id)
        self._on_data_changed()

    def _ai_settings(self) -> None:
        from .ui.ai_settings import AISettingsDialog

        AISettingsDialog(self).exec()

    def _sync_settings(self) -> None:
        """多设备同步面板：第一次打开时把「远端有变化」接回主窗口刷新。"""
        from .ui.sync_dialog import show_sync_dialog

        dialog = show_sync_dialog(self)
        if not getattr(self, "_sync_wired", False):
            dialog.dataChanged.connect(self._on_data_changed)
            dialog.dataChanged.connect(self._reload_map)
            dialog.settingsSaved.connect(self._on_dav_settings_saved)
            self._sync_wired = True

    # ---------------- 登录态 / 同步 ----------------
    def _refresh_account_label(self) -> None:
        settings = self.dav_settings
        if settings.local_only or not settings.enabled:
            self.account_label.setText("本机模式（未同步）")
            self.account_label.setToolTip(
                "没有登录 WebDAV，库存只保存在本机；"
                "「设置 → 登录并同步…」可随时启用跨设备同步。"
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
            return
        settings = dialog.result_settings()
        if settings is None:
            return
        self.dav_settings = settings
        self._sync_note = ""
        self._refresh_account_label()
        self._start_sync(settings)

    def _logout(self) -> None:
        """清凭据并回到登录窗；本地库存库原样保留。"""
        if (
            QMessageBox.question(
                self,
                "退出登录",
                "退出登录会清除本机保存的 WebDAV 密码，并回到登录界面。\n"
                f"本地库存库不会被删除，数据仍在：\n{self.store.path}\n\n继续退出登录？",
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
        self._start_sync(self.dav_settings)

    def closeEvent(self, event) -> None:
        if self._sync_job is not None:
            self._sync_job.cancel()
        super().closeEvent(event)

    def _reload_map(self) -> None:
        box = self.map.current_box()
        self.map.refresh(select_id=box.id if box else None)

    def _goto_cell(self, box_id: int, row: int, col: int) -> None:
        self.tabs.setCurrentWidget(self.map)
        self.map.focus_cell(box_id, row, col)
        self.raise_()
        self.activateWindow()

    def _open_weld_html(self, path: str) -> None:
        self.tabs.setCurrentWidget(self.weld)
        self.weld.open_path(path)

    def _on_data_changed(self) -> None:
        self.inventory.refresh()
        self.stock_log.refresh()
        self.bom.refresh()
        self.weld.refresh_stock()
        self.pending.refresh()
        self._update_status()

    def _update_status(self) -> None:
        stats = self.store.stats()
        text = (
            f"数据库 {self.store.path}　·　盒子 {stats['boxes']} 个　·　"
            f"有料格位 {stats['filled']} 个　·　物料 {stats['parts']} 种"
        )
        self.statusBar().showMessage(text)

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
