"""电脑端：推荐 / 搜索模式、推荐卡、第二次点击行内展开、库位图浮层。"""

from __future__ import annotations

try:  # 无头 + 禁弹窗
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QSettings, Qt
from PySide6.QtGui import QEnterEvent, QKeyEvent, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QHeaderView

from stockloc.store import Store
from stockloc.ui import weld_page as wp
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


class PcModesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self._settings = QSettings("stockloc", "weld")
        self._old_scale = self._settings.value("ui_scale", None)
        self._old_main_cols = self._settings.value("cols/main", None)
        self._old_inline_cols = self._settings.value("cols/inline", None)
        self._old_card_cols = self._settings.value("cols/card", None)
        self._old_board_cols = self._settings.value("cols/board", None)
        self._settings.remove("cols/main")
        self._settings.remove("cols/inline")
        self._settings.remove("cols/card")
        self._settings.remove("cols/board")
        self.store = Store(Path(self.tmp.name) / "modes.db")
        self.boxes = {}
        for name, qty in (("温度计 18", 5), ("温度计 19", 4), ("温度计 21", 3)):
            box = self.store.add_box(name, 2, 2, "", 1)
            self.store.set_slot(
                box, 0, 0, "13K", qty, spec="0603", voltage="50V", note="±10%"
            )
            self.boxes[name] = box
        candidate = self.store.add_box("电阻 2-24", 1, 2, "", 1)
        self.store.set_slot(candidate, 0, 0, "4K7", 8, spec="0603")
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
                    ],
                }
            ]
        )
        self.page._index_loaded = False
        self.page._match_rows()
        self.page._ensure_board()
        self.page._refresh_panel()
        self.row = self.page._rows[0]
        self.token = WeldPage._row_token(self.row)
        self.other_token = WeldPage._row_token(self.page._rows[1])
        self.page.panel.grab()
        _app.processEvents()

    def tearDown(self) -> None:
        if self._old_scale is None:
            self._settings.remove("ui_scale")
        else:
            self._settings.setValue("ui_scale", self._old_scale)
        if self._old_main_cols is None:
            self._settings.remove("cols/main")
        else:
            self._settings.setValue("cols/main", self._old_main_cols)
        if self._old_inline_cols is None:
            self._settings.remove("cols/inline")
        else:
            self._settings.setValue("cols/inline", self._old_inline_cols)
        if self._old_card_cols is None:
            self._settings.remove("cols/card")
        else:
            self._settings.setValue("cols/card", self._old_card_cols)
        if self._old_board_cols is None:
            self._settings.remove("cols/board")
        else:
            self._settings.setValue("cols/board", self._old_board_cols)
        self.page.close()
        self.page.deleteLater()
        _app.processEvents()
        self.store.conn.close()
        self.tmp.cleanup()

    # ---- 1. 模式与推荐卡 ----
    def test_modes_and_recommend_card(self) -> None:
        panel = self.page.panel
        self.assertEqual(panel.mode(), "recommend")
        self.assertTrue(panel.segment.buttons["recommend"].isChecked())
        self.assertTrue(panel.recommend.isVisibleTo(panel))
        self.assertFalse(panel.filters_widget.isVisibleTo(panel))
        self.assertEqual(panel.recommend.value.text(), "13K")
        self.assertEqual(panel.recommend.count.text(), "3 颗")
        self.assertIn("R0603", panel.recommend.spec.text())
        self.assertEqual(panel.recommend.table.rowCount(), 4)
        headers = [
            panel.recommend.table.horizontalHeaderItem(i).text()
            for i in range(6)
        ]
        self.assertEqual(headers, ["库位", "阻值", "耐压", "封装", "精度", "库存"])
        self.assertEqual(
            panel.recommend.table.item(0, 5).text(), "3 颗"
        )
        self.assertIn("扣 3 个并标记这组已焊", panel.recommend.primary.text())
        active = [
            panel.recommend.table.item(r, 0).data(Qt.ItemDataRole.UserRole)
            for r in range(1, 4)
        ]
        self.assertEqual(active.count("active"), 1)
        panel.set_mode("search")
        _app.processEvents()
        self.assertEqual(panel.mode(), "search")
        self.assertTrue(panel.table.isVisibleTo(panel))
        self.assertTrue(panel.filters_widget.isVisibleTo(panel))
        self.assertEqual(panel.table.columnCount(), 5)
        self.assertEqual(
            [panel.table.horizontalHeaderItem(i).text() for i in range(5)],
            ["位号", "参数 · 型号", "封装", "用量", "状态"],
        )

    # ---- 2. 单击选中 / 再点展开 / 改库位 / 收起 ----
    def test_first_click_selects_second_click_expands(self) -> None:
        panel = self.page.panel
        panel.set_mode("search")
        calls: list[str] = []
        panel.rowFocus.connect(calls.append)

        panel._cell_clicked(0, 0)
        _app.processEvents()
        self.assertEqual(calls, [self.token])
        self.assertEqual(panel.table.currentRow(), 0)
        self.assertEqual(panel._expanded_shown, -1)

        # 第一次点击后面板会回选 3D；轮询里 BOM 没选中时还会持续回传空 ref。
        # 这些程序性回选/空轮询不能清掉「这一行点过一次」的状态，否则永远展不开。
        panel._select_token(self.token)
        self.page._consume_pick({"ref": "", "t": 1.0})
        self.page._consume_pick({"ref": "", "t": 2.0})
        self.assertEqual(panel._click_token, self.token)

        panel._cell_clicked(0, 0)
        QTest.qWait(220)
        # 第二次点击仍要重新发一次 3D 聚焦；同时按普通行为展开。
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[-1], self.token)
        self.assertEqual(panel._expanded_shown, 0)
        self.assertEqual(panel.table.rowCount(), 3)
        inline = panel._inline_table
        self.assertIsNotNone(inline)
        self.assertEqual(inline.rowCount(), 4)
        self.assertEqual(inline.columnCount(), 6)
        self.assertEqual(
            [inline.horizontalHeaderItem(i).text() for i in range(6)],
            ["库位", "阻值", "耐压", "封装", "精度", "库存"],
        )
        for col in range(6):
            self.assertGreaterEqual(inline.columnWidth(col), 40, col)
        self.assertEqual(inline.item(0, 5).text(), "3 颗")
        # 默认活动库位是第一个（第 1 行）
        self.assertEqual(inline.item(1, 0).data(Qt.ItemDataRole.UserRole), "active")
        # 库位行切换：活动库位变、面板不收起、3D 不再调用
        inline.cellClicked.emit(2, 0)
        for _ in range(4):
            _app.processEvents()
        self.assertEqual(
            self.page._active[self.token],
            (self.boxes["温度计 19"], 0, 0),
        )
        self.assertEqual(panel._expanded_shown, 0)
        # 主行第二次点击已经再聚焦一次；展开表里的库位行切换不再发 3D。
        self.assertEqual(len(calls), 2)
        inline = panel._inline_table
        self.assertEqual(inline.item(2, 0).data(Qt.ItemDataRole.UserRole), "active")

        # 点另一行：收起旧行、选中新行、仍不自动展开
        panel._cell_clicked(2, 0)
        _app.processEvents()
        self.assertEqual(panel._expanded_shown, -1)
        self.assertEqual(panel.table.currentRow(), 1)
        self.assertEqual(calls[-1], self.other_token)

        # 同一时刻只有一个展开；第二次点新行才展开
        panel._cell_clicked(0, 0)
        panel._cell_clicked(0, 0)
        QTest.qWait(200)
        self.assertEqual(panel._expanded_shown, 0)
        panel._cell_clicked(2, 0)  # 展开行占掉 1，第二个数据行在 2
        self.assertEqual(panel._expanded_shown, -1)
        panel._cell_clicked(1, 0)
        QTest.qWait(200)
        self.assertEqual(panel._expanded_shown, 1)
        self.assertEqual(panel.table.rowCount(), 3)

        # Esc 收起
        QApplication.sendEvent(
            panel.table,
            QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier),
        )
        QTest.qWait(200)
        self.assertEqual(panel._expanded_shown, -1)
        self.assertEqual(panel.table.rowCount(), 2)

    # ---- 3. 库位图浮层 ----
    def test_scale_options_and_no_horizontal_scroll(self) -> None:
        panel = self.page.panel
        panel.set_mode("search")
        panel.resize(765, 700)
        _app.processEvents()
        self.assertGreaterEqual(panel.minimumWidth(), 520)
        self.assertGreaterEqual(panel._row_height(), 28)
        self.assertEqual(
            panel.table.horizontalScrollBarPolicy(),
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff,
        )
        for index in (0, 1, 2):
            panel.scale.setCurrentIndex(index)
            _app.processEvents()
            self.assertGreaterEqual(panel._row_height(), 28)
            self.assertGreaterEqual(panel.minimumWidth(), 520)
            self.assertEqual(
            panel.table.horizontalScrollBarPolicy(),
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff,
        )

    def test_main_menu_bar_is_untouched(self) -> None:
        from stockloc.dav.config import DavSettings
        from stockloc.main_window import MainWindow

        settings = QSettings("stockloc", "weld")
        old_html = settings.value("html", None)
        settings.setValue("html", "")
        mobile_settings = QSettings("stockloc", "mobile")
        old_mobile = mobile_settings.value("enabled", None)
        mobile_settings.setValue("enabled", False)
        mobile_settings.sync()
        # local_only：别让延迟到 processEvents 才跑的自动同步起后台线程，
        # 那条线程自己开一条 sqlite 连接，临时目录就删不掉了。
        win = MainWindow(self.store, DavSettings(local_only=True))
        try:
            win.show()
            # 顶栏改成胶囊导航后，老的「文件 盒子 设置 帮助」菜单栏收起来了：
            # 菜单项一条没少，全在右上角「⋯」里；菜单栏本身留着但不再挂菜单。
            bar = win.menuBar()
            self.assertIsNotNone(bar)
            self.assertFalse(bar.isVisible())
            self.assertEqual([action.text() for action in bar.actions()], [])
            more = win.more_btn.menu()
            self.assertIsNotNone(more)
            self.assertEqual(
                [action.text() for action in more.actions() if action.text()],
                [
                    "新建盒子…",
                    "打开数据文件夹",
                    "导出库存 CSV…",
                    "打开设置",
                    "使用说明",
                    "引导教程（按操作顺序）",
                    "退出",
                ],
            )
            # 焊接页自己的工具条在页面里，不在菜单栏上
            self.assertIs(win.weld, win.tabs.widget(win.tabs.indexOf(win.weld)))
            self.assertNotIn(win.weld.panel, bar.findChildren(type(win.weld.panel)))
        finally:
            win.close()
            win.deleteLater()
            _app.processEvents()
            if old_html is None:
                settings.remove("html")
            else:
                settings.setValue("html", old_html)
            if old_mobile is None:
                mobile_settings.remove("enabled")
            else:
                mobile_settings.setValue("enabled", old_mobile)
            mobile_settings.sync()

    # ---- 5. 推荐卡前后组 / 最近 10 组 ----
    def test_recommend_nav_and_recent(self) -> None:
        panel = self.page.panel
        card = panel.recommend
        self.assertEqual(card.value.text(), "13K")
        self.assertFalse(card.prev_btn.isEnabled())
        self.assertTrue(card.next_btn.isEnabled())
        self.assertFalse(hasattr(card, "skip_btn"))
        self.assertFalse(hasattr(panel, "footer_hint"))
        bottom_nav = card.layout().itemAt(card.layout().count() - 1).layout()
        self.assertIsNotNone(bottom_nav)
        self.assertIs(bottom_nav.itemAt(0).widget(), card.prev_btn)
        self.assertIs(bottom_nav.itemAt(2).widget(), card.next_btn)
        calls: list[str] = []
        panel.rowFocus.connect(calls.append)
        card.next_btn.click()
        _app.processEvents()
        self.assertEqual(panel._recommend_token, self.other_token)
        self.assertEqual(card.value.text(), "4K7")
        self.assertIn(self.other_token, calls)
        card.prev_btn.click()
        _app.processEvents()
        self.assertEqual(panel._recommend_token, self.token)
        self.assertEqual(card.value.text(), "13K")
        self.assertIn(self.token, calls)
        # 标题下拉：最近两组直接跳
        menu = panel._build_recent_menu()
        texts = [action.text() for action in menu.actions()]
        self.assertEqual(len(texts), 2)
        self.assertTrue(any("13K" in text for text in texts))
        self.assertTrue(any("4K7" in text for text in texts))
        panel._jump_recommend(self.other_token)
        _app.processEvents()
        self.assertEqual(panel._recommend_token, self.other_token)
        # 最近记录封顶 10
        for index in range(12):
            panel._remember_recommend(f"extra-{index}")
        self.assertEqual(len(panel._recent_tokens), 10)

    # ---- 6. 推荐卡六列 / 需求行值 / 窄卡不丢列 ----
    def test_recommend_board_columns_can_be_dragged(self) -> None:
        panel = self.page.panel
        panel._select_category("top")
        _app.processEvents()
        table = panel.board.table
        header = table.horizontalHeader()
        for col in range(table.columnCount()):
            self.assertEqual(
                header.sectionResizeMode(col),
                QHeaderView.ResizeMode.Interactive,
            )
        self.assertEqual(
            table.horizontalScrollBarPolicy(),
            Qt.ScrollBarPolicy.ScrollBarAsNeeded,
        )
        self.assertEqual(
            sum(table.columnWidth(col) for col in range(table.columnCount())),
            table.viewport().width(),
        )
        old_width = table.columnWidth(wp.NAME_COL)
        x = header.sectionViewportPosition(wp.NAME_COL) + old_width - 1
        y = header.height() // 2
        QTest.mousePress(header.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(x, y))
        QTest.mouseMove(header.viewport(), QPoint(x + 35, y), 100)
        QTest.mouseRelease(
            header.viewport(),
            Qt.MouseButton.LeftButton,
            pos=QPoint(x + 35, y),
        )
        _app.processEvents()
        self.assertEqual(table.columnWidth(wp.NAME_COL), old_width + 35)
        saved = self._settings.value("cols/board")
        self.assertEqual(int(saved[wp.NAME_COL]), old_width + 35)
        restored = wp._RecommendBoard()
        self.assertEqual(restored.table.columnWidth(wp.NAME_COL), old_width + 35)
        restored.deleteLater()

    def test_card_table_six_columns_and_demand_values(self) -> None:
        panel = self.page.panel
        table = panel.recommend.table
        self.assertEqual(table.columnCount(), 6)
        self.assertEqual(
            sum(table.columnWidth(col) for col in range(6)),
            table.viewport().width(),
        )
        table.resize(300, table.height())
        _app.processEvents()
        for col in range(6):
            self.assertGreaterEqual(table.columnWidth(col), 40, col)
            self.assertFalse(table.isColumnHidden(col), col)
        self.assertEqual(
            table.horizontalScrollBarPolicy(),
            Qt.ScrollBarPolicy.ScrollBarAsNeeded,
        )
        self.assertGreater(table.horizontalScrollBar().maximum(), 0)
        values = [table.item(0, col).text() for col in range(1, 6)]
        self.assertEqual(values[0], "13K")
        self.assertTrue(all(value and value != "—" for value in values), values)
        self.assertEqual(values[4], "3 颗")
        self.assertIn("50V", values)
        self.assertIn("±10%", values)

    # ---- 7. 浮层不闪：目标/连接带/浮层并集 + 150ms 宽限 ----
    # ---- 3. 主清单 5 列，库位只在展开表；候选行不扣库存 ----
    def test_compact_rows_and_candidates_in_inline_table(self) -> None:
        panel = self.page.panel
        panel.set_mode("search")
        _app.processEvents()
        table = panel.table
        self.assertEqual(table.columnCount(), 5)
        self.assertEqual(
            [table.horizontalHeaderItem(i).text() for i in range(5)],
            ["位号", "参数 · 型号", "封装", "用量", "状态"],
        )
        for row in range(table.rowCount()):
            texts = [table.item(row, col).text() for col in range(5)]
            self.assertNotIn("温度计", " ".join(texts))
            self.assertNotIn("电阻 2-24", " ".join(texts))
        self.assertEqual(table.item(0, 4).text(), "冲突")
        self.assertEqual(table.item(1, 4).text(), "候选 1")

        # 13K：需求 + 3 个匹配库位
        panel._cell_clicked(0, 0)
        panel._cell_clicked(0, 0)
        QTest.qWait(220)
        inline = panel._inline_table
        self.assertIsNotNone(inline)
        self.assertEqual(inline.rowCount(), 4)
        self.assertEqual(inline.item(0, 0).text(), "需求")
        self.assertEqual(inline.item(0, 5).text(), "3 颗")
        self.assertEqual(inline.item(2, 0).data(Qt.ItemDataRole.UserRole), None)
        inline.cellClicked.emit(2, 0)
        for _ in range(4):
            _app.processEvents()
        self.assertEqual(
            self.page._active[self.token],
            (self.row.slots[1].box_id, self.row.slots[1].row, self.row.slots[1].col),
        )

        # 4K7：需求 + 0 个匹配 + 1 个候选；候选有灰色标签和理由
        panel._cell_clicked(2, 0)
        _app.processEvents()
        panel._cell_clicked(1, 0)
        QTest.qWait(220)
        inline = panel._inline_table
        self.assertIsNotNone(inline)
        self.assertEqual(inline.rowCount(), 2)
        self.assertEqual(inline.item(0, 0).text(), "需求")
        self.assertEqual(inline.item(1, 0).data(Qt.ItemDataRole.UserRole), "candidate")
        tag = inline.cellWidget(1, 0).findChild(wp.QLabel, "weldCandidateTag")
        self.assertIsNotNone(tag)
        self.assertEqual(tag.text(), "候选")
        self.assertTrue(
            inline.cellWidget(1, 0).findChild(wp.QLabel, "weldCandidateWhy") is not None
        )

        candidate = self.page._rows[1].suggestions[0][0]
        state = self.store.slot_state(candidate.box_id, candidate.row, candidate.col)
        before = None if state is None else state["qty"]
        inline.cellClicked.emit(1, 0)
        for _ in range(4):
            _app.processEvents()
        after = self.store.slot_state(candidate.box_id, candidate.row, candidate.col)
        self.assertEqual(None if after is None else after["qty"], before)
        self.assertFalse(self.page._solder_state)
        button = panel._inline.findChild(wp.QPushButton, "weldInlineConfirm")
        self.assertIsNotNone(button)
        self.assertFalse(button.isEnabled())
        self.assertEqual(button.toolTip(), "候选库位不能直接扣，请先确认")

    # ---- 4. 库位图只由展开表「库位」列的实际文字触发 ----
    def test_slotmap_only_on_inline_slot_text(self) -> None:
        panel = self.page.panel
        panel.set_mode("search")
        _app.processEvents()
        panel._cell_clicked(0, 0)
        panel._cell_clicked(0, 0)
        QTest.qWait(220)
        inline = panel._inline_table
        self.assertIsNotNone(inline)
        self.assertFalse(panel._slotmap_shown())
        index = inline.model().index(1, 0)
        text = inline.slot_text_rect(index)
        self.assertFalse(text.isNull())
        target_global = QRect(
            inline.viewport().mapToGlobal(text.topLeft()), text.size()
        )

        def move(x: int, row: int = 1, col: int = 0) -> None:
            if col == 0:
                base = inline.slot_text_rect(inline.model().index(row, 0))
                pos = QPoint(base.left() + x, base.center().y())
            else:
                base = inline.visualRect(inline.model().index(row, col))
                pos = base.center()
            gp = inline.viewport().mapToGlobal(pos)
            panel._cursor_pos = lambda p=gp: p
            event = QMouseEvent(
                QEvent.Type.MouseMove,
                QPointF(pos),
                QPointF(gp),
                Qt.MouseButton.NoButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            )
            inline.mouseMoveEvent(event)
            for _ in range(3):
                _app.processEvents()

        # 文字末尾 +3px：不弹（先测，避免浮层已打开）
        move(text.width() + 3)
        self.assertFalse(panel._slotmap_shown())
        # -1px：弹，内容是该库位
        move(text.width() - 1)
        self.assertTrue(panel._slotmap_shown())
        self.assertEqual(panel._slotmap._slot.box_id, self.row.slots[0].box_id)
        self.assertIn(self.row.slots[0].box, panel._slotmap._title)
        self.assertIn(self.row.slots[0].label, panel._slotmap._title)
        # 同一时刻最多一个浮层
        self.assertEqual(len(panel.findChildren(wp._SlotMapTip)), 1)
        # 贴住文字右侧
        map_global = panel._slotmap.mapToGlobal(QPoint(0, 0))
        self.assertLessEqual(abs(map_global.x() - (target_global.right() + 1)), 12)

        # 阻值列：不弹（先收起已有浮层，避免光标只是落在浮层上）
        panel._clear_hover()
        move(0, 1, 1)
        self.assertFalse(panel._slotmap_shown())
        # 同一格右侧空白：不弹
        panel._clear_hover()
        move(text.width() + 3)
        self.assertFalse(panel._slotmap_shown())
        # 需求行：不弹
        panel._clear_hover()
        move(4, 0, 0)
        self.assertFalse(panel._slotmap_shown())

    # ---- 5. 列宽可拖动、可记忆、不影响展开/选中 ----
    def test_columns_interactive_persist_and_do_not_expand(self) -> None:
        panel = self.page.panel
        panel.set_mode("search")
        _app.processEvents()
        table = panel.table
        header = table.horizontalHeader()
        for col in range(5):
            self.assertEqual(
                header.sectionResizeMode(col), QHeaderView.ResizeMode.Interactive
            )
            self.assertGreaterEqual(table.columnWidth(col), wp.MAIN_COL_MIN[col])
        panel._cell_clicked(0, 0)
        _app.processEvents()
        selected = table.currentRow()
        expanded = panel._expanded_shown
        header.resizeSection(1, 260)
        _app.processEvents()
        self.assertEqual(table.columnWidth(1), 260)
        self.assertEqual(table.currentRow(), selected)
        self.assertEqual(panel._expanded_shown, expanded)
        saved = self._settings.value("cols/main")
        self.assertIsNotNone(saved)
        self.assertEqual(int(saved[1]), 260)

        # 新页面重启后仍是拖过的宽度
        page = WeldPage(self.store)
        try:
            page._rows = rows_from_scraped(
                [
                    {
                        "headers": HEADERS,
                        "rows": [
                            scraped("13K", "R0603", "R1, R2, R3", 3),
                            scraped("4K7", "R0805", "R9", 1),
                        ],
                    }
                ]
            )
            page._index_loaded = False
            page._match_rows()
            page._ensure_board()
            page._refresh_panel()
            self.assertEqual(page.panel.table.columnWidth(1), 260)
        finally:
            page.close()
            page.deleteLater()
            _app.processEvents()

        # 展开表：默认宽度 / 全部 Interactive / 记忆
        panel._cell_clicked(0, 0)
        QTest.qWait(220)
        inline = panel._inline_table
        self.assertIsNotNone(inline)
        ih = inline.horizontalHeader()
        for col in range(6):
            self.assertEqual(
                ih.sectionResizeMode(col), QHeaderView.ResizeMode.Interactive
            )
            self.assertGreaterEqual(inline.columnWidth(col), 60)
        self.assertEqual(
            [inline.columnWidth(col) for col in range(6)],
            [200, 160, 70, 110, 70, 60],
        )
        expanded = panel._expanded_shown
        selected = panel.table.currentRow()
        ih.resizeSection(1, 190)
        _app.processEvents()
        self.assertEqual(inline.columnWidth(1), 190)
        self.assertEqual(panel._expanded_shown, expanded)
        self.assertEqual(panel.table.currentRow(), selected)
        saved_inline = self._settings.value("cols/inline")
        self.assertEqual(int(saved_inline[1]), 190)

        # 收起再展开：新的展开表沿用保存的宽度
        panel._collapse_inline(animate=False)
        _app.processEvents()
        panel._cell_clicked(0, 0)
        QTest.qWait(220)
        inline = panel._inline_table
        self.assertEqual(inline.columnWidth(1), 190)

    # ---- 6. 长型号默认不截断，truncate 时 tooltip 能看到完整值 ----
    def test_long_model_and_footprint_tooltips(self) -> None:
        rows = rows_from_scraped(
            [
                {
                    "headers": HEADERS,
                    "rows": [scraped("HT7333-A", "SOT-89-3", "U1", 1)],
                }
            ]
        )
        page = WeldPage(self.store)
        try:
            page._rows = rows
            page._index_loaded = False
            page._match_rows()
            page._ensure_board()
            page._refresh_panel()
            panel = page.panel
            panel.set_mode("search")
            _app.processEvents()
            table = panel.table
            name = table.item(0, 1)
            foot = table.item(0, 2)
            self.assertEqual(name.text(), "HT7333-A")
            self.assertEqual(name.toolTip(), "HT7333-A")
            self.assertEqual(foot.text(), "SOT-89-3")
            self.assertEqual(foot.toolTip(), "SOT-89-3")
            metrics = table.fontMetrics()
            self.assertGreaterEqual(
                table.columnWidth(1), metrics.horizontalAdvance("HT7333-A")
            )
            self.assertGreaterEqual(
                table.columnWidth(2), metrics.horizontalAdvance("SOT-89-3")
            )
        finally:
            page.close()
            page.deleteLater()
            _app.processEvents()

    def test_scale_factors_subprocess(self) -> None:
        script = r"""
import json, sys
sys.path.insert(0, r"%s")
from pathlib import Path
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QHeaderView
from stockloc.store import Store
from stockloc.ui import weld_page as wp
from stockloc.weld import WeldRow
app = QApplication([])
db = Path(r"%s") / "scale.db"
if db.exists(): db.unlink()
store = Store(db)
box = store.add_box("盒", 2, 2, "", 1)
store.set_slot(box, 0, 0, "13K", 5, spec="0603")
row = WeldRow(top_refs=["R1"], value="13K", footprint="R0603")
p = wp.WeldPanel(store)
p.resize(765, 700)
p.set_mode("search")
p.set_data([(row, "t")], {}, set())
p.grab()
print(json.dumps({"row": p._row_height(), "min": p.minimumWidth(),
                  "no_h": p.table.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff}))
store.conn.close()
""" % (
            r"F:\项目\元件存储",
            self.tmp.name.replace("\\", "\\\\"),
        )
        for factor in ("1", "1.25", "1.5", "2"):
            env = dict(
                __import__("os").environ,
                QT_SCALE_FACTOR=factor,
                QT_QPA_PLATFORM="offscreen",
            )
            out = subprocess.run(
                [sys.executable, "-c", script],
                capture_output=True,
                text=True,
                env=env,
                timeout=90,
            )
            self.assertEqual(out.returncode, 0, out.stderr[-800:])
            data = json.loads(out.stdout.strip().splitlines()[-1])
            self.assertGreaterEqual(data["row"], 28, factor)
            self.assertGreaterEqual(data["min"], 520, factor)
            self.assertTrue(data["no_h"], factor)


    # ---- 8. 展开区没有标题行；确认焊接扣减/恢复 ----
    def test_inline_confirm_button_deducts_and_restores(self) -> None:
        panel = self.page.panel
        panel.set_mode("search")
        _app.processEvents()
        panel._cell_clicked(0, 0)
        panel._cell_clicked(0, 0)
        QTest.qWait(220)
        inline = panel._inline_table
        self.assertIsNotNone(inline)
        self.assertIsNone(
            panel._inline.findChild(wp.QLabel, "weldInlineTitle")
        )
        self.assertIsNone(panel._inline.findChild(wp._LinkLabel, "weldInlineClose"))
        close = panel._inline.findChild(wp.QPushButton, "weldInlineIcon")
        self.assertIsNotNone(close)
        self.assertEqual(close.text(), "⌃")
        button = panel._inline.findChild(wp.QPushButton, "weldInlineConfirm")
        self.assertIsNotNone(button)
        self.assertEqual(button.text(), "确认焊接")
        self.assertTrue(button.isEnabled())
        self.assertEqual(inline.currentRow(), 1)
        slot = self.row.slots[0]
        state = self.store.slot_state(slot.box_id, slot.row, slot.col)
        before = state["qty"]
        button.click()
        QTest.qWait(500)
        state = self.store.slot_state(slot.box_id, slot.row, slot.col)
        self.assertEqual(state["qty"], before - self.row.usage)
        self.assertIn(self.token, self.page._welded)
        self.assertIsNone(panel._inline)
        self.assertIn(self.token, [tok for _row, tok in panel._shown])
        self.assertEqual(
            panel.table.item(0, wp.STATUS_COL).text(), "已焊"
        )

        panel._click_token = ""
        panel._cell_clicked(0, 0)
        panel._cell_clicked(0, 0)
        QTest.qWait(150)
        button = panel._inline_confirm
        self.assertIsNotNone(button)
        self.assertEqual(button.text(), "取消已焊并恢复库存")
        button.click()
        QTest.qWait(500)
        state = self.store.slot_state(slot.box_id, slot.row, slot.col)
        self.assertEqual(state["qty"], before)
        self.assertNotIn(self.token, self.page._welded)
        self.assertEqual(panel.table.rowCount(), 2)
        self.assertNotEqual(
            panel.table.item(0, wp.STATUS_COL).text(), "已焊"
        )

    def test_inline_candidate_only_disables_confirm(self) -> None:
        panel = self.page.panel
        panel.set_mode("search")
        _app.processEvents()
        panel._cell_clicked(1, 0)
        panel._cell_clicked(1, 0)
        QTest.qWait(220)
        inline = panel._inline_table
        button = panel._inline.findChild(wp.QPushButton, "weldInlineConfirm")
        self.assertIsNotNone(button)
        inline.cellClicked.emit(1, 0)
        _app.processEvents()
        self.assertFalse(button.isEnabled())
        self.assertEqual(button.toolTip(), "候选库位不能直接扣，请先确认")
        self.assertFalse(self.page._solder_state)

    def test_pending_row_matches_and_confirm_deducts(self) -> None:
        batch_id = self.store.create_pending_batch(
            "第一批", "入库页", [("13K-0603", 10)]
        )
        self.page._refresh_panel()
        panel = self.page.panel
        panel.set_mode("search")
        _app.processEvents()
        panel._cell_clicked(0, 0)
        panel._cell_clicked(0, 0)
        QTest.qWait(220)
        inline = panel._inline_table
        self.assertEqual(inline.rowCount(), 5)
        self.assertEqual(
            inline._row_kind(4), ("pending", 0)
        )
        tag = inline.cellWidget(4, 0).findChild(wp.QLabel, "weldPendingTag")
        self.assertIsNotNone(tag)
        self.assertEqual(tag.text(), "待入库 · 第一批")
        self.assertEqual(inline.item(4, 5).text(), "10")
        self.store.rename_pending_batch(batch_id, "改名后的批次")
        self.page._refresh_panel()
        inline = panel._inline_table
        tag = inline.cellWidget(4, 0).findChild(wp.QLabel, "weldPendingTag")
        self.assertEqual(tag.text(), "待入库 · 改名后的批次")
        inline.cellClicked.emit(4, 0)
        _app.processEvents()
        button = panel._inline.findChild(wp.QPushButton, "weldInlineConfirm")
        self.assertTrue(button.isEnabled())
        button.click()
        QTest.qWait(500)
        self.assertEqual(self.store.pending_qtys()["13K-0603"], 7)
        self.assertIn(self.token, self.page._welded)
        self.assertIn(self.token, self.page._pending_welds)
        self.assertIsNone(panel._inline)
        self.assertIn(self.token, [tok for _row, tok in panel._shown])

        panel._click_token = ""
        panel._cell_clicked(0, 0)
        panel._cell_clicked(0, 0)
        QTest.qWait(150)
        inline = panel._inline_table
        inline.cellClicked.emit(4, 0)
        _app.processEvents()
        button = panel._inline_confirm
        self.assertEqual(button.text(), "取消已焊并恢复库存")
        button.click()
        QTest.qWait(500)
        self.assertEqual(self.store.pending_qtys()["13K-0603"], 10)
        self.assertNotIn(self.token, self.page._welded)

    def test_recommend_card_pending_row_can_be_selected_and_deducted(self) -> None:
        self.store.create_pending_batch(
            "\u7b2c\u4e00\u6279", "\u5165\u5e93\u9875", [("13K-0603", 10)]
        )
        self.page._refresh_panel()
        card = self.page.panel.recommend
        table = card.table
        pending_row = next(
            row
            for row in range(1, table.rowCount())
            if table._row_kind(row)[0] == "pending"
        )
        pending = table.cellWidget(pending_row, 0)
        self.assertIsNotNone(pending)
        QTest.mouseClick(pending, Qt.MouseButton.LeftButton)
        _app.processEvents()
        self.assertEqual(table.selected_kind(), "pending")
        self.assertTrue(pending.property("selected"))
        self.assertEqual(table.selected_pending()["pn"], "13K-0603")
        card.primary.click()
        QTest.qWait(500)
        self.assertEqual(self.store.pending_qtys()["13K-0603"], 7)
        self.assertIn(self.token, self.page._pending_welds)

    def test_pending_and_candidate_cell_widgets_are_clickable(self) -> None:
        self.store.create_pending_batch(
            "第一批", "入库页", [("13K-0603", 10)]
        )
        self.page._refresh_panel()
        panel = self.page.panel
        panel.set_mode("search")
        _app.processEvents()

        # 4K7：没有匹配库位，只有候选行；点候选格应选中它
        panel._cell_clicked(1, 0)
        panel._cell_clicked(1, 0)
        QTest.qWait(220)
        inline = panel._inline_table
        self.assertIsNotNone(inline)
        candidate = inline.cellWidget(1, 0)
        self.assertIsNotNone(candidate)
        QTest.mouseClick(candidate, Qt.MouseButton.LeftButton)
        _app.processEvents()
        self.assertEqual(inline.selected_kind(), "candidate")

        # 13K：点待入库格应像普通库位行一样选中，确认按钮可用
        panel._collapse_inline(animate=False)
        panel._cell_clicked(0, 0)
        panel._cell_clicked(0, 0)
        QTest.qWait(220)
        inline = panel._inline_table
        self.assertIsNotNone(inline)
        pending_row = inline.rowCount() - 1
        pending = inline.cellWidget(pending_row, 0)
        self.assertIsNotNone(pending)
        QTest.mouseClick(pending, Qt.MouseButton.LeftButton)
        _app.processEvents()
        self.assertEqual(inline.selected_kind(), "pending")
        button = panel._inline.findChild(wp.QPushButton, "weldInlineConfirm")
        self.assertTrue(button.isEnabled())

    # ---- 9. 推荐模式点空白不清高亮；搜索模式清一次 ----
    def test_recommend_blank_keeps_highlight_and_search_blank_clears(self) -> None:
        page = self.page
        page._web = object()
        calls: list[str] = []
        page._run_js = lambda script, callback=None: calls.append(script)
        page.panel.set_mode("recommend")
        page._last_pick_ref = "R1"
        page._picked_t = 0
        for tick in range(1, 4):
            page._consume_pick({"ref": "", "t": tick})
            page.panel._blank_clicked()
        self.assertEqual(calls, [])

        page.panel.set_mode("search")
        page._last_pick_ref = "R1"
        page._picked_t = 0
        page._consume_pick({"ref": "", "t": 10})
        self.assertEqual(len(calls), 1)
        self.assertIn("selected", calls[0].lower())
        calls.clear()
        page.panel._blank_clicked()
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
