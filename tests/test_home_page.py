"""首页（装配台）：四步进度、元件盒清单、装配完成 / 重置。

只测纯逻辑与页面状态（离屏、不弹窗），出图见 ``tools/_check_home.py``。
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:  # 无头 + 禁弹窗（tests/support.py）
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

from PySide6.QtCore import Qt

from stockloc import assembly, board_files
from stockloc.store import Store
from stockloc.ui.home_page import NONE_MARK, StepDetailDialog


def isolate_settings(tmp: str) -> None:
    """把首页设置的落点指到临时目录：测试之间、以及和真实用户设置互不干扰。

    ``home_page._settings()`` 认 ``STOCKLOC_SETTINGS_DIR``；这里设好并清空，
    免得上一轮留下的「摆了哪几块板」把这一轮挤掉。
    """
    path = Path(tmp) / "settings"
    path.mkdir(parents=True, exist_ok=True)
    os.environ["STOCKLOC_SETTINGS_DIR"] = str(path)
    ini = path / "home.ini"
    if ini.exists():
        ini.unlink()


class AssemblyRecordTest(unittest.TestCase):
    """进度记录的纯逻辑：打勾 / 完成 / 重置，坏数据不炸。"""

    def test_marks_round_trip_through_json(self) -> None:
        record = assembly.set_mark({}, "prepare", on=True)
        text = assembly.dump(record)
        self.assertEqual(assembly.parse(text), record)
        self.assertIn("prepare", text)

    def test_unknown_steps_are_ignored(self) -> None:
        record = assembly.clean_record(
            {"marks": {"prepare": "2026-01-01 10:00", "x": "1"}}
        )
        self.assertEqual(list(record["marks"]), ["prepare"])
        # 整个字段是坏的类型：当空记录
        self.assertEqual(assembly.parse({"marks": "坏"}), {})
        self.assertEqual(assembly.parse("{坏"), {})

    def test_set_and_clear_a_mark(self) -> None:
        record = assembly.set_mark({}, "boxes", on=True)
        self.assertTrue(assembly.is_marked(record, "boxes"))
        self.assertEqual(assembly.progress_count(record), 1)
        cleared = assembly.set_mark(record, "boxes", on=False)
        self.assertFalse(assembly.is_marked(cleared, "boxes"))
        self.assertEqual(assembly.progress_count(cleared), 0)

    def test_complete_marks_all_four_steps(self) -> None:
        record = assembly.mark_complete({})
        self.assertEqual(assembly.progress_count(record), len(assembly.STEPS))
        self.assertTrue(assembly.completed_at(record))
        # 重置：什么都不剩（连完成时间一起清）
        self.assertEqual(assembly.reset(record), {})
        self.assertEqual(assembly.clean_record(record), record)


class AssemblyStoreTest(unittest.TestCase):
    """进度写进板子档案：跟着板子快照走同步，清空后档案还在。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / "home.db")
        self.board = self.store.add_bom_board(
            "灯板",
            [("PCB-LED", "10K-0603", 2), ("PCB-LED", "C-100N-0603", 4)],
            root="PCB-LED",
        )

    def test_progress_is_stored_on_the_board(self) -> None:
        self.assertEqual(self.store.bom_board_assembly(self.board), {})
        record = assembly.set_mark({}, "prepare", on=True)
        self.assertTrue(self.store.set_bom_board_assembly(self.board, record))
        board = self.store.bom_board(self.board)
        self.assertEqual(board.assembly, record)
        # 板子快照里也带着（同步传的就是这一份）
        self.assertIn("assembly", self.store._board_payload(self.board))

    def test_reset_clears_but_keeps_the_board(self) -> None:
        self.store.set_bom_board_assembly(self.board, assembly.mark_complete({}))
        self.store.set_bom_board_assembly(self.board, assembly.reset())
        self.assertEqual(self.store.bom_board_assembly(self.board), {})
        self.assertIsNotNone(self.store.bom_board(self.board))
        self.assertEqual(len(self.store.bom_board_items(self.board)), 2)

    def test_bad_json_reads_as_empty(self) -> None:
        self.store.conn.execute(
            "UPDATE bom_boards SET assembly_json='{坏' WHERE id=?", (self.board,)
        )
        self.assertEqual(self.store.bom_board_assembly(self.board), {})


class AssemblyPlanTest(unittest.TestCase):
    """现算的数字：齐套几行、缺几行、要哪些盒子。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / "plan.db")
        self.box_id = self.store.add_box("A", 7, 4, "", 1, 25.0, 22.0)
        self.store.save_part_meta("10K-0603", "贴片电阻 10kΩ", "0603")
        self.store.set_slot(self.box_id, 0, 0, "10K-0603", 500, spec="0603")
        self.board = self.store.add_bom_board(
            "灯板",
            [
                {
                    "parent": "PCB-LED",
                    "child": "10K-0603",
                    "qty": 2,
                    "refs": ["R1", "R2"],
                    "top": ["R1", "R2"],
                    "bottom": [],
                    "value": "10K",
                    "footprint": "0603",
                    "name": "",
                },
                {
                    "parent": "PCB-LED",
                    "child": "C-100N-0603",
                    "qty": 4,
                    "refs": ["C1", "C2"],
                    "top": ["C1", "C2"],
                    "bottom": [],
                    "value": "100nF",
                    "footprint": "0603",
                    "name": "",
                },
            ],
            root="PCB-LED",
            kind="weld",
        )

    def test_welded_board_lists_the_box_and_the_cells(self) -> None:
        plan = assembly.plan_for(self.store, self.store.bom_board(self.board))
        self.assertEqual(plan.parts, 2)
        self.assertEqual(plan.pieces, 6)
        self.assertEqual(plan.box_count, 1)  # 只有 10K 在库里有位置
        box = plan.boxes[0]
        self.assertEqual(box.box, "A")
        self.assertEqual(len(box.cells), 1)
        self.assertEqual(box.cells[0].label, "1")
        self.assertEqual(plan.covered_lines, 1)
        self.assertEqual(plan.short_lines, 1)
        self.assertEqual([line.pn for line in plan.short], ["C-100N-0603"])

    def test_pending_counts_towards_coverage(self) -> None:
        self.store.set_pending("C-100N-0603", True, qty=4)
        plan = assembly.plan_for(self.store, self.store.bom_board(self.board))
        self.assertEqual(plan.short_lines, 0)
        # 「待入库」这一步要人动手（到货、上架），不再自动判完；数字照样是 0 缺口
        self.assertEqual(plan.steps({})[2].text, "不用再等料，库存都够")

    def test_steps_show_numbers_and_manual_marks(self) -> None:
        plan = assembly.plan_for(self.store, self.store.bom_board(self.board))
        record = assembly.set_mark({}, "weld", on=True)
        views = plan.steps(record)
        self.assertEqual([view.key for view in views], list(assembly.STEP_KEYS))
        self.assertEqual(views[0].title, "备料")
        self.assertEqual([view.title for view in views],
                         ["备料", "待购买", "待入库", "元件盒", "焊接"])
        self.assertTrue(views[0].text.startswith("需求 2 行"))
        self.assertIn("缺 1", views[0].text)
        self.assertEqual(views[1].text, "缺 1 行 · 4 颗要买")
        self.assertTrue(views[4].done)  # 手动打的勾（焊接是第 5 步）
        self.assertFalse(views[4].auto)  # 焊接不会自动判完
        self.assertTrue(views[0].auto)  # 有 BOM 行就算备料出来了
        self.assertFalse(views[0].marked)

    def test_empty_board_is_graceful(self) -> None:
        plan = assembly.plan_for(self.store, None)
        self.assertTrue(plan.empty)
        self.assertEqual(plan.box_count, 0)
        # 没有板子也照样给出五步，只是每一步都写着「没有物料行」，页面不会空着
        views = plan.steps({})
        self.assertEqual(len(views), 5)
        self.assertIn("没有可焊的物料行", views[0].text)
        self.assertFalse(any(view.done for view in views))
        # 一块真没有行的档案同样不炸
        empty = self.store.add_bom_board("空板", [("PCB-X", "无", 0)], root="PCB-X")
        self.store.set_bom_board_rows(empty, [])
        self.assertEqual(
            len(assembly.plan_for(self.store, self.store.bom_board(empty)).steps({})),
            5,
        )

    def test_count_multiplies_the_demand(self) -> None:
        """「要焊 3 块」：需求 ×3，库存照原样抵扣。"""
        record = assembly.set_qty({}, 3)
        plan = assembly.plan_for(
            self.store, self.store.bom_board(self.board), record=record
        )
        self.assertEqual(plan.count, 3)
        self.assertEqual(plan.pieces, 18)  # 2 行共 6 颗 × 3
        self.assertEqual(plan.covered_lines, 1)  # 10K 有 500 颗，够
        self.assertEqual([line.pn for line in plan.short], ["C-100N-0603"])
        self.assertEqual(plan.steps(record)[0].text, "需求 2 行 · 齐套 1（3 块板） · 缺 1")

    def test_bom_only_board_still_plans(self) -> None:
        """没有位号的纯 BOM 档案：走备料页那套分析，也能算出需求。"""
        board = self.store.add_bom_board(
            "纯 BOM",
            [("PCB-LED", "10K-0603", 2), ("PCB-LED", "C-100N-0603", 4)],
            root="PCB-LED",
        )
        plan = assembly.plan_for(self.store, self.store.bom_board(board))
        self.assertEqual(plan.parts, 2)
        self.assertTrue(plan.lines)
        self.assertEqual(plan.box_count, 1)


class HomePageTest(unittest.TestCase):
    """页面本身：选板子、打勾、装配完成 / 重置按钮。"""

    @classmethod
    def setUpClass(cls) -> None:
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / "page.db")
        self.box_id = self.store.add_box("A", 7, 4, "", 1, 25.0, 22.0)
        self.store.save_part_meta("10K-0603", "贴片电阻 10kΩ", "0603")
        self.store.set_slot(self.box_id, 0, 0, "10K-0603", 500, spec="0603")
        self.board = self.store.add_bom_board(
            "灯板", [("PCB-LED", "10K-0603", 2)], root="PCB-LED"
        )
        from stockloc.ui.home_page import HomePage

        isolate_settings(self.tmp.name)
        self.page = HomePage(self.store)
        self.addCleanup(self.page.deleteLater)

    def test_pick_board_and_mark_steps(self) -> None:
        self.assertEqual(len(self.page._home_cards), 1)
        self.assertEqual(self.page.current_board().id, self.board)
        self.page.toggle_step("prepare")
        self.assertTrue(
            assembly.is_marked(self.store.bom_board_assembly(self.board), "prepare")
        )
        self.page.toggle_step("prepare")
        self.assertFalse(
            assembly.is_marked(self.store.bom_board_assembly(self.board), "prepare")
        )

    def test_complete_then_reset(self) -> None:
        from PySide6.QtWidgets import QMessageBox

        # tests/support.py 把 question 换成「否」：这里模拟用户点「是」
        with mock.patch.object(
            QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes
        ):
            self.page.mark_complete_for(self.board)
            record = self.store.bom_board_assembly(self.board)
            self.assertEqual(assembly.progress_count(record), len(assembly.STEPS))
            self.assertTrue(assembly.completed_at(record))
            self.page.reset_assembly_for(self.board)
        self.assertEqual(self.store.bom_board_assembly(self.board), {})
        # 重算之后每一步都不再打勾，但是板子还在
        self.assertEqual(len(self.page.current_plan().lines), 1)

    def test_marking_all_four_steps_completes_it(self) -> None:
        for step in assembly.STEP_KEYS:
            self.page.toggle_step(step)
        record = self.store.bom_board_assembly(self.board)
        self.assertEqual(assembly.progress_count(record), len(assembly.STEPS))
        self.assertTrue(assembly.completed_at(record))

    def test_cell_chip_jumps_to_the_map(self) -> None:
        """双击某一步的详细页里点格位 → 主窗口收到 (box_id, row, col)。"""
        from stockloc.ui.home_page import BoxRow, CellChip

        board = self.page.current_board()
        plan = self.page.current_plan()
        self.assertEqual(plan.box_count, 1)
        dlg = StepDetailDialog(board, plan, "boxes", self.page)
        rows = dlg.body.findChildren(BoxRow)
        self.assertTrue(rows)
        cells: list[tuple[int, int, int]] = []
        rows[0].locateRequested.connect(lambda *args: cells.append(args))
        chip = rows[0].findChildren(CellChip)[0]
        chip.click()
        self.assertEqual(cells, [(self.box_id, 0, 0)])
        # 点格位就是「跳转」：关窗后 action=2，主窗口照它跳库位图
        dlg.action = 2
        dlg.target = (self.box_id, 0, 0)
        dlg.close()

    def test_step_jump_and_mark(self) -> None:
        steps: list[tuple[int, str]] = []
        self.page.stepRequested.connect(lambda board_id, step: steps.append((board_id, step)))
        card = self.page._home_cards[self.board]
        card.steps["weld"].jump.click()
        self.assertEqual(steps, [(self.board, "weld")])
        # 打勾按钮 → 只打勾，不切页
        card.steps["weld"].toggle.click()
        self.assertEqual(steps, [(self.board, "weld")])
        self.assertTrue(
            assembly.is_marked(self.store.bom_board_assembly(self.board), "weld")
        )
        # 焊接打完勾，这一行的字变成「已完成」
        card = self.page._home_cards[self.board]
        self.assertEqual(card.steps["weld"].text.text(), "已完成")

    def test_count_spinbox_changes_the_demand(self) -> None:
        """卡片上「要焊 N 块」：改了之后需求数量跟着 ×N。"""
        card = self.page._home_cards[self.board]
        card.count.setValue(3)
        self.assertEqual(assembly.board_qty(self.store.bom_board_assembly(self.board)), 3)
        card = self.page._home_cards[self.board]
        self.assertEqual(card.count.value(), 3)
        self.assertEqual(card.plan.count, 3)

    def test_buy_added_marks_the_buy_step(self) -> None:
        """备料页「加入待购买」之后，首页「待购买」那一步自动打勾。"""
        self.page.mark_step_for(self.board, "buy", reason="已加入待购买 3 项")
        record = self.store.bom_board_assembly(self.board)
        self.assertTrue(assembly.is_marked(record, "buy"))
        self.assertIn("待购买", self.page.sub.text())

    def test_double_click_opens_the_detail_page(self) -> None:
        """双击某一步：详细页列出这一步要准备的元件盒。"""
        from stockloc.ui.home_page import BoxRow, StepDetailDialog

        opened: list[tuple[int, str]] = []
        self.page.stepDetailClosed.connect(
            lambda action, board_id, step, target: opened.append((action, step))
        )
        dlg = StepDetailDialog(
            self.page.current_board(), self.page.current_plan(), "boxes", self.page
        )
        self.assertTrue(dlg.body.findChildren(BoxRow))  # 元件盒都列出来了
        self.assertIn("要准备的元件盒", [
            child.text() for child in dlg.body.findChildren(
                __import__("PySide6.QtWidgets", fromlist=["QLabel"]).QLabel
            )
        ])
        self.assertIn("取消", dlg.cancel_btn.text())
        dlg.cancel_btn.click()
        self.assertEqual(dlg.action, 0)  # 取消：不跳转
        dlg.deleteLater()
        self.assertEqual(opened, [])


class MultiBoardTest(unittest.TestCase):
    """所有板子并排：每张卡自己带四步和元件盒，互不干扰。"""

    @classmethod
    def setUpClass(cls) -> None:
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / "many.db")
        self.box_id = self.store.add_box("A", 7, 4, "", 1, 25.0, 22.0)
        self.store.save_part_meta("10K-0603", "贴片电阻 10kΩ", "0603")
        self.store.set_slot(self.box_id, 0, 0, "10K-0603", 500, spec="0603")
        self.one = self.store.add_bom_board(
            "灯板", [("PCB-LED", "10K-0603", 2)], root="PCB-LED"
        )
        self.two = self.store.add_bom_board(
            "第二块", [("PCB-B", "10K-0603", 4)], root="PCB-B"
        )
        from stockloc.ui.home_page import HomePage

        isolate_settings(self.tmp.name)
        self.page = HomePage(self.store)
        self.addCleanup(self.page.deleteLater)

    def test_every_board_gets_a_card_with_its_own_boxes(self) -> None:
        self.assertEqual(len(self.page._home_cards), 2)  # 并排两张卡
        for board_id in (self.one, self.two):
            card = self.page._home_cards[board_id]
            self.assertTrue(card.plan.boxes)
            self.assertEqual(card.plan.box_count, 1)
        # 第二块要 4 颗、第一块 2 颗：两张卡的数字各自算
        self.assertEqual(self.page.plan_of(self.one).pieces, 2)
        self.assertEqual(self.page.plan_of(self.two).pieces, 4)

    def test_marking_one_card_does_not_touch_the_other(self) -> None:
        self.page.toggle_step_for(self.two, "weld")
        self.assertTrue(
            assembly.is_marked(self.store.bom_board_assembly(self.two), "weld")
        )
        self.assertEqual(self.store.bom_board_assembly(self.one), {})
        # 选中的是哪张，左边文件面板就跟着哪张
        self.page.select_board(self.one)
        self.assertIs(self.page.current_board().id, self.one)

    def test_first_card_is_the_plus_and_cards_are_the_same_size(self) -> None:
        """第一张是「+」卡片；所有板卡一样大（不再有高矮不齐）。"""
        from stockloc.ui.home_page import AddCard

        add = self.page.cards_host.findChildren(AddCard)
        self.assertTrue(add)
        self.assertEqual(add[0].size(), self.page._home_cards[self.one].size())
        self.assertEqual(
            self.page._home_cards[self.one].size(),
            self.page._home_cards[self.two].size(),
        )

    def test_add_and_remove_boards_from_the_home_page(self) -> None:
        """「+」加一块、卡片「✕」移掉一块：只动首页显示哪些。"""
        from stockloc.ui.home_page import AddCard

        self.page.remove_board(self.two)
        self.assertEqual(
            [card.board.id for card in self.page._home_cards.values()], [self.one]
        )
        self.assertEqual(len(self.store.bom_boards()), 2)  # 档案还在
        self.page.add_board(self.two)  # 加回来
        self.assertEqual(len(self.page._home_cards), 2)
        # 加进来的那块自动成为当前板
        self.assertIs(self.page.current_board().id, self.two)
        # 「+」卡片点一下开板子库
        add = self.page.cards_host.findChildren(AddCard)[0]
        add.addRequested.emit()
        self.assertIsNotNone(self.page.add_card)

    def test_all_cards_can_be_removed(self) -> None:
        """一张不剩也行：只剩「+」，不会自己把板子又摆回来。"""
        from stockloc.ui.home_page import AddCard

        for board_id in (self.one, self.two):
            self.page.remove_board(board_id)
        self.assertEqual(self.page._home_cards, {})
        self.assertEqual(self.page.shown_ids(), [])  # 真的「一块都不摆」
        self.assertEqual(len(self.page.cards_host.findChildren(AddCard)), 1)
        self.assertIn("首页上一块都没摆", self.page.sub.text())
        # 档案一块都没少
        self.assertEqual(len(self.store.bom_boards()), 2)

    def test_card_menu_has_files_and_complete_reset(self) -> None:
        """卡头「⋯」里：文件…、装配完成、装配重置、从首页移除。"""
        card = self.page._home_cards[self.one]
        labels = [action.text() for action in card.more.menu().actions() if action.text()]
        self.assertEqual(
            labels, ["文件…（上传 / 替换 / 拖入）", "装配完成", "装配重置", "从首页移除"]
        )


class FilesPanelTest(unittest.TestCase):
    """文件窗口：上传、拖进来、删掉；HTML 走按 uid 存档那条路。"""

    @classmethod
    def setUpClass(cls) -> None:
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / "files.db")
        self.board = self.store.add_bom_board(
            "灯板", [("PCB-LED", "10K-0603", 2)], root="PCB-LED"
        )
        from stockloc.ui.home_page import FilesDialog, FilesPanel

        self.panel = FilesPanel(self.store)
        self.addCleanup(self.panel.deleteLater)
        self.panel.set_board(self.store.bom_board(self.board))
        self.dlg = FilesDialog(self.store, self.store.bom_board(self.board))
        self.addCleanup(self.dlg.deleteLater)

    def _file(self, name: str, text: str = "x") -> str:
        path = Path(self.tmp.name) / name
        path.write_text(text, encoding="utf-8")
        return str(path)

    def test_upload_bom_and_fab_by_path(self) -> None:
        panel = self.panel
        self.assertTrue(panel.accept_path("bom", self._file("bom.csv", "父件,子件,用量")))
        board = self.store.bom_board(self.board)
        self.assertEqual(board.files["bom"]["name"], "bom.csv")
        self.assertTrue(panel.accept_path("fab", self._file("gerber.zip", "PK")))
        self.assertEqual(sorted(self.store.bom_board(self.board).files), ["bom", "fab"])
        # 面板上那一行跟着变（不再写「还没有」）
        self.assertTrue(panel.rows["bom"].value.text().startswith("bom.csv"))

    def test_html_goes_to_the_uid_file(self) -> None:
        panel = self.panel
        self.assertTrue(panel.accept_path("html", self._file("weld.html", "<html>")))
        board = self.store.bom_board(self.board)
        path = board_files.html_of(self.store, board)
        self.assertIsNotNone(path)
        self.assertEqual(Path(path).name, f"{board.uid}.html")
        self.assertEqual(Path(path).read_text(encoding="utf-8"), "<html>")
        # 删掉：文件记录跟着撤掉
        self.assertTrue(panel.drop_role("html"))
        self.assertIsNone(board_files.html_of(self.store, self.store.bom_board(self.board)))

    def test_drop_event_lands_in_the_row_role(self) -> None:
        """拖到哪一行就按哪一行收（拖到「制版」的 zip 也当制版）。"""
        from PySide6.QtCore import QMimeData, QPoint, QUrl
        from PySide6.QtGui import QDragEnterEvent, QDropEvent

        row = self.panel.rows["fab"]
        path = self._file("board.zip", "PK")
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(path)])
        enter = QDragEnterEvent(
            QPoint(4, 4), Qt.DropAction.CopyAction, mime,
            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
        )
        row.dragEnterEvent(enter)
        self.assertTrue(enter.isAccepted())
        drop = QDropEvent(
            QPoint(4, 4), Qt.DropAction.CopyAction, mime,
            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
        )
        row.dropEvent(drop)
        self.assertTrue(drop.isAccepted())
        self.assertIn("fab", self.store.bom_board(self.board).files)

    def test_guess_role_for_unknown_drop(self) -> None:
        """拖到整窗空白处（不是某一行的位置）时按文件名认角色。"""
        self.assertEqual(board_files.guess_role("InteractiveBOM_灯板.html"), "html")
        self.assertEqual(board_files.guess_role("Gerber_灯板.zip"), "fab")
        self.assertEqual(board_files.guess_role("灯板_BOM.csv"), "bom")
        self.assertEqual(board_files.guess_role("position_灯板.csv"), "cpl")


class HomeFlowTest(unittest.TestCase):
    """首页 → 备料 → 加入待购买 → 那一步自动打勾（整条流程）。"""

    @classmethod
    def setUpClass(cls) -> None:
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        isolate_settings(self.tmp.name)
        self.store = Store(Path(self.tmp.name) / "flow.db")
        self.box_id = self.store.add_box("A", 7, 4, "", 1, 25.0, 22.0)
        self.store.save_part_meta("10K-0603", "贴片电阻 10kΩ", "0603")
        self.store.set_slot(self.box_id, 0, 0, "10K-0603", 2, spec="0603")
        self.board = self.store.add_bom_board(
            "灯板",
            [("PCB-LED", "10K-0603", 4), ("PCB-LED", "C-100N-0603", 6)],
            root="PCB-LED",
        )
        from stockloc.buylist import BuyListStore
        from stockloc.ui.bom_page import BomPage
        from stockloc.ui.home_page import HomePage

        self.buy_store = BuyListStore(self.store.path)
        self.page = HomePage(self.store)
        self.addCleanup(self.page.deleteLater)
        self.bom = BomPage(self.store, buy_store=self.buy_store)
        self.addCleanup(self.bom.deleteLater)

    def test_loading_the_board_for_home_imports_and_runs(self) -> None:
        """「备料」跳转：自动把这块板导进来、填好数量、跑一次分析。"""
        self.assertTrue(self.bom.load_for_home(self.board, qty=2))
        self.assertEqual(self.bom.board_id, self.board)
        self.assertEqual(self.bom.qty.value(), 2)
        self.assertTrue(self.bom.analysis is not None)
        self.assertEqual(self.bom.analysis.root, "PCB-LED")
        # 需求按 2 块算：10K 要 8（库存 2 → 缺 6），100nF 要 12（库存 0）
        needs = {row.pn: row for row in self.bom.analysis.needs}
        self.assertEqual(needs["10K-0603"].need, 8)
        self.assertEqual(needs["C-100N-0603"].need, 12)

    def test_board_without_bom_rows_is_not_loaded(self) -> None:
        """档案里一行父件/子件都没有：不导入、返回 False（调用方提示一句就停）。"""
        empty = self.store.add_bom_board(
            "空档案", [("PCB-X", "无", 0)], root="PCB-X"
        )
        self.store.set_bom_board_rows(empty, [])
        self.assertFalse(self.bom.load_for_home(empty))
        self.assertEqual(self.bom.qty.value(), 1)  # 什么都没动

    def test_add_to_buy_marks_the_buy_step(self) -> None:
        """备料页「加入待购买」→ 首页那块板的「待购买」那一步自动打勾。"""
        added: list[tuple[int, object]] = []
        self.bom.buyAdded.connect(lambda board_id, info: added.append((board_id, info)))
        self.bom.load_for_home(self.board, qty=2)
        self.bom.add_to_buy_list()
        self.assertTrue(self.buy_store.items)
        self.assertEqual(added and added[0][0], self.board)

        # 主窗口那边收到信号后调的就是这一句
        self.page.mark_step_for(self.board, "buy", reason="已加入待购买")
        record = self.store.bom_board_assembly(self.board)
        self.assertTrue(assembly.is_marked(record, "buy"))
        card = self.page._home_cards[self.board]
        self.assertEqual(card.steps["buy"].toggle.text(), "✓")


if __name__ == "__main__":
    unittest.main()
