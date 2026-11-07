try:  # 无头 + 禁弹窗（tests/support.py）：discover 与 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import unittest

from PySide6.QtGui import QImage

from stockloc.ui.label import (
    DEFAULT_HALFTONE,
    halftone_image,
    halftone_key,
)


def gray_image(width: int, height: int, value: int = 128) -> QImage:
    return gray_values([value] * (width * height), width, height)


def gray_values(values: list[int], width: int, height: int) -> QImage:
    data = bytes(values)
    return QImage(data, width, height, width, QImage.Format_Grayscale8).copy()


def pixels(image: QImage) -> list[int]:
    stride = image.bytesPerLine()
    data = bytes(image.constBits())
    return [
        data[y * stride + x]
        for y in range(image.height())
        for x in range(image.width())
    ]


def black_ratio(image: QImage) -> float:
    values = pixels(image)
    return sum(1 for value in values if value < 128) / len(values)


class HalftoneTest(unittest.TestCase):
    def test_key_falls_back_to_auto(self):
        self.assertEqual(halftone_key(None), DEFAULT_HALFTONE)
        self.assertEqual(halftone_key("nonsense"), DEFAULT_HALFTONE)
        for key in ("auto", "threshold", "floyd", "bayer"):
            self.assertEqual(halftone_key(key), key)

    def test_auto_keeps_gray(self):
        image = gray_image(8, 8, 97)
        result = halftone_image(image, "auto")
        self.assertEqual(pixels(result), [97] * 64)

    def test_threshold_is_crisp(self):
        dark = halftone_image(gray_image(8, 8, 127), "threshold")
        light = halftone_image(gray_image(8, 8, 128), "threshold")
        self.assertEqual(set(pixels(dark)), {0})
        self.assertEqual(set(pixels(light)), {255})

    def test_error_diffusion_spreads_gray(self):
        result = halftone_image(gray_image(16, 16, 127), "floyd")
        values = set(pixels(result))
        self.assertEqual(values, {0, 255})
        self.assertGreater(black_ratio(result), 0.3)
        self.assertLess(black_ratio(result), 0.7)

    def test_ordered_dither_spreads_gray(self):
        result = halftone_image(gray_image(16, 16, 127), "bayer")
        values = set(pixels(result))
        self.assertEqual(values, {0, 255})
        self.assertGreater(black_ratio(result), 0.3)
        self.assertLess(black_ratio(result), 0.7)

    def test_algorithms_differ_on_gradient(self):
        image = gray_values([x * 4 for _ in range(8) for x in range(64)], 64, 8)
        threshold = pixels(halftone_image(image, "threshold"))
        floyd = pixels(halftone_image(image, "floyd"))
        bayer = pixels(halftone_image(image, "bayer"))
        self.assertEqual(set(threshold), {0, 255})
        self.assertNotEqual(threshold, floyd)
        self.assertNotEqual(threshold, bayer)
        self.assertNotEqual(floyd, bayer)


if __name__ == "__main__":
    unittest.main()
