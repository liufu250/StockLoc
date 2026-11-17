"""板子库截图/自检：BOM 页存档、板子库弹窗、导入对话框新增的「板子名」。

    py tools/_check_boards.py [宽] [高]

用 data/stock.db 的副本（.promo_tmp/boards.db），不动真库。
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
    out = tmp / "boards"
    out.mkdir(parents=True, exist_ok=True)
    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(tmp))

    src = ROOT / "data" / "stock.db"
    dst = tmp / "boards.db"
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
    from stockloc.dialogs import BomImportDialog
    from stockloc.main_window import MainWindow
    from stockloc.store import Store
    from stockloc.ui.bom_library import BomLibraryDialog

    store = Store(dst)
    # 造两份同名档案（时间不同）+ 一份焊接档案
    first = store.add_bom_board(
        "控制板", store.bom_board_rows(0) or [("PCB-A", "10K-0603", 6)],
        root="PCB-A", source="BOM_Board1.xlsx", created_at="2026-11-09 14:02",
    )
    second = store.add_bom_board(
        "控制板", [("PCB-A", "10K-0603", 6)], root="PCB-A", source="BOM_Board1.xlsx",
        created_at="2026-11-11 09:21",
    )
    store.add_bom_board(
        "焊接板 A", [{"parent": "焊接板 A", "child": "10K-0603", "qty": 4,
                     "refs": ["R1", "R2", "R3", "R4"], "value": "10K",
                     "footprint": "0603"}],
        root="焊接板 A", source="焊接辅助 · ab12cd34ef", kind="weld",
        created_at="2026-11-10 20:15",
    )

    win = MainWindow(store, DavSettings(local_only=True))
    win.clear_status_message()
    win.resize(width, height)
    win.show()
    win.tabs.setCurrentWidget(win.bom)
    page = win.bom
    page.refresh()
    parents = store.bom_parents()
    if parents:
        page.root.setCurrentText(parents[0])
    page.run()
    for _ in range(8):
        app.processEvents()

    page._board_id = second
    page._sync_board_label()
    for _ in range(4):
        app.processEvents()
    win.grab().save(str(out / "1_bom_page.png"))

    dlg = BomLibraryDialog(store, current_id=second, parent=win)
    dlg.show()
    for _ in range(6):
        app.processEvents()
    dlg.grab().save(str(out / "2_library.png"))

    imp = BomImportDialog(parents[0] if parents else "PCB-A", win)
    imp.resize(760, 560)
    imp.show()
    for _ in range(4):
        app.processEvents()
    imp.grab().save(str(out / "3_import.png"))
    imp.close()
    dlg.close()

    print("boards:", [(b.id, b.name, b.created_at, b.kind, b.rows) for b in store.bom_boards()])
    print("board label:", page.board_label.text())
    print("first/second ids:", first, second)
    store.conn.close()
    win.close()
    print("saved", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
