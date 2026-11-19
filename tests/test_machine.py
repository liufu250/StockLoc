"""机贴资料：坐标文件解析、位号归属判断、本地存储。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from stockloc.machine import (
    MachineStore,
    coverage,
    machine_path,
    parse_placements,
    read_text,
)

KICAD = """Ref,Val,Package,PosX,PosY,Rot,Side
C1,100nF,C0603,10.5,20.5,90,top
C2,100nF,C0603,12.5,20.5,90,top
R1,4K7,R0603,30.0,40.0,180,bottom
"""

JLC = """Designator,Val,Package,Mid X,Mid Y,Layer,Rotation
R1,4.7K,0805,12.3,45.6,Top,90
R2,4.7K,0805,13.3,45.6,Top,90
C3,100nF,0603,14.3,45.6,Bottom,0
"""

CHINESE = """位号\t封装\t层\tX\tY\t角度
C1,C2\t0603\t顶层\t1.0\t2.0\t90
R1-R4\t0603\t底层\t3.0\t4.0\t0
FID1\t\t\t0\t0\t
"""


class ParseTest(unittest.TestCase):
    def test_kicad_csv(self) -> None:
        data = parse_placements(KICAD, "PickAndPlace.csv")
        self.assertEqual(data.refs, ("C1", "C2", "R1"))
        self.assertEqual(data.side_count("top"), 2)
        self.assertEqual(data.side_count("bottom"), 1)
        first = data.placements[0]
        self.assertEqual(first.value, "100nF")
        self.assertEqual(first.footprint, "C0603")
        self.assertEqual(first.rotation, 90.0)
        self.assertIn("识别 3 个位号", data.summary())

    def test_jlc_cpl(self) -> None:
        data = parse_placements(JLC)
        self.assertEqual(data.refs, ("R1", "R2", "C3"))
        self.assertEqual(data.placements[2].side, "bottom")
        self.assertEqual(data.placements[0].x, 12.3)

    def test_chinese_header_and_ranges(self) -> None:
        data = parse_placements(CHINESE)
        self.assertEqual(data.refs, ("C1", "C2", "R1", "R2", "R3", "R4", "FID1"))
        self.assertEqual(data.side_count("top"), 2)
        self.assertEqual(data.side_count("bottom"), 4)

    def test_dnp_rows_are_skipped(self) -> None:
        text = (
            "Ref,Val,Layer,DNP\n"
            "C1,100nF,Top,0\n"
            "C2,100nF,Top,1\n"
            "R1,1K,Top,不贴\n"
        )
        data = parse_placements(text)
        self.assertEqual(data.refs, ("C1",))
        self.assertEqual(data.skipped, 2)

    def test_headerless_list_and_duplicates(self) -> None:
        data = parse_placements("C1, C2\nR1-R4\nSOT23\n")
        self.assertEqual(data.refs, ("C1", "C2", "R1", "R2", "R3", "R4"))
        dup = parse_placements("Ref\nC1\nC1\nR1\n")
        self.assertEqual(dup.refs, ("C1", "R1"))
        self.assertEqual(dup.duplicates, 1)

    def test_altium_center_columns_and_layer_names(self) -> None:
        text = (
            "Designator,Comment,Footprint,Center-X(mm),Center-Y(mm),Rotation,Layer\n"
            "C1,100nF,C0603,10.5,20.5,90,TopLayer\n"
            "R1,4K7,R0603,30,40,0,Bottom Layer\n"
        )
        data = parse_placements(text)
        self.assertEqual(data.refs, ("C1", "R1"))
        self.assertEqual(data.placements[0].side, "top")
        self.assertEqual(data.placements[1].side, "bottom")
        self.assertEqual(data.placements[1].x, 30.0)
        self.assertEqual(data.placements[1].value, "4K7")

    def test_smtez_panel_designators_are_normalized(self) -> None:
        text = (
            "Designator,Footprint,Mid X,Mid Y,Layer,Rotation,Comment\n"
            "C1_1_1,R0201,14.4mm,46.2mm,T,330,Comment\n"
            "C1_2_1,R0201,13.61mm,44.5mm,T,345,Comment\n"
            "R1_1,R0603,20mm,30mm,T,0,4K7\n"
            "Designator52,R0402,1mm,2mm,T,0,\n"
        )
        data = parse_placements(text, "panel.csv")
        self.assertEqual(data.refs, ("C1", "R1"))
        self.assertEqual(len(data.placements), 3)
        self.assertEqual(data.placements[0].label, "C1_1_1")
        self.assertEqual(data.placements[1].x, 13.61)
        self.assertEqual(data.skipped, 1)
        self.assertIn("3 颗（2 个位号）", data.summary())

    def test_garbage_and_empty(self) -> None:
        self.assertEqual(parse_placements("").refs, ())
        self.assertEqual(parse_placements("hello\nworld").refs, ())
        self.assertIn("空", parse_placements("").summary())

    def test_read_text_encodings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cn.csv"
            path.write_bytes("位号,封装\nC1,0603\n".encode("gbk"))
            self.assertIn("C1", read_text(path))
            self.assertEqual(read_text(Path(tmp) / "missing.csv"), "")

    def test_coverage(self) -> None:
        machine = {"C1", "C2", "R1"}
        self.assertEqual(coverage(["C1", "C2"], machine), "machine")
        self.assertEqual(coverage(["C1", "U1"], machine), "partial")
        self.assertEqual(coverage(["U1"], machine), "hand")
        self.assertEqual(coverage(["C1"], set()), "hand")


class StoreTest(unittest.TestCase):
    def test_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = MachineStore(machine_path(Path(tmp) / "stock.db"))
            self.assertIsNone(store.get("board"))
            record = store.set("board", ["C2", "C1"], "PickAndPlace.csv", "2026-11-13T18:00:00")
            self.assertIsNotNone(record)
            self.assertEqual(store.refs("board"), {"C1", "C2"})
            self.assertEqual(store.get("board")["file"], "PickAndPlace.csv")

            again = MachineStore(machine_path(Path(tmp) / "stock.db"))
            self.assertEqual(again.refs("board"), {"C1", "C2"})
            self.assertEqual(again.get("board")["imported_at"], "2026-11-13T18:00:00")

            self.assertTrue(again.clear("board"))
            self.assertFalse(again.clear("board"))
            self.assertIsNone(again.get("board"))

    def test_bad_file_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = machine_path(Path(tmp) / "stock.db")
            path.write_text("{not json", encoding="utf-8")
            store = MachineStore(path)
            self.assertEqual(store.boards, {})
            self.assertIsNone(store.get("board"))

    def test_invalid_refs_are_dropped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = machine_path(Path(tmp) / "stock.db")
            path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "boards": {
                            "a": {"refs": ["C1", "SOT23", "", "C1"], "file": "x.csv"},
                            "b": {"refs": []},
                            "c": "oops",
                        },
                    }
                ),
                encoding="utf-8",
            )
            store = MachineStore(path)
            self.assertEqual(store.refs("a"), {"C1"})
            self.assertIsNone(store.get("b"))
            self.assertIsNone(store.get("c"))

    def test_smtez_special_refs_survive_store(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = MachineStore(machine_path(Path(tmp) / "stock.db"))
            record = store.set(
                "board",
                ["C1", "RES", "BOOT", "GND", "VIN", "SCREW1", "SOT23", "0V"],
                "smtez",
            )
            self.assertEqual(
                record["refs"], ["C1", "RES", "BOOT", "GND", "VIN", "SCREW1"]
            )
            again = MachineStore(machine_path(Path(tmp) / "stock.db"))
            self.assertEqual(
                again.refs("board"),
                {"C1", "RES", "BOOT", "GND", "VIN", "SCREW1"},
            )


if __name__ == "__main__":
    unittest.main()
