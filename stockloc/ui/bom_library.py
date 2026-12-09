"""板子库：每份导入的 BOM / 焊接 BOM 各存一份，按名字 + 时间挑。

备料页和焊接辅助页共用这一个弹窗：名字可以重复，靠导入时间区分。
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
    QSplitter,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from pathlib import Path

from .. import board_files, bom as bom_mod
from ..store import BomBoard, Store

# 占位文案按档案类型分（焊接 / 只有制版 / 纯 BOM）：放在类后面统一维护
HINT_BY_KIND: dict[str, str] = {}
HINT_SUB_BY_KIND: dict[str, str] = {}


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

    占位文案分三种：纯 BOM 档案本来就没有板图；焊接档案是 3D 画布里截的，
    还没截到的时候只是「等一下就有」；只有制版文件的档案由 Gerber 现画。
    """

    HEIGHT = 104
    HINT_BOM = "纯 BOM · 没有板图"
    HINT_WELD = "焊接 · 还没截到板图"
    HINT_WELD_SUB = "打开 3D 预览会自动补图"
    HINT_FAB = "制版文件 · 光板图"
    HINT_FAB_SUB = "由 Gerber 画出"

    def __init__(
        self,
        image: QImage | None = None,
        parent: QWidget | None = None,
        kind: str = "bom",
    ):
        super().__init__(parent)
        self._kind = kind if kind in ("weld", "fab") else "bom"
        self._image = image if image is not None and not image.isNull() else None
        self._pix = QPixmap.fromImage(self._image) if self._image is not None else None
        self.setFixedHeight(self.HEIGHT)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_kind(self, kind: str, has_fab: bool = False) -> None:
        """只画了光板（没有焊接截图的）档案：占位文案换个说法。"""
        self._kind = (
            kind if kind in ("weld", "fab") else ("fab" if has_fab else "bom")
        )

    def has_image(self) -> bool:
        return self._pix is not None

    def placeholder(self) -> str:
        """没图时卡上那行字（有图就返回空串）。"""
        if self._pix is not None:
            return ""
        return HINT_BY_KIND.get(self._kind, self.HINT_BOM)

    def sub_hint(self) -> str:
        return HINT_SUB_BY_KIND.get(self._kind, "")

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
            # 焊接 / 制版档案多一行小字，说明图是从哪来的，别让人以为坏了
            title = self.placeholder()
            sub = self.sub_hint()
            if sub:
                title_font = QFont(font)
                title_font.setPointSizeF(8.5)
                sub_font = QFont(font)
                sub_font.setPointSizeF(7.5)
                fm_title = QFontMetricsF(title_font)
                fm_sub = QFontMetricsF(sub_font)
                gap = 3.0
                top = (
                    rect.y()
                    + (rect.height() - fm_title.height() - gap - fm_sub.height()) / 2
                )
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
                    sub,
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


HINT_BY_KIND.update(
    {
        "weld": BoardThumb.HINT_WELD,
        "fab": BoardThumb.HINT_FAB,
        "bom": BoardThumb.HINT_BOM,
    }
)
HINT_SUB_BY_KIND.update(
    {
        "weld": BoardThumb.HINT_WELD_SUB,
        "fab": BoardThumb.HINT_FAB_SUB,
    }
)


def _image_stamp(board: BomBoard) -> str:
    """板图缓存的失效标记：焊接截图 sha1 + 制版文件 sha1。"""
    fab = board.file(board_files.FAB) or {}
    return f"{board.image_sha1 or ''}|{fab.get('sha1') or ''}"


def board_image(
    store: Store,
    board: BomBoard,
    images: dict[int, QImage | None] | None = None,
    stamps: dict[int, str] | None = None,
) -> QImage | None:
    """一份档案的板图：焊接截图优先，没有就用制版文件现画一张光板图。

    板子库弹窗和首页共用这一份（缓存按「图或制版文件的 sha1」失效：
    重新截图 / 换了 Gerber，卡片跟着变）。
    """
    stamp = _image_stamp(board)
    cached = (images or {}).get(board.id)
    if cached is not None and (stamps or {}).get(board.id) == stamp:
        return cached
    image = None
    if board.has_image:
        data = store.bom_board_image(board.id)
        image = QImage()
        if not (data and image.loadFromData(data)):
            image = None
    if image is None and board.file(board_files.FAB):
        pix = board_files.fab_thumb(
            store, board, QSize(BomBoardCard.WIDTH - 2, BoardThumb.HEIGHT)
        )
        if pix is not None and not pix.isNull():
            image = pix.toImage()
    if images is not None:
        images[board.id] = image
    if stamps is not None:
        stamps[board.id] = stamp
    return image


def _kb(size: int) -> str:
    """文件大小的人话（卡片提示用）。"""
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} MB"
    if size >= 1024:
        return f"{size // 1024} KB"
    return f"{size} B"


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


class BomBoardCard(QFrame):
    """一张板子卡片：板图、名字、导入时间、行数/根件。"""

    picked = Signal(int)
    activated = Signal(int)
    menuRequested = Signal(int, QPoint)

    WIDTH = 246
    IMAGE_H = BoardThumb.HEIGHT
    HEIGHT = 198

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
        foot = QLabel(
            self._elide(f"根件 {detail}" if board.root else detail, self.WIDTH - 28)
        )
        foot.setObjectName("boardMeta")
        foot.setToolTip(detail)

        body = QWidget(self)
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(12, 8, 8, 10)
        body_layout.setSpacing(4)
        body_layout.addLayout(head)
        body_layout.addWidget(meta)
        body_layout.addLayout(self._files_row(board))
        body_layout.addWidget(foot)

        self.thumb = BoardThumb(image, self, kind=board.kind)
        self.thumb.set_kind(board.kind, bool(board.files.get(board_files.FAB)))
        frame = QVBoxLayout(self)
        frame.setContentsMargins(1, 1, 1, 1)
        frame.setSpacing(0)
        frame.addWidget(self.thumb)
        frame.addWidget(body, 1)

    def _files_row(self, board: BomBoard) -> QHBoxLayout:
        """档案带着哪几样文件：3D版图 / BOM / 制版 / 坐标（有就点亮）。"""
        row = QHBoxLayout()
        row.setSpacing(4)
        row.setContentsMargins(0, 0, 0, 0)
        for role in board_files.ROLES:
            chip = QLabel(board_files.short(role))
            chip.setObjectName("fileChip")
            chip.setProperty("on", "1" if board.file(role) else "0")
            record = board.file(role)
            tip = board_files.label(role)
            if record:
                tip += f"\n{record.get('name') or ''}"
                if record.get("bytes"):
                    tip += f"\n{_kb(int(record['bytes']))}"
                if record.get("added"):
                    tip += f" · {record['added']}"
            else:
                tip += "\n还没有（右键「文件」可以上传）"
            chip.setToolTip(tip)
            row.addWidget(chip)
        row.addStretch(1)
        return row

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
        elif board.file(board_files.FAB):
            lines.append("板图：由制版文件现画的光板图")
        elif board.kind == "weld":
            lines.append("板图：还没有（开着焊接页开一次 3D 预览会自动补）")
        else:
            lines.append("板图：没有（纯 BOM 档案）")
        for role in board_files.ROLES:
            record = board.file(role)
            if record:
                lines.append(
                    f"{board_files.short(role)}：{record.get('name') or '（旧记录）'}"
                )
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


class BoardFilesPanel(QFrame):
    """选中那张板子带着的文件：立创 Html / BOM / 制版 / 坐标，各管各的。

    每样都能单独上传、替换、导出、删掉：换一份 Html 不动 BOM，换一份制版
    不动坐标。文件按 sha1 进库、跟着板图那条同步通道走，换台电脑也在。
    """

    changed = Signal()

    ROLES_ORDER = board_files.ROLES

    def __init__(self, store: Store, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self._board: BomBoard | None = None
        self._html_names: dict[int, str] = {}
        self.setObjectName("boardFiles")
        self._rows: dict[str, tuple[QLabel, QLabel, QPushButton, QPushButton]] = {}

        title = QLabel("文件")
        title.setObjectName("boardName")

        hint = QLabel(
            "每一项都能单独上传 / 替换；有 Html 就是真 3D，\n"
            "只有制版文件也能画光板 3D。"
        )
        hint.setObjectName("hint")
        hint.setWordWrap(True)

        self.empty = QLabel("选中一张板子，就能给它单独上传文件。")
        self.empty.setObjectName("hint")

        grid = QVBoxLayout()
        grid.setSpacing(6)
        for role in self.ROLES_ORDER:
            grid.addWidget(self._build_row(role))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        layout.addWidget(title)
        layout.addWidget(hint)
        layout.addSpacing(4)
        layout.addLayout(grid)
        layout.addWidget(self.empty)
        # 行数不多，全部顶到上面：下拉里剩多少空白都留在下面
        layout.addStretch(1)
        self.set_board(None)

    def _build_row(self, role: str) -> QWidget:
        item = board_files.info(role)
        name = QLabel(item.label)
        name.setObjectName("boardMeta")
        name.setToolTip(item.tip)

        # 文件名可能很长：单独一行、可省略，鼠标停上去看完整路径
        value = QLabel("—")
        value.setObjectName("hint")
        value.setWordWrap(False)
        value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        value.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

        pick = QPushButton("上传…")
        pick.setToolTip(item.tip)
        pick.clicked.connect(lambda _=False, r=role: self._pick(r))

        more = QPushButton("⋯")
        more.setObjectName("ghost")
        more.setToolTip("导出 / 删除这一份")
        more.setFixedWidth(34)
        more.clicked.connect(lambda _=False, r=role: self._more(r, more))

        head = QHBoxLayout()
        head.setSpacing(6)
        head.addWidget(name, 1)
        head.addWidget(pick)
        head.addWidget(more)

        holder = QWidget()
        body = QVBoxLayout(holder)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(1)
        body.addLayout(head)
        body.addWidget(value)
        self._rows[role] = (name, value, pick, more)
        return holder

    def set_board(self, board: BomBoard | None) -> None:
        self._board = board
        self.empty.setVisible(board is None)
        for role in self.ROLES_ORDER:
            _name, value, pick, more = self._rows[role]
            pick.setEnabled(board is not None)
            state = self._state(role, board)
            more.setEnabled(bool(state[0]))
            if not state[0]:
                value.setText("还没有")
                value.setToolTip("")
                pick.setText("上传…")
                continue
            value.setText(f"{state[0]}　·　{state[1]}")
            value.setToolTip(
                f"{board_files.label(role)}\n{state[2] or state[0]}\n{state[1]}"
                + (f"\n{state[3]}" if state[3] else "")
            )
            pick.setText("替换…")
    def _state(self, role: str, board: BomBoard | None) -> tuple[str, str, str, str]:
        """这个角色现在的样子：(名字, 大小, 完整路径, 时间)。没有就空名字。

        Html 走自己的通道（可能来自立创在线自动接收、云上补下来），所以它
        不查附件表，而是问 ``weld_html.json``。
        """
        if board is None:
            return ("", "", "", "")
        if role == board_files.HTML:
            path = board_files.html_of(self.store, board)
            if path is None:
                return ("", "", "", "")
            name = self._html_name(board, path)
            return (name, _kb(_size(path)), str(path), "")
        record = board.file(role) or {}
        if not record:
            return ("", "", "", "")
        return (
            str(record.get("name") or ""),
            _kb(int(record.get("bytes") or 0)),
            "",
            str(record.get("added") or ""),
        )

    def _html_name(self, board: BomBoard, path: Path) -> str:
        """Html 显示的名字：刚上传过就用原文件名，云上补下来的用「立创 Html」。"""
        known = self._html_names.get(board.id)
        if known:
            return known
        name = path.name
        if Path(name).stem == str(board.uid or ""):
            # 按 uid 命名的存档（云端补下来的 / 从别处上传的）：uid 对人没意义
            return "立创 Html"
        return name

    # ---------------- 动作 ----------------
    def _pick(self, role: str) -> None:
        if self._board is None:
            return
        from PySide6.QtWidgets import QFileDialog

        path, _filter = QFileDialog.getOpenFileName(
            self, f"选择{board_files.label(role)}", "", board_files.filters(role)
        )
        if not path:
            return
        self._pick_into(role, Path(path))

    def _pick_into(self, role: str, path: Path) -> bool:
        """把 ``path`` 收成这个角色的附件（对话框和测试都走这一条）。"""
        from PySide6.QtWidgets import QMessageBox

        if self._board is None:
            return False
        try:
            data = path.read_bytes()
        except OSError as exc:
            QMessageBox.warning(self, "读不到文件", str(exc))
            return False
        if not data:
            QMessageBox.warning(self, "文件是空的", "空文件没法当附件存。")
            return False
        if role == board_files.FAB and not _looks_like_fab(path):
            answer = QMessageBox.question(
                self,
                "这不像制版文件",
                "制版文件一般是嘉立创下单导出的 Gerber 压缩包（.zip）。\n"
                f"确定把「{path.name}」当成制版文件存起来吗？",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return False
        board = self.store.bom_board(self._board.id) or self._board
        if role == board_files.HTML:
            self._store_html(board, path, data)
        else:
            if role == board_files.FAB:
                board_files.clear_cache()
            self.store.set_bom_board_file(board.id, role, path.name, data)
        board = self.store.bom_board(board.id)
        if role == board_files.BOM and board is not None:
            self._rebuild_rows_from_bom(board)
        self.set_board(self.store.bom_board(self._board.id))
        self.changed.emit()
        return True

    def _drop(self, role: str) -> bool:
        """删掉这个角色的附件（Html 走它自己的通道）。"""
        if self._board is None:
            return False
        if role == board_files.HTML:
            if not board_files.forget_html(self.store, self._board):
                return False
            self._html_names.pop(self._board.id, None)
        else:
            self.store.set_bom_board_file(self._board.id, role, "", None)
            if role == board_files.FAB:
                board_files.clear_cache()
        self.set_board(self.store.bom_board(self._board.id))
        self.changed.emit()
        return True

    def _rebuild_rows_from_bom(self, board: BomBoard) -> None:
        """传了 BOM 表：问一句要不要按它换掉这份档案的清单。"""
        from PySide6.QtWidgets import QMessageBox

        from zipfile import BadZipFile

        from ..importer import read_board_bom

        path = board_files.materialize(self.store, board, board_files.BOM)
        if path is None:
            return
        try:
            rows, errors = read_board_bom(path, default_parent=board.root or board.name)
        except (OSError, ValueError, BadZipFile) as exc:
            rows, errors = [], [str(exc)]
        if not rows:
            QMessageBox.information(
                self,
                "没读出 BOM 行",
                "没有读到位号 BOM 或父件/子件/用量行，已只当附件存着。"
                + (f"\n{errors[0]}" if errors else ""),
            )
            return
        answer = QMessageBox.question(
            self,
            "按这份 BOM 更新清单",
            f"读到 {len(rows)} 行。要用它换掉这份档案现在的 "
            f"{board.rows} 行清单吗？\n（附件照样留着，档案名和时间不变）",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.store.set_bom_board_rows(board.id, rows)

    def _store_html(self, board: BomBoard, source: Path, data: bytes) -> None:
        """Html 走自己的通道（``<库>/board-html/<板子 uid>.html``）：记进来源表。

        一份板子十几 MB，不能再往附件表里存第二份：所以 Html 只记在这里，
        换台电脑由同步通道按 uid 补下来。
        """
        from ..weld_html import HtmlSourceStore, html_path

        target = Path(self.store.path).parent / "board_html" / f"{board.uid}.html"
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(target.name + ".tmp")
            tmp.write_bytes(data)
            tmp.replace(target)
        except OSError:
            target = source
        board_files.set_html(self.store, board, target)
        store = HtmlSourceStore(html_path(self.store.path))
        if board.uid:
            store.set_file(board.uid, str(target))
        self._html_names[board.id] = source.name

    def _more(self, role: str, anchor: QWidget) -> None:
        if self._board is None:
            return
        from PySide6.QtWidgets import QFileDialog, QMenu, QMessageBox

        menu = QMenu(self)
        act_export = menu.addAction("导出到文件…")
        act_delete = menu.addAction("删掉这份")
        picked = menu.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))
        if picked is act_export:
            name, data = self._read(role)
            if not name:
                return
            path, _filter = QFileDialog.getSaveFileName(
                self, "导出附件", name or f"{board_files.short(role)}.bin"
            )
            if not path:
                return
            try:
                Path(path).write_bytes(data)
            except OSError as exc:
                QMessageBox.warning(self, "导出失败", str(exc))
                return
            QMessageBox.information(self, "已导出", f"{path}")
        elif picked is act_delete:
            answer = QMessageBox.question(
                self,
                "删掉附件",
                f"删掉「{board_files.label(role)}」？板子档案本身不动。",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            if not self._drop(role):
                QMessageBox.warning(self, "未删除附件", "未能移除这份附件的记录。")

    def _read(self, role: str) -> tuple[str, bytes]:
        """读出这个角色的文件（Html 从来源表那份路径读）。"""
        if self._board is None:
            return ("", b"")
        if role == board_files.HTML:
            path = board_files.html_of(self.store, self._board)
            if path is None:
                return ("", b"")
            try:
                return (path.name, path.read_bytes())
            except OSError:
                return ("", b"")
        found = self.store.bom_board_file(self._board.id, role)
        if found is None:
            return ("", b"")
        return (found[0], found[1])


def _decode_text(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return ""


def _looks_like_fab(path: Path) -> bool:
    """像不像 Gerber 包（zip 里有 .gbr/.gtl/.gko… 或钻孔文件）。"""
    import zipfile

    suffix = path.suffix.lower()
    if suffix == ".zip":
        try:
            with zipfile.ZipFile(path) as archive:
                for info in archive.infolist():
                    if _gerber_suffix(Path(info.filename).suffix.lower()):
                        return True
        except (OSError, zipfile.BadZipFile):
            return False
        return False
    return _gerber_suffix(suffix)


_GERBER_SUFFIXES = (
    ".gbr", ".gko", ".gm1", ".gm2", ".drl", ".xln",
    ".gtl", ".gbl", ".gts", ".gbs", ".gto", ".gbo",
)


def _gerber_suffix(suffix: str) -> bool:
    return suffix in _GERBER_SUFFIXES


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
        self.chosen = int(current_id or 0)
        self._cards: list[BomBoardCard] = []
        self._images: dict[int, QImage | None] = {}
        self._image_stamps: dict[int, str] = {}
        self._save_current = save_current

        self.setWindowTitle(title)
        self.resize(960, 600)

        head = QLabel(
            "名字可以重复，靠导入时间区分；点一下选中，双击或回车直接载入。\n"
            "右边能单独上传 / 替换这块板的立创 Html、BOM、制版文件、坐标文件；"
            "有制版文件就能出光板 3D。"
        )
        head.setObjectName("hint")
        head.setWordWrap(True)

        self.search = QLineEdit()
        self.search.setPlaceholderText("搜名字 / 根件 / 来源 / 时间…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._reload)
        self.search.installEventFilter(self)

        save_btn = QPushButton("存当前 BOM…")
        save_btn.setToolTip("把现在备料页里的 BOM 另存一份（名字可重复，会记时间）")
        save_btn.clicked.connect(self._save_clicked)
        save_btn.setVisible(self._save_current is not None)

        create_fab_btn = QPushButton("新建板子")
        create_fab_btn.setToolTip("创建只有制版文件的板子档案，再上传 Gerber")
        create_fab_btn.clicked.connect(self._create_fab_board)

        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(self.search, 1)
        top.addWidget(create_fab_btn)
        top.addWidget(save_btn)

        self.holder = QWidget()
        self.flow = FlowLayout(self.holder, margin=0, spacing=10)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setWidget(self.holder)
        self.scroll.viewport().setAutoFillBackground(False)
        self.holder.setAutoFillBackground(False)

        # 右边：选中那张板子的文件（立创 Html / BOM / 制版 / 坐标）
        self.files_panel = BoardFilesPanel(self.store)
        self.files_panel.changed.connect(self._files_changed)
        self.files_wrap = QScrollArea()
        self.files_wrap.setWidgetResizable(True)
        self.files_wrap.setFrameShape(QFrame.Shape.NoFrame)
        self.files_wrap.setWidget(self.files_panel)
        self.files_wrap.setMinimumWidth(360)

        self.split = QSplitter(Qt.Orientation.Horizontal)
        self.split.setChildrenCollapsible(False)
        self.split.addWidget(self.scroll)
        self.split.addWidget(self.files_wrap)
        self.split.setStretchFactor(0, 3)
        self.split.setStretchFactor(1, 2)
        self.split.setSizes([560, 380])

        # 空状态直接盖在列表区里居中，比放在底栏更像样
        self.empty = QLabel(
            "还没有存过板子。\n\n"
            "在备料页导入时填个「板子名」就会自动存一份；\n"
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
        layout.addWidget(self.split, 1)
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
        current = next((c for c in self._cards if c.board.id == self.chosen), None)
        if current is None and self._cards:
            current = self._cards[0]
        self._select(current.board.id if current else 0)

    def _board_image(self, board: BomBoard) -> QImage | None:
        """卡片的板图：焊接截图优先，没有就用制版文件现画一张光板图。"""
        return board_image(self.store, board, self._images, self._image_stamps)

    def _select(self, board_id: int) -> None:
        self.chosen = int(board_id or 0)
        for card in self._cards:
            card.set_selected(card.board.id == self.chosen)
        self.load_btn.setEnabled(self.chosen > 0)
        board = self.store.bom_board(self.chosen) if self.chosen else None
        self.files_panel.set_board(board)

    def _files_changed(self) -> None:
        """附件变了（上传 / 替换 / 删掉）：卡片上的标记和板图要跟着刷。"""
        self._images.pop(self.chosen, None)
        self._image_stamps.pop(self.chosen, None)
        self._reload()
        self.changed.emit()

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
            self.chosen = board_id
            self._reload()
            self.changed.emit()

    def _create_fab_board(self) -> None:
        from PySide6.QtWidgets import QInputDialog

        name, ok = QInputDialog.getText(self, "新建板子", "板子名：")
        if not ok or not name.strip():
            return
        self.chosen = self.store.add_bom_board(name.strip(), [], kind="fab")
        if self.search.text():
            self.search.clear()  # textChanged 会刷新列表并选中新板
        else:
            self._reload()
        self.changed.emit()

    # ---------------- 卡片菜单 ----------------
    def _menu(self, board_id: int, pos: QPoint) -> None:
        board = self.store.bom_board(board_id)
        if board is None:
            return
        from PySide6.QtWidgets import QInputDialog, QMessageBox

        menu = QMenu(self)
        act_files = menu.addAction("上传 / 替换文件…")
        act_rename = menu.addAction("重命名…")
        act_export = menu.addAction("导出成 BOM 文件（CSV）…")
        menu.addSeparator()
        act_delete = menu.addAction("删除")
        picked = menu.exec(pos)
        if picked is act_files:
            self._select(board_id)
            self.files_panel.setFocus()
        elif picked is act_rename:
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
