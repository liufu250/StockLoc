"""机贴 / 手贴双模式：坐标文件位号分类、面板状态、机贴资料落盘。"""

from __future__ import annotations

try:  # 无头 + 禁弹窗
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import tempfile
import unittest
from pathlib import Path

from PySide6.QtWidgets import QApplication

from stockloc.machine import MachineStore, machine_path
from stockloc.smtez import SmtezBoard, SmtezFeeder, SmtezPart
from stockloc.store import Store
from stockloc.ui.weld_page import WeldPanel, WeldPage
from stockloc.weld import rows_from_scraped

_app = QApplication.instance() or QApplication([])

HEADERS = [
    "已焊接", "顶层位号", "底层位号", "参数",
    "元件型号", "元件封装", "立创编号", "用量",
]


def scraped(value: str, footprint: str, refs: str, qty: int, bottom: bool = False) -> dict:
    cells = ["", "", "", value, value, footprint, "", f"使用:{qty}"]
    cells[2 if bottom else 1] = refs
    return {
        "cells": cells,
        "checked": False,
        "has_check": True,
        "key": f"{value}-{refs}",
    }


ROWS = [
    scraped("100nF", "C0603", "C1, C2", 2),
    scraped("1uF", "C0603", "C3", 1, bottom=True),
    scraped("4K7", "R0805", "R1", 1),
    scraped("STM32", "LQFP48", "U1", 1),
]


class MachineModeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "machine.db")
        self.rows = rows_from_scraped([{"headers": HEADERS, "rows": ROWS}])
        self.items = [(row, WeldPage._row_token(row)) for row in self.rows]
        self.tokens = {
            row.refs[0]: WeldPage._row_token(row) for row in self.rows
        }
        self.panel = WeldPanel(self.store)
        self.panel.resize(760, 700)
        self.panel.set_data(self.items, {}, set())
        _app.processEvents()

    def tearDown(self) -> None:
        self.panel.deleteLater()
        _app.processEvents()
        self.store.conn.close()
        self.tmp.cleanup()

    def test_segment_has_machine_and_hand(self) -> None:
        self.assertEqual(self.panel.mode(), "recommend")
        labels = [self.panel.segment.buttons[key].text() for key in ("machine", "recommend", "search")]
        self.assertEqual(labels, ["机贴", "手贴", "搜索"])
        self.panel.segment.buttons["machine"].click()
        self.assertEqual(self.panel.mode(), "machine")
        self.panel.segment.buttons["recommend"].click()
        self.assertEqual(self.panel.mode(), "recommend")

    def test_machine_groups_excluded_from_hand(self) -> None:
        self.panel.set_machine(["C1", "C2", "C3"], "cpl.csv")
        self.assertEqual(self.panel.machine_groups(), 2)
        self.assertEqual(self.panel.machine_parts(), 3)
        self.assertEqual(self.panel.hand_groups(), 2)

        self.panel.set_mode("machine")
        counts = self.panel._category_counts()
        self.assertEqual(counts["top"], (0, 1))
        self.assertEqual(counts["bottom"], (0, 1))
        self.assertEqual(counts["through"], (0, 0))
        self.assertTrue(self.panel.board.buttons["through"].isHidden())

        self.panel._select_category("top")
        self.assertEqual(self.panel._recommend_token, self.tokens["C1"])
        self.assertIn("已贴", self.panel.recommend.primary.text())
        self.assertEqual(self.panel.board.table.rowCount(), 1)

        self.panel.set_mode("recommend")
        hand_top = [token for _row, token in self.panel._category_order("top")]
        self.assertNotIn(self.tokens["C1"], hand_top)
        self.assertIn(self.tokens["R1"], hand_top)
        self.assertIn(self.tokens["U1"], hand_top)

    def test_stats_and_progress_stay_inside_mode(self) -> None:
        self.panel.set_machine(["C1", "C2", "C3"], "cpl.csv")
        self.panel.set_mode("machine")
        # 机贴只看自己那两拨组，用词也只用「已贴」
        self.assertIn("已贴 0/2", self.panel.stats.text())
        self.assertNotIn("已焊", self.panel.stats.text())
        self.assertIn("已贴 0/2", self.panel.board_label.text())

        self.panel.set_data(self.items, {}, {self.tokens["C1"]})
        self.assertIn("已贴 1/2", self.panel.stats.text())
        self.assertIn("已贴 1/2", self.panel.board_label.text())

        # 切到手贴：机贴打完的那一组不能算进手贴的进度
        self.panel.set_mode("recommend")
        self.assertNotIn("已贴", self.panel.stats.text())
        self.assertIn("已焊 0", self.panel.stats.text())
        self.assertIn("已焊 0/2", self.panel.board_label.text())

    def test_hand_progress_does_not_count_as_placed(self) -> None:
        self.panel.set_machine(["C1", "C2", "C3"], "cpl.csv")
        self.panel.set_data(self.items, {}, {self.tokens["R1"]})  # 手贴那拨焊了一组
        self.panel.set_mode("recommend")
        self.assertIn("已焊 1", self.panel.stats.text())
        self.assertIn("已焊 1/2", self.panel.board_label.text())
        self.panel.set_mode("machine")
        self.assertIn("已贴 0/2", self.panel.stats.text())
        self.assertIn("已贴 0/2", self.panel.board_label.text())

    def test_cross_mode_group_never_opens_in_wrong_mode(self) -> None:
        self.panel.set_machine(["C1", "C2", "C3"], "cpl.csv")
        self.panel.set_mode("machine")
        # 3D / 看板点到手贴那一拨：机贴页不能把它当成机贴的组亮出来
        self.assertFalse(self.panel.follow_group(self.tokens["R1"]))
        self.assertNotEqual(self.panel.recommend_token(), self.tokens["R1"])

        self.panel.set_mode("recommend")
        self.assertFalse(self.panel.follow_group(self.tokens["C1"]))
        self.assertNotEqual(self.panel.recommend_token(), self.tokens["C1"])

        current = self.panel.recommend_token()
        other = next(
            token
            for token in (self.tokens["R1"], self.tokens["U1"])
            if token != current
        )
        self.assertTrue(self.panel.follow_group(other))
        self.assertEqual(self.panel.recommend_token(), other)

    def test_partial_group_stays_hand(self) -> None:
        self.panel.set_machine(["C1"], "cpl.csv")
        by_ref = {row.refs[0]: row for row in self.rows}
        self.assertEqual(self.panel._machine_state(by_ref["C1"]), "partial")
        self.assertEqual(self.panel._machine_state(by_ref["C3"]), "hand")
        self.assertEqual(self.panel.machine_groups(), 0)
        self.panel.set_mode("machine")
        self.assertEqual(self.panel._category_order("top"), [])

    def test_machine_mode_without_data_shows_hint(self) -> None:
        self.panel.set_mode("machine")
        self.assertFalse(self.panel.board.hint.isHidden())
        self.assertIn("还没有机贴资料", self.panel.board.hint.text())
        self.assertTrue(self.panel.recommend.isHidden())

    def test_search_status_uses_machine_words(self) -> None:
        self.panel.set_machine(["C1", "C2", "C3", "R1", "U1"], "cpl.csv")
        self.panel.set_mode("search")
        status = {
            token: self.panel.table.item(index, 4).text()
            for index, (_row, token) in enumerate(self.panel._shown)
        }
        self.assertEqual(status[self.tokens["C1"]], "机贴")
        self.assertEqual(status[self.tokens["R1"]], "机贴")

        welded = {self.tokens["C1"]}
        self.panel.set_data(self.items, {}, welded)
        status = {
            token: self.panel.table.item(index, 4).text()
            for index, (_row, token) in enumerate(self.panel._shown)
        }
        self.assertEqual(status[self.tokens["C1"]], "已贴")
        self.assertEqual(status[self.tokens["R1"]], "机贴")

    def test_machine_order_follows_file(self) -> None:
        self.panel.set_machine(["R1", "C3", "C1", "C2"], "cpl.csv")
        self.panel.set_mode("machine")
        order = [row.refs[0] for row, _token in self.panel._machine_rows()]
        self.assertEqual(order, ["R1", "C3", "C1"])


class MachineDialogTest(unittest.TestCase):
    def test_paste_preview_and_clear(self) -> None:
        from stockloc.ui.machine_dialog import MachineDialog

        dlg = MachineDialog(board_title="PCB1", board_refs={"C1", "C2", "R1"})
        try:
            dlg.editor.setPlainText(
                "Ref,Val,Package,Mid X,Mid Y,Layer\n"
                "C1,100nF,0603,1,2,Top\n"
                "C2,100nF,0603,3,4,Top\n"
            )
            _app.processEvents()
            self.assertEqual(dlg.refs(), ["C1", "C2"])
            self.assertIn("识别 2 个位号", dlg.summary.text())
            self.assertTrue(dlg.apply_btn.isEnabled())
            self.assertIn("1 个位号会留在手贴", dlg.covered.text())
        finally:
            dlg.close()
            dlg.deleteLater()

        current = {"refs": ["C1"], "file": "PickAndPlace.csv"}
        clear = MachineDialog(current=current)
        try:
            self.assertFalse(clear.clear_btn.isHidden())
            self.assertIn("现在用的是", clear.current_label.text())
            self.assertFalse(clear.apply_btn.isEnabled())
            clear._clear()
            self.assertTrue(clear.cleared)
        finally:
            clear.close()
            clear.deleteLater()

    def test_load_smtez_board_with_feeders(self) -> None:
        from stockloc.ui.machine_dialog import MachineDialog

        board = SmtezBoard(
            name="Board A",
            side="top",
            active=True,
            parts=(
                SmtezPart(
                    ref="C1",
                    raw_ref="C1_1_1",
                    value="100nF",
                    footprint="C0603",
                    side="top",
                    x=1.0,
                    y=2.0,
                    rotation=90.0,
                ),
                SmtezPart(
                    ref="R1",
                    raw_ref="R1",
                    value="4K7",
                    footprint="R0603",
                    side="top",
                ),
                SmtezPart(
                    ref="RES",
                    raw_ref="RES",
                    value="TS3425BA",
                    footprint="SW-SMD_4P",
                    side="top",
                ),
            ),
        )
        feeder = SmtezFeeder(
            slot="3",
            kind="stripfeeder",
            part="100nF=C0603",
            value="100nF",
            footprint="C0603",
            used=7,
        )
        dlg = MachineDialog(board_title="PCB1", board_refs={"C1", "R1", "RES"})
        try:
            dlg._load_board(board, [feeder])
            _app.processEvents()
            self.assertEqual(dlg.source(), "smtez：Board A")
            self.assertEqual(dlg.refs(), ["C1", "R1", "RES"])
            self.assertEqual(dlg.smtez_board().name, "Board A")
            self.assertEqual(len(dlg.feeders()), 1)
            self.assertFalse(dlg.table.isColumnHidden(5))
            self.assertIn("飞达 3", dlg.table.item(0, 5).text())
            self.assertIn("smtez 飞达 1 个", dlg.summary.text())
            self.assertTrue(dlg.apply_btn.isEnabled())
            dlg.accept()
            self.assertEqual(dlg.result(), 1)
        finally:
            dlg.close()
            dlg.deleteLater()


class MachinePageTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "machine.db")
        self.page = WeldPage(self.store)
        self.page.resize(1366, 768)
        self.page._rows = rows_from_scraped([{"headers": HEADERS, "rows": ROWS}])
        self.page._match_rows()
        self.page._ensure_board()
        self.page._refresh_panel()
        _app.processEvents()

    def tearDown(self) -> None:
        self.page.close()
        self.page.deleteLater()
        _app.processEvents()
        self.store.conn.close()
        self.tmp.cleanup()

    def test_apply_and_clear_machine(self) -> None:
        self.assertEqual(self.page.panel.mode(), "recommend")
        self.page.apply_machine(["C1", "C2", "C3"], "PickAndPlace_PCB1.csv")
        self.assertEqual(self.page.panel.mode(), "machine")
        self.assertEqual(self.page.panel.machine_groups(), 2)

        saved = MachineStore(machine_path(self.store.path))
        self.assertEqual(saved.refs(self.page._board_key), {"C1", "C2", "C3"})
        self.assertEqual(saved.get(self.page._board_key)["file"], "PickAndPlace_PCB1.csv")

        # 换一个页面实例（相当于重开软件），这块板的机贴资料要能装回来
        other = WeldPage(self.store)
        try:
            other._rows = rows_from_scraped([{"headers": HEADERS, "rows": ROWS}])
            other._match_rows()
            other._ensure_board()
            other._refresh_panel()
            self.assertEqual(other._board_key, self.page._board_key)
            self.assertEqual(other.panel.mode(), "machine")
            self.assertEqual(other.panel.machine_groups(), 2)
        finally:
            other.close()
            other.deleteLater()

        self.page.clear_machine()
        self.assertEqual(self.page.panel.mode(), "recommend")
        self.assertEqual(self.page.panel.machine_groups(), 0)
        self.assertIsNone(
            MachineStore(machine_path(self.store.path)).get(self.page._board_key)
        )

    def test_apply_ignores_empty_refs(self) -> None:
        self.page.apply_machine([], "empty.csv")
        self.assertEqual(self.page.panel.mode(), "recommend")
        self.assertFalse(machine_path(self.store.path).exists())

    def test_partial_only_apply_falls_back_to_hand(self) -> None:
        self.page.apply_machine(["C1"], "wrong.csv")
        self.assertEqual(self.page.panel.mode(), "recommend")
        self.assertEqual(self.page.panel.machine_groups(), 0)
        self.assertEqual(self.page.panel.hand_groups(), 4)

    def test_feeders_are_shown_and_restored(self) -> None:
        feeder = SmtezFeeder(
            slot="3",
            kind="stripfeeder",
            part="100nF=C0603",
            value="100nF",
            footprint="C0603",
            used=7,
        )
        self.page.apply_machine(
            ["C1", "C2", "C3"],
            "smtez：Board A",
            feeders=[feeder],
        )
        self.assertEqual(len(self.page._machine_feeders), 1)
        self.page.panel._select_category("top")
        self.assertFalse(self.page.panel.recommend.feeder.isHidden())
        self.assertIn("飞达 3", self.page.panel.recommend.feeder.text())
        self.assertIn("已用 7", self.page.panel.recommend.feeder.text())

        saved = MachineStore(machine_path(self.store.path)).get(self.page._board_key)
        self.assertEqual(len(saved["feeders"]), 1)
        self.assertEqual(saved["feeders"][0]["slot"], "3")

        other = WeldPage(self.store)
        try:
            other._rows = rows_from_scraped([{"headers": HEADERS, "rows": ROWS}])
            other._match_rows()
            other._ensure_board()
            other._refresh_panel()
            self.assertEqual(len(other._machine_feeders), 1)
            other.panel._select_category("top")
            self.assertIn("飞达 3", other.panel.recommend.feeder.text())
        finally:
            other.close()
            other.deleteLater()

        self.page.clear_machine()
        self.assertEqual(self.page._machine_feeders, [])


if __name__ == "__main__":
    unittest.main()
