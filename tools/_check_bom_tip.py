"""诊断：BOM 页左侧「分析参数」卡片里的长提示有没有被压扁（文字重叠）。

    py tools/_check_bom_tip.py [宽 高]

用临时库（.promo_tmp/demo.db）离屏跑，不改本机数据。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_SCALE_FACTOR", "1")
if sys.platform == "win32":
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")


def main(argv: list[str]) -> int:
    width = int(argv[1]) if len(argv) > 1 else 1907
    height = int(argv[2]) if len(argv) > 2 else 1012

    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication, QLabel

    tmp = ROOT / ".promo_tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(tmp))
    tour = QSettings("stockloc", "tour")
    for name in ["BOM 分析"]:
        tour.setValue(f"seen/{name}", True)
    tour.sync()

    sys.modules.setdefault("qtwebview2", None)
    app = QApplication(sys.argv[:1])
    app.setApplicationName("stockloc")

    import main as app_main

    app_main.apply_theme(app)

    from stockloc.dav.config import DavSettings
    from stockloc.demo import seed
    from stockloc.main_window import MainWindow
    from stockloc.store import Store

    db = tmp / "demo.db"
    if db.exists():
        db.unlink()
    store = Store(db)
    seed(store)

    win = MainWindow(store, DavSettings(local_only=True))
    win.resize(width, height)
    win.show()
    win.tabs.setCurrentWidget(win.bom)
    for _ in range(8):
        app.processEvents()

    page = win.bom
    print(f"page {page.width()}x{page.height()}")
    for label in page.findChildren(QLabel):
        text = label.text()
        if text.startswith("支持多层 BOM"):
            need = label.heightForWidth(label.width())
            print(
                f"tip width={label.width()} height={label.height()} "
                f"heightForWidth={need} sizeHint={label.sizeHint().height()} "
                f"clipped={label.height() < need}"
            )
            card = label.parentWidget()
            print(f"card {card.width()}x{card.height()} hint={card.sizeHint().height()}")
    out = tmp / "bom_tip.png"
    win.grab().save(str(out))
    print("saved", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
