"""入库解析页整窗截图（带菜单栏和标签页，和别的截图一致）。

顺手把几个控件的相对位置算出来，省得肉眼估指针坐标。
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_SCALE_FACTOR", "2")
os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

ROOT = Path(__file__).resolve().parents[1]
TMP = ROOT / ".promo_tmp"
TMP.mkdir(parents=True, exist_ok=True)
SHOTS = ROOT / "docs" / "宣传页" / "shots"

sys.path.insert(0, str(ROOT))
sys.modules.setdefault("qtwebview2", None)

from PySide6.QtCore import QPoint, QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

QSettings.setDefaultFormat(QSettings.IniFormat)
QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(TMP))

app = QApplication(sys.argv[:1])

import main as app_main  # noqa: E402

app_main.apply_theme(app)

from stockloc.dav.config import DavSettings  # noqa: E402
from stockloc.main_window import MainWindow  # noqa: E402
from stockloc.store import Store  # noqa: E402

DB = TMP / "demo_ai2.db"
for path in (DB, TMP / "demo_ai2.db-wal", TMP / "demo_ai2.db-shm"):
    if path.exists():
        path.unlink()
store = Store(DB)

box_a = store.add_box("A 盒 · 贴片料", 8, 7, "按阻值、容值排的常备料")
box_b = store.add_box("B 盒 · 五金接插", 7, 4, "螺丝、排针、端子和开关")

SEED = [
    ("10K", "贴片电阻", "0603", 200, "1%"),
    ("100nF", "贴片电容", "0603", 300, "50V"),
    ("1uF", "贴片电容", "0603", 180, "25V"),
    ("SS34", "肖特基二极管", "SMA", 90, "40V"),
    ("ESP32-C3-MINI-1", "无线模块", "SMD", 12, "3.3V"),
    ("AMS1117-3.3", "线性稳压器", "SOT-223", 40, "3.3V"),
]
for index, (pn, name, spec, qty, extra) in enumerate(SEED):
    store.upsert_part(pn, name=name, spec=spec, unit="个")
    store.set_slot(box_a, index // 7, index % 7, pn, qty, spec=spec)

for index, pn in enumerate(["M3x8 螺丝", "2.54 排针 1x4", "XH2.54 端子"]):
    store.upsert_part(pn, name="螺丝" if "螺丝" in pn else "排针", spec="", unit="个")
    store.set_slot(box_b, 0, index, pn, 50)

win = MainWindow(store, DavSettings(local_only=True))
win.resize(1440, 900)
win.show()
for _ in range(6):
    app.processEvents()

ORDER_TEXT = """立创商城订单 SO2026110700312
C25804   10kΩ  0603  1%            100只
C14663   100nF 0603  50V X7R ±10%   200只
C15849   1uF   0603  25V X5R ±10%   100只
淘宝订单 7788990011
SS34  SMA  40V 3A                 100只
ESP32-C3-MINI-1  2只  https://item.taobao.com/item.htm?id=684512300912
AMS1117-3.3  SOT-223  3.3V        40只
"""

ROWS = [
    ("10K", "贴片电阻", "0603", 100, "", "", "1%", "C25804", "", ""),
    ("100nF", "贴片电容", "0603", 200, "50V", "X7R", "±10%", "C14663", "", ""),
    ("1uF", "贴片电容", "0603", 100, "25V", "X5R", "±10%", "C15849", "", ""),
    ("SS34", "肖特基二极管", "SMA", 100, "40V", "", "", "", "", "淘宝 7788990011"),
    (
        "ESP32-C3-MINI-1",
        "无线模块",
        "SMD",
        2,
        "3.3V",
        "",
        "",
        "",
        "https://item.taobao.com/item.htm?id=684512300912",
        "",
    ),
    ("AMS1117-3.3", "线性稳压器", "SOT-223", 40, "3.3V", "", "", "", "", ""),
]

SKIPPED = ["价格行「合计 ￥ 86.40」已忽略", "订单号 SO2026110700312 不保存"]

page = win.stock_in
win.tabs.setCurrentWidget(page)
page.text.setPlainText(ORDER_TEXT)
page._ai_done((ROWS, "（演示数据）AI 返回的 JSON 原文", SKIPPED))
for _ in range(8):
    app.processEvents()
time.sleep(0.4)

pm = win.grab()
pm.save(str(SHOTS / "ai_order_full.png"))
print("saved ai_order_full", pm.size())

W, H = pm.width(), pm.height()
print("scale", W / win.width())


def frac(widget, name: str, center: bool = True) -> None:
    """控件在整窗里的相对位置；指针坐标直接照抄。"""
    if widget is None:
        print(f"  {name}: 没有这个控件")
        return
    tl = widget.mapTo(win, QPoint(0, 0))
    if center:
        x = tl.x() + widget.width() / 2
        y = tl.y() + widget.height() / 2
    else:
        x, y = tl.x() + 12, tl.y() + 12
    print(
        "  %-10s (%.3f, %.3f)  px=(%d, %d)  size=%dx%d"
        % (name, x / win.width(), y / win.height(), x * W / win.width(), y * H / win.height(),
           widget.width(), widget.height())
    )


print("控件相对位置：")
frac(page.text, "粘贴框")
frac(page.ai_btn, "AI 解析")
frac(page.add_btn, "加入待入库")
frac(page.table, "结果表顶", center=False)
frac(win.tabs, "标签栏", center=False)
frac(win.tabs.tabBar(), "标签条")
print("done")
