"""板子库空状态 + 「存当前 BOM…」按钮（BOM 页打开时的形态）。

    py tools/_check_boards_empty.py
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

    out = ROOT / ".promo_tmp" / "boards"
    out.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.TemporaryDirectory()
    store = Store(Path(tmp.name) / "empty.db")

    dlg = BomLibraryDialog(store, save_current=lambda parent: 0)
    dlg.show()
    for _ in range(8):
        app.processEvents()
    dlg.grab().save(str(out / "8_empty.png"))
    print("empty visible:", dlg.empty.isVisible(), "count:", dlg.count.text())

    store.add_bom_board("控制板", [("PCB-A", "10K-0603", 6)], root="PCB-A")
    dlg._reload()
    for _ in range(8):
        app.processEvents()
    dlg.grab().save(str(out / "9_save_button.png"))
    print("cards:", len(dlg._cards), "empty visible:", dlg.empty.isVisible())

    dlg.close()
    store.conn.close()
    tmp.cleanup()
    print("saved", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
