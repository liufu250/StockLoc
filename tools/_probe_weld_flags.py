"""离屏试：换不同的 Chromium flag 看立创 3D 能不能画出来。用法：py tools\\_probe_weld_flags.py <名字>"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

TAG = sys.argv[1] if len(sys.argv) > 1 else "gpu"

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_SCALE_FACTOR", "2")
os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

ROOT = Path(__file__).resolve().parents[1]
TMP = ROOT / ".promo_tmp"
WEBTMP = TMP / "web"
for sub in ("profile", "cache", "tmp"):
    (WEBTMP / sub).mkdir(parents=True, exist_ok=True)

VARIANTS = {
    # 不给 --disable-gpu，让 GLES3 / WebGPU 正常初始化
    "gpu": "",
    "swiftshader": " --use-gl=angle --use-angle=swiftshader --enable-unsafe-swiftshader",
    "old": " --disable-gpu --in-process-gpu",
}
extra = VARIANTS[TAG]
os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = (
    " --no-sandbox --disable-dev-shm-usage"
    + extra
    + f' --user-data-dir="{WEBTMP / "profile"}"'
    + f' --disk-cache-dir="{WEBTMP / "cache"}"'
)
os.environ["QTWEBENGINE_DISABLE_SANDBOX"] = "1"
os.environ["TMP"] = str(WEBTMP / "tmp")
os.environ["TEMP"] = str(WEBTMP / "tmp")
print("flags:", os.environ["QTWEBENGINE_CHROMIUM_FLAGS"])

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

store = Store(TMP / f"flags_{TAG}.db")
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

stable = 0
prev = None
for i in range(40):
    for _ in range(6):
        app.processEvents()
    time.sleep(0.25)
    img = win.weld.grab().toImage()
    # 取右侧 3D 面板中间一小块，看有没有非黑像素
    w, h = img.width(), img.height()
    lit = 0
    for x in range(int(w * 0.62), w, 37):
        for y in range(int(h * 0.15), int(h * 0.9), 37):
            c = img.pixelColor(x, y)
            if c.red() + c.green() + c.blue() > 90:
                lit += 1
    print(f"t={i * 0.25:.1f}s lit={lit}")
    if lit > 30:
        stable += 1
        if stable >= 3:
            break
    else:
        stable = 0
out = TMP / f"weld_flags_{TAG}.png"
win.weld.grab().save(str(out))
print("saved", out)
