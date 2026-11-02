"""焊接页侧栏：只读抓取、面板列/筛选/状态、行联动。

这里不碰任何「往立创表格里注入 UI」的旧实现：面板是 Qt 原生表格，
页面只提供文本和最小定位脚本。
"""

try:  # 无头 + 禁弹窗（tests/support.py）：discover 或 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import json
import tempfile
import unittest
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QCheckBox

from stockloc.store import Store
from stockloc.ui import weld_page as wp

_app = QApplication.instance() or QApplication([])


def scraped_row(value: str, footprint: str, refs: str = "R1, R2", need: str = "使用:2") -> dict:
    return {
        "cells": ["", refs, "", value, value, footprint, "", need],
        "checked": False,
        "has_check": True,
        "key": f"row-{value}-{footprint}",
    }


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


class NoInjectionContractTest(unittest.TestCase):
    """页面脚本只读：不创建节点、不改表格结构，旧的注入入口全部删除。"""

    def test_injection_api_is_gone(self):
        for name in (
            "INJECT_JS",
            "COL_WIDTH_DEFAULT",
            "COL_WIDTH_MIN",
            "COL_WIDTH_MAX",
            "clamp_col_width",
            "col_width_plan",
            "INLINE_FOOTER_TEXT",
        ):
            self.assertFalse(hasattr(wp, name), name)

    def test_page_scripts_do_not_touch_dom(self):
        for name in ("SCRAPE_JS", "PANEL_FOCUS_JS", "ROW_FOCUS_JS", "WELDED_JS"):
            js = getattr(wp, name)
            for marker in (
                "createElement",
                "appendChild",
                "insertBefore",
                "removeChild",
                "setAttribute",
                "classList.add",
                "classList.remove",
                "colgroup",
                "MutationObserver",
                "stockloc-",
            ):
                self.assertNotIn(marker, js, f"{name} 不该出现 {marker}")

    def test_scrape_keeps_read_only_fields(self):
        for marker in ("headers", "rows", "checked", "has_check", "pcbdata"):
            self.assertIn(marker, wp.SCRAPE_JS)

    def test_channel_only_exposes_row_focus(self):
        self.assertIn("rowFocus", wp.CHANNEL_JS2)
        for old in ("weldPick", "weldMark", "weldUse", "colWidth", "locate"):
            self.assertNotIn(old, wp.CHANNEL_JS2)


class PanelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "stock.db")
        self.box = self.store.add_box("A 盒", 2, 2, "", 1)
        self.store.set_slot(self.box, 0, 0, "13K", 5, spec="0603")
        self.store.set_slot(self.box, 0, 1, "4K7", 5, spec="0603")
        self.page = wp.WeldPage(self.store)

    def tearDown(self):
        self.store.conn.close()
        self.tmp.cleanup()

    def _load(self, *rows: dict):
        self.page._rows = wp.rows_from_scraped([{"headers": HEADERS, "rows": list(rows)}])
        self.page._match_rows()
        self.page._ensure_board()
        self.page._refresh_panel()
        return self.page._rows

    def _table(self):
        return self.page.panel.table

    def _token_at(self, index: int) -> str:
        return str(self._table().item(index, 0).data(Qt.ItemDataRole.UserRole))

    def test_lists_rows_and_stats(self):
        rows = self._load(
            scraped_row("13K", "R0603", "R1"),
            scraped_row("4K7", "R0805", "R2"),
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual(self._table().rowCount(), 2)
        self.assertIn("已定位 1/2", self.page.panel.stats.text())
        self.assertIn("已焊 0", self.page.panel.stats.text())
        self.assertEqual(self._table().item(0, 3).text(), "待焊")
        self.assertEqual(self._table().item(1, 3).text(), "未匹配")

    def test_search_and_toggles_filter_rows(self):
        self._load(
            scraped_row("13K", "R0603", "R1"),
            scraped_row("4K7", "R0805", "R2"),
        )
        self.page.panel.search.setText("4K7")
        self.assertEqual(self._table().rowCount(), 1)
        self.page.panel.search.clear()

        self.page.panel.only_matched.setChecked(True)
        self.assertEqual(self._table().rowCount(), 1)
        self.page.panel.only_matched.setChecked(False)

        token = self._token_at(0)
        self.page.set_slot_pick(token, self.box, 0, 0, True, 1)
        self.page.panel.only_unwelded.setChecked(True)
        self.assertEqual(self._table().rowCount(), 1)
        self.assertEqual(self._table().item(0, 0).text().split("\n")[0], "R2")

    def test_slot_cell_has_checkbox_and_candidate_is_clickable(self):
        self._load(
            scraped_row("4K7", "R0805", "R2"),
        )
        # 库存里只有 0603 的 4K7：正常匹配不上，给一条候选
        cell = self._table().cellWidget(0, 1)
        self.assertEqual(cell.findChildren(QCheckBox)[0].text(), "已焊")
        cand = self._table().cellWidget(0, 2)
        links = [w for w in cand.findChildren(wp._LinkLabel)]
        self.assertEqual(len(links), 1)
        self.assertIn("4K7", links[0].text())
        self.assertEqual(self._table().item(0, 3).text(), "未匹配")

    def test_panel_row_focus_sends_page_script(self):
        rows = self._load(scraped_row("13K", "R0603", "R1"))
        captured = []
        self.page._web = object()
        self.page._run_js = lambda js, cb=None: captured.append(js)
        self.page.panel._cell_clicked(0, 0)
        self.assertTrue(captured)
        self.assertIn("scrollIntoView", captured[0])
        self.assertIn(json.dumps(rows[0].key), captured[0])

    def test_page_row_focus_highlights_panel(self):
        rows = self._load(
            scraped_row("13K", "R0603", "R1"),
            scraped_row("4K7", "R0805", "R2"),
        )
        self.page.focus_panel_row(rows[1].key)
        self.assertEqual(self._table().currentRow(), 1)
        self.assertEqual(self._token_at(1), wp.WeldPage._row_token(rows[1]))

    def test_selection_survives_panel_refresh(self):
        rows = self._load(
            scraped_row("13K", "R0603", "R1"),
            scraped_row("4K7", "R0805", "R2"),
        )
        token = wp.WeldPage._row_token(rows[1])
        self.page.panel._select_token(token)
        self.assertEqual(self._table().currentRow(), 1)
        # 勾选会重建面板；当前选中行不应该跳回第一行
        self.page.set_slot_pick(wp.WeldPage._row_token(rows[0]), self.box, 0, 0, True, 1)
        self.assertEqual(self._table().currentRow(), 1)

    def test_collapse_toggle(self):
        self.assertEqual(self.page.splitter.count(), 2)
        self.assertFalse(self.page.panel.isHidden())
        self.page.toggle_panel()
        self.assertTrue(self.page.panel.isHidden())
        self.assertEqual(self.page.panel_btn.text(), "展开面板")
        self.page.toggle_panel()
        self.assertFalse(self.page.panel.isHidden())
        self.assertEqual(self.page.panel_btn.text(), "收起面板")

    def test_panel_width_clamped(self):
        self.assertEqual(wp.clamp_panel_width(None), wp.PANEL_WIDTH_DEFAULT)
        self.assertEqual(wp.clamp_panel_width("abc"), wp.PANEL_WIDTH_DEFAULT)
        self.assertEqual(wp.clamp_panel_width(10), wp.PANEL_WIDTH_MIN)
        self.assertEqual(wp.clamp_panel_width(99999), wp.PANEL_WIDTH_MAX)
        self.assertEqual(wp.clamp_panel_width(420.4), 420)


if __name__ == "__main__":
    unittest.main()

