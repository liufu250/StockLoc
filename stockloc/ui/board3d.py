"""焊接页右边那块「自己的 3D」：板形 + 元件实体，能转、能点选、能高亮。

用 :mod:`stockloc.ui.model3d` 画，数据来自 :mod:`stockloc.board_scene`（板框
来自 Gerber，元件位置和三维网格来自立创离线 Html，没有网格时按封装尺寸画方块）。

交互：左键拖动转视角、滚轮缩放、点一下选中一颗（会发 ``picked`` 信号，
焊接页拿它去同步左边清单）。另有顶面 / 底面两个正投影视图（`:meth:`show_top`
和 `:meth:`show_bottom`），用来核对「这一面该焊哪些」。
"""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import QSizePolicy, QWidget

from .model3d import Model3DView, Scene


class Board3DView(QWidget):
    """一比一的板子实体（可转视角、可选元件、可切顶面 / 底面）。"""

    picked = Signal(str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._scene = Scene()
        self._view: Model3DView | None = None
        self._name = ""
        self._drag = QPointF()
        self._dragging = False
        self._moved = False
        self._side = "iso"
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(220)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setMouseTracking(True)

    # ---------------- 数据 ----------------
    def set_scene(self, scene: Scene | None, caption: str = "") -> None:
        self._scene = scene or Scene()
        self._view = Model3DView(self._scene) if scene is not None else None
        self._name = caption
        self._side = "iso"
        self.update()

    def set_board(self, scene: Scene | None, caption: str = "") -> None:
        """``set_scene`` 的别名（焊接页那边按「板」的说法调）。"""
        self.set_scene(scene, caption)

    def has_board(self) -> bool:
        return bool(self._scene.outline)

    def part_count(self) -> int:
        return len(self._scene.parts)

    def highlight(self, refs) -> None:
        """点亮一组位号（清单里选中的那一组）。"""
        if self._view is None:
            return
        self._view.highlight(refs)
        self.update()

    def selected_refs(self) -> set[str]:
        return set(self._view.selected) if self._view is not None else set()

    # ---------------- 视图 ----------------
    def side(self) -> str:
        """现在看的是哪一面：``top`` / ``bottom`` / ``iso``。"""
        return self._side

    def show_side(self, side: str) -> None:
        """``top`` / ``bottom`` / ``iso``：切视图（顶面、底面是正投影）。"""
        if self._view is None:
            return
        camera = self._view.camera
        if side == "top":
            camera.to_top()
        elif side == "bottom":
            camera.to_bottom()
        else:
            camera.yaw = math.radians(-18.0)
            camera.pitch = math.radians(58.0)
        self._side = side if side in ("top", "bottom") else "iso"
        self.update()

    def line(self) -> str:
        """图下面那行字：档案名 + 现在这一面 + 板子尺寸 / 元件数。"""
        text = _caption(self._scene, self._side)
        return f"{self._name} · {text}" if self._name else text
    def show_top(self) -> None:
        """顶面（正投影俯视）：只看顶层元件，尺寸一比一。"""
        self.show_side("top")

    def show_bottom(self) -> None:
        """底面（正投影仰视）：只看底层元件。"""
        self.show_side("bottom")

    def show_isometric(self) -> None:
        """斜着看的立体视角。"""
        self.show_side("iso")

    def reset_view(self) -> None:
        self.show_isometric()

    # ---------------- 画 ----------------
    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect())
        painter.fillRect(rect, QColor("#1d2430"))
        area = QRectF(rect.x(), rect.y(), rect.width(), max(rect.height() - 34, 40))
        if self._view is not None:
            self._view.paint(painter, area)
        painter.setPen(QColor("#c8d2e0"))
        font = QFont(painter.font())
        font.setPointSizeF(8.5)
        painter.setFont(font)
        painter.drawText(
            QRectF(0, rect.height() - 28, rect.width(), 20),
            Qt.AlignmentFlag.AlignCenter,
            self.line(),
        )
        painter.end()

    # ---------------- 交互 ----------------
    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag = QPointF(event.position())
            self._dragging = True
            self._moved = False
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._dragging and self._view is not None:
            delta = event.position() - self._drag
            if abs(delta.x()) + abs(delta.y()) > 1:
                self._moved = True
                self._side = "iso"
            self._view.orbit(delta.x(), delta.y())
            self._drag = QPointF(event.position())
            self.update()
            return
        if self._view is not None:
            _paint_hover(self)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            if not self._moved and self._view is not None:
                part = self._view.pick(event.position().x(), event.position().y())
                if part is not None:
                    self._view.highlight([part.ref])
                    self.picked.emit(part.ref)
                    self.update()
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event) -> None:  # noqa: N802
        if self._view is not None:
            steps = event.angleDelta().y() / 120.0
            self._view.zoom_by(steps)
            self.update()
        super().wheelEvent(event)


def _paint_hover(widget: Board3DView) -> None:
    """鼠标停在元件上时给它描个边（不算选中）。"""
    view = widget._view
    if view is None:
        return
    pos = widget.mapFromGlobal(widget.cursor().pos())
    part = view.pick(pos.x(), pos.y())
    key = part.ref.upper() if part is not None else ""
    if key != view.hovered:
        view.hovered = key
        widget.update()


def _caption(scene: Scene, side: str = "iso") -> str:
    if not scene.outline:
        return "这块板还没有可画的数据"
    label = {"top": "顶面", "bottom": "底面"}.get(side, "斜视")
    text = f"{label} · {scene.width:.0f}×{scene.height:.0f} mm"
    if scene.parts:
        top = sum(1 for part in scene.parts if part.side == "top")
        bottom = len(scene.parts) - top
        if side == "top":
            text += f" · 顶层 {top} 颗"
        elif side == "bottom":
            text += f" · 底层 {bottom} 颗"
        else:
            text += f" · {len(scene.parts)} 颗（顶层 {top} / 底层 {bottom}）"
    else:
        text += " · 只有板形"
    return text


__all__ = ["Board3DView"]
