"""TSPL 标签位图（旧协议/测试用）；蓝牙打印实际走 printer_hanma。"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QRectF
from PySide6.QtGui import QImage, QPainter, qGray

from ..store import Slot
from .label import draw_label


@dataclass
class TsplJob:
    payload: bytes
    width_bytes: int
    height: int
    dpi: int


def render_mono(
    slot: Slot,
    width_mm: float,
    height_mm: float,
    dpi: int,
    invert: bool = False,
    offset_x_mm: float = 0.0,
    offset_y_mm: float = 0.0,
    supersample: int = 2,
) -> tuple[bytes, int, int]:
    """按打印机 dpi 渲染 1bit 位图。TSPL 里 0=黑、1=白。"""
    width = max(8, int(round(width_mm / 25.4 * dpi)))
    height = max(8, int(round(height_mm / 25.4 * dpi)))
    width_bytes = (width + 7) // 8
    scale = max(1, int(supersample))

    image = QImage(width * scale, height * scale, QImage.Format_Grayscale8)
    # 让 QFont 按目标 dpi 计算字号，和 QPrinter 实际打印一致。
    dpm = int(round(dpi / 0.0254))
    image.setDotsPerMeterX(dpm)
    image.setDotsPerMeterY(dpm)
    image.fill(255)
    painter = QPainter(image)
    painter.scale(scale, scale)
    painter.translate(offset_x_mm / 25.4 * dpi, offset_y_mm / 25.4 * dpi)
    draw_label(painter, QRectF(0, 0, width, height), slot)
    painter.end()

    rows = bytearray()
    area = scale * scale
    for y in range(height):
        row = bytearray(b"\xff" * width_bytes)
        for x in range(width):
            total = 0
            for dy in range(scale):
                for dx in range(scale):
                    total += qGray(image.pixel(x * scale + dx, y * scale + dy))
            if total / area < 128:
                row[x // 8] &= ~(1 << (7 - x % 8)) & 0xFF
        if invert:
            row = bytearray((~b) & 0xFF for b in row)
        rows.extend(row)
    return bytes(rows), width_bytes, height


def tspl_payload(
    width_mm: float,
    height_mm: float,
    dpi: int,
    gap_mm: float,
    copies: int,
    raster: bytes,
    width_bytes: int,
    height: int,
) -> bytes:
    gap = f"{gap_mm:g} mm,0 mm" if gap_mm > 0 else "0 mm,0 mm"
    head = (
        f"SIZE {width_mm:g} mm,{height_mm:g} mm\r\n"
        f"GAP {gap}\r\n"
        "DIRECTION 1\r\n"
        "REFERENCE 0,0\r\n"
        "SPEED 3\r\n"
        "DENSITY 10\r\n"
        "CLS\r\n"
        f"BITMAP 0,0,{width_bytes},{height},0,"
    ).encode("ascii")
    tail = f"\r\nPRINT {max(1, int(copies))},1\r\n".encode("ascii")
    return head + raster + tail


def build_job(
    slot: Slot,
    width_mm: float,
    height_mm: float,
    dpi: int = 203,
    gap_mm: float = 2.0,
    copies: int = 1,
    invert: bool = False,
    offset_x_mm: float = 0.0,
    offset_y_mm: float = 0.0,
) -> TsplJob:
    raster, width_bytes, height = render_mono(
        slot,
        width_mm,
        height_mm,
        dpi,
        invert,
        offset_x_mm=offset_x_mm,
        offset_y_mm=offset_y_mm,
    )
    payload = tspl_payload(width_mm, height_mm, dpi, gap_mm, copies, raster, width_bytes, height)
    return TsplJob(payload=payload, width_bytes=width_bytes, height=height, dpi=dpi)
