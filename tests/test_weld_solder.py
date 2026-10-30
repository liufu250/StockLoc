import tempfile
import unittest
from pathlib import Path

from PySide6.QtWidgets import QApplication

from stockloc.store import Store
from stockloc.ui.weld_page import WeldPage
from stockloc.weld import rows_from_scraped

_app = QApplication.instance() or QApplication([])


def scraped_row(value: str, footprint: str, need: str = "使用:3") -> dict:
    return {
        "headers": [
            "已焊接",
            "顶层位号",
            "底层位号",
            "参数",
            "器件型号",
            "器件封装",
            "器件编号",
            "用量",
        ],
        "rows": [
            {
                "cells": ["", "R1, R2, R3", "", value, value, footprint, "", need],
                "checked": False,
                "has_check": True,
                "key": f"row-{value}-{footprint}",
            }
        ],
    }


class WeldSolderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "stock.db")
        box = self.store.add_box("A 盒", 2, 2, "", 1)
        self.store.set_slot(box, 0, 0, "13K", 1, spec="0603")
        self.store.set_slot(box, 0, 1, "13K", 1, spec="0603")
        self.changed = 0
        self.page = WeldPage(self.store)
        self.page.stockChanged.connect(self._on_change)

    def tearDown(self):
        self.store.conn.close()
        self.tmp.cleanup()

    def _on_change(self):
        self.changed += 1

    def _load(self, value: str, footprint: str):
        rows = rows_from_scraped([scraped_row(value, footprint)])
        self.page._rows = rows
        self.page._match_rows()
        return rows[0]

    def test_row_matches_all_slots_and_need(self):
        row = self._load("13K", "R0603")
        self.assertEqual(row.need, 3)
        self.assertEqual(len(row.slots), 2)
        self.assertIn(" · ", row.location_text)

    def test_toggle_takes_and_restores_including_negative(self):
        row = self._load("13K", "R0603")
        token = WeldPage._row_token(row)
        self.page.toggle_soldered(token, True, 3)
        qty = [slot.qty for slot in self.store.search("13K")]
        self.assertEqual(qty, [-1.0, 0.0])
        self.assertEqual(self.changed, 1)

        self.page.toggle_soldered(token, False, 3)
        qty = [slot.qty for slot in self.store.search("13K")]
        self.assertEqual(qty, [1.0, 1.0])
        self.assertEqual(self.changed, 2)

    def test_unmatched_row_does_not_change_stock(self):
        row = self._load("4K7", "R0603")
        self.assertEqual(row.slots, [])
        self.page.toggle_soldered(WeldPage._row_token(row), True, 1)
        self.assertEqual(self.changed, 0)


if __name__ == "__main__":
    unittest.main()
