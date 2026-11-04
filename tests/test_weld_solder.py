try:  # 无头 + 禁弹窗（tests/support.py）：discover 或 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import tempfile
import unittest
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QCheckBox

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
        self.page._ensure_board()
        self.page._refresh_panel()
        return rows[0]

    def _restart(self, value: str = "13K", footprint: str = "R0603"):
        """模拟关掉程序再打开：新页面对象，读同一个数据库和状态文件。"""
        page = WeldPage(self.store)
        page._rows = rows_from_scraped([scraped_row(value, footprint)])
        page._match_rows()
        page._ensure_board()
        page._refresh_panel()
        return page

    def _qty(self):
        return [slot.qty for slot in self.store.search("13K")]

    def _checkboxes(self, page, token: str) -> list[QCheckBox]:
        table = page.panel.table
        for index in range(table.rowCount()):
            item = table.item(index, 0)
            if item is None or item.data(Qt.ItemDataRole.UserRole) != token:
                continue
            cell = table.cellWidget(index, 4)
            return [] if cell is None else cell.findChildren(QCheckBox)
        return []

    def _status(self, page, token: str) -> str:
        table = page.panel.table
        for index in range(table.rowCount()):
            item = table.item(index, 0)
            if item is not None and item.data(Qt.ItemDataRole.UserRole) == token:
                return table.item(index, 5).text()
        return ""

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
        self.assertTrue(self._checkboxes(self.page, token)[0].isChecked())
        self.assertEqual(self._status(self.page, token), "已焊")

    def test_switch_slot_restores_previous_then_deducts_new(self):
        row = self._load("13K", "R0603")
        token = WeldPage._row_token(row)
        self.page.set_slot_pick(token, self.box, 0, 0, True, 3)
        self.page.set_slot_pick(token, self.box, 0, 1, True, 3)
        # 换到第二个库位：第一个按原数量写回，第二个被扣
        self.assertEqual(self._qty(), [1.0, -2.0])
        self.assertEqual(list(self.page._solder_state), [(token, self.box, 0, 1)])
        boxes = self._checkboxes(self.page, token)
        self.assertFalse(boxes[0].isChecked())
        self.assertTrue(boxes[1].isChecked())

    def test_unpick_restores_original(self):
        row = self._load("13K", "R0603")
        token = WeldPage._row_token(row)
        self.page.set_slot_pick(token, self.box, 0, 1, True, 3)
        self.assertEqual(self._qty(), [1.0, -2.0])
        self.page.set_slot_pick(token, self.box, 0, 1, False, 3)
        self.assertEqual(self._qty(), [1.0, 1.0])
        self.assertEqual(self.changed, 2)
        self.assertEqual(self.page._solder_state, {})
        self.assertFalse(self._checkboxes(self.page, token)[1].isChecked())

    def test_qty_argument_wins_and_zero_falls_back_to_need(self):
        row = self._load("13K", "R0603")
        token = WeldPage._row_token(row)
        self.page.set_slot_pick(token, self.box, 0, 0, True, 1)
        self.assertEqual(self._qty(), [0.0, 1.0])
        self.page.set_slot_pick(token, self.box, 0, 0, False, 1)
        self.page.set_slot_pick(token, self.box, 0, 0, True, 0)
        self.assertEqual(self._qty(), [-2.0, 1.0])

    def test_checked_state_survives_panel_refresh(self):
        row = self._load("13K", "R0603")
        token = WeldPage._row_token(row)
        self.page.set_slot_pick(token, self.box, 0, 1, True, 3)
        # 下一次 2 秒轮询会重算匹配、重画面板：勾选必须还在
        self.page._match_rows()
        self.page._refresh_panel()
        boxes = self._checkboxes(self.page, token)
        self.assertTrue(boxes[1].isChecked())
        self.assertEqual(self._status(self.page, token), "已焊")

    def test_unmatched_row_does_not_change_stock(self):
        row = self._load("4K7", "R0603")
        self.assertEqual(row.slots, [])
        self.page.set_slot_pick(WeldPage._row_token(row), self.box, 0, 0, True, 1)
        self.assertEqual(self.changed, 0)
        self.assertEqual(self.page._solder_state, {})

    # ---------------- 重启后恢复 ----------------
    def test_pick_survives_restart_without_deducting_again(self):
        row = self._load("13K", "R0603")
        token = WeldPage._row_token(row)
        self.page.set_slot_pick(token, self.box, 0, 0, True, 3)
        self.assertEqual(self._qty(), [-2.0, 1.0])
        self.assertTrue((Path(self.tmp.name) / "weld_state.json").is_file())

        page = self._restart()
        # 库存没有再扣一次，勾选记录和原值都回来了
        self.assertEqual(self._qty(), [-2.0, 1.0])
        self.assertEqual(page._solder_state, {(token, self.box, 0, 0): (1.0, 3.0)})
        self.assertIn("已恢复 1 项", page._load_note)
        self.assertTrue(self._checkboxes(page, token)[0].isChecked())

    def test_restored_pick_restores_the_right_original_on_unpick(self):
        row = self._load("13K", "R0603")
        token = WeldPage._row_token(row)
        self.page.set_slot_pick(token, self.box, 0, 0, True, 3)

        page = self._restart()
        page.set_slot_pick(token, self.box, 0, 0, False, 3)
        self.assertEqual(self._qty(), [1.0, 1.0])
        self.assertEqual(page._solder_state, {})

    def test_restore_skips_when_stock_no_longer_matches(self):
        row = self._load("13K", "R0603")
        token = WeldPage._row_token(row)
        self.page.set_slot_pick(token, self.box, 0, 0, True, 3)
        # 用户手工改过这个库位：记录不能再套用
        self.store.set_slot_qtys([(self.box, 0, 0, 9.0)], action="手工")
        before = self._qty()

        page = WeldPage(self.store)
        page._rows = rows_from_scraped([scraped_row("13K", "R0603")])
        page._match_rows()
        page._ensure_board()
        page._refresh_panel()
        self.assertEqual(page._solder_state, {})
        self.assertIn("跳过", page._load_note)
        self.assertEqual(self._qty(), before)

    def test_restore_skips_slot_that_is_gone(self):
        row = self._load("13K", "R0603")
        token = WeldPage._row_token(row)
        self.page.set_slot_pick(token, self.box, 0, 0, True, 3)
        self.store.clear_slot(self.box, 0, 0)

        page = WeldPage(self.store)
        page._rows = rows_from_scraped([scraped_row("13K", "R0603")])
        page._match_rows()
        page._ensure_board()
        page._refresh_panel()
        self.assertEqual(page._solder_state, {})
        self.assertIn("跳过", page._load_note)

    def test_broken_state_file_does_not_block_the_page(self):
        (Path(self.tmp.name) / "weld_state.json").write_text("{ 半截", encoding="utf-8")
        page = WeldPage(self.store)
        page._rows = rows_from_scraped([scraped_row("13K", "R0603")])
        page._match_rows()
        page._ensure_board()
        page._refresh_panel()
        self.assertIn("读不出来", page._load_note)
        self.assertEqual(page._solder_state, {})

    def test_unmatched_mark_only_records_welded(self):
        row = self._load("4K7", "R0603")
        token = WeldPage._row_token(row)
        self.assertEqual(row.slots, [])
        # 面板里点「没有库位」的「已焊」框：只记这一颗焊了
        self.page.set_weld_mark(token, True)
        self.assertEqual(self.page._welded, {token})
        self.assertEqual(self.page._solder_state, {})
        self.assertEqual(self.changed, 0)
        self.assertEqual(self._qty(), [1.0, 1.0])
        self.assertEqual(self.page._state.record(self.page._board_key)["welded"], [token])
        self.assertTrue(self._checkboxes(self.page, token)[0].isChecked())
        self.assertEqual(self._status(self.page, token), "已焊")

        page = self._restart("4K7", "R0603")
        self.assertEqual(page._welded, {token})
        self.assertEqual(self._qty(), [1.0, 1.0])
        self.assertIn("已恢复 1 项", page._load_note)
        self.assertTrue(self._checkboxes(page, token)[0].isChecked())

        page.set_weld_mark(token, False)
        self.assertEqual(page._welded, set())
        self.assertEqual(self._qty(), [1.0, 1.0])
        self.assertEqual(page._state.record(page._board_key), {})
        self.assertFalse(self._checkboxes(page, token)[0].isChecked())

    def test_matched_pick_is_also_the_welded_mark(self):
        row = self._load("13K", "R0603")
        token = WeldPage._row_token(row)
        self.page.set_slot_pick(token, self.box, 0, 0, True, 3)
        self.assertIn(token, self.page._welded)
        self.assertEqual(self._status(self.page, token), "已焊")
        self.assertEqual(
            self.page._state.record(self.page._board_key)["welded"], [token]
        )

        page = self._restart()
        self.assertEqual(page._welded, {token})
        self.assertEqual(page._solder_state, {(token, self.box, 0, 0): (1.0, 3.0)})
        self.assertEqual(self._qty(), [-2.0, 1.0])
        self.assertTrue(self._checkboxes(page, token)[0].isChecked())
        # 重载后要把立创原生勾选框也点回去，划线 / 过滤 / 3D 才跟着
        self.assertEqual(page._welded_keys(), [row.key])

        page.set_slot_pick(token, self.box, 0, 0, False, 3)
        self.assertEqual(page._welded, set())
        self.assertEqual(self._qty(), [1.0, 1.0])
        self.assertEqual(self._status(page, token), "冲突")

    def test_panel_pick_drives_native_checkbox_one_way(self):
        row = self._load("13K", "R0603")
        token = WeldPage._row_token(row)
        calls = []
        self.page._web = object()
        self.page._apply_welded = lambda keys, checked, gen=None: calls.append(
            (list(keys), bool(checked))
        )
        self.page.set_slot_pick(token, self.box, 0, 0, True, 3)
        self.assertEqual(calls, [([row.key], True)])
        self.page.set_slot_pick(token, self.box, 0, 0, False, 3)
        self.assertEqual(calls[-1], ([row.key], False))

    # ---------------- 开始下一块板 ----------------
    def test_next_board_clears_picks_but_keeps_stock(self):
        row = self._load("13K", "R0603")
        token = WeldPage._row_token(row)
        self.page.set_slot_pick(token, self.box, 0, 0, True, 3)
        board = self.page._board_key
        self.assertTrue(board)

        self.page._ask_next_board = lambda: True
        self.page.start_next_board()

        # 库存保持已扣，勾选和记录都清空
        self.assertEqual(self._qty(), [-2.0, 1.0])
        self.assertEqual(self.page._solder_state, {})
        self.assertEqual(self.page._welded, set())
        self.assertIn("已扣 3", self.page.status.text())
        self.assertEqual(self.page._state.record(board), {})
        self.assertFalse(self._checkboxes(self.page, token)[0].isChecked())

        # 同一块板重新打开，勾选不会回来
        page = self._restart()
        self.assertEqual(page._solder_state, {})
        self.assertEqual(page._welded, set())
        self.assertEqual(self._qty(), [-2.0, 1.0])

    def test_next_board_clears_unmatched_marks_too(self):
        rows = rows_from_scraped(
            [scraped_row("4K7", "R0603"), scraped_row("100K", "R0603")]
        )
        self.page._rows = rows
        self.page._match_rows()
        self.page._ensure_board()
        self.page._refresh_panel()
        tokens = [WeldPage._row_token(row) for row in rows]
        for token in tokens:
            self.page.set_weld_mark(token, True)
        board = self.page._board_key
        self.assertEqual(self.page._welded, set(tokens))

        self.page._ask_next_board = lambda: True
        self.page.start_next_board()

        self.assertEqual(self.page._welded, set())
        self.assertEqual(self.page._state.record(board), {})
        self.assertEqual(self._qty(), [1.0, 1.0])
        for token in tokens:
            self.assertFalse(self._checkboxes(self.page, token)[0].isChecked())
            self.assertEqual(self._status(self.page, token), "未匹配")

    def test_next_board_does_nothing_when_cancelled(self):
        row = self._load("13K", "R0603")
        token = WeldPage._row_token(row)
        self.page.set_slot_pick(token, self.box, 0, 0, True, 3)
        self.page._ask_next_board = lambda: False
        self.page.start_next_board()
        self.assertEqual(self.page._solder_state, {(token, self.box, 0, 0): (1.0, 3.0)})
        self.assertEqual(self._qty(), [-2.0, 1.0])


if __name__ == "__main__":
    unittest.main()
