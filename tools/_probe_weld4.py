"""焊接页最终截图：等 3D 真的画出来，再聚焦当前这一组（右边对应元件高亮）。"""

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
SHOTS = ROOT / "docs" / "宣传页" / "shots"
TMP.mkdir(parents=True, exist_ok=True)
WEBTMP = TMP / "web"
for sub in ("profile", "cache", "tmp"):
    (WEBTMP / sub).mkdir(parents=True, exist_ok=True)

# 关键：不要 --disable-gpu，立创的 3D 是 WebGPU/GLES3，禁用 GPU 就只剩深色底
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


def _pump(n: int = 12, pause: float = 0.15) -> None:
    for _ in range(n):
        app.processEvents()
    time.sleep(pause)


def _green_count() -> int:
    img = win.weld.grab().toImage()
    w, h = img.width(), img.height()
    green = 0
    for x in range(int(w * 0.62), w, 29):
        for y in range(int(h * 0.15), int(h * 0.9), 29):
            c = img.pixelColor(x, y)
            if c.green() > 70 and c.green() > c.red() * 1.5:
                green += 1
    return green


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

# 等 3D 画出来（最多 2 分钟）
print("waiting for 3D ...")
for i in range(60):
    _pump(4, 0.35)
    g = _green_count()
    if i % 4 == 0:
        print(f"  t={i * 0.35:.0f}s green={g}")
    if g > 25:
        print("3D is up, green =", g)
        break

# 聚焦当前组：让右侧 3D 高亮这一组的位号
if token:
    win.weld._focus_page_row(token)
    _pump(20, 0.25)
    print("focus result:", getattr(win.weld, "_last_focus_result", "n/a"))
    print("status:", win.weld.status.text())

out = TMP / "weld_hl.png"
win.weld.grab().save(str(out))
print("saved", out, "green =", _green_count())
