"""引导点击教程：逐页高亮控件，按操作顺序一步步提示怎么用。

用法：
    controller = TourController(main_window)
    controller.start_page(page)   # 本页教程
    controller.start_full()       # 全部页面按操作顺序连着走

每一步高亮一个控件并给出提示；「点击」步要求用户点高亮区域才进下一步
（点高亮区域只是确认会用，不会真的触发按钮动作），也可以直接点「下一步」。
控件引用都用 _w() 容错取，界面改名时退化为整页提示而不是报错。
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QSettings, Qt, QTimer
from PySide6.QtGui import QColor, QKeyEvent, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .shortcuts import keys

_CARD_STYLE = """
QFrame#tourCard { background: #232833; border-radius: 12px; }
QLabel#tourTitle { color: #9db8ff; font-weight: bold; font-size: 14px; }
QLabel#tourText { color: #e8ecf4; font-size: 13px; }
QLabel#tourHint { color: #8ea6d8; font-size: 12px; }
QPushButton { padding: 6px 14px; border-radius: 6px; background: #3a4356;
               color: #e8ecf4; border: none; }
QPushButton:hover { background: #4a5570; }
QPushButton#tourNext { background: #3b6fd4; color: #ffffff; font-weight: bold; }
QPushButton#tourNext:hover { background: #4a80e8; }
QPushButton:disabled { color: #7a8296; background: #2c323e; }
"""


@dataclass
class TourStep:
    page: QWidget           # 所属页面（也是切换页签的目标）
    target: QWidget | None  # 高亮控件；None 表示整页说明
    text: str               # 这一步的提示
    click: bool = False     # True：提示用户点击高亮区域继续


def _w(page, *names: str) -> QWidget | None:
    """按候选属性名取控件；都不存在时返回 None（整页说明）。

    名字里带点（``panel.library_btn``）就逐层取，方便页里套面板的控件。
    """
    for name in names:
        widget = page
        for part in name.split("."):
            widget = getattr(widget, part, None)
            if widget is None:
                break
        if widget is not None:
            return widget
    return None


def _settings() -> QSettings:
    return QSettings("stockloc", "tour")


# 页签改过名的页面：教程「已看过」的标记还留在旧名字下面，认回来免得又问一次。
RENAMED_PAGES = {"备料": "BOM 分析"}


def already_seen(page_name: str) -> bool:
    keys = [page_name]
    old = RENAMED_PAGES.get(page_name)
    if old:
        keys.append(old)
    return any(bool(_settings().value(f"seen/{key}", False, bool)) for key in keys)


def mark_seen(page_name: str) -> None:
    s = _settings()
    s.setValue(f"seen/{page_name}", True)
    old = RENAMED_PAGES.get(page_name)
    if old:  # 旧名字也记上：万一回退版本，别又弹一遍
        s.setValue(f"seen/{old}", True)
    s.sync()


class TourCard(QFrame):
    """教程卡片：空白处的点击自己消化掉，不透给遮罩层。"""

    def mousePressEvent(self, event) -> None:  # noqa: N802
        event.accept()


class TourOverlay(QWidget):
    """盖住主窗口的半透明遮罩 + 高亮挖洞 + 提示卡片。

    遮罩是独立的无边框半透明顶层窗口（parent 仍指向主窗口），不是主窗口的子控件：
    Windows 上焊接页/立创在线页嵌的是原生子窗口（WebView2），原生子窗口永远画在
    Qt 兄弟控件之上、还会吞掉那块区域的鼠标。遮罩若是子控件，卡片落到那片区域
    就会被盖住、点不到。做成 owned 顶层窗口后，原生子窗口盖不住它；parent 指向
    主窗口让它跟着主窗口走，也不会浮到别的程序上面。
    """

    def __init__(self, win: QWidget, controller: "TourController") -> None:
        # Qt.Tool：不进任务栏、不进 Alt+Tab，只浮在 parent 之上（不全局置顶）。
        # 不用 WindowStaysOnTopHint，否会盖到别的程序上。
        flags = Qt.Tool | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint
        super().__init__(win, flags)
        self._win = win
        self._controller = controller
        self._step: TourStep | None = None
        self._spot = QRect()
        self._hidden_by_minimize = False
        self.setStyleSheet(_CARD_STYLE)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFocusPolicy(Qt.StrongFocus)
        win.installEventFilter(self)

        self.card = TourCard(self)
        self.card.setObjectName("tourCard")
        self.card.setFixedWidth(420)
        self.title = QLabel(self.card)
        self.title.setObjectName("tourTitle")
        self.text = QLabel(self.card)
        self.text.setObjectName("tourText")
        self.text.setWordWrap(True)
        self.text.setFixedWidth(388)
        self.hint = QLabel(self.card)
        self.hint.setObjectName("tourHint")

        self.prev_btn = QPushButton("上一步", self.card)
        self.next_btn = QPushButton("下一步", self.card)
        self.next_btn.setObjectName("tourNext")
        self.skip_btn = QPushButton("跳过教程", self.card)
        self.prev_btn.clicked.connect(self._controller.prev)
        self.next_btn.clicked.connect(self._controller.next)
        self.skip_btn.clicked.connect(self._controller.skip)

        card_l = QVBoxLayout(self.card)
        card_l.setContentsMargins(16, 14, 16, 14)
        card_l.setSpacing(8)
        card_l.addWidget(self.title)
        card_l.addWidget(self.text)
        card_l.addWidget(self.hint)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addWidget(self.prev_btn)
        buttons.addStretch(1)
        buttons.addWidget(self.skip_btn)
        buttons.addWidget(self.next_btn)
        card_l.addLayout(buttons)

    # ---------------- 展示一步 ----------------
    def show_step(self, step: TourStep, index: int, total: int, page_name: str) -> None:
        self._step = step
        self.title.setText(f"{page_name}　第 {index + 1} / {total} 步")
        self.text.setText(step.text)
        self.hint.setText("点击高亮区域继续" if step.click else "")
        self.prev_btn.setEnabled(index > 0)
        self._align()
        self.show()
        self._raise_and_focus()
        # 切页后布局可能刚算完，下一轮事件循环里再校正一次位置
        QTimer.singleShot(0, self._refresh)

    def _ensure_owner(self) -> None:
        """遮罩的 owner 必须始终是当前主窗口，否则它会浮不到主窗口之上。

        主窗口的原生句柄会被重建（立创在线页创建 Qt WebEngine 视图时就发生），
        这时遮罩的 transientParent 指向已销毁的旧窗口，平台层直接把它清空——
        遮罩于是变成没人管的普通窗口，被主窗口整个盖住，卡片和按钮都点不到。
        所以每次对齐/显示都补挂一次。
        """
        wh = self.windowHandle()
        win_wh = self._win.windowHandle()
        if wh is not None and win_wh is not None:
            if wh.transientParent() is not win_wh:
                wh.setTransientParent(win_wh)

    def _align(self) -> None:
        """贴合主窗口客户区并重算高亮/卡片位置。

        遮罩现在是顶层窗口，geometry 一律是屏幕全局坐标（主窗口客户区的全局矩形）。
        """
        self._ensure_owner()
        self.setGeometry(self._win.geometry())
        self._update_spot()
        self._place_card()

    def _raise_and_focus(self) -> None:
        """置顶到主窗口之上并拿键盘焦点（Esc / 方向键才有效）。"""
        self._ensure_owner()
        self.raise_()
        self.activateWindow()
        self.setFocus(Qt.OtherFocusReason)
        # 顶层 Tool 窗口在 Windows 上常常抢不到前台，键盘会落到主窗口，
        # 所以再挂一个应用级过滤器兜底（只在教程显示期间挂着，别拖慢平时操作）。
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

    def _detach_app_filter(self) -> None:
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)

    def _refresh(self) -> None:
        if not self.isVisible():
            return
        self._align()
        self.update()

    def close_overlay(self) -> None:
        """教程结束：隐藏遮罩，把键盘焦点还给主窗口。"""
        self._step = None
        self._hidden_by_minimize = False
        self._detach_app_filter()
        self.hide()
        self._win.activateWindow()

    def _sync_visibility(self) -> None:
        """主窗口最小化时遮罩跟着隐藏，恢复时再放回来（教程还没结束时）。"""
        if self._win.isMinimized():
            if self.isVisible():
                self._hidden_by_minimize = True
                self._detach_app_filter()
                self.hide()
            return
        if self._hidden_by_minimize:
            self._hidden_by_minimize = False
            if self._step is not None:
                self._align()
                self.show()
                self._raise_and_focus()

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.KeyPress and self.isVisible() and self._step is not None:
            # 遮罩是独立顶层窗口，Windows 上 activateWindow() 不一定真把前台给它
            # （点完「教程」后前台仍是主窗口），键盘就会落到主窗口里、Esc 和方向键
            # 全失灵。所以在应用层兜一次键；前台是别的弹窗时不抢。
            active = QApplication.activeWindow()
            if active is None or active is self._win or active is self:
                if self._handle_key(event):
                    return True
        if obj is self._win:
            etype = event.type()
            if etype in (QEvent.Resize, QEvent.Move, QEvent.Show):
                self._sync_visibility()
                if self.isVisible():
                    self._align()
            elif etype == QEvent.WindowStateChange:
                self._sync_visibility()
            elif etype == QEvent.WinIdChange:
                # 主窗口原生句柄换新（WebEngine 建视图时会），等事件循环下一轮再挂 owner
                QTimer.singleShot(0, self._on_win_id_change)
        return super().eventFilter(obj, event)

    def _handle_key(self, event: QKeyEvent) -> bool:
        """处理教程快捷键；返回 True 表示这个键已消化。"""
        key = event.key()
        if key == Qt.Key_Escape:
            self._controller.skip()
        elif key in (Qt.Key_Right, Qt.Key_Space, Qt.Key_Return):
            self._controller.next()
        elif key == Qt.Key_Left:
            self._controller.prev()
        else:
            return False
        return True

    def _on_win_id_change(self) -> None:
        if self.isVisible() and self._step is not None:
            self._align()
            self._raise_and_focus()

    def _update_spot(self) -> None:
        """把高亮框对准目标控件实际可见的部分：沿父链逐层裁切，
        滚动出视口、被遮住的区域不进框（纯几何计算，不依赖绘制状态）。

        坐标一律用 mapToGlobal/mapFromGlobal 换算——QWidget.mapTo(非祖先控件)
        在 PySide 上会退回全局坐标，窗口不在屏幕原点时整个框会偏移。
        遮罩是顶层窗口时 mapFromGlobal 同样成立（全局坐标减窗口位置），不要改成 mapTo：
        目标控件已不是遮罩的子控件，mapTo 会直接退化成全局坐标，框会整体偏移。
        """
        target = self._step.target if self._step else None
        if target is None or not target.isVisible():
            self._spot = QRect()
            return
        top_left = self.mapFromGlobal(target.mapToGlobal(QPoint(0, 0)))
        spot = QRect(top_left, target.size())
        ancestor = target.parentWidget()
        while ancestor is not None and ancestor is not self:
            anc_tl = self.mapFromGlobal(ancestor.mapToGlobal(QPoint(0, 0)))
            spot = spot.intersected(QRect(anc_tl, ancestor.size()))
            ancestor = ancestor.parentWidget()
        self._spot = QRect() if spot.isEmpty() else spot

    def _place_card(self) -> None:
        margin = 16
        self.card.adjustSize()
        card_w = self.card.width()
        card_h = self.card.height()
        if self._spot.isValid():
            x = min(max(self._spot.left(), margin),
                    max(margin, self.width() - card_w - margin))
            if self._spot.bottom() + 12 + card_h <= self.height() - margin:
                y = self._spot.bottom() + 12
            else:
                y = max(margin, self._spot.top() - 12 - card_h)
        else:
            x = max(margin, (self.width() - card_w) // 2)
            y = max(margin, (self.height() - card_h) // 2)
        # 卡片（含「下一步」按钮）必须完整落在遮罩窗口内，否则点不到
        max_x = max(margin, self.width() - card_w - margin)
        max_y = max(margin, self.height() - card_h - margin)
        self.card.move(min(max(x, margin), max_x), min(max(y, margin), max_y))

    # ---------------- 绘制 ----------------
    def paintEvent(self, event) -> None:  # noqa: N802
        self._update_spot()  # 每次绘制都按最新位置框，绝不框偏
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        hole = QPainterPath()
        hole.addRect(self.rect().x(), self.rect().y(),
                     self.rect().width(), self.rect().height())
        spot = QPainterPath()
        if self._spot.isValid():
            spot.addRoundedRect(self._spot.x() - 4, self._spot.y() - 4,
                                self._spot.width() + 8, self._spot.height() + 8,
                                8, 8)
            hole = hole.subtracted(spot)
        painter.fillPath(hole, QColor(12, 16, 24, 155))
        if self._spot.isValid():
            # 高亮区要看得见下面的实时画面，但 alpha 不能留 0：Windows 把全透明像素
            # 当成「点穿」，鼠标会落到下面的原生 WebView2 上，点高亮区就没反应了。
            # alpha=1 肉眼看不出来，却保证点击仍然落在遮罩上。
            painter.fillPath(spot, QColor(0, 0, 0, 1))
            painter.setPen(QPen(QColor("#4f8cff"), 2.5))
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(self._spot.x() - 4, self._spot.y() - 4,
                                    self._spot.width() + 8, self._spot.height() + 8,
                                    8, 8)
        painter.end()

    # ---------------- 交互 ----------------
    def mousePressEvent(self, event) -> None:  # noqa: N802
        if not self._spot.isValid() or self._spot.contains(
            event.position().toPoint()
        ):
            self._controller.next()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if not self._handle_key(event):
            super().keyPressEvent(event)


class TourController(QObject):
    """管理教程步骤：整页教程或按操作顺序的完整教程。"""

    def __init__(self, win) -> None:
        super().__init__(win)
        self.win = win
        self._tours = build_tours(win)
        self._steps: list[TourStep] = []
        self._index = 0
        self._overlay: TourOverlay | None = None

    @property
    def active(self) -> bool:
        return self._overlay is not None and self._overlay.isVisible()

    def start_page(self, page: QWidget) -> None:
        for target_page, steps in self._tours:
            if target_page is page:
                self._start(steps)
                return

    def has_steps(self, page: QWidget) -> bool:
        """这一页有没有教程步骤；设置页这种纯配置页不弹「要不要看教程」。"""
        return any(target is page and steps for target, steps in self._tours)

    def start_full(self) -> None:
        self._start([s for _, steps in self._tours for s in steps])

    def next(self) -> None:
        if not self._steps:
            return
        if self._index + 1 >= len(self._steps):
            self.finish()
        else:
            self._index += 1
            self._show()

    def prev(self) -> None:
        if self._steps and self._index > 0:
            self._index -= 1
            self._show()

    def skip(self) -> None:
        self.finish()

    def finish(self) -> None:
        self._steps = []
        self._index = 0
        if self._overlay is not None:
            self._overlay.close_overlay()

    # ---------------- 内部 ----------------
    def _start(self, steps: list[TourStep]) -> None:
        # 被全局开关摘掉的页（例如停用后的「焊接」）不参与教程，否则会切到空白页。
        steps = [step for step in steps if self.win.tabs.indexOf(step.page) >= 0]
        if not steps:
            return
        self._steps = steps
        self._index = 0
        if self._overlay is None:
            self._overlay = TourOverlay(self.win, self)
        self._show()

    def _show(self) -> None:
        step = self._steps[self._index]
        if self.win.tabs.indexOf(step.page) < 0:  # 教程进行中这一步的页被摘掉了
            self.finish()
            return
        if self.win.tabs.currentWidget() is not step.page:
            self.win.tabs.setCurrentWidget(step.page)
        index = self.win.tabs.indexOf(step.page)
        page_name = self.win.tabs.tabText(index) if index >= 0 else ""
        mark_seen(page_name)
        self._overlay.show_step(step, self._index, len(self._steps), page_name)


def build_tours(win) -> list[tuple[QWidget, list[TourStep]]]:
    """按操作顺序返回每页的教程步骤。

    顺序：首页（一块板从备料到焊完）→ 库位图（建盒子/识图）→ 库存查询 → 备料
          → 待购买 → 购买订单入库 → 待入库 → 立创在线 → 焊接 → 变动记录。
    """
    home = win.home
    m = win.map
    inv = win.inventory
    bom = win.bom
    buy = win.buy
    si = win.stock_in
    pend = win.pending
    on = win.online
    weld = win.weld
    log = win.stock_log

    home_steps = [
        TourStep(home, _w(home, "library_btn"),
                 "首页顶上「板子库…」看所有存过的板子：上传文件、重命名、删除。"
                 "板子库随库存一起同步，换台电脑也是同一份。", click=True),
        TourStep(home, _w(home, "steps_host"),
                 "每块板一张一样大的卡。第一张是「+」：点它从板子库挑一块板放到首页；"
                 "卡片右上「✕」只是把它从首页移走（档案和库存都不动），全移走也行。"),
        TourStep(home, _w(home, "steps_host"),
                 "卡上五步：备料 → 待购买 → 待入库 → 元件盒 → 焊接。每行开头是编号和标题，"
                 "中间是这一步的数字，行尾「✓」打勾、「↗」跳到那一页。"
                 "「备料」跳过去会先把这块板的 BOM 自动导入再分析；在备料页点「加入待购买」之后，"
                 "「待购买」那一步会自动打勾。双击这一行打开详细页，列出这一步要准备哪些元件盒，"
                 "页底可以「跳转」或「取消跳转」。不必按顺序来，先做后面那一步再回头也行。"),
        TourStep(home, _w(home, "boxes_scroll"),
                 "卡头右上「要焊几块」：同一份 BOM 焊 3 块就填 3，需求数量按它 ×N。"
                 "「⋯」里是文件（3D版图 / BOM / 制版 / 坐标，能上传也能把文件拖进去）、"
                 "装配完成、装配重置。数字按现在的库存和待入库现算，入库后回来就变。"),
        TourStep(home, _w(home, "boxes_scroll"),
                 "焊完在卡头「⋯ → 装配完成」：五步一起打勾并记下时间；"
                 "「装配重置」只清勾选（要焊几块留着），库存、焊接进度和板子档案都不动。"),
    ]

    map_steps = [
        TourStep(m, _w(m, "combo"),
                 "顶部下拉框选择要操作的盒子；点旁边的按钮可重命名、删除盒子。"),
        TourStep(m, _w(m, "new_btn"),
                 "点「新建盒子」建第一个盒子：填名称、行列数（56 格盒 7 行 × 8 列分 2 区、"
                 "28 格盒 7×4 或 4×7），再填单格实际尺寸（默认 25 × 22 mm）。"
                 "格子编号对不上盒子印刷就点「交换行列」。", click=True),
        TourStep(m, _w(m, "grid"),
                 "把盒子照片直接拖进格子区，选「新建盒子」或「覆盖当前」；"
                 "程序自动找四角、拉直、裁剪并按行列转正 90°。"
                 "没有照片就按单格实际尺寸横平竖直显示。"),
        TourStep(m, _w(m, "more_btn"),
                 "「⋯」菜单：更换照片、自动纠正照片、四角对格、照片转 180°（方向反了）、"
                 "编辑盒子信息、重置缩放、清空/删除此盒。", click=True),
        TourStep(m, _w(m, "offline_btn"),
                 "「离线识图」：用本地系统 OCR（Windows OCR / macOS Vision）读每格标签，不需要 AI、不花 token。",
                 click=True),
        TourStep(m, _w(m, "think_combo"),
                 "「思考:关/低/高」控制 AI 思考量：关最省 token，复杂/模糊标签用低或高。",
                 click=True),
        TourStep(m, _w(m, "photo_btn"),
                 "「AI 识图」：把纠正后的整张照片发给视觉模型读每格元件值；"
                 "确认页逐格对照实图再写入，小类双击可换两级分类。", click=True),
        TourStep(m, _w(m, "reorder_btn"),
                 keys(
                     "格子顺序被打乱时点「AI 重排」：AI 按照片把每条数据对回正确格位，"
                     "先看对照表勾选确认再写入，写完可 Ctrl+Z 撤销。"
                 ), click=True),
        TourStep(m, _w(m, "grid"),
                 keys(
                     "格子操作：单击选中，双击录入料号/数量（右侧是标签预览，点「打印」直接打），"
                     "保存后自动跳下一格；拖拽移动整格，Ctrl+X/C/V 剪切/复制/粘贴，"
                     "Delete 删除，Ctrl+Z/Y 撤销/重做。"
                 ), click=True),
        TourStep(m, _w(m, "grid"),
                 "滚轮缩放、中键拖动平移，方向键移动、回车打开格子。"
                 "识图确认后不想留照片就点顶部「删除图片」，格子数据保留。"),
    ]

    inventory_steps = [
        TourStep(inv, _w(inv, "search"),
                 keys(
                     "搜索框：料号 / 名称（大类/小类）/ 盒子 / 备注，或直接输格位（如 1-7）。"
                     "任何时候按 Ctrl+F 都能跳回来。"
                 ), click=True),
        TourStep(inv, _w(inv, "table"),
                 "表头每列有 ▼ 筛选按钮（xlsx 式）：按封装、耐压、盒子等过滤，"
                 "支持勾选自定义值。"),
        TourStep(inv, _w(inv, "table"),
                 "双击任意一行，跳到库位图对应格子并选中。", click=True),
    ]

    bom_steps = [
        TourStep(bom, _w(bom, "mode"),
                 "备料有两种入口：「跟着首页」直接选首页上摆着的板子，"
                 "「导入 BOM」是自己导入一份 BOM（「导入 BOM…」和「板子库…」在那边）。",
                 click=True),
        TourStep(bom, _w(bom, "board_list"),
                 "「跟着首页」这一栏列的就是首页那几块板（板名、要焊几块、几行料），"
                 "点一块就载入它的 BOM 并分析；灰掉的只有焊接位号，没有父件/子件用料。",
                 click=True),
        TourStep(bom, _w(bom, "qty"),
                 "「要焊几块」改了会写回这块板，首页卡头那个数字跟着变。", click=True),
        TourStep(bom, _w(bom, "run_btn"),
                 "点「运行分析」：电阻/电容按「值-封装」（如 10K-0603）匹配库存，"
                 "芯片按型号匹配。", click=True),
        TourStep(bom, _w(bom, "matched_tab"),
                 "「已匹配」标签：有位置/库存的料，按电阻、电容、芯片、连接器、其他分组，"
                 "组名双击展开/收起；双击一行打开改类型/换料窗，跳到库位用右键。"),
        TourStep(bom, _w(bom, "buy_tab"),
                 "「需要采购」标签：没位置或库存为 0 的料；点这个标签就切过去，"
                 "在行上打勾标记待入库，会出现在「待入库」页。", click=True),
        TourStep(bom, _w(bom, "buy_btn"),
                 "点「加入待购买」把这次的缺口（含没有位置/库存为 0 的料）带到「待购买」页，"
                 "在那里查立创价和淘宝价、下单；到货后再从待购买加入待入库。", click=True),
        TourStep(bom, _w(bom, "purchase_btn"),
                 "右上「采购单…」按需求 − 库存列出所有缺口（含部分缺料），可补 C 编号、"
                 "改采购数，复制 Tab 两列的立创下单清单或导出 CSV。", click=True),
        TourStep(bom, _w(bom, "panel_toggle"),
                 "左边的参数栏可以收起（这里再点一下展开），"
                 "收起后清单占满整页，料号、备注看得更全。"),
        TourStep(bom, _w(bom, "export_btn"),
                 "分析结果可以「导出 CSV」。"),
    ]

    stock_in_steps = [
        TourStep(si, _w(si, "file_btn"),
                 "左边是输入区，和右边的结果表各占一半（中间可拖动，也能整块收起）："
                 "订单文本粘进来，或点「读取文件…」读 CSV / Excel——"
                 "表格文件会按原样显示成表格，列对不上可以直接改格子。", click=True),
        TourStep(si, _w(si, "view_switch"),
                 "「文本 / 表格」两边随时切换，改哪边都算数；"
                 "解析用的是当前看到的那份内容。"),
        TourStep(si, _w(si, "offline_btn"),
                 "点「离线解析」：不联网、不花 token，本地规则按行拆出料号、封装、数量、"
                 "耐压、介质、精度；值 + 封装 + 耐压 + 精度都相同的行会合并成一行、数量相加。",
                 click=True),
        TourStep(si, _w(si, "ai_btn"),
                 "「AI 解析」交给模型处理，写法乱的订单也能认；"
                 "自动拆出料号、名称、封装、数量、耐压、C0G/X7R 介质、精度、立创编号、"
                 "淘宝链接，解析中实时显示流式返回。"
                 "解析完「查看 AI 原文」按钮出现，想核对 AI 读到什么就点它。", click=True),
        TourStep(si, _w(si, "panel_toggle"),
                 "解析结果在右边；输入区可以整块收起（这里再点一下展开），"
                 "收起后结果表占满整页，链接、备注看得更全。"),
        TourStep(si, _w(si, "all_btn"),
                 "解析完在表格勾选要入库的料，「全选 / 全不选」快速切换；"
                 "被排除的料落在下方「已排除」列表。", click=True),
        TourStep(si, _w(si, "add_btn"),
                 "点「加入待入库（选中）」，数量一起带到「待入库」页。", click=True),
    ]

    pending_steps = [
        TourStep(pend, _w(pend, "search"),
                 "搜索框过滤待入库的料。", click=True),
        TourStep(pend, _w(pend, "table"),
                 "双击单元格直接改信息或数量；淘宝链接 / 立创编号按 F2 编辑；"
                 "改完点「保存修改」。", click=True),
        TourStep(pend, _w(pend, "open_btn"),
                 "双击淘宝链接或立创编号直接打开对应网页；「打开链接」按钮同效。"),
        TourStep(pend, _w(pend, "go_btn"),
                 "点「去库位图入库」：切到库位图双击目标格子，数量自动填入，"
                 "保存后这行自动从本页移除。", click=True),
        TourStep(pend, _w(pend, "remove_btn"),
                 "不想要的行选中后点「取消待入库（选中）」。"),
    ]

    buy_steps = [
        TourStep(buy, _w(buy, "board_list"),
                 "左边按板子分组：首页摆了哪几块板这里就列哪几块（首页加的板会自动出现），"
                 "每块板后面的数字是它有几项缺口。点一块板只看它的料，"
                 "点「全部板子」回到整张清单。"),
        TourStep(buy, _w(buy, "lcsc_btn"),
                 "BOM 页「加入待购买」把缺口带到这里。勾选要买的行，点「查立创价」："
                 "按料号/型号自动对到同值同封装的立创料，写入 C 编号、单价和立创库存；"
                 "阻容要值+封装对上，芯片要型号主体一致，低置信度不会自动写。", click=True),
        TourStep(buy, _w(buy, "cheapest_btn"),
                 "想省钱就点「找最便宜（立创）」：先把性能对不上的候选筛掉，"
                 "再搜立创结果页——一页卡片就带整页候选的商城阶梯价，"
                 "按这一行真要花多少钱挑最便宜的那颗；已有编号也会重新挑。"
                 "右键单行可以只找一颗，或看候选自己挑。", click=True),
        TourStep(buy, _w(buy, "table"),
                 "表格里可直接改采购数、手填立创编号或备注；"
                 "「立创小计」按实买数量 × 落档单价算，缺口小于起订量时按起订量买；"
                 "勾选列最上面的表头勾选框可以全选/取消全选。"),
        TourStep(buy, _w(buy, "pending_btn"),
                 "到货后勾选这些行，点「加入待入库（勾选）」：数量一起带过去，状态改「已到货」；"
                 "再到「待入库」页核对，去库位图双击格子完成入库。", click=True),
        TourStep(buy, _w(buy, "export_btn"),
                 "「导出 CSV…」把当前筛选下的清单连价格、查询时间一起存档。"),
    ]

    online_steps = [
        TourStep(on, _w(on, "_view"),
                 "切到本页会自动加载嘉立创在线编辑器（pro.lceda.cn）；"
                 "扫码登录后打开要焊接的 PCB。"),
        TourStep(on, _w(on, "reload_btn"),
                 "页面打不开或显示异常就点「重新加载」。"),
        TourStep(on, _w(on, "status"),
                 "在编辑器里：工具 → 焊接辅助工具 → 导出 → 离线 Html。"
                 "程序会自动接收下载的 HTML，切到「焊接」页并加好元件位置列。"),
    ]

    weld_steps = [
        TourStep(weld, _w(weld, "open_btn"),
                 "「打开立创焊接 HTML…」手动选已导出的 HTML；正常流程由「立创在线」页"
                 "自动接收，一般不用点这里。", click=True),
        TourStep(weld, _w(weld, "panel.library_btn"),
                 "读到一块板的 BOM 会自动存进「板子库…」（名字 + 时间），"
                 "顺手把 3D 画面里的板图截下来存进这份档案；"
                 "挑另一块板时程序会重新打开它的立创 Html，右边 3D 跟着换成"
                 "这块板（Html 不在了就放它的板图，换台电脑同步时会自动补下来）；"
                 "备料页的板子库也读同一份档案。", click=True),
        TourStep(weld, _w(weld, "stack"),
                 "中间仍是立创原生界面：3D / 简图、已焊接勾选、搜索、顶层/底层切换。"),
        TourStep(weld, _w(weld, "stack"),
                 "「已焊接」旁多了「元件位置」列：按参数+封装（阻容）或型号（芯片）"
                 "匹配本机库存，所有匹配库位和盒子都列在格子里并显示「用量 N」，"
                 "未匹配显示「—」。"),
        TourStep(weld, _w(weld, "stack"),
                 "双击元件位置格子跳到库位图并选中该格；鼠标停在行或库位上会浮出"
                 "盒子缩略图并高亮格位。", click=True),
        TourStep(weld, _w(weld, "stack"),
                 "勾选「已焊接」按用量自动扣匹配库位库存，取消勾选恢复；"
                 "库存 0 或不足时允许扣成负数。"),
        TourStep(weld, _w(weld, "footer"),
                 "底部灰字是本页要点：3D 绘图默认走 GPU（Windows 用 Edge 内核，macOS 用 Qt WebEngine）；"
                 "重载后注入的元件位置列会自动加回。"),
    ]

    log_steps = [
        TourStep(log, _w(log, "tree", "table"),
                 "格位数量或料号变动都记一笔（入库录入、编辑格位、焊接扣减/恢复、"
                 "删格、换料号）；60 秒内的相邻记录合并成一组显示。"),
        TourStep(log, _w(log, "undo_btn"),
                 "Ctrl / Shift 选中一条或多条，点「撤销选中」把这些记录所在批次的格位"
                 "改回变动前（新增的删掉、删掉的连规格备注一起恢复）；"
                 "之后又被改过的格位自动跳过。", click=True),
        TourStep(log, _w(log, "search"),
                 "搜索框过滤记录；「刷新」取最新数据。"),
    ]

    return [
        (home, home_steps),
        (m, map_steps),
        (inv, inventory_steps),
        (bom, bom_steps),
        (buy, buy_steps),
        (si, stock_in_steps),
        (pend, pending_steps),
        (on, online_steps),
        (weld, weld_steps),
        (log, log_steps),
    ]
