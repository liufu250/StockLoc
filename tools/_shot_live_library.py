"""临时：真跑一份立创 HTML 抓板图，再把「板子库」弹窗拍下来当验收图。"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtGui import QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import stockloc.ui.weld_page as wp  # noqa: E402
from stockloc.store import Store  # noqa: E402

TMP = ROOT / ".promo_tmp" / "board_img"
DB = TMP / "live.db"
OUT = TMP / "library_live.png"
HTML = ROOT / "data" / "exports" / "乐享100V2.html"

BOM_ROWS = [
    {
        "parent": "电源板",
        "child": "TPS5430",
        "qty": 1,
        "refs": ["U1"],
        "value": "",
        "footprint": "SOIC-8",
    },
    {
        "parent": "电源板",
        "child": "22uF-1206",
        "qty": 4,
        "refs": ["C1", "C2", "C3", "C4"],
        "value": "22uF",
        "footprint": "1206",
    },
]


def main() -> int:
    DB.unlink(missing_ok=True)
    store = Store(DB)
    app = QApplication.instance() or QApplication([])
    import main as app_main

    app_main.apply_theme(app)

    store.add_bom_board("电源板", BOM_ROWS, root="PCB-电源", source="导入 BOM")
    store.add_bom_board(
        "电机小板",
        [dict(BOM_ROWS[0], parent="电机小板")],
        root="PCB-电机",
        source="导入 BOM",
    )

    page = wp.WeldPage(store)
    page.resize(1280, 820)
    page.show()

    state = {"board": 0}
    deadline = time.monotonic() + 150
    timer = QTimer()

    def after_capture(ok: bool) -> None:
        timer.stop()
        print("captured", ok, "tries", page._img_tries)
        page.close()
        boards = store.bom_boards()
        for board in boards:
            print("board", board.id, board.name, board.kind, "rows", board.rows, "image", board.has_image)
        weld = [b for b in boards if b.kind == "weld"]
        if not weld:
            app.quit()
            return
        state["board"] = weld[0].id
        QTimer.singleShot(400, shoot)

    def shoot() -> None:
        import stockloc.ui.bom_library as lib

        dlg = lib.BomLibraryDialog(store, current_id=state["board"], parent=None)
        dlg.resize(930, 640)

        def save() -> None:
            dlg.grab().save(str(OUT), "PNG")
            print("saved", OUT, dlg.width(), dlg.height())
            dlg.close()
            app.quit()

        QTimer.singleShot(900, save)
        dlg.show()

    def poll() -> None:
        if page._img_done:
            after_capture(True)
        elif page._rows and page._img_tries >= wp.IMAGE_TRIES:
            after_capture(False)
        elif time.monotonic() > deadline:
            after_capture(False)

    timer.setInterval(400)
    timer.timeout.connect(poll)
    timer.start()
    QTimer.singleShot(0, lambda: page.open_path(str(HTML)))
    app.exec()
    store.conn.close()
    DB.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
