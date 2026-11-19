"""临时：真开一份立创焊接 HTML，走完整流程（读 BOM → 存档 → 抓 3D 板图）。"""

from __future__ import annotations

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
DB = TMP / "e2e.db"
HTML = ROOT / "data" / "exports" / "乐享100V2.html"


def main() -> int:
    DB.unlink(missing_ok=True)
    store = Store(DB)
    app = QApplication.instance() or QApplication([])
    import main as app_main

    app_main.apply_theme(app)

    page = wp.WeldPage(store)
    page.resize(1280, 820)
    page.show()

    deadline = time.monotonic() + 150

    def finish(reason: str) -> None:
        timer.stop()
        print("reason", reason)
        print("rows", len(page._rows), "tries", page._img_tries, "done", page._img_done)
        for board in store.bom_boards(kind="weld"):
            print("board", board.id, board.name, "rows", board.rows, "image", board.has_image)
            if board.has_image:
                data = store.bom_board_image(board.id) or b""
                img = QImage()
                img.loadFromData(data)
                print("  bytes", len(data), "size", img.width(), img.height())
        page.grab().save(str(TMP / "weld_live.png"), "PNG")
        page.close()
        app.quit()

    def poll() -> None:
        if page._img_done:
            finish("done")
        elif page._rows and page._img_tries >= wp.IMAGE_TRIES:
            finish("tries")
        elif time.monotonic() > deadline:
            finish("timeout")

    timer = QTimer()
    timer.setInterval(500)
    timer.timeout.connect(poll)
    timer.start()
    QTimer.singleShot(0, lambda: page.open_path(str(HTML)))
    app.exec()
    store.conn.close()
    DB.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
