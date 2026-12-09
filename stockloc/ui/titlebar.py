"""自绘标题栏（就是窗口顶栏）：品牌 + 导航胶囊 + 工具区 + 自己画的最小化 / 最大化 / 关闭。

原先的窗口有两层「标题」：Windows 原生标题栏（浅粉底、系统图标）下面又贴一条
自绘胶囊条，两层中线对不上、两种底色，系统标题栏还白吃掉 30 多像素。现在整窗
无边框，顶栏自己就是标题栏，一行排完：

* 左：3 × 3 库位格图标 + 「库位管家」+ 副标题
* 中：浅底槽里的导航胶囊，选中项浮成白色块；页面多的功能收成一组，
  鼠标停上去弹下拉（见 ``NavGroupButton``），点下面那一项切页
* 右：教程、打印机连接胶囊、⋯、三个自绘窗口按钮（悬停变灰、关闭变红）

去掉标题栏不等于放弃系统能力：``apply_native_frame`` 把
``WS_THICKFRAME / WS_MINIMIZEBOX / WS_MAXIMIZEBOX / WS_SYSMENU / WS_EX_APPWINDOW``
补回去，贴边吸附（拖到屏幕边、Win+方向键）、Alt+Tab、任务栏按钮、投影和圆角
都还是系统原生那套；``WM_NCCALCSIZE`` 让客户区等于整个窗口，顶栏因此是真正的
标题栏；``WM_NCHITTEST`` 把顶栏空白判成 ``HTCAPTION``（拖动、双击最大化归系统），
四边四角判成标准缩放码，按钮 / 下拉框照常回 ``HTCLIENT`` 交给 Qt。
窗口变窄时逐级让位（副标题 → 打印机状态字 → 品牌名 → 教程按钮），
导航胶囊和窗口按钮永远完整，不会出现「存查」这种被压掉半截的字。
macOS 等平台保持原生标题栏，只隐藏这组自绘窗口按钮。
"""

from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes

from PySide6.QtCore import QEvent, QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QGuiApplication,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import theme

IS_WIN = sys.platform == "win32"

TITLE_H = 56  # 顶栏总高（含底部 1px 分隔线）
CAPTION_W = 32
CAPTION_H = 26
CAPTION_GAP = 4
CAPTION_RIGHT = 10
RESIZE_BORDER = 5  # 缩放热区，逻辑像素

# ---------------- Win32 常量 ----------------
_WM_NCCALCSIZE = 0x0083
_WM_NCHITTEST = 0x0084
_HTCLIENT = 1
_HTCAPTION = 2
_HTLEFT, _HTRIGHT, _HTTOP, _HTBOTTOM = 10, 11, 12, 15
_HTTOPLEFT, _HTTOPRIGHT, _HTBOTTOMLEFT, _HTBOTTOMRIGHT = 13, 14, 16, 17
_WS_THICKFRAME = 0x00040000
_WS_MINIMIZEBOX = 0x00020000
_WS_MAXIMIZEBOX = 0x00010000
_WS_SYSMENU = 0x00080000
_WS_EX_APPWINDOW = 0x00040000
_WS_EX_TOOLWINDOW = 0x00000080
_GWL_STYLE = -16
_GWL_EXSTYLE = -20
_SWP_FRAMECHANGED = 0x0020
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOZORDER = 0x0004
_DWMWA_WINDOW_CORNER_PREFERENCE = 33
_DWMWCP_ROUND = 2


class _WinMsg(ctypes.Structure):
    _fields_ = [
        ("hWnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM),
        ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD),
        ("pt", wintypes.POINT),
    ]


def _user32():
    return ctypes.WinDLL("user32", use_last_error=True)


def native_ok(window: QWidget) -> bool:
    """只有真正的 Windows 平台才走原生消息；offscreen 测试 / Linux / macOS 保持纯 Qt。"""
    return IS_WIN and QGuiApplication.platformName() == "windows"


# ---------------- 品牌图标 ----------------
class BrandMark(QWidget):
    """圆角渐变方块里画 3 × 3 库位格，一格纯白高亮——正好对上「库位」。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFixedSize(30, 30)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setToolTip("库位管家")

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        grad = QLinearGradient(0, 0, 30, 30)
        grad.setColorAt(0.0, QColor(theme.ACCENT))
        grad.setColorAt(1.0, QColor("#59b6f7"))
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, 30, 30), 9, 9)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(grad)
        painter.drawPath(path)
        cell, gap, left, top = 4.0, 2.0, 7.0, 7.0
        for row in range(3):
            for col in range(3):
                x = left + col * (cell + gap)
                y = top + row * (cell + gap)
                painter.setBrush(
                    QColor(255, 255, 255, 255)
                    if (row, col) == (1, 2)
                    else QColor(255, 255, 255, 118)
                )
                painter.drawRoundedRect(QRectF(x, y, cell, cell), 1.4, 1.4)
        painter.end()


# ---------------- 窗口按钮 ----------------
class CaptionButton(QToolButton):
    """最小化 / 最大化 / 关闭：1px 细线图标自己画，不靠字体符号。"""

    def __init__(self, kind: str, tooltip: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.kind = kind
        self.setObjectName("captionButton")
        self.setProperty("caption", kind)
        self.setFixedSize(CAPTION_W, CAPTION_H)
        self.setToolTip(tooltip)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self._maximized = False

    def set_maximized(self, maximized: bool) -> None:
        """记住「是不是最大化」：图标和提示都用它，不再每次去问窗口。"""
        self._maximized = bool(maximized)
        if self.kind == "maximize":
            self.setToolTip(
                "还原窗口（双击顶栏也可以）" if maximized else "最大化（双击顶栏也可以）"
            )
            self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)  # 底色由 QSS 负责（悬停 / 关闭变红）
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        hover = self.underMouse()
        if self.kind == "close" and hover:
            color = QColor("#ffffff")
        elif not self.isEnabled():
            color = QColor(theme.TEXT_FAINT)
        elif hover:
            color = QColor("#111827")
        else:
            color = QColor("#5d6a80")
        painter.setPen(QPen(color, 1))
        cx = self.width() // 2
        cy = self.height() // 2
        half = 4
        if self.kind == "minimize":
            painter.drawLine(cx - half, cy + 1, cx + half, cy + 1)
        elif self.kind == "close":
            painter.drawLine(cx - half, cy - half, cx + half, cy + half)
            painter.drawLine(cx + half, cy - half, cx - half, cy + half)
        elif getattr(self, "_maximized", False):
            # 还原图标：后面一个框 + 前面一个框（Windows 11 的样式）
            painter.drawRect(cx - half + 1, cy - half, 2 * half - 2, 2 * half - 2)
            painter.drawRect(cx - half, cy - half + 2, 2 * half - 2, 2 * half - 2)
        else:
            painter.drawRect(cx - half, cy - half, 2 * half, 2 * half)
        painter.end()

    def enterEvent(self, event) -> None:  # noqa: N802
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self.update()
        super().leaveEvent(event)


class CaptionButtons(QWidget):
    """窗口按钮组：自己画、自己接点击（最小化 / 最大化 / 关闭）。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("captionButtons")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, CAPTION_RIGHT, 0)
        layout.setSpacing(CAPTION_GAP)
        self.min_btn = CaptionButton("minimize", "最小化到任务栏")
        self.max_btn = CaptionButton("maximize", "最大化（双击顶栏也可以）")
        self.close_btn = CaptionButton("close", "关闭窗口")
        for button in (self.min_btn, self.max_btn, self.close_btn):
            layout.addWidget(button, 0, Qt.AlignVCenter)
        self.setFixedHeight(TITLE_H)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def sync(self, maximized: bool) -> None:
        self.max_btn.set_maximized(maximized)


# ---------------- 导航分组（悬停下拉） ----------------
ITEM_WIDTH = 248  # 下拉卡片里一行的最小宽度（留够「购买订单入库」+ 说明）


class NavMenuItem(QFrame):
    """下拉卡片里的一行：页面名 + 一句说明，当前页在右边打勾。

    QMenu 的一行只放得下一段文字，行高也压得很紧，看着像系统菜单；这里自己做：
    两行字、46px 高、整行可点、右侧自绘的对勾，停用（焊接被关）时整行变灰。
    """

    clicked = Signal()

    def __init__(self, title: str, hint: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("navMenuItem")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumWidth(ITEM_WIDTH)
        self.title_text = title
        self._checked = False
        self._hover = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 7, 38, 8)  # 左边给强调条让位，右边留出打勾的位置
        layout.setSpacing(1)
        self.title = QLabel(title)
        self.title.setObjectName("navMenuTitle")
        self.hint = QLabel(hint)
        self.hint.setObjectName("navMenuHint")
        self.hint.setVisible(bool(hint))
        layout.addWidget(self.title)
        layout.addWidget(self.hint)
        self.setToolTip(f"切到「{title}」页")

    # ---------------- 状态 ----------------
    def set_checked(self, checked: bool) -> None:
        checked = bool(checked)
        if checked != self._checked:
            self._checked = checked
            self.update()

    def is_checked(self) -> bool:
        return self._checked

    def set_enabled(self, enabled: bool, reason: str = "") -> None:
        """停用的行变灰、点不动，原因挂在 tooltip 上。"""
        self.setEnabled(enabled)
        for label in (self.title, self.hint):
            label.setProperty("dim", not enabled)
            label.style().unpolish(label)
            label.style().polish(label)
        self.setCursor(
            Qt.CursorShape.PointingHandCursor if enabled else Qt.CursorShape.ArrowCursor
        )
        self.setToolTip(reason or f"切到「{self.title_text}」页")
        if not enabled:
            self._hover = False
        self.update()

    # ---------------- 样子 ----------------
    def paintEvent(self, event) -> None:  # noqa: N802 —— Qt 命名
        """行底自己画：悬停浅蓝、当前页更浅的蓝底 + 一道左侧强调条 + 右边打勾。

        为什么不用 QSS：QFrame 的圆角背景和自绘的对勾叠在一起时，QSS 的
        border-radius 只吃整块 rect，和这里按行缩进 3px 的形状对不上。
        """
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        row = QRectF(self.rect()).adjusted(3, 1, -3, -1)
        if self._checked and self.isEnabled():
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.ACCENT_SOFT))
            painter.drawRoundedRect(row, 11, 11)
            painter.setBrush(QColor(theme.ACCENT))
            painter.drawRoundedRect(
                QRectF(row.left() + 5, row.top() + 11, 3, row.height() - 22), 1.5, 1.5
            )
        if self._hover and self.isEnabled():
            painter.setPen(Qt.PenStyle.NoPen)
            # 当前页那一行本来就是浅蓝底，悬停时再深一点，不然看不出鼠标在它上面。
            painter.setBrush(
                QColor(theme.ACCENT_HOVER_SOFT if self._checked else theme.SURFACE_HOVER)
            )
            painter.drawRoundedRect(row, 11, 11)
        if self._checked:
            pen = QPen(QColor(theme.ACCENT), 2.1)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            x, y = self.width() - 22.0, self.height() / 2.0
            path = QPainterPath()
            path.moveTo(x - 4.5, y)
            path.lineTo(x, y + 5.0)
            path.lineTo(x + 8.0, y - 5.5)
            painter.drawPath(path)

    # ---------------- 鼠标 ----------------
    def enterEvent(self, event) -> None:  # noqa: N802 —— Qt 命名
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 —— Qt 命名
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 —— Qt 命名
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self.isEnabled()
            and self.rect().contains(event.position().toPoint())
        ):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class NavMenuCard(QWidget):
    """分组下拉：白色圆角卡片 + 一圈淡阴影，上面是小标题，下面一列页面。

    用 ``Qt.Popup`` 而不是 ``QMenu``：菜单的一行只能放一段文字、行高也不够，
    撑不起「页面名 + 说明 + 大行高」的排版。弹出位置按屏幕边缘收（右边放不下
    往左挪、下面放不下翻到按钮上面），点外面 / Esc / 切走都会自己收起。
    """

    hidden = Signal()
    SHADOW = 9  # 四周留给阴影的透明边
    WIDTH = 280  # 卡片宽（不含阴影）
    RADIUS = 14

    def __init__(self, title: str, parent: QWidget | None = None):
        super().__init__(
            parent,
            Qt.WindowType.Popup
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.setObjectName("navMenuCard")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(self.WIDTH + self.SHADOW * 2)
        self.items: list[NavMenuItem] = []

        outer = QVBoxLayout(self)
        outer.setContentsMargins(self.SHADOW, self.SHADOW, self.SHADOW, self.SHADOW)
        outer.setSpacing(0)
        self.body = QFrame()
        self.body.setObjectName("navMenuBody")
        outer.addWidget(self.body)

        body_l = QVBoxLayout(self.body)
        body_l.setContentsMargins(7, 9, 7, 9)
        body_l.setSpacing(0)
        header = QLabel(title)
        header.setObjectName("navMenuHeader")
        body_l.addWidget(header)
        body_l.addSpacing(5)
        line = QFrame()
        line.setObjectName("navMenuLine")
        line.setFixedHeight(1)
        body_l.addWidget(line)
        body_l.addSpacing(5)
        self._items_layout = body_l

    # ---------------- 内容 ----------------
    def add_item(self, title: str, hint: str = "") -> NavMenuItem:
        item = NavMenuItem(title, hint, self.body)
        self._items_layout.addWidget(item)
        self.items.append(item)
        return item

    # ---------------- 样子 ----------------
    def paintEvent(self, event) -> None:  # noqa: N802 —— Qt 命名
        """卡片本体由 QSS 画（``navMenuBody``），这里只补外圈阴影。"""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        card = QRectF(self.body.geometry()).adjusted(-0.5, -0.5, 0.5, 0.5)
        for step in range(self.SHADOW, 0, -1):
            fade = 1.0 - step / (self.SHADOW + 1.0)
            painter.setBrush(QColor(22, 38, 70, int(5 + 30 * fade * fade)))
            painter.drawRoundedRect(
                card.adjusted(-step, -step + 2.0, step, step + 3.0),
                self.RADIUS + step,
                self.RADIUS + step,
            )

    # ---------------- 弹出 ----------------
    def popup_at(self, below: QPoint, above: QPoint) -> None:
        """``below`` / ``above`` 是按钮下沿 / 上沿的全局坐标（按卡片可见边算）。"""
        self.adjustSize()
        screen = QGuiApplication.screenAt(below) or QGuiApplication.primaryScreen()
        area = screen.availableGeometry()
        visible_h = self.height() - self.SHADOW * 2
        left = below.x() - self.SHADOW
        top = below.y() - self.SHADOW
        if left + self.width() > area.right() + 1:
            left = area.right() + 1 - self.width()
        if top + visible_h > area.bottom() + 1:  # 下面放不下就翻到按钮上面
            top = above.y() - visible_h - self.SHADOW
        self.move(max(left, area.left()), max(top, area.top()))
        self.show()
        self.raise_()
        self.setFocus()

    def keyPressEvent(self, event) -> None:  # noqa: N802 —— Qt 命名
        if event.key() == Qt.Key.Key_Escape:
            self.hide()
            return
        super().keyPressEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802 —— Qt 命名
        self.hidden.emit()
        super().hideEvent(event)

    def event(self, event) -> bool:
        # 点到别的程序 / 窗口切走时收起：QMenu 自带这个行为，自定义弹窗要自己接。
        if event.type() == QEvent.Type.WindowDeactivate:
            self.hide()
        return super().event(event)


class NavGroupButton(QToolButton):
    """顶栏的导航分组：鼠标停上去弹出下拉，点下面那一项切页。

    分组本身不对应某一个页面（「库存」下面有库存查询 / 库位图 / 变动记录），
    所以它只是下拉的入口，不占页签位置：

    * 悬停 ``OPEN_DELAY`` 毫秒后弹出下拉，点按钮也能开/关（触屏、不悬停的场景）；
    * 鼠标离开按钮和下拉 ``CLOSE_DELAY`` 毫秒后收起，中间的缝也来得及移过去；
    * 同一时间只开一个分组，移到旁边的分组上会先把前一个收起。

    下拉里的页面由主窗口塞进来（``add_page``），这样「当前在哪一页」的打勾状态、
    被全局开关停用（焊接）时的灰显都由同一处控制。
    """

    OPEN_DELAY = 120  # 悬停多久弹出：太短会在鼠标扫过时乱闪
    CLOSE_DELAY = 260  # 离开多久收起：够从按钮移到下拉里
    REOPEN_GUARD = 0.35  # 收起后这段时间内不因悬停再弹（见 _reopen_allowed）
    GAP = 6  # 下拉离导航槽的间距

    def __init__(self, title: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("navGroupButton")
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        # 默认只显示图标；这里没有图标，必须换成「只显示文字」。
        self.setText(f"{title} ▾")
        self.setCheckable(True)  # 组里有当前页时浮成白色块（勾选状态由主窗口同步）
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setToolTip(f"{title}：鼠标停上来，点下面的页面")

        self.card = NavMenuCard(title, self)
        self.pages: list[QWidget] = []
        self._closed_at = 0.0
        self._open_timer = QTimer(self)
        self._open_timer.setSingleShot(True)
        self._open_timer.timeout.connect(self.popup_menu)
        self._close_timer = QTimer(self)
        self._close_timer.timeout.connect(self._hide_if_idle)
        self.card.hidden.connect(self._on_card_hidden)
        self.clicked.connect(self._toggle_menu)

    # ---------------- 下拉内容 ----------------
    def add_page(self, page: QWidget, text: str, hint: str = "") -> NavMenuItem:
        """往下拉里加一项页面；当前页的打勾状态由主窗口统一同步。"""
        item = self.card.add_item(text, hint)
        item.clicked.connect(lambda target=page: self._goto(target))
        self.pages.append(page)
        return item

    def _goto(self, page: QWidget) -> None:
        window = self.window()
        tabs = getattr(window, "tabs", None)
        if tabs is not None:
            tabs.setCurrentWidget(page)
        self.hide_menu()

    # ---------------- 弹 / 收 ----------------
    def _toggle_menu(self) -> None:
        if self.card.isVisible():
            self.hide_menu()
        else:
            self.popup_menu()

    def popup_menu(self) -> None:
        """弹出下拉（悬停计时到点、或点了按钮）。"""
        if self.card.isVisible():
            return
        self._open_timer.stop()
        for other in self._other_groups():
            other.hide_menu()
        self.card.popup_at(
            self.mapToGlobal(QPoint(0, self.height() + self.GAP)),
            self.mapToGlobal(QPoint(0, -self.GAP)),
        )
        self._close_timer.start(self.CLOSE_DELAY)

    def hide_menu(self) -> None:
        self._open_timer.stop()
        self._close_timer.stop()
        self.card.hide()

    def _on_card_hidden(self) -> None:
        try:
            self._open_timer.stop()
            self._close_timer.stop()
        except RuntimeError:  # 窗口销毁时子控件可能已经先没了
            return
        self._closed_at = time.monotonic()

    def _reopen_wait(self) -> int:
        """刚收起的一小会儿内不马上再弹：把悬停延时往后推一点。

        下拉是独立弹窗，关掉时窗口重新激活，Qt 会补发一次 enter（鼠标本来就停在
        按钮上），不挡一下就成了「刚点掉又自己弹回来」。
        """
        remaining = self.REOPEN_GUARD - (time.monotonic() - self._closed_at)
        return self.OPEN_DELAY + max(0, int(remaining * 1000))

    def _hide_if_idle(self) -> None:
        """鼠标不在按钮上也不在下拉里就收起；还在里头就接着盯（弹窗收不到离开事件）。"""
        if not self.card.isVisible():
            return
        cursor = QCursor.pos()
        over = self.rect().contains(self.mapFromGlobal(cursor)) or (
            self.card.frameGeometry().contains(cursor)
        )
        if over:
            self._close_timer.start(self.CLOSE_DELAY)
        else:
            self.card.hide()

    def _other_groups(self) -> list["NavGroupButton"]:
        parent = self.parentWidget()
        if parent is None:
            return []
        return [w for w in parent.findChildren(NavGroupButton) if w is not self]

    # ---------------- 鼠标 ----------------
    def enterEvent(self, event) -> None:  # noqa: N802 —— Qt 命名
        self._close_timer.stop()
        if not self.card.isVisible() and self._may_open():
            self._open_timer.start(self._reopen_wait())
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 —— Qt 命名
        self._open_timer.stop()
        if self.card.isVisible():
            self._close_timer.start(self.CLOSE_DELAY)
        super().leaveEvent(event)

    def _may_open(self) -> bool:
        """该不该因为「鼠标停上来」弹下拉。

        窗口在后台时鼠标扫过就弹，会把别的程序顶掉（下拉是独立弹窗、会抢焦点）；
        正按着鼠标拖格子时弹，会抢走鼠标、把拖拽打断。这两种都不弹，点一下才开。
        """
        window = self.window()
        if window is not None and not window.isActiveWindow():
            return False
        return QGuiApplication.mouseButtons() == Qt.MouseButton.NoButton


# ---------------- 顶栏 ----------------
class TitleBar(QFrame):
    """一行排完的自绘标题栏；``add_nav`` / ``add_right`` 往左右两个槽里塞控件。"""

    def __init__(self, window: QWidget):
        super().__init__(window)
        self.setObjectName("topBar")
        self.win = window
        self.setFixedHeight(TITLE_H)
        self.setAttribute(Qt.WA_StyledBackground, False)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(18, 0, 0, 0)
        layout.setSpacing(0)

        # ---- 品牌 ----
        self.mark = BrandMark(self)
        self.brand_title = QLabel("库位管家")
        self.brand_title.setObjectName("brandTitle")
        self.brand_sub = QLabel("元件存储 · BOM 齐套")
        self.brand_sub.setObjectName("brandSub")
        for label in (self.brand_title, self.brand_sub):
            label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            label.setFixedHeight(15)
        brand = QVBoxLayout()
        brand.setContentsMargins(0, 0, 0, 0)
        brand.setSpacing(1)
        brand.addWidget(self.brand_title)
        brand.addWidget(self.brand_sub)

        # ---- 导航：浅底槽 + 白色选中块 ----
        self.nav_track = QFrame(self)
        self.nav_track.setObjectName("navTrack")
        self.nav_layout = QHBoxLayout(self.nav_track)
        self.nav_layout.setContentsMargins(3, 3, 3, 3)
        self.nav_layout.setSpacing(2)
        # Fixed：窗口再窄也不压缩胶囊（宁可整窗停在这个最小宽度），不允许字被切掉。
        self.nav_track.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )

        # ---- 右侧工具区 ----
        self.right_host = QWidget(self)
        self.right_layout = QHBoxLayout(self.right_host)
        self.right_layout.setContentsMargins(0, 0, 0, 0)
        self.right_layout.setSpacing(8)
        self.right_host.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )
        self.right_widgets: list[QWidget] = []
        # （控件, 显示所需最小宽度）：窗口变窄时按顺序收起，给导航胶囊让位。
        self.width_gated: list[tuple[QWidget, int]] = []

        # ---- 窗口按钮 ----
        self.caption = CaptionButtons(self)

        layout.addWidget(self.mark, 0, Qt.AlignVCenter)
        layout.addSpacing(10)
        layout.addLayout(brand, 0)
        layout.addSpacing(22)
        layout.addWidget(self.nav_track, 0, Qt.AlignVCenter)
        layout.addStretch(1)
        layout.addWidget(self.right_host, 0, Qt.AlignVCenter)
        layout.addSpacing(4)
        layout.addWidget(self.caption, 0, Qt.AlignVCenter)

        if not IS_WIN:
            # macOS / Linux 有系统自己的窗口按钮，这组就别重复显示
            self.caption.hide()

        window.installEventFilter(self)

    # ---------------- 装配 ----------------
    def add_nav(self, widget: QWidget) -> QWidget:
        # 固定宽度：窗口变窄时宁可整窗到最小尺寸，也不把「库存查询」压成「存查」。
        widget.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.nav_layout.addWidget(widget, 0, Qt.AlignVCenter)
        return widget

    def add_right(self, widget: QWidget) -> QWidget:
        self.right_layout.addWidget(widget, 0, Qt.AlignVCenter)
        self.right_widgets.append(widget)
        return widget

    def keep_for_width(self, widget: QWidget, min_width: int) -> QWidget:
        """窗口窄于 ``min_width`` 时先收起这个控件（窄窗口逐级让位，导航不被挤压）。"""
        self.width_gated.append((widget, min_width))
        widget.setVisible(self.width() >= min_width)
        return widget

    def add_separator(self) -> QWidget:
        """工具区和窗口按钮之间一道细竖线：分组清楚，和系统标题栏的分隔一致。"""
        sep = QFrame(self)
        sep.setObjectName("titleSep")
        sep.setFixedSize(1, 22)
        outer = self.layout()
        index = outer.indexOf(self.caption)
        outer.insertSpacing(index, 10)
        outer.insertWidget(index + 1, sep, 0, Qt.AlignVCenter)
        outer.insertSpacing(index + 2, 10)
        return sep

    def sync(self) -> None:
        self.caption.sync(bool(self.win.isMaximized() or self.win.isFullScreen()))

    def resizeEvent(self, event) -> None:  # noqa: N802
        """按当前宽度逐级让位，保证导航胶囊和窗口按钮永远完整。

        每次从「全都显示」开始试：放不下就先收「教程」→ 副标题 → 打印机状态字 →
        品牌名。这样以后再加/改导航页，也不用手动调一堆阈值。
        """
        super().resizeEvent(event)
        self._apply_responsive()

    def _apply_responsive(self) -> None:
        width = self.width()
        if width <= 0:
            return
        optional = [widget for widget, _min in self.width_gated]
        # 1) 先恢复全量，量出「全都显示时」要多宽
        for widget, min_width in self.width_gated:
            widget.setVisible(width >= min_width)
        self.brand_sub.setVisible(True)
        self.brand_title.setVisible(True)
        for widget in self.right_widgets:
            setter = getattr(widget, "set_compact", None)
            if setter is not None:
                setter(False)
        self.layout().activate()
        need = self.sizeHint().width()

        # 2) 放不下就按优先级一级级收
        if need > width:
            self.brand_sub.setVisible(False)
            self.layout().activate()
            need = self.sizeHint().width()
        compact_widgets = [
            widget
            for widget in self.right_widgets
            if hasattr(widget, "set_compact")
        ]
        if need > width:
            for widget in compact_widgets:
                widget.set_compact(True)
            self.layout().activate()
            need = self.sizeHint().width()
        if need > width:
            self.brand_title.setVisible(False)
            self.layout().activate()
        # 3) 还是放不下（窗口已经到最小宽度）就按顺序摘掉右侧次要按钮
        for widget in optional:
            if self.sizeHint().width() > width:
                widget.setVisible(False)
                self.layout().activate()
        for widget, _min in self.width_gated:
            if widget.isVisible() and width < _min:
                widget.setVisible(False)

    def is_caption_point(self, point: QPoint) -> bool:
        """顶栏上这个点算不算「标题栏空白」：压着导航/工具区/窗口按钮的地方不算。

        只认这三块区域（都是子控件组合），不用 ``childAt`` 逐层找：
        品牌图标和文字对鼠标透明，落在它们上面照样能拖窗；导航胶囊之间的
        缝、右区和按钮之间的空隙都算标题栏，拖起来手感一致。
        """
        for area in (self.nav_track, self.right_host, self.caption):
            if area.isVisible() and area.geometry().contains(point):
                return False
        return True

    # ---------------- 窗口事件 ----------------
    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is self.win:
            etype = event.type()
            if etype in (QEvent.WindowStateChange, QEvent.Resize, QEvent.Show):
                # 状态变化这一帧里 isMaximized() 可能还是旧值（Windows 先发消息后改状态），
                # 排到下一轮事件循环再读，图标就不会停在反的那一面。
                self.sync()
                QTimer.singleShot(0, self.sync)
            if etype in (QEvent.Show, QEvent.WinIdChange):
                apply_native_frame(self.win)
        return super().eventFilter(obj, event)

    # ---------------- 拖动 / 双击（没有原生命中的平台，如 macOS） ----------------
    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and not native_ok(self.win):
            handle = self.win.windowHandle()
            if handle is not None and hasattr(handle, "startSystemMove"):
                if handle.startSystemMove():
                    event.accept()
                    return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and not native_ok(self.win):
            toggle_maximize(self.win)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        """顶栏右键 = 系统标题栏右键：最小化 / 最大化 / 关闭。"""
        menu = QMenu(self)
        menu.addAction("最小化", self.win.showMinimized)
        menu.addAction(
            "还原" if self.win.isMaximized() else "最大化",
            lambda: toggle_maximize(self.win),
        )
        menu.addSeparator()
        menu.addAction("关闭", self.win.close)
        menu.exec(event.globalPos())

    # ---------------- 绘制 ----------------
    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(theme.SURFACE))
        painter.setPen(QPen(QColor(theme.BORDER), 1))
        painter.drawLine(self.rect().bottomLeft(), self.rect().bottomRight())
        painter.end()


# ---------------- 原生窗口框 ----------------
def apply_native_frame(window: QWidget) -> None:
    """去标题栏后把系统能力补回来：厚边框、最小化/最大化、系统菜单、任务栏按钮、圆角。"""
    if not native_ok(window):
        return
    try:
        user32 = _user32()
        hwnd = int(window.winId())
    except Exception:
        return
    if not hwnd:
        return

    style = user32.GetWindowLongW(hwnd, _GWL_STYLE)
    want = style | _WS_THICKFRAME | _WS_MINIMIZEBOX | _WS_MAXIMIZEBOX | _WS_SYSMENU
    ex = user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
    want_ex = (ex | _WS_EX_APPWINDOW) & ~_WS_EX_TOOLWINDOW
    if want != style or want_ex != ex:
        user32.SetWindowLongW(hwnd, _GWL_STYLE, want)
        user32.SetWindowLongW(hwnd, _GWL_EXSTYLE, want_ex)
        user32.SetWindowPos(
            hwnd,
            None,
            0,
            0,
            0,
            0,
            _SWP_NOSIZE | _SWP_NOMOVE | _SWP_NOZORDER | _SWP_FRAMECHANGED,
        )
    try:  # Win11 圆角；Win10 上直接失败，忽略
        dwm = ctypes.WinDLL("dwmapi", use_last_error=True)
        pref = ctypes.c_int(_DWMWCP_ROUND)
        dwm.DwmSetWindowAttribute(
            hwnd,
            _DWMWA_WINDOW_CORNER_PREFERENCE,
            ctypes.byref(pref),
            ctypes.sizeof(pref),
        )
    except Exception:
        pass


def _scale(window: QWidget) -> float:
    handle = window.windowHandle()
    if handle is not None:
        return handle.devicePixelRatio() or 1.0
    screen = window.screen() or QGuiApplication.primaryScreen()
    return (screen.devicePixelRatio() if screen is not None else 1.0) or 1.0


def handle_native(window: QWidget, event_type, message):
    """``MainWindow.nativeEvent`` 转进来的 Windows 消息；返回 ``(handled, result)`` 或 None。"""
    if not native_ok(window):
        return None
    try:
        if bytes(event_type) != b"windows_generic_MSG":
            return None
        msg = ctypes.cast(int(message), ctypes.POINTER(_WinMsg)).contents
    except Exception:
        return None

    if msg.message == _WM_NCCALCSIZE and msg.wParam:
        # 客户区 = 整个窗口矩形：顶栏成了真正的标题栏，内容不再被系统白吃一圈。
        return True, 0

    if msg.message == _WM_NCHITTEST:
        return _hit_test(window, msg)
    return None


def _hit_test(window: QWidget, msg) -> tuple[bool, int] | None:
    user32 = _user32()
    zoomed = bool(user32.IsZoomed(msg.hWnd))
    rect = wintypes.RECT()
    user32.GetWindowRect(msg.hWnd, ctypes.byref(rect))
    scale = _scale(window)
    local = QPoint(
        int((ctypes.c_short(msg.lParam & 0xFFFF).value - rect.left) / scale),
        int((ctypes.c_short((msg.lParam >> 16) & 0xFFFF).value - rect.top) / scale),
    )

    # 1) 四边/四角：系统原生缩放（最大化时四边藏在屏幕外，不判，免得拖不动）
    if not zoomed:
        border = RESIZE_BORDER
        left = local.x() < border
        right = local.x() >= window.width() - border
        top = local.y() < border
        bottom = local.y() >= window.height() - border
        if top and left:
            return True, _HTTOPLEFT
        if top and right:
            return True, _HTTOPRIGHT
        if bottom and left:
            return True, _HTBOTTOMLEFT
        if bottom and right:
            return True, _HTBOTTOMRIGHT
        if left:
            return True, _HTLEFT
        if right:
            return True, _HTRIGHT
        if top:
            return True, _HTTOP
        if bottom:
            return True, _HTBOTTOM

    # 2) 顶栏空白：当标题栏（拖动 / 双击最大化 / 右键系统菜单都归系统管）。
    #    品牌图标和文字对鼠标透明，所以它们上面也是空白；导航胶囊、下拉框、
    #    按钮这些地方回 HTCLIENT，照常给 Qt 处理点击。
    bar = getattr(window, "_titlebar", None)
    bar_h = bar.height() if bar is not None else TITLE_H
    if 0 <= local.y() < bar_h:
        point = QPoint(local.x(), local.y())
        if bar is not None and bar.is_caption_point(point):
            return True, _HTCAPTION
        return True, _HTCLIENT
    return None


def toggle_maximize(window: QWidget) -> None:
    """最大化 / 还原（按钮图标由 TitleBar.eventFilter 同步）。"""
    if window.isMaximized():
        window.showNormal()
    else:
        window.showMaximized()
