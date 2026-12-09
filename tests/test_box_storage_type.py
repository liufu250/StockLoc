"""盒子存储方式设置与保存。"""

try:
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import sqlite3
import tempfile
import unittest
from pathlib import Path

from PySide6.QtWidgets import QApplication

from stockloc.dialogs import BoxDialog
from stockloc.store import BOX_STORAGE_TYPES, Store

_app = QApplication.instance() or QApplication([])


class BoxStorageTypeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "stock.db")

    def tearDown(self):
        self.store.conn.close()
        self.tmp.cleanup()

    def test_existing_database_defaults_to_loose_storage(self):
        path = Path(self.tmp.name) / "legacy.db"
        conn = sqlite3.connect(path)
        conn.execute("""
            CREATE TABLE boxes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                rows INTEGER NOT NULL,
                cols INTEGER NOT NULL,
                blocks INTEGER NOT NULL DEFAULT 1,
                cell_w REAL NOT NULL DEFAULT 25.0,
                cell_h REAL NOT NULL DEFAULT 22.0,
                photo TEXT,
                rect TEXT NOT NULL DEFAULT '0,0,1,1',
                note TEXT NOT NULL DEFAULT '',
                quad TEXT NOT NULL DEFAULT '',
                uid TEXT NOT NULL DEFAULT ''
            )
        """)
        conn.execute(
            "INSERT INTO boxes(name, rows, cols, note) VALUES(?,?,?,?)",
            ("旧盒", 2, 3, "旧备注"),
        )
        conn.commit()
        conn.close()

        store = Store(path)
        try:
            box = store.boxes()[0]
            self.assertEqual(
                (box.name, box.rows, box.cols, box.note),
                ("旧盒", 2, 3, "旧备注"),
            )
            self.assertEqual(box.storage_type, "散料")
        finally:
            store.conn.close()

    def test_create_and_edit_box_storage_type(self):
        create = BoxDialog()
        self.assertEqual(
            [create.storage_type.itemText(i) for i in range(create.storage_type.count())],
            list(BOX_STORAGE_TYPES),
        )
        self.assertEqual(create.storage_type.currentText(), "散料")
        create.name.setText("编带盒")
        create.storage_type.setCurrentText("编带")
        box_id = self.store.add_box(*create.values())
        create.close()
        self.assertEqual(self.store.box(box_id).storage_type, "编带")

        edit = BoxDialog(box=self.store.box(box_id))
        self.assertEqual(edit.storage_type.currentText(), "编带")
        edit.storage_type.setCurrentText("飞达")
        self.store.update_box(box_id, *edit.values())
        edit.close()
        self.assertEqual(self.store.box(box_id).storage_type, "飞达")
