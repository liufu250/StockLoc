try:  # 无头 + 禁弹窗（tests/support.py）：discover 与 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageDraw

from stockloc.rectify import rectify_photo

try:
    import cv2  # noqa: F401

    HAVE_CV2 = True
except ImportError:
    HAVE_CV2 = False


@unittest.skipUnless(HAVE_CV2, "需要 opencv-python-headless")
class RectifyTest(unittest.TestCase):
    @staticmethod
    def _draw_box(path: Path, quad, fill=(205, 208, 212)) -> None:
        image = Image.new("RGB", (900, 640), (35, 38, 42))
        ImageDraw.Draw(image).polygon(quad, fill=fill)
        image.save(path)

    def test_landscape_box_is_turned_to_portrait(self):
        with TemporaryDirectory() as tmp:
            src = Path(tmp) / "box.jpg"
            dst = Path(tmp) / "box_fix.jpg"
            # 7 列 × 4 行的盒子横放在照片里；盒子配置是 7 行 × 4 列
            self._draw_box(src, [(90, 120), (810, 100), (820, 500), (80, 520)])
            result = rectify_photo(src, dst, rows=7, cols=4, cell_w=25, cell_h=22)
            self.assertIsNotNone(result)
            self.assertTrue(result.rotated)
            with Image.open(result.path) as image:
                self.assertGreater(image.height, image.width)

    def test_portrait_box_is_not_rotated(self):
        with TemporaryDirectory() as tmp:
            src = Path(tmp) / "box.jpg"
            dst = Path(tmp) / "box_fix.jpg"
            self._draw_box(src, [(260, 60), (640, 70), (630, 580), (270, 590)])
            result = rectify_photo(src, dst, rows=7, cols=4, cell_w=25, cell_h=22)
            self.assertIsNotNone(result)
            self.assertFalse(result.rotated)
            with Image.open(result.path) as image:
                self.assertGreater(image.height, image.width)

    def test_without_box_returns_none(self):
        with TemporaryDirectory() as tmp:
            src = Path(tmp) / "plain.jpg"
            Image.new("RGB", (400, 300), (20, 20, 20)).save(src)
            self.assertIsNone(rectify_photo(src, Path(tmp) / "out.jpg", 7, 4))


if __name__ == "__main__":
    unittest.main()
