"""盒位图：照片 + 网格叠加，点格子录入 / 查看物料。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QMimeData, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QDrag,
    QFont,
    QFontMetrics,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
)
from PySide6.QtWidgets import QApplication, QWidget

SLOT_MIME = "application/x-stockloc-slot"

from ..bom import display_pn
from ..geometry import cell_quad, quad_bbox, unit_to_quad, project
from ..store import Box, Slot, cell_label, fmt_count

C_BORDER = QColor("#dfe4ec")
C_GRID = QColor("#e6ebf3")
C_EMPTY = QColor("#f8fafd")
C_FILLED = QColor("#e9f1ff")
C_FILLED_BORDER = QColor("#bed3f5")
C_TEXT = QColor("#16407f")
C_INDEX = QColor("#c8d0dd")
C_INDEX_FILLED = QColor("#8fa0b8")
C_SELECT = QColor("#2f6fed")
C_HOVER = QColor(47, 111, 237, 26)
C_WARN = QColor("#b26a00")
C_MUTED = QColor("#8b95a7")


class SlotGrid(QWidget):
    slotActivated = Signal(int, int)
    slotMoveRequested = Signal(int, int, int, int)
    selectionChanged = Signal(int, int)
    rectPicked = Signal(object)
    contextMenuRequested = Signal(int, int)
    photoDropped = Signal(str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAcceptDrops(True)
        self.setMinimumSize(460, 340)
        self._box: Box | None = None
        self._cells: dict[tuple[int, int], Slot] = {}
        self._pixmap: QPixmap | None = None
        self._selected = (0, 0)
        self._hover: tuple[int, int] | None = None
        self._cut_cell: tuple[int, int] | None = None
        self._align = False
        self._drag_from: QPointF | None = None
        self._drag_to: QPointF | None = None
        self._drag_cell: tuple[int, int] | None = None
        self._drag_origin: QPointF | None = None
        self._zoom = 1.0
        self._pan = QPointF()
        self._pan_origin: QPointF | None = None
        self._pan_start = QPointF()
        self._box_sig: tuple | None = None

    # ---------------- 数据 ----------------
    def set_box(
        self,
        box: Box | None,
        cells: dict[tuple[int, int], Slot],
        photo: str | None = None,
    ) -> None:
        self._box = box
        self._cells = cells
        self._pixmap = None
        self._selected = (0, 0)
        self._hover = None
        self._cut_cell = None
        self._drag_cell = None
        self._drag_origin = None
        sig = (
            None
            if box is None
            else (
                box.id,
                box.rows,
                box.cols,
                box.cell_w,
                box.cell_h,
                bool(photo),
            )
        )
        if sig != self._box_sig:
            self._box_sig = sig
            self._zoom = 1.0
            self._pan = QPointF()
        if photo:
            pm = QPixmap(photo)
            if not pm.isNull():
                self._pixmap = pm
        self.update()

    def set_photo_pixmap(self, pixmap: QPixmap | None) -> None:
        self._pixmap = pixmap
        self.update()

    def selected_cell(self) -> tuple[int, int]:
        return self._selected

    def set_cut_cell(self, cell: tuple[int, int] | None) -> None:
        self._cut_cell = cell
        self.update()

    def select(self, row: int, col: int) -> None:
        self._selected = (row, col)
        self.selectionChanged.emit(row, col)
        self.update()

    def select_next(self) -> None:
        if not self._box:
            return
        r, c = self._selected
        c += 1
        if c >= self._box.cols:
            c = 0
            r = (r + 1) % self._box.rows
        self._selected = (r, c)
        self.setFocus()
        self.selectionChanged.emit(r, c)
        self.update()

    def set_align_mode(self, on: bool) -> None:
        self._align = on
        self._drag_from = self._drag_to = None
        self.setCursor(Qt.CrossCursor if on else Qt.ArrowCursor)
        self.update()

    # ---------------- 几何 ----------------
    def base_image_rect(self) -> QRectF:
        """缩放前：照片或空白区域适配控件后的矩形。"""
        area = QRectF(self.rect()).adjusted(12, 12, -12, -12)
        if self._pixmap and not self._pixmap.isNull():
            scaled = self._pixmap.size().scaled(
                area.size().toSize(), Qt.KeepAspectRatio
            )
            x = area.x() + (area.width() - scaled.width()) / 2
            y = area.y() + (area.height() - scaled.height()) / 2
            return QRectF(x, y, scaled.width(), scaled.height())
        return area

    def image_rect(self) -> QRectF:
        base = self.base_image_rect()
        if self._zoom == 1.0 and self._pan.isNull():
            return base
        width = base.width() * self._zoom
        height = base.height() * self._zoom
        center = base.center() + self._pan
        return QRectF(
            center.x() - width / 2, center.y() - height / 2, width, height
        )

    def reset_zoom(self) -> None:
        self._zoom = 1.0
        self._pan = QPointF()
        self.update()

    def _clamp_pan(self, pan: QPointF) -> QPointF:
        area = QRectF(self.rect()).adjusted(12, 12, -12, -12)
        base = self.base_image_rect()
        max_x = max(0.0, (base.width() * self._zoom - area.width()) / 2)
        max_y = max(0.0, (base.height() * self._zoom - area.height()) / 2)
        return QPointF(
            min(max_x, max(-max_x, pan.x())),
            min(max_y, max(-max_y, pan.y())),
        )

    def grid_rect(self) -> QRectF:
        ir = self.image_rect()
        if not self._box:
            return ir
        quad = self._box.quad_values()
        if quad:
            x0, y0, x1, y1 = quad_bbox(quad)
            return QRectF(
                ir.x() + x0 * ir.width(),
                ir.y() + y0 * ir.height(),
                (x1 - x0) * ir.width(),
                (y1 - y0) * ir.height(),
            )
        if not (self._pixmap and not self._pixmap.isNull()):
            return self._physical_grid_rect(ir)
        x0, y0, x1, y1 = self._box.rect_values()
        return QRectF(
            ir.x() + x0 * ir.width(),
            ir.y() + y0 * ir.height(),
            (x1 - x0) * ir.width(),
            (y1 - y0) * ir.height(),
        )

    def _physical_grid_rect(self, area: QRectF) -> QRectF:
        """没有照片时按格子实际宽高比画格子图，不再拉满窗口。"""
        assert self._box is not None
        inner = area.adjusted(10, 10, -10, -10)
        if inner.width() <= 1 or inner.height() <= 1:
            return area
        width_mm = self._box.cols * self._box.cell_w
        height_mm = self._box.rows * self._box.cell_h
        if width_mm <= 0 or height_mm <= 0:
            return inner
        aspect = width_mm / height_mm
        width = inner.width()
        height = width / aspect
        if height > inner.height():
            height = inner.height()
            width = height * aspect
        return QRectF(
            inner.center().x() - width / 2,
            inner.center().y() - height / 2,
            width,
            height,
        )

    def cell_polygon(self, row: int, col: int) -> QPolygonF:
        assert self._box is not None
        ir = self.image_rect()
        quad = self._box.quad_values()
        if quad:
            points = cell_quad(quad, row, col, self._box.rows, self._box.cols)
            return QPolygonF(
                [
                    QPointF(ir.x() + x * ir.width(), ir.y() + y * ir.height())
                    for x, y in points
                ]
            )
        rect = self.cell_rect(row, col)
        return QPolygonF(
            [rect.topLeft(), rect.topRight(), rect.bottomRight(), rect.bottomLeft()]
        )

    def cell_rect(self, row: int, col: int) -> QRectF:
        g = self.grid_rect()
        assert self._box is not None
        cw = g.width() / self._box.cols
        ch = g.height() / self._box.rows
        return QRectF(
            g.x() + col * cw + 0.5, g.y() + row * ch + 0.5, cw - 1, ch - 1
        )

    def cell_at(self, pos: QPointF) -> tuple[int, int] | None:
        if not self._box:
            return None
        if self._box.quad_values():
            for row in range(self._box.rows):
                for col in range(self._box.cols):
                    if self.cell_polygon(row, col).containsPoint(
                        pos, Qt.OddEvenFill
                    ):
                        return row, col
            return None
        g = self.grid_rect()
        if not g.contains(pos):
            return None
        col = int((pos.x() - g.x()) / (g.width() / self._box.cols))
        row = int((pos.y() - g.y()) / (g.height() / self._box.rows))
        if 0 <= row < self._box.rows and 0 <= col < self._box.cols:
            return row, col
        return None

    # ---------------- 绘制 ----------------
    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)

        card = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(card, 10, 10)
        p.fillPath(path, QColor("#ffffff"))
        p.setPen(QPen(C_BORDER, 1))
        p.drawPath(path)

        if not self._box:
            p.setPen(C_MUTED)
            f = QFont(self.font())
            f.setPixelSize(14)
            p.setFont(f)
            p.drawText(card, Qt.AlignCenter, "还没有库位盒子\n点上方「新建盒子」开始")
            return

        ir = self.image_rect()
        has_photo = bool(self._pixmap and not self._pixmap.isNull())
        p.save()
        p.setClipPath(path)
        if has_photo:
            p.drawPixmap(ir.toRect(), self._pixmap)
        else:
            p.fillRect(ir, QColor("#fbfcfe"))
            p.setPen(QPen(QColor("#d7deea"), 1, Qt.DashLine))
            p.setBrush(Qt.NoBrush)
            p.drawRect(ir)
        p.restore()

        gr = self.grid_rect()
        quad = self._box.quad_values()
        if self._align:
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(C_SELECT, 2, Qt.DashLine))
            if quad:
                h = unit_to_quad(quad)
                outline = QPolygonF(
                    [
                        QPointF(
                            ir.x() + project(h, u, v)[0] * ir.width(),
                            ir.y() + project(h, u, v)[1] * ir.height(),
                        )
                        for u, v in ((0, 0), (1, 0), (1, 1), (0, 1))
                    ]
                )
                p.drawPolygon(outline)
            else:
                p.drawRect(gr)
            if self._drag_from and self._drag_to:
                rect = QRectF(self._drag_from, self._drag_to).normalized()
                p.fillRect(rect, QColor(47, 111, 237, 40))
                p.setPen(QPen(C_SELECT, 2, Qt.DashLine))
                p.drawRect(rect)
            return

        cw = gr.width() / self._box.cols
        ch = gr.height() / self._box.rows
        fs = max(8, min(20, int(min(ch * 0.22, cw * 0.14))))
        f_pn = QFont(self.font())
        f_pn.setPixelSize(fs)
        f_pn.setBold(True)
        f_idx = QFont(self.font())
        f_idx.setPixelSize(max(6, int(min(cw, ch) * 0.11)))
        fm = QFontMetrics(f_pn)
        if has_photo:
            fill_empty = QColor(248, 250, 253, 140)
            fill_filled = QColor(233, 241, 255, 140)
        else:
            fill_empty = C_EMPTY
            fill_filled = C_FILLED

        for r in range(self._box.rows):
            for c in range(self._box.cols):
                shape = self.cell_polygon(r, c)
                cell = shape.boundingRect()
                filled = (r, c) in self._cells
                if quad:
                    p.setBrush(fill_filled if filled else fill_empty)
                    p.setPen(QPen(C_FILLED_BORDER if filled else C_GRID, 1))
                    p.drawPolygon(shape)
                else:
                    p.fillRect(cell, fill_filled if filled else fill_empty)
                    p.setPen(QPen(C_FILLED_BORDER if filled else C_GRID, 1))
                    p.drawRect(cell)

                slot = self._cells.get((r, c))
                inner = cell.adjusted(3, 1, -3, -1)

                if slot:
                    p.setFont(f_pn)
                    p.setPen(C_TEXT)
                    p.drawText(
                        inner.adjusted(0, fs * 0.15, 0, 0),
                        Qt.AlignCenter,
                        fm.elidedText(display_pn(slot.pn), Qt.ElideMiddle, int(inner.width())),
                    )
                    p.setFont(f_idx)
                    p.setPen(C_WARN if slot.qty is None else C_INDEX_FILLED)
                    p.drawText(
                        cell.adjusted(3, 1, -3, -1),
                        Qt.AlignLeft | Qt.AlignBottom,
                        f"{fmt_count(slot.qty)}{slot.unit if slot.qty is not None else ''}",
                    )
                    p.drawText(
                        cell.adjusted(3, 1, -3, -1),
                        Qt.AlignRight | Qt.AlignBottom,
                        cell_label(r, c, self._box.cols, self._box.blocks),
                    )
                else:
                    p.setFont(f_idx)
                    p.setPen(C_INDEX)
                    p.drawText(
                        cell,
                        Qt.AlignCenter,
                        cell_label(r, c, self._box.cols, self._box.blocks),
                    )

                if self._hover == (r, c) and not self._align:
                    if quad:
                        p.setBrush(C_HOVER)
                        p.setPen(Qt.NoPen)
                        p.drawPolygon(shape)
                    else:
                        p.fillRect(cell, C_HOVER)
                if self._selected == (r, c):
                    p.setBrush(Qt.NoBrush)
                    p.setPen(QPen(C_SELECT, 2))
                    if quad:
                        p.drawPolygon(shape)
                    else:
                        p.drawRect(cell.adjusted(1, 1, -1, -1))
                if self._cut_cell == (r, c):
                    p.setBrush(Qt.NoBrush)
                    p.setPen(QPen(C_WARN, 2, Qt.DashLine))
                    if quad:
                        p.drawPolygon(shape)
                    else:
                        p.drawRect(cell.adjusted(2, 2, -2, -2))

        if self._box.blocks > 1:
            p.setPen(QPen(QColor("#a9b8d3"), 2))
            h = unit_to_quad(quad) if quad else None
            for b in range(1, self._box.blocks):
                if h:
                    u = b / self._box.blocks
                    x1, y1 = project(h, u, 0)
                    x2, y2 = project(h, u, 1)
                    p.drawLine(
                        QPointF(ir.x() + x1 * ir.width(), ir.y() + y1 * ir.height()),
                        QPointF(ir.x() + x2 * ir.width(), ir.y() + y2 * ir.height()),
                    )
                else:
                    x = gr.x() + b * gr.width() / self._box.blocks
                    p.drawLine(QPointF(x, gr.y()), QPointF(x, gr.bottom()))

    # ---------------- 交互 ----------------
    def wheelEvent(self, event) -> None:
        if not self._box:
            return
        delta = event.angleDelta().y()
        if not delta:
            return
        new_zoom = max(1.0, min(8.0, self._zoom * (1.15 ** (delta / 120.0))))
        if abs(new_zoom - self._zoom) < 1e-4:
            event.accept()
            return
        pos = event.position()
        old = self.image_rect()
        if old.width() > 1 and old.height() > 1:
            fx = (pos.x() - old.x()) / old.width()
            fy = (pos.y() - old.y()) / old.height()
        else:
            fx = fy = 0.5
        base = self.base_image_rect()
        width = base.width() * new_zoom
        height = base.height() * new_zoom
        center_x = pos.x() - fx * width + width / 2
        center_y = pos.y() - fy * height + height / 2
        self._zoom = new_zoom
        self._pan = self._clamp_pan(
            QPointF(center_x - base.center().x(), center_y - base.center().y())
        )
        self.update()
        event.accept()

    def mousePressEvent(self, event) -> None:
        if not self._box:
            return
        pos = event.position()
        if event.button() == Qt.MiddleButton:
            if self._zoom > 1.0:
                self._pan_origin = pos
                self._pan_start = QPointF(self._pan)
                self.setCursor(Qt.ClosedHandCursor)
            return
        if self._align:
            if self.image_rect().contains(pos):
                self._drag_from = pos
                self._drag_to = pos
                self.update()
            return
        hit = self.cell_at(pos)
        self._drag_cell = None
        self._drag_origin = None
        if not hit:
            self.update()
            return
        self.setFocus()
        self._selected = hit
        self.selectionChanged.emit(*hit)
        self.update()
        if event.button() == Qt.LeftButton and hit in self._cells:
            # 按住有数据的格子拖动 = 移动整格数据
            self._drag_cell = hit
            self._drag_origin = pos

    def mouseMoveEvent(self, event) -> None:
        if self._pan_origin is not None:
            delta = event.position() - self._pan_origin
            self._pan = self._clamp_pan(self._pan_start + delta)
            self.update()
            return
        if self._align:
            if self._drag_from is not None:
                self._drag_to = event.position()
                self.update()
            return
        if (
            self._drag_cell is not None
            and self._drag_origin is not None
            and event.buttons() & Qt.LeftButton
            and (event.position() - self._drag_origin).manhattanLength()
            >= QApplication.startDragDistance()
        ):
            cell = self._drag_cell
            self._drag_cell = None
            self._drag_origin = None
            self._start_drag(cell)
            return
        hit = self.cell_at(event.position())
        if hit != self._hover:
            self._hover = hit
            self.setToolTip(self._tooltip(hit))
            self.update()

    def _start_drag(self, cell: tuple[int, int]) -> None:
        r, c = cell
        drag = QDrag(self)
        mime = QMimeData()
        mime.setData(SLOT_MIME, f"{r},{c}".encode())
        drag.setMimeData(mime)
        rect = self.cell_rect(r, c).toRect()
        if rect.width() > 0 and rect.height() > 0:
            drag.setPixmap(self.grab(rect))
            drag.setHotSpot(rect.center() - rect.topLeft())
        drag.exec(Qt.MoveAction)
        self.update()

    def _tooltip(self, hit: tuple[int, int] | None) -> str:
        if not hit or not self._box:
            return ""
        slot = self._cells.get(hit)
        label = cell_label(hit[0], hit[1], self._box.cols, self._box.blocks)
        text = f"格位 {label}"
        if slot:
            unit = "" if slot.qty is None else slot.unit
            text += (
                f"\n{display_pn(slot.pn)}　{slot.name or '未命名'}\n"
                f"数量 {fmt_count(slot.qty) or '—'}{unit}"
            )
            if slot.note:
                text += f"\n{slot.note}"
        else:
            text += "\n空格 — 双击录入"
        return text

    def mouseReleaseEvent(self, event) -> None:
        if self._pan_origin is not None:
            self._pan_origin = None
            self.unsetCursor()
            return
        self._drag_cell = None
        self._drag_origin = None
        if self._align and self._drag_from and self._drag_to:
            ir = self.image_rect()
            rect = QRectF(self._drag_from, self._drag_to).normalized()
            self._drag_from = self._drag_to = None
            if rect.width() > 20 and rect.height() > 20 and ir.width() > 1 and ir.height() > 1:
                x0 = max(0.0, min(1.0, (rect.x() - ir.x()) / ir.width()))
                y0 = max(0.0, min(1.0, (rect.y() - ir.y()) / ir.height()))
                x1 = max(0.0, min(1.0, (rect.right() - ir.x()) / ir.width()))
                y1 = max(0.0, min(1.0, (rect.bottom() - ir.y()) / ir.height()))
                if x1 - x0 > 0.02 and y1 - y0 > 0.02:
                    self.rectPicked.emit((x0, y0, x1, y1))
            self.update()

    def mouseDoubleClickEvent(self, event) -> None:
        if not self._box or self._align:
            return
        hit = self.cell_at(event.position())
        if hit:
            self.setFocus()
            self._selected = hit
            self.selectionChanged.emit(*hit)
            self.update()
            self.slotActivated.emit(*hit)

    @staticmethod
    def image_path_from_mime(mime) -> str | None:
        if not mime.hasUrls():
            return None
        accepted = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
        for url in mime.urls():
            if url.isLocalFile():
                path = Path(url.toLocalFile())
                if path.is_file() and path.suffix.lower() in accepted:
                    return str(path)
        return None

    def dragEnterEvent(self, event) -> None:
        if self.image_path_from_mime(event.mimeData()):
            event.acceptProposedAction()
            return
        if self._box and event.mimeData().hasFormat(SLOT_MIME):
            event.acceptProposedAction()

    def dragMoveEvent(self, event) -> None:
        if self.image_path_from_mime(event.mimeData()):
            event.acceptProposedAction()
            return
        if not self._box or not event.mimeData().hasFormat(SLOT_MIME):
            return
        hit = self.cell_at(event.position())
        if hit:
            if hit != self._hover:
                self._hover = hit
                self.update()
            event.acceptProposedAction()

    def dragLeaveEvent(self, _event) -> None:
        self._hover = None
        self.update()

    def dropEvent(self, event) -> None:
        image = self.image_path_from_mime(event.mimeData())
        if image:
            self.photoDropped.emit(image)
            event.acceptProposedAction()
            return
        if not self._box or not event.mimeData().hasFormat(SLOT_MIME):
            return
        try:
            raw = bytes(event.mimeData().data(SLOT_MIME)).decode()
            src = tuple(int(v) for v in raw.split(","))
        except (ValueError, UnicodeDecodeError):
            return
        dst = self.cell_at(event.position())
        self._hover = None
        self.update()
        if len(src) == 2 and dst and dst != tuple(src):
            self.slotMoveRequested.emit(src[0], src[1], dst[0], dst[1])
            event.acceptProposedAction()

    def leaveEvent(self, _event) -> None:
        self._hover = None
        self.update()

    def contextMenuEvent(self, event) -> None:
        if not self._box:
            return
        hit = self.cell_at(event.pos())
        if hit:
            self._selected = hit
            self.selectionChanged.emit(*hit)
            self.update()
            self.contextMenuRequested.emit(hit[0], hit[1])
            event.accept()

    def keyPressEvent(self, event) -> None:
        if not self._box:
            return
        r, c = self._selected
        key = event.key()
        if key == Qt.Key_Left:
            c = max(0, c - 1)
        elif key == Qt.Key_Right:
            c = min(self._box.cols - 1, c + 1)
        elif key == Qt.Key_Up:
            r = max(0, r - 1)
        elif key == Qt.Key_Down:
            r = min(self._box.rows - 1, r + 1)
        elif key in (Qt.Key_Return, Qt.Key_Enter):
            self.slotActivated.emit(r, c)
            return
        else:
            super().keyPressEvent(event)
            return
        self._selected = (r, c)
        self.selectionChanged.emit(r, c)
        self.update()
