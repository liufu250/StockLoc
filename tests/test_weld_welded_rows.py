"""已焊的行并进主清单：状态列、筛选、二次点击展开恢复、反向定位。"""

from __future__ import annotations

try:
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import tempfile
import unittest
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from stockloc.store import Store
from stockloc.ui import weld_page as wp
from stockloc.ui.weld_page import WeldPage
from stockloc.weld import rows_from_scraped

_app = QApplication.instance() or QApplication([])

HEADERS = [
    "已焊接",
    "顶层位号",
    "底层位号",
    "参数",
    "器件型号",
    "器件封装",
    "器件编号",
    "用量",
]


def scraped(value: str, footprint: str, refs: str, qty: int) -> dict:
    return {
        "cells": ["", refs, "", value, value, footprint, "", f"使用:{qty}"],
        "checked": False,
        "has_check": True,
        "key": f"{value}-{refs}",
    }


class WeldedRowsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "rows.db")
        self.slots = {}
        for value, box_name in (
            ("13K", "温度计 18"),
            ("4K7", "温度计 19"),
            ("10K", "温度计 21"),
        ):
            box = self.store.add_box(box_name, 2, 2, "", 1)
            self.store.set_slot(
                box, 0, 0, value, 8, spec="0603", voltage="50V", note="±10%"
            )
            self.slots[value] = box
        self.page = WeldPage(self.store)
        self.page.resize(1366, 768)
        self.page.panel.resize(760, 700)
        self.page._rows = rows_from_scraped(
            [
                {
                    "headers": HEADERS,
                    "rows": [
                        scraped("13K", "R0603", "R1, R2, R3", 3),
                        scraped("4K7", "R0805", "R9", 1),
                        scraped("10K", "R0603", "R20", 1),
                    ],
                }
            ]
        )
        self.page._index_loaded = False
        self.page._match_rows()
        self.page._ensure_board()
        self.page._refresh_panel()
        self.panel = self.page.panel
        self.panel.set_mode("search")
        QTest.qWait(30)
        self.tokens = {
            row.value: WeldPage._row_token(row) for row in self.page._rows
        }

    def tearDown(self) -> None:
        self.page.close()
        self.page.deleteLater()
        _app.processEvents()
        self.store.conn.close()
        self.tmp.cleanup()

    def _weld(self, value: str = "13K") -> str:
        token = self.tokens[value]
        box = self.slots[value]
        self.page.set_slot_pick(token, box, 0, 0, True, 1)
        QTest.qWait(40)
        return token

    def _main_tokens(self) -> list[str]:
        return [token for _row, token in self.panel._shown]

    def _row_of(self, token: str) -> int:
        return next(
            index
            for index, (_row, tok) in enumerate(self.panel._shown)
            if tok == token
        )

    def test_welded_row_stays_in_main_list_marked(self) -> None:
        token = self._weld()
        self.assertIn(token, self._main_tokens())
        self.assertEqual(self.panel.table.rowCount(), 3)
        index = self._row_of(token)
        self.assertEqual(
            self.panel.table.item(index, wp.STATUS_COL).text(), "已焊"
        )
        self.assertIn("已焊 1", self.panel.stats.text())
        self.assertIn("已焊 1/3", self.panel.board_label.text())

    def test_welded_filter_only_keeps_welded(self) -> None:
        token = self._weld()
        self.panel.chip_welded.click()
        QTest.qWait(30)
        self.assertEqual(self.panel.table.rowCount(), 1)
        self.assertEqual(self._main_tokens(), [token])

        self.panel.chip_unwelded.click()
        QTest.qWait(30)
        self.assertEqual(self.panel.table.rowCount(), 2)
        self.assertNotIn(token, self._main_tokens())

        self.panel.chip_all.click()
        QTest.qWait(30)
        self.assertEqual(self.panel.table.rowCount(), 3)
        self.assertIn(token, self._main_tokens())

    def test_confirm_keeps_row_in_place(self) -> None:
        token = self.tokens["13K"]
        self.panel._click_token = ""
        self.panel._cell_clicked(0, 0)
        self.panel._cell_clicked(0, 0)
        QTest.qWait(30)
        self.panel._inline_confirm.click()
        QTest.qWait(320)
        self.assertIn(token, self.page._welded)
        self.assertIn(token, self._main_tokens())
        index = self._row_of(token)
        self.assertEqual(
            self.panel.table.item(index, wp.STATUS_COL).text(), "已焊"
        )

    def test_restore_from_main_list_detail(self) -> None:
        token = self._weld()
        index = self._row_of(token)
        self.panel._click_token = ""
        self.panel._cell_clicked(index, 0)
        self.panel._cell_clicked(index, 0)
        QTest.qWait(30)
        button = self.panel._inline_confirm
        self.assertIsNotNone(button)
        self.assertEqual(button.text(), "取消已焊并恢复库存")
        button.click()
        QTest.qWait(320)
        self.assertNotIn(token, self.page._welded)
        self.assertIn(token, self._main_tokens())
        self.assertEqual(
            self.panel.table.item(index, wp.STATUS_COL).text(), "待焊"
        )

    def test_reverse_focus_selects_main_row_and_clears_filter(self) -> None:
        token = self._weld()
        self.panel.chip_unwelded.click()
        QTest.qWait(30)
        self.assertNotIn(token, self._main_tokens())
        result = self.panel.focus_ref("R1")
        self.assertEqual(result, "cleared")
        self.assertEqual(self.panel.chip_group.checkedId(), 0)
        self.assertEqual(
            self.panel.table.item(self.panel.table.currentRow(), 0).text(),
            "R1, R2, R3",
        )

    def test_search_hit_on_welded_row_stays_in_list(self) -> None:
        token = self._weld()
        self.panel.search.setText("R1")
        QTest.qWait(30)
        self.assertEqual(self._main_tokens(), [token])

    def test_welding_with_unwelded_filter_still_fades_out(self) -> None:
        token = self.tokens["13K"]
        self.panel.chip_unwelded.click()
        self.assertFalse(self.panel.row_stays_after_weld(token))
        self.panel.chip_all.click()
        self.assertTrue(self.panel.row_stays_after_weld(token))

    def test_welded_filter_with_search_miss_fades_out(self) -> None:
        token = self._weld()
        self.panel.chip_welded.click()
        self.panel.search.setText("R1")
        QTest.qWait(30)
        self.assertTrue(self.panel.row_stays_after_weld(token))
        self.panel.search.setText("ZZZ")
        QTest.qWait(30)
        self.assertFalse(self.panel.row_stays_after_weld(token))
