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
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from stockloc import weld as wl  # noqa: E402
from stockloc.store import Store  # noqa: E402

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

        class FakeWeb:
            calls = 0

            def evaluate_js(self, script, callback=None):
                FakeWeb.calls += 1
                if callback is not None:
                    callback({"success": True, "result": payload})

        page._web = FakeWeb()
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


if __name__ == "__main__":
    unittest.main()
