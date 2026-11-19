"""板图入库前的整形：裁掉 3D 画布四周的底色，再缩到缩略图够用的宽度。

焊接辅助页的 3D 视图是一整块 canvas，板子只占中间一条，四周全是底色；
直接存整张又大又空，所以入库前按「非底色」外接框裁一刀，再降到
``MAX_WIDTH`` 宽存成 PNG。只有焊接辅助开的板子有这张图：纯 BOM 分析
导入的档案没有 3D 画布，库里就一直是空的。
"""

from __future__ import annotations

import base64

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QRect, Qt
from PySide6.QtGui import QImage, qBlue, qGreen, qRed

MAX_WIDTH = 640
TOLERANCE = 26
MIN_EDGE = 24
PROBE_WIDTH = 160


def from_data_url(url: str) -> bytes:
    """``data:image/png;base64,...`` → 原始字节；不是这种 URL 就返回空。"""
    if not isinstance(url, str) or not url.startswith("data:image"):
        return b""
    _, _, payload = url.partition(",")
    if not payload:
        return b""
    try:
        return base64.b64decode(payload, validate=False)
    except (TypeError, ValueError):
        return b""


def normalize(data: bytes, max_width: int = MAX_WIDTH) -> bytes:
    """原始 PNG → 裁好、缩好的 PNG；认不出来（空白/坏图）返回 ``b""``。"""
    image = QImage()
    if not data or not image.loadFromData(data):
        return b""
    image = image.convertToFormat(QImage.Format.Format_RGB32)
    cropped = trim(image)
    if cropped.isNull():
        return b""
    if cropped.width() > max_width > 0:
        cropped = cropped.scaledToWidth(max_width, Qt.TransformationMode.SmoothTransformation)
    if cropped.width() < MIN_EDGE or cropped.height() < MIN_EDGE:
        return b""
    return _png(cropped)


def trim(image: QImage) -> QImage:
    """按非底色区域裁掉四周空白；找不出板子（整张一个色）返回空图。"""
    if image.isNull():
        return QImage()
    width, height = image.width(), image.height()
    if width < MIN_EDGE or height < MIN_EDGE:
        return QImage()
    probe = image
    if width > PROBE_WIDTH:
        probe = image.scaledToWidth(
            PROBE_WIDTH, Qt.TransformationMode.FastTransformation
        )
    box = _content_box(probe)
    if box is None:
        return QImage()
    scale = width / max(probe.width(), 1)
    left = max(int(box.left() * scale) - 4, 0)
    top = max(int(box.top() * scale) - 4, 0)
    right = min(int((box.right() + 1) * scale) + 4, width)
    bottom = min(int((box.bottom() + 1) * scale) + 4, height)
    return image.copy(QRect(left, top, max(right - left, 1), max(bottom - top, 1)))


def _content_box(probe: QImage) -> QRect | None:
    box = _raw_box(probe)
    if box is None:
        return None
    if box.width() < 4 or box.height() < 4:
        return None
    # 一眼看不出来的「几乎全空」：内容只占零点几个百分点，多半是还没渲染出来
    if box.width() * box.height() < probe.width() * probe.height() * 0.01:
        return None
    return box


def stale(data: bytes) -> bool:
    """这一帧「有画面但板子小得反常」吗？

    立创的 3D 相机是按视口尺寸算的：页面被藏在后台时初始化，相机会按一个
    很小的视口摆位，露脸后画布长大了，板子却还缩在中间一小块。这种帧
    ``normalize`` 会判成废帧丢掉，但它跟「纯空白（3D 还没画）」不一样——
    空白帧等一等就好，这种帧得让它自己重新「适应全部」才救得回来。
    """
    image = QImage()
    if not data or not image.loadFromData(data):
        return False
    image = image.convertToFormat(QImage.Format.Format_RGB32)
    width = image.width()
    if width > PROBE_WIDTH:
        image = image.scaledToWidth(PROBE_WIDTH, Qt.TransformationMode.FastTransformation)
    box = _raw_box(image)
    if box is None or box.width() < 4 or box.height() < 4:
        return False
    return box.width() * box.height() < image.width() * image.height() * 0.01


def _raw_box(probe: QImage) -> QRect | None:
    """非底色外接框（不做「太小就是没画完」的判断）。"""
    width, height = probe.width(), probe.height()
    back = (qRed(probe.pixel(0, 0)), qGreen(probe.pixel(0, 0)), qBlue(probe.pixel(0, 0)))

    rows: list[int] = []
    cols: list[int] = []
    for y in range(height):
        for x in range(width):
            if _differs(probe.pixel(x, y), back):
                rows.append(y)
                cols.append(x)
    if not rows:
        return None
    return QRect(min(cols), min(rows), max(cols) - min(cols) + 1, max(rows) - min(rows) + 1)


def _differs(pixel: int, back: tuple[int, int, int]) -> bool:
    return (
        abs(qRed(pixel) - back[0]) > TOLERANCE
        or abs(qGreen(pixel) - back[1]) > TOLERANCE
        or abs(qBlue(pixel) - back[2]) > TOLERANCE
    )


def _png(image: QImage) -> bytes:
    buffer = QByteArray()
    sink = QBuffer(buffer)
    sink.open(QIODevice.OpenModeFlag.WriteOnly)
    ok = image.save(sink, "PNG")
    sink.close()
    return bytes(buffer) if ok else b""
