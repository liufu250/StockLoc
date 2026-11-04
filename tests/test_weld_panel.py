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

from PySide6.QtCore import QEvent, QPoint, QPointF, QSize, Qt, qInstallMessageHandler
from PySide6.QtGui import QEnterEvent, QGuiApplication, QMouseEvent, QPalette
from PySide6.QtWidgets import QApplication, QCheckBox, QLabel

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
        self.assertEqual(self._table().item(0, 5).text(), "待焊")
        # 4K7 只有 0603 的库存：不自动认，状态直接告诉用户有几条候选
        self.assertEqual(self._table().item(1, 5).text(), "候选 1")

    def test_search_and_toggles_filter_rows(self):
        self._load(
            scraped_row("13K", "R0603", "R1"),
            scraped_row("4K7", "R0805", "R2"),
        )
        panel = self.page.panel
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
        self.assertEqual(self._table().rowCount(), 1)
        self.assertEqual(self._table().item(0, 0).text(), "R1")

    def test_slot_cell_has_checkbox_and_candidate_is_clickable(self):
        self._load(
            scraped_row("4K7", "R0805", "R2"),
        )
        # 库存里只有 0603 的 4K7：正常匹配不上，给一条候选
        cell = self._table().cellWidget(0, wp.SLOT_COL)
        self.assertEqual(cell.findChildren(QCheckBox)[0].text(), "已焊")
        cand = self._table().cellWidget(0, wp.SLOT_COL)
        links = [w for w in cand.findChildren(wp._LinkLabel)]
        self.assertEqual(len(links), 1)
        self.assertIn("4K7", links[0].text())
        self.assertEqual(self._table().item(0, 5).text(), "候选 1")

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

    def _mouse(self, kind, pos: QPoint) -> QMouseEvent:
        viewport = self.page.panel.table.viewport()
        return QMouseEvent(
            kind,
            QPointF(pos),
            QPointF(viewport.mapToGlobal(pos)),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )

    def _enter(self, pos: QPoint) -> QEnterEvent:
        viewport = self.page.panel.table.viewport()
        global_pos = QPointF(viewport.mapToGlobal(pos))
        return QEnterEvent(QPointF(pos), global_pos, global_pos)

    def _hover(self, row: int = 0):
        """进入某一行的「元件」格；候选行和缩略图是下一拍补的，这里把事件跑完。"""
        panel = self.page.panel
        panel.eventFilter(
            panel.table.viewport(), self._enter(self._cell_point(row))
        )
        _app.processEvents()
        _app.processEvents()
        _app.processEvents()
        return panel

    def test_hover_component_cell_shows_compare_and_hides(self):
        self._load(scraped_row("13K", "R0603", "R1"))
        panel = self._hover()
        self.assertTrue(panel._tip_shown())
        self.assertEqual(panel._hover_row, 0)
        self.assertEqual(len(panel._tip.blocks), 1)
        block = panel._tip.blocks[0]
        self.assertTrue(block.matched)
        self.assertIn("13K", block.title_label.text())
        self.assertIn("库位 1 / 1", block.title_label.text())
        # 已匹配库位：标题行右侧恰好一张 120×68 小图
        thumbs = self._pixmap_labels(block)
        self.assertEqual(len(thumbs), 1)
        self.assertEqual(thumbs[0].size(), QSize(*wp.SMALL_THUMB))
        # 字段行都在，缺失值写 —
        self.assertEqual(
            [row.name for row in block.rows],
            ["位号", "用量", "型号", "参数", "封装", "耐压", "容差", "介质", "立创编号", "备注"],
        )
        for row in block.rows:
            self.assertTrue(row.need_text)
            self.assertTrue(row.cand_text)
        panel.eventFilter(panel.table.viewport(), QEvent(QEvent.Type.Leave))
        self.assertFalse(panel._tip_shown())
        self.assertEqual(panel._hover_row, -1)

    def test_hover_other_columns_does_not_show(self):
        self._load(scraped_row("13K", "R0603", "R1"))
        panel = self.page.panel
        viewport = panel.table.viewport()
        for col in (0, 3):
            panel.eventFilter(viewport, self._enter(self._cell_point(0, col)))
            _app.processEvents()
            self.assertFalse(panel._tip_shown(), f"第 {col} 列不该弹浮层")
        # 从元件格移到同一行的状态列：已经在显示就立刻收起
        self._hover(0)
        self.assertTrue(panel._tip_shown())
        panel.eventFilter(viewport, self._enter(self._cell_point(0, 3)))
        _app.processEvents()
        self.assertFalse(panel._tip_shown())

    def _block_text(self, block) -> str:
        parts = [block.title_label.text(), block.reason.text()]
        for row in block.rows:
            parts += [row.name, row.need_text, row.cand_text]
        return " ".join(parts)

    @staticmethod
    def _field(block, name: str):
        for row in block.rows:
            if row.name == name:
                return row
        raise AssertionError(f"对比表里没有「{name}」这一行")

    @staticmethod
    def _label_color(label) -> str:
        return label.palette().color(QPalette.ColorRole.WindowText).name()

    @staticmethod
    def _pixmap_labels(block) -> list:
        return [
            label
            for label in block.widget.findChildren(QLabel)
            if label.pixmap() is not None and not label.pixmap().isNull()
        ]

    def _hover_slot_line(self, row: int, line: int, near_right: bool = False):
        """把鼠标放到某一行库位格的某一行「文字」上（可指定文字末端 -1px）。"""
        panel = self.page.panel
        panel.grab()  # 无头下先把格子里的行布局跑出来
        _app.processEvents()
        cell = panel.table.cellWidget(row, wp.SLOT_COL)
        widget, slot, text = panel._cell_lines[row][line]
        top_left = widget.mapTo(cell, QPoint(0, 0))
        width = min(widget.width(), widget.fontMetrics().horizontalAdvance(text))
        x = top_left.x() + width // 2
        if near_right:
            x = top_left.x() + width - 1
        local = QPoint(x, top_left.y() + widget.height() // 2)
        pos = cell.mapTo(panel.table.viewport(), local)
        panel.eventFilter(panel.table.viewport(), self._enter(pos))
        for _ in range(3):
            _app.processEvents()
        return panel, slot

    def test_slot_cell_per_line_hover(self):
        # 3 个库位一行：鼠标落在第 1/2/3 行，库位图浮层分别显示那一个库位
        self.store.set_slot(self.box, 1, 0, "10K", 5, spec="0603")
        for name in ("温度计 18", "温度计 19"):
            extra = self.store.add_box(name, 1, 2, "", 1)
            self.store.set_slot(extra, 0, 0, "10K", 5, spec="0603")
        self.page._index_loaded = False
        self._load(scraped_row("10K", "R0603", "R1"))
        panel = self.page.panel
        self.assertEqual(len(panel._cell_lines[0]), 3)
        for line in range(3):
            panel, slot = self._hover_slot_line(0, line)
            self.assertTrue(panel._slotmap_shown())
            self.assertFalse(panel._tip_shown())
            self.assertEqual(panel._slotmap_slot.box_id, slot.box_id)
            self.assertIn(slot.box, panel._slotmap._title)
            self.assertIn(slot.label, panel._slotmap._title)

        # 第 2 行文字顶边 +1px：算第 2 个库位，不被上一行的 2px 容差抢走
        panel.grab()
        _app.processEvents()
        cell = panel.table.cellWidget(0, wp.SLOT_COL)
        widget, slot, text = panel._cell_lines[0][1]
        top_left = widget.mapTo(cell, QPoint(0, 0))
        width = min(widget.width(), widget.fontMetrics().horizontalAdvance(text))
        local = QPoint(top_left.x() + width // 2, top_left.y() + 1)
        pos = cell.mapTo(panel.table.viewport(), local)
        panel.eventFilter(panel.table.viewport(), self._enter(pos))
        for _ in range(3):
            _app.processEvents()
        self.assertEqual(panel._slotmap_slot.box_id, slot.box_id)

    def test_slot_text_hit_edges(self):
        # 只有压在文字上才触发：文字末端 -1px 弹，+3px 不弹；行首 -2px 容差
        self._load(scraped_row("13K", "R0603", "R1"))
        panel = self.page.panel
        panel.grab()
        _app.processEvents()
        viewport = panel.table.viewport()
        cell = panel.table.cellWidget(0, wp.SLOT_COL)
        widget, slot, text = panel._cell_lines[0][0]
        top_left = widget.mapTo(cell, QPoint(0, 0))
        width = min(widget.width(), widget.fontMetrics().horizontalAdvance(text))
        end_x = top_left.x() + width
        y = top_left.y() + widget.height() // 2

        def hover(x: int) -> None:
            local = QPoint(x, y)
            pos = cell.mapTo(viewport, local)
            global_pos = QPointF(viewport.mapToGlobal(pos))
            panel.eventFilter(
                viewport,
                QEnterEvent(QPointF(pos), global_pos, global_pos),
            )
            for _ in range(3):
                _app.processEvents()

        hover(end_x - 1)
        self.assertTrue(panel._slotmap_shown())
        hover(end_x + 3)
        self.assertFalse(panel._slotmap_shown())
        hover(top_left.x() - 2)
        self.assertTrue(panel._slotmap_shown())
        hover(top_left.x() - 3)
        self.assertFalse(panel._slotmap_shown())

    def test_tip_shows_all_fields(self):
        self._load(scraped_row("13K", "R0603", "R1"))
        panel = self._hover()
        block = panel._tip.blocks[0]
        names = [row.name for row in block.rows]
        for label in ("位号", "用量", "参数", "型号", "封装", "耐压", "立创编号", "备注"):
            self.assertIn(label, names)
        text = self._block_text(block)
        for label in ("库存", "理由", "13K", "R1", "0603"):
            self.assertIn(label, text)

    def test_small_thumb_is_120_by_68_fast(self):
        self._load(scraped_row("13K", "R0603", "R1"))
        panel = self._hover()
        block = panel._tip.blocks[0]
        thumbs = self._pixmap_labels(block)
        self.assertEqual(len(thumbs), 1)
        pixmap = thumbs[0].pixmap()
        self.assertEqual((pixmap.width(), pixmap.height()), wp.SMALL_THUMB)
        self.assertEqual(
            wp.THUMB_SCALE_MODE, Qt.TransformationMode.FastTransformation
        )

    def test_hover_latency_under_5ms(self):
        self._load(scraped_row("13K", "R0603", "R1"))
        panel = self.page.panel
        viewport = panel.table.viewport()
        enter = self._enter(self._cell_point(0))
        leave = QEvent(QEvent.Type.Leave)
        # 预热：第一次 show() 要建控件
        panel.eventFilter(viewport, enter)
        panel.eventFilter(viewport, leave)
        show_ms, hide_ms = [], []
        for _ in range(7):
            start = time.perf_counter()
            panel.eventFilter(viewport, enter)
            show_ms.append((time.perf_counter() - start) * 1000)
            self.assertTrue(panel._tip_shown())
            start = time.perf_counter()
            panel.eventFilter(viewport, leave)
            hide_ms.append((time.perf_counter() - start) * 1000)
            self.assertFalse(panel._tip_shown())
        self.assertLessEqual(sorted(show_ms)[len(show_ms) // 2], 5.0, show_ms)
        self.assertLessEqual(sorted(hide_ms)[len(hide_ms) // 2], 5.0, hide_ms)

    def test_hover_row_change_within_5_ms(self):
        self._load(
            scraped_row("13K", "R0603", "R1"),
            scraped_row("4K7", "R0603", "R2"),
            scraped_row("100R", "R0603", "R3"),
            scraped_row("200R", "R0603", "R4"),
            scraped_row("300R", "R0603", "R5"),
        )
        panel = self._hover(3)
        self.assertTrue(panel._tip_shown())
        start = time.perf_counter()
        panel.eventFilter(panel.table.viewport(), self._enter(self._cell_point(4)))
        cost = (time.perf_counter() - start) * 1000
        self.assertTrue(panel._tip_shown())
        self.assertEqual(panel._hover_row, 4)
        self.assertLessEqual(cost, 5.0, cost)

    def test_same_row_move_does_not_rerender(self):
        self._load(scraped_row("13K", "R0603", "R1"))
        panel = self._hover()
        renders = panel._thumb_renders
        blocks = list(panel._tip.blocks)
        left = panel.table.columnViewportPosition(wp.NAME_COL)
        for index in range(50):
            panel.eventFilter(
                panel.table.viewport(),
                self._mouse(QEvent.Type.MouseMove, QPoint(left + 9 + index % 8, 10)),
            )
        self.assertEqual(panel._thumb_renders, renders)
        self.assertEqual(panel._tip.blocks, blocks)
        self.assertTrue(panel._tip_shown())

    def test_thumb_cache_reused_when_coming_back(self):
        self._load(
            scraped_row("13K", "R0603", "R1"),
            scraped_row("4K7", "R0603", "R2"),
        )
        panel = self._hover(0)
        self.assertEqual(panel._thumb_renders, 1)
        self._hover(1)
        self.assertEqual(panel._thumb_renders, 2)
        self._hover(0)
        self.assertEqual(panel._thumb_renders, 2)  # 回到上一行只贴缓存

    def _add_chip_boxes(self, letters: str, specs: tuple[str, ...]) -> None:
        for index, letter in enumerate(letters):
            box = self.store.add_box(f"候选盒{letter}", 1, 2, "", 1)
            spec = specs[index] if index < len(specs) else "SOIC-8"
            self.store.set_slot(box, 0, 0, f"LM358{letter}", 5, spec=spec)

    def test_five_candidates_stacked_with_compare_tables(self):
        # 5 个候选：全部列成对比表，一行一块纵向排，型号不同整行标橙
        self._add_chip_boxes("ABCEF", ("SOIC-8", "SOIC-8", "SOIC-14", "", "SOIC-8"))
        self.page._index_loaded = False
        self._load(scraped_row("LM358X", "SOIC-8", "U1"))
        self.assertEqual(self._table().item(0, 5).text(), "候选 5")
        panel = self._hover()
        self.assertTrue(panel._tip_shown())
        blocks = panel._tip.blocks
        self.assertEqual(len(blocks), 5)
        for number, block in enumerate(blocks, start=1):
            self.assertFalse(block.matched)
            self.assertIsNone(block.thumb)
            self.assertEqual(len(block.rows), 10)
            self.assertIn(f"候选 {number} / 5", block.title_label.text())
            self.assertIn("型号相似", block.reason.text())
            self.assertEqual(self._pixmap_labels(block), [])  # 候选完全没有图
            self.assertTrue(self._field(block, "型号").diff)
        # 只有 SOIC-14 那一个封装不同
        self.assertEqual(sum(self._field(b, "封装").diff for b in blocks), 1)
        self.assertFalse(any(self._field(b, "参数").diff for b in blocks))
        self.assertFalse(any(self._field(b, "耐压").diff for b in blocks))
        # 整行标橙落在三个标签上，正常行字段名仍是弱化灰
        diff_row = self._field(blocks[0], "型号")
        for label in (diff_row.name_label, diff_row.need_label, diff_row.cand_label):
            self.assertEqual(self._label_color(label), "#c26a00")
        self.assertEqual(self._label_color(self._field(blocks[0], "位号").name_label), "#6b7280")
        # 纵向：x 不变、y 递增，不存在两块 y 相同
        ys = [b.widget.mapTo(panel._tip.body, QPoint(0, 0)).y() for b in blocks]
        xs = [b.widget.mapTo(panel._tip.body, QPoint(0, 0)).x() for b in blocks]
        self.assertEqual(len(set(xs)), 1)
        self.assertEqual(ys, sorted(ys))
        self.assertEqual(len(set(ys)), len(ys))
        self.assertEqual(panel._thumb_renders, 0)

    def test_compare_orange_only_for_model_and_package(self):
        # 型号不同、封装不同：只有这两行整行标橙，其余字段保持普通色
        self._add_chip_boxes("A", ("SOIC-14",))
        self.page._index_loaded = False
        self._load(scraped_row("LM358X", "SOIC-8", "U1"))
        panel = self._hover()
        block = panel._tip.blocks[0]
        self.assertTrue(self._field(block, "型号").diff)
        self.assertTrue(self._field(block, "封装").diff)
        for name in ("位号", "用量", "参数", "耐压", "容差", "介质", "立创编号", "备注"):
            self.assertFalse(self._field(block, name).diff, name)
        # 行属性和三个标签的文字色都可查
        for name in ("型号", "封装"):
            row = self._field(block, name)
            self.assertTrue(row.widget.property("diff"))
            for label in (row.name_label, row.need_label, row.cand_label):
                self.assertEqual(self._label_color(label), "#c26a00")
        plain = self._field(block, "位号")
        self.assertFalse(plain.widget.property("diff"))
        self.assertEqual(self._label_color(plain.name_label), "#6b7280")

    def test_candidate_has_no_picture_matched_has_one(self):
        self._add_chip_boxes("A", ("SOIC-8",))
        self.page._index_loaded = False
        self._load(
            scraped_row("13K", "R0603", "R1"),
            scraped_row("LM358X", "SOIC-8", "U1"),
        )
        panel = self._hover(0)
        matched = panel._tip.blocks[0]
        self.assertTrue(matched.matched)
        self.assertEqual(len(self._pixmap_labels(matched)), 1)
        panel.eventFilter(panel.table.viewport(), QEvent(QEvent.Type.Leave))
        panel = self._hover(1)
        block = panel._tip.blocks[0]
        self.assertFalse(block.matched)
        self.assertIsNone(block.thumb)
        self.assertEqual(self._pixmap_labels(block), [])
        self.assertEqual(
            [
                label
                for label in block.widget.findChildren(wp.QLabel)
                if label.pixmap() is not None and not label.pixmap().isNull()
            ],
            [],
        )

    def test_missing_values_show_dash(self):
        self._add_chip_boxes("A", ("SOIC-8",))
        self.page._index_loaded = False
        self._load(scraped_row("LM358X", "SOIC-8", "U1"))
        panel = self._hover()
        block = panel._tip.blocks[0]
        for name in ("立创编号", "备注", "容差", "介质"):
            row = self._field(block, name)
            self.assertEqual(row.need_text, "—", name)
            self.assertEqual(row.cand_text, "—", name)
        self.assertEqual(self._field(block, "位号").cand_text, "—")
        self.assertEqual(self._field(block, "用量").cand_text, "—")
        self.assertEqual(self._field(block, "耐压").cand_text, "—")
        for row in block.rows:
            self.assertTrue(row.need_text.strip())
            self.assertTrue(row.cand_text.strip())

    def test_twelve_candidates_all_listed_and_scrollable(self):
        self._add_chip_boxes(
            "ABCEFGHJKLMN",
            ("SOIC-8", "SOIC-8", "SOIC-14", "", "SOIC-8", "SOIC-8", "SOIC-14"),
        )
        self.page._index_loaded = False
        self._load(scraped_row("LM358X", "SOIC-8", "U1"))
        self.assertEqual(self._table().item(0, 5).text(), "候选 12")
        panel = self._hover()
        blocks = panel._tip.blocks
        self.assertEqual(len(blocks), 12)  # 不是 8 条
        self.assertEqual(len({len(b.rows) for b in blocks}), 1)
        self.assertEqual(len(blocks[0].rows), 10)
        cell = self._table().cellWidget(0, wp.SLOT_COL)
        links = cell.findChildren(wp._LinkLabel)
        self.assertEqual(len(links), 12)  # 12 个候选全部列出来，一行一个
        self.assertEqual(self._table().item(0, 5).text(), "候选 12")
        self.assertGreaterEqual(self._table().rowHeight(0), 13 * 16 + 8)
        # 无头下 grab() 强制跑一遍布局，滚动条范围才是真机上的值
        panel.grab()
        _app.processEvents()
        bar = panel._tip.scroll.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        bar.setValue(bar.maximum())
        last = blocks[-1].widget
        viewport = panel._tip.scroll.viewport()
        top = last.mapTo(viewport, QPoint(0, 0))
        self.assertGreaterEqual(top.y(), 0)
        self.assertLessEqual(top.y() + last.height(), viewport.height() + 2)

    def test_tip_width_fixed_and_height_capped(self):
        self._add_chip_boxes("ABCEF", ("SOIC-8",) * 5)
        self.page._index_loaded = False
        self._load(scraped_row("LM358X", "SOIC-8", "U1"))
        panel = self._hover()
        self.assertLessEqual(abs(panel._tip.width() - wp.TIP_WIDTH), 2)
        area = QGuiApplication.primaryScreen().availableGeometry()
        self.assertLessEqual(panel._tip.height(), int(area.height() * 0.6))

    def test_no_set_geometry_warnings(self):
        messages: list[str] = []
        previous = qInstallMessageHandler(lambda mode, ctx, msg: messages.append(msg))
        try:
            self._add_chip_boxes("ABCEF", ("SOIC-8",) * 5)
            self.page._index_loaded = False
            self._load(
                scraped_row("13K", "R0603", "R1"),
                scraped_row("4K7", "R0805", "R2"),
                scraped_row("LM358X", "SOIC-8", "U1"),
            )
            panel = self.page.panel
            for _ in range(10):
                for row in range(3):
                    self._hover(row)
                panel.eventFilter(panel.table.viewport(), QEvent(QEvent.Type.Leave))
        finally:
            qInstallMessageHandler(previous)
        self.assertEqual(
            [msg for msg in messages if "setGeometry" in msg], [], messages
        )

    def test_single_slot_row_uses_font_height(self):
        self._load(scraped_row("13K", "R0603", "R1"))
        self.assertGreaterEqual(self._table().rowHeight(0), 28)
        self.assertEqual(self._table().rowHeight(0), self.page.panel._row_height())

    def test_four_slots_all_listed_with_taller_row(self):
        # 4 个盒子都有 10K：4 个库位一个一行，不出现「等 N 个」
        self.store.set_slot(self.box, 1, 0, "10K", 5, spec="0603")
        for name in ("温度计 18", "温度计 19", "温度计 21"):
            extra = self.store.add_box(name, 1, 2, "", 1)
            self.store.set_slot(extra, 0, 0, "10K", 5, spec="0603")
        self.page._index_loaded = False
        self._load(scraped_row("10K", "R0603", "R1"))
        cell = self._table().cellWidget(0, wp.SLOT_COL)
        text = " ".join(w.text() for w in cell.findChildren(wp._PickLabel))
        for name in ("温度计 18", "温度计 19", "温度计 21", "A 盒"):
            self.assertIn(name, text)
        self.assertNotIn("等", text)
        self.assertEqual(len(cell.findChildren(QCheckBox)), 4)
        self.assertGreaterEqual(self._table().rowHeight(0), 4 * 16 + 8)

    def test_five_candidates_all_listed_in_cell(self):
        self._add_chip_boxes("ABCEF", ("SOIC-8",) * 5)
        self.page._index_loaded = False
        self._load(scraped_row("LM358X", "SOIC-8", "U1"))
        cell = self._table().cellWidget(0, wp.SLOT_COL)
        links = cell.findChildren(wp._LinkLabel)
        self.assertEqual(len(links), 5)  # 不再只放前 2 个
        self.assertEqual(self._table().item(0, 5).text(), "候选 5")
        self.assertGreaterEqual(self._table().rowHeight(0), 6 * 16 + 8)

    def test_multiple_slots_are_all_listed(self):
        slots = [slot for slot in self.store.search("") if slot.pn in ("13K", "4K7")]
        row = wp.WeldRow(top_refs=["R1"], value="13K", footprint="R0603", slots=slots)
        token = wp.WeldPage._row_token(row)
        panel = self.page.panel
        panel.set_mode("search")
        panel.set_data([(row, token)], {}, set())
        panel._show_row_tip(0, QPoint(10, 10))
        for _ in range(3):
            _app.processEvents()
        self.assertIn("库位 1 / 2", panel._tip.blocks[0].title_label.text())
        self.assertEqual(len(panel._tip.blocks), 2)
        self.assertIn("库位 2 / 2", panel._tip.blocks[1].title_label.text())
        for block in panel._tip.blocks:
            self.assertTrue(block.matched)
            self.assertEqual(len(self._pixmap_labels(block)), 1)
        self.assertEqual(self._table().item(0, 5).text(), "冲突")

    def test_diff_marks_only_when_fields_differ(self):
        slot = next(item for item in self.store.search("") if item.pn == "4K7")
        same = wp.WeldRow(value="4K7", footprint="R0603")
        self.assertEqual(wp._diff_marks(same, slot), set())
        other_pkg = wp.WeldRow(value="4K7", footprint="R0805")
        self.assertIn("spec", wp._diff_marks(other_pkg, slot))
        cap = wp.WeldRow(value="22uF", footprint="C0603")
        self.assertIn("voltage", wp._diff_marks(cap, slot))

    def test_wheel_and_keypress_hide_tip(self):
        self._load(scraped_row("13K", "R0603", "R1"))
        panel = self._hover()
        panel.eventFilter(panel.table.viewport(), QEvent(QEvent.Type.Wheel))
        self.assertFalse(panel._tip_shown())
        panel = self._hover()
        panel.eventFilter(panel.table, QEvent(QEvent.Type.KeyPress))
        self.assertFalse(panel._tip_shown())

    def test_tip_stays_when_pointer_moves_onto_it(self):
        self._load(scraped_row("13K", "R0603", "R1"))
        panel = self._hover()
        # 光标挪到浮层上：离开源单元格不算收起
        panel._cursor_pos = lambda: panel._tip.mapToGlobal(panel._tip.rect().center())
        panel.eventFilter(panel.table.viewport(), QEvent(QEvent.Type.Leave))
        self.assertTrue(panel._tip_shown())
        # 光标离开浮层、也不在源单元格上：收起
        panel._cursor_pos = lambda: QPoint(-5000, -5000)
        panel._tip.leaveEvent(QEvent(QEvent.Type.Leave))
        self.assertFalse(panel._tip_shown())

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

