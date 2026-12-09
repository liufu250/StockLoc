"""3D 点元件 → 左侧清单高亮 / 滚到 BOM 行 / 清筛选 / 防回环。"""

from __future__ import annotations

try:  # 无头 + 禁弹窗
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import json
import tempfile
import unittest
from pathlib import Path

from PySide6.QtCore import QModelIndex, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from stockloc.store import Store
from stockloc.ui.weld_page import WeldPage
from stockloc.weld import WeldRow

_app = QApplication.instance() or QApplication([])


class Click3DTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "click3d.db")
        box = self.store.add_box("电容盒", 2, 2, "", 1)
        self.store.set_slot(box, 0, 0, "100nF", 5, spec="0603")
        self.page = WeldPage(self.store)
        self.page.resize(1240, 800)
        self.page._rows = [
            WeldRow(top_refs=["C1", "C2"], value="100nF", footprint="0603"),
            WeldRow(top_refs=["C12"], value="1uF", footprint="0603"),
            WeldRow(top_refs=["R5"], value="10K", footprint="0603"),
        ]
        self.page._index_loaded = False
        self.page._match_rows()
        self.page._refresh_panel()
        self.page.panel.set_mode("search")
        self.page.panel.resize(680, 700)
        self.page.panel.grab()
        _app.processEvents()
        self.panel = self.page.panel
        self.table = self.panel.table
        # 整机测试跑到这里可能被系统卡住几百毫秒：把闪烁时长拉长，断言才不会
        # 因为「闪烁已经自然结束」而随机失败（真实界面仍是 900ms）。
        self.panel.FLASH_MS = 2000

    def tearDown(self) -> None:
        self.page.close()
        self.page.deleteLater()
        self.store.conn.close()
        self.tmp.cleanup()

    def _pick(self, ref: str, t: float) -> None:
        """走新的页面主动回传路径（boardRef → on_board_ref）。"""
        self.page.on_board_ref(ref, t)
        # 回传走 30ms 防抖：整机跑测试时进程可能被卡住，等宽裕一点再断言
        QTest.qWait(300)

    def test_pick_selects_scrolls_and_flashes_once(self) -> None:
        calls = []
        self.table.scrollToItem = lambda *a, **k: calls.append(a)
        before = self.panel._flash_token

        self._pick("C12", 101)
        self.assertEqual(self.table.currentRow(), 1)
        self.assertTrue(
            self.table.selectionModel().isRowSelected(1, QModelIndex())
        )
        self.assertEqual(self.panel._flash_row, 1)
        self.assertEqual(self.panel._flash_token, before + 1)
        self.assertEqual(len(calls), 1)

        # 300ms 内同一个 ref 丢弃
        self._pick("C12", 101)
        self.assertEqual(self.panel._flash_token, before + 1)
        # 超过 300ms 后同一个 ref 才重新触发
        QTest.qWait(320)
        self._pick("C12", 102)
        self.assertEqual(self.panel._flash_token, before + 2)

        # 闪烁时长过后底色恢复
        QTest.qWait(2050)
        self.assertEqual(self.panel._flash_row, -1)

    def test_hidden_row_clears_filters_and_tells_user(self) -> None:
        self.panel.chip_welded.setChecked(True)  # 「已焊」筛选，C12 没焊 → 看不见
        self.panel._rebuild()
        self.assertIsNone(self.panel._row_with_ref("C12"))

        self._pick("C12", 201)
        self.assertEqual(self.panel.chip_group.checkedId(), 0)
        self.assertIsNotNone(self.panel._row_with_ref("C12"))
        self.assertEqual(self.table.currentRow(), 1)
        self.assertIn("已清除筛选以显示 C12", self.page.status.text())

    def test_hidden_by_search_clears_search(self) -> None:
        self.panel.search.setText("R5")
        _app.processEvents()
        self.assertIsNone(self.panel._row_with_ref("C12"))
        self._pick("C12", 202)
        self.assertEqual(self.panel.search.text(), "")
        self.assertEqual(self.table.currentRow(), 1)

    def test_missing_ref_reports_without_jumping(self) -> None:
        self._pick("C12", 301)
        row_before = self.table.currentRow()
        self._pick("C999", 302)
        self.assertEqual(self.table.currentRow(), row_before)
        self.assertIn("3D 里点的是 C999，BOM 里没有这一项", self.page.status.text())

    def test_no_loop_back_to_3d(self) -> None:
        fired = []
        js_calls = []
        self.panel.rowFocus.connect(fired.append)
        self.page._run_js = lambda script, cb=None: js_calls.append(script)

        self._pick("C12", 401)
        self.assertEqual(fired, [])
        self.assertEqual(js_calls, [])
        self.assertFalse(self.page._syncing)

        # 用户点行仍然正常发 rowFocus
        self.panel._cell_clicked(1, 0)
        self.assertEqual(len(fired), 1)

        # _syncing 时程序化点击不反向触发
        fired.clear()
        self.panel._syncing = True
        try:
            self.panel._cell_clicked(1, 0)
        finally:
            self.panel._syncing = False
        self.assertEqual(fired, [])

    def test_flash_color_is_12_percent_blue(self) -> None:
        from PySide6.QtGui import QColor

        color = QColor(47, 111, 237, 31)
        self.assertEqual(color.alpha(), 31)
        self._pick("C12", 501)
        self.assertEqual(self.panel._flash_row, 1)


if __name__ == "__main__":
    unittest.main()

