"""盒子缩略图：焊接页悬停预览用，画出格子图并高亮指定格位。

每个盒子按自己的行/列/分区和格子实际尺寸画格子图（不放盒子照片），
被点名的格位填橙色高亮。渲染用 QImage，可以在 HTTP 服务线程里跑。
"""

from __future__ import annotations

from collections import OrderedDict
from pathlib import Path
from urllib.parse import parse_qs

from PySide6.QtCore import QBuffer, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen

from .store import Box, Store, cell_label

C_BG = QColor("#ffffff")
C_EMPTY = QColor("#fbfcfe")
C_GRID = QColor("#c8d2e2")
C_BLOCK = QColor("#a9b8d3")
C_INDEX = QColor("#c8d0dd")
C_MARK_FILL = QColor(255, 138, 0, 80)
C_MARK_EDGE = QColor("#ff6a00")
C_MARK_TEXT = QColor("#7a2f00")


def _font(pixel_size: int, bold: bool = False) -> QFont:
    font = QFont()
    font.setPixelSize(pixel_size)
    font.setBold(bold)
    return font


def _label_size(rect: QRectF, factor: float, minimum: int, maximum: int) -> int:
    return max(minimum, min(maximum, int(min(rect.width(), rect.height()) * factor)))


def _cell_rect(box: Box, grid: QRectF, row: int, col: int) -> QRectF:
    cw = grid.width() / box.cols
    ch = grid.height() / box.rows
    return QRectF(grid.x() + col * cw, grid.y() + row * ch, cw, ch)


def _draw_grid(
    painter: QPainter,
    box: Box,
    grid: QRectF,
    marks: list[tuple[int, int]],
) -> None:
    rects = [
        [_cell_rect(box, grid, r, c) for c in range(box.cols)]
        for r in range(box.rows)
    ]
    painter.setBrush(Qt.NoBrush)
    painter.setPen(QPen(C_GRID, 1))
    for row in rects:
        for rect in row:
            painter.drawRect(rect)

    if box.blocks > 1:
        painter.setPen(QPen(C_BLOCK, 2))
        for b in range(1, box.blocks):
            x = grid.x() + b * grid.width() / box.blocks
            painter.drawLine(QPointF(x, grid.top()), QPointF(x, grid.bottom()))

    # 同一张图里格子尺寸一致，字号只需要建一次 QFont
    mark_set = set(marks)
    fonts: dict[tuple[int, bool], QFont] = {}

    def font(size: int, bold: bool = False) -> QFont:
        key = (size, bold)
        f = fonts.get(key)
        if f is None:
            f = _font(size, bold)
            fonts[key] = f
        return f

    index_font = None
    for r in range(box.rows):
        for c in range(box.cols):
            if (r, c) in mark_set:
                continue
            rect = rects[r][c]
            if index_font is None:
                index_font = font(_label_size(rect, 0.3, 6, 12))
                painter.setFont(index_font)
                painter.setPen(C_INDEX)
            painter.drawText(
                rect, Qt.AlignCenter, cell_label(r, c, box.cols, box.blocks)
            )

    for r, c in marks:
        rect = rects[r][c]
        painter.fillRect(rect.adjusted(1, 1, -1, -1), C_MARK_FILL)
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(C_MARK_EDGE, 2))
        painter.drawRect(rect.adjusted(1, 1, -1, -1))
        painter.setFont(font(_label_size(rect, 0.36, 8, 16), bold=True))
        painter.setPen(C_MARK_TEXT)
        painter.drawText(
            rect, Qt.AlignCenter, cell_label(r, c, box.cols, box.blocks)
        )


def render_box_thumb(
    box: Box,
    cells: list[tuple[int, int]] | tuple[tuple[int, int], ...],
    *,
    max_width: int = 320,
    max_height: int = 240,
) -> QImage:
    """画盒子格子图缩略图：按格子实际宽高比，高亮 cells 格位。"""
    marks = sorted(
        {(int(r), int(c)) for r, c in cells if 0 <= r < box.rows and 0 <= c < box.cols}
    )
    pad = 6
    width_mm = box.cols * box.cell_w
    height_mm = box.rows * box.cell_h
    if width_mm > 0 and height_mm > 0:
        unit_w, unit_h = width_mm, height_mm
    else:
        unit_w, unit_h = float(box.cols), float(box.rows)
    scale = min(
        (max_width - 2 * pad) / unit_w,
        (max_height - 2 * pad) / unit_h,
    )
    width = int(round(unit_w * scale)) + 2 * pad
    height = int(round(unit_h * scale)) + 2 * pad
    image = QImage(width, height, QImage.Format_ARGB32)
    image.fill(C_BG)
    painter = QPainter(image)
    painter.setRenderHints(QPainter.Antialiasing)
    grid = QRectF(pad, pad, width - 2 * pad, height - 2 * pad)
    painter.fillRect(grid, C_EMPTY)
    painter.setPen(QPen(QColor("#d7deea"), 1, Qt.DashLine))
    painter.setBrush(Qt.NoBrush)
    painter.drawRect(grid)
    _draw_grid(painter, box, grid, marks)
    painter.end()
    return image


_CACHE: "OrderedDict[tuple, bytes]" = OrderedDict()
_CACHE_MAX = 256


def _cache_put(key: tuple, data: bytes) -> None:
    """小 LRU：命中移到末尾，满了淘汰最久没用的。"""
    _CACHE[key] = data
    _CACHE.move_to_end(key)
    while len(_CACHE) > _CACHE_MAX:
        _CACHE.popitem(last=False)


def thumb_png(
    store: Store,
    box_id: int,
    cells: list[tuple[int, int]] | tuple[tuple[int, int], ...],
    *,
    max_width: int = 320,
    max_height: int = 240,
) -> bytes | None:
    """渲染 PNG 字节；按盒子和格位缓存。盒子不存在返回 None。"""
    box = store.box(box_id)
    if box is None:
        return None
    marks = tuple(sorted({(int(r), int(c)) for r, c in cells}))
    key = (
        box_id,
        box.rows,
        box.cols,
        box.blocks,
        box.cell_w,
        box.cell_h,
        marks,
        max_width,
        max_height,
    )
    data = _CACHE.get(key)
    if data is not None:
        _CACHE.move_to_end(key)
        return data
    image = render_box_thumb(box, marks, max_width=max_width, max_height=max_height)
    buffer = QBuffer()
    buffer.open(QIODevice.WriteOnly)
    image.save(buffer, "PNG")
    data = bytes(buffer.data())
    buffer.close()
    _cache_put(key, data)
    return data


def parse_thumb_query(query: str) -> tuple[int, tuple[tuple[int, int], ...]] | None:
    """解析 /stockloc/thumb?box=3&cells=1,2;0,4 的查询串。"""
    params = parse_qs(query or "")
    try:
        box_id = int((params.get("box") or ["0"])[0])
    except ValueError:
        return None
    if box_id <= 0:
        return None
    cells: list[tuple[int, int]] = []
    for item in (params.get("cells") or [""])[0].split(";"):
        parts = item.split(",")
        if len(parts) != 2:
            continue
        try:
            cells.append((int(parts[0]), int(parts[1])))
        except ValueError:
            continue
    return box_id, tuple(cells)


class ThumbService:
    """给本机 HTTP 线程用：自己开一个线程安全的 Store 读盒子。"""

    def __init__(self, db_path: str | Path):
        self._store = Store(db_path, check_same_thread=False)

    def png(self, box_id: int, cells) -> bytes | None:
        return thumb_png(self._store, box_id, cells)

    def close(self) -> None:
        self._store.conn.close()
