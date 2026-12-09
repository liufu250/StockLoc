"""板子的真 3D：板框挤出板厚，元件用立创导出里的三角网格画，可转、可点选。

元件模型来自离线 Html 的 ``__ENGING_OBJ_PRELOAD__``（`obj_mesh.py` 解析出来的
OBJ 三角网格，单位毫米），位置来自同一份 Html 的 ``designator_info``
（`html_model.py`），板框来自制版文件（Gerber）。三样都是一比一的真实数据，
所以画出来的就是立创焊接辅助里那块板 —— 只是换成我们自己的渲染器，好让它
能选中、能按位号点亮。

渲染是画家算法：把每个三角形按深度排序后逐个填。网格太密就先抽稀（保留面积
大的三角），一块板上百颗元件也画得动。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPolygonF

# 每个网格最多保留多少三角（原件动辄几千个面，抽稀后肉眼几乎看不出）
MAX_TRIS = 260
# 元件的默认颜色（网格没给材质色时的底色）
DEFAULT_COLOR = (0.80, 0.82, 0.86)


@dataclass
class Part3D:
    """一颗元件：位号、板面坐标（毫米）、旋转、在哪一面，以及它的网格。"""

    ref: str
    x: float = 0.0
    y: float = 0.0
    rotation: float = 0.0
    side: str = "top"
    size: tuple[float, float, float] = (1.6, 0.8, 0.5)
    mesh: object | None = None  # obj_mesh.Mesh
    offset: tuple[float, float, float] = (0.0, 0.0, 0.0)

    @property
    def height(self) -> float:
        if self.mesh is not None:
            return max(self.mesh.high[2] - self.mesh.low[2], 0.1)
        return self.size[2]

    @property
    def footprint(self) -> tuple[float, float]:
        if self.mesh is not None:
            return (
                max(self.mesh.high[0] - self.mesh.low[0], 0.1),
                max(self.mesh.high[1] - self.mesh.low[1], 0.1),
            )
        return (self.size[0], self.size[1])


@dataclass
class Scene:
    """一块板：板框（毫米，原点左下）、板厚、元件。"""

    outline: list[tuple[float, float]] = field(default_factory=list)
    parts: list[Part3D] = field(default_factory=list)
    width: float = 0.0
    height: float = 0.0
    thickness: float = 1.6
    testpoints: list[str] = field(default_factory=list)

    def has_board(self) -> bool:
        return bool(self.outline)

    def by_ref(self, ref: str) -> list[Part3D]:
        key = str(ref or "").upper()
        return [part for part in self.parts if part.ref.upper() == key]


class Camera:
    """绕板子转的相机：方位角、俯仰角、缩放（像素/毫米）。

    屏幕上的纵轴按 ``cos(pitch)`` 压缩、深度按 ``sin(pitch)`` 算，所以：

    * ``pitch = 0°`` 是正上方俯视 —— 正投影，看的是**顶面**；
    * ``pitch = 90°`` 是平视侧面 —— 板子成一条线；
    * ``pitch = 180°`` 是正下方仰视 —— 正投影，看的是**底面**。

    顶面 / 底面两个视图都是一比一的正投影，量尺寸、对位号都靠得住。
    """

    def __init__(self) -> None:
        self.yaw = math.radians(-18.0)
        self.pitch = math.radians(58.0)
        self.zoom = 8.0

    def copy(self) -> "Camera":
        return Camera().from_state(self)

    def from_state(self, other: "Camera") -> "Camera":
        self.yaw, self.pitch, self.zoom = other.yaw, other.pitch, other.zoom
        return self

    @property
    def looking_up(self) -> bool:
        """现在看的是板子的底面吗（仰视）。"""
        return math.cos(self.pitch) < 0.0

    def to_top(self, yaw: float = 0.0) -> None:
        """切到顶面视图（正投影俯视）。"""
        self.yaw = yaw
        self.pitch = 0.0

    def to_bottom(self, yaw: float = 0.0) -> None:
        """切到底面视图（正投影仰视）。"""
        self.yaw = yaw
        self.pitch = math.pi

    def is_flat(self) -> bool:
        """是不是正对着看（俯视 / 仰视的正投影）。

        屏幕纵轴的压缩系数是 ``cos(pitch)``：pitch 0° 是正上方俯视（压缩 1，
        正投影），90° 是平视（压缩 0，板子成一条线）。所以「正投影」就是
        ``sin(pitch) ≈ 0``。
        """
        return abs(math.sin(self.pitch)) <= 0.02


_BOARD_TOP = QColor("#1d6d4c")
_BOARD_SIDE = QColor("#14513a")
_BOARD_BOTTOM = QColor("#0c3524")
_BOARD_EDGE = QColor("#08291c")
_PICK = QColor("#ffcc33")


class Model3DView:
    """把 :class:`Scene` 画进 painter（控件只负责把鼠标事件转进来）。

    投影是正交轴测：先按方位角绕板子转、再按俯仰角压扁，1 mm 就是 1 mm。
    """

    def __init__(self, scene: Scene | None = None, camera: Camera | None = None):
        self.scene = scene or Scene()
        self.camera = camera or Camera()
        self.selected: set[str] = set()
        self.hovered = ""
        self._rect = QRectF()
        self._cache: dict[str, list] = {}

    # ---------------- 投影 ----------------
    def project(self, x: float, y: float, z: float) -> tuple[float, float, float]:
        """板面坐标（毫米）→（屏幕 x、屏幕 y、深度）。深度大的先画。

        深度朝观察者越大：90°（俯视）时看的是 z（越高越靠前），
        0°（平视）时看的是 y，-90°（仰视）时看的是 −z。背面（底面）视图
        靠这一点自然把板底和底部元件排到前面。
        """
        dx = x - self.scene.width / 2
        dy = y - self.scene.height / 2
        cos, sin = math.cos(self.camera.yaw), math.sin(self.camera.yaw)
        rx = dx * cos - dy * sin
        ry = dx * sin + dy * cos
        cos_p, sin_p = math.cos(self.camera.pitch), math.sin(self.camera.pitch)
        depth = ry * sin_p + z * cos_p
        rect = self._rect
        return (
            rect.x() + rect.width() / 2 + rx * self.camera.zoom,
            rect.y() + rect.height() / 2 - (ry * cos_p - z * sin_p) * self.camera.zoom,
            depth,
        )

    def fit(self, rect: QRectF) -> None:
        self._rect = rect
        if self.scene.width <= 0 or self.scene.height <= 0:
            return
        tallest = max((part.height for part in self.scene.parts), default=4.0)
        cos_p = abs(math.cos(self.camera.pitch))
        sin_p = abs(math.sin(self.camera.pitch))
        cos_y = abs(math.cos(self.camera.yaw))
        sin_y = abs(math.sin(self.camera.yaw))
        span_x = cos_y * self.scene.width + sin_y * self.scene.height
        span_y = (sin_y * self.scene.width + cos_y * self.scene.height) * cos_p
        span_y += (self.scene.thickness + tallest) * sin_p
        room = min(
            rect.width() * 0.84 / max(span_x, 1.0),
            rect.height() * 0.82 / max(span_y, 1.0),
        )
        self.camera.zoom = max(room, 0.4)

    # ---------------- 画 ----------------
    def paint(self, painter: QPainter, rect: QRectF) -> None:
        self.fit(rect)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if not self.scene.outline:
            painter.setPen(QColor("#8b98ab"))
            painter.drawText(
                rect.adjusted(30, 30, -30, -30),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                "这块板还没有板框和元件坐标\n\n"
                "传一份制版文件（Gerber 包）就有板形；\n"
                "再传它的立创离线 Html，元件就会按真实模型立起来。",
            )
            return
        self._paint_board(painter)
        self._paint_parts(painter)

    def _paint_board(self, painter: QPainter) -> None:
        outline = self.scene.outline
        top, bottom = self.scene.thickness, 0.0
        faces: list[tuple[float, str, list[tuple[float, float, float]]]] = []
        ring_top = [(x, y, top) for x, y in outline]
        faces.append((_mean_depth(self, ring_top), "top", ring_top))
        ring_low = [(x, y, bottom) for x, y in outline]
        faces.append((_mean_depth(self, ring_low), "bottom", ring_low))
        for index in range(len(outline)):
            a = outline[index]
            b = outline[(index + 1) % len(outline)]
            faces.append(
                (
                    _mean_depth(self, [(a[0], a[1], bottom), (b[0], b[1], top)]),
                    "side",
                    [
                        (a[0], a[1], bottom),
                        (b[0], b[1], bottom),
                        (b[0], b[1], top),
                        (a[0], a[1], top),
                    ],
                )
            )
        painter.setPen(Qt.PenStyle.NoPen)
        for _depth, kind, points in sorted(faces, key=lambda item: -item[0]):
            painter.setBrush(
                _BOARD_TOP
                if kind == "top"
                else _BOARD_SIDE
                if kind == "side"
                else _BOARD_BOTTOM
            )
            painter.drawPolygon(_poly(self, points))
        painter.setPen(_BOARD_EDGE)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPolygon(_poly(self, ring_top))

    def _paint_parts(self, painter: QPainter) -> None:
        painter.setPen(Qt.PenStyle.NoPen)
        batches = sorted(
            ((self._part_depth(part), part) for part in self.visible_parts()),
            key=lambda item: item[0],
        )
        for _depth, part in batches:
            self._paint_part(painter, part)
        # 选中的那颗最后描边 + 写位号，压在所有元件上
        for part in self.visible_parts():
            key = part.ref.upper()
            if key in self.selected or key == self.hovered:
                self._outline_part(painter, part)
        painter.setPen(QColor("#ffe082"))
        font = QFont(painter.font())
        font.setPointSizeF(9.0)
        font.setBold(True)
        painter.setFont(font)
        for part in self.visible_parts():
            if part.ref.upper() not in self.selected:
                continue
            x, y, _depth = self.project(
                part.x, part.y, self.scene.thickness + part.height + 0.6
            )
            painter.drawText(
                QRectF(x - 40, y - 20, 80, 16),
                Qt.AlignmentFlag.AlignCenter,
                part.ref,
            )

    def visible_parts(self) -> list[Part3D]:
        """现在这一面看得见的元件。

        顶面视图只画顶层、底面视图只画底层（跟真板一样：另一面被板子挡住）；
        斜着看时两面都画。选中的位号不受影响 —— 它本来就是「我要找的那颗」。
        """
        if self.camera.is_flat():
            side = "bottom" if self.camera.looking_up else "top"
            return [part for part in self.scene.parts if part.side == side]
        return list(self.scene.parts)

    def _part_depth(self, part: Part3D) -> float:
        return self.project(part.x, part.y, self.scene.thickness + part.height / 2)[2]

    def _paint_part(self, painter: QPainter, part: Part3D) -> None:
        tris = self._triangles(part)
        if not tris:
            return
        color = _part_color(part)
        for _depth, points, shade in tris:
            painter.setBrush(_shade(color, shade))
            painter.drawPolygon(points)

    def _part_base(self, part: Part3D) -> tuple[float, float]:
        """元件往哪个方向长：(起始 z, z 方向)。

        顶层从板顶往上长（+z），底层从板底往下长（−z）。两种元件各在一面，
        从顶面视图只能看到顶层、从底面视图只能看到底层，跟真板一样。
        """
        if part.side == "bottom":
            return (0.0, -1.0)
        return (self.scene.thickness, 1.0)

    def _outline_part(self, painter: QPainter, part: Part3D) -> None:
        tris = self._triangles(part)
        painter.setPen(_PICK)
        painter.setBrush(QColor(255, 204, 51, 60))
        for _depth, points, _shade in tris:
            painter.drawPolygon(points)
        painter.setPen(Qt.PenStyle.NoPen)

    def _triangles(self, part: Part3D):
        """这颗元件的三角（屏幕坐标 + 明暗），按深度排好序（带缓存）。"""
        key = (
            f"{part.ref}|{part.mesh.key if part.mesh is not None else ''}"
            f"|{round(self.camera.yaw, 3)}|{round(self.camera.pitch, 3)}"
            f"|{round(self.camera.zoom, 2)}|{round(self._rect.width(), 1)}"
            f"|{round(self._rect.height(), 1)}"
        )
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        tris = self._build_triangles(part)
        if len(self._cache) > 400:
            self._cache.clear()
        self._cache[key] = tris
        return tris

    def _build_triangles(self, part: Part3D):
        start_z, direction = self._part_base(part)
        angle = math.radians(part.rotation or 0.0)
        cos, sin = math.cos(angle), math.sin(angle)
        out: list[tuple[float, QPolygonF, float]] = []
        if part.mesh is not None and part.mesh.faces:
            verts = part.mesh.vertices
            ox, oy, oz = part.offset
            faces = _decimate(part.mesh)
            for a, b, c in faces:
                va, vb, vc = verts[a], verts[b], verts[c]
                points = []
                depth = 0.0
                for item in (va, vb, vc):
                    lx = item[0] + ox
                    ly = item[1] + oy
                    # 底层元件从板底往下长：模型的 z 反过来
                    px = part.x + lx * cos - ly * sin
                    py = part.y + lx * sin + ly * cos
                    pz = start_z + (item[2] + oz) * direction
                    sx, sy, sd = self.project(px, py, pz)
                    points.append(QPointF(sx, sy))
                    depth += sd
                normal = _normal(va, vb, vc)
                # 背面剔除：背对着镜头的三角不画（省一半时间）。法向的「朝上」
                # 分量要换到镜头那一侧：俯视看的是 +z，仰视看的是 −z。正投影
                # （顶面 / 底面视图）时两种朝向都可能可见，只交给深度排序。
                facing = normal[2] * (-1.0 if self.camera.looking_up else 1.0)
                if not self.camera.is_flat() and facing <= 0.02:
                    continue
                light = _light((normal[0], normal[1], abs(normal[2])))
                out.append((depth / 3, QPolygonF(points), light))
            return sorted(out, key=lambda item: item[0])
        # 没有网格：按封装尺寸画一个方块
        hx, hy = part.footprint[0] / 2, part.footprint[1] / 2
        hz = max(part.height, 0.1)
        low = []
        high = []
        for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
            px = part.x + sx * hx * cos - sy * hy * sin
            py = part.y + sx * hx * sin + sy * hy * cos
            low.append(QPointF(*self.project(px, py, start_z)[:2]))
            high.append(
                QPointF(*self.project(px, py, start_z + hz * direction)[:2])
            )
        corners = [
            low[0], low[1], low[2], low[3],
            high[0], high[1], high[2], high[3],
        ]
        quads = [
            (0, 1, 5, 4, 0.55),
            (1, 2, 6, 5, 0.8),
            (2, 3, 7, 6, 0.55),
            (3, 0, 4, 7, 0.8),
            (4, 5, 6, 7, 1.0),
            (0, 3, 2, 1, 0.3),
        ]
        for a, b, c, d, shade in quads:
            pts = QPolygonF([corners[a], corners[b], corners[c], corners[d]])
            out.append((self._part_depth(part), pts, shade))
        return sorted(out, key=lambda item: item[0])

    # ---------------- 交互 ----------------
    def highlight(self, refs) -> None:
        self.selected = {str(ref).upper() for ref in refs or () if ref}

    def pick(self, x: float, y: float, radius: float = 14.0) -> Part3D | None:
        best: tuple[float, Part3D] | None = None
        for part in self.visible_parts():
            px, py, depth = self.project(
                part.x, part.y, self.scene.thickness + part.height / 2
            )
            reach = max(
                radius,
                max(part.footprint) * self.camera.zoom / 2,
            )
            if math.hypot(px - x, py - y) > reach:
                continue
            if best is None or depth > best[0]:
                best = (depth, part)
        return best[1] if best else None

    def orbit(self, dx: float, dy: float) -> None:
        self.camera.yaw += dx * 0.012
        low = math.radians(8.0)
        high = math.radians(88.0)
        self.camera.pitch = min(high, max(low, self.camera.pitch - dy * 0.008))

    def zoom_by(self, steps: float) -> None:
        self.camera.zoom = min(200.0, max(0.5, self.camera.zoom * (1.15 ** steps)))


def _decimate(mesh, limit: int = MAX_TRIS) -> list[tuple[int, int, int]]:
    """面太多就抽稀：按三角形面积从大到小留 ``limit`` 个（外形基本不变）。"""
    faces = mesh.faces
    if len(faces) <= limit:
        return faces
    verts = mesh.vertices
    scored = []
    for index, (a, b, c) in enumerate(faces):
        area = _area3(verts[a], verts[b], verts[c])
        scored.append((area, index))
    scored.sort(reverse=True)
    keep = sorted(index for _area, index in scored[:limit])
    return [faces[index] for index in keep]


def _area3(a, b, c) -> float:
    ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
    nx = uy * vz - uz * vy
    ny = uz * vx - ux * vz
    nz = ux * vy - uy * vx
    return 0.5 * (nx * nx + ny * ny + nz * nz) ** 0.5


def _normal(a, b, c) -> tuple[float, float, float]:
    ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
    nx = uy * vz - uz * vy
    ny = uz * vx - ux * vz
    nz = ux * vy - uy * vx
    length = (nx * nx + ny * ny + nz * nz) ** 0.5
    if length <= 1e-9:
        return (0.0, 0.0, 1.0)
    return (nx / length, ny / length, nz / length)


def _light(normal: tuple[float, float, float]) -> float:
    """一个简单的顶光：法向越朝上越亮（0..1）。"""
    return max(0.0, min(1.0, 0.35 + 0.65 * normal[2]))


def _shade(color: QColor, light: float) -> QColor:
    factor = 0.55 + 0.45 * light
    return QColor(
        int(color.red() * factor),
        int(color.green() * factor),
        int(color.blue() * factor),
    )


def _part_color(part: Part3D) -> QColor:
    if part.mesh is not None:
        r, g, b = part.mesh.color
        base = QColor(int(r * 255), int(g * 255), int(b * 255))
        if base.lightness() > 240 or base.lightness() < 12:
            base = QColor(*[int(ch * 255) for ch in DEFAULT_COLOR])
        return base
    return QColor(*[int(ch * 255) for ch in DEFAULT_COLOR])


def _mean_depth(view: Model3DView, points) -> float:
    total = 0.0
    for x, y, z in points:
        total += view.project(x, y, z)[2]
    return total / max(len(points), 1)


def _poly(view: Model3DView, points) -> QPolygonF:
    return QPolygonF([QPointF(*view.project(x, y, z)[:2]) for x, y, z in points])
