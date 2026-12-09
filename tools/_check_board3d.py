"""看真 3D 板：板形 + 一比一的元件位，转视角、点选高亮。

数据来自 :func:`stockloc.board_scene.load`（板框 Gerber + 元件坐标来自立创
离线 Html / 坐标文件）。焊接页在「没有可打开的立创 Html」时用它，板子库预览
也可以直接用它 —— 总比一张静态板图强：它是一块可以转的板，每颗元件都在真实
位置上，点一下就知道焊的是哪一颗。
"""

from __future__ import annotations

import sys

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from stockloc import board_scene
from stockloc.store import Store
from stockloc.ui import theme
from stockloc.ui.board3d import Board3DView


def main(argv: list[str]) -> int:
    app = QApplication(argv)
    app.setApplicationName("stockloc")
    theme.apply(app)
    store = Store("data/stock.db")
    boards = store.bom_boards(kind="weld")
    if not boards:
        print("板子库里没有焊接档案")
        return 1
    board = boards[0]
    scene = board_scene.load(store, board).scene
    view = Board3DView()
    view.resize(1100, 700)
    view.setMouseTracking(True)
    view.set_scene(scene, f"{board.name} · 一比一 3D")
    view.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
