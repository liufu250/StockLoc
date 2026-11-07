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
import time
import unittest
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt, qInstallMessageHandler
from PySide6.QtGui import QEnterEvent
from PySide6.QtTest import QTest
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
    """页面脚本只读：唯一允许的 DOM 变更就是我们自己的 <style id="stockloc-hide">。"""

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

    def test_scrape_never_reads_inner_text(self):
        # 表格 display:none 之后 innerText 不可靠；抓取、定位、勾选、回传全部走文本节点
        for name in ("SCRAPE_JS", "PANEL_FOCUS_JS", "ROW_FOCUS_JS", "WELDED_JS"):
            self.assertNotIn("innerText", getattr(wp, name), name)

    def test_text_helpers_keep_cell_boundaries(self):
        # textContent 会把相邻文字粘在一起（C69 + 15个器件），必须按文本节点补空格
        self.assertIn("nodeType === 3", wp._TEXT_HELPERS)
        self.assertIn("parts.join", wp._TEXT_HELPERS)

    def test_hide_style_only_adds_our_style_node(self):
        js = wp.HIDE_JS
        self.assertIn('id = "stockloc-hide"', js)
        self.assertIn('createElement("style")', js)
        for banned in (
            "removeChild",
            "insertBefore",
            "colgroup",
            "innerHTML",
            "setAttribute",
            "classList",
            "outerHTML",
        ):
            self.assertNotIn(banned, js, f"HIDE_JS 不该出现 {banned}")

    def test_hide_css_really_hides_and_fills(self):
        css = wp.HIDE_CSS
        for marker in (
            "display:none!important",
            "position:fixed!important",
            "inset:0!important",
            "100vw",
            "100vh",
            "::-webkit-scrollbar",
            "matchingTools-header",
            "smt-preview-header-wrap",
            "layout-toggler-box",
            "tab_right",
        ):
            self.assertIn(marker, css)
        # 降级样式只多露一条原生工具条
        self.assertIn("top:32px", wp.HIDE_DEGRADED_EXTRA)

    def test_hide_js_escapes_css(self):
        js = wp.hide_js(False)
        self.assertIn("stockloc-hide", js)
        self.assertIn("display:none", js)
        self.assertNotIn("__CSS__", js)

    def test_channel_only_exposes_row_focus(self):
        self.assertIn("rowFocus", wp.CHANNEL_JS2)
        self.assertIn("boardRef", wp.CHANNEL_JS2)
        self.assertIn("boardRef", wp.SCRAPE_JS)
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
        # 浮层现在是面板内的子控件：给它一个真实尺寸，尺寸计算才和真机一致
        self.page.resize(1240, 800)
        self.page.panel.resize(680, 700)

    def tearDown(self):
        self.page.close()
        self.page.deleteLater()
        _app.processEvents()
        self.store.conn.close()
        self.tmp.cleanup()

    def _load(self, *rows: dict):
        self.page._rows = wp.rows_from_scraped([{"headers": HEADERS, "rows": list(rows)}])
        self.page._match_rows()
        self.page._ensure_board()
        self.page._refresh_panel()
        self.page.panel.set_mode("search")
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
        self.assertEqual(self._table().item(0, 4).text(), "待焊")
        # 4K7 只有 0603 的库存：不自动认，状态直接告诉用户有几条候选
        self.assertEqual(self._table().item(1, 4).text(), "候选 1")

    def test_search_and_toggles_filter_rows(self):
        self._load(
            scraped_row("13K", "R0603", "R1"),
            scraped_row("4K7", "R0805", "R2"),
        )
        panel = self.page.panel
        self.assertEqual(
            [chip.text() for chip in panel.chips],
            ["全部", "未焊接", "未匹配", "已焊", "候选"],
        )
        panel.search.setText("4K7")
        self.assertEqual(self._table().rowCount(), 1)
        panel.search.clear()

        panel.chip_unmatched.click()
        self.assertEqual(self._table().rowCount(), 1)
        self.assertEqual(self._table().item(0, 0).text(), "R2")
        panel.chip_all.click()
        self.assertEqual(self._table().rowCount(), 2)

        token = self._token_at(0)
        self.page.set_slot_pick(token, self.box, 0, 0, True, 1)
        panel.chip_welded.click()
        # 已焊行只在底部分组；主清单永远不再放它们。
        self.assertEqual(self._table().rowCount(), 0)
        self.assertEqual(panel.welded.count(), 1)
        self.assertTrue(panel.welded.is_expanded())
        self.assertEqual(panel.welded.table.item(0, 0).text(), "R1")

        panel.chip_unwelded.click()
        self.assertEqual(self._table().rowCount(), 1)
        self.assertFalse(panel.welded.is_expanded())
        self.assertFalse(panel.welded.isVisibleTo(panel))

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
        # 勾选后第 0 行进入「已焊」分组，原来的第 1 行前移到 0，选中跟着走
        self.page.set_slot_pick(wp.WeldPage._row_token(rows[0]), self.box, 0, 0, True, 1)
        self.assertEqual(self._table().currentRow(), 0)

    def test_collapse_toggle(self):
        self.assertEqual(self.page.splitter.count(), 2)
        self.assertFalse(self.page.panel.isHidden())
        self.page.toggle_panel()
        self.assertTrue(self.page.panel.isHidden())
        self.assertEqual(self.page.panel_btn.text(), "展开面板")
        self.page.toggle_panel()
        self.assertFalse(self.page.panel.isHidden())
        self.assertEqual(self.page.panel_btn.text(), "收起面板")

    def test_panel_left_web_right(self):
        # 布局：左 = 清单，右 = 3D；收起清单时顺序不变
        self.assertIs(self.page.splitter.widget(0), self.page.panel)
        self.assertIs(self.page.splitter.widget(1), self.page.stack)
        self.page.toggle_panel()
        self.assertTrue(self.page.panel.isHidden())
        self.assertIs(self.page.splitter.widget(0), self.page.panel)
        self.assertIs(self.page.splitter.widget(1), self.page.stack)

    # ---------------- 悬停浮层 ----------------
    def _cell_point(self, row: int, col: int = wp.NAME_COL) -> QPoint:
        table = self.page.panel.table
        if col == wp.NAME_COL:
            x = table.columnViewportPosition(col) + 12  # 文字起点附近
        else:
            x = table.columnViewportPosition(col) + table.columnWidth(col) // 2
        # 多库位/多候选行会变高，文字竖直居中：取这一行的实际中心
        y = table.rowViewportPosition(row) + table.rowHeight(row) // 2
        return QPoint(x, y)

    def _enter(self, pos: QPoint) -> QEnterEvent:
        viewport = self.page.panel.table.viewport()
        global_pos = QPointF(viewport.mapToGlobal(pos))
        return QEnterEvent(QPointF(pos), global_pos, global_pos)

    def test_hover_text_has_no_popup(self):
        self._load(scraped_row("13K", "R0603", "R1"))
        panel = self.page.panel
        panel.grab()
        _app.processEvents()
        self.assertFalse(hasattr(panel, "_tip"))
        self.assertFalse(hasattr(wp, "_ThumbTip"))
        for col in (wp.REF_COL, wp.NAME_COL, wp.FOOT_COL, wp.QTY_COL, wp.STATUS_COL):
            panel.eventFilter(
                panel.table.viewport(), self._enter(self._cell_point(0, col))
            )
            for _ in range(3):
                _app.processEvents()
            self.assertFalse(panel._slotmap_shown(), col)
            self.assertFalse(panel._slotmap.isVisibleTo(panel), col)

    def test_single_slot_row_uses_font_height(self):
        self._load(scraped_row("13K", "R0603", "R1"))
        self.assertGreaterEqual(self._table().rowHeight(0), 28)
        self.assertEqual(self._table().rowHeight(0), self.page.panel._row_height())

    def test_fit_failure_degrades_to_native_toolbar(self):
        self.page._web = object()
        scripts = []
        self.page._run_js = lambda js, cb=None: scripts.append(js)
        # 页面刚起来时连续失败不降级，必须先确认进过 3D
        for _ in range(5):
            self.page._on_fit(self.page._fit_token, {"ok": False, "width": 0, "height": 0})
        self.assertFalse(self.page._degraded)
        self.page._saw_3d = True
        for _ in range(3):
            self.page._on_fit(self.page._fit_token, {"ok": False, "width": 0, "height": 0})
        self.assertTrue(self.page._degraded)
        self.assertIn("3D 未能占满", self.page.status.text())
        self.assertTrue(scripts)
        self.assertIn("top:32px", scripts[-1])

    def test_fit_ok_keeps_fullscreen(self):
        self.page._web = object()
        self.page._run_js = lambda js, cb=None: None
        self.page._on_fit(self.page._fit_token, {"ok": True, "width": 800, "height": 600})
        self.assertFalse(self.page._degraded)

    def test_panel_width_clamped(self):
        self.assertEqual(wp.clamp_panel_width(None), wp.PANEL_WIDTH_DEFAULT)
        self.assertEqual(wp.clamp_panel_width("abc"), wp.PANEL_WIDTH_DEFAULT)
        self.assertEqual(wp.clamp_panel_width(10), wp.PANEL_WIDTH_MIN)
        self.assertEqual(wp.clamp_panel_width(99999), wp.PANEL_WIDTH_MAX)
        self.assertEqual(wp.clamp_panel_width(420.4), wp.PANEL_WIDTH_MIN)


if __name__ == "__main__":
    unittest.main()

