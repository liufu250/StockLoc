"""顶栏导航分组的样子与交互：出一张顶栏图 + 下拉卡片的合成图。

``py -3.12 tools/_check_nav_groups.py``。图存到 ``.tmp_test/nav/``。
默认走真实 Windows 平台（离屏模式没有中文字体，图上看不出文字排得对不对）；
设 ``NAV_CHECK_OFFSCREEN=1`` 时退回离屏。

注意：脚本是后台进程，Windows 不让它抢前台激活，下拉弹出后会立刻收到
WindowDeactivate 自己收起（真窗口里鼠标停着不会）。所以图是 ``popup_at()``
之后马上 ``grab()`` 出来的，看的是排版；收起/展开的时机靠计时器状态断言。
下拉是独立弹窗，``win.grab()`` 里不会有它，合图时按它的全局位置贴回去。
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

if os.environ.get("NAV_CHECK_OFFSCREEN"):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
else:
    os.environ.pop("QT_QPA_PLATFORM", None)
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QEnterEvent, QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication([])

from main import apply_theme  # noqa: E402

apply_theme(app)  # 和正式启动同一套 QSS / 调色板

from stockloc import control  # noqa: E402
from stockloc.demo import seed  # noqa: E402
from stockloc.main_window import MainWindow  # noqa: E402
from stockloc.store import Store  # noqa: E402

OUT = ROOT / ".tmp_test" / "nav"
OUT.mkdir(parents=True, exist_ok=True)


def hover(item) -> None:
    item.enterEvent(QEnterEvent(QPointF(10, 10), QPointF(10, 10), QPointF(80, 60)))


def compose(shot_path: Path, group, extra_hover=None) -> None:
    """把「窗口 + 展开的下拉」贴成一张图（下拉是独立弹窗，grab 不到一起）。"""
    group.popup_menu()
    if extra_hover is not None:
        hover(extra_hover)
    card = group.card.grab()
    shot = win.grab()
    offset = group.card.pos() - win.mapToGlobal(QPoint(0, 0))
    painter = QPainter(shot)
    painter.drawPixmap(offset, card)
    painter.end()
    shot.save(str(shot_path), "PNG")


store = Store(Path(tempfile.mkdtemp()) / "nav.db")
seed(store)  # 示例盒子，窗口里不是空白页
win = MainWindow(store)
win.resize(1380, 880)
win.show()
app.processEvents()

win._titlebar.grab().save(str(OUT / "1_titlebar.png"), "PNG")
print("groups:", [(g.text(), [i.title_text for i in g.card.items]) for g in win.nav_groups])
print("singles:", [b.text() for b in win.nav_buttons.values()])

# ---- 悬停：计时器启动 / 离开：计时器停下 ----
group = win.nav_groups[1]
group.enterEvent(QEnterEvent(QPointF(6, 6), QPointF(6, 6), QPointF(60, 60)))
print("open timer after enter:", group._open_timer.isActive())
group.leaveEvent(QEvent(QEvent.Type.Leave))
print("open timer after leave:", group._open_timer.isActive())

# ---- 下拉的排版 ----
group.popup_menu()
group.card.adjustSize()
print("card size:", group.card.size(), [i.title_text for i in group.card.items])
print("row heights:", [i.sizeHint().height() for i in group.card.items])
print("hints:", [i.hint.text() for i in group.card.items])
handle = group.card.windowHandle()
print(
    "translucent:",
    group.card.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground),
    "alpha buffer:",
    handle.format().alphaBufferSize() if handle is not None else None,
    "pos / screen area:",
    group.card.pos(),
    (handle.screen().availableGeometry() if handle is not None else None),
)

# 点第二项切页
group.card.items[2].clicked.emit()
app.processEvents()
print("page after 购买订单入库:", win.tabs.tabText(win.tabs.currentIndex()))
print("card hidden after click:", not group.card.isVisible())
print(
    "checked item:",
    [i.title_text for i in group.card.items if i.is_checked()],
    "checked group:",
    [g.text() for g in win.nav_groups if g.isChecked()],
)

# 合成图：当前页打勾，鼠标停在「待购买」那一行
compose(OUT / "2_window_menu.png", group, extra_hover=group.card.items[1])
print("composed:", (OUT / "2_window_menu.png").exists())

# 库存那组：三项，当前页「库位图」打勾
stock = win.nav_groups[0]
win.tabs.setCurrentWidget(win.map)
app.processEvents()
compose(OUT / "4_window_stock.png", stock, extra_hover=stock.card.items[2])

# ---- 切到单页：分组不再高亮 ----
win.tabs.setCurrentWidget(win.bom)
app.processEvents()
print(
    "bom checked:",
    [b.text() for b in win.nav_buttons.values() if b.isChecked()],
    "groups:",
    [g.text() for g in win.nav_groups if g.isChecked()],
)

# ---- 焊接关掉：下拉里的那一项变灰 ----
with mock.patch.object(control, "weld_enabled", return_value=False), mock.patch.object(
    control, "weld_message", return_value="本周维护，焊接辅助暂停。"
):
    win._apply_control()
    item = win.nav_items[win.weld]
    print("weld item:", item.isEnabled(), item.toolTip())
compose(OUT / "3_window_weld_off.png", win.nav_groups[2])

print("shots in", OUT)
