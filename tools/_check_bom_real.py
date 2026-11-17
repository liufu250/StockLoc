"""诊断：用本机真实数据的副本跑 BOM 分析，复现「BOM 分析有问题」的现场。

    py tools/_check_bom_real.py [根件料号] [数量]

只读真实库的拷贝（.promo_tmp/real.db），不会写 data/stock.db。
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if sys.platform == "win32":
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")


def main(argv: list[str]) -> int:
    root_pn = argv[1] if len(argv) > 1 else "BOM_Board1_PCB1_2026-10-24_整理后"
    qty = int(argv[2]) if len(argv) > 2 else 1

    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication, QLabel

    tmp = ROOT / ".promo_tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(tmp))

    src = ROOT / "data" / "stock.db"
    dst = tmp / "real.db"
    shutil.copy2(src, dst)
    for suffix in ("-wal", "-shm"):
        extra = Path(str(src) + suffix)
        if extra.exists():
            shutil.copy2(extra, Path(str(dst) + suffix))
    print(f"copied {src} -> {dst}")

    sys.modules.setdefault("qtwebview2", None)
    app = QApplication(sys.argv[:1])
    app.setApplicationName("stockloc")

    import main as app_main

    app_main.apply_theme(app)

    from stockloc.dav.config import DavSettings
    from stockloc.main_window import MainWindow
    from stockloc.store import Store

    store = Store(dst)
    win = MainWindow(store, DavSettings(local_only=True))
    win.resize(1907, 1012)
    win.show()
    win.tabs.setCurrentWidget(win.bom)
    page = win.bom
    page.root.setCurrentText(root_pn)
    page.qty.setValue(qty)
    page.run()
    for _ in range(8):
        app.processEvents()

    print("summary:", page.summary.text())
    print("warn   :", page.warn.text()[:400])
    print(
        f"matched={len(page._matched)} buy={len(page._buy)} "
        f"pending={len(page._pending)}"
    )
    print(
        f"trees: matched_rows={page.matched_tree.topLevelItemCount()} "
        f"buy_rows={page.buy_tree.topLevelItemCount()}"
    )
    for label in page.findChildren(QLabel):
        if label.text().startswith("支持多层 BOM"):
            need = label.heightForWidth(label.width())
            print(
                f"tip width={label.width()} height={label.height()} need={need} "
                f"clipped={label.height() < need}"
            )
            print(f"card {label.parentWidget().size()}")
    out = tmp / "bom_real.png"
    win.grab().save(str(out))
    print("saved", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
