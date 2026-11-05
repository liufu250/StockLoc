"""采购单核心逻辑：缺口、负库存、CSV / 立创文本导出。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from stockloc.procurement import (
    CSV_HEADER,
    build_purchase_rows,
    export_csv,
    export_jlc_text,
)


def _groups(*rows: dict) -> list[tuple[str, list[dict]]]:
    return [("电阻", list(rows))]


class BuildPurchaseRowsTest(unittest.TestCase):
    def test_only_shortage_rows(self) -> None:
        rows = build_purchase_rows(
            _groups(
                {"pn": "10K-0603", "need": 10, "lcsc": "C25804"},
                {"pn": "1K-0603", "need": 5},
                {"pn": "0R-0603", "need": 2},
            ),
            {"10K-0603": 4, "1K-0603": 5, "0R-0603": 9},
        )
        self.assertEqual([row["pn"] for row in rows], ["10K-0603"])
        self.assertEqual(rows[0]["need"], 10)
        self.assertEqual(rows[0]["stock"], 4)
        self.assertEqual(rows[0]["gap"], 6)
        self.assertEqual(rows[0]["spec"], "10K")
        self.assertEqual(rows[0]["package"], "0603")
        self.assertEqual(rows[0]["lcsc"], "C25804")
        self.assertEqual(
            set(rows[0]), {"pn", "spec", "package", "need", "stock", "gap", "lcsc"}
        )

    def test_negative_stock_counts_as_zero(self) -> None:
        rows = build_purchase_rows(
            _groups({"pn": "100nF-0805", "need": 3}),
            {"100nF-0805": -5},
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["stock"], 0)
        self.assertEqual(rows[0]["gap"], 3)

    def test_unknown_part_uses_zero_stock(self) -> None:
        rows = build_purchase_rows(_groups({"pn": "STM32F103", "need": 2}), {})
        self.assertEqual(rows[0]["gap"], 2)


class ExportTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.rows = [
            {
                "pn": "10K-0603",
                "spec": "10K",
                "package": "0603",
                "need": 10,
                "stock": 4,
                "gap": 6,
                "lcsc": "C25804",
            },
            {
                "pn": "1K-0603",
                "spec": "1K",
                "package": "0603",
                "need": 5,
                "stock": 2,
                "gap": 3,
                "lcsc": "",
            },
        ]

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_csv_has_bom_and_header(self) -> None:
        path = self.dir / "buy.csv"
        export_csv(self.rows, path)
        self.assertEqual(path.read_bytes()[:3], b"\xef\xbb\xbf")
        lines = path.read_text(encoding="utf-8-sig").splitlines()
        self.assertEqual(lines[0], ",".join(CSV_HEADER))
        self.assertEqual(len(lines), 3)
        self.assertIn("1K-0603", lines[2])

    def test_missing_lcsc_skips_jlc_text(self) -> None:
        path = self.dir / "jlc.txt"
        export_jlc_text(self.rows, path)
        text = path.read_text(encoding="utf-8")
        self.assertEqual(text, "C25804,6\n")
        self.assertNotIn("1K-0603", text)

        csv_path = self.dir / "buy.csv"
        export_csv(self.rows, csv_path)
        self.assertIn("1K-0603", csv_path.read_text(encoding="utf-8-sig"))


if __name__ == "__main__":
    unittest.main()
