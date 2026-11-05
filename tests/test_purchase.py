try:  # 无头 + 禁弹窗（tests/support.py）
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import tempfile
import unittest
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from stockloc.bom import analyze
from stockloc.purchase import (
    PurchaseLine,
    build_purchase_lines,
    code_conflicts,
    codes_path,
    lcsc_paste_text,
    load_codes,
    normalize_lcsc,
    purchase_csv,
    purchase_warnings,
    save_codes,
)
from stockloc.store import Slot, Store
from stockloc.ui.purchase_dialog import PurchaseDialog

_app = QApplication.instance() or QApplication([])


def mk_slot(box, row, col, qty, pn="X", cols=8, spec=""):
    return Slot(
        box_id=1,
        box=box,
        cols=cols,
        blocks=1,
        row=row,
        col=col,
        pn=pn,
        qty=qty,
        spec=spec,
    )


def mk_line(
    pn="10K-0603",
    lcsc="C25804",
    buy_qty=5,
    checked=True,
    counted=True,
    has_part=True,
    package="0603",
    multi=False,
):
    return PurchaseLine(
        pn=pn,
        part_pn=pn.split("-")[0],
        name="贴片电阻",
        unit="个",
        package=package,
        voltage="",
        group="电阻",
        need=10,
        stock=5,
        shortage=buy_qty,
        buy_qty=buy_qty,
        lcsc=lcsc,
        counted=counted,
        has_part=has_part,
        multi_package=multi,
        checked=checked,
    )


class ShortageTest(unittest.TestCase):
    def test_partial_shortage_is_purchase(self):
        children = {"P": [("10K-0603", 10)]}
        parts = {
            "10K": {
                "name": "贴片电阻",
                "unit": "个",
                "spec": "0603",
                "lcsc": "C25804",
            }
        }
        locations = {
            "10K": [mk_slot("A盒", 0, 0, 5, pn="10K", spec="0603")]
        }
        analysis = analyze("P", 1, children, parts, {}, locations)

        lines = build_purchase_lines(analysis, parts, locations)

        self.assertEqual(len(lines), 1)
        line = lines[0]
        self.assertEqual(line.pn, "10K-0603")
        self.assertEqual(line.part_pn, "10K")
        self.assertEqual(line.need, 10)
        self.assertEqual(line.stock, 5)
        self.assertEqual(line.shortage, 5)
        self.assertEqual(line.buy_qty, 5)
        self.assertEqual(line.state, "可下单")
        self.assertEqual(line.lcsc, "C25804")
        self.assertTrue(line.checked)
        self.assertFalse(line.multi_package)

    def test_no_shortage_is_skipped(self):
        children = {"P": [("10K-0603", 5)]}
        parts = {"10K": {"name": "贴片电阻", "spec": "0603", "lcsc": "C1"}}
        locations = {
            "10K": [mk_slot("A盒", 0, 0, 5, pn="10K", spec="0603")]
        }
        analysis = analyze("P", 1, children, parts, {}, locations)
        self.assertEqual(build_purchase_lines(analysis, parts, locations), [])

    def test_fractional_shortage_rounds_up(self):
        children = {"P": [("10K-0603", 2.5)]}
        parts = {"10K": {"name": "贴片电阻", "spec": "0603", "lcsc": "C1"}}
        locations = {
            "10K": [mk_slot("A盒", 0, 0, 0, pn="10K", spec="0603")]
        }
        analysis = analyze("P", 1, children, parts, {}, locations)
        line = build_purchase_lines(analysis, parts, locations)[0]
        self.assertEqual(line.shortage, 2.5)
        self.assertEqual(line.buy_qty, 3)

    def test_uncounted_stock_is_unknown(self):
        children = {"P": [("10R-0603", 10)]}
        parts = {"10R": {"name": "贴片电阻", "spec": "0603", "lcsc": "C1"}}
        locations = {
            "10R": [mk_slot("A盒", 0, 0, None, pn="10R", spec="0603")]
        }
        analysis = analyze("P", 1, children, parts, {}, locations)
        line = build_purchase_lines(analysis, parts, locations)[0]
        self.assertEqual(line.state, "库存未知")
        self.assertIsNone(line.shortage)
        self.assertIsNone(line.buy_qty)
        self.assertFalse(line.checkable)
        self.assertFalse(line.checked)

    def test_missing_lcsc_can_still_go_pending(self):
        children = {"P": [("10K-0603", 10)]}
        parts = {"10K": {"name": "贴片电阻", "spec": "0603"}}
        locations = {
            "10K": [mk_slot("A盒", 0, 0, 5, pn="10K", spec="0603")]
        }
        analysis = analyze("P", 1, children, parts, {}, locations)
        line = build_purchase_lines(analysis, parts, locations)[0]
        self.assertEqual(line.state, "缺 C 编号")
        self.assertEqual(line.buy_qty, 5)
        self.assertTrue(line.checkable)
        self.assertFalse(line.checked)

    def test_unarchived_with_code_is_still_todo(self):
        children = {"P": [("ABC-0603", 10)]}
        parts = {}
        locations = {
            "ABC": [mk_slot("A盒", 0, 0, 5, pn="ABC", spec="0603")]
        }
        analysis = analyze("P", 1, children, parts, {}, locations)
        line = build_purchase_lines(
            analysis, parts, locations, {"ABC-0603": "C999"}
        )[0]
        self.assertEqual(line.state, "未建档")
        self.assertEqual(line.lcsc, "C999")
        self.assertTrue(line.checkable)
        self.assertFalse(line.orderable)


class PackageCodeTest(unittest.TestCase):
    def test_multi_package_requires_local_code(self):
        children = {
            "P": [("10uF-0603", 2), ("10uF-1206", 2)]
        }
        parts = {"10uF": {"name": "MLCC", "lcsc": "C19702"}}
        locations = {
            "10uF": [
                mk_slot("A盒", 0, 0, 0, pn="10uF", spec="0603"),
                mk_slot("A盒", 0, 1, 0, pn="10uF", spec="1206"),
            ]
        }
        analysis = analyze("P", 1, children, parts, {}, locations)

        lines = build_purchase_lines(analysis, parts, locations)
        self.assertEqual([line.state for line in lines], ["缺 C 编号", "缺 C 编号"])
        self.assertTrue(all(line.multi_package for line in lines))
        self.assertEqual([line.lcsc for line in lines], ["", ""])

        lines = build_purchase_lines(
            analysis,
            parts,
            locations,
            {"10uF-0603": "C111", "10uF-1206": "C222"},
        )
        self.assertEqual([line.lcsc for line in lines], ["C111", "C222"])
        self.assertEqual([line.state for line in lines], ["可下单", "可下单"])

    def test_single_package_uses_part_code(self):
        children = {"P": [("10uF-0603", 2)]}
        parts = {"10uF": {"name": "MLCC", "lcsc": "C19702"}}
        locations = {
            "10uF": [mk_slot("A盒", 0, 0, 0, pn="10uF", spec="0603")]
        }
        analysis = analyze("P", 1, children, parts, {}, locations)
        line = build_purchase_lines(analysis, parts, locations)[0]
        self.assertFalse(line.multi_package)
        self.assertEqual(line.lcsc, "C19702")
        self.assertEqual(line.state, "可下单")


class PasteTest(unittest.TestCase):
    def test_aggregates_by_code_and_adds_trailing_newline(self):
        lines = [
            mk_line(pn="10K-0603", lcsc="C1", buy_qty=5),
            mk_line(pn="10K-0805", lcsc="C1", buy_qty=7, package="0805"),
        ]
        self.assertEqual(lcsc_paste_text(lines), "C1\t12\n")

    def test_excludes_unchecked_and_missing_code(self):
        lines = [
            mk_line(pn="A", lcsc="C1", buy_qty=5),
            mk_line(pn="B", lcsc="C2", buy_qty=7, checked=False),
            mk_line(pn="C", lcsc="", buy_qty=3),
            mk_line(pn="D", lcsc="C4", buy_qty=None, counted=False),
        ]
        self.assertEqual(lcsc_paste_text(lines), "C1\t5\n")

    def test_empty(self):
        self.assertEqual(lcsc_paste_text([]), "")

    def test_normalize_lcsc(self):
        self.assertEqual(normalize_lcsc("c25804"), "C25804")
        self.assertEqual(normalize_lcsc("立创 C25804"), "C25804")
        self.assertEqual(normalize_lcsc("https://x.test/?q=C25804"), "C25804")
        self.assertEqual(normalize_lcsc("X-C25804"), "C25804")
        self.assertEqual(normalize_lcsc("ABC123"), "")
        self.assertEqual(normalize_lcsc("12345"), "")
        self.assertEqual(normalize_lcsc(""), "")

    def test_invalid_code_makes_line_todo(self):
        line = mk_line(lcsc="C1", buy_qty=5)
        self.assertTrue(line.orderable)
        line.code_invalid = True
        self.assertEqual(line.state, "缺 C 编号")
        self.assertFalse(line.orderable)

    def test_conflicts(self):
        lines = [
            mk_line(pn="10K-0603", lcsc="C1"),
            mk_line(pn="10K-0805", lcsc="C1", package="0805"),
        ]
        self.assertIn("C1", code_conflicts(lines))
        self.assertTrue(any("C1" in text for text in purchase_warnings(lines)))


class CsvTest(unittest.TestCase):
    def test_sections_and_only_checked_orderable(self):
        lines = [
            mk_line(pn="10K-0603", lcsc="C25804", buy_qty=5),
            mk_line(pn="1K-0603", lcsc="C21190", buy_qty=2, checked=False),
            mk_line(pn="100nF-0603", lcsc="", buy_qty=23),
            mk_line(
                pn="0R-0603",
                lcsc="C1",
                buy_qty=None,
                counted=False,
            ),
        ]
        analysis = analyze("P", 1, {"P": []}, {}, {}, {})
        text = purchase_csv(analysis, lines)
        order_part, _sep, todo_part = text.partition("\n# 待补\n")
        self.assertIn("# 可下单", order_part)
        self.assertIn("10K-0603", order_part)
        self.assertIn("C25804", order_part)
        self.assertNotIn("1K-0603", order_part)
        self.assertIn("100nF-0603", todo_part)
        self.assertIn("缺 C 编号", todo_part)
        self.assertIn("0R-0603", todo_part)
        self.assertIn("库存未知", todo_part)
        self.assertTrue(text.endswith("\n"))


class CodesFileTest(unittest.TestCase):
    def test_path_next_to_database(self):
        self.assertEqual(
            codes_path(Path("data") / "stock.db"),
            Path("data") / "stock_purchase_codes.json",
        )

    def test_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "stock_purchase_codes.json"
            save_codes(
                path,
                {"10uF-0603": "c111", "10uF-1206": "C222", "bad": ""},
            )
            self.assertEqual(
                load_codes(path),
                {"10uF-0603": "C111", "10uF-1206": "C222"},
            )
            self.assertTrue(path.read_text(encoding="utf-8").endswith("\n"))

    def test_corrupt_file_is_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "stock_purchase_codes.json"
            path.write_text("{not json", encoding="utf-8")
            self.assertEqual(load_codes(path), {})


class StoreCodeTest(unittest.TestCase):
    def test_set_part_lcsc_preserves_other_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "stock.db")
            store.upsert_part(
                "10K",
                "贴片电阻",
                "0603",
                "个",
                "50V",
                "备注",
                "",
                "C0G",
                "1%",
                "https://example.test",
            )
            store.set_part_lcsc("10K", "c25804")
            part = store.part("10K")
            self.assertEqual(part["lcsc"], "C25804")
            self.assertEqual(part["name"], "贴片电阻")
            self.assertEqual(part["spec"], "0603")
            self.assertEqual(part["unit"], "个")
            self.assertEqual(part["voltage"], "50V")
            self.assertEqual(part["note"], "备注")
            self.assertEqual(part["dielectric"], "C0G")
            self.assertEqual(part["tolerance"], "1%")
            self.assertEqual(part["link"], "https://example.test")
            store.conn.close()

    def test_set_part_lcsc_creates_missing_part(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "stock.db")
            store.set_part_lcsc("NEW-PN", "C999")
            self.assertEqual(store.part("NEW-PN")["lcsc"], "C999")
            self.assertEqual(store.part("NEW-PN")["name"], "")
            store.conn.close()


class DialogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "stock.db")
        self.store.upsert_part(
            "10K", "贴片电阻", "0603", "个", lcsc="C25804"
        )
        self.store.upsert_part("1K", "贴片电阻", "0603", "个", lcsc="C21190")
        self.store.upsert_part("100nF", "贴片电容(MLCC)", "0603", "个")
        box_id = self.store.add_box("A盒", 2, 2)
        self.store.set_slot(box_id, 0, 0, "10K", 0, spec="0603")
        self.store.set_slot(box_id, 0, 1, "1K", 0, spec="0603")
        self.store.set_slot(box_id, 1, 0, "100nF", 0, spec="0603")
        self.store.add_bom_rows(
            [("P", "10K-0603", 10), ("P", "1K-0603", 5), ("P", "100nF-0603", 3)]
        )
        self.analysis = analyze(
            "P",
            1,
            self.store.bom_children(),
            self.store.part_map(),
            self.store.stock_map(),
            self.store.locations_map(),
            self.store.uncounted_set(),
        )

    def tearDown(self):
        self.store.conn.close()
        self.tmp.cleanup()

    @staticmethod
    def _row(dialog, pn):
        return next(
            row for row, line in enumerate(dialog.lines) if line.pn == pn
        )

    def test_default_all_orderable_checked_reopen_resets(self):
        dlg = PurchaseDialog(self.store, self.analysis)
        row_10k = self._row(dlg, "10K-0603")
        row_1k = self._row(dlg, "1K-0603")
        row_cap = self._row(dlg, "100nF-0603")
        self.assertEqual(
            dlg.table.item(row_10k, 0).checkState(), Qt.Checked
        )
        self.assertEqual(dlg.table.item(row_1k, 0).checkState(), Qt.Checked)
        self.assertNotEqual(
            dlg.table.item(row_cap, 0).checkState(), Qt.Checked
        )

        dlg.table.item(row_1k, 0).setCheckState(Qt.Unchecked)
        dlg.accept()

        dlg2 = PurchaseDialog(self.store, self.analysis)
        row_1k_2 = self._row(dlg2, "1K-0603")
        self.assertEqual(
            dlg2.table.item(row_1k_2, 0).checkState(), Qt.Checked
        )
        dlg2.close()


if __name__ == "__main__":
    unittest.main()
