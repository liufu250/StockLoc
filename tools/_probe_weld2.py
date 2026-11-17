"""焊接页截图：加载真实立创 InteractiveBOM，配一套能对上的演示库存。"""

from __future__ import annotations

import json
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
WEBTMP = TMP / "web"
for sub in ("profile", "cache", "tmp"):
    (WEBTMP / sub).mkdir(parents=True, exist_ok=True)
os.environ.setdefault(
    "QTWEBENGINE_CHROMIUM_FLAGS",
    " --disable-gpu --no-sandbox --disable-dev-shm-usage --in-process-gpu"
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
from stockloc.weld import passive_from_pn, pkg_key  # noqa: E402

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
print("rows:", len(rows), "status:", win.weld.status.text())
if not rows:
    raise SystemExit("没读到 BOM")

groups: list[dict] = []
seen: set[tuple[str, str]] = set()
for row in rows:
    key = (row.value.strip(), row.footprint.strip(), row.model.strip())
    if key in seen:
        continue
    seen.add(key)
    groups.append(
        {
            "value": row.value.strip(),
            "model": row.model.strip(),
            "footprint": row.footprint.strip(),
            "refs": row.refs,
        }
    )
print("groups:", len(groups))
print(json.dumps(groups[:8], ensure_ascii=False, indent=1))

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

matched = sum(1 for row in rows if row.slots)
print("matched rows:", matched, "/", len(rows))
for row in rows[:6]:
    print("  ", row.value, row.footprint, "->", row.location_text, "|", row.match_note)

panel = win.weld.panel
print("panel mode:", panel.mode())
print("panel stats:", getattr(panel, "stats", None) and panel.stats.text())

# 标几组为已焊，让进度和 3D 高亮都有内容
tokens = []
for row in rows:
    token = win.weld._row_token(row)
    if token:
        tokens.append(token)
for token in tokens[:6]:
    win.weld._welded.add(token)
win.weld._refresh_panel()
for _ in range(8):
    app.processEvents()
time.sleep(0.6)

out = TMP / "weld_recommend.png"
win.weld.grab().save(str(out))
print("saved", out)

panel.set_mode("列表") if "列表" in str(panel.mode()) else None
modes = [m for m in ("推荐", "列表", "搜索") ]
print("mode now:", panel.mode())
win.weld.grab().save(str(TMP / "weld_alt.png"))
print("done")
