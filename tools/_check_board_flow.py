"""板子库换行：窄窗口下卡片应折行、滚动区高度跟着长（不裁切）。

    py tools/_check_board_flow.py
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if sys.platform == "win32":
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")


def main() -> int:
    from PySide6.QtWidgets import QApplication

    app = QApplication(sys.argv[:1])
    import main as app_main

    app_main.apply_theme(app)

    from stockloc.store import Store
    from stockloc.ui.bom_library import BomLibraryDialog

    tmp = tempfile.TemporaryDirectory()
    store = Store(Path(tmp.name) / "flow.db")
    names = ["控制板 V2", "灯板", "电机驱动", "传感器板", "电源板", "转接板"]
    for name in names:
        store.add_bom_board(
            name, [("PCB-A", "10K-0603", 4), ("PCB-A", "100nF-0603", 2)], root="PCB-A"
        )

    out = ROOT / ".promo_tmp" / "boards"
    out.mkdir(parents=True, exist_ok=True)

    dlg = BomLibraryDialog(store, parent=None)
    dlg.resize(560, 420)
    dlg.show()
    for _ in range(10):
        app.processEvents()
    dlg.grab().save(str(out / "6_library_narrow.png"))
    rows = sorted({card.y() for card in dlg._cards})
    print("cards:", len(dlg._cards), "rows:", rows, "holder h:", dlg.holder.height())
    print("last card bottom:", max(c.bottom() for c in dlg._cards), "viewport:", dlg.scroll.viewport().height())

    dlg.resize(820, 560)
    for _ in range(10):
        app.processEvents()
    dlg.grab().save(str(out / "7_library_wide.png"))
    rows = sorted({card.y() for card in dlg._cards})
    print("wide rows:", rows, "holder h:", dlg.holder.height())

    dlg.close()
    store.conn.close()
    tmp.cleanup()
    print("saved", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
