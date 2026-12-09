"""档案 → 立创 HTML 来源记录：板子库挑板子时靠它把 3D 换成对应的板子。"""

from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from stockloc.board_files import forget_html, html_of
from stockloc.weld_html import HTML_FILE, HtmlSourceStore, html_path


class HtmlSourceStoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.path = html_path(self.dir / "stock.db")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_path_sits_next_to_the_database(self):
        self.assertEqual(self.path, self.dir / HTML_FILE)

    def test_set_and_get_roundtrip(self):
        store = HtmlSourceStore(self.path)
        self.assertEqual(store.set("abc", "/tmp/a.html"), "/tmp/a.html")
        self.assertEqual(store.get("abc"), "/tmp/a.html")
        # 换个实例（相当于重开软件）还得记得
        self.assertEqual(HtmlSourceStore(self.path).get("abc"), "/tmp/a.html")

    def test_empty_key_or_path_is_ignored(self):
        store = HtmlSourceStore(self.path)
        self.assertEqual(store.set("", "/tmp/a.html"), "")
        self.assertEqual(store.set("abc", ""), "")
        self.assertFalse(self.path.exists())

    def test_rewriting_the_same_path_does_not_save_again(self):
        store = HtmlSourceStore(self.path)
        store.set("abc", "/tmp/a.html")
        stamp = self.path.stat().st_mtime_ns
        store.set("abc", "/tmp/a.html")
        self.assertEqual(self.path.stat().st_mtime_ns, stamp)

    def test_existing_only_when_the_file_is_still_there(self):
        file = self.dir / "board.html"
        file.write_text("<html></html>", encoding="utf-8")
        store = HtmlSourceStore(self.path)
        store.set("abc", str(file))
        self.assertEqual(store.existing("abc"), file)
        # 文件被删 / 挪走：路径还记着，但不能再拿它去打开
        store.set("def", str(self.dir / "gone.html"))
        self.assertIsNone(store.existing("def"))
        self.assertEqual(store.get("def"), str(self.dir / "gone.html"))

    def test_drop_forgets_one_board(self):
        store = HtmlSourceStore(self.path)
        store.set("abc", "/tmp/a.html")
        store.set("def", "/tmp/b.html")
        self.assertTrue(store.drop("abc"))
        self.assertFalse(store.drop("abc"))
        again = HtmlSourceStore(self.path)
        self.assertEqual(again.get("abc"), "")
        self.assertEqual(again.get("def"), "/tmp/b.html")

    def test_forget_html_removes_legacy_prefix_mapping_only_for_this_board(self):
        old_file = self.dir / "old.html"
        other_file = self.dir / "other.html"
        old_file.write_text("<html>old</html>", encoding="utf-8")
        other_file.write_text("<html>other</html>", encoding="utf-8")
        store = HtmlSourceStore(self.path)
        store.set("c7acca52adf77161", str(old_file))
        store.set("d8bbdd63be", str(other_file))
        board = SimpleNamespace(
            id=1, uid="board-1", source="焊接辅助 · c7acca52ad"
        )
        library = SimpleNamespace(path=self.dir / "stock.db")

        self.assertEqual(html_of(library, board), old_file)
        self.assertTrue(forget_html(library, board))
        self.assertIsNone(html_of(library, board))
        self.assertEqual(HtmlSourceStore(self.path).get("d8bbdd63be"), str(other_file))

    def test_forget_html_without_uid_removes_matching_prefix_records(self):
        old_file = self.dir / "old.html"
        old_file.write_text("<html>old</html>", encoding="utf-8")
        store = HtmlSourceStore(self.path)
        store.set("c7acca52adf77161", str(old_file))
        board = SimpleNamespace(
            id=1, uid="", source="焊接辅助 · c7acca52ad"
        )
        library = SimpleNamespace(path=self.dir / "stock.db")

        self.assertEqual(html_of(library, board), old_file)
        self.assertTrue(forget_html(library, board))
        self.assertIsNone(html_of(library, board))

    def test_same_prefix_does_not_confer_ownership(self):
        library = SimpleNamespace(path=self.dir / "stock.db")
        sources = HtmlSourceStore(self.path)
        foreign = self.dir / "foreign.html"
        legacy = self.dir / "legacy.html"
        foreign.touch()
        legacy.touch()
        sources.set("12345678aa", foreign, "other")
        for uid in ("mine", ""):
            with self.subTest(uid=uid):
                board = SimpleNamespace(uid=uid, source="焊接辅助 · 12345678")
                self.assertIsNone(html_of(library, board))
                sources.set("12345678bb", legacy)
                self.assertEqual(html_of(library, board), legacy)
                self.assertTrue(forget_html(library, board))
                self.assertIsNone(html_of(library, board))
                self.assertEqual(HtmlSourceStore(self.path).find_by_uid("other")[1], foreign)

    def test_broken_file_is_treated_as_empty(self):
        self.path.write_text("{ not json", encoding="utf-8")
        store = HtmlSourceStore(self.path)
        self.assertEqual(store.get("abc"), "")
        store.set("abc", "/tmp/a.html")
        self.assertEqual(HtmlSourceStore(self.path).get("abc"), "/tmp/a.html")

    def test_foreign_records_are_skipped(self):
        self.path.write_text(
            '{"version": 1, "boards": {"abc": 3, "def": "  ", "ghi": "/tmp/c.html"}}',
            encoding="utf-8",
        )
        store = HtmlSourceStore(self.path)
        self.assertEqual(store.get("abc"), "")
        self.assertEqual(store.get("def"), "")
        self.assertEqual(store.get("ghi"), "/tmp/c.html")

    # ---- uid（云存档按它传 Html）与「云端补下来的那份」 ----
    def test_uid_is_saved_with_the_path(self):
        store = HtmlSourceStore(self.path)
        store.set("c7acca52adf77161", "/tmp/a.html", "board-1")
        again = HtmlSourceStore(self.path)
        self.assertEqual(again.get("c7acca52adf77161"), "/tmp/a.html")
        self.assertEqual(again.uid("c7acca52adf77161"), "board-1")

    def test_uid_can_be_filled_in_later(self):
        store = HtmlSourceStore(self.path)
        store.set("abc", "/tmp/a.html")
        self.assertTrue(store.set_uid("abc", "uid-9"))
        self.assertFalse(store.set_uid("abc", "uid-9"))
        self.assertFalse(store.set_uid("nope", "uid-9"))
        self.assertEqual(HtmlSourceStore(self.path).uid("abc"), "uid-9")

    def test_drop_uid_persists_a_tombstone_without_a_local_mapping(self):
        store = HtmlSourceStore(self.path)

        self.assertTrue(store.drop_uid("uid-deleted"))
        self.assertEqual(store.deleted_uids(), {"uid-deleted"})
        self.assertEqual(HtmlSourceStore(self.path).deleted_uids(), {"uid-deleted"})
        self.assertFalse(store.drop_uid("uid-deleted"))

    def test_re_registering_uid_clears_its_tombstone(self):
        store = HtmlSourceStore(self.path)
        store.drop_uid("uid-1")

        store.set("board-key", "/tmp/board.html", "uid-1")
        self.assertEqual(store.deleted_uids(), set())
        self.assertEqual(HtmlSourceStore(self.path).restored_uids(), {"uid-1"})
        store.drop_uid("uid-1")
        again = HtmlSourceStore(self.path)
        self.assertEqual(again.restored_uids(), set())
        self.assertEqual(again.deleted_uids(), {"uid-1"})
        store.set_file("uid-1", "/tmp/downloaded.html")
        self.assertEqual(store.deleted_uids(), set())
        self.assertEqual(HtmlSourceStore(self.path).restored_uids(), {"uid-1"})

    def test_clear_restored_acknowledges_only_one_uid_and_keeps_its_file(self):
        sync = HtmlSourceStore(self.path)
        editor = HtmlSourceStore(self.path)
        for uid in ("uid-1", "uid-2"):
            editor.drop_uid(uid)
            editor.set_file(uid, f"/tmp/{uid}.html")

        self.assertTrue(sync.clear_restored("uid-1"))
        self.assertFalse(sync.clear_restored("uid-1"))
        again = HtmlSourceStore(self.path)
        self.assertEqual(again.restored_uids(), {"uid-2"})
        self.assertEqual(again.files_by_uid()["uid-1"], "/tmp/uid-1.html")

    def test_download_and_key_registration_without_tombstone_are_not_restores(self):
        store = HtmlSourceStore(self.path)
        store.set_file("uid-1", "/tmp/downloaded.html")
        self.assertEqual(HtmlSourceStore(self.path).restored_uids(), set())
        store.set("board-key", "/tmp/downloaded.html", "uid-1")
        self.assertEqual(HtmlSourceStore(self.path).restored_uids(), set())

    def test_drop_uid_can_skip_or_clear_tombstone(self):
        store = HtmlSourceStore(self.path)
        store.drop_uid("uid-1", deleted=False)
        self.assertEqual(store.deleted_uids(), set())

        store.drop_uid("uid-1")
        self.assertEqual(store.deleted_uids(), {"uid-1"})
        store.drop_uid("uid-1", deleted=False)
        self.assertEqual(HtmlSourceStore(self.path).deleted_uids(), set())

    def test_same_mapping_re_registration_persists_tombstone_clear(self):
        store = HtmlSourceStore(self.path)
        store.set("board-key", "/tmp/board.html", "uid-1")
        store.drop_uid("uid-1")
        store.set("board-key", "/tmp/board.html", "uid-1")
        self.assertEqual(HtmlSourceStore(self.path).deleted_uids(), set())

        store.drop_uid("uid-1")
        store.set_file("uid-1", "/tmp/board.html")
        self.assertEqual(HtmlSourceStore(self.path).deleted_uids(), set())

    def test_find_by_prefix_needs_a_long_enough_prefix(self):
        file = self.dir / "board.html"
        file.write_text("<html></html>", encoding="utf-8")
        store = HtmlSourceStore(self.path)
        store.set("c7acca52adf77161", str(file))
        self.assertEqual(store.find("c7acca52ad"), ("c7acca52adf77161", file))
        # 太短的前缀不猜：十有八九会认到别的板上
        self.assertIsNone(store.find("c7acca"))
        self.assertIsNone(store.find("ffffffff"))

    def test_find_by_uid_prefers_the_keyed_record(self):
        one = self.dir / "one.html"
        two = self.dir / "two.html"
        for file in (one, two):
            file.write_text("<html></html>", encoding="utf-8")
        store = HtmlSourceStore(self.path)
        store.set_file("uid-1", str(one))
        self.assertEqual(store.find_by_uid("uid-1"), ("", one))
        store.set("c7acca52adf77161", str(two), "uid-1")
        self.assertEqual(store.find_by_uid("uid-1"), ("c7acca52adf77161", two))
        # 并进 boards 之后那份「还不知道标识」的记录就不留了
        self.assertEqual(HtmlSourceStore(self.path).files_by_uid(), {})

    def test_downloaded_file_is_listed_for_upload(self):
        file = self.dir / "board.html"
        file.write_text("<html></html>", encoding="utf-8")
        store = HtmlSourceStore(self.path)
        store.set_file("uid-1", str(file))
        store.set_file("uid-2", str(self.dir / "gone.html"))
        self.assertEqual(HtmlSourceStore(self.path).by_uid(), {"uid-1": str(file)})

    def test_downloaded_file_moves_when_a_keyed_path_is_known(self):
        one = self.dir / "one.html"
        two = self.dir / "two.html"
        for file in (one, two):
            file.write_text("<html></html>", encoding="utf-8")
        store = HtmlSourceStore(self.path)
        store.set("abc", str(one), "uid-1")
        self.assertEqual(store.set_file("uid-1", str(two)), str(two))
        self.assertEqual(store.get("abc"), str(two))
        self.assertEqual(store.files_by_uid(), {})

    def test_reload_picks_up_a_file_written_by_another_thread(self):
        file = self.dir / "board.html"
        file.write_text("<html></html>", encoding="utf-8")
        mine = HtmlSourceStore(self.path)
        other = HtmlSourceStore(self.path)
        other.set_file("uid-1", str(file))
        self.assertIsNone(mine.find_by_uid("uid-1"))
        mine.reload()
        self.assertEqual(mine.find_by_uid("uid-1"), ("", file))

    def test_two_threads_do_not_lose_each_others_records(self):
        """同步线程和界面线程都会写这份文件：读改写必须串起来。"""

        def worker(tag: str) -> None:
            store = HtmlSourceStore(self.path)
            for i in range(20):
                store.set(f"{tag}{i:02d}", f"/tmp/{tag}{i}.html")

        threads = [
            threading.Thread(target=worker, args=(tag,)) for tag in ("a", "b")
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        saved = HtmlSourceStore(self.path)
        for tag in ("a", "b"):
            for i in range(20):
                self.assertEqual(saved.get(f"{tag}{i:02d}"), f"/tmp/{tag}{i}.html")


class WeldPageHtmlIsolationTest(unittest.TestCase):
    def setUp(self):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from stockloc.store import Store
        from stockloc.ui import weld_page

        self.app = QApplication.instance() or QApplication([])
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / "archive.db")
        self.addCleanup(self.store.conn.close)
        self.wp = weld_page

    def page(self):
        page = self.wp.WeldPage(self.store)
        self.addCleanup(page.close)
        return page

    def test_gerber_with_refs_prefers_local_preview_until_html_is_bound(self):
        from stockloc.board_files import save_html
        from tests.test_board_files import fab_bytes

        board_id = self.store.add_bom_board("demo", [{"top": ["R1"], "value": "10K"}], kind="weld")
        self.store.set_bom_board_file(board_id, "fab", "board.zip", fab_bytes())
        board = self.store.bom_board(board_id)
        exports = Path(self.tmp.name) / "exports"
        exports.mkdir()
        (exports / "demo.html").touch()
        page = self.page()
        with mock.patch.object(page, "_guess_html", wraps=page._guess_html) as guess, mock.patch.object(
            page, "_matched_html"
        ) as match, mock.patch.object(page, "open_path") as opened:
            self.assertTrue(page.load_board(board_id))
            guess.assert_not_called()
            match.assert_not_called()
            opened.assert_not_called()
        self.assertIs(page.stack.currentWidget(), page._fab_view)
        self.assertEqual(page._rows[0].refs, ["R1"])

        bound = save_html(self.store, board, "bound.html", b"<html></html>")
        with mock.patch.object(page, "open_path", side_effect=lambda p: setattr(page, "_path", p)) as opened:
            self.assertTrue(page.load_board(board_id))
            opened.assert_called_once_with(str(bound))

    def test_deleted_html_stays_deleted_on_archive_reopen_and_late_scrape(self):
        board_id = self.store.add_bom_board("demo", [{"top": ["R1"], "value": "10K"}], kind="weld")
        board = self.store.bom_board(board_id)
        exports = Path(self.tmp.name) / "exports"
        exports.mkdir()
        old = exports / "demo.html"
        old.touch()
        page = self.page()
        page._path = str(old)
        page._board_key = "12345678aa"
        page._archived_board_id = board.id
        page._remember_html_source()
        self.assertEqual(html_of(self.store, board), old)
        forget_html(self.store, board)
        page._remember_html_source()

        reopened = self.page()
        with mock.patch.object(reopened, "open_path") as opened, mock.patch.object(
            self.wp.html_match, "find"
        ) as match, mock.patch.object(self.wp.board_scene, "load") as scene:
            self.assertTrue(reopened.load_board(board.id))
            opened.assert_not_called()
            match.assert_not_called()
            scene.assert_not_called()
        self.assertTrue(reopened._archive_mode)
        self.assertIsNone(html_of(self.store, board))
        sources = HtmlSourceStore(html_path(self.store.path))
        self.assertEqual(sources.deleted_uids(), {board.uid})
        self.assertEqual(sources.restored_uids(), set())

    def test_html_only_reopen_requires_binding_and_manual_upload_restores_it(self):
        from stockloc.board_files import save_html

        board_id = self.store.add_bom_board("demo", [], kind="fab", source="焊接辅助 · 12345678")
        board = self.store.bom_board(board_id)
        sources = HtmlSourceStore(html_path(self.store.path))
        foreign = Path(self.tmp.name) / "foreign.html"
        foreign.touch()
        sources.set("12345678aa", foreign, "other")
        page = self.page()
        with mock.patch.object(self.wp.QMessageBox, "information"), mock.patch.object(page, "_guess_html") as guess:
            self.assertFalse(page.load_board(board_id))
            guess.assert_not_called()
        forget_html(self.store, board)
        target = save_html(self.store, board, "new.html", b"<html></html>")
        sources.reload()
        self.assertEqual(sources.restored_uids(), {board.uid})
        reopened = self.page()
        with mock.patch.object(reopened, "open_path", side_effect=lambda p: setattr(reopened, "_path", p)) as opened:
            self.assertTrue(reopened.load_board(board_id))
            opened.assert_called_once_with(str(target))
        self.assertEqual(reopened._expect_board_id, board.id)

    def test_html_only_board_keeps_its_identity_when_the_page_reports_refs(self):
        from stockloc.board_files import save_html

        board_id = self.store.add_bom_board("demo", [], kind="fab")
        save_html(self.store, self.store.bom_board(board_id), "board.html", b"<html></html>")
        page = self.page()
        with mock.patch.object(page, "open_path", side_effect=lambda p: setattr(page, "_path", p)):
            self.assertTrue(page.load_board(board_id))
        page._scrape_done(page._gen, {"pcbdata": {"bom": {"F": [{"refs": ["R1"], "value": "10K"}]}}})
        self.assertEqual(page._rows[0].refs, ["R1"])
        self.assertEqual(page._archived_board_id, board_id)
        self.assertEqual([board.id for board in self.store.bom_boards()], [board_id])


if __name__ == "__main__":
    unittest.main()
