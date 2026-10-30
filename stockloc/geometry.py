"""四边形网格的透视几何：四角 -> 单元格 -> 透视裁图。

坐标统一用归一化的「照片坐标」(0..1)。照片可能旋转、斜拍，所以不用
轴对齐矩形，而用四个角点描述格子区域。
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image

Point = tuple[float, float]
Quad = tuple[Point, Point, Point, Point]


def quad_from_rect(rect: tuple[float, float, float, float]) -> Quad:
    x0, y0, x1, y1 = rect
    return ((x0, y0), (x1, y0), (x1, y1), (x0, y1))


def normalize_quad(points) -> Quad | None:
    try:
        pts = [(float(x), float(y)) for x, y in points]
    except (TypeError, ValueError):
        return None
    if len(pts) != 4:
        return None
    if any(x < -0.2 or x > 1.2 or y < -0.2 or y > 1.2 for x, y in pts):
        return None
    pts = [(min(1.0, max(0.0, x)), min(1.0, max(0.0, y))) for x, y in pts]
    # 去掉退化和自交
    area = polygon_area(pts)
    if area < 0.01:
        return None
    if not _is_convex(pts):
        return None
    return (pts[0], pts[1], pts[2], pts[3])


def polygon_area(points) -> float:
    total = 0.0
    for i, (x1, y1) in enumerate(points):
        x2, y2 = points[(i + 1) % len(points)]
        total += x1 * y2 - x2 * y1
    return abs(total) / 2


def _is_convex(points) -> bool:
    sign = 0
    for i in range(4):
        ax, ay = points[i]
        bx, by = points[(i + 1) % 4]
        cx, cy = points[(i + 2) % 4]
        cross = (bx - ax) * (cy - by) - (by - ay) * (cx - bx)
        if abs(cross) < 1e-9:
            continue
        current = 1 if cross > 0 else -1
        if sign and current != sign:
            return False
        sign = current
    return bool(sign)


def homography(src, dst) -> tuple[float, ...]:
    """求 3x3 单应矩阵，返回 8 个系数（最后一个固定为 1）。"""
    rows: list[list[float]] = []
    rhs: list[float] = []
    for (x, y), (u, v) in zip(src, dst):
        rows.append([x, y, 1, 0, 0, 0, -u * x, -u * y])
        rhs.append(u)
        rows.append([0, 0, 0, x, y, 1, -v * x, -v * y])
        rhs.append(v)
    n = 8
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(rows[r][col]))
        if abs(rows[pivot][col]) < 1e-12:
            raise ValueError("四点共线，无法生成透视网格")
        if pivot != col:
            rows[col], rows[pivot] = rows[pivot], rows[col]
            rhs[col], rhs[pivot] = rhs[pivot], rhs[col]
        div = rows[col][col]
        rows[col] = [v / div for v in rows[col]]
        rhs[col] /= div
        for r in range(n):
            if r == col:
                continue
            factor = rows[r][col]
            if abs(factor) < 1e-15:
                continue
            rows[r] = [a - factor * b for a, b in zip(rows[r], rows[col])]
            rhs[r] -= factor * rhs[col]
    return tuple(rhs)


def project(matrix: tuple[float, ...], x: float, y: float) -> Point:
    a, b, c, d, e, f, g, h = matrix
    z = g * x + h * y + 1
    if abs(z) < 1e-12:
        return (0.0, 0.0)
    return ((a * x + b * y + c) / z, (d * x + e * y + f) / z)


_UNIT = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))


def unit_to_quad(quad: Quad) -> tuple[float, ...]:
    return homography(_UNIT, quad)


def cell_quad(quad: Quad, row: int, col: int, rows: int, cols: int) -> Quad:
    # 直接对标准单位格子做单应，避免先映射再近似
    u0, v0 = col / cols, row / rows
    u1, v1 = (col + 1) / cols, (row + 1) / rows
    src = ((u0, v0), (u1, v0), (u1, v1), (u0, v1))
    h = homography(_UNIT, quad)
    return tuple(project(h, x, y) for x, y in src)  # type: ignore[return-value]


def quad_bbox(quad: Quad) -> tuple[float, float, float, float]:
    xs = [p[0] for p in quad]
    ys = [p[1] for p in quad]
    return (min(xs), min(ys), max(xs), max(ys))


def point_in_quad(point: Point, quad: Quad) -> bool:
    x, y = point
    inside = False
    j = 3
    for i in range(4):
        xi, yi = quad[i]
        xj, yj = quad[j]
        if (yi > y) != (yj > y):
            cross = (xj - xi) * (y - yi) / (yj - yi) + xi
            if x < cross:
                inside = not inside
        j = i
    return inside


def crop_cell(
    image: Image.Image,
    quad: Quad,
    row: int,
    col: int,
    rows: int,
    cols: int,
    size: int = 420,
    inset: float = 0.015,
) -> Image.Image:
    """按透视裁一格；返回正方形，方便 OCR/模型读取。"""
    src = cell_quad(quad, row, col, rows, cols)
    # 略微内缩，避免把邻格边框带进来
    cx = sum(p[0] for p in src) / 4
    cy = sum(p[1] for p in src) / 4
    src = tuple(
        (cx + (x - cx) * (1 - inset), cy + (y - cy) * (1 - inset))
        for x, y in src
    )
    width, height = image.size
    dst = [(x * width, y * height) for x, y in src]
    out = ((0.0, 0.0), (float(size), 0.0), (float(size), float(size)), (0.0, float(size)))
    matrix = homography(out, dst)  # 输出正方形像素 -> 输入照片像素
    return image.transform(
        (size, size),
        Image.PERSPECTIVE,
        matrix,
        resample=Image.Resampling.BICUBIC,
    )


def crop_cells(
    image_path: str | Path,
    quad: Quad,
    rows: int,
    cols: int,
    outdir: str | Path,
    size: int = 420,
) -> list[list[Path]]:
    """把整张照片按透视网格裁成 rows x cols 个正方形文件。"""
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    image = Image.open(image_path).convert("RGB")
    paths: list[list[Path]] = []
    for row in range(rows):
        line: list[Path] = []
        for col in range(cols):
            crop = crop_cell(image, quad, row, col, rows, cols, size=size)
            path = out / f"cell_{row + 1}_{col + 1}.png"
            crop.save(path)
            line.append(path)
        paths.append(line)
    return paths
