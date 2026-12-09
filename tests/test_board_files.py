"""板子档案的附件：立创 Html / BOM / 制版 / 坐标，单独上传替换，且进同步。

覆盖：store 里按角色存取、附件跟着板子快照进 op、板子库弹窗的附件面板、
焊接页在没有 Html 但有制版文件时画光板 3D。
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from stockloc import board_files, gerber  # noqa: E402
from stockloc.importer import parse_bom_text  # noqa: E402
from stockloc.store import Store  # noqa: E402
from stockloc.weld_html import HtmlSourceStore, html_path  # noqa: E402

_app = QApplication.instance() or QApplication([])

BOM_ROWS = [
    ("PCB-A", "PCBA-A", 1),
    ("PCBA-A", "10K-0603", 6),
]

OUTLINE = """%FSLAX46Y46*%
%MOMM*%
%TF.FileFunction,Profile,NP*%
%ADD10C,0.100*%
D10*
G36*
X0Y0D02*
X30000000Y0D01*
X30000000Y20000000D01*
X0Y20000000D01*
X0Y0D01*
G37*
M02*
"""

GERBER_BOM = "父件,子件,用量\nPCB-B,PCBA-B,1\nPCBA-B,100nF-0603,4\n"


def fab_bytes() -> bytes:
    """一份最小的 Gerber 包（只有板框）：解析得出 30×20 mm。"""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "fab.zip"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("board.GKO", OUTLINE)
        return path.read_bytes()


def fab_bytes_with_positions(components) -> bytes:
    """一份带飞针位号面别表的 Gerber 包。"""
    probe = {
        "lengthUnit": "mm",
        "components": {
            "fields": ["COMPONENT_NAME", "LAYER", "X_COORDINATE", "Y_COORDINATE", "ANGLE"],
            "rows": components,
        },
    }
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "fab.zip"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("board.GKO", OUTLINE)
            archive.writestr("FlyingProbeTesting.json", json.dumps(probe))
        return path.read_bytes()


class BoardFileStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "files.db")

    def tearDown(self):
        board_files.clear_cache()
        self.store.conn.close()
        self.tmp.cleanup()

    def test_each_role_is_stored_separately(self):
        board_id = self.store.add_bom_board("控制板", BOM_ROWS, kind="weld")
        self.store.set_bom_board_file(board_id, board_files.BOM, "bom.csv", b"a,b")
        self.store.set_bom_board_file(
            board_id, board_files.FAB, "fab.zip", fab_bytes()
        )
        board = self.store.bom_board(board_id)
        self.assertEqual(sorted(board.files), ["bom", "fab"])
        self.assertEqual(board.file("bom")["name"], "bom.csv")
        self.assertEqual(board.file("fab")["bytes"], len(fab_bytes()))
        found = self.store.bom_board_file(board_id, "bom")
        self.assertEqual(found[0], "bom.csv")
        self.assertEqual(found[1], b"a,b")

    def test_replacing_one_role_keeps_the_others(self):
        board_id = self.store.add_bom_board("控制板", BOM_ROWS)
        self.store.set_bom_board_file(board_id, "cpl", "old.csv", b"old")
        self.store.set_bom_board_file(board_id, "bom", "bom.csv", b"rows")
        self.store.set_bom_board_file(board_id, "cpl", "new.csv", b"new")
        board = self.store.bom_board(board_id)
        self.assertEqual(board.file("cpl")["name"], "new.csv")
        self.assertEqual(board.file("bom")["name"], "bom.csv")

    def test_deleting_a_role_only_removes_that_one(self):
        board_id = self.store.add_bom_board("控制板", BOM_ROWS)
        self.store.set_bom_board_file(board_id, "bom", "bom.csv", b"rows")
        self.store.set_bom_board_file(board_id, "fab", "fab.zip", fab_bytes())
        self.store.set_bom_board_file(board_id, "fab", "", None)
        board = self.store.bom_board(board_id)
        self.assertEqual(sorted(board.files), ["bom"])

    def test_files_travel_with_the_board_snapshot(self):
        """附件只进快照（sha1），不进 op 的字节：一份 op 依旧很小。"""
        board_id = self.store.add_bom_board("控制板", BOM_ROWS)
        self.store.set_bom_board_file(board_id, "bom", "bom.csv", b"rows")
        payload = self.store._board_payload(board_id)
        self.assertIn("files", payload)
        self.assertEqual(payload["files"]["bom"]["name"], "bom.csv")
        self.assertLess(len(str(payload)), 2000)

    def test_missing_files_are_reported_for_the_sync_channel(self):
        board_id = self.store.add_bom_board("控制板", BOM_ROWS)
        self.store.set_bom_board_file(board_id, "bom", "bom.csv", b"rows")
        board = self.store.bom_board(board_id)
        sha1 = board.file("bom")["sha1"]
        self.assertEqual(self.store.missing_board_files(), {})
        # 模拟「附件是别的设备同步来的，只剩 sha1」
        self.store.conn.execute("DELETE FROM bom_board_images WHERE sha1=?", (sha1,))
        self.store.conn.commit()
        self.assertEqual(self.store.missing_board_files(), {sha1: board.uid})

    def test_rows_can_be_replaced_by_a_new_bom(self):
        board_id = self.store.add_bom_board("控制板", BOM_ROWS, root="PCB-A")
        rows, _errors = parse_bom_text(GERBER_BOM, default_parent="PCB-B")
        written = self.store.set_bom_board_rows(board_id, rows)
        board = self.store.bom_board(board_id)
        self.assertEqual(written, 2)
        self.assertEqual(board.rows, 2)
        self.assertEqual(board.name, "控制板")
        self.assertEqual(self.store.bom_board_rows(board_id)[1][1], "100nF-0603")

    def test_empty_rows_are_only_allowed_for_fab_boards(self):
        with self.assertRaisesRegex(ValueError, "BOM 是空的"):
            self.store.add_bom_board("空 BOM", [])

        board_id = self.store.add_bom_board("待上传制版", [], kind="fab")
        board = self.store.bom_board(board_id)
        self.assertEqual(board.kind, "fab")
        self.assertEqual(board.rows, 0)
        self.assertEqual(self.store.bom_board_items(board_id), [])
        self.assertEqual(self.store._board_payload(board_id)["kind"], "fab")

    def test_fab_is_parsed_and_cached(self):
        board_id = self.store.add_bom_board("控制板", BOM_ROWS)
        self.store.set_bom_board_file(
            board_id, board_files.FAB, "fab.zip", fab_bytes()
        )
        board = self.store.bom_board(board_id)
        parsed = board_files.fab(self.store, board)
        self.assertIsNotNone(parsed)
        self.assertAlmostEqual(parsed.width, 30.0, places=2)
        self.assertAlmostEqual(parsed.height, 20.0, places=2)
        # 第二次直接从缓存拿
        again = board_files.fab(self.store, board)
        self.assertIs(again, parsed)

    def test_no_fab_means_no_board(self):
        board_id = self.store.add_bom_board("控制板", BOM_ROWS)
        board = self.store.bom_board(board_id)
        self.assertIsNone(board_files.fab(self.store, board))
        self.assertIsNone(board_files.fab_thumb(self.store, board, None))

    def test_broken_zip_does_not_raise(self):
        board_id = self.store.add_bom_board("控制板", BOM_ROWS)
        self.store.set_bom_board_file(board_id, "fab", "bad.zip", b"not a zip")
        board = self.store.bom_board(board_id)
        self.assertIsNone(board_files.fab(self.store, board))

    def test_materialize_writes_a_file_once(self):
        board_id = self.store.add_bom_board("控制板", BOM_ROWS)
        data = fab_bytes()
        self.store.set_bom_board_file(board_id, "fab", "fab.zip", data)
        board = self.store.bom_board(board_id)
        first = board_files.materialize(self.store, board, "fab")
        self.assertIsNotNone(first)
        self.assertTrue(first.is_file())
        self.assertEqual(first.read_bytes(), data)
        self.assertEqual(board_files.materialize(self.store, board, "fab"), first)


class RoleGuessTest(unittest.TestCase):
    def test_names_point_at_the_right_role(self):
        self.assertEqual(board_files.guess_role("pick_and_place.csv"), "cpl")
        self.assertEqual(board_files.guess_role("坐标文件.xlsx"), "cpl")
        self.assertEqual(board_files.guess_role("Gerber_x.zip"), "fab")
        self.assertEqual(board_files.guess_role("board.GKO"), "fab")
        self.assertEqual(board_files.guess_role("BOM_乐享100V2.csv"), "bom")
        self.assertEqual(
            board_files.guess_role("InteractiveBOM_板_3D.html"), "html"
        )

    def test_ambiguous_csv_uses_the_default_role(self):
        self.assertEqual(board_files.guess_role("a.csv", "bom"), "bom")
        self.assertEqual(board_files.guess_role("a.csv", "cpl"), "cpl")

    def test_clean_name_drops_paths_and_illegal_characters(self):
        self.assertEqual(
            board_files.clean_name("C:/tmp/x/板子?.zip", "fab"), "板子.zip"
        )
        self.assertEqual(board_files.clean_name("", "bom"), "BOM.bin")

    def test_filters_mention_the_suffixes(self):
        self.assertIn("*.html", board_files.filters("html"))
        self.assertIn("*.zip", board_files.filters("fab"))
        self.assertIn("*.csv", board_files.filters("bom"))


class HtmlChannelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "html.db")
        self.html = Path(self.tmp.name) / "board.html"
        self.html.write_text("<html>3D</html>", encoding="utf-8")

    def tearDown(self):
        self.store.conn.close()
        self.tmp.cleanup()

    def test_html_is_found_by_uid(self):
        board_id = self.store.add_bom_board(
            "乐享", BOM_ROWS, kind="weld", source="焊接辅助 · c7acca52ad"
        )
        board = self.store.bom_board(board_id)
        self.assertTrue(board_files.set_html(self.store, board, self.html))
        self.assertEqual(board_files.html_of(self.store, board), self.html)

    def test_html_is_found_by_the_source_prefix(self):
        board_id = self.store.add_bom_board(
            "老档案", BOM_ROWS, kind="weld", source="焊接辅助 · abcd1234ef"
        )
        board = self.store.bom_board(board_id)
        HtmlSourceStore(html_path(self.store.path)).set(
            "abcd1234ef556677", str(self.html)
        )
        self.assertEqual(board_files.html_of(self.store, board), self.html)

    def test_forget_html_removes_the_record(self):
        board_id = self.store.add_bom_board("乐享", BOM_ROWS, kind="weld")
        board = self.store.bom_board(board_id)
        board_files.set_html(self.store, board, self.html)
        self.assertIsNotNone(board_files.html_of(self.store, board))
        self.assertTrue(board_files.forget_html(self.store, board))
        self.assertIsNone(board_files.html_of(self.store, board))


class FilesPanelTest(unittest.TestCase):
    """板子库弹窗右边那块「文件」面板：按角色上传 / 替换 / 删掉。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "panel.db")
        self.board_id = self.store.add_bom_board("控制板", BOM_ROWS)
        from stockloc.ui.bom_library import BoardFilesPanel

        self.panel = BoardFilesPanel(self.store)
        self.panel.set_board(self.store.bom_board(self.board_id))

    def tearDown(self):
        self.panel.deleteLater()
        _app.processEvents()
        board_files.clear_cache()
        self.store.conn.close()
        self.tmp.cleanup()

    def _write(self, name: str, data: bytes | str) -> Path:
        path = Path(self.tmp.name) / name
        if isinstance(data, str):
            path.write_text(data, encoding="utf-8")
        else:
            path.write_bytes(data)
        return path

    def test_each_role_is_uploaded_on_its_own(self):
        self.panel._pick_into(board_files.BOM, self._write("a.csv", b"x,y"))
        self.assertEqual(
            self.store.bom_board(self.board_id).file("bom")["name"], "a.csv"
        )
        self.assertIsNone(
            self.store.bom_board(self.board_id).file("fab")
        )
        self.panel._pick_into(
            board_files.FAB, self._write("b.zip", fab_bytes())
        )
        board = self.store.bom_board(self.board_id)
        self.assertEqual(sorted(board.files), ["bom", "fab"])
        self.assertIn("b.zip", self.panel._rows["fab"][1].text())

    def test_replacing_keeps_one_record_per_role(self):
        first = self._write("v1.csv", b"a,b")
        second = self._write("v2.csv", b"c,d")
        sha_v1 = self.panel._pick_into(board_files.BOM, first)
        self.assertTrue(sha_v1)
        self.panel._pick_into(board_files.BOM, second)
        record = self.store.bom_board(self.board_id).file("bom")
        self.assertEqual(record["name"], "v2.csv")
        self.assertEqual(record["bytes"], 3)
        # 老那份的字节还在内容寻址表里，但档案只认新的这一份
        self.assertEqual(
            len(self.store.bom_board(self.board_id).files), 1
        )

    def test_delete_only_drops_that_role(self):
        self.panel._pick_into(board_files.BOM, self._write("a.csv", "x,y"))
        self.panel._pick_into(board_files.FAB, self._write("b.zip", fab_bytes()))
        self.panel._drop(board_files.FAB)
        board = self.store.bom_board(self.board_id)
        self.assertEqual(sorted(board.files), ["bom"])
        self.panel.set_board(board)
        self.assertIn("还没有", self.panel._rows["fab"][1].text())

    def test_html_goes_through_its_own_channel(self):
        html = self._write("board.html", b"<html>3D</html>")
        self.assertTrue(self.panel._pick_into(board_files.HTML, html))
        board = self.store.bom_board(self.board_id)
        self.assertIsNotNone(board_files.html_of(self.store, board))
        # 存到 board_html/<uid>.html，不在临时目录里
        target = Path(self.tmp.name) / "board_html" / f"{board.uid}.html"
        self.assertTrue(target.is_file())
        # Html 不进附件表（一块板十几 MB，不存第二份）
        self.assertNotIn("html", board.files)
        self.assertIn("board.html", self.panel._rows["html"][1].text())

    def test_bom_upload_can_rebuild_the_rows(self):
        bom = self._write("bom.csv", GERBER_BOM)
        from PySide6.QtWidgets import QMessageBox

        yes = QMessageBox.StandardButton.Yes
        with mock.patch.object(QMessageBox, "question", return_value=yes):
            self.assertTrue(self.panel._pick_into(board_files.BOM, bom))
        board = self.store.bom_board(self.board_id)
        self.assertEqual(board.rows, 2)
        self.assertEqual(self.store.bom_board_rows(self.board_id)[0][0], "PCB-B")

    def test_uploaded_designators_resolve_to_the_exact_archived_part(self):
        from PySide6.QtWidgets import QMessageBox
        from stockloc.ui.weld_page import WeldPage

        path = self._write("parts.csv", 'Parent,Child,Quantity,Value,MPN,Footprint,Designator\n'
                           'MAIN,A,2,1nF,C99,0603,"C10,C11"\n'
                           'MAIN,B,3,100nF,C88,0402,C1\n')
        before = self.store.bom_board_items(self.board_id)
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            self.panel._pick_into(board_files.BOM, path)
        self.assertEqual(self.store.bom_board_items(self.board_id), before)
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            self.panel._pick_into(board_files.BOM, path)
        items = self.store.bom_board_items(self.board_id)
        self.assertEqual([(r['parent'], r['child'], r['qty']) for r in items],
                         [('MAIN', 'A', 2), ('MAIN', 'B', 3)])
        page = WeldPage(self.store)
        self.addCleanup(page.close)
        self.assertTrue(page.load_board(self.board_id))
        c1, c10 = page._row_for_ref('C1'), page._row_for_ref('C10')
        self.assertEqual((c1.value, c1.model, c1.footprint, c1.usage), ('100nF', 'C88', '0402', 3))
        self.assertEqual((c10.value, c10.model, c10.refs), ('1nF', 'C99', ['C10', 'C11']))
        self.assertIsNone(page._row_for_ref('C99'))

    def test_uploaded_excel_reads_top_and_bottom_designators(self):
        from openpyxl import Workbook
        from PySide6.QtWidgets import QMessageBox

        path = Path(self.tmp.name) / '双面.xlsx'
        book = Workbook()
        book.active.append(['型号', '参数', '顶面位号', '底面位号', '封装', '数量'])
        book.active.append(['CAP-A', '10nF', 'C1', 'C10', '0603', 4])
        book.save(path)
        book.close()
        with mock.patch.object(QMessageBox, 'information'), mock.patch.object(
            QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes
        ) as confirm:
            self.assertTrue(self.panel._pick_into(board_files.BOM, path))
            confirm.assert_called_once()
        item, = self.store.bom_board_items(self.board_id)
        self.assertEqual((item['top'], item['bottom'], item['refs']), (['C1'], ['C10'], ['C1', 'C10']))
        self.assertEqual((item['model'], item['value'], item['footprint'], item['qty']),
                         ('CAP-A', '10nF', '0603', 4))
        self.assertTrue(item['parent'] and item['child'])

    def test_panel_says_when_nothing_is_selected(self):
        self.panel.set_board(None)
        self.assertFalse(self.panel._rows["bom"][2].isEnabled())
        self.assertTrue(self.panel.empty.isVisibleTo(self.panel))

    def test_failed_html_removal_preserves_name_and_does_not_emit_change(self):
        self.panel._pick_into(board_files.HTML, self._write("a.html", "A"))
        changed = mock.Mock()
        self.panel.changed.connect(changed)
        with mock.patch.object(board_files, "forget_html", return_value=False):
            self.assertFalse(self.panel._drop(board_files.HTML))
        changed.assert_not_called()
        self.assertEqual(self.panel._html_names[self.board_id], "a.html")


class FabBoardCreationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "library.db")
        from stockloc.ui.bom_library import BomLibraryDialog

        self.dialog = BomLibraryDialog(self.store)

    def tearDown(self):
        self.dialog.deleteLater()
        _app.processEvents()
        self.store.conn.close()
        self.tmp.cleanup()

    def test_create_board_entry_adds_empty_fab_board_and_selects_it(self):
        from PySide6.QtWidgets import QInputDialog, QPushButton

        self.dialog.search.setText("找不到新板的搜索词")
        with mock.patch.object(
            QInputDialog, "getText", return_value=("Gerber-only", True)
        ):
            next(b for b in self.dialog.findChildren(QPushButton) if b.text() == "新建板子").click()

        board = self.store.bom_board(self.dialog.chosen)
        self.assertIsNotNone(board)
        self.assertEqual(board.name, "Gerber-only")
        self.assertEqual(board.kind, "fab")
        self.assertEqual(board.rows, 0)
        self.assertEqual(self.dialog.files_panel._board.id, board.id)
        self.assertEqual([c.board.id for c in self.dialog._cards if c.property("selected")], [board.id])

    def test_delete_from_attachment_menu_only_affects_the_selected_board(self):
        from PySide6.QtCore import Qt, QTimer
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QFileDialog, QMessageBox
        from stockloc.ui.bom_library import BomLibraryDialog

        a = self.store.add_bom_board("板 A", BOM_ROWS)
        b = self.store.add_bom_board("板 B", BOM_ROWS)
        self.dialog._reload()
        self.dialog.show()
        panel = self.dialog.files_panel
        _, label, upload, more = panel._rows[board_files.HTML]
        for board_id, content in ((b, b"B"), (a, b"A")):
            card = next(c for c in self.dialog._cards if c.board.id == board_id)
            QTest.mouseClick(card, Qt.MouseButton.LeftButton)
            path = Path(self.tmp.name) / "same.html"
            path.write_bytes(content)
            with mock.patch.object(QFileDialog, "getOpenFileName", return_value=(str(path), "")):
                upload.click()
            self.assertEqual(self.dialog.chosen, board_id)
            self.assertIn("same.html", label.text())

        def select_delete():
            menu = QApplication.activePopupWidget()
            action = next(item for item in menu.actions() if item.text() == "删掉这份")
            QTest.mouseClick(menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(action).center())

        with mock.patch.object(QMessageBox, "question") as confirm:
            QTimer.singleShot(0, lambda: QTest.keyClick(QApplication.activePopupWidget(), Qt.Key.Key_Escape))
            more.click()
            confirm.assert_not_called()
            for answer in (QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes):
                confirm.return_value = answer
                QTimer.singleShot(0, select_delete)
                more.click()
                self.assertEqual(self.dialog.chosen, a)
                if answer == QMessageBox.StandardButton.No:
                    self.assertIn("same.html", label.text())
                    self.assertEqual(panel._read(board_files.HTML)[1], b"A")
            self.assertEqual(confirm.call_count, 2)
        self.assertNotIn(a, panel._html_names)
        self.assertEqual(panel._html_names[b], "same.html")
        self.assertEqual(label.text(), "还没有")

        self.dialog.close()
        self.dialog.deleteLater()
        self.dialog = BomLibraryDialog(self.store, current_id=a)
        self.assertEqual(self.dialog.files_panel._rows[board_files.HTML][1].text(), "还没有")
        self.assertIsNone(board_files.html_of(self.store, self.store.bom_board(a)))
        self.assertEqual(board_files.html_of(self.store, self.store.bom_board(b)).read_bytes(), b"B")


class FabBoardViewTest(unittest.TestCase):
    """没有 Html、有制版文件：右边画这块板的一比一 3D，而不是一张贴图。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "fab.db")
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
        board_files.clear_cache()
        self.store.conn.close()
        self.tmp.cleanup()

    def _weld_board(self, with_fab: bool = True):
        board_id = self.store.add_bom_board(
            "灯板",
            [{"top": ["R1"], "value": "10K", "footprint": "0603"}],
            kind="weld",
            source="焊接辅助 · 891c9adf75",
        )
        if with_fab:
            self.store.set_bom_board_file(
                board_id, board_files.FAB, "fab.zip", fab_bytes()
            )
        return self.store.bom_board(board_id)

    def test_fab_board_shows_component_location_overlay(self):
        board = self._weld_board()
        rows = self.wp.rows_from_dicts(self.store.bom_board_items(board.id))
        self.assertTrue(rows)
        self.page._show_archive_picture(board, rows, why="找不到立创 Html")
        self.assertIs(self.page.stack.currentWidget(), self.page._fab_view)
        self.assertTrue(self.page._fab_view.has_board())
        self.assertIn("位置框", self.page.status.text())
        self.assertIn("制版文件", self.page.file_label.toolTip())

    def test_cpl_locations_are_overlaid_and_highlighted_by_group(self):
        board_id = self.store.add_bom_board(
            "灯板",
            [{"top": ["R1", "R2"], "value": "10K", "footprint": "0603"}],
            kind="weld",
        )
        self.store.set_bom_board_file(
            board_id, board_files.FAB, "fab.zip", fab_bytes()
        )
        cpl = (
            "Designator,Comment,Footprint,Mid X,Mid Y,Layer,Rotation\n"
            "R1,10K,0603,10,20,Top,0\n"
            "R2,10K,0603,20,20,Top,90\n"
        )
        self.store.set_bom_board_file(
            board_id, board_files.CPL, "positions.csv", cpl.encode("utf-8")
        )
        board = self.store.bom_board(board_id)
        rows = self.wp.rows_from_dicts(self.store.bom_board_items(board_id))
        self.page._rows = rows
        self.page._show_archive_picture(board, rows)

        marks = self.page._fab_view._placements
        self.assertEqual([mark.ref for mark in marks], ["R1", "R2"])
        self.assertEqual(
            [(mark.x, mark.y, mark.side) for mark in marks],
            [(10.0, 20.0, "top"), (20.0, 20.0, "top")],
        )
        self.page._focus_group(self.page._row_token(rows[0]))
        self.assertEqual(self.page._fab_view._selected, {"R1", "R2"})

    def test_fab_view_side_buttons_switch_gerber_layers(self):
        board = self._weld_board()
        rows = self.wp.rows_from_dicts(self.store.bom_board_items(board.id))
        self.page._show_archive_picture(board, rows)

        self.page._model_side("bottom")

        self.assertEqual(self.page._fab_view.side(), "bottom")
        self.assertTrue(self.page.bottom_btn.isChecked())

    def test_without_fab_it_falls_back_to_the_picture(self):
        board = self._weld_board(with_fab=False)
        rows = self.wp.rows_from_dicts(self.store.bom_board_items(board.id))
        self.store.set_bom_board_image(board.id, b"\x89PNG-raster")
        self.page._show_archive_picture(board, rows, why="找不到立创 Html")
        self.assertIs(self.page.stack.currentWidget(), self.page._picture_view)

    def test_loading_the_board_wires_the_3d_model(self):
        board = self._weld_board()
        self.page._rows = []
        self.page._board_key = ""
        with mock.patch.object(self.page, "_ensure_web", lambda: self.page.stack):
            self.assertTrue(self.page.load_board(board.id))
        self.assertIs(self.page.stack.currentWidget(), self.page._fab_view)
        self.assertEqual(len(self.page._rows), 1)

    def test_loading_archive_rows_uses_flying_probe_faces(self):
        board_id = self.store.add_bom_board(
            "双面板",
            [
                {
                    "refs": ["R1", "C1"],
                    "top": ["R1", "C1"],
                    "value": "10K",
                    "footprint": "0603",
                    "qty": 2,
                },
                {"refs": ["R2", "C2"], "value": "4.7K", "footprint": "0603", "qty": 2},
            ],
            kind="weld",
        )
        self.store.set_bom_board_file(
            board_id,
            board_files.FAB,
            "fab.zip",
            fab_bytes_with_positions(
                [
                    ["R1", "T", 2, 2, 0],
                    ["C1", "B", 5, 2, 0],
                    ["R2", "T", 8, 2, 0],
                    ["C2", "B", 11, 2, 0],
                ]
            ),
        )

        self.assertTrue(self.page.load_board(board_id))

        by_ref = {ref: row for row in self.page._rows for ref in row.refs}
        self.assertEqual(by_ref["R1"].top_refs, ["R1"])
        self.assertEqual(by_ref["R1"].bottom_refs, [])
        self.assertEqual(by_ref["C1"].top_refs, [])
        self.assertEqual(by_ref["C1"].bottom_refs, ["C1"])
        self.assertEqual(by_ref["R2"].top_refs, ["R2"])
        self.assertEqual(by_ref["C2"].bottom_refs, ["C2"])

    def test_incomplete_or_ambiguous_probe_faces_do_not_reassign_archive_refs(self):
        board_id = self.store.add_bom_board(
            "面别不完整",
            [
                {
                    "refs": ["R1", "C1", "X1"],
                    "top": ["R1", "C1", "X1"],
                    "value": "10K",
                    "footprint": "0603",
                },
                {"refs": ["C2"], "top": ["C2"], "value": "100nF", "footprint": "0603"},
            ],
            kind="weld",
        )
        self.store.set_bom_board_file(
            board_id,
            board_files.FAB,
            "fab.zip",
            fab_bytes_with_positions(
                [
                    ["R1", "T", 2, 2, 0],
                    ["C1", "B", 5, 2, 0],
                    ["C2", "T", 8, 2, 0],
                    ["C2", "B", 8, 2, 0],
                ]
            ),
        )

        self.assertTrue(self.page.load_board(board_id))

        by_value = {row.value: row for row in self.page._rows}
        self.assertEqual(by_value["10K"].top_refs, ["R1", "C1", "X1"])
        self.assertEqual(by_value["10K"].bottom_refs, [])
        self.assertEqual(by_value["100nF"].top_refs, ["C2"])
        self.assertEqual(by_value["100nF"].bottom_refs, [])

    def test_through_hole_rows_keep_one_group_after_face_assignment(self):
        board_id = self.store.add_bom_board(
            "直插双面",
            [
                {
                    "refs": ["J1", "J2"],
                    "top": ["J1", "J2"],
                    "value": "HDR",
                    "footprint": "DIP-2",
                    "qty": 2,
                }
            ],
            kind="weld",
        )
        self.store.set_bom_board_file(
            board_id,
            board_files.FAB,
            "fab.zip",
            fab_bytes_with_positions([["J1", "T", 2, 2, 0], ["J2", "B", 5, 2, 0]]),
        )

        self.assertTrue(self.page.load_board(board_id))

        self.assertEqual(len(self.page._rows), 1)
        row = self.page._rows[0]
        self.assertEqual(row.top_refs, ["J1"])
        self.assertEqual(row.bottom_refs, ["J2"])
        self.assertTrue(self.wp.is_through_hole(row))

    def test_broken_fab_still_loads_the_board(self):
        board = self._weld_board(with_fab=False)
        self.store.set_bom_board_file(board.id, "fab", "bad.zip", b"not a zip")
        board = self.store.bom_board(board.id)
        rows = self.wp.rows_from_dicts(self.store.bom_board_items(board.id))
        self.page._show_archive_picture(board, rows)
        self.assertIs(self.page.stack.currentWidget(), self.page._picture_view)
        self.assertTrue(self.page._archive_mode)

    def test_fab_only_archive_opens_without_bom_refs(self):
        board_id = self.store.add_bom_board("纯制版", [], kind="fab")
        self.store.set_bom_board_file(
            board_id, board_files.FAB, "fab.zip", fab_bytes()
        )

        with mock.patch.object(
            self.wp.QMessageBox, "information", side_effect=AssertionError
        ):
            self.assertTrue(self.page.load_board(board_id))

        self.assertEqual(self.page._rows, [])
        self.assertIs(self.page.stack.currentWidget(), self.page._fab_view)
        self.assertTrue(self.page._fab_view.has_board())

    def test_fab_only_archive_without_gerber_keeps_existing_warning(self):
        board_id = self.store.add_bom_board("缺制版", [], kind="fab")
        with mock.patch.object(self.wp.QMessageBox, "information") as warning:
            self.assertFalse(self.page.load_board(board_id))
        warning.assert_called_once()
        self.assertEqual(
            warning.call_args.args[1], "这份档案在位号上没有记录"
        )


    def test_cpl_from_the_board_is_used_for_machine_mode(self):
        board_id = self.store.add_bom_board(
            "灯板",
            [{"top": ["R1"], "value": "10K", "footprint": "0603"}],
            kind="weld",
            source="焊接辅助 · 891c9adf75",
        )
        cpl = (
            "Designator,Comment,Footprint,Mid X,Mid Y,Layer,Rotation\n"
            "R1,10K,0603,10,20,Top,0\n"
        )
        self.store.set_bom_board_file(
            board_id, board_files.CPL, "cpl.csv", cpl.encode("utf-8")
        )
        self.page._rows = self.wp.rows_from_dicts(
            self.store.bom_board_items(board_id)
        )
        self.page._archived_board_id = board_id
        self.page._board_key = "key-1"
        self.page._restore_machine()
        self.assertEqual(self.page._machine["refs"], ["R1"])
        self.assertEqual(self.page._machine["file"], "cpl.csv")

    def test_broken_cpl_is_ignored(self):
        board_id = self.store.add_bom_board(
            "灯板", [{"top": ["R1"], "value": "10K"}], kind="weld"
        )
        self.store.set_bom_board_file(board_id, "cpl", "bad.csv", b"\x00\x01")
        self.page._archived_board_id = board_id
        self.page._board_key = "key-1"
        self.page._rows = []
        self.page._restore_machine()
        self.assertEqual(self.page._machine, {})


if __name__ == "__main__":
    unittest.main()
