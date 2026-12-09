"""制版文件（Gerber 包）→ 光板 3D 图。

焊接页把两面制造层贴到本地生成的三维板体。卡片缩略图以及没有 WebGL
的环境使用同样的板面数据，由 QPainter 投影。

- ``board_face(fab, scale)``：板面贴图（板框外透明），毫米 → 像素；
- ``board_pixmap(fab, width, height)``：透视后的成品图（板子库缩略图用）；
- ``FabBoardView``：焊接页里那块「光板 3D」视图。
"""

from __future__ import annotations

import json
import math
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, QPointF, QRectF, QSize, Qt, QTemporaryDir, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QTransform,
)
from PySide6.QtWidgets import QApplication, QSizePolicy, QWidget

from .. import gerber
from ..fab_frames import silk_frames
from ..fab_positions import FabPosition
from ..gerber import (
    COPPER_BOTTOM,
    COPPER_TOP,
    MASK_BOTTOM,
    MASK_TOP,
    SILK_BOTTOM,
    SILK_TOP,
    Fabrication,
)

# 板面颜色：阻焊绿、铜箔（隔着一层绿油）、露铜焊盘、丝印白、板边深绿
COLOR_MASK = QColor("#17834b")
COLOR_SUBSTRATE = QColor("#385344")
COLOR_COPPER = QColor("#38a874")
COLOR_PAD = QColor("#c8cdd0")
COLOR_SILK = QColor("#eef4ec")
COLOR_EDGE = QColor("#0b3324")
COLOR_SIDE = QColor("#0e3b2a")
COLOR_THUMB_BG = QColor("#f5f8fc")

BOARD_THICKNESS_MM = 1.6
_PLACEMENT_LABEL_LIMIT = 80
_SMD_SIZES = {
    "0201": (0.6, 0.3),
    "0402": (1.0, 0.5),
    "0603": (1.6, 0.8),
    "0805": (2.0, 1.25),
    "1206": (3.2, 1.6),
    "1210": (3.2, 2.5),
    "1812": (4.5, 3.2),
    "2010": (5.0, 2.5),
    "2512": (6.3, 3.2),
}


@dataclass(frozen=True)
class PlacementMark:
    ref: str
    x: float
    y: float
    width: float = 1.6
    height: float = 1.0
    rotation: float = 0.0
    side: str = "top"
    detail: str = ""


def placement_marks(placements, fab: Fabrication) -> tuple[PlacementMark, ...]:
    """CPL 或制版包内飞针表的毫米坐标 → 板框原点。"""
    pins = defaultdict(set)
    for probe in fab.positions:
        if probe.pad_center is not None:
            pins[probe.ref.upper(), probe.side].add(probe)
    marks = []
    for item in placements or ():
        ref = str(item.ref or "").strip()
        if not ref or item.x is None or item.y is None:
            continue
        rotation = float(item.rotation or 0.0)
        side = "bottom" if item.side == "bottom" else "top"
        xy = (float(item.x), float(item.y))
        detail = ""
        if isinstance(item, FabPosition):
            probe = item
        else:
            width, height = _footprint_size(item.footprint)
            fields = [f"值 {item.value}" if item.value else "", f"封装 {item.footprint}" if item.footprint else ""]
            detail = "CPL：" + " · ".join(filter(None, fields)) if any(fields) else ""
            # CPL and probe origins may differ. A name alone cannot identify a panel instance.
            matches = [p for p in pins[ref.upper(), side]
                       if min(math.dist(xy, (p.x, p.y)), math.dist(xy, p.pad_center)) <= .1]
            probe = matches[0] if len(matches) == 1 else None
        if probe is not None:
            xy = probe.pad_center or xy
            width, height, rotation = probe.width, probe.height, probe.rotation
        marks.append(PlacementMark(ref, xy[0] - fab.origin_x, xy[1] - fab.origin_y,
                                   width, height, rotation, side, detail))
    # Duplicate probe records at exactly the same pose are one selectable item.
    return silk_frames(tuple(dict.fromkeys(marks)), fab)


def _footprint_size(name: str) -> tuple[float, float]:
    text = str(name or "").upper()
    dimensions = re.search(r"(?:^|[_-])L(\d+(?:\.\d+)?)-W(\d+(?:\.\d+)?)", text)
    if dimensions:
        return max(float(dimensions.group(1)), 0.3), max(float(dimensions.group(2)), 0.3)
    package = re.search(r"(?<!\d)(0201|0402|0603|0805|1206|1210|1812|2010|2512)(?!\d)", text)
    if package:
        return _SMD_SIZES[package.group(1)]
    if "SOT-23" in text or "SOT23" in text:
        return (2.9, 1.3)
    return (2.0, 1.2)


def _outline_path(fab: Fabrication) -> QPainterPath:
    """板框路径（毫米坐标，Y 朝上）；没有板框就按整块矩形。"""
    path = QPainterPath()
    if fab.outline:
        points = fab.outline
        path.moveTo(points[0][0], points[0][1])
        for x, y in points[1:]:
            path.lineTo(x, y)
        path.closeSubpath()
    else:
        path.addRect(QRectF(0, 0, max(fab.width, 1.0), max(fab.height, 1.0)))
    for hole in fab.holes:
        path = path.subtracted(_polygon_path(hole))
    for x, y, diameter in fab.drills:
        if diameter > 0:
            drill = QPainterPath()
            drill.addEllipse(
                QRectF(
                    x - diameter / 2,
                    y - diameter / 2,
                    diameter,
                    diameter,
                )
            )
            path = path.subtracted(drill)
    return path


def _polygon_path(points) -> QPainterPath:
    path = QPainterPath()
    if len(points) < 3:
        return path
    path.moveTo(points[0][0], points[0][1])
    for x, y in points[1:]:
        path.lineTo(x, y)
    path.closeSubpath()
    return path


def _fill_polygon(painter: QPainter, points, color: QColor) -> None:
    if len(points) < 3:
        return
    polygon = QPolygonF([QPointF(x, y) for x, y in points])
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    painter.drawPolygon(polygon)


def _draw_feature(
    painter: QPainter,
    kind: str,
    feature,
    color: QColor,
    clear: bool = False,
) -> None:
    painter.save()
    if clear:
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
        color = QColor(0, 0, 0, 0)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    if kind == "region":
        _fill_polygon(painter, feature, color)
    elif kind == "stroke":
        points, width = feature
        if len(points) >= 2:
            pen = QPen(color, max(width, 0.05))
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPolyline(QPolygonF([QPointF(x, y) for x, y in points]))
    elif kind == "flash":
        x, y, shape, w, h, sides, *rotation = feature
        painter.translate(x, y)
        if rotation:
            painter.rotate(rotation[0])
        rect = QRectF(-w / 2, -h / 2, w, h)
        if shape == "circle":
            painter.drawEllipse(QRectF(-w / 2, -w / 2, w, w))
        elif shape == "obround":
            painter.drawRoundedRect(rect, min(w, h) / 2, min(w, h) / 2)
        elif shape == "polygon" and sides >= 3:
            radius = w / 2
            points = [
                QPointF(
                    radius * math.cos(2 * math.pi * i / sides),
                    radius * math.sin(2 * math.pi * i / sides),
                )
                for i in range(sides)
            ]
            painter.drawPolygon(QPolygonF(points))
        else:
            painter.drawRect(rect)
    painter.restore()


def _layer_image(
    fab: Fabrication,
    layer: gerber.Layer,
    scale: float,
    board: QPainterPath,
    *,
    color: QColor = COLOR_COPPER,
    flash_color: QColor | None = None,
) -> QImage:
    image = QImage(
        max(int(round(fab.width * scale)), 1),
        max(int(round(fab.height * scale)), 1),
        QImage.Format.Format_ARGB32_Premultiplied,
    )
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.scale(scale, scale)
    painter.translate(0, fab.height)
    painter.scale(1, -1)
    painter.setClipPath(board)
    if layer.operations:
        for kind, feature, clear in layer.operations:
            feature_color = (
                flash_color
                if kind == "flash" and flash_color is not None
                else color
            )
            _draw_feature(painter, kind, feature, feature_color, clear)
    else:
        for region in layer.regions:
            _fill_polygon(painter, region, color)
        for points, width in layer.strokes:
            _draw_feature(painter, "stroke", (points, width), color)
        for flash in layer.flashes:
            feature_color = flash_color if flash_color is not None else color
            _draw_feature(painter, "flash", flash, feature_color)
    painter.end()
    return image


def _mask_image(
    fab: Fabrication, layer: gerber.Layer, scale: float, board: QPainterPath
) -> QImage:
    image = QImage(
        max(int(round(fab.width * scale)), 1),
        max(int(round(fab.height * scale)), 1),
        QImage.Format.Format_ARGB32_Premultiplied,
    )
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.scale(scale, scale)
    painter.translate(0, fab.height)
    painter.scale(1, -1)
    painter.setClipPath(board)
    painter.fillRect(QRectF(0, 0, fab.width, fab.height), COLOR_MASK)

    operations = layer.operations or (
        [("region", feature, False) for feature in layer.regions]
        + [("stroke", (points, width), False) for points, width in layer.strokes]
        + [("flash", feature, False) for feature in layer.flashes]
    )
    for kind, feature, clear in operations:
        _draw_feature(painter, kind, feature, COLOR_MASK, not clear)
    painter.end()
    return image


def board_face(fab: Fabrication, scale: float, side: str = "top") -> QImage:
    """把板子画成一张平铺的贴图：绿油底 + 铜箔 + 焊盘 + 丝印。

    ``scale`` 是每毫米多少像素；返回的图上板框以外是透明的，贴到 3D 上
    不会带出一块方角。
    """
    width = max(int(round(fab.width * scale)), 1)
    height = max(int(round(fab.height * scale)), 1)
    image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.scale(scale, scale)
    # Gerber 的 Y 朝上，Qt 的 Y 朝下：画之前翻一下，丝印才不会上下颠倒
    painter.translate(0, fab.height)
    painter.scale(1, -1)
    board = _outline_path(fab)
    painter.setClipPath(board)
    bottom_only = side == "bottom"
    copper = fab.get(COPPER_BOTTOM if bottom_only else COPPER_TOP)
    mask = fab.get(MASK_BOTTOM if bottom_only else MASK_TOP)
    painter.fillRect(QRectF(0, 0, fab.width, fab.height), COLOR_SUBSTRATE if mask else COLOR_MASK)
    if copper is not None:
        # 有阻焊图时，露铜看开窗，不看铜图元是 D03 焊盘还是填充/走线。
        copper_image = _layer_image(fab, copper, scale, board, color=COLOR_PAD if mask else COLOR_COPPER, flash_color=COLOR_PAD)
    else:
        copper_image = None
    mask_image = (
        _mask_image(fab, mask, scale, board)
        if mask is not None
        else None
    )
    silk_top = fab.get(SILK_TOP)
    silk_bottom = fab.get(SILK_BOTTOM)
    silk = silk_bottom if bottom_only else silk_top
    silk_image = (
        _layer_image(fab, silk, scale, board, color=COLOR_SILK)
        if silk is not None
        else None
    )
    painter.save()
    painter.resetTransform()
    painter.setClipping(False)
    for layer_image, opacity in (
        (copper_image, 1.0),
        (mask_image, 0.88),
        (silk_image, 1.0),
    ):
        if layer_image is not None:
            painter.setOpacity(opacity)
            painter.drawImage(0, 0, layer_image)
    painter.setOpacity(1.0)
    painter.restore()
    painter.setClipping(False)
    pen = QPen(COLOR_EDGE, 0.6 / max(scale, 0.01))
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(board)
    painter.end()
    return image


def _projection_scale(
    width: float,
    height: float,
    board_w: float,
    board_h: float,
    zoom: float = 1.0,
) -> float:
    room_w = width * 0.86
    room_h = height * 0.74
    # Fit both opening poses; never refit to the live orbit angle.
    c, s = math.cos(_ISO_YAW), math.sin(_ISO_YAW)
    opening_w = c * board_w + s * board_h
    opening_h = _ISO_DEPTH * (s * board_w + c * board_h)
    opening_h += BOARD_THICKNESS_MM * math.sqrt(1 - _ISO_DEPTH ** 2)
    return min(
        room_w / max(board_w, opening_w, 1.0),
        room_h / max(board_h, opening_h, 1.0),
    ) * max(float(zoom), 0.05)


_ISO_YAW = math.radians(27)
_ISO_DEPTH = 0.74  # cosine of the opening tilt from face-on


def _quad(
    width: float,
    height: float,
    board_w: float,
    board_h: float,
    *,
    yaw: float = _ISO_YAW,
    depth: float = _ISO_DEPTH,
    zoom: float = 1.0,
    side: str = "iso",
    pan: QPointF | None = None,
) -> QPolygonF:
    """把板面做成倾斜的 3D 斜视投影，保留 Gerber 的长宽比例。"""
    if side in ("top", "bottom"):
        yaw, depth = 0.0, 1.0
    scale = _projection_scale(width, height, board_w, board_h, zoom)
    cx = width / 2 + (pan.x() if pan is not None else 0)
    cy = height * 0.46 + (pan.y() if pan is not None else 0)
    cosine = math.cos(yaw)
    sine = math.sin(yaw)

    def project(x: float, y: float) -> QPointF:
        x -= board_w / 2
        y -= board_h / 2
        if side == "bottom":
            x = -x
        sx = x * cosine - y * sine
        sy = (x * sine + y * cosine) * depth
        return QPointF(cx + sx * scale, cy - sy * scale)

    return QPolygonF(
        [
            project(0, board_h),
            project(board_w, board_h),
            project(board_w, 0),
            project(0, 0),
        ]
    )


def _project(
    quad: QPolygonF, fab: Fabrication, x: float, y: float
) -> QPointF:
    """板子上的毫米坐标 → 画布坐标（和贴图用的同一个梯形透视）。

    Qt 的 ``QTransform.quadToQuad`` 是投影变换，拿它去 ``map()`` 一条
    ``QPainterPath`` 只会按仿射部分算，板框会被压成一个小方块；所以板框
    自己按双线性插值投一次（四条边和贴图完全重合，内部略有近似，肉眼看不出）。
    """
    # 位置框可能故意落在板外（CPL 与 Gerber 原点/单位不匹配时尤其常见）。
    # 这里不能钳到 0..1，否则所有异常元件都会伪装成贴在板边，反而难排查。
    u = 0.0 if fab.width <= 0 else x / fab.width
    v = 0.0 if fab.height <= 0 else y / fab.height
    # Gerber 的 Y 朝上、画布 Y 朝下：y 越大越靠上（v=0 是贴图顶边）
    v = 1.0 - v
    top = quad.at(0)
    top_right = quad.at(1)
    bottom = quad.at(3)
    bottom_right = quad.at(2)
    left = QPointF(
        top.x() + (bottom.x() - top.x()) * v,
        top.y() + (bottom.y() - top.y()) * v,
    )
    right = QPointF(
        top_right.x() + (bottom_right.x() - top_right.x()) * v,
        top_right.y() + (bottom_right.y() - top_right.y()) * v,
    )
    return QPointF(
        left.x() + (right.x() - left.x()) * u,
        left.y() + (right.y() - left.y()) * u,
    )


def _project_polygon(
    quad: QPolygonF, fab: Fabrication, points
) -> QPolygonF:
    return QPolygonF([_project(quad, fab, x, y) for x, y in points])


def _placement_polygon(mark: PlacementMark) -> list[tuple[float, float]]:
    """封装中心坐标与旋转 → 板面上的四角。"""
    angle = math.radians(mark.rotation)
    cosine, sine = math.cos(angle), math.sin(angle)
    return [
        (
            mark.x + dx * cosine - dy * sine,
            mark.y + dx * sine + dy * cosine,
        )
        for dx, dy in (
            (-mark.width / 2, -mark.height / 2),
            (mark.width / 2, -mark.height / 2),
            (mark.width / 2, mark.height / 2),
            (-mark.width / 2, mark.height / 2),
        )
    ]


def _draw_placements(
    painter: QPainter,
    fab: Fabrication,
    quad: QPolygonF,
    placements: tuple[PlacementMark, ...],
    selected: set[str],
    hovered: str,
    side: str,
    width: float,
    height: float,
    welded: set[str] | None = None,
) -> None:
    visible = [
        mark
        for mark in placements
        if (side != "bottom" and mark.side != "bottom")
        or (side == "bottom" and mark.side == "bottom")
    ]
    welded = welded or set()
    painter.save()
    painter.setFont(QFont("Segoe UI", 8, QFont.Weight.DemiBold))
    metrics = QFontMetricsF(painter.font())
    show_all_labels = len(visible) <= _PLACEMENT_LABEL_LIMIT
    for mark in visible:
        points = _project_polygon(quad, fab, _placement_polygon(mark))
        ref = mark.ref.upper()
        is_selected = ref in selected
        active = is_selected or ref == hovered
        color = (
            QColor("#ffd34d") if is_selected
            else QColor("#2fbf71") if ref in welded
            else QColor("#ff4d4f")
        )
        painter.setPen(QPen(color, 2.2 if active else 1.4))
        painter.setBrush(QColor(color.red(), color.green(), color.blue(), 58 if active else 24))
        painter.drawPolygon(points)
        label = mark.ref
        label_width = metrics.horizontalAdvance(label) + 8
        center = QPointF(
            sum(point.x() for point in points) / 4,
            sum(point.y() for point in points) / 4,
        )
        label_rect = QRectF(
            center.x() - label_width / 2,
            center.y() - 9,
            label_width,
            18,
        )
        if active or show_all_labels:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#101820") if active else QColor(16, 24, 32, 200))
            painter.drawRoundedRect(label_rect, 3, 3)
            painter.setPen(color)
            painter.drawText(label_rect, Qt.AlignmentFlag.AlignCenter, label)
    painter.restore()


def _mark_at(
    fab: Fabrication,
    quad: QPolygonF,
    placements: tuple[PlacementMark, ...],
    side: str,
    point: QPointF,
) -> str:
    best = None
    for mark in placements:
        if side == "bottom" and mark.side != "bottom":
            continue
        if side != "bottom" and mark.side == "bottom":
            continue
        polygon = _project_polygon(quad, fab, _placement_polygon(mark))
        if polygon.containsPoint(point, Qt.FillRule.OddEvenFill):
            if best is None or mark.width * mark.height < best.width * best.height:
                best = mark
    return best.ref if best is not None else ""


def draw_board(
    painter: QPainter,
    fab: Fabrication,
    width: float,
    height: float,
    *,
    thickness_mm: float = BOARD_THICKNESS_MM,
    side: str = "iso",
    placements: tuple[PlacementMark, ...] = (),
    selected: set[str] | None = None,
    hovered: str = "",
    yaw: float = _ISO_YAW,
    depth: float = _ISO_DEPTH,
    zoom: float = 1.0,
    pan: QPointF | None = None,
    face: QImage | None = None,
    welded: set[str] | None = None,
) -> None:
    """在 ``painter`` 上画一块有厚度的板（贴图 + 板厚侧面 + 影子）。

    侧面不能按「外框四条边」挤：真实的板框经常是带舌头、缺角的异形，
    只在四角挤出会画出一块方板。这里把板框多边形整条按透视投到画布上，
    再沿着它的**每一条边**往下挤出板厚，板形才对。
    """
    if fab.width <= 0 or fab.height <= 0:
        return
    room = _projection_scale(width, height, fab.width, fab.height, zoom)
    quad = _quad(
        width, height, fab.width, fab.height,
        yaw=yaw, depth=depth, zoom=zoom, side=side, pan=pan,
    )
    thickness = 0.0 if side in ("top", "bottom") else thickness_mm * room * math.sqrt(1 - depth ** 2)
    face_side = "bottom" if side == "bottom" else "top"
    if face is None:
        face = board_face(fab, room, face_side)
    boundary_loops = [
        _project_polygon(quad, fab, points) for points in _boundary_loops(fab)
    ]
    outline = boundary_loops[0]
    # 影子：在四分之一大小的画布上画一次板形，放大铺回去时自带柔边
    # （直接叠几层偏移的多边形会出现一圈圈灰条，像台阶）
    painter.drawPixmap(0, 0, _shadow_pixmap(outline, width, height, thickness))
    # 板厚：沿板框每条边往下挤出。朝左的边亮一点、朝右的暗一点，
    # 靠这点明暗差出「有厚度」的感觉。
    if thickness > 0:
        for loop in boundary_loops:
            _draw_walls(painter, loop, thickness)
    transform = QTransform.quadToQuad(
        QPolygonF(
            [
                QPointF(0, 0),
                QPointF(face.width(), 0),
                QPointF(face.width(), face.height()),
                QPointF(0, face.height()),
            ]
        ),
        quad,
    )
    painter.save()
    painter.setTransform(transform, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    painter.drawImage(QRectF(0, 0, face.width(), face.height()), face)
    painter.restore()
    # 板边描一圈深色：光板贴在深色背景上时，轮廓靠这条线立住
    pen = QPen(COLOR_EDGE, 1.0)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    for loop in boundary_loops:
        painter.drawPolygon(loop)
    if placements:
        _draw_placements(
            painter, fab, quad, placements, selected or set(), hovered,
            side, width, height, welded,
        )


def _outline_points(fab: Fabrication) -> list[tuple[float, float]]:
    """板框的外边界；没有板框时按 Gerber 范围退回矩形。"""
    if fab.outline:
        return list(fab.outline)
    return [
        (0.0, 0.0),
        (max(fab.width, 1.0), 0.0),
        (max(fab.width, 1.0), max(fab.height, 1.0)),
        (0.0, max(fab.height, 1.0)),
    ]


def _boundary_loops(fab: Fabrication) -> list[list[tuple[float, float]]]:
    loops = [_outline_points(fab)]
    loops.extend(hole for hole in fab.holes if len(hole) >= 3)
    for x, y, diameter in fab.drills:
        if diameter <= 0:
            continue
        loops.append(
            [
                (
                    x + diameter / 2 * math.cos(2 * math.pi * index / 32),
                    y + diameter / 2 * math.sin(2 * math.pi * index / 32),
                )
                for index in range(32)
            ]
        )
    return loops


def _draw_walls(painter: QPainter, outline: QPolygonF, thickness: float) -> None:
    """沿板框多边形挤出板厚：每条边一个竖条，颜色按朝向明暗。"""
    painter.setPen(Qt.PenStyle.NoPen)
    count = outline.count()
    if count < 3:
        return
    for index in range(count):
        a = outline.at(index)
        b = outline.at((index + 1) % count)
        if abs(b.x() - a.x()) < 0.6 and abs(b.y() - a.y()) < 0.6:
            continue
        # 朝左（b 在 a 左边）的侧面亮，朝右的暗：假装光从左上来
        shade = -1 if b.x() < a.x() else 1
        painter.setBrush(_wall_color(shade))
        painter.drawPolygon(
            QPolygonF(
                [
                    a,
                    b,
                    QPointF(b.x(), b.y() + thickness),
                    QPointF(a.x(), a.y() + thickness),
                ]
            )
        )



def _wall_color(shade: int) -> QColor:
    color = QColor(COLOR_SIDE)
    if shade < 0:
        return color.lighter(112)
    return color.darker(108)


def _shadow_pixmap(
    outline: QPolygonF, width: float, height: float, thickness: float
):
    """板子的柔影：小画布上画一次再放大，自带模糊边。

    直接在原尺寸叠几层偏移的多边形会露出一圈圈灰条（每层边缘都是硬的），
    缩小一半画、放大铺回来，边缘就糊开了。
    """
    scale = 0.25
    small = QImage(
        max(int(width * scale), 8),
        max(int(height * scale), 8),
        QImage.Format.Format_ARGB32_Premultiplied,
    )
    small.fill(Qt.GlobalColor.transparent)
    painter = QPainter(small)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.scale(scale, scale)
    shadow = QPolygonF(
        [QPointF(p.x(), p.y() + thickness * 1.4) for p in outline]
    )
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(0, 0, 0, 70))
    painter.drawPolygon(shadow)
    painter.end()
    return QPixmap.fromImage(
        small.scaled(
            int(width),
            int(height),
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    )


def board_pixmap(fab: Fabrication, size: QSize) -> QPixmap:
    """一张透视后的成品图（板子库缩略图 / 板图补位用）。"""
    width = max(size.width(), 40)
    height = max(size.height(), 24)
    image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(COLOR_THUMB_BG)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    draw_board(painter, fab, width, height)
    painter.end()
    return QPixmap.fromImage(image)


class FabBoardView(QWidget):
    """焊接页里「由制版文件生成」的光板 3D 视图（没有 Html 时用）。"""

    placementPicked = Signal(str)

    _DRAG_THRESHOLD = 4.0
    _MIN_DEPTH = 0.22
    _MAX_DEPTH = 1.0
    _MIN_ZOOM = 0.65
    _MAX_ZOOM = 2.4

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._fab: Fabrication | None = None
        self._caption = ""
        self._side = "iso"
        self._placements: tuple[PlacementMark, ...] = ()
        self._welded: set[str] = set()
        self._selected: set[str] = set()
        self._hovered = ""
        self._yaw = _ISO_YAW
        self._depth = _ISO_DEPTH
        self._zoom = 1.0
        self._pan = QPointF()
        self._press_pos = QPointF()
        self._drag_start_yaw = self._yaw
        self._drag_start_depth = self._depth
        self._dragging = False
        self._moved = False
        self._faces: dict[str, QImage] = {}
        self._web = None
        self._scene_dir = None
        self._generation = 0
        self._web_ready = False
        self._scene_timer = QTimer(self, singleShot=True)
        self._scene_timer.timeout.connect(self._load_local_scene)
        self._scene_dirty = False
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(220)
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def set_fab(self, fab: Fabrication | None, caption: str = "") -> None:
        self._fab = fab
        self._faces.clear()
        self._placements = ()
        self._welded.clear()
        self._selected.clear()
        self._caption = caption
        self._side = "iso"
        self._reset_view()
        self._zoom = 1.0
        self._dragging = False
        self._moved = False
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self._queue_scene()
        self.update()

    def set_side(self, side: str) -> None:
        self._side = side if side in ("top", "bottom") else "iso"
        self._reset_view()
        if self._web_ready:
            self._web.page().runJavaScript(f"window.fabView.setSide({json.dumps(self._side)})")
        self.update()

    def set_placements(self, placements) -> None:
        self._placements = tuple(placements or ())
        self._selected.clear()
        self._hovered = ""
        self._queue_scene()
        self.update()

    def set_welded(self, refs, *, force: bool = False) -> None:
        welded = {str(ref).strip().upper() for ref in refs or () if ref}
        if not force and welded == self._welded:
            return
        self._welded = welded
        if self._web_ready:
            self._web.page().runJavaScript(
                f"window.fabView.setWelded({json.dumps(sorted(welded))})"
            )
        self.update()

    def highlight(self, refs) -> None:
        self._selected = {str(ref).strip().upper() for ref in refs or () if ref}
        if self._web_ready:
            self._web.page().runJavaScript(f"window.fabView.highlight({json.dumps(sorted(self._selected))})")
        self.update()

    def _queue_scene(self) -> None:
        self._generation += 1
        self._scene_dirty = True
        self._web_ready = False
        if self._web is not None:
            self._web.hide()
        if self.isVisible():
            self._scene_timer.start(0)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if self._scene_dirty:
            self._scene_timer.start(0)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self._web is not None:
            self._web.setGeometry(0, 0, self.width(), max(self.height() - 34, 1))

    def _load_local_scene(self) -> None:
        if not self.isVisible() or not self._scene_dirty:
            return
        self._scene_dirty = False
        if not self.has_board() or QApplication.platformName() in ("offscreen", "minimal"):
            return
        try:
            from PySide6.QtWebChannel import QWebChannel
            from PySide6.QtWebEngineCore import QWebEngineSettings
            from PySide6.QtWebEngineWidgets import QWebEngineView
        except ImportError:
            return  # Qt Essentials：保留可旋转的原生视图。
        from .fab_preview import write_preview

        if self._web is None:
            self._web = QWebEngineView(self)
            self._web.settings().setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, False)
            self._channel = QWebChannel(self._web)
            self._bridge = _FabBridge(self)
            self._channel.registerObject("fab", self._bridge)
            self._web.page().setWebChannel(self._channel)
            self._web.renderProcessTerminated.connect(lambda *_: self._scene_ready(self._generation, False))
            self._web.setGeometry(0, 0, self.width(), max(self.height() - 34, 1))
            self._scene_dir = QTemporaryDir()
        if not self._scene_dir.isValid():
            return
        target = Path(self._scene_dir.path()) / "board.html"
        try:
            write_preview(
                target, self._fab, self._placements, self._caption,
                generation=self._generation, welded_refs=self._welded,
            )
        except (OSError, ValueError):
            return
        url = QUrl.fromLocalFile(str(target))
        url.setQuery(f"v={self._generation}")
        self._web.show()
        self._web.load(url)

    def _scene_ready(self, generation: int, ok: bool) -> None:
        if generation != self._generation or self._web is None:
            return
        self._web_ready = ok
        self._web.setVisible(ok)
        if ok:
            self.set_side(self._side)
            self.set_welded(self._welded, force=True)
            self.highlight(self._selected)
        self.update()

    def side(self) -> str:
        return self._side

    def ref_sides(self, refs) -> dict[str, str]:
        wanted = {ref.strip().upper() for ref in refs}
        return {mark.ref.upper(): mark.side for mark in self._placements if mark.ref.upper() in wanted}

    def ref_detail(self, ref: str) -> str:
        return next((mark.detail for mark in self._placements if mark.ref.upper() == ref), "")

    def has_board(self) -> bool:
        fab = self._fab
        return fab is not None and fab.width > 0 and fab.height > 0

    def _reset_view(self) -> None:
        self._pan = QPointF()
        self._hovered = ""
        if self._side in ("top", "bottom"):
            self._yaw = 0.0
            self._depth = 1.0
        else:
            self._yaw = _ISO_YAW
            self._depth = _ISO_DEPTH

    def _view_parameters(self) -> tuple[float, float, float]:
        return self._yaw, self._depth, self._zoom

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect())
        painter.fillRect(rect, QColor("#1d2430"))
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        fab = self._fab
        if fab is None or fab.width <= 0:
            painter.setPen(QColor("#8b98ab"))
            painter.drawText(
                rect,
                Qt.AlignmentFlag.AlignCenter,
                "还没有制版文件\n上传嘉立创下单的 Gerber 压缩包就能画光板 3D",
            )
            painter.end()
            return
        yaw, depth, zoom = self._view_parameters()
        if self._web is None or self._web.isHidden():
            side = "bottom" if self._side == "bottom" else "top"
            if side not in self._faces:
                self._faces[side] = board_face(fab, min(32, 1600 / max(fab.width, fab.height)), side)
            painter.save()
            painter.setClipRect(QRectF(0, 0, rect.width(), rect.height() - 34))
            draw_board(
                painter, fab, rect.width(), rect.height() - 34,
                side=self._side, placements=self._placements, selected=self._selected,
                hovered=self._hovered, yaw=yaw, depth=depth, zoom=zoom, pan=self._pan,
                face=self._faces[side], welded=self._welded,
            )
            painter.restore()
        painter.setPen(QColor("#c8d2e0"))
        caption = self._caption or _caption_for(fab)
        painter.drawText(
            QRectF(0, rect.height() - 30, rect.width(), 24),
            Qt.AlignmentFlag.AlignCenter,
            caption,
        )
        painter.end()

    def _pick_at(self, point: QPointF) -> str:
        fab = self._fab
        if fab is None or fab.width <= 0 or fab.height <= 0:
            return ""
        width, height = float(self.width()), float(self.height() - 34)
        if not QRectF(0, 0, width, height).contains(point):
            return ""
        yaw, depth, zoom = self._view_parameters()
        quad = _quad(
            width, height, fab.width, fab.height,
            yaw=yaw, depth=depth, zoom=zoom, side=self._side, pan=self._pan,
        )
        return _mark_at(fab, quad, self._placements, self._side, point)

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_pos = QPointF(event.position())
            self._drag_start_pan = self._pan
            self._drag_start_yaw = self._yaw
            self._drag_start_depth = self._depth
            self._dragging = True
            self._moved = False
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if self._dragging:
            delta = QPointF(event.position()) - self._press_pos
            if self._moved or (
                abs(delta.x()) + abs(delta.y())
                >= self._DRAG_THRESHOLD
            ):
                self._moved = True
                if self._side in ("top", "bottom"):
                    self._pan = self._drag_start_pan + delta
                else:
                    self._yaw = self._drag_start_yaw - delta.x() * 0.008
                    self._depth = max(
                        self._MIN_DEPTH,
                        min(self._MAX_DEPTH, self._drag_start_depth - delta.y() * 0.004),
                    )
                self._hovered = ""
                self.update()
            event.accept()
            return
        ref = self._pick_at(event.position())
        if ref != self._hovered:
            self._hovered = ref
            self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            moved = self._moved
            self._dragging = False
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            if not moved:
                ref = self._pick_at(event.position())
                if ref:
                    self.placementPicked.emit(ref)
            self._moved = False
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        steps = event.angleDelta().y() / 120.0
        if steps:
            self._zoom = max(
                self._MIN_ZOOM,
                min(self._MAX_ZOOM, self._zoom * (1.16 ** steps)),
            )
            self.update()
        event.accept()

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if not self._dragging and self._hovered:
            self._hovered = ""
            self.update()
        super().leaveEvent(event)


def _caption_for(fab: Fabrication) -> str:
    return f"光板 3D · 由制版文件生成 · {fab.summary()}"


class _FabBridge(QObject):
    """只接收本地场景的就绪通知和位号；换板后不再处理旧页回调。"""

    @Slot(int, bool)
    def ready(self, generation: int, ok: bool) -> None:
        self.parent()._scene_ready(generation, ok)

    @Slot(int, str)
    def picked(self, generation: int, ref: str) -> None:
        view = self.parent()
        if generation == view._generation and view._web_ready:
            view.placementPicked.emit(ref)
