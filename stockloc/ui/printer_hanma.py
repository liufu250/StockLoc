"""汉印 HM-T260L 蓝牙位图协议（ESC/POS GS v 0 + LZO）。

USB 驱动实测抓包：
- 每 10 行一条变体 GS v 0：
  1D 76 30 30 + 每行字节数(2, LE) + 行数(2, LE) + LZO 长度(4, LE) + LZO 数据
- 位图 1=黑、0=白（和 TSPL 相反）
- 整包前 260 个 0，然后 1D 73 65 74 70 01（GS setp 01），末尾 12 0C
"""

from __future__ import annotations

from dataclasses import dataclass

import lzokay

from ..store import Slot
from .printer_hprt import render_mono

BAND_ROWS = 10
PREFIX = b"\x00" * 260 + b"\x1dsetp\x01"
FOOTER = b"\x12\x0c"


@dataclass
class HanmaJob:
    payload: bytes
    width_bytes: int
    height: int
    dpi: int


def build_payload(
    raster: bytes,
    width_bytes: int,
    height: int,
    copies: int = 1,
) -> bytes:
    rows = [
        raster[index * width_bytes : (index + 1) * width_bytes]
        for index in range(height)
    ]
    # 驱动只发送到最后一个非空行，底部空白不占打印长度。
    while rows and not any(rows[-1]):
        rows.pop()

    body = bytearray()
    for start in range(0, len(rows), BAND_ROWS):
        band_rows = rows[start : start + BAND_ROWS]
        band = b"".join(band_rows)
        compressed = lzokay.compress(band)
        body += b"\x1d\x76\x30\x30"
        body += width_bytes.to_bytes(2, "little")
        body += len(band_rows).to_bytes(2, "little")
        body += len(compressed).to_bytes(4, "little")
        body += compressed

    payload = PREFIX + bytes(body) + (FOOTER if body else b"")
    if copies > 1:
        payload *= max(1, int(copies))
    return payload


def build_job(
    slot: Slot,
    width_mm: float,
    height_mm: float,
    dpi: int = 203,
    copies: int = 1,
    invert: bool = False,
    offset_x_mm: float = 0.0,
    offset_y_mm: float = 0.0,
    halftone: str = "auto",
    template: str = "pn_spec",
    show_sequence: bool = False,
) -> HanmaJob:
    # 汉印协议 1=黑、0=白；render_mono 默认是 TSPL 的 0=黑、1=白。
    raster, width_bytes, height = render_mono(
        slot,
        width_mm,
        height_mm,
        dpi,
        invert=not invert,
        offset_x_mm=offset_x_mm,
        offset_y_mm=offset_y_mm,
        halftone=halftone,
        template=template,
        show_sequence=show_sequence,
    )
    payload = build_payload(raster, width_bytes, height, copies)
    return HanmaJob(payload=payload, width_bytes=width_bytes, height=height, dpi=dpi)
