"""入库页四种状态截图：空 / 纯文本 / CSV 表格 / 收起侧栏。

    py tools/_check_stock_in_states.py [宽] [高]

读 demo 库的临时副本，不动真库；离屏渲染，不弹窗。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_SCALE_FACTOR", "2")
os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

TMP = ROOT / ".promo_tmp"
TMP.mkdir(parents=True, exist_ok=True)
OUT = TMP / "stock_in"
OUT.mkdir(parents=True, exist_ok=True)
QSettings.setDefaultFormat(QSettings.IniFormat)
QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(TMP))
sys.modules.setdefault("qtwebview2", None)

app = QApplication(sys.argv[:1])
app.setApplicationName("stockloc")

import main as app_main  # noqa: E402

app_main.apply_theme(app)

from stockloc.main_window import MainWindow  # noqa: E402
from stockloc.store import Store  # noqa: E402

DB = TMP / "stock_in_check.db"
for path in (DB, Path(str(DB) + "-wal"), Path(str(DB) + "-shm")):
    if path.exists():
        path.unlink()
store = Store(DB)
box = store.add_box("A 盒", 7, 8, "", 1)
for index, (pn, name, spec, qty) in enumerate(
    [
        ("10K", "贴片电阻", "0603", 200),
        ("100nF", "贴片电容", "0603", 300),
        ("SS34", "肖特基二极管", "SMA", 90),
    ]
):
    store.upsert_part(pn, name, spec, "个")
    store.set_slot(box, 0, index, pn, qty, spec=spec)

TEXT = """立创商城订单 SO2026110700312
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

CSV = TMP / "order_demo.csv"
CSV.write_text(
    "商品名称,规格,封装,数量,单价,备注\n"
    "10kΩ 贴片电阻 1%,0603,0603,100,0.012,C25804\n"
    "100nF 贴片电容 50V X7R ±10%,100nF,0603,200,0.018,C14663\n"
    "SS34 肖特基二极管 40V 3A,SMA,SMA,100,0.090,\n"
    "ESP32-C3-MINI-1 无线模块,SMD,SMD,2,21.500,https://item.taobao.com/item.htm?id=684512300912\n",
    encoding="utf-8",
)

win = MainWindow(store, None)
win.clear_status_message()
win.resize(*(int(arg) for arg in sys.argv[1:3]) if len(sys.argv) >= 3 else (1440, 900))
win.show()
page = win.stock_in
win.tabs.setCurrentWidget(page)


def shot(name: str) -> None:
    for _ in range(10):
        app.processEvents()
    pm = page.grab()
    pm.save(str(OUT / f"{name}.png"))
    header = page.table.horizontalHeader()
    cols = [header.sectionSize(i) for i in range(page.table.columnCount())]
    print(
        f"{name}: page={page.size().toTuple()} px={pm.size().toTuple()}"
        f" mode={page._mode} cols={cols}"
        f" viewport={page.table.viewport().width()}"
        f" hscroll={page.table.horizontalScrollBar().maximum()}"
        f" split={page.split.sizes()}"
    )


shot("1_empty")

page.text.setPlainText(TEXT)
page._offline_parse()
shot("2_offline")
print("offline info:", page.ai_info.text())
print("offline rows:", [page._cell(r, 1) for r in range(page.table.rowCount())])
print("offline qty:", [page._cell(r, 5) for r in range(page.table.rowCount())])

page._apply_path(str(CSV))
shot("3_table")

page._ai_done((ROWS, "（演示数据）", []))
page.panel_toggle.setChecked(False)
shot("4_collapsed")

page.panel_toggle.setChecked(True)
page.view_switch.set_index(0)
page._switch_view(0)
shot("5_table_to_text")

print("file label:", page.file_label.text())
print("switched:", page._mode, "view index:", page.view_switch.index())
print("saved", OUT)
store.conn.close()
win.close()
