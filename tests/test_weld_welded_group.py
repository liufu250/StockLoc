"""已焊接分组：主清单同款 5 列行、底部折叠、二次点击展开、反向定位。"""

from __future__ import annotations

try:
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import tempfile
import unittest
from pathlib import Path

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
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


class WeldedGroupTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "group.db")
        self.slots = {}
        for value, box_name in (("13K", "温度计 18"), ("4K7", "温度计 19"), ("10K", "温度计 21")):
            box = self.store.add_box(box_name, 2, 2, "", 1)
            self.store.set_slot(box, 0, 0, value, 8, spec="0603", voltage="50V", note="±10%")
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
        self.row = next(row for row in self.page._rows if row.value == "13K")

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

    def test_main_excludes_welded_and_group_uses_same_table(self) -> None:
        before = self._main_tokens()
        token = self._weld()
        self.assertNotIn(token, self._main_tokens())
        self.assertEqual(self.panel.table.rowCount(), 2)
        self.assertEqual(self.panel.welded.count(), 1)
        self.assertIn("已焊接 1 组", self.panel.welded.header.text())
        self.assertIsInstance(self.panel.welded.table, wp._WeldTable)
        self.assertIsInstance(self.panel.table, wp._WeldTable)
        self.assertEqual(
            [self.panel.welded.table.columnWidth(i) for i in range(5)],
            [self.panel.table.columnWidth(i) for i in range(5)],
        )
        self.assertEqual(
            self.panel.welded.table.rowHeight(0),
            self.panel.table.rowHeight(0),
        )
        self.assertEqual(self.panel.welded.table.columnCount(), 5)
        self.assertEqual(self.panel.welded.table.item(0, 4).text(), "已焊")
        self.assertIn("已焊 1/3", self.panel.board_label.text())
        self.assertIn("已焊 1", self.panel.stats.text())
        self.assertEqual(len(before), 3)

    def test_group_height_fits_content_instead_of_300(self) -> None:
        self._weld()
        self.panel.welded.set_expanded(True)
        # 只有 1 行 → 高度跟着行高走，不再固定 300
        self.assertGreater(self.panel.welded.table.maximumHeight(), 0)
        self.assertLessEqual(self.panel.welded.table.maximumHeight(), 80)
        self.panel.welded.set_expanded(False)
        self.assertEqual(self.panel.welded.table.maximumHeight(), 0)

    def test_group_click_focuses_3d_then_expands_and_restores(self) -> None:
        calls: list[str] = []
        self.page._web = object()
        self.page._run_js = lambda js, cb=None: calls.append(js)
        token = self._weld()
        calls.clear()  # 焊接时会点立创原生勾选框，这不是清单行 → 3D 聚焦
        self.panel.welded.set_expanded(True)
        self.panel.welded.table.cellClicked.emit(0, 0)
        QTest.qWait(30)
        self.assertEqual(len(calls), 1)
        self.assertIn("scrollIntoView", calls[0])
        self.assertEqual(self.panel.welded.selected_token(), token)
        self.panel.welded.table.cellClicked.emit(0, 0)
        QTest.qWait(30)
        inline = self.panel.welded._inline_table
        self.assertIsNotNone(inline)
        self.assertEqual(inline.columnCount(), 6)
        button = self.panel.welded._inline_confirm
        self.assertEqual(button.text(), "取消已焊并恢复库存")
        button.click()
        QTest.qWait(160)
        self.assertNotIn(token, self.page._welded)
        self.assertEqual(self.panel.welded.count(), 0)
        self.assertEqual(self.panel.table.rowCount(), 3)
        self.assertIn(token, self._main_tokens())

    def test_restore_returns_to_original_main_position(self) -> None:
        before = self._main_tokens()
        token = self._weld()
        self.panel.welded.set_expanded(True)
        self.panel.welded.table.cellClicked.emit(0, 0)
        self.panel.welded.table.cellClicked.emit(0, 0)
        QTest.qWait(20)
        self.panel.welded._inline_confirm.click()
        QTest.qWait(160)
        self.assertEqual(self._main_tokens(), before)
        self.assertIn(token, before)

    def test_search_only_welded_auto_expands_and_highlights(self) -> None:
        token = self._weld()
        self.panel.welded.set_expanded(False)
        self.panel.search.setText("R1")
        QTest.qWait(30)
        self.assertEqual(self.panel.table.rowCount(), 0)
        self.assertTrue(self.panel.welded.is_expanded())
        self.assertEqual(self.panel.welded.matching_tokens(), {token})
        self.assertTrue(
            bool(self.panel.welded.table.item(0, 0).data(wp.MATCH_ROLE))
        )

    def test_search_clear_collapses_auto_expanded_group(self) -> None:
        self._weld()
        self.panel.welded.set_expanded(False)
        self.panel.search.setText("R1")
        QTest.qWait(30)
        self.assertTrue(self.panel.welded.is_expanded())
        # 清空搜索后回到默认收起，而不是一直占着底部
        self.panel.search.clear()
        QTest.qWait(30)
        self.assertFalse(self.panel.welded.is_expanded())

    def test_reverse_focus_expands_welded_group(self) -> None:
        token = self._weld()
        self.panel.welded.set_expanded(False)
        result = self.page.panel.focus_ref("R1")
        self.assertEqual(result, "found")
        self.assertTrue(self.panel.welded.is_expanded())
        self.assertEqual(self.panel.welded.selected_token(), token)
        self.assertEqual(self.page.panel.focus_ref("R1"), "found")

    def test_down_from_last_main_row_enters_group(self) -> None:
        token = self._weld()
        self.panel.welded.set_expanded(False)
        last = self.panel.table.rowCount() - 1
        self.panel.table.setCurrentCell(last, wp.REF_COL)
        event = QKeyEvent(
            QEvent.Type.KeyPress, Qt.Key.Key_Down, Qt.KeyboardModifier.NoModifier
        )
        self.assertTrue(self.panel._handle_key(event))
        self.assertTrue(self.panel.welded.is_expanded())
        self.assertEqual(self.panel.welded.selected_token(), token)

    def test_confirm_fades_before_row_leaves_main(self) -> None:
        token = self.tokens["13K"]
        index = next(
            i for i, (_row, tok) in enumerate(self.panel._shown) if tok == token
        )
        self.panel._click_token = ""
        self.panel._cell_clicked(index, 0)
        self.panel._cell_clicked(index, 0)
        QTest.qWait(30)
        button = self.panel._inline_confirm
        self.assertIsNotNone(button)
        button.click()
        self.assertEqual(self.panel._fade_token, token)
        QTest.qWait(60)
        self.assertIn(token, self._main_tokens())
        self.assertNotIn(token, self.page._welded)
        QTest.qWait(100)
        self.assertNotIn(token, self._main_tokens())
        self.assertIn(token, self.page._welded)
        self.assertEqual(self.panel.welded.count(), 1)

    def test_group_order_is_newest_first(self) -> None:
        first = self._weld("13K")
        second = self._weld("10K")
        self.page._welded_at = {first: 10.0, second: 20.0}
        self.page._refresh_panel()
        QTest.qWait(30)
        self.assertEqual(
            [
                self.panel.welded.table.item(i, wp.REF_COL).data(
                    Qt.ItemDataRole.UserRole
                )
                for i in range(self.panel.welded.table.rowCount())
            ],
            [second, first],
        )
