"""离屏试探：焊接页能不能把立创 InteractiveBOM 渲染出来。"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_SCALE_FACTOR", "2")
os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")
os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu --no-sandbox")
os.environ.setdefault("QTWEBENGINE_DISABLE_SANDBOX", "1")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.modules.setdefault("qtwebview2", None)

from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

TMP = ROOT / ".promo_tmp"
TMP.mkdir(parents=True, exist_ok=True)
QSettings.setDefaultFormat(QSettings.IniFormat)
QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(TMP))

app = QApplication(sys.argv[:1])

import main as app_main  # noqa: E402

app_main.apply_theme(app)

from stockloc.dav.config import DavSettings  # noqa: E402
from stockloc.main_window import MainWindow  # noqa: E402
from stockloc.store import Store  # noqa: E402

db = TMP / "probe.db"
if db.exists():
    db.unlink()
store = Store(db)
win = MainWindow(store, DavSettings(local_only=True))
win.resize(1440, 900)
win.show()
for _ in range(6):
    app.processEvents()

html = ROOT / "data" / "exports" / "InteractiveBOM_PCB1_2026-10-30.html"
print("html exists:", html.is_file(), html.stat().st_size if html.is_file() else 0)

win.tabs.setCurrentWidget(win.weld)
win.weld.open_path(str(html))

deadline = time.time() + 40
while time.time() < deadline:
    app.processEvents()
    time.sleep(0.05)
    if win.weld.status.text().startswith("已"):
        pass

print("status:", win.weld.status.text())
print("web:", type(win.weld._web).__name__, "using_web2:", win.weld._using_web2)

shot = win.weld.grab()
out = TMP / "probe_weld.png"
shot.save(str(out))
print("saved", out, shot.width(), shot.height())
