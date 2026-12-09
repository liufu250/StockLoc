"""板子库：每份 BOM 单独存名字 + 时间，BOM 分析和焊接辅助共用。

覆盖：store 增删改查、焊接行的序列化、BOM 页存档/载入、板子库弹窗、
焊接页从档案读板子（不开立创页面）。
"""

from __future__ import annotations

import base64
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt  # noqa: E402
from PySide6.QtGui import QColor, QImage, QPainter  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget  # noqa: E402

from stockloc import assembly  # noqa: E402
from stockloc import weld as wl  # noqa: E402
from stockloc.store import Store  # noqa: E402
from stockloc.weld_html import HtmlSourceStore, html_path  # noqa: E402

_app = QApplication.instance() or QApplication([])

BOM_ROWS = [
    ("PCB-A", "PCBA-A", 1),
    ("PCBA-A", "10K-0603", 6),
    ("PCBA-A", "100nF-0603", 4),
]


def png_bytes(width: int = 480, height: int = 360, margin: int = 40) -> bytes:
    """一张有白边、有板子的 PNG，够 board_image.normalize 认出来。"""
    return _png(width, height, (margin, margin, width - 2 * margin, height - 2 * margin))


def blank_png(width: int = 480, height: int = 360) -> bytes:
    """整张一个底色：3D 还没画出来时的画布。"""
    return _png(width, height, None)


def mini_board_png(canvas=(1032, 935), board=(60, 54)) -> bytes:
    """大白底上缩着一小块板子：页面藏在后台初始化时相机就这么摆。"""
    width, height = canvas
    bw, bh = board
    return _png(width, height, ((width - bw) // 2, (height - bh) // 2, bw, bh))


def _png(width: int, height: int, box: tuple[int, int, int, int] | None) -> bytes:
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(QColor("#ffffff"))
    if box is not None and box[2] > 0 and box[3] > 0:
        painter = QPainter(image)
        painter.fillRect(box[0], box[1], box[2], box[3], QColor("#1a7f37"))
        painter.end()
    buffer = QByteArray()
    sink = QBuffer(buffer)
    sink.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(sink, "PNG")
    sink.close()
    return bytes(buffer)


def png_data_url(**kwargs) -> str:
    return "data:image/png;base64," + base64.b64encode(png_bytes(**kwargs)).decode("ascii")


HEADERS = [
    "已焊接", "顶层位号", "底层位号", "参数",
    "元件型号", "元件封装", "立创编号", "用量",
]


def scraped_row(value: str, footprint: str, refs: str, qty: int) -> dict:
    """页面表格里的一行（和立创焊接辅助的列顺序一致）。"""
    return {
        "cells": ["", refs, "", value, value, footprint, "", f"使用:{qty}"],
        "checked": False,
        "has_check": True,
        "key": f"{value}-{refs}",
    }


def raw_data_url(data: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(data).decode("ascii")


class StoreBoardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "boards.db")

    def tearDown(self):
        self.store.conn.close()
        self.tmp.cleanup()

    def test_duplicate_names_get_separate_boards(self):
        first = self.store.add_bom_board("控制板", BOM_ROWS, root="PCB-A")
        second = self.store.add_bom_board("控制板", BOM_ROWS, root="PCB-A")
        self.assertNotEqual(first, second)
        boards = self.store.bom_boards()
        self.assertEqual([b.name for b in boards], ["控制板", "控制板"])
        self.assertEqual(len({b.created_at for b in boards}), 1)  # 同一分钟，靠 id 排序
        self.assertGreaterEqual(boards[0].id, boards[1].id)

    def test_rows_roundtrip_and_load(self):
        board_id = self.store.add_bom_board("控制板", BOM_ROWS, root="PCB-A")
        self.assertEqual(self.store.bom_board(board_id).rows, 3)
        self.assertEqual(self.store.bom_board_rows(board_id), [
            ("PCB-A", "PCBA-A", 1.0),
            ("PCBA-A", "10K-0603", 6.0),
            ("PCBA-A", "100nF-0603", 4.0),
        ])
        self.store.add_bom_rows([("别的", "别的件", 1)], replace=True)
        self.assertEqual(self.store.load_bom_board(board_id), 3)
        self.assertEqual(self.store.bom_count(), 3)
        self.assertIn("PCB-A", self.store.bom_parents())

    def test_search_rename_delete(self):
        first = self.store.add_bom_board("控制板", BOM_ROWS, root="PCB-A", source="bom1.xlsx")
        second = self.store.add_bom_board("灯板", BOM_ROWS, root="LED-A", source="led.xlsx")
        self.assertEqual([b.id for b in self.store.bom_boards("控制")], [first])
        self.assertEqual([b.id for b in self.store.bom_boards("led.xlsx")], [second])
        self.store.rename_bom_board(first, "控制板 V2")
        self.assertEqual(self.store.bom_board(first).name, "控制板 V2")
        self.store.delete_bom_board(second)
        self.assertIsNone(self.store.bom_board(second))
        self.assertEqual([b.id for b in self.store.bom_boards()], [first])

    def test_empty_board_rejected(self):
        with self.assertRaises(ValueError):
            self.store.add_bom_board("空的", [])

    def test_weld_kind_and_rows(self):
        board_id = self.store.add_bom_board(
            "焊接板",
            [
                {
                    "parent": "焊接板",
                    "child": "10K-0603",
                    "qty": 4,
                    "refs": ["R1", "R2", "R3", "R4"],
                    "top": ["R1", "R2"],
                    "bottom": ["R3", "R4"],
                    "value": "10K",
                    "footprint": "0603",
                }
            ],
            root="焊接板",
            kind="weld",
            source="焊接辅助 · abcd1234",
        )
        board = self.store.bom_board(board_id)
        self.assertEqual(board.kind, "weld")
        self.assertEqual(board.kind_text, "焊接")
        self.assertEqual([b.id for b in self.store.bom_boards(kind="weld")], [board_id])
        item = self.store.bom_board_items(board_id)[0]
        self.assertEqual(item["refs"], ["R1", "R2", "R3", "R4"])
        self.assertEqual(item["top"], ["R1", "R2"])
        self.assertEqual(item["child"], "10K-0603")

    def test_board_image_roundtrip(self):
        raw = png_bytes()
        board_id = self.store.add_bom_board("焊接板", BOM_ROWS, kind="weld", image=raw)
        board = self.store.bom_board(board_id)
        self.assertTrue(board.has_image)
        self.assertEqual(self.store.bom_board_image(board_id), raw)
        self.assertTrue(self.store.bom_boards(kind="weld")[0].has_image)

    def test_bom_only_board_has_no_image(self):
        board_id = self.store.add_bom_board("纯 BOM", BOM_ROWS)
        self.assertFalse(self.store.bom_board(board_id).has_image)
        self.assertIsNone(self.store.bom_board_image(board_id))

    def test_image_can_be_added_later_and_cleared(self):
        board_id = self.store.add_bom_board("焊接板", BOM_ROWS, kind="weld")
        self.store.set_bom_board_image(board_id, b"PNG-DATA")
        self.assertTrue(self.store.bom_board(board_id).has_image)
        self.assertEqual(self.store.bom_board_image(board_id), b"PNG-DATA")
        self.store.set_bom_board_image(board_id, None)
        self.assertFalse(self.store.bom_board(board_id).has_image)
        self.assertIsNone(self.store.bom_board_image(board_id))

    def test_rows_without_child_are_skipped_for_analysis(self):
        board_id = self.store.add_bom_board(
            "只有位号", [{"parent": "板", "child": "", "qty": 0, "refs": ["C1"]}]
        )
        self.assertEqual(self.store.bom_board_rows(board_id), [])
        self.assertEqual(self.store.load_bom_board(board_id), 0)


class WeldRowDictTest(unittest.TestCase):
    def test_row_board_pn_uses_value_and_package(self):
        row = wl.WeldRow(top_refs=["R1"], value="10K", footprint="R0603")
        self.assertEqual(wl.row_board_pn(row), "10K-0603")
        chip = wl.WeldRow(top_refs=["U1"], model="STM32F103C8T6", footprint="LQFP-48")
        self.assertEqual(wl.row_board_pn(chip), "STM32F103C8T6")

    def test_dict_roundtrip_keeps_refs_and_values(self):
        rows = [
            wl.WeldRow(
                top_refs=["R1", "R2"],
                bottom_refs=["R3"],
                value="10K",
                footprint="0603",
                bom_qty=3,
            ),
            wl.WeldRow(top_refs=["C1"], value="100nF", footprint="0603"),
        ]
        items = [wl.row_to_dict(row) for row in rows]
        back = {row.refs[0]: row for row in wl.rows_from_dicts(items)}
        self.assertEqual(sorted(back), ["C1", "R1"])
        self.assertEqual(back["R1"].refs, ["R1", "R2", "R3"])
        self.assertEqual(back["R1"].top_refs, ["R1", "R2"])
        self.assertEqual(back["R1"].bottom_refs, ["R3"])
        self.assertEqual(back["R1"].value, "10K")
        self.assertEqual(back["R1"].footprint, "0603")
        self.assertEqual(back["R1"].usage, 3)
        self.assertEqual(back["C1"].refs, ["C1"])

    def test_rows_without_refs_are_dropped(self):
        self.assertEqual(wl.rows_from_dicts([{"value": "10K"}]), [])


class BomPageBoardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "boards.db")
        self.store.add_bom_rows(BOM_ROWS, replace=True)
        from stockloc.ui.bom_page import BomPage

        self.page = BomPage(self.store)
        self.page.refresh()

    def tearDown(self):
        self.page.close()
        self.page.deleteLater()
        _app.processEvents()
        self.store.conn.close()
        self.tmp.cleanup()

    def test_archive_current_bom_sets_label(self):
        board_id = self.page._archive_board("控制板 V2", source="bom.xlsx")
        self.assertGreater(board_id, 0)
        self.assertEqual(self.store.bom_board(board_id).rows, 3)
        self.assertIn("控制板 V2", self.page.board_label.text())
        self.assertEqual(self.page._board_id, board_id)

    def test_load_board_replaces_bom_and_sets_root(self):
        board_id = self.store.add_bom_board(
            "灯板", [("LED-A", "LED-0603", 8)], root="LED-A"
        )
        self.store.add_bom_rows([("别的", "别的件", 1)], replace=True)
        with mock.patch(
            "stockloc.ui.bom_page.QMessageBox.question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            self.assertTrue(self.page._load_board(board_id))
        self.assertEqual(self.store.bom_count(), 1)
        self.assertEqual(self.page.root.currentText(), "LED-A")
        self.assertEqual(self.page._board_id, board_id)

    def test_load_board_can_be_cancelled(self):
        board_id = self.store.add_bom_board(
            "灯板", [("LED-A", "LED-0603", 8)], root="LED-A"
        )
        with mock.patch(
            "stockloc.ui.bom_page.QMessageBox.question",
            return_value=QMessageBox.StandardButton.No,
        ):
            self.assertFalse(self.page._load_board(board_id))
        self.assertEqual(self.store.bom_count(), 3)
        self.assertEqual(self.page._board_id, 0)

    def test_open_library_loads_and_runs_analysis(self):
        board_id = self.store.add_bom_board(
            "灯板", [("LED-A", "LED-0603", 8)], root="LED-A"
        )
        self.store.add_bom_rows([("别的", "别的件", 1)], replace=True)
        import stockloc.ui.bom_library as lib

        real = lib.BomLibraryDialog

        class Fake(real):
            def __init__(self, store, current_id=0, parent=None, save_current=None):
                super().__init__(store, current_id, parent, save_current)
                self._pick = board_id

            def exec(self):
                self.chosen = self._pick
                return self.DialogCode.Accepted

        with mock.patch.object(lib, "BomLibraryDialog", Fake), mock.patch(
            "stockloc.ui.bom_page.QMessageBox.question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            self.page.open_library()
        self.assertIsNotNone(self.page.analysis)
        self.assertEqual(self.page.analysis.root, "LED-A")
        self.assertEqual(self.page._board_id, board_id)
        self.assertIn("灯板", self.page.board_label.text())

    def test_load_board_without_analysis_rows_is_refused(self):
        board_id = self.store.add_bom_board(
            "只有位号", [{"parent": "板", "child": "", "qty": 0, "refs": ["C1"]}]
        )
        self.assertFalse(self.page._load_board(board_id))


class BomHomeModeTest(unittest.TestCase):
    """「跟着首页」那一栏：列首页的板、点一块就载入、改数量写回装配记录。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["STOCKLOC_SETTINGS_DIR"] = str(Path(self.tmp.name) / "settings")
        self.store = Store(Path(self.tmp.name) / "boards.db")
        from stockloc.ui.bom_page import BomPage

        self.first = self.store.add_bom_board(
            "控制板", [("PCB-A", "10K-0603", 4)], root="PCB-A"
        )
        self.second = self.store.add_bom_board(
            "灯板", [("LED-A", "LED-0603", 8)], root="LED-A"
        )
        self.weld_only = self.store.add_bom_board(
            "焊接板", [{"top": ["R1"], "value": "10K"}], kind="weld"
        )
        self.page = BomPage(self.store)

    def tearDown(self):
        self.page.close()
        self.page.deleteLater()
        _app.processEvents()
        self.store.conn.close()
        self.tmp.cleanup()
        os.environ.pop("STOCKLOC_SETTINGS_DIR", None)

    def _labels(self) -> list:
        return [
            self.page.board_list.item(i).text()
            for i in range(self.page.board_list.count())
        ]

    def _click(self, board_id: int) -> None:
        for row in range(self.page.board_list.count()):
            item = self.page.board_list.item(row)
            if int(item.data(Qt.UserRole) or 0) == board_id:
                self.page._on_board_activated(item)
                for _ in range(4):
                    _app.processEvents()
                return
        raise AssertionError(f"板子表里没有 {board_id}")

    def test_board_list_shows_home_boards_and_their_counts(self):
        labels = self._labels()
        self.assertEqual(len(labels), 3)
        # 顺序按首页（这里没挑过 = 全摆，按档案时间倒序），内容逐条对
        control = self._label_of(self.first)
        self.assertIn("控制板", control)
        self.assertIn("×1", control)
        self.assertIn("1 行", control)
        self.assertIn("只有焊接位号", self._label_of(self.weld_only))

    def _label_of(self, board_id: int) -> str:
        for row in range(self.page.board_list.count()):
            item = self.page.board_list.item(row)
            if int(item.data(Qt.UserRole) or 0) == board_id:
                return item.text()
        raise AssertionError(f"板子表里没有 {board_id}")

    def test_clicking_a_board_loads_it_and_runs_analysis(self):
        self._click(self.second)
        self.assertEqual(self.page._board_id, self.second)
        self.assertIsNotNone(self.page.analysis)
        self.assertEqual(self.page.analysis.root, "LED-A")
        self.assertIn("LED-0603", [row.pn for row in self.page.analysis.needs])

    def test_qty_comes_from_the_assembly_record_and_writes_back(self):
        self.store.set_bom_board_assembly(self.first, assembly.set_qty({}, 3))
        self._click(self.first)
        self.assertEqual(self.page.qty.value(), 3)
        self.assertEqual(self.page.analysis.qty, 3)
        changed = []
        self.page.assemblyChanged.connect(lambda: changed.append(1))
        self.page.qty.setValue(5)
        self.assertEqual(changed, [1])
        self.assertEqual(assembly.board_qty(self.store.bom_board_assembly(self.first)), 5)
        self.assertIn("×5", self._label_of(self.first))

    def test_weld_only_board_explains_why_it_cannot_be_analysed(self):
        self._click(self.weld_only)
        self.assertTrue(self.page.board_hint.isVisibleTo(self.page))
        self.assertIn("只有焊接位号", self.page.board_hint.text())

    def test_board_list_follows_home_shown_boards(self):
        from stockloc.ui.home_page import _settings

        _settings().setValue("shown", str(self.second))
        _settings().sync()
        self.page.refresh()
        self.assertEqual(self._labels(), ["灯板　×1　1 行"])

    def test_home_jump_returns_to_home_mode_and_selects_the_board(self):
        self.page.mode.changed.emit(1)
        _app.processEvents()
        self.assertEqual(self.page._mode, "import")
        self.assertTrue(self.page.load_for_home(self.second, qty=2))
        for _ in range(4):
            _app.processEvents()
        self.assertEqual(self.page._mode, "home")
        self.assertEqual(self.page._board_id, self.second)
        self.assertEqual(self.page.qty.value(), 2)
        self.assertEqual(assembly.board_qty(self.store.bom_board_assembly(self.second)), 2)
        self.assertTrue(self.page.board_list.isVisibleTo(self.page))
        self.assertIn("×2", self._label_of(self.second))

    def test_import_mode_switches_the_two_sets_of_controls(self):
        self.page.mode.changed.emit(1)
        _app.processEvents()
        self.assertEqual(self.page._mode, "import")
        self.assertFalse(self.page.board_list.isVisibleTo(self.page))
        self.assertTrue(self.page.import_btn.isVisibleTo(self.page))
        self.assertTrue(self.page.library_btn.isVisibleTo(self.page))
        self.assertEqual(self.page.qty_label.text(), "投入数量")
        self.page.mode.changed.emit(0)
        _app.processEvents()
        self.assertEqual(self.page._mode, "home")
        self.assertTrue(self.page.board_list.isVisibleTo(self.page))
        self.assertFalse(self.page.import_btn.isVisibleTo(self.page))
        self.assertEqual(self.page.qty_label.text(), "要焊几块")


class LibraryDialogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "boards.db")
        self.first = self.store.add_bom_board("控制板", BOM_ROWS, root="PCB-A")
        self.second = self.store.add_bom_board(
            "控制板", BOM_ROWS, root="PCB-A", created_at="2026-11-11 10:00"
        )
        from stockloc.ui.bom_library import BomLibraryDialog

        self.dlg = BomLibraryDialog(self.store, current_id=self.second, parent=None)

    def tearDown(self):
        self.dlg.close()
        self.dlg.deleteLater()
        _app.processEvents()
        self.store.conn.close()
        self.tmp.cleanup()

    def test_lists_cards_and_preselects_current(self):
        self.assertEqual(len(self.dlg._cards), 2)
        self.assertEqual(self.dlg.chosen, self.second)
        self.assertTrue(self.dlg.load_btn.isEnabled())
        # 新的在前（按导入时间倒序）
        self.assertEqual([c.board.id for c in self.dlg._cards], [self.first, self.second])

    def test_search_filters(self):
        self.dlg.search.setText("10:00")  # 按导入时间也能搜
        self.assertEqual(len(self.dlg._cards), 1)
        self.assertEqual(self.dlg._cards[0].board.id, self.second)
        self.dlg.search.setText("没有这个")
        self.assertEqual(len(self.dlg._cards), 0)
        self.assertEqual(self.dlg.chosen, 0)
        self.assertFalse(self.dlg.load_btn.isEnabled())
        self.dlg.search.setText("")
        self.assertEqual(len(self.dlg._cards), 2)

    def test_confirm_returns_chosen_board(self):
        self.dlg._select(self.first)
        self.dlg._accept_selected()
        self.assertEqual(self.dlg.result(), int(self.dlg.DialogCode.Accepted))
        self.assertEqual(self.dlg.chosen, self.first)

    def test_arrow_keys_move_selection_from_search_box(self):
        # 焦点默认在搜索框，方向键也能换卡片（新→旧 两张循环）
        QTest.keyClick(self.dlg.search, Qt.Key.Key_Right)
        self.assertEqual(self.dlg.chosen, self.first)
        QTest.keyClick(self.dlg.search, Qt.Key.Key_Left)
        self.assertEqual(self.dlg.chosen, self.second)

    def test_typing_keeps_left_right_in_the_box(self):
        self.dlg.search.setText("控制")
        self.dlg.search.setCursorPosition(0)
        QTest.keyClick(self.dlg.search, Qt.Key.Key_Right)
        self.assertEqual(self.dlg.search.cursorPosition(), 1)
        self.assertEqual(self.dlg.chosen, self.second)

    def test_enter_loads_the_selected_board(self):
        QTest.keyClick(self.dlg.search, Qt.Key.Key_Return)
        self.assertEqual(self.dlg.result(), int(self.dlg.DialogCode.Accepted))
        self.assertEqual(self.dlg.chosen, self.second)

    def test_weld_board_shows_picture_and_bom_board_shows_placeholder(self):
        import stockloc.ui.bom_library as lib

        self.store.set_bom_board_image(self.first, png_bytes())
        self.dlg._reload()
        cards = {card.board.id: card for card in self.dlg._cards}
        self.assertTrue(cards[self.first].thumb.has_image())
        self.assertFalse(cards[self.second].thumb.has_image())
        # 有没有板图，卡片都一般高，网格不会参差
        self.assertEqual(cards[self.first].height(), lib.BomBoardCard.HEIGHT)
        self.assertEqual(cards[self.second].height(), lib.BomBoardCard.HEIGHT)
        self.assertEqual(cards[self.first].thumb.height(), lib.BoardThumb.HEIGHT)
        self.assertIn("板图：有", cards[self.first].toolTip())
        self.assertIn("板图：没有", cards[self.second].toolTip())

    def test_columns_follow_the_viewport_width(self):
        # 一张卡 246 宽、格间距 10：窄了就一列，宽了自动多列
        self.assertEqual(self.dlg._columns(240), 1)
        self.assertEqual(self.dlg._columns(500), 1)
        self.assertEqual(self.dlg._columns(510), 2)
        self.assertEqual(self.dlg._columns(800), 3)
        self.assertEqual(self.dlg._columns(self.dlg.scroll.viewport().width()), self.dlg._columns())

    def test_weld_board_without_picture_does_not_claim_bom_only(self):
        """焊接档案只是还没截到图，占位文案不能写成「纯 BOM」。"""
        import stockloc.ui.bom_library as lib

        weld_id = self.store.add_bom_board(
            "乐享", BOM_ROWS, kind="weld", source="焊接辅助 · c7acca52ad"
        )
        bom_id = self.store.add_bom_board("纯分析", BOM_ROWS, root="PCB-A")
        self.dlg._reload()
        cards = {card.board.id: card for card in self.dlg._cards}
        weld_card = cards[weld_id]
        bom_card = cards[bom_id]
        self.assertFalse(weld_card.thumb.has_image())
        self.assertEqual(weld_card.thumb.placeholder(), lib.BoardThumb.HINT_WELD)
        self.assertIn("焊接", weld_card.thumb.placeholder())
        self.assertNotIn("纯 BOM", weld_card.thumb.placeholder())
        self.assertEqual(bom_card.thumb.placeholder(), lib.BoardThumb.HINT_BOM)
        # tooltip 也别把焊接档案说成没有板图
        self.assertIn("板图：还没有", weld_card.toolTip())
        self.assertIn("板图：没有", bom_card.toolTip())


class WeldPageArchiveTest(unittest.TestCase):
    """焊接辅助：读到 BOM 自动存档；能从档案读回来（不开立创页面）。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "boards.db")
        self.box = self.store.add_box("A 盒", 2, 2, "", 1)
        self.store.set_slot(self.box, 0, 0, "10K", 20, spec="0603")
        import stockloc.ui.weld_page as wp

        self.wp = wp
        self.page = wp.WeldPage(self.store)
        self.page.resize(1240, 800)

    def tearDown(self):
        self.page.close()
        self.page.deleteLater()
        _app.processEvents()
        self.store.conn.close()
        self.tmp.cleanup()

    def _load(self):
        self.page._rows = [
            self.wp.WeldRow(top_refs=["R1", "R2"], value="10K", footprint="0603"),
            self.wp.WeldRow(top_refs=["C1"], value="100nF", footprint="0603"),
        ]
        self.page._match_rows()
        self.page._ensure_board()
        self.page._refresh_panel()

    def test_scrape_archives_board_once(self):
        self._load()
        boards = self.store.bom_boards(kind="weld")
        self.assertEqual(len(boards), 1)
        self.assertEqual(boards[0].rows, 2)
        self.assertTrue(boards[0].source.startswith("焊接辅助"))
        # 同一块板不会因为再刷新一次又存一份
        self.page._archive_current_board()
        self.assertEqual(len(self.store.bom_boards(kind="weld")), 1)

    def test_load_board_from_archive(self):
        self._load()
        board = self.store.bom_boards(kind="weld")[0]
        self.page._rows = []
        self.page._board_key = ""
        self.assertTrue(self.page.load_board(board.id))
        self.assertEqual(len(self.page._rows), 2)
        by_ref = {row.refs[0]: row for row in self.page._rows}
        self.assertEqual(by_ref["R1"].refs, ["R1", "R2"])
        self.assertEqual(by_ref["R1"].value, "10K")
        # 载入不会再多存一份
        self.assertEqual(len(self.store.bom_boards(kind="weld")), 1)
        self.assertIn(board.name, self.page.panel._board_title)

    def test_load_bom_only_board_is_refused(self):
        board_id = self.store.add_bom_board("分析用", BOM_ROWS, root="PCB-A")
        self.assertFalse(self.page.load_board(board_id))

    # ---- 板图：焊接辅助存的档案带 3D 画布截图 ----
    def _fake_web(self, payload: str):
        page = self.page

        class FakeWeb(QWidget):
            calls = 0

            def evaluate_js(self, script, callback=None):
                FakeWeb.calls += 1
                if callback is not None:
                    callback({"success": True, "result": payload})

        page._web = FakeWeb()
        page.stack.addWidget(page._web)
        page._using_web2 = True
        return page._web

    def _show(self):
        """页面露脸之后才抓图（藏起来的 WebView2 是停画的）。"""
        self.page._last_path = ""
        self.page.show()
        QTest.qWait(20)

    def test_3d_canvas_picture_is_saved_into_the_archive(self):
        self._load()
        self._show()
        board = self.store.bom_boards(kind="weld")[0]
        self.assertFalse(board.has_image)
        self._fake_web(
            json.dumps({"ok": True, "w": 480, "h": 360, "url": png_data_url()})
        )
        # 先抓一帧当候选：3D 可能还在铺模型，不能马上存
        self.page._grab_board_image()
        self.assertFalse(self.page._img_done)
        self.assertIsNone(self.store.bom_board_image(board.id))
        # 下一帧一样才说明画完了
        self.page._grab_board_image()
        self.assertTrue(self.page._img_done)
        data = self.store.bom_board_image(board.id)
        self.assertIsNotNone(data)
        self.assertTrue(data.startswith(b"\x89PNG"))
        self.assertTrue(self.store.bom_board(board.id).has_image)

    def test_half_drawn_canvas_is_not_saved(self):
        self._load()
        self._show()
        board = self.store.bom_boards(kind="weld")[0]
        self._fake_web(
            json.dumps({"ok": True, "w": 480, "h": 360, "url": png_data_url()})
        )
        self.page._grab_board_image()
        # 3D 还在画：第二帧明显不一样（板子尺寸变了），继续等
        self.page._web.evaluate_js = lambda script, callback=None: (
            callback(
                {
                    "success": True,
                    "result": json.dumps(
                        {
                            "ok": True,
                            "w": 480,
                            "h": 360,
                            "url": png_data_url(width=300, height=240, margin=20),
                        }
                    ),
                }
            )
            if callback
            else None
        )
        self.page._grab_board_image()
        self.assertFalse(self.page._img_done)
        self.assertIsNone(self.store.bom_board_image(board.id))
        # 稳定下来后存的是最新那帧
        self.page._grab_board_image()
        self.assertTrue(self.page._img_done)
        self.assertIsNotNone(self.store.bom_board_image(board.id))

    def test_blank_canvas_is_retried_instead_of_saved(self):
        self._load()
        self._show()
        board = self.store.bom_boards(kind="weld")[0]
        self._fake_web(json.dumps({"ok": True, "w": 480, "h": 360, "url": raw_data_url(blank_png())}))
        self.page._img_timer.stop()
        self.page._grab_board_image()
        self.assertFalse(self.page._img_done)
        self.assertIsNone(self.store.bom_board_image(board.id))
        # 3D 画完之后下一轮能抓到（连抓两帧一样才存）
        self.page._web.evaluate_js = lambda script, callback=None: (
            callback({"success": True, "result": json.dumps(
                {"ok": True, "w": 480, "h": 360, "url": png_data_url()}
            )}) if callback else None
        )
        self.page._grab_board_image()
        self.page._grab_board_image()
        self.assertTrue(self.page._img_done)
        self.assertIsNotNone(self.store.bom_board_image(board.id))

    def test_picture_is_not_attached_to_another_board(self):
        self._load()
        other = self.store.add_bom_board(
            "另一块板", BOM_ROWS, kind="weld", source="焊接辅助 · deadbeef"
        )
        self.page._pending_image = png_bytes()
        self.page._archived_board_id = other
        self.page._flush_pending_image()
        self.assertFalse(self.store.bom_board(other).has_image)
        self.assertTrue(self.page._pending_image)  # 留着等它自己的档案

    def test_no_canvas_means_no_picture_and_no_timer(self):
        self._load()
        self.page._web = None
        self.page._img_timer.stop()
        self.page._schedule_board_image()
        self.assertFalse(self.page._img_timer.isActive())
        self.assertFalse(self.store.bom_boards(kind="weld")[0].has_image)

    def test_picture_capture_waits_until_the_page_is_visible(self):
        """页面藏着的时候 WebView2 停画，抓只会抓到空白，别烧重试次数。"""
        self._load()
        self._fake_web(
            json.dumps({"ok": True, "w": 480, "h": 360, "url": png_data_url()})
        )
        self.page._img_timer.stop()
        self.page._img_tries = 0
        self.assertFalse(self.page.isVisible())
        self.page._schedule_board_image()
        self.assertFalse(self.page._img_timer.isActive())
        self.assertEqual(self.page._img_tries, 0)
        # 露脸之后自动接着抓（重试预算清零）
        self.page._last_path = ""
        self.page.show()
        QTest.qWait(20)
        self.assertTrue(self.page._img_timer.isActive())
        self.assertEqual(self.page._img_tries, 0)

    def test_existing_picture_is_not_captured_again(self):
        """档案里已经有板图了，重开这块板就不用再耗一分钟去抓。"""
        self._load()
        board = self.store.bom_boards(kind="weld")[0]
        self.store.set_bom_board_image(board.id, png_bytes())
        self.page._board_key = ""
        self.page._archived_board_id = 0
        self.page._img_done = False
        self.page._img_tries = 0
        self.page._ensure_board()
        self.assertTrue(self.page._img_done)
        self.assertFalse(self.page._img_timer.isActive())

    def test_stale_mini_board_frame_asks_the_viewer_to_fit(self):
        """页面藏在后台初始化时会抓到「大白底上一个小板子」这种废帧，
        这时候要点立创自己的「适应全部」，让它按真实画布重新铺满。"""
        self._load()
        self._show()
        self._fake_web(
            json.dumps(
                {"ok": True, "w": 1032, "h": 935, "url": raw_data_url(mini_board_png())}
            )
        )
        self.page._img_timer.stop()
        self.page._img_kicks = 0
        self.page._kick_board_view = mock.Mock()
        self.page._grab_board_image()
        self.assertFalse(self.page._img_done)
        self.page._kick_board_view.assert_called_once()
        self.assertEqual(self.page._img_kicks, 1)

    def test_blank_canvas_does_not_kick_the_viewer(self):
        """纯空白帧说明 3D 还没画，等一拍就好，别去动它的相机。"""
        self._load()
        self._show()
        self._fake_web(
            json.dumps(
                {"ok": True, "w": 1032, "h": 935, "url": raw_data_url(blank_png(1032, 935))}
            )
        )
        self.page._img_timer.stop()
        self.page._img_kicks = 0
        self.page._kick_board_view = mock.Mock()
        self.page._grab_board_image()
        self.page._kick_board_view.assert_not_called()
        self.assertEqual(self.page._img_kicks, 0)

    def test_fit_is_asked_only_a_few_times(self):
        """「适应全部」不会无限点：废帧连续出现也只在预算内点几次。"""
        self._load()
        self._show()
        self._fake_web(
            json.dumps(
                {"ok": True, "w": 1032, "h": 935, "url": raw_data_url(mini_board_png())}
            )
        )
        self.page._img_timer.stop()
        self.page._img_kicks = 0
        kicks = []
        self.page._kick_board_view = lambda: kicks.append(1)
        for _ in range(self.wp.IMAGE_KICKS + 2):
            self.page._grab_board_image()
        self.assertEqual(len(kicks), self.wp.IMAGE_KICKS)
        self.assertEqual(self.page._img_kicks, self.wp.IMAGE_KICKS)
        self.assertFalse(self.page._img_done)

    def test_open_board_library_loads_rows(self):
        self._load()
        board = self.store.bom_boards(kind="weld")[0]
        self.page._rows = []
        self.page._board_key = ""
        import stockloc.ui.bom_library as lib

        real = lib.BomLibraryDialog

        class Fake(real):
            def exec(self):
                self.chosen = board.id
                return self.DialogCode.Accepted

        with mock.patch.object(lib, "BomLibraryDialog", Fake):
            self.page.open_board_library()
        self.assertEqual(len(self.page._rows), 2)
        self.assertEqual(self.page._archived_board_id, board.id)

    # ---- 3D 跟着板子库换：档案记着当初的 HTML 就重新打开，不然放板图 ----
    def _html(self, name: str = "board.html") -> Path:
        file = Path(self.tmp.name) / name
        file.write_text("<html><body>3D</body></html>", encoding="utf-8")
        return file

    def test_html_source_is_remembered_per_board(self):
        html = self._html()
        self.page._path = str(html)
        self._load()
        self.assertTrue(self.page._board_key)
        saved = HtmlSourceStore(html_path(self.store.path))
        self.assertEqual(saved.get(self.page._board_key), str(html))

    def test_load_board_reopens_the_same_html(self):
        html = self._html()
        self.page._path = str(html)
        self._load()
        board = self.store.bom_boards(kind="weld")[0]
        # 现在右边换成另一块板的 HTML 了：再挑回这份档案就该把它的 HTML 打开
        self.page._path = str(self._html("other.html"))
        self.page._rows = []
        self.page._board_key = ""
        opened = []

        def fake_open(path):
            opened.append(path)
            self.page._path = str(path)

        with mock.patch.object(self.page, "open_path", fake_open):
            self.assertTrue(self.page.load_board(board.id))
        self.assertEqual(opened, [str(html)])
        self.assertIn(board.name, self.page._load_note)

    def test_open_path_keeps_the_expected_board_prefix(self):
        """真走 open_path（会 _reset_board_state）：核对用的标识前缀不能丢。"""
        html = self._html()
        self.page._path = str(html)
        self._load()
        board = self.store.bom_boards(kind="weld")[0]
        key = self.page._board_key
        other = Path(self.tmp.name) / "another.html"
        other.write_text("<html></html>", encoding="utf-8")
        self.page._path = str(other)
        self.page._html_store.set(key, str(html), board.uid)
        with mock.patch.object(
            self.page, "_ensure_web", lambda: self.page.stack
        ), mock.patch.object(self.page, "_load_via_http", lambda _f: None):
            self.assertTrue(self.page.load_board(board.id))
        self.assertEqual(self.page._path, str(html))
        self.assertEqual(self.page._expect_board_prefix, key[:10])
        self.assertEqual(self.page._expect_board_id, board.id)

    def test_load_board_without_html_shows_its_picture(self):
        self._load()
        board = self.store.bom_boards(kind="weld")[0]
        self.store.set_bom_board_image(board.id, png_bytes())
        web = self._fake_web('{"tables": []}')
        self.page._path = str(self._html("old.html"))
        self.page._timer.start()
        self.assertTrue(self.page.load_board(board.id))
        # 右边换成这块板自己的板图，而不是继续留着上一块板的 3D
        self.assertTrue(self.page._archive_mode)
        self.assertTrue(self.page._picture_view.has_picture())
        self.assertIs(self.page.stack.currentWidget(), self.page._picture_view)
        self.assertFalse(self.page._timer.isActive())
        # 上一块板的页面还在，但不能拿它去覆盖刚载入的清单
        web.calls = 0
        self.page._scrape()
        self.assertEqual(web.calls, 0)
        self.assertEqual(len(self.page._rows), 2)
        self.assertEqual(len(self.store.bom_boards(kind="weld")), 1)

    def test_load_board_without_html_or_picture_shows_a_hint(self):
        self._load()
        board = self.store.bom_boards(kind="weld")[0]
        self.assertTrue(self.page.load_board(board.id))
        self.assertFalse(self.page._picture_view.has_picture())
        self.assertIs(self.page.stack.currentWidget(), self.page._picture_view)
        self.assertIn("打开立创焊接 HTML", self.page.status.text())

    def test_load_board_that_has_html_again_switches_back_to_3d(self):
        """先挑了一块只有板图的板，再挑回有 Html 的那块：右边要切回 3D。"""
        self._load()
        board = self.store.bom_boards(kind="weld")[0]
        web = self._fake_web('{"tables": []}')
        # 切到板图模式（模拟刚挑了另一块没有 Html 的板）
        self.page._show_archive_picture(board, list(self.page._rows))
        self.assertIs(self.page.stack.currentWidget(), self.page._picture_view)
        # 这份档案记着 Html，而且右边正好开着它
        html = self._html()
        self.page._path = str(html)
        self.page._html_store.set(self.page._board_key, str(html))
        self.assertTrue(self.page.load_board(board.id))
        self.assertIs(self.page.stack.currentWidget(), web)
        self.assertFalse(self.page._archive_mode)
        self.assertTrue(self.page._timer.isActive())
        self.assertEqual(len(self.page._rows), 2)

    def test_load_board_clears_the_previous_board_checkmarks(self):
        self._load()
        self.page._welded.add("C1")
        board = self.store.bom_boards(kind="weld")[0]
        self.assertTrue(self.page.load_board(board.id))
        self.assertNotIn("C1", self.page._welded)

    def test_load_board_finds_html_by_archive_name(self):
        """老档案没记着 HTML：exports 里的同名 Html 就当它的 3D 来源。"""
        self._load()
        board = self.store.bom_boards(kind="weld")[0]
        key = self.page._board_key
        self.assertEqual(self.page._html_store.get(key), "")
        exports = Path(self.tmp.name) / "exports"
        exports.mkdir()
        html = exports / f"{board.name}.html"
        html.write_text("<html></html>", encoding="utf-8")
        self.page._rows = []
        self.page._board_key = ""
        opened = []

        def fake_open(path):
            opened.append(path)
            self.page._path = str(path)

        with mock.patch.object(self.page, "open_path", fake_open):
            self.assertTrue(self.page.load_board(board.id))
        self.assertEqual(opened, [str(html)])
        # 老档案只有来源里的标识前缀：核对就按前缀比
        self.assertEqual(self.page._expect_board_prefix, key[:10])
        self.assertEqual(self.page._expect_board_id, board.id)

    def test_load_board_opens_the_html_brought_down_from_cloud(self):
        """云端补下来的 Html 只知道 uid（还没在页面上认过标识）：也能打开。"""
        self._load()
        board = self.store.bom_boards(kind="weld")[0]
        key = self.page._board_key
        html = self._html("from_cloud.html")
        HtmlSourceStore(html_path(self.store.path)).set_file(board.uid, str(html))
        self.page._path = str(self._html("other.html"))
        self.page._rows = []
        self.page._board_key = ""
        opened = []

        def fake_open(path):
            opened.append(path)
            self.page._path = str(path)

        with mock.patch.object(self.page, "open_path", fake_open):
            self.assertTrue(self.page.load_board(board.id))
        self.assertEqual(opened, [str(html)])
        self.assertEqual(self.page._expect_board_prefix, key[:10])
        self.assertEqual(self.page._expect_board_id, board.id)

    def test_board_key_is_not_invented_from_archive_rows(self):
        """页面就停在这块板上时别按档案行瞎算标识：勾选是按页面算的标识存的。"""
        self._load()
        board = self.store.bom_boards(kind="weld")[0]
        html = self._html("live.html")
        HtmlSourceStore(html_path(self.store.path)).set_file(board.uid, str(html))
        self.page._reset_board_state()
        self.page._path = str(html)
        self._fake_web(json.dumps({"tables": []}))
        self.assertTrue(self.page.load_board(board.id))
        # 先空着，等页面读到 BOM 自己算
        self.assertEqual(self.page._board_key, "")
        self.assertTrue(self.page._expect_board_prefix)

    def test_legacy_archive_restores_progress_by_key_prefix(self):
        """老档案只有 10 位前缀：进度是按完整标识存的，认回来才能接着焊。"""
        self._load()
        board = self.store.bom_boards(kind="weld")[0]
        full = self.page._board_key
        token = self.page._row_token(self.page._rows[0])
        # 有库位的行：勾了库位才算「已焊接」（见 _sync_welded）
        self.store.set_weld_record(
            full,
            {
                "solder": [
                    {
                        "token": token,
                        "box": self.box,
                        "row": 0,
                        "col": 0,
                        "before": 20,
                        "used": 0,
                    }
                ]
            },
        )
        # 抹掉「哪个 HTML」的记录，只剩档案来源里那 10 位前缀
        HtmlSourceStore(html_path(self.store.path)).drop(full)
        self.page._reset_board_state()
        self.page._rows = []
        self.page._board_key = ""
        self.assertTrue(self.page.load_board(board.id))
        self.assertEqual(self.page._board_key, full)
        self.assertIn(token, self.page._welded)

    def test_html_with_another_board_falls_back_to_picture(self):
        """记下来的 HTML 里装的是别的板：核对后不能把清单留在别的板上。"""
        self._load()
        board = self.store.bom_boards(kind="weld")[0]
        key = self.page._board_key
        self.store.set_bom_board_image(board.id, png_bytes())
        html = self._html("other.html")
        # 模拟 load_board 打开这份 HTML 之后的状态（页面刚换、还没读到 BOM）
        self.page._reset_board_state()
        self.page._path = str(html)
        self.page._expect_board_prefix = key[:10]
        self.page._expect_board_id = board.id
        payload = json.dumps(
            {
                "tables": [
                    {
                        "headers": HEADERS,
                        "rows": [scraped_row("4K7", "R0805", "R9", 1)],
                    }
                ]
            }
        )
        self.page._scrape_done(self.page._gen, payload)
        self.assertTrue(self.page._archive_mode)
        self.assertTrue(self.page._picture_view.has_picture())
        self.assertIs(self.page.stack.currentWidget(), self.page._picture_view)
        self.assertEqual(self.page._archived_board_id, board.id)
        self.assertEqual(len(self.page._rows), 2)
        self.assertEqual(self.page._bad_html.get(board.id), str(html))
        # 下一次再挑这块板：别再打开这份 HTML 了
        opened = []
        with mock.patch.object(
            self.page, "open_path", lambda path: opened.append(path)
        ):
            self.assertTrue(self.page.load_board(board.id))
        self.assertEqual(opened, [])


if __name__ == "__main__":
    unittest.main()
