"""板子库：每份导入的 BOM / 焊接 BOM 各存一份，按名字 + 时间挑。

BOM 分析页和焊接辅助页共用这一个弹窗：名字可以重复，靠导入时间区分。
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QFontMetricsF,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import bom as bom_mod
from ..store import BomBoard, Store


class FlowLayout(QLayout):
    """按宽度自动换行的格子布局（板子卡片用）。"""

    def __init__(self, parent: QWidget | None = None, margin: int = 0, spacing: int = 10):
        super().__init__(parent)
        self._items: list = []
        self._spacing = spacing
        self.setContentsMargins(margin, margin, margin, margin)

    def addItem(self, item) -> None:  # noqa: N802 - Qt 命名
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):  # noqa: N802
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int):  # noqa: N802
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self):  # noqa: N802
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def spacing_px(self) -> int:
        """格子之间的空隙（方向键按列跳要用）。"""
        return self._spacing

    def sizeHint(self) -> QSize:  # noqa: N802
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # noqa: N802
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(
            margins.left() + margins.right(), margins.top() + margins.bottom()
        )

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        margins = self.contentsMargins()
        area = rect.adjusted(margins.left(), margins.top(), -margins.right(), -margins.bottom())
        x, y, line_height = area.x(), area.y(), 0
        for item in self._items:
            hint = item.sizeHint()
            next_x = x + hint.width() + self._spacing
            if next_x - self._spacing > area.right() and line_height > 0:
                x = area.x()
                y = y + line_height + self._spacing
                next_x = x + hint.width() + self._spacing
                line_height = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x
            line_height = max(line_height, hint.height())
        return y + line_height - rect.y() + margins.bottom()


class BoardThumb(QWidget):
    """卡片顶上的板图：有图就整块铺进去，没图画虚线占位。

    占位文案分两种：纯 BOM 档案本来就没有板图；焊接档案是 3D 画布里截的，
    还没截到的时候只是「等一下就有」，不能写成「纯 BOM」。
    """

    HEIGHT = 104
    HINT_BOM = "纯 BOM · 没有板图"
    HINT_WELD = "焊接 · 还没截到板图"
    HINT_WELD_SUB = "打开 3D 预览会自动补图"

    def __init__(
        self,
        image: QImage | None = None,
        parent: QWidget | None = None,
        kind: str = "bom",
    ):
        super().__init__(parent)
        self._kind = "weld" if kind == "weld" else "bom"
        self._image = image if image is not None and not image.isNull() else None
        self._pix = QPixmap.fromImage(self._image) if self._image is not None else None
        self.setFixedHeight(self.HEIGHT)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def has_image(self) -> bool:
        return self._pix is not None

    def placeholder(self) -> str:
        """没图时卡上那行字（有图就返回空串）。"""
        if self._pix is not None:
            return ""
        return self.HINT_WELD if self._kind == "weld" else self.HINT_BOM

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
        )
        rect = QRectF(self.rect())
        clip = QPainterPath()
        # 上面两角跟着卡片圆角，下面两角留直角（Winding 才是并集，
        # OddEven 会把两块重叠的部分挖掉，只剩顶上一条）
        clip.setFillRule(Qt.FillRule.WindingFill)
        clip.addRoundedRect(rect, 12, 12)
        clip.addRect(QRectF(0, 12, rect.width(), rect.height() - 12))
        painter.setClipPath(clip)
        if self._pix is None:
            painter.fillRect(rect, QColor("#f7f9fc"))
            painter.setPen(QPen(QColor("#d5dde8"), 1, Qt.PenStyle.DashLine))
            painter.drawRoundedRect(rect.adjusted(8, 8, -8, -8), 8, 8)
            painter.setPen(QColor("#9aa4b4"))
            font = painter.font()
            font.setPointSizeF(8.5)
            painter.setFont(font)
            # 焊接档案多一行小字，说明图是会自动补的，别让人以为坏了
            title = self.placeholder()
            if self._kind == "weld":
                title_font = QFont(font)
                title_font.setPointSizeF(8.5)
                sub_font = QFont(font)
                sub_font.setPointSizeF(7.5)
                fm_title = QFontMetricsF(title_font)
                fm_sub = QFontMetricsF(sub_font)
                gap = 3.0
                top = rect.y() + (rect.height() - fm_title.height() - gap - fm_sub.height()) / 2
                painter.setFont(title_font)
                painter.setPen(QColor("#9aa4b4"))
                painter.drawText(
                    QRectF(rect.x(), top, rect.width(), fm_title.height()),
                    Qt.AlignmentFlag.AlignCenter,
                    title,
                )
                painter.setFont(sub_font)
                painter.setPen(QColor("#aab3c2"))
                painter.drawText(
                    QRectF(
                        rect.x(),
                        top + fm_title.height() + gap,
                        rect.width(),
                        fm_sub.height(),
                    ),
                    Qt.AlignmentFlag.AlignCenter,
                    self.HINT_WELD_SUB,
                )
            else:
                painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, title)
            painter.end()
            return
        painter.fillRect(rect, QColor("#eef2f8"))
        scaled = self._pix.scaled(
            self.size(),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        x = (self.width() - scaled.width()) // 2
        y = (self.height() - scaled.height()) // 2
        painter.drawPixmap(x, y, scaled)
        painter.end()


class BomBoardCard(QFrame):
    """一张板子卡片：板图、名字、导入时间、行数/根件。"""

    picked = Signal(int)
    activated = Signal(int)
    menuRequested = Signal(int, QPoint)

    WIDTH = 246
    IMAGE_H = BoardThumb.HEIGHT
    HEIGHT = 184

    def __init__(
        self,
        board: BomBoard,
        parent: QWidget | None = None,
        image: QImage | None = None,
    ):
        super().__init__(parent)
        self.board = board
        self.setObjectName("boardCard")
        self.setProperty("selected", False)
        self.setFixedWidth(self.WIDTH)
        self.setFixedHeight(self.HEIGHT)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(self._tooltip())

        menu_btn = QToolButton()
        menu_btn.setObjectName("boardMenu")
        menu_btn.setText("⋯")
        menu_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        menu_btn.setToolTip("重命名 / 删除 / 存成 BOM 文件")
        menu_btn.clicked.connect(
            lambda: self.menuRequested.emit(
                self.board.id, menu_btn.mapToGlobal(menu_btn.rect().bottomLeft())
            )
        )

        name = QLabel(self._elide(board.name, self.WIDTH - 56))
        name.setObjectName("boardName")
        name.setToolTip(board.name)

        tag = QLabel(board.kind_text)
        tag.setObjectName("boardTag")

        head = QHBoxLayout()
        head.setSpacing(6)
        head.addWidget(name, 1)
        head.addWidget(tag)
        head.addWidget(menu_btn)

        meta = QLabel(f"🕘 {board.created_at}　·　{board.rows} 行")
        meta.setObjectName("boardMeta")

        detail = board.root or board.source or "—"
        foot = QLabel(self._elide(f"根件 {detail}" if board.root else detail, self.WIDTH - 28))
        foot.setObjectName("boardMeta")
        foot.setToolTip(detail)

        body = QWidget(self)
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(12, 8, 8, 10)
        body_layout.setSpacing(4)
        body_layout.addLayout(head)
        body_layout.addWidget(meta)
        body_layout.addWidget(foot)

        self.thumb = BoardThumb(image, self, kind=board.kind)
        frame = QVBoxLayout(self)
        frame.setContentsMargins(1, 1, 1, 1)
        frame.setSpacing(0)
        frame.addWidget(self.thumb)
        frame.addWidget(body, 1)

    @staticmethod
    def _elide(text: str, width: int) -> str:
        metrics = QFontMetrics(QLabel().font())
        return metrics.elidedText(text, Qt.TextElideMode.ElideRight, max(width, 40))

    def _tooltip(self) -> str:
        board = self.board
        lines = [f"{board.name}", f"导入时间：{board.created_at}", f"行数：{board.rows}"]
        if board.root:
            lines.append(f"根件：{board.root}")
        if board.source:
            lines.append(f"来源：{board.source}")
        if board.has_image:
            lines.append("板图：有（焊接辅助 3D 抓的）")
        elif board.kind == "weld":
            lines.append("板图：还没有（开着焊接页开一次 3D 预览会自动补）")
        else:
            lines.append("板图：没有（纯 BOM 档案）")
        lines.append("双击直接载入")
        return "\n".join(lines)

    def set_selected(self, selected: bool) -> None:
        self.setProperty("selected", bool(selected))
        self.style().unpolish(self)
        self.style().polish(self)

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self.picked.emit(self.board.id)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.activated.emit(self.board.id)
        super().mouseDoubleClickEvent(event)


class BomLibraryDialog(QDialog):
    """列出所有存过的板子；选中返回 ``chosen``（0 表示没选）。"""

    changed = Signal()

    def __init__(
        self,
        store: Store,
        current_id: int = 0,
        parent: QWidget | None = None,
        save_current=None,
        title: str = "板子库",
    ):
        super().__init__(parent)
        self.store = store
        self.chosen = 0
        self._current_id = int(current_id or 0)
        self._cards: list[BomBoardCard] = []
        self._images: dict[int, QImage | None] = {}
        self._save_current = save_current

        self.setWindowTitle(title)
        self.resize(820, 560)

        head = QLabel(
            "名字可以重复，靠导入时间区分；点一下选中，双击或回车直接载入。\n"
            "焊接辅助开的板子在 3D 预览里自动截板图，纯 BOM 导入的没有图。"
        )
        head.setObjectName("hint")

        self.search = QLineEdit()
        self.search.setPlaceholderText("搜名字 / 根件 / 来源 / 时间…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._reload)
        self.search.installEventFilter(self)

        save_btn = QPushButton("存当前 BOM…")
        save_btn.setToolTip("把现在 BOM 分析页里的 BOM 另存一份（名字可重复，会记时间）")
        save_btn.clicked.connect(self._save_clicked)
        save_btn.setVisible(self._save_current is not None)

        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(self.search, 1)
        top.addWidget(save_btn)

        self.holder = QWidget()
        self.flow = FlowLayout(self.holder, margin=0, spacing=10)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setWidget(self.holder)
        self.scroll.viewport().setAutoFillBackground(False)
        self.holder.setAutoFillBackground(False)

        # 空状态直接盖在列表区里居中，比放在底栏更像样
        self.empty = QLabel(
            "还没有存过板子。\n\n"
            "在 BOM 分析页导入时填个「板子名」就会自动存一份；\n"
            "焊接辅助读到 BOM 也会自动存。\n"
            "名字可以重复，列表里按导入时间区分。",
            self.scroll.viewport(),
        )
        self.empty.setObjectName("hint")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setWordWrap(True)
        self.empty.hide()

        self.count = QLabel("")
        self.count.setObjectName("hint")

        self.load_btn = QPushButton("载入")
        self.load_btn.setObjectName("accent")
        self.load_btn.setEnabled(False)
        self.load_btn.clicked.connect(self._accept_selected)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        foot.addWidget(self.count, 1)
        foot.addWidget(cancel)
        foot.addWidget(self.load_btn)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 12)
        layout.setSpacing(10)
        layout.addWidget(head)
        layout.addLayout(top)
        layout.addWidget(self.scroll, 1)
        layout.addLayout(foot)

        self._reload()

    # ---------------- 列表 ----------------
    def _sync_scroll_height(self) -> None:
        """卡片换行后滚动区要有足够高度，不然最后一行会被裁掉。"""
        width = max(self.scroll.viewport().width(), 1)
        self.holder.setMinimumHeight(self.flow.heightForWidth(width) + 4)
        self._place_empty()

    def _place_empty(self) -> None:
        viewport = self.scroll.viewport()
        margin = 24
        self.empty.setGeometry(
            margin,
            margin,
            max(viewport.width() - margin * 2, 40),
            max(viewport.height() - margin * 2, 40),
        )

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._sync_scroll_height()

    def _reload(self) -> None:
        keyword = self.search.text()
        boards = self.store.bom_boards(keyword)
        while self.flow.count():
            item = self.flow.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.deleteLater()
        self._cards = []
        alive = {board.id for board in boards}
        for stale in [bid for bid in self._images if bid not in alive]:
            self._images.pop(stale, None)
        for board in boards:
            card = BomBoardCard(board, self.holder, image=self._board_image(board))
            card.picked.connect(self._select)
            card.activated.connect(self._activate)
            card.menuRequested.connect(self._menu)
            self.flow.addWidget(card)
            self._cards.append(card)
        self.empty.setVisible(not boards)
        self.empty.raise_()
        self.count.setText(f"共 {len(boards)} 份" if boards else "还没有存过板子")
        self.holder.adjustSize()
        self.flow.invalidate()
        self._sync_scroll_height()
        current = next((c for c in self._cards if c.board.id == self._current_id), None)
        if current is None and self._cards:
            current = self._cards[0]
        self._select(current.board.id if current else 0)

    def _board_image(self, board: BomBoard) -> QImage | None:
        """卡片的板图：同一个库位只从库里读一次，搜索时不用反复解 PNG。"""
        if not board.has_image:
            return None
        if board.id not in self._images:
            data = self.store.bom_board_image(board.id)
            image = QImage()
            self._images[board.id] = image if data and image.loadFromData(data) else None
        return self._images[board.id]

    def _select(self, board_id: int) -> None:
        self.chosen = int(board_id or 0)
        for card in self._cards:
            card.set_selected(card.board.id == self.chosen)
        self.load_btn.setEnabled(self.chosen > 0)

    def _activate(self, board_id: int) -> None:
        self._select(board_id)
        self._accept_selected()

    # ---------------- 键盘 ----------------
    def _columns(self, width: int | None = None) -> int:
        """现在一排放得下几张卡片，方向键上下按列跳。"""
        spacing = self.flow.spacing_px()
        step = BomBoardCard.WIDTH + spacing
        if width is None:
            width = self.scroll.viewport().width()
        return max(1, (max(width, step) + spacing) // step)

    def _move_selection(self, step: int) -> None:
        if not self._cards:
            return
        ids = [card.board.id for card in self._cards]
        try:
            index = ids.index(self.chosen)
        except ValueError:
            index = 0
        else:
            index = (index + step) % len(ids)
        self._select(ids[index])
        self.scroll.ensureWidgetVisible(self._cards[index])

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        key = event.key()
        strides = {
            Qt.Key.Key_Left: -1,
            Qt.Key.Key_Right: 1,
            Qt.Key.Key_Up: -self._columns(),
            Qt.Key.Key_Down: self._columns(),
        }
        if key in strides and self._cards:
            self._move_selection(strides[key])
            event.accept()
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.chosen:
            self._accept_selected()
            event.accept()
            return
        super().keyPressEvent(event)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt 命名
        # 搜索框有焦点时方向键/回车也当浏览用，省得先点一下卡片
        if obj is self.search and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self.keyPressEvent(event)
                return True
            if key in (Qt.Key.Key_Left, Qt.Key.Key_Right) and not self.search.text():
                self.keyPressEvent(event)
                return True
        return super().eventFilter(obj, event)

    def _accept_selected(self) -> None:
        if self.chosen:
            self.accept()

    def _save_clicked(self) -> None:
        if self._save_current is None:
            return
        board_id = self._save_current(self)
        if board_id:
            self._current_id = board_id
            self._reload()
            self.changed.emit()

    # ---------------- 卡片菜单 ----------------
    def _menu(self, board_id: int, pos: QPoint) -> None:
        board = self.store.bom_board(board_id)
        if board is None:
            return
        from PySide6.QtWidgets import QInputDialog, QMessageBox

        menu = QMenu(self)
        act_rename = menu.addAction("重命名…")
        act_export = menu.addAction("导出成 BOM 文件（CSV）…")
        menu.addSeparator()
        act_delete = menu.addAction("删除")
        picked = menu.exec(pos)
        if picked is act_rename:
            name, ok = QInputDialog.getText(self, "重命名板子", "名字：", text=board.name)
            if ok and name.strip():
                self.store.rename_bom_board(board_id, name)
                self._reload()
                self.changed.emit()
        elif picked is act_delete:
            answer = QMessageBox.question(
                self,
                "删除板子",
                f"删除「{board.name}」（{board.created_at}）？\n"
                "只删这份档案，当前 BOM 表和库存都不动。",
            )
            if answer == QMessageBox.StandardButton.Yes:
                self.store.delete_bom_board(board_id)
                if self._current_id == board_id:
                    self._current_id = 0
                self._reload()
                self.changed.emit()
        elif picked is act_export:
            self._export(board)

    def _export(self, board: BomBoard) -> None:
        from pathlib import Path

        from PySide6.QtWidgets import QFileDialog, QMessageBox

        rows = self.store.bom_board_rows(board.id)
        if not rows:
            QMessageBox.information(self, "没有可导出的行", "这份档案里没有父件/子件/用量。")
            return
        safe = "".join(ch for ch in board.name if ch not in '\\/:*?"<>|').strip() or "bom"
        path, _ = QFileDialog.getSaveFileName(
            self, "导出 BOM", f"{safe}.csv", "CSV (*.csv)"
        )
        if not path:
            return
        lines = ["父件,子件,用量"]
        for parent, child, qty in rows:
            lines.append(f"{bom_mod._csv(parent)},{bom_mod._csv(child)},{qty:g}")
        Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8-sig")
        QMessageBox.information(self, "已导出", f"{len(rows)} 行 → {path}")
