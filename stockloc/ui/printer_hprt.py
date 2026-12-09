"""TSPL 标签位图（旧协议/测试用）；蓝牙打印实际走 printer_hanma。"""

from __future__ import annotations

from dataclasses import dataclass

from ..store import Slot
from .label import PRINT_SUPERSAMPLE, halftone_image, render_label_gray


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
    supersample: int = PRINT_SUPERSAMPLE,
    halftone: str = "auto",
    template: str = "pn_spec",
    show_sequence: bool = False,
) -> tuple[bytes, int, int]:
    """按打印机 dpi 渲染 1bit 位图。TSPL 里 0=黑、1=白。"""
    width = max(8, int(round(width_mm / 25.4 * dpi)))
    height = max(8, int(round(height_mm / 25.4 * dpi)))
    width_bytes = (width + 7) // 8

    image = halftone_image(
        render_label_gray(
            slot,
            width,
            height,
            dpi,
            supersample=supersample,
            offset_x_mm=offset_x_mm,
            offset_y_mm=offset_y_mm,
            template=template,
            show_sequence=show_sequence,
        ),
        halftone,
    )
    pixels = bytes(image.constBits())
    stride = image.bytesPerLine()

    rows = bytearray()
    for y in range(height):
        row = bytearray(b"\xff" * width_bytes)
        base = y * stride
        for x in range(width):
            if pixels[base + x] < 128:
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
    halftone: str = "auto",
    template: str = "pn_spec",
    show_sequence: bool = False,
) -> TsplJob:
    raster, width_bytes, height = render_mono(
        slot,
        width_mm,
        height_mm,
        dpi,
        invert,
        offset_x_mm=offset_x_mm,
        offset_y_mm=offset_y_mm,
        halftone=halftone,
        template=template,
        show_sequence=show_sequence,
    )
    payload = tspl_payload(width_mm, height_mm, dpi, gap_mm, copies, raster, width_bytes, height)
    return TsplJob(payload=payload, width_bytes=width_bytes, height=height, dpi=dpi)
