"""补充宣传截图：变动记录 / 待入库 / 采购单弹窗。

复用 promo_shots.py 的离屏环境和示例数据，输出到 docs/宣传页/shots：
    log.png / pending.png / purchase.png
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import promo_shots as ps  # noqa: E402  （导入时就设好了离屏环境变量）

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_SCALE_FACTOR", "2")

from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

TMP = ROOT / ".promo_tmp"
SHOTS = ROOT / "docs" / "宣传页" / "shots"
TMP.mkdir(parents=True, exist_ok=True)
SHOTS.mkdir(parents=True, exist_ok=True)

QSettings.setDefaultFormat(QSettings.IniFormat)
QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(TMP))
tour = QSettings("stockloc", "tour")
for name in ps.TAB_NAMES:
    tour.setValue(f"seen/{name}", True)
tour.sync()

sys.modules.setdefault("qtwebview2", None)

app = QApplication(sys.argv[:1])
app.setApplicationName("stockloc")

import main as app_main  # noqa: E402

app_main.apply_theme(app)

from stockloc.dav.config import DavSettings  # noqa: E402
from stockloc.demo import seed  # noqa: E402
from stockloc.main_window import MainWindow  # noqa: E402
from stockloc.store import Store  # noqa: E402
from stockloc.ui.purchase_dialog import PurchaseDialog  # noqa: E402

db = TMP / "demo3.db"
for path in (db, TMP / "demo3.db-wal", TMP / "demo3.db-shm"):
    if path.exists():
        path.unlink()
store = Store(db)
seed(store)
ps._fill_demo_box(store)
ps._add_0603_box(store)
store.add_bom_rows(ps.EXTRA_BOM)
for pn, name, spec, unit, qty in ps.MISSING_PARTS:
    store.upsert_part(pn, name, spec, unit)
store.add_bom_rows(
    [("PCBA-CTRL-V1", pn, qty) for pn, _n, _s, _u, qty in ps.MISSING_PARTS]
)

# 采购单出图要有「可下单」的样子：给这批料补上立创编号
for pn, lcsc in (
    ("R-0805-10K", "C17408"),
    ("C-0805-10U-25V", "C15850"),
    ("IC-ESP32-C3-MINI", "C2934567"),
    ("IC-SGM2019", "C2890053"),
    ("IC-STM32F103C8", "C8734"),
    ("IC-TP4056", "C16551"),
    ("CABLE-USB-1M", "C131100"),
    ("HDR-2.54-6P", "C22935"),
    ("CASE-CTRL", "C99001"),
    ("CON-JST-1.25-4P", "C2912356"),
    ("CON-TF-CARD", "C27915"),
    ("FAN-3010", "C45678"),
    ("FUSE-2A", "C20255"),
    ("LED-0805-GRN2", "C2296"),
    ("XTAL-8M", "C27515"),
    ("XTAL-16M", "C13738"),
):
    store.set_part_lcsc(pn, lcsc)

# 变动记录：造几组像样的流水（扣料 / 入库）
box_a = next(b for b in store.boxes() if b.name.startswith("A"))
slots = store.slots(box_a.id)


def _log(action: str, cell: tuple, delta: float, days_ago: int = 0) -> None:
    slot = slots.get(cell)
    if slot is None or not slot.pn:
        return
    before = {
        "pn": slot.pn,
        "qty": slot.qty,
        "note": slot.note,
        "spec": slot.spec,
        "voltage": slot.voltage,
    }
    after = dict(before, qty=(before["qty"] or 0) + delta)
    batch = store.log_stock(action, [(box_a.id, cell[0], cell[1], before, after)])
    if days_ago:
        store.conn.execute(
            "UPDATE stock_log SET ts = datetime(ts, ?) WHERE batch = ?",
            (f"-{days_ago} day", batch),
        )
        store.conn.commit()


_log("扣 20 个 · 焊 R4/R6", (0, 0), -20)
_log("入库 +500", (0, 0), 500)
_log("扣 12 个 · 焊 C7/C8", (0, 4), -12, days_ago=1)
_log("入库 +200 · 立创补货", (0, 1), 200, days_ago=1)
_log("扣 6 个 · 换 Q3", (0, 5), -6, days_ago=3)

# 待入库：两批到货
store.create_pending_batch(
    "立创 2026-11-07 到货",
    "立创商城 SO2026110700312",
    [
        ("IC-ESP32-C3-MINI", 20),
        ("C-0805-10U-25V", 50),
        ("R-0805-10K", 100),
        ("HDR-2.54-6P", 10),
        ("FUSE-2A", 5),
    ],
)
store.create_pending_batch(
    "淘宝 7788990011",
    "淘宝订单 7788990011",
    [
        ("XTAL-16M", 10),
        ("LED-0805-GRN2", 2),
        ("IC-SGM2019", 3),
    ],
)

win = MainWindow(store, DavSettings(local_only=True))
win.resize(1440, 900)
win.show()
for _ in range(8):
    app.processEvents()


def snap(name: str, widget=None, note: str = "") -> None:
    win.clear_status_message()
    win.account_label.setText("本机模式 · 未登录")
    for _ in range(6):
        app.processEvents()
    widget = widget or win
    path = SHOTS / name
    pixmap = widget.grab()
    pixmap.save(str(path))
    print(f"{path}  {pixmap.width()}x{pixmap.height()}  {note}")


# 1) 变动记录
win.tabs.setCurrentWidget(win.stock_log)
win.stock_log.refresh()
win.stock_log.tree.expandAll()
for _ in range(6):
    app.processEvents()
snap("log.png", note="变动记录")


# 2) 待入库
win.tabs.setCurrentWidget(win.pending)
win.pending.refresh()
for _ in range(6):
    app.processEvents()
snap("pending.png", note="待入库")

# 3) 采购单弹窗
win.tabs.setCurrentWidget(win.bom)
win.bom.root.setCurrentText("PCB-CTRL-V1")
win.bom.qty.setValue(20)
win.bom.run()
for _ in range(6):
    app.processEvents()
dlg = PurchaseDialog(store, win.bom.analysis, win)
dlg.show()
dlg._toggle_all(True)
for _ in range(8):
    app.processEvents()
time.sleep(0.3)
snap("purchase.png", dlg, note=f"采购单 · {dlg.windowTitle()}")
dlg.close()

# 4) 识图确认页：拿库位图的格子图当「每格实图」缩略图
from PIL import Image  # noqa: E402

from stockloc.ocr import CellResult  # noqa: E402
from stockloc.ui.ocr_review import OcrReviewDialog  # noqa: E402

map_img = SHOTS / "map.png"
crops = TMP / "crops"
crops.mkdir(exist_ok=True)
gx, gy, cw, ch = 753, 254, 196.14, 172.63  # A 盒 7×8 网格在 2880×1800 里的位置
photo = Image.open(map_img).convert("RGB")
for r in range(3):
    for c in range(8):
        cell = photo.crop(
            (
                round(gx + c * cw + 3),
                round(gy + r * ch + 3),
                round(gx + c * cw + 193),
                round(gy + r * ch + 170),
            )
        )
        cell.save(crops / f"cell_{r}_{c}.png")

ROWS = [
    (0, 0, "R-0603-10K", "贴片电阻", "10kΩ", "", "", 0.97),
    (0, 1, "R-0603-1K", "贴片电阻", "1kΩ", "", "", 0.96),
    (0, 2, "R-0603-100R", "贴片电阻", "100Ω", "", "", 0.93),
    (0, 3, "R-0603-4K7", "贴片电阻", "4.7kΩ", "", "", 0.91),
    (0, 4, "C-0603-100N", "贴片电容", "100nF", "50V", "", 0.95),
    (0, 5, "C-0603-10U", "贴片电容", "10µF", "25V", "", 0.88),
    (0, 6, "C-0603-22P", "贴片电容", "22pF", "50V", "", 0.9),
    (1, 0, "L-0603-10U", "贴片电感", "10µH", "", "", 0.72),
    (1, 1, "LED-0603-RED", "发光二极管", "红灯", "", "", 0.86),
    (1, 3, "D-SS34", "肖特基二极管", "SS34", "40V", "", 0.64),
    (1, 4, "IC-STM32F103C8", "芯片", "LQFP48", "", "", 0.58),
    (1, 5, "IC-CH340C", "芯片", "SOP16", "", "", 0.42),
]
results = [
    CellResult(
        row=r,
        col=c,
        raw=pn,
        crop=str(crops / f"cell_{r}_{c}.png"),
        pn=pn,
        name=name,
        spec=spec,
        voltage=voltage,
        note=note,
        confidence=conf,
        source="AI",
    )
    for r, c, pn, name, spec, voltage, note, conf in ROWS
]
review = OcrReviewDialog(box_a, results, win)
review.resize(1240, 820)
review.show()
for _ in range(10):
    app.processEvents()
time.sleep(0.3)
snap("ocr_review.png", review, note="识图确认")
review.close()

win.close()
print("done")
