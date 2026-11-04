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

from PySide6.QtCore import QEvent, QPoint, QPointF, QSettings, Qt
from PySide6.QtGui import QEnterEvent, QKeyEvent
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


class PcModesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self._settings = QSettings("stockloc", "weld")
        self._old_scale = self._settings.value("ui_scale", None)
        self.store = Store(Path(self.tmp.name) / "modes.db")
        self.boxes = {}
        for name, qty in (("温度计 18", 5), ("温度计 19", 4), ("温度计 21", 3)):
            box = self.store.add_box(name, 2, 2, "", 1)
            self.store.set_slot(box, 0, 0, "13K", qty, spec="0603")
            self.boxes[name] = box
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
        self.assertEqual(panel.table.columnCount(), 6)
        self.assertEqual(
            [panel.table.horizontalHeaderItem(i).text() for i in range(6)],
            ["位号", "参数 · 型号", "封装", "用量", "库位", "状态"],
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
        self.assertEqual(len(calls), 1, "第二次点击不应再调用 3D")
        self.assertEqual(panel._expanded_shown, 0)
        self.assertEqual(panel.table.rowCount(), 3)
        inline = panel._inline_table
        self.assertIsNotNone(inline)
        self.assertEqual(inline.rowCount(), 4)
        self.assertEqual(
            [inline.horizontalHeaderItem(i).text() for i in range(6)],
            ["库位", "阻值", "耐压", "封装", "精度", "库存"],
        )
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
        self.assertEqual(len(calls), 1)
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
    def test_slotmap_hover_and_mutual_exclusion(self) -> None:
        panel = self.page.panel
        panel.set_mode("search")
        panel.grab()
        _app.processEvents()
        cell = panel.table.cellWidget(0, 4)
        widget, slot, text = panel._cell_lines[0][0]
        top_left = widget.mapTo(cell, QPoint(0, 0))
        point = cell.mapTo(
            panel.table.viewport(),
            QPoint(top_left.x() + 4, top_left.y() + widget.height() // 2),
        )
        global_pos = panel.table.viewport().mapToGlobal(point)

        start = time.perf_counter()
        panel._hover_at(global_pos)
        show_ms = (time.perf_counter() - start) * 1000
        self.assertTrue(panel._slotmap_shown())
        self.assertFalse(panel._tip_shown())
        self.assertLessEqual(show_ms, 5.0, show_ms)

        # 换一行库位文字：内容直接换
        widget2, slot2, _text2 = panel._cell_lines[0][1]
        top_left2 = widget2.mapTo(cell, QPoint(0, 0))
        point2 = cell.mapTo(
            panel.table.viewport(),
            QPoint(top_left2.x() + 4, top_left2.y() + widget2.height() // 2),
        )
        panel._hover_at(panel.table.viewport().mapToGlobal(point2))
        self.assertEqual(panel._slotmap_slot.box_id, slot2.box_id)

        # 离开库位文字立刻收起
        blank = panel.table.viewport().mapToGlobal(QPoint(4, panel.table.viewport().height() - 4))
        start = time.perf_counter()
        panel._hover_at(blank)
        hide_ms = (time.perf_counter() - start) * 1000
        self.assertFalse(panel._slotmap_shown())
        self.assertLessEqual(hide_ms, 5.0, hide_ms)

        # 移到参数文字：对比表；两者不共存
        name_point = panel.table.viewport().mapToGlobal(
            QPoint(
                panel.table.columnViewportPosition(1) + 12,
                panel.table.rowViewportPosition(0)
                + panel.table.rowHeight(0) // 2,
            )
        )
        panel._hover_at(name_point)
        _app.processEvents()
        self.assertTrue(panel._tip_shown())
        self.assertFalse(panel._slotmap_shown())

    # ---- 4. 缩放 / 宽度 ----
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
        from stockloc.main_window import MainWindow

        settings = QSettings("stockloc", "weld")
        old_html = settings.value("html", None)
        settings.setValue("html", "")
        mobile_settings = QSettings("stockloc", "mobile")
        old_mobile = mobile_settings.value("enabled", None)
        mobile_settings.setValue("enabled", False)
        mobile_settings.sync()
        win = MainWindow(self.store)
        try:
            win.show()
            # 菜单栏在窗口显示后就应该在；这里不跑事件循环，避免触发会自动开手机服务
            bar = win.menuBar()
            self.assertIsNotNone(bar)
            self.assertTrue(bar.isVisible())
            self.assertEqual(
                [action.text() for action in bar.actions()],
                ["文件", "盒子", "设置", "帮助"],
            )
            # 焊接页自己的工具条在页面里，不在菜单栏上
            self.assertIs(win.weld, win.tabs.widget(5))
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

    def test_scale_factors_subprocess(self) -> None:
        script = r"""
import json, sys
sys.path.insert(0, r"%s")
from pathlib import Path
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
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


if __name__ == "__main__":
    unittest.main()
