"""电脑端推荐流程：贴片焊完才焊直插、无库位也能完成、完成后进搜索已焊分组。"""

from __future__ import annotations

try:  # 无头 + 禁弹窗
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import tempfile
import unittest
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from stockloc.store import Store
from stockloc.ui import weld_page as wp
from stockloc.ui.weld_page import WeldPage
from stockloc.weld import is_through_hole, rows_from_scraped

_app = QApplication.instance() or QApplication([])

HEADERS = [
    "已焊接",
    "顶层位号",
    "底层位号",
    "参数",
    "元件型号",
    "元件封装",
    "立创编号",
    "用量",
]


def scraped(
    value: str,
    footprint: str,
    refs: str,
    qty: int = 1,
    bottom: str = "",
) -> dict:
    return {
        "cells": ["", refs, bottom, value, value, footprint, "", f"使用:{qty}"],
        "checked": False,
        "has_check": True,
        "key": f"{value}-{refs}",
    }


class SmdPhaseTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "phase.db")
        self.box = self.store.add_box("A 盒", 2, 2, "", 1)
        self.store.set_slot(self.box, 0, 0, "13K", 5, spec="0603")
        self.page = WeldPage(self.store)
        self.page.resize(1366, 768)
        self.page.panel.resize(760, 700)

    def tearDown(self) -> None:
        self.page.close()
        self.page.deleteLater()
        _app.processEvents()
        self.store.conn.close()
        self.tmp.cleanup()

    def _load(self, *rows: dict):
        self.page._rows = rows_from_scraped(
            [{"headers": HEADERS, "rows": list(rows)}]
        )
        self.page._index_loaded = False
        self.page._match_rows()
        self.page._ensure_board()
        self.page._refresh_panel()
        return self.page._rows

    def _token(self, value: str) -> str:
        row = next(row for row in self.page._rows if row.value == value)
        return WeldPage._row_token(row)

    def test_category_choice_starts_recommend_flow(self):
        self.store.set_slot(self.box, 0, 1, "4K7", 8, spec="0603")
        self._load(
            scraped("13K", "R0603", "R1", 1),
            scraped("4K7", "R0603", "", 1, bottom="R10"),
            scraped("排针", "HDR-2.54-4P", "J1"),
        )
        panel = self.page.panel
        # 三类都有：先让用户三选一
        self.assertEqual(panel._category, "")
        self.assertTrue(panel.board.isVisibleTo(panel))
        self.assertFalse(panel.recommend.isVisibleTo(panel))
        self.assertTrue(panel.board.hint.isVisibleTo(panel))
        self.assertFalse(panel.board.table.isVisibleTo(panel))
        self.assertEqual(panel.board.buttons["top"].text(), "顶面 0/1")
        self.assertEqual(panel.board.buttons["bottom"].text(), "底面 0/1")
        self.assertEqual(panel.board.buttons["through"].text(), "直插 0/1")
        self.assertIs(panel.stack.currentWidget(), panel.recommend_page)

        # 悬停分类：3D 预览这一类的位号，顶面 / 底面分开给（两层颜色不同）
        seen = []
        panel.sidePreview.connect(lambda payload: seen.append(payload))
        panel._preview_category("bottom")
        # 悬停「底面」：只给这一面的位号，并让 3D 转到那一面（side="bottom"）
        self.assertEqual(
            seen[-1], {"top": (), "bottom": ("R10",), "side": "bottom"}
        )
        panel._preview_category("top")
        self.assertEqual(seen[-1], {"top": ("R1",), "bottom": (), "side": "top"})
        panel._preview_category("through")
        self.assertEqual(seen[-1], {"top": ("J1",), "bottom": (), "side": ""})
        panel._preview_category("")
        self.assertEqual(seen[-1], {"top": (), "bottom": (), "side": ""})

        # 选顶面：只推荐顶面的组
        panel.board.buttons["top"].click()
        QTest.qWait(30)
        self.assertEqual(panel._category, "top")
        self.assertTrue(panel.recommend.isVisibleTo(panel))
        self.assertEqual(panel._recommend_token, self._token("13K"))
        self.assertEqual(panel.recommend.value.text(), "13K")
        self.assertFalse(panel.notice.isVisibleTo(panel))
        self.assertEqual(panel.board.table.rowCount(), 1)

        # 选底面：卡片切到底面组，换段提示出现在页面里
        panel.board.buttons["bottom"].click()
        QTest.qWait(30)
        self.assertEqual(panel._category, "bottom")
        self.assertEqual(panel._recommend_token, self._token("4K7"))
        self.assertTrue(panel.notice.isVisibleTo(panel))
        self.assertIn("底面", panel.notice.title.text())
        panel.notice.continue_btn.click()
        QTest.qWait(30)
        self.assertFalse(panel.notice.isVisibleTo(panel))

        # 选直插：继续提示贴片还没焊完
        panel.board.buttons["through"].click()
        QTest.qWait(30)
        self.assertEqual(panel._recommend_token, self._token("排针"))
        self.assertTrue(panel.notice.isVisibleTo(panel))
        self.assertIn("直插", panel.notice.title.text())

    def test_category_review_switches_to_search_for_unwelded(self):
        self._load(
            scraped("13K", "R0603", "R1"),
            scraped("排针", "HDR-2.54-4P", "J1"),
        )
        panel = self.page.panel
        panel.board.buttons["top"].click()
        QTest.qWait(30)
        panel.board.buttons["through"].click()
        QTest.qWait(30)
        self.assertTrue(panel.notice.isVisibleTo(panel))
        # 点「先核对贴片」：切到搜索并选中还没焊的贴片行
        panel.notice.review_btn.click()
        QTest.qWait(30)
        self.assertEqual(panel.mode(), "search")
        self.assertEqual(
            panel.table.item(panel.table.currentRow(), 0).data(
                Qt.ItemDataRole.UserRole
            ),
            self._token("13K"),
        )
        # 回到推荐页：已经确认过这一段，不再提示
        panel.set_mode("recommend")
        QTest.qWait(30)
        self.assertFalse(panel.notice.isVisibleTo(panel))
        self.assertEqual(panel._recommend_token, self._token("排针"))

    def test_board_lists_groups_in_table(self):
        self.store.set_slot(self.box, 0, 1, "4K7", 5, spec="0603")
        self._load(
            scraped("13K", "R0603", "R1"),
            scraped("4K7", "R0603", "", 1, bottom="R10"),
            scraped("排针", "HDR-2.54-4P", "J1"),
            scraped("虚位", "R0603", ""),
        )
        panel = self.page.panel
        self.assertIn("无需焊接 1 组", panel.board.footer.text())
        self.assertIn("虚位", panel.board.footer.text())
        panel.board.buttons["top"].click()
        QTest.qWait(30)

        table = panel.board.table
        self.assertEqual(
            [
                str(table.item(i, 0).data(Qt.ItemDataRole.UserRole))
                for i in range(table.rowCount())
            ],
            [self._token("13K")],
        )
        self.assertEqual(
            [table.item(0, col).text() for col in range(5)],
            ["R1", "13K", "R0603", "1 个", "待焊"],
        )

        # 点表格里的组：切到这一组的详情卡，并把这一组推给 3D
        panel.board.buttons["through"].click()
        QTest.qWait(30)
        panel.notice.continue_btn.click()
        focused: list[str] = []
        panel.rowFocus.connect(focused.append)
        panel.board._cell_clicked(0, 0)
        QTest.qWait(30)
        self.assertEqual(panel._recommend_token, self._token("排针"))
        self.assertEqual(focused[-1], self._token("排针"))

        # 焊完的组状态列显示已焊，分类按钮显示进度
        panel.board.buttons["top"].click()
        QTest.qWait(30)
        self.assertEqual(panel._recommend_token, self._token("13K"))
        panel.recommend.primary.click()
        QTest.qWait(300)
        self.assertIn(self._token("13K"), self.page._welded)
        self.assertEqual(panel.board.table.item(0, 4).text(), "已焊")
        self.assertEqual(panel.board.buttons["top"].text(), "✓ 顶面 1/1")

    def test_phase_notice_shows_once_when_switching_back(self):
        self._load(
            scraped("13K", "R0603", "R1"),
            scraped("排针", "HDR-2.54-4P", "J1"),
        )
        panel = self.page.panel
        panel.board.buttons["through"].click()
        QTest.qWait(30)
        self.assertTrue(panel.notice.isVisibleTo(panel))
        panel.notice.continue_btn.click()
        QTest.qWait(30)
        self.assertFalse(panel.notice.isVisibleTo(panel))
        # 换回顶面再回直插，不再提示
        panel.board.buttons["top"].click()
        QTest.qWait(30)
        panel.board.buttons["through"].click()
        QTest.qWait(30)
        self.assertFalse(panel.notice.isVisibleTo(panel))

    def test_candidate_row_deducts_and_stays_in_search_list(self):
        # 库存同值不同封装：自动匹配不上，但推荐卡要显示候选并能直接扣
        self.store.set_slot(self.box, 0, 1, "4K7", 5, spec="0603")
        self._load(scraped("4K7", "R0805", "R9"))
        panel = self.page.panel
        token = self._token("4K7")
        self.assertTrue(panel.recommend.primary.isEnabled())
        self.assertIn("扣 1 个", panel.recommend.primary.text())
        self.assertGreaterEqual(panel.recommend.table.rowCount(), 2)
        self.assertEqual(panel.recommend.table.selected_kind(), "candidate")

        panel.recommend.primary.click()
        QTest.qWait(400)
        self.assertIn(token, self.page._welded)
        self.assertTrue(self.page._solder_state)
        self.assertEqual(len(self.store.search("4K7")), 1)
        self.assertEqual(self.store.search("4K7")[0].qty, 4.0)

        panel.set_mode("search")
        QTest.qWait(30)
        self.assertEqual(panel.table.rowCount(), 1)
        self.assertEqual(panel.table.item(0, 0).text(), "R9")
        self.assertEqual(panel.table.item(0, 4).text(), "已焊")

    def test_missing_part_can_complete_without_stock_and_stays_in_list(self):
        self._load(scraped("1M", "R0603", "R5"))
        panel = self.page.panel
        token = self._token("1M")
        row = self.page._rows[0]
        self.assertEqual(row.slots, [])
        self.assertEqual(row.suggestions, [])
        self.assertTrue(panel.recommend.primary.isEnabled())
        self.assertEqual(
            panel.recommend.primary.text(), "标记这组已焊（不扣库存）"
        )

        panel.recommend.primary.click()
        QTest.qWait(120)
        self.assertIn(token, self.page._welded)
        self.assertEqual(self.page._solder_state, {})
        self.assertEqual(self.store.search("1M"), [])

        panel.set_mode("search")
        QTest.qWait(30)
        self.assertEqual(panel.table.rowCount(), 1)
        self.assertEqual(panel.table.item(0, 0).text(), "R5")
        self.assertEqual(panel.table.item(0, 4).text(), "已焊")

    def test_pending_row_deducts_and_stays_in_search_list(self):
        self.store.create_pending_batch("第一批", "入库页", [("4K7-0603", 10)])
        self._load(scraped("4K7", "R0603", "R9"))
        panel = self.page.panel
        token = self._token("4K7")
        row = self.page._rows[0]
        self.assertEqual(row.slots, [])
        self.assertFalse(row.suggestions)
        self.assertEqual(panel.recommend.table.selected_kind(), "pending")
        self.assertIn("扣 1 个", panel.recommend.primary.text())

        panel.recommend.primary.click()
        QTest.qWait(400)
        self.assertIn(token, self.page._welded)
        self.assertEqual(self.page._pending_welds[token], "4K7-0603")
        self.assertEqual(self.store.pending_qtys()["4K7-0603"], 9)

        panel.set_mode("search")
        QTest.qWait(30)
        self.assertEqual(panel.table.rowCount(), 1)
        self.assertEqual(panel.table.item(0, 0).text(), "R9")
        self.assertEqual(panel.table.item(0, 4).text(), "已焊")

    def test_welded_recommend_only_reviewable(self):
        self.store.set_slot(self.box, 0, 1, "4K7", 5, spec="0603")
        self._load(
            scraped("13K", "R0603", "R1"),
            scraped("4K7", "R0603", "R9"),
        )
        panel = self.page.panel
        done = panel._recommend_token

        panel.recommend.primary.click()
        QTest.qWait(300)
        self.assertIn(done, self.page._welded)
        self.assertNotEqual(panel._recommend_token, done)

        # 上一组可以回到已焊组查看，但跳过和扣库存按钮都不可用
        panel.recommend.prev_btn.click()
        QTest.qWait(30)
        self.assertEqual(panel._recommend_token, done)
        self.assertEqual(
            panel.recommend.primary.text(), "已焊接（仅查看）"
        )
        self.assertFalse(panel.recommend.primary.isEnabled())
        self.assertFalse(panel.recommend.skip_btn.isEnabled())
        done_row = next(
            row for row in self.page._rows if self._token(row.value) == done
        )
        before = [
            slot.qty for slot in self.store.search(done_row.value)
        ]
        panel.recommend.primary.click()
        panel.recommend.skip_btn.click()
        QTest.qWait(30)
        self.assertEqual(
            [slot.qty for slot in self.store.search(done_row.value)], before
        )
        self.assertNotIn(panel._recommend_token, panel._skipped)

        # 下一组回到未焊组，按钮恢复
        panel.recommend.next_btn.click()
        QTest.qWait(30)
        self.assertNotIn(panel._recommend_token, self.page._welded)
        self.assertTrue(panel.recommend.primary.isEnabled())
        self.assertTrue(panel.recommend.skip_btn.isEnabled())

        panel.set_mode("search")
        QTest.qWait(30)
        self.assertEqual(panel.table.rowCount(), 2)


if __name__ == "__main__":
    unittest.main()
