"""临时：给板子库弹窗拍张图（有板图 / 纯 BOM 两种卡并排）。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from stockloc.store import Store  # noqa: E402
from stockloc.ui import board_image  # noqa: E402

TMP = ROOT / ".promo_tmp" / "board_img"
DB = TMP / "shot.db"
CANVAS = TMP / "canvas.png"
OUT = TMP / "library.png"

WELD_ROWS = [
    {
        "parent": "灯控板",
        "child": "10K-0603",
        "qty": 6,
        "refs": ["R1", "R2", "R3", "R4", "R5", "R6"],
        "top": ["R1", "R2", "R3"],
        "bottom": ["R4", "R5", "R6"],
        "value": "10K",
        "footprint": "0603",
    },
    {
        "parent": "灯控板",
        "child": "100nF-0603",
        "qty": 4,
        "refs": ["C1", "C2", "C3", "C4"],
        "top": ["C1", "C2"],
        "bottom": ["C3", "C4"],
        "value": "100nF",
        "footprint": "0603",
    },
    {
        "parent": "灯控板",
        "child": "STM32F103C8T6",
        "qty": 1,
        "refs": ["U1"],
        "top": ["U1"],
        "value": "",
        "footprint": "LQFP-48",
        "model": "STM32F103C8T6",
    },
]

BOM_ROWS = [
    ("PCB-A", "PCBA-A", 1),
    ("PCBA-A", "10K-0603", 6),
    ("PCBA-A", "100nF-0603", 4),
    ("PCBA-A", "AMS1117-3.3", 1),
]


def main() -> int:
    if DB.exists():
        DB.unlink()
    store = Store(DB)
    raw = CANVAS.read_bytes()
    picture = board_image.normalize(raw)
    print("raw", len(raw), "normalized", len(picture))

    store.add_bom_board(
        "灯控板 A",
        WELD_ROWS,
        root="灯控板",
        kind="weld",
        source="焊接辅助 · 3f9a2c11",
        created_at="2026-11-18 09:42",
        image=picture,
    )
    store.add_bom_board(
        "灯控板 B 改版",
        WELD_ROWS,
        root="灯控板",
        kind="weld",
        source="焊接辅助 · 81ce0d7a",
        created_at="2026-11-18 10:05",
        image=picture,
    )
    store.add_bom_board(
        "电机小板",
        BOM_ROWS,
        root="PCB-A",
        source="电机小板_BOM.xlsx",
        created_at="2026-11-17 16:20",
    )
    store.add_bom_board(
        "电源板",
        BOM_ROWS,
        root="PCB-A",
        source="电源板_BOM.xlsx",
        created_at="2026-11-17 16:31",
    )

    app = QApplication.instance() or QApplication([])
    import main as app_main

    app_main.apply_theme(app)

    from stockloc.ui.bom_library import BomLibraryDialog

    dlg = BomLibraryDialog(store, current_id=0)
    dlg.resize(930, 640)
    dlg.show()

    def shoot() -> None:
        dlg.setFocus()
        app.processEvents()
        dlg.grab().save(str(OUT), "PNG")
        print("saved", OUT)
        dlg.close()
        app.quit()

    QTimer.singleShot(900, shoot)
    app.exec()
    store.conn.close()
    DB.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
