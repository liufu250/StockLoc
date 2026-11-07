"""焊接页：3D 已焊染色、绿色替代料、红档提示。"""

from __future__ import annotations

try:  # 无头 + 禁弹窗
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import tempfile
import unittest
import json
from pathlib import Path
from unittest import mock

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel

from stockloc.electrical_check import GREEN, RED, CheckResult
from stockloc.store import Store
from stockloc.ui import weld_page as wp
from stockloc.ui.weld_page import WeldPage
from stockloc.weld import WeldRow, rows_from_scraped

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


class _FakeWeb:
    def page(self):
        return None


class WeldedColorInjectionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "colors.db")
        self.boxes = {}
        for value, name in (("13K", "盒 11"), ("4K7", "盒 12")):
            box = self.store.add_box(name, 2, 2, "", 1)
            self.store.set_slot(box, 0, 0, value, 5, spec="0603")
            self.boxes[value] = box
        self.page = WeldPage(self.store)
        self.page.resize(1366, 768)
        self.page._rows = rows_from_scraped(
            [
                {
                    "headers": HEADERS,
                    "rows": [
                        scraped("13K", "R0603", "R1, R2, R3", 3),
                        scraped("4K7", "R0603", "R9, R10", 2),
                    ],
                }
            ]
        )
        self.page._index_loaded = False
        self.page._match_rows()
        self.page._ensure_board()
        self.page._refresh_panel()
        self.page.panel.set_mode("search")
        self.tokens = {
            row.value: WeldPage._row_token(row) for row in self.page._rows
        }
        self.rows = {row.value: row for row in self.page._rows}
        self.calls: list[str] = []
        self.page._web = _FakeWeb()
        self.page._run_js = lambda js, cb=None: self.calls.append(js)

    def tearDown(self) -> None:
        self.page.close()
        self.page.deleteLater()
        _app.processEvents()
        self.store.conn.close()
        self.tmp.cleanup()

    def _injections(self) -> list[str]:
        return [js for js in self.calls if "sl-welded" in js]

    def _refs_from(self, js: str) -> set[str]:
        start = js.rindex("})([")
        end = js.index("])", start)
        return set(json.loads(js[start + 3 : end + 1]))

    def _weld(self, value: str) -> str:
        token = self.tokens[value]
        self.page.set_slot_pick(
            token, self.boxes[value], 0, 0, True, self.rows[value].usage
        )
        return token

    def test_injects_group_refs_once_per_change(self) -> None:
        first = self._weld("13K")
        self.assertEqual(self.page._welded_inject_count, 1)
        self.assertEqual(
            self.page._welded_inject_last, tuple(sorted(self.rows["13K"].refs))
        )
        self.assertEqual(
            self._refs_from(self._injections()[-1]), set(self.rows["13K"].refs)
        )

        second = self._weld("4K7")
        self.assertEqual(self.page._welded_inject_count, 2)
        expected = set(self.rows["13K"].refs) | set(self.rows["4K7"].refs)
        self.assertEqual(self._refs_from(self._injections()[-1]), expected)

        # 只是重画面板，状态没变：不能再发注入。
        count = self.page._welded_inject_count
        self.page._refresh_panel()
        self.page._refresh_panel()
        self.assertEqual(self.page._welded_inject_count, count)

        # 取消一组：集合减少，仍然只发一次。
        self.page.set_slot_pick(
            self.tokens["4K7"], self.boxes["4K7"], 0, 0, False, 2
        )
        self.assertEqual(self.page._welded_inject_count, count + 1)
        self.assertEqual(
            self._refs_from(self._injections()[-1]), set(self.rows["13K"].refs)
        )

    def test_board_switch_clears_injected_refs(self) -> None:
        self._weld("13K")
        count = self.page._welded_inject_count
        self.page._reset_board_state()
        self.assertEqual(self.page._welded_inject_count, count + 1)
        self.assertEqual(self.page._welded_inject_last, ())
        self.assertEqual(self.page._welded_refs_sent, ())
        self.assertEqual(self._refs_from(self._injections()[-1]), set())

    def test_82_groups_use_one_script(self) -> None:
        rows = [
            WeldRow(
                top_refs=[f"R{index}"],
                value=str(index),
                footprint="R0603",
                bom_qty=1,
            )
            for index in range(82)
        ]
        self.page._rows = rows
        self.page._welded = {WeldPage._row_token(row) for row in rows}
        self.page._welded_refs_sent = ()
        self.page._run_js = lambda js, cb=None: self.calls.append(js)
        self.calls.clear()
        self.page._sync_welded_refs()
        self.assertEqual(self.page._welded_inject_count, 1)
        self.assertEqual(len(self.page._welded_inject_last), 82)
        self.assertEqual(len(self._injections()), 1)

    def test_no_green_paint_in_3d(self) -> None:
        self._weld("13K")
        js = self._injections()[-1]
        # 已焊元件不再在 3D 里染色；只保留把旧颜色清回默认状态。
        self.assertNotIn("g: 0.95", js)
        self.assertIn("__stocklocGreenIds = []", js)
        self.assertIn("setModelChecked", js)

class AlternativeAndRedTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "alt.db")
        self.good_box = self.store.add_box("替代 1", 1, 2, "", 1)
        self.bad_box = self.store.add_box("不足 2", 1, 2, "", 1)
        self.store.set_slot(
            self.good_box, 0, 0, "100nF", 5,
            spec="C0603", voltage="50V", note="±5%",
        )
        self.store.set_slot(
            self.bad_box, 0, 0, "100nF", 5,
            spec="C0603", voltage="10V", note="±10%",
        )
        self.slots = {
            slot.box_id: slot
            for slot in self.store.search("100nF")
            if slot.row == 0 and slot.col == 0
        }
        self.good = self.slots[self.good_box]
        self.bad = self.slots[self.bad_box]

        self.page = WeldPage(self.store)
        self.page.resize(1366, 768)
        self.row = WeldRow(
            top_refs=["C1"],
            value="100nF",
            model="100nF 25V ±10%",
            footprint="C0603",
            bom_qty=1,
        )
        self.row.suggestions = [
            (self.good, 0.8, "手动候选"),
            (self.bad, 0.7, "手动候选"),
        ]
        self.page._rows = [self.row]
        self.token = WeldPage._row_token(self.row)
        self.page._ensure_board()
        self.page._refresh_panel()
        self.panel = self.page.panel
        self.panel.set_mode("search")
        self.panel._cell_clicked(0, 0)
        self.panel._cell_clicked(0, 0)
        QTest.qWait(220)
        self.inline = self.panel._inline_table
        self.assertIsNotNone(self.inline)

    def tearDown(self) -> None:
        self.page.close()
        self.page.deleteLater()
        _app.processEvents()
        self.store.conn.close()
        self.tmp.cleanup()

    def _reason(self, row: int, object_name: str) -> str:
        widget = self.inline.cellWidget(row, 0)
        label = widget.findChild(QLabel, object_name) if widget else None
        return "" if label is None else label.text()

    def test_green_reason_red_reason_and_summary(self) -> None:
        self.assertEqual(self.inline._row_kind(1), ("alt", 0))
        self.assertEqual(self.inline._row_kind(2), ("candidate", 0))
        self.assertIn("耐压 50V ≥ 25V", self._reason(1, "weldAltWhy"))
        self.assertIn("精度 5% ≤ 10%", self._reason(1, "weldAltWhy"))
        self.assertIn("耐压 10V < 25V", self._reason(2, "weldCandidateWhy"))
        self.assertEqual(
            self.inline.item(2, 0).data(wp.LEVEL_ROLE), RED
        )
        text, detail = self.inline.red_summary()
        self.assertEqual(text, "1 个库位不满足：耐压")
        self.assertIn("耐压 10V < 25V", detail)
        self.assertEqual(self.panel._inline_red.summary.text(), text + " ▸")

    def test_green_row_confirms_and_deducts(self) -> None:
        before = self.store.slot_state(
            self.good.box_id, self.good.row, self.good.col
        )["qty"]
        self.inline.cellClicked.emit(1, 0)
        _app.processEvents()
        button = self.panel._inline_confirm
        self.assertTrue(button.isEnabled())
        button.click()
        QTest.qWait(220)
        after = self.store.slot_state(
            self.good.box_id, self.good.row, self.good.col
        )["qty"]
        self.assertEqual(after, before - 1)
        self.assertIn(self.token, self.page._welded)

    def test_red_row_cannot_be_selected_for_deduction(self) -> None:
        self.inline.cellClicked.emit(2, 0)
        _app.processEvents()
        button = self.panel._inline_confirm
        self.assertFalse(button.isEnabled())
        self.assertEqual(button.toolTip(), "候选库位不能直接扣，请先确认")
        self.assertFalse(self.page._solder_state)
        self.assertEqual(
            self.store.slot_state(
                self.bad.box_id, self.bad.row, self.bad.col
            )["qty"],
            5,
        )

    def test_classification_uses_electrical_check_level(self) -> None:
        table = wp._SlotTable()
        row = WeldRow(
            top_refs=["C1"],
            value="100nF",
            model="100nF 25V ±10%",
            footprint="C0603",
            bom_qty=1,
        )
        with mock.patch.object(
            wp,
            "check_candidate",
            return_value=CheckResult(GREEN, ["耐压 50V ≥ 25V"]),
        ) as check:
            table.set_group(row, [], None, [(self.good, "候选")])
            self.assertEqual(table._row_kind(1), ("alt", 0))
            self.assertEqual(self._reason_for(table, 1, "weldAltWhy"), "耐压 50V ≥ 25V")
            self.assertTrue(check.called)
            need, candidate = check.call_args.args
            self.assertEqual(need["voltage"], "25V")
            self.assertEqual(candidate["voltage"], "50V")

        with mock.patch.object(
            wp,
            "check_candidate",
            return_value=CheckResult(RED, ["耐压 10V < 25V"]),
        ):
            table.set_group(row, [], None, [(self.bad, "候选")])
            self.assertEqual(table._row_kind(1), ("candidate", 0))
            text, _detail = table.red_summary()
            self.assertEqual(text, "1 个库位不满足：耐压")

    @staticmethod
    def _reason_for(table, row: int, name: str) -> str:
        widget = table.cellWidget(row, 0)
        label = widget.findChild(QLabel, name) if widget else None
        return "" if label is None else label.text()


if __name__ == "__main__":
    unittest.main()
