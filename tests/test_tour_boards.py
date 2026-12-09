"""确认新手引导里新增的两步都能解析到真控件（不是 None 的整页说明）。"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from stockloc import weld as wl  # noqa: E402
from stockloc.store import Store  # noqa: E402
from stockloc.ui import tour  # noqa: E402

_app = QApplication.instance() or QApplication([])


class TourTargetTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "tour.db")
        self.store.add_box("A 盒", 2, 2, "", 1)

    def tearDown(self):
        self.store.conn.close()
        self.tmp.cleanup()

    def test_board_library_steps_point_at_real_widgets(self):
        from stockloc.ui.bom_page import BomPage
        from stockloc.ui.weld_page import WeldPage

        bom = BomPage(self.store)
        weld = WeldPage(self.store)
        try:
            self.assertIsNotNone(tour._w(bom, "library_btn"))
            self.assertIsNotNone(tour._w(bom, "library_btn", "after_btn"))
            # 焊接页的按钮在左右两块面板里，点号要能穿进去
            self.assertIsNotNone(tour._w(weld, "panel.library_btn"))
            self.assertIsNone(tour._w(weld, "panel.nothing_here"))
        finally:
            bom.close()
            weld.close()
            bom.deleteLater()
            weld.deleteLater()
            _app.processEvents()

    def test_buy_steps_point_at_real_widgets(self):
        """待购买页的教程步骤都要能解析到真控件（否则会退化成整页说明）。"""
        from stockloc.buylist import BuyListStore
        from stockloc.ui.buy_page import BuyPage

        buy = BuyPage(self.store, BuyListStore(self.store.path))
        try:
            for name in (
                "lcsc_btn",
                "table",
                "cheapest_btn",
                "pending_btn",
                "export_btn",
            ):
                self.assertIsNotNone(tour._w(buy, name), name)
            self.assertIsNone(tour._w(buy, "nothing_here"))
        finally:
            buy.close()
            buy.deleteLater()
            _app.processEvents()

    def test_home_steps_point_at_real_widgets(self):
        """首页（装配台）的教程步骤：板子库、卡片网格、卡头菜单。"""
        from stockloc.ui.home_page import HomePage

        home = HomePage(self.store)
        try:
            for name in ("library_btn", "steps_host", "boxes_scroll", "refresh_btn"):
                self.assertIsNotNone(tour._w(home, name), name)
            self.assertIsNone(tour._w(home, "nothing_here"))
        finally:
            home.close()
            home.deleteLater()
            _app.processEvents()


class RowDictExtraTest(unittest.TestCase):
    def test_dict_carries_bom_qty(self):
        row = wl.WeldRow(top_refs=["R1"], value="10K", footprint="0603", bom_qty=4)
        item = wl.row_to_dict(row)
        self.assertEqual(item["qty"], 4.0)
        self.assertEqual(item["child"], "10K-0603")
        back = wl.rows_from_dicts([item])[0]
        self.assertEqual(back.usage, 4)

    def test_no_value_no_model_is_kept_by_refs(self):
        row = wl.WeldRow(top_refs=["TP1"], footprint="测试点")
        items = [wl.row_to_dict(row)]
        self.assertEqual(items[0]["child"], "")
        self.assertEqual(wl.rows_from_dicts(items)[0].refs, ["TP1"])


if __name__ == "__main__":
    unittest.main()
