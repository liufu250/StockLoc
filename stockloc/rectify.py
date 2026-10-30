"""照片自动纠正：找到盒子四角，透视拉直，按行列转正，裁到盒子。

识图只读盒子里的格子；盒子外的标签、桌面和别的盒子都会被裁掉。
没有 OpenCV 或找不到盒子时返回 None，调用方继续用原图。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps

# 纠正后长边像素。7×4 盒约 1104×1700，单格 276×243，足够 OCR。
LONG_SIDE = 1700


@dataclass(frozen=True)
class RectifyResult:
    path: Path
    rotated: bool


def _cv2():
    try:
        import cv2
        import numpy as np
    except ImportError:
        return None, None
    return cv2, np


def _find_box(cv2, np, image):
    """在 BGR 图里找最像盒子的凸四边形，返回原图像素坐标的四角。"""
    height, width = image.shape[:2]
    scale = min(1.0, 1200.0 / max(height, width))
    if scale < 1.0:
        small = cv2.resize(
            image,
            (max(1, round(width * scale)), max(1, round(height * scale))),
            interpolation=cv2.INTER_AREA,
        )
    else:
        small = image
    sh, sw = small.shape[:2]
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    gray = cv2.GaussianBlur(gray, (5, 5), 0)

    candidates: list[tuple[float, object]] = []
    kernel = np.ones((5, 5), np.uint8)
    for threshold in range(60, 201, 10):
        _, binary = cv2.threshold(gray, threshold, 255, cv2.THRESH_BINARY)
        binary = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, kernel)
        contours, _ = cv2.findContours(
            binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
        )
        for contour in contours:
            area = cv2.contourArea(contour) / float(sw * sh)
            if not 0.12 <= area <= 0.90:
                continue
            perimeter = cv2.arcLength(contour, True)
            if perimeter <= 0:
                continue
            points = cv2.approxPolyDP(contour, 0.02 * perimeter, True)
            if len(points) != 4 or not cv2.isContourConvex(points):
                continue
            x, y, w, h = cv2.boundingRect(points)
            if w < 10 or h < 10:
                continue
            # 贴着画面边缘的多半是背景/桌面，不是盒子
            if (
                x <= sw * 0.005
                or y <= sh * 0.005
                or x + w >= sw * 0.995
                or y + h >= sh * 0.995
            ):
                continue
            fill = cv2.contourArea(contour) / float(w * h)
            if fill < 0.82:
                continue
            aspect = w / h
            if aspect < 0.25 or aspect > 4.0:
                continue
            candidates.append((area * fill, points.reshape(4, 2).astype(np.float32)))

    if not candidates:
        return None
    _, points = max(candidates, key=lambda item: item[0])
    return points / scale


def _order(points, np):
    """按左上、右上、右下、左下排序。"""
    sums = points.sum(axis=1)
    diffs = np.diff(points, axis=1).ravel()
    tl = points[int(np.argmin(sums))]
    br = points[int(np.argmax(sums))]
    tr = points[int(np.argmin(diffs))]
    bl = points[int(np.argmax(diffs))]
    return tl, tr, br, bl


def _distance(a, b) -> float:
    return float(((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5)


def rectify_photo(
    src: str | Path,
    dst: str | Path,
    rows: int,
    cols: int,
    cell_w: float = 25.0,
    cell_h: float = 22.0,
) -> RectifyResult | None:
    """把盒子拉直、裁出来，并按 rows × cols 的朝向转正。"""
    cv2, np = _cv2()
    if cv2 is None:
        return None
    src = Path(src)
    dst = Path(dst)
    try:
        with Image.open(src) as image:
            image = ImageOps.exif_transpose(image).convert("RGB")
            rgb = np.asarray(image).copy()
    except Exception:
        return None

    bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    detected = _find_box(cv2, np, bgr)
    if detected is None:
        return None
    tl, tr, br, bl = _order(detected, np)

    # 稍微外扩一点，避免最外圈格子的边和标签被裁掉
    center = (tl + tr + br + bl) / 4
    tl = tl + (tl - center) * 0.02
    tr = tr + (tr - center) * 0.02
    br = br + (br - center) * 0.02
    bl = bl + (bl - center) * 0.02

    box_width = (_distance(tl, tr) + _distance(bl, br)) / 2
    box_height = (_distance(tl, bl) + _distance(tr, br)) / 2
    box_landscape = box_width >= box_height

    target_w = max(1.0, cols * max(0.1, cell_w))
    target_h = max(1.0, rows * max(0.1, cell_h))
    target_landscape = target_w >= target_h

    rotated = False
    if rows != cols and box_landscape != target_landscape:
        # 盒子在照片里横放，但格子是竖的：顺时针转 90°
        src_points = np.array([bl, tl, tr, br], dtype=np.float32)
        rotated = True
    else:
        src_points = np.array([tl, tr, br, bl], dtype=np.float32)

    long_mm = max(target_w, target_h)
    out_w = max(1, round(LONG_SIDE * target_w / long_mm))
    out_h = max(1, round(LONG_SIDE * target_h / long_mm))
    dst_points = np.array(
        [[0, 0], [out_w - 1, 0], [out_w - 1, out_h - 1], [0, out_h - 1]],
        dtype=np.float32,
    )
    matrix = cv2.getPerspectiveTransform(src_points, dst_points)
    warped = cv2.warpPerspective(
        bgr,
        matrix,
        (out_w, out_h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_REPLICATE,
    )

    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        Image.fromarray(cv2.cvtColor(warped, cv2.COLOR_BGR2RGB)).save(
            dst, format="JPEG", quality=95, subsampling=0
        )
    except Exception:
        return None
    return RectifyResult(dst, rotated)
