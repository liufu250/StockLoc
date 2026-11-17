"""试「简图」模式：3D 现在画不出来时，看 2D 板图能不能渲染 + 高亮。"""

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

store = Store(TMP / "flags_simple.db")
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
print("rows:", len(win.weld._rows))


def _pump(n: int = 8, pause: float = 0.25) -> None:
    for _ in range(n):
        app.processEvents()
    time.sleep(pause)


def _stats(tag: str) -> None:
    img = win.weld.grab().toImage()
    w, h = img.width(), img.height()
    bright = green = 0
    for x in range(int(w * 0.62), w, 17):
        for y in range(int(h * 0.12), int(h * 0.95), 17):
            c = img.pixelColor(x, y)
            if c.red() + c.green() + c.blue() > 300:
                bright += 1
            if c.green() > 70 and c.green() > c.red() * 1.5:
                green += 1
    print(f"{tag}: bright={bright} green={green}")


_pump(20, 0.3)
_stats("3d")
win.weld.view_btn.click()
_pump(20, 0.3)
_stats("simple")
win.weld.grab().save(str(TMP / "weld_simple.png"))
print("saved")
