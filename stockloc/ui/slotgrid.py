"""盒位图：照片 + 网格叠加，点格子录入 / 查看物料。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QMimeData, QPointF, QRectF, Qt, QTimer, Signal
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
from ..geometry import homography, quad_bbox, unit_to_quad, project
from ..store import Box, Slot, cell_label, fmt_count
from . import theme

C_BORDER = QColor(theme.BORDER)
C_GRID = QColor(theme.BORDER)
C_EMPTY = QColor(theme.SURFACE)
C_FILLED = QColor(theme.ACCENT_SOFT)
C_FILLED_BORDER = QColor(theme.ACCENT_LINE)
C_TEXT = QColor(theme.TEXT)
C_INDEX = QColor(theme.TEXT_FAINT)
C_INDEX_FILLED = QColor(theme.TEXT_FAINT)
C_SELECT = QColor(theme.ACCENT)
C_HOVER = QColor(47, 111, 237, 26)
C_WARN = QColor(theme.WARN)
C_MUTED = QColor(theme.TEXT_MUTED)

# 标准单位正方形，用来把透视四边形映射回 0..1 的格子坐标
_UNIT = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))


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
        # 静态层缓存：格线、底色、编号、料号只在几何/数据变化时重画
        self._layout: dict | None = None
        self._layout_key: tuple | None = None
        self._static: QPixmap | None = None
        self._static_key: tuple | None = None
        self._card: QPixmap | None = None
        self._card_key: tuple | None = None
        self._cell_rects: dict[tuple[int, int], QRectF] = {}
        self._cell_shapes: dict[tuple[int, int], QPolygonF] = {}
        self._data_rev = 0
        # 透视命中：四边形 -> 单位方格 的单应矩阵，盒子不变时只算一次
        self._hit_quad: tuple | None = None
        self._hit_matrix: tuple[float, ...] | None = None
        # 缩放/平移中的低分辨率快照：交互时只做位图变换，停手后再重画高清
        self._interactive: str | None = None
        self._snapshot: QPixmap | None = None
        self._snapshot_ir = QRectF()
        self._snap_timer = QTimer(self)
        self._snap_timer.setSingleShot(True)
        self._snap_timer.timeout.connect(self._end_interactive)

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
        self._data_rev += 1
        self._invalidate_layout()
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
        self._data_rev += 1
        self._invalidate_layout()
        self.update()

    def invalidate(self) -> None:
        """外部数据原地变了：丢掉静态层，下一帧重画。"""
        self._data_rev += 1
        self._invalidate_layout()
        self.update()

    def _invalidate_layout(self) -> None:
        self._layout = None
        self._layout_key = None
        self._static = None
        self._static_key = None
        self._cell_rects.clear()
        self._cell_shapes.clear()
        self._clear_interactive()

    def selected_cell(self) -> tuple[int, int]:
        return self._selected

    def set_cut_cell(self, cell: tuple[int, int] | None) -> None:
        old = self._cut_cell
        if old == cell:
            return
        self._cut_cell = cell
        self._update_cells(old, cell)

    def select(self, row: int, col: int) -> None:
        old = self._selected
        self._selected = (row, col)
        self.selectionChanged.emit(row, col)
        self._update_cells(old, self._selected)

    def select_next(self) -> None:
        if not self._box:
            return
        r, c = self._selected
        old = (r, c)
        c += 1
        if c >= self._box.cols:
            c = 0
            r = (r + 1) % self._box.rows
        self._selected = (r, c)
        self.setFocus()
        self.selectionChanged.emit(r, c)
        self._update_cells(old, self._selected)

    def set_align_mode(self, on: bool) -> None:
        self._align = on
        self._drag_from = self._drag_to = None
        self.setCursor(Qt.CrossCursor if on else Qt.ArrowCursor)
        self._invalidate_layout()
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
        self._clear_interactive()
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
        if self._layout is not None and self._layout_key == self._layout_signature():
            cached = self._cell_shapes.get((row, col))
            if cached is not None:
                return cached
        ir = self.image_rect()
        quad = self._box.quad_values()
        if quad:
            h = homography(quad, _UNIT)
            u0, v0 = col / self._box.cols, row / self._box.rows
            u1, v1 = (col + 1) / self._box.cols, (row + 1) / self._box.rows
            return QPolygonF(
                [
                    QPointF(ir.x() + project(h, u, v)[0] * ir.width(),
                            ir.y() + project(h, u, v)[1] * ir.height())
                    for u, v in ((u0, v0), (u1, v0), (u1, v1), (u0, v1))
                ]
            )
        rect = self.cell_rect(row, col)
        return QPolygonF(
            [rect.topLeft(), rect.topRight(), rect.bottomRight(), rect.bottomLeft()]
        )

    def cell_rect(self, row: int, col: int) -> QRectF:
        if self._layout is not None and self._layout_key == self._layout_signature():
            cached = self._cell_rects.get((row, col))
            if cached is not None:
                return cached
        g = self.grid_rect()
        assert self._box is not None
        cw = g.width() / self._box.cols
        ch = g.height() / self._box.rows
        return QRectF(
            g.x() + col * cw + 0.5, g.y() + row * ch + 0.5, cw - 1, ch - 1
        )

    def _ensure_hit_matrix(self) -> tuple[float, ...] | None:
        """四边形 -> 单位方格；只随盒子几何变化，不随缩放/平移重算。"""
        quad = self._box.quad_values() if self._box else None
        if quad is None:
            return None
        if quad == self._hit_quad:
            return self._hit_matrix
        try:
            self._hit_matrix = homography(quad, _UNIT)
        except ValueError:
            self._hit_matrix = None
        self._hit_quad = quad
        return self._hit_matrix

    def cell_at(self, pos: QPointF) -> tuple[int, int] | None:
        if not self._box:
            return None
        if self._box.quad_values():
            h = self._ensure_hit_matrix()
            if h is not None:
                ir = self.image_rect()
                if ir.width() <= 1 or ir.height() <= 1:
                    return None
                u, v = project(
                    h,
                    (pos.x() - ir.x()) / ir.width(),
                    (pos.y() - ir.y()) / ir.height(),
                )
                if -1e-6 <= u <= 1 + 1e-6 and -1e-6 <= v <= 1 + 1e-6:
                    col = min(self._box.cols - 1, max(0, int(u * self._box.cols)))
                    row = min(self._box.rows - 1, max(0, int(v * self._box.rows)))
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

        if not self._box:
            self._draw_card(p)
            p.setPen(C_MUTED)
            f = QFont(self.font())
            f.setPixelSize(14)
            p.setFont(f)
            p.drawText(
                QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5),
                Qt.AlignCenter,
                "还没有库位盒子\n点上方「新建盒子」开始",
            )
            return

        self._draw_card(p)
        if self._interactive and self._snapshot is not None and not self._align:
            self._draw_snapshot(p)
            return

        layout = self._ensure_layout(QRectF(self.rect()).adjusted(-1, -1, 1, 1))
        if self._static is None or self._static_key != self._layout_key:
            self._build_static(layout)
        if self._static is not None:
            p.drawPixmap(0, 0, self._static)

        if self._align:
            self._draw_align(p, layout)
            return
        self._draw_overlays(p)

    def _draw_snapshot(self, p: QPainter) -> None:
        """交互中：把旧画面按新旧 image_rect 的比例贴过去，不做高清重绘。"""
        src = self._snapshot_ir
        dst = self.image_rect()
        if src.width() <= 1 or src.height() <= 1 or self._snapshot is None:
            return
        scale = dst.width() / src.width()
        p.save()
        p.setClipRect(self.rect())
        p.translate(dst.x() - src.x() * scale, dst.y() - src.y() * scale)
        p.scale(scale, scale)
        p.drawPixmap(0, 0, self._snapshot)
        p.restore()

    def _capture_snapshot(self) -> None:
        if self._interactive and self._snapshot is not None:
            return
        if self._box and self._static is None:
            layout = self._ensure_layout(QRectF(self.rect()).adjusted(-1, -1, 1, 1))
            self._build_static(layout)
        self._snapshot = self._static
        self._snapshot_ir = self.image_rect()

    def _end_interactive(self) -> None:
        if self._interactive is None and self._snapshot is None:
            return
        self._snap_timer.stop()
        self._interactive = None
        self._snapshot = None
        self.update()

    def _clear_interactive(self) -> None:
        self._snap_timer.stop()
        self._interactive = None
        self._snapshot = None

    def _layout_signature(self) -> tuple:
        box = self._box
        assert box is not None
        photo = 0 if not self._pixmap or self._pixmap.isNull() else self._pixmap.cacheKey()
        return (
            self.width(),
            self.height(),
            round(self.devicePixelRatioF(), 3),
            box.id,
            box.rows,
            box.cols,
            box.blocks,
            box.cell_w,
            box.cell_h,
            box.quad,
            photo,
            round(self._zoom, 6),
            round(self._pan.x(), 3),
            round(self._pan.y(), 3),
            self._data_rev,
        )

    def _ensure_layout(self, visible: QRectF) -> dict:
        """按当前几何重建格子布局；缩放/平移/数据不变时直接复用。"""
        key = self._layout_signature()
        if self._layout is not None and key == self._layout_key:
            return self._layout
        box = self._box
        assert box is not None
        ir = self.image_rect()
        gr = self.grid_rect()
        quad = box.quad_values()
        h = None
        if quad:
            try:
                h = homography(quad, _UNIT)
            except ValueError:
                h = None
        cw = gr.width() / box.cols
        ch = gr.height() / box.rows
        fs = max(8, min(20, int(min(ch * 0.22, cw * 0.14))))
        f_pn = QFont(self.font())
        f_pn.setPixelSize(fs)
        f_pn.setBold(True)
        f_idx = QFont(self.font())
        f_idx.setPixelSize(max(6, int(min(cw, ch) * 0.11)))
        fm = QFontMetrics(f_pn)
        has_photo = bool(self._pixmap and not self._pixmap.isNull())
        if has_photo:
            fill_empty = QColor(248, 250, 253, 140)
            fill_filled = QColor(233, 241, 255, 140)
        else:
            fill_empty = C_EMPTY
            fill_filled = C_FILLED

        cell_rects: dict[tuple[int, int], QRectF] = {}
        cell_shapes: dict[tuple[int, int], QPolygonF] = {}
        draw: list[tuple] = []
        for r in range(box.rows):
            for c in range(box.cols):
                if quad and h is not None:
                    u0, v0 = c / box.cols, r / box.rows
                    u1, v1 = (c + 1) / box.cols, (r + 1) / box.rows
                    points = []
                    for u, v in ((u0, v0), (u1, v0), (u1, v1), (u0, v1)):
                        x, y = project(h, u, v)
                        points.append(QPointF(ir.x() + x * ir.width(), ir.y() + y * ir.height()))
                    shape = QPolygonF(points)
                    cell = shape.boundingRect()
                    cell_shapes[(r, c)] = shape
                else:
                    shape = None
                    cell = QRectF(
                        gr.x() + c * cw + 0.5,
                        gr.y() + r * ch + 0.5,
                        cw - 1,
                        ch - 1,
                    )
                cell_rects[(r, c)] = cell
                if not cell.intersects(visible):
                    continue
                slot = self._cells.get((r, c))
                inner = cell.adjusted(3, 1, -3, -1)
                pn_text = ""
                pn_rect = QRectF()
                qty_text = ""
                idx_text = cell_label(r, c, box.cols, box.blocks)
                if slot:
                    pn_text = fm.elidedText(
                        display_pn(slot.pn), Qt.ElideMiddle, max(1, int(inner.width()))
                    )
                    pn_rect = inner.adjusted(0, fs * 0.15, 0, 0)
                    qty_text = (
                        f"{fmt_count(slot.qty)}"
                        f"{slot.unit if slot.qty is not None else ''}"
                    )
                draw.append(
                    (r, c, shape, cell, bool(slot), pn_text, pn_rect, qty_text, idx_text, inner)
                )

        self._layout = {
            "ir": ir,
            "gr": gr,
            "quad": quad,
            "h": h,
            "fs": fs,
            "f_pn": f_pn,
            "f_idx": f_idx,
            "fill_empty": fill_empty,
            "fill_filled": fill_filled,
            "has_photo": has_photo,
            "draw": draw,
        }
        self._layout_key = key
        self._cell_rects = cell_rects
        self._cell_shapes = cell_shapes
        return self._layout

    def _draw_card(self, p: QPainter) -> QPainterPath:
        card = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(card, 10, 10)
        dpr = self.devicePixelRatioF() or 1.0
        key = (self.width(), self.height(), round(dpr, 3))
        if self._card is None or self._card_key != key:
            pm = QPixmap(max(1, int(round(self.width() * dpr))),
                         max(1, int(round(self.height() * dpr))))
            pm.setDevicePixelRatio(dpr)
            pm.fill(Qt.transparent)
            cp = QPainter(pm)
            cp.setRenderHint(QPainter.Antialiasing)
            cp.fillPath(path, QColor("#ffffff"))
            cp.setPen(QPen(C_BORDER, 1))
            cp.drawPath(path)
            cp.end()
            self._card = pm
            self._card_key = key
        p.drawPixmap(0, 0, self._card)
        return path

    def _build_static(self, layout: dict) -> None:
        dpr = self.devicePixelRatioF() or 1.0
        width = max(1, int(round(self.width() * dpr)))
        height = max(1, int(round(self.height() * dpr)))
        pm = QPixmap(width, height)
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 10, 10)
        self._draw_content(p, layout, path)
        p.end()
        self._static = pm
        self._static_key = self._layout_key

    def _draw_content(self, p: QPainter, layout: dict, path: QPainterPath) -> None:
        box = self._box
        assert box is not None
        ir = layout["ir"]
        gr = layout["gr"]
        quad = layout["quad"]
        p.save()
        p.setClipPath(path)
        if layout["has_photo"] and self._pixmap is not None:
            p.drawPixmap(ir.toRect(), self._pixmap)
        else:
            p.fillRect(ir, QColor(theme.SURFACE_SOFT))
            p.setPen(QPen(QColor(theme.BORDER_STRONG), 1, Qt.DashLine))
            p.setBrush(Qt.NoBrush)
            p.drawRect(ir)
        p.restore()

        for (r, c, shape, cell, filled, pn_text, pn_rect, qty_text, idx_text, inner) in layout[
            "draw"
        ]:
            if shape is not None:
                p.setBrush(layout["fill_filled"] if filled else layout["fill_empty"])
                p.setPen(QPen(C_FILLED_BORDER if filled else C_GRID, 1))
                p.drawPolygon(shape)
            else:
                p.fillRect(cell, layout["fill_filled"] if filled else layout["fill_empty"])
                p.setPen(QPen(C_FILLED_BORDER if filled else C_GRID, 1))
                p.drawRect(cell)

            if filled:
                p.setFont(layout["f_pn"])
                p.setPen(C_TEXT)
                p.drawText(pn_rect, Qt.AlignCenter, pn_text)
                p.setFont(layout["f_idx"])
                slot = self._cells.get((r, c))
                p.setPen(C_WARN if slot is not None and slot.qty is None else C_INDEX_FILLED)
                p.drawText(inner, Qt.AlignLeft | Qt.AlignBottom, qty_text)
                p.drawText(inner, Qt.AlignRight | Qt.AlignBottom, idx_text)
            else:
                p.setFont(layout["f_idx"])
                p.setPen(C_INDEX)
                p.drawText(cell, Qt.AlignCenter, idx_text)

        if box.blocks > 1:
            p.setPen(QPen(QColor("#a9b8d3"), 2))
            h = layout["h"] if quad else None
            for b in range(1, box.blocks):
                if h is not None:
                    u = b / box.blocks
                    x1, y1 = project(h, u, 0)
                    x2, y2 = project(h, u, 1)
                    p.drawLine(
                        QPointF(ir.x() + x1 * ir.width(), ir.y() + y1 * ir.height()),
                        QPointF(ir.x() + x2 * ir.width(), ir.y() + y2 * ir.height()),
                    )
                else:
                    x = gr.x() + b * gr.width() / box.blocks
                    p.drawLine(QPointF(x, gr.y()), QPointF(x, gr.bottom()))

    def _draw_align(self, p: QPainter, layout: dict) -> None:
        ir = layout["ir"]
        gr = layout["gr"]
        quad = layout["quad"]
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

    def _draw_overlays(self, p: QPainter) -> None:
        hover = self._hover
        if hover:
            shape = self._cell_shapes.get(hover)
            rect = self._cell_rects.get(hover)
            if rect is not None:
                if shape is not None:
                    p.setBrush(C_HOVER)
                    p.setPen(Qt.NoPen)
                    p.drawPolygon(shape)
                else:
                    p.fillRect(rect, C_HOVER)
        selected = self._selected
        if selected:
            shape = self._cell_shapes.get(selected)
            rect = self._cell_rects.get(selected)
            if rect is not None:
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(C_SELECT, 2))
                if shape is not None:
                    p.drawPolygon(shape)
                else:
                    p.drawRect(rect.adjusted(1, 1, -1, -1))
        cut = self._cut_cell
        if cut:
            shape = self._cell_shapes.get(cut)
            rect = self._cell_rects.get(cut)
            if rect is not None:
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(C_WARN, 2, Qt.DashLine))
                if shape is not None:
                    p.drawPolygon(shape)
                else:
                    p.drawRect(rect.adjusted(2, 2, -2, -2))

    def _update_cells(self, *cells) -> None:
        """只重画受影响的格子；静态层不动，悬停不会触发全窗口重绘。"""
        if not self._cell_rects:
            self.update()
            return
        dirty: QRectF | None = None
        for cell in cells:
            if not cell:
                continue
            rect = self._cell_rects.get(cell)
            if rect is None:
                continue
            dirty = rect if dirty is None else dirty.united(rect)
        if dirty is None:
            self.update()
            return
        self.update(dirty.adjusted(-4, -4, 4, 4).toAlignedRect())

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
        self._capture_snapshot()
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
        self._interactive = "zoom"
        self._snap_timer.start(220)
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
                self._capture_snapshot()
                self._interactive = "pan"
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
        old = self._selected
        self._selected = hit
        self.selectionChanged.emit(*hit)
        self._update_cells(old, hit)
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
            old = self._hover
            self._hover = hit
            self.setToolTip(self._tooltip(hit))
            self._update_cells(old, hit)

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
            self._end_interactive()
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
            old = self._selected
            self._selected = hit
            self.selectionChanged.emit(*hit)
            self._update_cells(old, hit)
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
                old = self._hover
                self._hover = hit
                self._update_cells(old, hit)
            event.acceptProposedAction()

    def dragLeaveEvent(self, _event) -> None:
        old = self._hover
        self._hover = None
        self._update_cells(old)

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
        old = self._hover
        self._hover = None
        self._update_cells(old)

    def contextMenuEvent(self, event) -> None:
        if not self._box:
            return
        hit = self.cell_at(event.pos())
        if hit:
            old = self._selected
            self._selected = hit
            self.selectionChanged.emit(*hit)
            self._update_cells(old, hit)
            self.contextMenuRequested.emit(hit[0], hit[1])
            event.accept()

    def keyPressEvent(self, event) -> None:
        if not self._box:
            return
        r, c = self._selected
        old = (r, c)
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
        self._update_cells(old, self._selected)
