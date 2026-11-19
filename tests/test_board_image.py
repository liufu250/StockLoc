"""板图：立创 3D 画布抓下来的 PNG 先裁掉空白边、再缩到卡片宽度再存。"""

from __future__ import annotations

import base64
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QBuffer, QByteArray, QIODevice  # noqa: E402
from PySide6.QtGui import QColor, QImage, QPainter  # noqa: E402

from stockloc.ui import board_image as bi  # noqa: E402

GREEN = QColor("#1a7f37")


def make_image(
    width: int = 800,
    height: int = 600,
    margin: int = 100,
    colour: QColor = GREEN,
) -> QImage:
    """模拟 3D 截图：大片背景 + 中间一块板。"""
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(QColor("#ffffff"))
    painter = QPainter(image)
    painter.fillRect(margin, margin, width - 2 * margin, height - 2 * margin, colour)
    painter.end()
    return image


def to_png(image: QImage) -> bytes:
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buf, "PNG")
    buf.close()
    return bytes(data)


def to_data_url(image: QImage) -> str:
    return "data:image/png;base64," + base64.b64encode(to_png(image)).decode("ascii")


def load(data: bytes) -> QImage:
    image = QImage()
    assert image.loadFromData(data), "结果不是一张能读的 PNG"
    return image


class DataUrlTest(unittest.TestCase):
    def test_decodes_base64_png(self):
        raw = to_png(make_image(200, 150, 20))
        self.assertEqual(bi.from_data_url(to_data_url(make_image(200, 150, 20))), raw)

    def test_rejects_other_payloads(self):
        self.assertEqual(bi.from_data_url(""), b"")
        self.assertEqual(bi.from_data_url("data:image/png;base64,@@@"), b"")
        self.assertEqual(bi.from_data_url("http://example.com/a.png"), b"")
        self.assertEqual(bi.from_data_url("data:image/png,"), b"")


class NormalizeTest(unittest.TestCase):
    def test_trims_background_and_keeps_aspect(self):
        out = bi.normalize(to_png(make_image(800, 600, 100)))
        self.assertTrue(out.startswith(b"\x89PNG"))
        image = load(out)
        # 板子是 600×400：裁掉白边后不再缩，比例保持 3:2
        self.assertLessEqual(image.width(), bi.MAX_WIDTH)
        self.assertGreater(image.width(), 560)
        self.assertAlmostEqual(image.height() / image.width(), 400 / 600, delta=0.04)

    def test_wide_picture_is_scaled_to_the_card_width(self):
        image = load(bi.normalize(to_png(make_image(1600, 1200, 100))))
        self.assertEqual(image.width(), bi.MAX_WIDTH)
        # 板子 1400×1000，缩到 640 宽后仍旧是同一个比例
        self.assertAlmostEqual(image.height() / image.width(), 1000 / 1400, delta=0.03)

    def test_blank_frame_gives_nothing(self):
        # 3D 还没画出来时是真空白（或者一片纯色），这种不存
        self.assertEqual(bi.normalize(to_png(make_image(800, 600, 400))), b"")
        self.assertEqual(bi.normalize(b""), b"")

    def test_small_picture_is_not_upscaled(self):
        out = bi.normalize(to_png(make_image(320, 240, 20)))
        image = load(out)
        self.assertLessEqual(image.width(), 300)
        self.assertLess(image.height(), 240)

    def test_a_few_stray_pixels_are_not_a_board(self):
        # 画布刚起来时只有几个亮点，占不到 1%，当成没画好
        image = QImage(800, 600, QImage.Format.Format_RGB32)
        image.fill(QColor("#ffffff"))
        painter = QPainter(image)
        painter.fillRect(400, 300, 5, 5, GREEN)
        painter.end()
        self.assertEqual(bi.normalize(to_png(image)), b"")

    def test_trim_uses_the_corner_colour(self):
        board = bi.trim(make_image(400, 300, 50))
        # 原图 400×300，板子 300×200；裁出来只比板子大一圈（各留 4px 边）
        self.assertLess(board.width(), 400)
        self.assertGreaterEqual(board.width(), 300)
        self.assertAlmostEqual(board.width() / board.height(), 300 / 200, delta=0.08)
        self.assertEqual(QColor(board.pixel(board.width() // 2, board.height() // 2)), GREEN)


class StaleFrameTest(unittest.TestCase):
    """「有画面但板子小得反常」的帧要认出来，好让页面重新适应画布。"""

    def test_normal_frame_is_not_stale(self):
        self.assertFalse(bi.stale(to_png(make_image(800, 600, 100))))

    def test_mini_board_on_big_canvas_is_stale(self):
        # 页面藏在后台初始化时就是这副样子：1032×935 的画布上板子只有 60×54
        image = QImage(1032, 935, QImage.Format.Format_RGB32)
        image.fill(QColor("#ffffff"))
        painter = QPainter(image)
        painter.fillRect(486, 440, 60, 54, GREEN)
        painter.end()
        self.assertEqual(bi.normalize(to_png(image)), b"")
        self.assertTrue(bi.stale(to_png(image)))

    def test_blank_frame_is_not_stale(self):
        # 真空白说明 3D 还没画，等一拍就好，不该去动相机
        image = QImage(1032, 935, QImage.Format.Format_RGB32)
        image.fill(QColor("#ffffff"))
        self.assertFalse(bi.stale(to_png(image)))
        self.assertFalse(bi.stale(b""))
        self.assertFalse(bi.stale(b"not a png"))


if __name__ == "__main__":
    unittest.main()
