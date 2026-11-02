try:  # 无头 + 禁弹窗（tests/support.py）：discover 与 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import unittest

from stockloc.store import Slot
from stockloc.weld import (
    InventoryIndex,
    WeldRow,
    parse_passive_text,
    pkg_key,
    rows_from_pcbdata,
    rows_from_scraped,
    split_refs,
)


def mk_slot(pn, spec="", box="A 盒", row=0, col=0, qty=100):
    return Slot(
        box_id=1,
        box=box,
        cols=8,
        blocks=1,
        row=row,
        col=col,
        pn=pn,
        qty=qty,
        spec=spec,
    )


class ValueParseTest(unittest.TestCase):
    def test_resistor_values(self):
        self.assertEqual(parse_passive_text("2.7K"), ("R", 2700.0))
        self.assertEqual(parse_passive_text("4K7"), ("R", 4700.0))
        self.assertEqual(parse_passive_text("0R"), ("R", 0.0))
        self.assertEqual(parse_passive_text("51R"), ("R", 51.0))

    def test_capacitor_values(self):
        kind, value = parse_passive_text("100nF 50V")
        self.assertEqual(kind, "C")
        self.assertAlmostEqual(value, 1e-7, places=15)
        kind, value = parse_passive_text("10uF")
        self.assertEqual(kind, "C")
        self.assertAlmostEqual(value, 1e-5, places=15)
        kind, value = parse_passive_text("22P")
        self.assertEqual(kind, "C")
        self.assertAlmostEqual(value, 22e-12, places=15)

    def test_model_is_not_a_passive_value(self):
        self.assertIsNone(parse_passive_text("FPC_1.0_10P"))
        self.assertIsNone(parse_passive_text("TS3320A"))

    def test_package_keys(self):
        self.assertEqual(pkg_key("R0603"), "0603")
        self.assertEqual(pkg_key("0603 1%"), "0603")
        self.assertEqual(pkg_key("LQFP-48"), "LQFP48")
        self.assertEqual(pkg_key("1%"), "")

    def test_refs(self):
        self.assertEqual(split_refs("R8,R9,R12"), ["R8", "R9", "R12"])
        self.assertEqual(split_refs("R1-4"), ["R1", "R2", "R3", "R4"])
        self.assertEqual(split_refs("SW4、SW2、SW…"), ["SW4", "SW2"])


class MatchTest(unittest.TestCase):
    def setUp(self):
        self.index = InventoryIndex(
            [
                mk_slot("2.7K", "0603", row=0, col=0),
                mk_slot("4K7", "0603", row=0, col=1),
                mk_slot("2.7K", "0805", box="B 盒", row=1, col=2),
                mk_slot("100N", "0603", row=2, col=3),
                mk_slot("IC-STM32F103C8", "LQFP48", row=3, col=4),
                mk_slot("R-0603-10K", "0603 1%", row=4, col=5),
                mk_slot("0R", "0603", row=5, col=6),
                mk_slot("SW-6X6", "直插", row=6, col=7),
            ]
        )

    def test_resistor_needs_matching_package(self):
        slots, _ = self.index.match(WeldRow(value="2.7K", footprint="R0603"))
        self.assertEqual([slot.pn for slot in slots], ["2.7K"])
        self.assertEqual(slots[0].box, "A 盒")

        slots, _ = self.index.match(WeldRow(value="2.7K", footprint="R0805"))
        self.assertEqual([slot.box for slot in slots], ["B 盒"])

    def test_resistor_value_normalization(self):
        slots, _ = self.index.match(WeldRow(value="4.7K", footprint="R0603"))
        self.assertEqual([slot.pn for slot in slots], ["4K7"])

    def test_capacitor_value_normalization(self):
        slots, _ = self.index.match(WeldRow(value="100nF", footprint="C0603"))
        self.assertEqual([slot.pn for slot in slots], ["100N"])

    def test_zero_ohm(self):
        slots, _ = self.index.match(WeldRow(value="0", footprint="R0603"))
        self.assertEqual([slot.pn for slot in slots], ["0R"])

    def test_chip_model_with_suffix(self):
        slots, _ = self.index.match(
            WeldRow(model="STM32F103C8T6", footprint="LQFP48")
        )
        self.assertEqual([slot.pn for slot in slots], ["IC-STM32F103C8"])

    def test_wrong_chip_is_not_matched(self):
        slots, _ = self.index.match(
            WeldRow(model="TS3320A", footprint="KEY_SMD_4P")
        )
        self.assertEqual(slots, [])

    def test_package_mismatch_is_rejected_for_passives(self):
        slots, _ = self.index.match(WeldRow(value="4.7K", footprint="R0805"))
        self.assertEqual(slots, [])


class ParseTest(unittest.TestCase):
    def test_pcbdata_layers(self):
        data = {
            "bom": {
                "both": [
                    [
                        1,
                        "2.7K",
                        "Resistor_SMD:R_0603",
                        [["R1", 0], ["R2", 1]],
                        ["RC0603FR-072K7L"],
                    ]
                ]
            },
            "footprints": [{"layer": "F"}, {"layer": "B"}],
        }
        rows = rows_from_pcbdata(data)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].top_refs, ["R1"])
        self.assertEqual(rows[0].bottom_refs, ["R2"])
        self.assertEqual(rows[0].value, "2.7K")
        self.assertEqual(rows[0].model, "RC0603FR-072K7L")
        self.assertTrue(rows[0].separate_layers)

    def test_scraped_columns(self):
        tables = [
            {
                "headers": [
                    "已焊接",
                    "顶层位号",
                    "底层位号",
                    "参数",
                    "器件型号",
                    "器件封装",
                ],
                "rows": [
                    {
                        "cells": ["", "R1, R2", "", "2.7K", "2.7K", "R0603"],
                        "checked": True,
                        "has_check": True,
                    },
                    {
                        "cells": [
                            "",
                            "",
                            "U4",
                            "FPC_1.0_10P",
                            "FPC_1.0_10P",
                            "FPC_P1.00-10P",
                        ],
                        "checked": False,
                        "has_check": True,
                    },
                ],
            }
        ]
        rows = rows_from_scraped(tables)
        self.assertEqual(len(rows), 2)
        first = rows[0]
        self.assertEqual(first.top_refs, ["R1", "R2"])
        self.assertEqual(first.value, "2.7K")
        self.assertTrue(first.checked)
        self.assertTrue(first.separate_layers)
        self.assertTrue(first.key)
        second = rows[1]
        self.assertEqual(second.bottom_refs, ["U4"])

    def test_scraped_usage_column_survives_truncated_refs(self):
        # 立创把位号截成「SW…」时，len(refs) 不可靠；扣库存要用「用量」列
        tables = [
            {
                "headers": ["已焊接", "顶层位号", "底层位号", "参数", "封装", "用量"],
                "rows": [
                    {
                        "cells": ["", "SW…", "", "TS3320A", "KEY_SMD_4P", "使用:6"],
                        "checked": False,
                        "has_check": True,
                    }
                ],
            }
        ]
        row = rows_from_scraped(tables)[0]
        self.assertEqual(row.need, 0)
        self.assertEqual(row.bom_qty, 6)
        self.assertEqual(row.usage, 6)

    def test_scraped_row_without_refs_is_kept(self):
        tables = [
            {
                "headers": ["已焊接", "顶层位号", "底层位号", "参数", "封装"],
                "rows": [
                    {
                        "cells": ["", "SW…", "", "TS3320A", "KEY_SMD_4P"],
                        "checked": False,
                        "has_check": True,
                    }
                ],
            }
        ]
        rows = rows_from_scraped(tables)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].refs, [])
        self.assertEqual(rows[0].value, "TS3320A")
        self.assertTrue(rows[0].key)

    def test_scraped_without_headers_uses_ref_cells(self):
        tables = [
            {
                "headers": [],
                "rows": [
                    {
                        "cells": ["R1, R2", "2.7K", "R0603"],
                        "checked": False,
                        "has_check": True,
                    }
                ],
            }
        ]
        rows = rows_from_scraped(tables)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].refs, ["R1", "R2"])
        self.assertEqual(rows[0].value, "2.7K")
        self.assertEqual(rows[0].footprint, "R0603")


if __name__ == "__main__":
    unittest.main()
