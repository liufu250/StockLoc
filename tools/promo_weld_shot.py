"""焊接页最终截图（真实窗口）：等 3D 画出来，再把当前这一组的位号在 3D 里点亮。

必须用真实窗口（不设 QT_QPA_PLATFORM=offscreen）：离屏模式下立创的 WebGPU 3D
画不出来，只有深色底。跑法：`py tools\\promo_weld_shot.py`
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

os.environ.pop("QT_QPA_PLATFORM", None)  # 走 windows 平台，3D 才画得出来
os.environ.setdefault("QT_SCALE_FACTOR", "2")
os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

ROOT = Path(__file__).resolve().parents[1]
TMP = ROOT / ".promo_tmp"
SHOTS = ROOT / "docs" / "宣传页" / "shots"
TMP.mkdir(parents=True, exist_ok=True)
SHOTS.mkdir(parents=True, exist_ok=True)
WEBTMP = TMP / "web"
for sub in ("profile", "cache", "tmp"):
    (WEBTMP / sub).mkdir(parents=True, exist_ok=True)

os.environ.setdefault(
    "QTWEBENGINE_CHROMIUM_FLAGS",
    " --no-sandbox --disable-dev-shm-usage"
    f' --user-data-dir="{WEBTMP / "profile"}"'
    f' --disk-cache-dir="{WEBTMP / "cache"}"',
)
os.environ.setdefault("QTWEBENGINE_DISABLE_SANDBOX", "1")
os.environ.setdefault("TMP", str(WEBTMP / "tmp"))
os.environ.setdefault("TEMP", str(WEBTMP / "tmp"))

sys.path.insert(0, str(ROOT))
sys.modules.setdefault("qtwebview2", None)

from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

QSettings.setDefaultFormat(QSettings.IniFormat)
QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(TMP))

app = QApplication(sys.argv[:1])

import main as app_main  # noqa: E402

app_main.apply_theme(app)

from stockloc.dav.config import DavSettings  # noqa: E402
from stockloc.main_window import MainWindow  # noqa: E402
from stockloc.store import Store  # noqa: E402
from stockloc.ui.weld_page import side_preview_js_refs  # noqa: E402
from stockloc.weld import passive_from_pn, plain  # noqa: E402

DB = TMP / "demo_weld.db"
for path in (DB, TMP / "demo_weld.db-wal", TMP / "demo_weld.db-shm"):
    if path.exists():
        path.unlink()
store = Store(DB)

BOX_ROWS, BOX_COLS = 8, 7
box_id = store.add_box("A 盒 · 贴片料", BOX_ROWS, BOX_COLS, "焊接常用的阻容和芯片")


def _cell(index: int) -> tuple[int, int]:
    return index // BOX_COLS, index % BOX_COLS


win = MainWindow(store, DavSettings(local_only=True))
win.resize(1440, 900)
win.show()
for _ in range(6):
    app.processEvents()

HTML = ROOT / "data" / "exports" / "InteractiveBOM_PCB1_2026-10-30.html"
win.tabs.setCurrentWidget(win.weld)
win.weld.open_path(str(HTML))

deadline = time.time() + 90
while time.time() < deadline and not win.weld._rows:
    app.processEvents()
    time.sleep(0.05)
rows = win.weld._rows
print("rows:", len(rows))
if not rows:
    raise SystemExit("没读到 BOM")


def _tidy(text: str) -> str:
    text = plain(text)
    return text.replace("详情", "").replace("Ω", "").replace(" ", "").strip()


groups: list[dict] = []
seen: set[tuple[str, str, str]] = set()
for row in rows:
    key = (_tidy(row.value), _tidy(row.footprint), _tidy(row.model))
    if key in seen:
        continue
    seen.add(key)
    groups.append(
        {
            "value": _tidy(row.value),
            "model": _tidy(row.model),
            "footprint": _tidy(row.footprint),
        }
    )

index = 0
for group in groups:
    if index >= BOX_ROWS * BOX_COLS:
        break
    footprint = group["footprint"] or ""
    value = group["value"] or ""
    model = group["model"] or ""
    parsed = passive_from_pn(value) if value else None
    if parsed:
        kind = "R" if parsed[0] == "R" else "C"
        pn = f"{kind}-{footprint or '0603'}-{value}".replace(" ", "")
        name = "贴片电阻" if kind == "R" else "贴片电容"
    else:
        pn = model or value
        if not pn:
            continue
        name = "芯片" if "SOT" in footprint.upper() or "QFN" in footprint.upper() else "元件"
    if not pn:
        continue
    store.upsert_part(pn, name=name, spec=footprint, unit="个")
    r, c = _cell(index)
    store.set_slot(box_id, r, c, pn, 200, spec=footprint)
    index += 1
print("seeded:", index, "cells")

win.weld.refresh_stock()
for _ in range(6):
    app.processEvents()
time.sleep(0.4)


def _pump(n: int = 12, pause: float = 0.2) -> None:
    for _ in range(n):
        app.processEvents()
    time.sleep(pause)


panel = win.weld.panel
panel._select_category("top")
_pump(10)

for i in range(8):
    token = panel.recommend_token()
    if not token:
        break
    panel._complete_group(token)
    _pump()

token = panel.recommend_token()
print("current token:", token)

# 等 3D 画出来
for i in range(40):
    _pump(4, 0.3)
    img = win.weld.grab().toImage()
    w, h = img.width(), img.height()
    green = 0
    for x in range(int(w * 0.62), w, 29):
        for y in range(int(h * 0.15), int(h * 0.9), 29):
            c = img.pixelColor(x, y)
            if c.green() > 70 and c.green() > c.red() * 1.5:
                green += 1
    if green > 200:
        print("3D up, green =", green)
        break
else:
    raise SystemExit("3D 没画出来")

# 当前这一组的位号：在 3D 里点亮（和「悬停顶面/底面」用的是同一个引擎接口）
group_row = next((r for r in rows if win.weld._row_token(r) == token), None)
refs = list(getattr(group_row, "refs", []) or [])
print("refs:", len(refs), refs[:12])
win.weld.grab().save(str(TMP / "weld_before.png"))
if refs:
    win.weld._run_js(side_preview_js_refs(refs))
_pump(16, 0.25)

# 立创的 3D 画布是「按需重绘」：不动鼠标它可能不刷新，鼠标扫一下逼它重画
from PySide6.QtCore import QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402

view = win.weld._web
for i in range(6):
    pos = QPointF(view.width() * (0.4 + 0.04 * i), view.height() * (0.5 + 0.02 * i))
    event = QMouseEvent(
        QMouseEvent.Type.MouseMove,
        pos,
        QPointF(view.mapToGlobal(pos.toPoint())),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(view, event)
    _pump(3, 0.2)

out = SHOTS / "weld.png"
win.weld.grab().save(str(TMP / "weld_nopopup.png"))
print("saved base", win.weld.size())

# 悬停库位文字 → 弹出盒子缩略图（真实浮层，_SlotMapTip 是 panel 的子控件，能一起截进来）
try:
    from PySide6.QtWidgets import QTableView  # noqa: E402

    slot = None
    if group_row is not None:
        slots = list(getattr(group_row, "slots", []) or [])
        slot = slots[0] if slots else None
    tables = [t for t in panel.findChildren(QTableView) if t.isVisibleTo(panel)]
    print("tables:", len(tables), "slot:", slot)
    if slot is not None and tables:
        table = max(tables, key=lambda t: t.height())
        model = table.model()
        pos = None
        for col in range(model.columnCount()):
            head = str(model.headerData(col, Qt.Orientation.Horizontal) or "")
            if "库位" in head:
                rect = table.visualRect(model.index(0, col))
                pos = table.viewport().mapToGlobal(rect.center())
                break
        if pos is None:
            rect = table.visualRect(model.index(0, 0))
            pos = table.viewport().mapToGlobal(rect.center())
        print("hover pos:", pos)
        # 直接摆浮层：sender 不是槽位表时 place() 会走 QSize 分支，这里给它一个真的目标矩形
        from PySide6.QtCore import QRect  # noqa: E402

        cell_rect = table.visualRect(model.index(0, 0))
        target = QRect(table.viewport().mapToGlobal(cell_rect.topLeft()), cell_rect.size())
        tip = panel._slotmap
        tip.set_slot(slot, store.box(slot.box_id), store.slots(slot.box_id))
        tip.place(panel, target, pos)
        tip.show()
        tip.raise_()
        _pump(12, 0.25)
        win.weld.grab().save(str(TMP / "weld_popup.png"))
        print("saved popup variant")
except Exception as exc:  # 截图失败也别把整条流水线打断
    print("popup failed:", exc)

win.weld.grab().save(str(out))
print("saved", out)

# 再给几个滚轮放大的版本，挑高亮最明显的一帧
from PySide6.QtGui import QWheelEvent  # noqa: E402

for step in range(1, 5):
    center = QPointF(view.width() / 2.0, view.height() / 2.0)
    glob = QPointF(view.mapToGlobal(center.toPoint()))
    for _ in range(4):
        event = QWheelEvent(
            center,
            glob,
            QPoint(0, 0),
            QPoint(0, 120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        QApplication.sendEvent(view, event)
        _pump(3, 0.2)
    _pump(10, 0.2)
    shot = TMP / f"weld_z{step}.png"
    win.weld.grab().save(str(shot))
    print("zoom shot", shot)
