"""四角对格：拖四个角修正旋转/透视网格。"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from ..geometry import normalize_quad, project, unit_to_quad


class QuadCanvas(QWidget):
    def __init__(self, image_path: str, quad, parent=None):
        super().__init__(parent)
        self.setMinimumSize(700, 460)
        self._pixmap = QPixmap(image_path)
        self._quad = [QPointF(x, y) for x, y in quad]
        self._drag = -1
        self._rows = 7
        self._cols = 8

    def set_grid(self, rows: int, cols: int) -> None:
        self._rows, self._cols = rows, cols
        self.update()

    def image_rect(self) -> QRectF:
        area = QRectF(self.rect()).adjusted(12, 12, -12, -12)
        if self._pixmap.isNull():
            return area
        scaled = self._pixmap.size().scaled(area.size().toSize(), Qt.KeepAspectRatio)
        return QRectF(
            area.x() + (area.width() - scaled.width()) / 2,
            area.y() + (area.height() - scaled.height()) / 2,
            scaled.width(),
            scaled.height(),
        )

    def quad(self):
        return tuple((p.x(), p.y()) for p in self._quad)

    def _to_widget(self, x: float, y: float) -> QPointF:
        ir = self.image_rect()
        return QPointF(ir.x() + x * ir.width(), ir.y() + y * ir.height())

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        p.fillRect(self.rect(), QColor("#f4f6f9"))
        ir = self.image_rect()
        if not self._pixmap.isNull():
            p.drawPixmap(ir.toRect(), self._pixmap)
        p.setPen(QPen(QColor("#2f6fed"), 2))
        p.setBrush(QColor(47, 111, 237, 24))
        p.drawPolygon(QPolygonF([self._to_widget(p.x(), p.y()) for p in self._quad]))
        try:
            quad = normalize_quad(self.quad())
            if quad:
                h = unit_to_quad(quad)
                for r in range(self._rows + 1):
                    v = r / self._rows
                    a = project(h, 0, v)
                    b = project(h, 1, v)
                    p.setPen(QPen(QColor(47, 111, 237, 120), 1))
                    p.drawLine(self._to_widget(*a), self._to_widget(*b))
                for c in range(self._cols + 1):
                    u = c / self._cols
                    a = project(h, u, 0)
                    b = project(h, u, 1)
                    p.drawLine(self._to_widget(*a), self._to_widget(*b))
        except ValueError:
            pass
        for i, point in enumerate(self._quad):
            pos = self._to_widget(point.x(), point.y())
            p.setBrush(QColor("#ffffff"))
            p.setPen(QPen(QColor("#2f6fed"), 3))
            p.drawEllipse(pos, 9, 9)
            p.setPen(QColor("#1b2331"))
            p.drawText(pos + QPointF(11, -11), ["左上", "右上", "右下", "左下"][i])

    def _hit(self, pos: QPointF) -> int:
        best, distance = -1, 28.0
        for i, point in enumerate(self._quad):
            p = self._to_widget(point.x(), point.y())
            d = (p - pos).manhattanLength()
            if d < distance:
                best, distance = i, d
        return best

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._drag = self._hit(event.position())
            if self._drag >= 0:
                self.setCursor(Qt.ClosedHandCursor)

    def mouseMoveEvent(self, event) -> None:
        if self._drag < 0:
            return
        ir = self.image_rect()
        if ir.width() <= 1 or ir.height() <= 1:
            return
        x = (event.position().x() - ir.x()) / ir.width()
        y = (event.position().y() - ir.y()) / ir.height()
        x = max(0.0, min(1.0, x))
        y = max(0.0, min(1.0, y))
        self._quad[self._drag] = QPointF(x, y)
        self.update()

    def mouseReleaseEvent(self, _event) -> None:
        self._drag = -1
        self.unsetCursor()


class QuadDialog(QDialog):
    def __init__(self, image_path: str, quad, rows: int, cols: int, parent=None):
        super().__init__(parent)
        self.setWindowTitle("四角对格")
        self.resize(900, 660)
        self.canvas = QuadCanvas(image_path, quad, self)
        self.canvas.set_grid(rows, cols)
        hint = QLabel(
            "拖动四个圆点到盒子最外圈格子的四个角。照片斜拍、旋转都可以；"
            "顺序是左上、右上、右下、左下。"
        )
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("保存网格")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        layout.addWidget(hint)
        layout.addWidget(self.canvas, 1)
        layout.addWidget(buttons)

    def _accept(self) -> None:
        if normalize_quad(self.canvas.quad()) is None:
            QMessageBox.warning(self, "四角无效", "四个点要围成一个凸四边形，按左上、右上、右下、左下顺序拖。")
            return
        self.accept()

    def quad(self):
        return normalize_quad(self.canvas.quad())
