try:  # 无头 + 禁弹窗（tests/support.py）：discover 与 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import tempfile
import unittest
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from stockloc.store import Store
from stockloc.ui import theme
from stockloc.ui.log_page import StockLogPage

_app = QApplication.instance() or QApplication([])


class LogPageBatchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "t.db")
        self.store.upsert_part("10K", "电阻", "0603", "个")
        self.box = self.store.add_box("PCB1", 12, 1)
        for row in range(12):
            self.store.set_slot(self.box, row, 0, "10K", 100)
        # 只留焊接扣减这一批，前面的建档记录不参与断言
        self.store.conn.execute("DELETE FROM stock_log")
        self.store.conn.commit()
        self.page = None

    def tearDown(self):
        if self.page is not None:
            self.page._timer.stop()
            self.page.close()
            self.page.deleteLater()
        self.store.conn.close()
        self.tmp.cleanup()

    # ---------------- 工具 ----------------
    def _weld(self, qtys=None):
        qtys = qtys or [97, 97, 97] + [98] * 9  # 3×−3 + 9×−2 = −27
        self.store.set_slot_qtys(
            [(self.box, row, 0, qty) for row, qty in enumerate(qtys)],
            action="焊接",
        )

    def _page(self) -> StockLogPage:
        self.page = StockLogPage(self.store)
        return self.page

    def _search(self, text: str) -> None:
        """直接刷新，不走 120ms 防抖定时器（测试里没有事件循环）。"""
        self.page.search.blockSignals(True)
        self.page.search.setText(text)
        self.page.search.blockSignals(False)
        self.page.refresh()

    def _details(self, item):
        return [item.child(i) for i in range(1, item.childCount())]

    # ---------------- 折叠 ----------------
    def test_twelve_deductions_fold_into_one_row(self):
        self._weld()
        page = self._page()
        self.assertEqual(page.tree.topLevelItemCount(), 1)
        text = page.tree.topLevelItem(0).text(0)
        self.assertIn("PCB1 · 一次焊接 12 处 · ", text)
        self.assertTrue(text.endswith("−27 个"))

    def test_details_are_built_only_when_expanded(self):
        self._weld()
        page = self._page()
        item = page.tree.topLevelItem(0)
        self.assertEqual(item.childCount(), 0)  # 默认折叠，明细没建

        item.setExpanded(True)
        self.assertEqual(item.childCount(), 13)  # 撤销行 + 12 条明细
        texts = [child.text(0) for child in self._details(item)]
        self.assertEqual(len(texts), 12)
        self.assertEqual(texts[0], "1 · 10K · PCB1 · −3")
        self.assertEqual(texts[3], "4 · 10K · PCB1 · −2")

    # ---------------- 整批撤销 ----------------
    def test_undo_restores_stock_and_writes_one_record(self):
        self._weld()
        page = self._page()
        item = page.tree.topLevelItem(0)
        item.setExpanded(True)
        holder = page.tree.itemWidget(item.child(0), 0)
        buttons = holder.findChildren(QPushButton)
        self.assertEqual([button.text() for button in buttons], ["撤销这一批"])

        page._confirm_undo = lambda vb, targets: True
        buttons[0].click()

        self.assertEqual(
            [self.store.slots(self.box)[(row, 0)].qty for row in range(12)],
            [100.0] * 12,
        )
        rows = self.store.stock_log()
        self.assertEqual(len(rows), 13)  # 12 条原记录 + 1 条合并撤销
        undo_rows = [row for row in rows if not row["undone"]]
        self.assertEqual(len(undo_rows), 1)
        self.assertEqual(undo_rows[0]["action"], "撤销「焊接」")
        self.assertEqual(len({row["batch"] for row in rows if row["undone"]}), 1)

        texts = [
            page.tree.topLevelItem(i).text(0)
            for i in range(page.tree.topLevelItemCount())
        ]
        self.assertTrue(any(text.endswith("已撤销") for text in texts))

    def test_second_undo_is_refused(self):
        self._weld()
        page = self._page()
        page._confirm_undo = lambda vb, targets: True
        vb = page.tree.topLevelItem(0).data(0, Qt.UserRole)
        page._undo_batch(vb)

        rows = self.store.stock_log()
        original = [row["id"] for row in rows if row["undone"]]
        self.assertEqual(len(original), 12)
        self.assertEqual(self.store.undo_stock_rows(original), (0, 0))
        self.assertEqual(len(self.store.stock_log()), 13)

        page.refresh()
        target = next(
            page.tree.topLevelItem(i)
            for i in range(page.tree.topLevelItemCount())
            if "已撤销" in page.tree.topLevelItem(i).text(0)
        )
        target.setExpanded(True)
        holder = page.tree.itemWidget(target.child(0), 0)
        self.assertEqual(holder.findChildren(QPushButton), [])
        self.assertIn(
            "已撤销",
            [label.text() for label in holder.findChildren(QLabel)],
        )

    # ---------------- 搜索 / 筛选 ----------------
    def test_search_by_designator_expands_and_highlights(self):
        self._weld()
        page = self._page()
        self._search("8")

        self.assertEqual(page.tree.topLevelItemCount(), 1)
        item = page.tree.topLevelItem(0)
        self.assertTrue(item.isExpanded())
        self.assertEqual(item.text(0), "PCB1 · 命中 1 处")
        self.assertEqual(item.childCount(), 2)  # 撤销行 + 命中的那一条
        detail = item.child(1)
        self.assertEqual(detail.text(0), "8 · 10K · PCB1 · −2")
        self.assertEqual(
            detail.background(0).color().name(), QColor(theme.ACCENT_SOFT).name()
        )

    def test_search_by_board_keeps_whole_batch(self):
        self._weld()
        page = self._page()
        self._search("PCB1")
        item = page.tree.topLevelItem(0)
        self.assertIn("一次焊接 12 处", item.text(0))
        self.assertEqual(item.childCount(), 13)

    # ---------------- 分页 ----------------
    def test_pagination_loads_hundred_rows_then_more(self):
        for index in range(250):
            self.store.conn.execute(
                "INSERT INTO stock_log(ts, action, batch, box_id, box, row, col,"
                " label, pn, name, old_qty, new_qty)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    f"2026-11-05 14:20:{index % 60:02d}",
                    "焊接",
                    f"b{index}",
                    self.box,
                    "PCB1",
                    0,
                    0,
                    str(index + 1),
                    "10K",
                    "电阻",
                    10,
                    9,
                ),
            )
        self.store.conn.commit()
        page = self._page()
        self.assertEqual(page.tree.topLevelItemCount(), 100)
        self.assertEqual(page.tree.topLevelItem(0).childCount(), 0)

        page._load_more()
        self.assertEqual(page.tree.topLevelItemCount(), 200)
        page._load_more()
        self.assertEqual(page.tree.topLevelItemCount(), 250)
        page._load_more()
        self.assertEqual(page.tree.topLevelItemCount(), 250)


if __name__ == "__main__":
    unittest.main()
