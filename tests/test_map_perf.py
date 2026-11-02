"""库位图性能相关：静态层缓存失效、可见区裁剪、悬停局部刷新、缩略图 LRU。"""

try:  # 无头 + 禁弹窗
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import tempfile
import unittest
from pathlib import Path

from PySide6.QtCore import QPointF, QRect
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from stockloc import box_thumb
from stockloc.box_thumb import thumb_png
from stockloc.store import Store
from stockloc.ui.slotgrid import SlotGrid

_app = QApplication.instance() or QApplication([])


def _render(widget: SlotGrid, width: int, height: int) -> QImage:
    image = QImage(width, height, QImage.Format_ARGB32_Premultiplied)
    image.fill(0)
    widget.render(image)
    return image


class SlotGridCacheTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "stock.db")
        self.box_id = self.store.add_box("缓存盒", 3, 3)
        self.store.set_slot(self.box_id, 0, 0, "R-OLD-LONG-PART-NUMBER", 10)
        self.grid = SlotGrid()
        self.grid.resize(480, 360)

    def tearDown(self):
        self.grid.deleteLater()
        self.store.conn.close()
        self.tmp.cleanup()

    def _load(self):
        box = self.store.box(self.box_id)
        self.grid.set_box(box, self.store.slots(self.box_id))

    def test_static_layer_reused_until_data_changes(self):
        self._load()
        first = _render(self.grid, 480, 360)
        static = self.grid._static
        self.assertIsNotNone(static)

        second = _render(self.grid, 480, 360)
        self.assertIs(self.grid._static, static)
        self.assertEqual(first.constBits().tobytes(), second.constBits().tobytes())

        self.store.clear_slot(self.box_id, 0, 0)
        self._load()
        changed = _render(self.grid, 480, 360)
        self.assertIsNot(self.grid._static, static)
        self.assertNotEqual(first.constBits().tobytes(), changed.constBits().tobytes())

    def test_hover_reuses_static_layer(self):
        self._load()
        _render(self.grid, 480, 360)
        static = self.grid._static
        self.grid._hover = (1, 1)
        _render(self.grid, 480, 360)
        self.assertIs(self.grid._static, static)

    def test_hover_only_updates_affected_cells(self):
        self._load()
        _render(self.grid, 480, 360)
        calls = []
        self.grid.update = lambda *args: calls.append(args)  # 只观察，不真重绘
        self.grid._hover = (1, 1)
        self.grid._update_cells((0, 0), (1, 1))
        self.assertEqual(len(calls), 1)
        dirty = calls[0][0]
        self.assertIsInstance(dirty, QRect)
        self.assertLess(dirty.width(), self.grid.width())

    def test_visible_culling_when_zoomed(self):
        self.grid.resize(800, 600)
        self._load()
        _render(self.grid, 800, 600)
        total = len(self.grid._layout["draw"])
        self.assertEqual(total, 9)

        self.grid._zoom = 4.0
        self.grid._pan = QPointF()
        _render(self.grid, 800, 600)
        drawn = len(self.grid._layout["draw"])
        self.assertLess(drawn, total)

    def test_quad_hit_test_uses_cached_homography(self):
        quad = ((0.08, 0.10), (0.92, 0.06), (0.95, 0.90), (0.05, 0.86))
        self.store.set_box_quad(self.box_id, quad)
        self._load()
        _render(self.grid, 480, 360)
        center = self.grid.cell_polygon(1, 2).boundingRect().center()
        self.assertEqual(self.grid.cell_at(center), (1, 2))


class BoxThumbLruTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "stock.db")
        self.box_id = self.store.add_box("缩略图盒", 1, 1)
        box_thumb._CACHE.clear()

    def tearDown(self):
        box_thumb._CACHE.clear()
        self.store.conn.close()
        self.tmp.cleanup()

    def test_hit_moves_to_end_and_evicts_oldest(self):
        data = thumb_png(self.store, self.box_id, (), max_width=100, max_height=60)
        thumb_png(self.store, self.box_id, (), max_width=120, max_height=60)
        # 再次命中 100，使 120 成为最久未用
        self.assertIs(
            thumb_png(self.store, self.box_id, (), max_width=100, max_height=60), data
        )
        for width in range(200, 200 + box_thumb._CACHE_MAX - 1):
            thumb_png(self.store, self.box_id, (), max_width=width, max_height=60)
        self.assertLessEqual(len(box_thumb._CACHE), box_thumb._CACHE_MAX)
        widths = [key[7] for key in box_thumb._CACHE]
        self.assertIn(100, widths)
        self.assertNotIn(120, widths)


if __name__ == "__main__":
    unittest.main()
