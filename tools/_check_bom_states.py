"""BOM 页状态截图：默认（已匹配）/ 切到需要采购 / 收起左侧参数。

    py tools/_check_bom_states.py [宽] [高]

读的是 data/stock.db 的副本（.promo_tmp/states.db），不动真库。
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if sys.platform == "win32":
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")


def main(argv: list[str]) -> int:
    width = int(argv[1]) if len(argv) > 1 else 1907
    height = int(argv[2]) if len(argv) > 2 else 1012

    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication

    tmp = ROOT / ".promo_tmp"
    out = tmp / "bom_states"
    out.mkdir(parents=True, exist_ok=True)
    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(tmp))

    src = ROOT / "data" / "stock.db"
    dst = tmp / "states.db"
    shutil.copy2(src, dst)
    for suffix in ("-wal", "-shm"):
        extra = Path(str(src) + suffix)
        if extra.exists():
            shutil.copy2(extra, Path(str(dst) + suffix))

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
    win.clear_status_message()
    win.resize(width, height)
    win.show()
    win.tabs.setCurrentWidget(win.bom)
    page = win.bom
    parents = store.bom_parents()
    if parents:
        page.root.setCurrentText(parents[0])
    page.run()
    for _ in range(8):
        app.processEvents()

    win.grab().save(str(out / "1_matched.png"))

    page.lists.set_index(1)
    page._switch_list(1)
    for _ in range(4):
        app.processEvents()
    win.grab().save(str(out / "2_buy.png"))

    page.panel_toggle.setChecked(False)
    for _ in range(4):
        app.processEvents()
    win.grab().save(str(out / "3_collapsed.png"))

    print("summary:", page.summary.text())
    print(
        f"stack={page.lists_stack.currentIndex()} "
        f"left_visible={page._left_box.isVisible()} "
        f"toggle={page.panel_toggle.text()!r}"
    )
    print("tabs:", [b.text() for b in page.lists.buttons])
    store.conn.close()
    win.close()
    print("saved", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
