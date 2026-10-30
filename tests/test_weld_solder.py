import json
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
        self.box = self.store.add_box("A 盒", 2, 2, "", 1)
        self.store.set_slot(self.box, 0, 0, "13K", 1, spec="0603")
        self.store.set_slot(self.box, 0, 1, "13K", 1, spec="0603")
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

    def _qty(self):
        return [slot.qty for slot in self.store.search("13K")]

    def test_row_matches_all_slots_and_need(self):
        row = self._load("13K", "R0603")
        self.assertEqual(row.need, 3)
        self.assertEqual(len(row.slots), 2)
        self.assertIn(" · ", row.location_text)

    def test_pick_deducts_only_that_slot_into_negative(self):
        row = self._load("13K", "R0603")
        token = WeldPage._row_token(row)
        self.page.set_slot_pick(token, self.box, 0, 0, True, 3)
        # 只扣勾选的那个库位，允许扣成负数；同料号的另一个库位不动
        self.assertEqual(self._qty(), [-2.0, 1.0])
        self.assertEqual(self.changed, 1)
        self.assertEqual(list(self.page._solder_state), [(token, self.box, 0, 0)])

    def test_switch_slot_restores_previous_then_deducts_new(self):
        row = self._load("13K", "R0603")
        token = WeldPage._row_token(row)
        self.page.set_slot_pick(token, self.box, 0, 0, True, 3)
        self.page.set_slot_pick(token, self.box, 0, 1, True, 3)
        # 换到第二个库位：第一个按原数量写回，第二个被扣
        self.assertEqual(self._qty(), [1.0, -2.0])
        self.assertEqual(list(self.page._solder_state), [(token, self.box, 0, 1)])

    def test_unpick_restores_original(self):
        row = self._load("13K", "R0603")
        token = WeldPage._row_token(row)
        self.page.set_slot_pick(token, self.box, 0, 1, True, 3)
        self.assertEqual(self._qty(), [1.0, -2.0])
        self.page.set_slot_pick(token, self.box, 0, 1, False, 3)
        self.assertEqual(self._qty(), [1.0, 1.0])
        self.assertEqual(self.changed, 2)
        self.assertEqual(self.page._solder_state, {})

    def test_qty_argument_wins_and_zero_falls_back_to_need(self):
        row = self._load("13K", "R0603")
        token = WeldPage._row_token(row)
        self.page.set_slot_pick(token, self.box, 0, 0, True, 1)
        self.assertEqual(self._qty(), [0.0, 1.0])
        self.page.set_slot_pick(token, self.box, 0, 0, False, 1)
        self.page.set_slot_pick(token, self.box, 0, 0, True, 0)
        self.assertEqual(self._qty(), [-2.0, 1.0])

    def test_checked_state_survives_reinject(self):
        row = self._load("13K", "R0603")
        token = WeldPage._row_token(row)
        self.page.set_slot_pick(token, self.box, 0, 1, True, 3)

        captured = []
        self.page._web = object()
        self.page._run_js = lambda js, cb=None: captured.append(js)
        self.page._inject()
        js = captured[0]
        self.assertIn("stockloc-pick", js)
        payload = js.rsplit("})(", 1)[1].rstrip().rstrip(")")
        entries = json.loads(payload)
        self.assertEqual(entries[0]["picked"], [self.box, 0, 1])

    def test_unmatched_row_does_not_change_stock(self):
        row = self._load("4K7", "R0603")
        self.assertEqual(row.slots, [])
        self.page.set_slot_pick(WeldPage._row_token(row), self.box, 0, 0, True, 1)
        self.assertEqual(self.changed, 0)
        self.assertEqual(self.page._solder_state, {})


if __name__ == "__main__":
    unittest.main()
