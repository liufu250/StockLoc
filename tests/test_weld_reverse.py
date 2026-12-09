"""3D 元件 → 清单反向联动：滚动居中、清筛选、防自激、空白不动。"""

from __future__ import annotations

try:
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from stockloc.store import Store
from stockloc.ui.weld_page import WeldPage
from stockloc.weld import rows_from_scraped

_app = QApplication.instance() or QApplication([])

HEADERS = [
    "已焊接", "顶层位号", "底层位号", "参数",
    "元件型号", "元件封装", "立创编号", "用量",
]


def scraped(value: str, footprint: str, refs: str, qty: int) -> dict:
    return {
        "cells": ["", refs, "", value, value, footprint, "", f"使用:{qty}"],
        "checked": False,
        "has_check": True,
        "key": f"{value}-{refs}",
    }


class ReverseLinkTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "reverse.db")
        self.page = WeldPage(self.store)
        self.page._last_path = ""
        self.page._loaded_once = True
        self.page.resize(1100, 760)
        self.page.show()
        self.page._rows = rows_from_scraped(
            [
                {
                    "headers": HEADERS,
                    "rows": [
                        scraped("10kΩ", "R0603", "R1, R2, R3", 3),
                        scraped("1kΩ", "R0603", "R8", 1),
                        scraped("100nF", "C0603", "C2, C11", 2),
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
        QTest.qWait(80)

    def tearDown(self) -> None:
        self.page.close()
        self.page.deleteLater()
        _app.processEvents()
        self.store.conn.close()
        self.tmp.cleanup()

    def _row(self, ref: str):
        return next(row for row in self.page._rows if ref in row.refs)

    def _token(self, ref: str) -> str:
        return WeldPage._row_token(self._row(ref))

    def _shown_index(self, ref: str) -> int:
        token = self._token(ref)
        return next(
            i for i, (_row, tok) in enumerate(self.panel._shown) if tok == token
        )

    def _selected(self) -> str:
        return self.panel._selected_token()

    def test_clicked_ref_selects_row_and_scrolls_centered(self) -> None:
        ref = "R8"
        expected_index = self._shown_index(ref)
        expected_row = self.panel._table_row(expected_index)
        calls: list[int] = []
        original = self.panel.table.scrollToItem

        def spy(item, hint=None):
            calls.append(self.panel.table.row(item))
            if hint is None:
                return original(item)
            return original(item, hint)

        with patch.object(self.panel.table, "scrollToItem", side_effect=spy):
            self.page.on_board_ref(ref, 1)
            QTest.qWait(50)
        self.assertEqual(self._selected(), self._token(ref))
        self.assertEqual(calls, [expected_row])
        self.assertEqual(
            self.panel.table.currentRow(), expected_row
        )
        self.assertEqual(self.panel._flash_row, expected_index)

    def test_multi_ref_row_is_highlighted_by_any_ref(self) -> None:
        for ref in ("R1", "R2", "R3"):
            self.page.on_board_ref(ref, 1)
            QTest.qWait(50)
            self.assertEqual(self._selected(), self._token("R1"))
            self.assertEqual(self.panel._flash_row, self._shown_index("R1"))

    def test_unknown_ref_keeps_selection_and_does_not_scroll(self) -> None:
        self.page.on_board_ref("R8", 1)
        QTest.qWait(50)
        before = self._selected()
        before_bar = self.panel.table.verticalScrollBar().value()
        calls: list[int] = []
        with patch.object(
            self.panel.table,
            "scrollToItem",
            side_effect=lambda *args: calls.append(1),
        ):
            self.page.on_board_ref("R999", 2)
            QTest.qWait(50)
        self.assertEqual(self._selected(), before)
        self.assertEqual(self.panel.table.verticalScrollBar().value(), before_bar)
        self.assertEqual(calls, [])
        self.assertIn("R999", self.page.status.text())

    def test_search_click_sends_one_clear_focus_with_all_refs(self) -> None:
        calls: list[tuple[str, object]] = []

        def run_js(js, callback=None):
            calls.append((js, callback))
            if callback is not None:
                callback(True)

        self.page._web = object()
        self.page._run_js = run_js
        row = self._row("R1")
        self.panel._click_token = ""
        self.panel._cell_clicked(self._shown_index("R1"), 0)
        self.assertEqual(len(calls), 1)
        js = calls[0][0]
        self.assertEqual(self.page._last_focus_js, js)
        self.assertTrue(self.page._last_focus_result)
        self.assertTrue(js.startswith("(function () {"))
        self.assertIn("return (function (key)", js)
        self.assertIn(json.dumps(row.key), js)
        for ref in row.refs:
            self.assertIn(ref, js)
        self.assertNotIn("appendChild", js)

    def test_three_clicks_same_row_focus_three_times(self) -> None:
        calls: list[str] = []

        def run_js(js, callback=None):
            calls.append(js)
            if callback is not None:
                callback(True)

        self.page._web = object()
        self.page._run_js = run_js
        self.panel._click_token = ""
        index = self._shown_index("R8")
        table_row = self.panel._table_row(index)
        for _ in range(3):
            self.panel._cell_clicked(table_row, 0)
            QTest.qWait(30)
        self.assertEqual(len(calls), 3)
        self.assertTrue(all(js.startswith("(function () {") for js in calls))
        self.assertTrue(self.page._last_focus_result)

    def test_board_ref_then_another_row_focuses_again(self) -> None:
        calls: list[str] = []

        def run_js(js, callback=None):
            calls.append(js)
            if callback is not None:
                callback(True)

        self.page._web = object()
        self.page._run_js = run_js
        self.panel._click_token = ""
        self.panel._cell_clicked(self._shown_index("R1"), 0)
        self.assertEqual(len(calls), 1)
        self.page.on_board_ref("R8", 1)
        QTest.qWait(60)
        self.assertFalse(self.page._syncFromBoard)
        self.assertFalse(self.panel._syncing)
        # 3D 点中一颗：顺手把同类型的整组点亮一次（分层配色那套脚本）
        self.assertEqual(len(calls), 2)
        self.assertIn("__stocklocSideIds", calls[-1])
        table_row = self.panel._table_row(self._shown_index("R8"))
        self.panel._cell_clicked(table_row, 0)
        # 点行先收回上一次点亮的分色（单面组，立创自己会亮），再点回立创那一行
        self.assertEqual(len(calls), 4)
        self.assertIn(
            json.dumps(self._row("R8").key),
            calls[-1],
        )

    def test_recommend_mode_click_still_focuses(self) -> None:
        calls: list[str] = []

        def run_js(js, callback=None):
            calls.append(js)
            if callback is not None:
                callback(True)

        self.page._web = object()
        self.page._run_js = run_js
        self.panel.set_mode("recommend")
        QTest.qWait(30)
        before = self.panel.recommend_token()
        self.panel._click_token = ""
        self.panel._cell_clicked(self._shown_index("R8"), 0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.panel.recommend_token(), before)

    def test_board_ref_failure_still_clears_sync_flag(self) -> None:
        self.page._pending_board_ref = "R8"
        with patch.object(
            self.panel, "focus_ref", side_effect=RuntimeError("boom")
        ):
            with self.assertRaises(RuntimeError):
                self.page._apply_board_ref()
        self.assertFalse(self.page._syncFromBoard)

    def test_open_expansion_moves_to_target_row(self) -> None:
        self.panel._click_token = ""
        self.panel._cell_clicked(0, 0)
        self.panel._cell_clicked(0, 0)
        QTest.qWait(220)
        first_token = self.panel._expanded_token
        self.assertNotEqual(first_token, self._token("R8"))
        self.page.on_board_ref("R8", 1)
        QTest.qWait(60)
        self.assertEqual(self.panel._expanded_token, self._token("R8"))
        self.assertEqual(
            self.panel._expanded_shown, self._shown_index("R8")
        )
        self.assertEqual(self._selected(), self._token("R8"))

    def test_hidden_ref_clears_search_and_filters_then_locates(self) -> None:
        self.panel.search.setText("10k")
        QTest.qWait(40)
        self.assertNotIn(
            self._token("C2"), [token for _row, token in self.panel._shown]
        )
        self.page.on_board_ref("C2", 1)
        QTest.qWait(60)
        self.assertEqual(self.panel.search.text(), "")
        self.assertEqual(self.panel.chip_group.checkedId(), 0)
        self.assertEqual(len(self.panel._shown), 3)
        self.assertEqual(self._selected(), self._token("C2"))
        self.assertEqual(
            self.panel.table.currentRow(), self.panel._table_row(self._shown_index("C2"))
        )

    def test_30ms_burst_only_applies_last_ref(self) -> None:
        self.page.on_board_ref("R1", 1)
        self.page.on_board_ref("R8", 2)
        QTest.qWait(60)
        self.assertEqual(self._selected(), self._token("R8"))
        self.assertNotEqual(self._selected(), self._token("R1"))

    def test_same_ref_within_300ms_is_dropped(self) -> None:
        calls: list[int] = []
        with patch.object(
            self.panel.table,
            "scrollToItem",
            side_effect=lambda *args: calls.append(1),
        ):
            self.page.on_board_ref("R8", 1)
            QTest.qWait(50)
            self.assertEqual(len(calls), 1)
            self.page.on_board_ref("R8", 2)
            QTest.qWait(50)
            self.assertEqual(len(calls), 1)

    def test_reverse_link_does_not_push_3d_focus(self) -> None:
        with patch.object(self.page, "_focus_group") as focus_group:
            self.page.on_board_ref("R8", 1)
            QTest.qWait(60)
            focus_group.assert_not_called()
        with patch.object(self.page, "_focus_page_row") as focus_page:
            self.page.on_board_ref("C2", 2)
            QTest.qWait(60)
            focus_page.assert_not_called()

    def test_recommend_card_follows_3d_pick(self) -> None:
        """手贴页也跟 3D 点选：卡片切到点的那一组，但不要再点回立创那一行。"""
        self.panel.set_mode("recommend")
        QTest.qWait(50)
        before = self.panel.recommend_token()
        self.page.on_board_ref("R8", 1)
        QTest.qWait(60)
        self.assertEqual(self.panel.recommend_token(), self._token("R8"))
        self.assertNotEqual(self.panel.recommend_token(), before)
        self.assertEqual(self._selected(), self._token("R8"))
        # 3D → 面板这一路不往回点立创那一行（会把刚点亮的分层配色冲掉）
        self.assertEqual(self.page._last_focus_js, "")
        self.assertFalse(self.page._syncFromBoard)

    def test_blank_click_clears_flash_but_keeps_selection_and_scroll(self) -> None:
        self.page.on_board_ref("R8", 1)
        QTest.qWait(260)
        before = self._selected()
        before_bar = self.panel.table.verticalScrollBar().value()
        self.panel._flash_row = self._shown_index("R8")
        self.panel._flash_alpha = 1.0
        self.page.on_board_ref("", 2)
        QTest.qWait(60)
        self.assertEqual(self._selected(), before)
        self.assertEqual(self.panel.table.verticalScrollBar().value(), before_bar)
        self.assertEqual(self.panel._flash_row, -1)
        self.assertEqual(self.panel._flash_alpha, 0.0)

    def test_flash_fades_back_to_normal_selection(self) -> None:
        self.page.on_board_ref("R8", 1)
        QTest.qWait(60)
        self.assertEqual(self.panel._flash_row, self._shown_index("R8"))
        self.assertGreater(self.panel._flash_alpha, 0)
        QTest.qWait(950)
        self.assertEqual(self.panel._flash_row, -1)
        self.assertEqual(self._selected(), self._token("R8"))


if __name__ == "__main__":
    unittest.main()
