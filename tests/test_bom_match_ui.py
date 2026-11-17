"""BOM 导入窗口的库存匹配：确认表、默认勾选、导入替换、AI 结果复核。"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from stockloc.ai_client import AISettings  # noqa: E402
from stockloc.dialogs import BomImportDialog  # noqa: E402
from stockloc.store import Store  # noqa: E402

_app = QApplication.instance() or QApplication([])


class BomImportMatchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "stock.db")
        self.box = self.store.add_box("A盒", 7, 8)
        self.store.set_slot(self.box, 0, 0, "10K", 10, spec="0603")
        self.store.set_slot(self.box, 0, 1, "0.1uF", 20, spec="0603")
        self.store.upsert_part(
            "10K", "贴片电阻", "0603", "", "", "", "", "", "±1%", ""
        )
        self.store.upsert_part(
            "0.1uF", "贴片电容(MLCC)", "0603", "", "50V", "", "", "", "", ""
        )
        self.dlg: BomImportDialog | None = None

    def tearDown(self):
        if self.dlg is not None:
            self.dlg.reject()
        self.store.conn.close()
        self.tmp.cleanup()

    def _open(self, text: str) -> BomImportDialog:
        self.dlg = BomImportDialog("P", store=self.store)
        self.dlg.text.setPlainText(text)
        with mock.patch(
            "stockloc.dialogs.load_ai_settings",
            return_value=AISettings(False, "", "", ""),
        ):
            self.dlg._match_current()
        return self.dlg

    def test_exact_and_equivalent_are_default_selected(self):
        dlg = self._open("P,10K-0603,6\nP,100nF-0603,2\nP,UNKNOWN,1")
        records = {rec["child"]: rec for rec in dlg._match_records}
        self.assertEqual(records["10K-0603"]["chosen"].part.pn, "10K")
        self.assertTrue(records["10K-0603"]["checked"])
        self.assertEqual(records["100nF-0603"]["chosen"].part.pn, "0.1uF")
        self.assertTrue(records["100nF-0603"]["checked"])
        self.assertIsNone(records["UNKNOWN"]["chosen"])
        self.assertFalse(records["UNKNOWN"]["checked"])
        self.assertEqual(dlg.match_table.rowCount(), 3)

    def test_apply_replaces_child_and_meta(self):
        dlg = self._open("P,10K-0603,6\nP,100nF-0603,2")
        matched = dlg._apply_match_choices()
        self.assertEqual(matched, 2)
        self.assertIn(("P", "0.1uF-0603", 2.0), dlg.rows)
        self.assertEqual(dlg.meta["0.1uF-0603"]["package"], "0603")

    def test_duplicate_stock_pn_merges_quantity(self):
        dlg = self._open("P,100nF-0603,2\nP,0.1uF-0603,3")
        dlg._apply_match_choices()
        self.assertIn(("P", "0.1uF-0603", 5.0), dlg.rows)
        self.assertEqual(len(dlg.rows), 1)

    def test_package_mismatch_cannot_be_applied(self):
        dlg = self._open("P,10K-0805,2")
        rec = dlg._match_records[0]
        self.assertEqual(rec["chosen"].level, "near")
        self.assertFalse(rec["chosen"].applicable)
        self.assertFalse(rec["checked"])
        self.assertEqual(dlg._apply_match_choices(), 0)
        self.assertEqual(dlg.rows, [("P", "10K-0805", 2.0)])

    def test_parent_row_is_not_matched(self):
        dlg = self._open("P,PCBA-A,1\nPCBA-A,10K-0603,6")
        parent = dlg._match_records[0]
        self.assertEqual(parent["child"], "PCBA-A")
        self.assertTrue(parent["is_parent"])
        self.assertIsNone(parent["chosen"])

    def test_ambiguous_package_requires_a_choice(self):
        self.store.set_slot(self.box, 0, 2, "10K", 5, spec="0805")
        dlg = self._open("P,10K,2")
        rec = dlg._match_records[0]
        self.assertTrue(rec["ambiguous"])
        self.assertIsNone(rec["chosen"])
        self.assertFalse(rec["checked"])
        self.assertIn("多个封装", dlg.match_note.text())
        self.assertEqual(dlg._apply_match_choices(), 0)
        # 手动从下拉里选 0603 后才可以应用
        for index in range(rec["combo"].count()):
            candidate = rec["combo"].itemData(index)
            if candidate is not None and candidate.part.package == "0603":
                rec["combo"].setCurrentIndex(index)
                break
        self.assertFalse(rec["ambiguous"])
        self.assertEqual(rec["chosen"].part.package, "0603")
        self.assertEqual(dlg._apply_match_choices(), 1)
        self.assertEqual(dlg.rows, [("P", "10K-0603", 2.0)])

    def test_ai_suggestion_is_validated_and_selected(self):
        dlg = self._open("P,100nF-0603,2")
        # 本地点选已经通过；再模拟 AI 返回同一个库存料，结果应标记为 AI 建议。
        dlg._match_ai_done(
            (
                [
                    {
                        "child": "100nF-0603",
                        "stock_pn": "0.1uF",
                        "reason": "同值同封装",
                    }
                ],
                "",
            )
        )
        rec = dlg._match_records[0]
        self.assertEqual(rec["chosen"].part.pn, "0.1uF")
        self.assertEqual(rec["chosen"].source, "ai")
        self.assertIn("AI", rec["chosen"].reason)
        self.assertTrue(rec["checked"])

    def test_ai_unknown_pn_is_ignored(self):
        dlg = self._open("P,UNKNOWN,1")
        dlg._match_ai_done(
            ([{"child": "UNKNOWN", "stock_pn": "C99999", "reason": ""}], "")
        )
        rec = dlg._match_records[0]
        self.assertIsNone(rec["chosen"])
        self.assertIn("不在库存里", rec["ai_note"])


if __name__ == "__main__":
    unittest.main()
