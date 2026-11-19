"""焊接辅助 → 板子库 → BOM 分析整条链自检 + 截图。

    py tools/_check_weld_bom_flow.py

模拟焊接辅助读到一块板（位号/值/封装），确认：
1. 焊接页自动把这板存进板子库（kind=焊接）；
2. BOM 分析页能从板子库载入这份焊接档案并跑齐套分析（不用再导一次 BOM 文件）。
截图：.promo_tmp/boards/10_weld_board_bom.png、11_library_weld.png
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if sys.platform == "win32":
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")


def main() -> int:
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication, QMessageBox

    tmp = ROOT / ".promo_tmp" / "weld_bom"
    out = ROOT / ".promo_tmp" / "boards"
    tmp.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    db = tmp / "flow.db"
    for suffix in ("", "-wal", "-shm"):
        extra = Path(str(db) + suffix)
        if extra.exists():
            extra.unlink()

    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(tmp))

    sys.modules.setdefault("qtwebview2", None)
    app = QApplication(sys.argv[:1])
    app.setApplicationName("stockloc_flow")

    import main as app_main

    app_main.apply_theme(app)

    from stockloc.dav.config import DavSettings
    from stockloc.main_window import MainWindow
    from stockloc.store import Store
    from stockloc.ui.weld_page import WeldPage, WeldRow

    store = Store(db)
    box = store.add_box("A 盒 · 贴片料", 2, 2, "", 1)
    store.set_slot(box, 0, 0, "10K", 24, spec="0603")
    store.set_slot(box, 0, 1, "100nF", 6, spec="0603")

    # 焊接辅助抓到一块板（等价于从立创焊接辅助 HTML 读到位号之后）
    weld = WeldPage(store)
    weld.resize(1440, 860)
    weld._rows = [
        WeldRow(top_refs=["R1", "R2", "R3", "R4"], value="10K", footprint="0603"),
        WeldRow(top_refs=["C1", "C2"], value="100nF", footprint="0603"),
        WeldRow(top_refs=["U1"], model="CH32X035G8U6", footprint="QSOP-28"),
    ]
    weld._archive_label = "灯控板 A"
    weld._match_rows()
    weld._ensure_board()
    weld._refresh_panel()

    boards = store.bom_boards()
    print("weld rows:", len(weld._rows))
    print("boards:", [(b.id, b.name, b.kind, b.rows) for b in boards])
    board = next(b for b in boards if b.kind == "weld")
    print("weld archive:", board.id, board.name, board.source, board.created_at)

    # BOM 分析页：从板子库载入这份焊接档案并分析
    win = MainWindow(store, DavSettings(local_only=True))
    win.clear_status_message()
    win.resize(1907, 1012)
    win.show()
    win.tabs.setCurrentWidget(win.bom)
    page = win.bom
    with mock.patch(
        "stockloc.ui.bom_page.QMessageBox.question",
        return_value=QMessageBox.StandardButton.Yes,
    ):
        loaded = page._load_board(board.id)
    page.run()
    for _ in range(8):
        app.processEvents()

    print("loaded:", loaded)
    print("root:", page.root.currentText())
    print("bom rows:", store.bom_count())
    print("matched:", len(page._matched), "buy:", len(page._buy))
    print("summary:", page.summary.text())
    win.grab().save(str(out / "10_weld_board_bom.png"))

    from stockloc.ui.bom_library import BomLibraryDialog

    dlg = BomLibraryDialog(store, current_id=board.id, parent=win)
    dlg.show()
    for _ in range(6):
        app.processEvents()
    dlg.grab().save(str(out / "11_library_weld.png"))
    dlg.close()

    weld.close()
    win.close()
    store.conn.close()
    print("saved", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
