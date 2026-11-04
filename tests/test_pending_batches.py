"""待入库批次：迁移、命名、分组页、重命名/删除。"""

from __future__ import annotations

try:
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import re
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QLabel, QMessageBox

from stockloc.store import Store
from stockloc.ui.pending_batch_dialog import PendingBatchNameDialog
from stockloc.ui.pending_page import PendingPage

_app = QApplication.instance() or QApplication([])


class PendingBatchStoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "pending.db"
        self.store = Store(self.path)

    def tearDown(self) -> None:
        self.store.conn.close()
        self.tmp.cleanup()

    def test_manual_pending_gets_history_batch(self) -> None:
        self.store.set_pending("10K-0603", True, 5)
        batches = self.store.pending_batches()
        self.assertEqual([batch.name for batch in batches], ["历史数据"])
        self.assertEqual(
            self.store.pending_batch_name_for_pn("10K-0603"), "历史数据"
        )
        self.assertEqual(self.store.pending_parts(batches[0].id), {"10K-0603"})

    def test_create_unique_rename_and_delete(self) -> None:
        first = self.store.create_pending_batch(
            "第一批", "入库页", [("10K-0603", 5), ("1uF-0805", 3)]
        )
        second = self.store.create_pending_batch(
            "第一批", "入库页", [("22uF-0805", 2)]
        )
        names = [batch.name for batch in self.store.pending_batches()]
        self.assertIn("第一批", names)
        self.assertIn("第一批#2", names)
        self.assertEqual(
            self.store.pending_parts(second), {"22uF-0805"}
        )
        self.store.rename_pending_batch(second, "第二批")
        self.assertEqual(
            self.store.pending_batch_name_for_pn("22uF-0805"), "第二批"
        )
        with self.assertRaises(ValueError):
            self.store.rename_pending_batch(second, "第一批")
        self.store.delete_pending_batch(first)
        self.assertEqual(self.store.pending_parts(first), set())
        self.assertIsNone(self.store.pending_batch(first))
        self.assertEqual(
            self.store.pending_batch_name_for_pn("22uF-0805"), "第二批"
        )

    def test_legacy_rows_move_to_history(self) -> None:
        legacy = Path(self.tmp.name) / "legacy.db"
        conn = sqlite3.connect(legacy)
        conn.execute("CREATE TABLE pending_parts (pn TEXT PRIMARY KEY, qty REAL)")
        conn.execute("INSERT INTO pending_parts(pn,qty) VALUES('1K-0603',8)")
        conn.commit()
        conn.close()
        store = Store(legacy)
        try:
            batches = store.pending_batches()
            self.assertEqual(len(batches), 1)
            self.assertEqual(batches[0].name, "历史数据")
            self.assertEqual(
                store.pending_batch_name_for_pn("1K-0603"), "历史数据"
            )
        finally:
            store.conn.close()

    def test_default_name_and_dialog(self) -> None:
        dialog = PendingBatchNameDialog(self.store)
        self.assertRegex(
            dialog.default_name, r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2} 导入$"
        )
        self.assertEqual(dialog.chosen_name(), dialog.default_name)
        dialog.close()
        self.store.create_pending_batch(
            dialog.default_name, "入库页", [("10K-0603", 1)]
        )
        again = PendingBatchNameDialog(self.store)
        self.assertTrue(again.name_edit.text().endswith("#2"))
        again.close()


class PendingBatchPageTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "page.db")
        self.first = self.store.create_pending_batch(
            "第一批", "入库页", [("10K-0603", 5), ("1uF-0805", 3)]
        )
        self.second = self.store.create_pending_batch(
            "第二批", "入库页", [("22uF-0805", 2)]
        )
        self.page = PendingPage(self.store)
        self.page.show()
        _app.processEvents()

    def tearDown(self) -> None:
        self.page.close()
        self.page.deleteLater()
        _app.processEvents()
        self.store.conn.close()
        self.tmp.cleanup()

    def _label_texts(self) -> list[str]:
        texts = []
        for row in range(self.page.table.rowCount()):
            cell = self.page.table.cellWidget(row, 0)
            if cell is None:
                continue
            label = cell.findChild(QLabel)
            if label is not None:
                texts.append(label.text())
        return texts

    def test_group_headers_newest_first_and_search(self) -> None:
        self.assertEqual(len(self.page._group_rows), 2)
        labels = self._label_texts()
        self.assertIn("第一批 · 2 种 / 8 个", labels[1])
        self.assertIn("第二批 · 1 种 / 2 个", labels[0])
        self.page.search.setText("第二批")
        _app.processEvents()
        self.assertEqual(len(self.page._group_rows), 1)
        self.assertEqual(self.page.table.rowCount(), 2)
        self.assertIn("第二批", self._label_texts()[0])

    def test_collapse_rename_and_delete(self) -> None:
        self.page._toggle_batch(self.first)
        _app.processEvents()
        hidden = [
            self.page.table.isRowHidden(row)
            for row in range(self.page.table.rowCount())
        ]
        self.assertTrue(any(hidden))
        with patch(
            "stockloc.ui.pending_page.QInputDialog.getText",
            return_value=("新名字", True),
        ):
            self.page._rename_batch(self.first)
        _app.processEvents()
        self.assertIn("新名字 · 2 种 / 8 个", self._label_texts()[1])
        with patch(
            "stockloc.ui.pending_page.QMessageBox.question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            self.page._delete_batch(self.second)
        _app.processEvents()
        self.assertIsNone(self.store.pending_batch(self.second))
        self.assertEqual(len(self.page._group_rows), 1)


if __name__ == "__main__":
    unittest.main()
