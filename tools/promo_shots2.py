"""AI 采购解析页 + 标签打印面板截图。"""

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
SHOTS.mkdir(parents=True, exist_ok=True)

sys.path.insert(0, str(ROOT))
sys.modules.setdefault("qtwebview2", None)

from PySide6.QtCore import QPoint, QRect, QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

QSettings.setDefaultFormat(QSettings.IniFormat)
QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(TMP))

app = QApplication(sys.argv[:1])

import main as app_main  # noqa: E402

app_main.apply_theme(app)

from stockloc.dav.config import DavSettings  # noqa: E402
from stockloc.dialogs import SlotDialog  # noqa: E402
from stockloc.main_window import MainWindow  # noqa: E402
from stockloc.store import Store  # noqa: E402

DB = TMP / "demo_ai.db"
for path in (DB, TMP / "demo_ai.db-wal", TMP / "demo_ai.db-shm"):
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
print("ai info:", page.ai_info.text())
print("result info:", page.result_info.text())
print("table rows:", page.table.rowCount())

out = SHOTS / "ai_order.png"
pm = page.grab()
pm.save(str(out))
print("saved", out, "logical", page.size(), "pixels", pm.size())

# ---- 标签打印 ----
slot = next(
    s for s in store.search("") if s.pn == "100nF" and s.box_id == box_a
)
dialog = SlotDialog(store, store.box(box_a), slot.row, slot.col, slot, win)
dialog.show()
for _ in range(8):
    app.processEvents()
time.sleep(0.3)
print("dialog:", dialog.size(), "title:", dialog.windowTitle())
panel = dialog.label_panel
# 窄面板会把「尺寸 / 输出」这些字切掉；但直接 setFixedWidth 后布局还没重排，
# grab 出来左边仍是缺的。这里从整窗截图里按面板矩形裁，比例和排版都是真的。
dialog.adjustSize()
for _ in range(10):
    app.processEvents()
time.sleep(0.4)
dpm = dialog.grab()
dpr = dpm.width() / dialog.width()
tl = panel.mapTo(dialog, QPoint(0, 0))
pad = 6
dev = QRect(
    round((tl.x() - pad) * dpr),
    round((tl.y() - pad) * dpr),
    round((panel.width() + pad * 2) * dpr),
    round((panel.height() + pad * 2) * dpr),
)
print("panel:", panel.size(), "crop:", dev)
dpm.copy(dev).save(str(SHOTS / "label_panel.png"))
dpm.save(str(TMP / "label_dialog.png"))
print("saved label shots")
print("done")
