try:  # 无头 + 禁弹窗（tests/support.py）：discover 与 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import unittest

from stockloc.store import Slot
from stockloc.weld import (
    InventoryIndex,
    SIDE_BOTTOM,
    SIDE_TOP,
    WeldRow,
    is_through_hole,
    package_rank,
    parse_passive_text,
    pkg_key,
    recommend_sorted,
    row_package,
    row_phase,
    row_side,
    rows_from_pcbdata,
    rows_from_scraped,
    side_label,
    split_faces,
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

    def test_milli_ohm_is_not_mega_ohm(self):
        # 20mΩ / 20mR 是毫欧（0.02），不能因为统一大写读成 20MΩ。
        self.assertAlmostEqual(parse_passive_text("20mR")[1], 0.02, places=12)
        self.assertAlmostEqual(parse_passive_text("20mΩ")[1], 0.02, places=12)
        self.assertAlmostEqual(parse_passive_text("0.02R")[1], 0.02, places=12)
        self.assertEqual(parse_passive_text("20M")[1], 20e6)

    def test_frequency_is_not_a_resistor(self):
        self.assertIsNone(parse_passive_text("24MHz"))
        self.assertIsNone(parse_passive_text("32.768KHz"))
        self.assertIsNone(parse_passive_text("4.7uH"))
        self.assertIsNone(parse_passive_text("1mH"))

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


class SplitFacesTest(unittest.TestCase):
    """一行里正反面都有位号的贴片行，拆成两面两行（各认各的）。"""

    @staticmethod
    def row(top, bottom, qty=None, footprint="0402", key="k"):
        return WeldRow(
            top_refs=list(top),
            bottom_refs=list(bottom),
            value="1kΩ 详情",
            footprint=footprint,
            bom_qty=qty,
            key=key,
        )

    def test_cross_face_row_becomes_one_row_per_face(self) -> None:
        rows = split_faces([self.row(["C10"], ["C8"], qty=2)])
        self.assertEqual(len(rows), 2)
        got = sorted((tuple(row.top_refs), tuple(row.bottom_refs)) for row in rows)
        self.assertEqual(got, [((), ("C8",)), (("C10",), ())])
        self.assertEqual({row.face for row in rows}, {SIDE_TOP, SIDE_BOTTOM})
        # 两面的 key 还是原来那一行：点原生「已焊接」勾选框点的是同一行
        self.assertEqual({row.key for row in rows}, {"k"})

    def test_usage_is_split_across_the_two_faces(self) -> None:
        rows = split_faces([self.row(["R7"], ["R62", "R2", "R6"], qty=4)])
        self.assertEqual(sum(row.usage for row in rows), 4)
        self.assertEqual(sorted(row.usage for row in rows), [1, 3])

    def test_single_face_and_through_hole_rows_are_kept(self) -> None:
        single = self.row(["C2"], [])
        through = self.row(["J1"], ["J1"], footprint="HDR-2.54")
        rows = split_faces([single, through])
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1].refs, ["J1", "J1"])
        self.assertFalse(rows[1].face)


class RecommendOrderTest(unittest.TestCase):
    @staticmethod
    def row(refs, footprint, value=""):
        return WeldRow(
            top_refs=refs.split(","), value=value, footprint=footprint
        )

    def test_big_passive_group_first_and_same_package_adjacent(self):
        rows = [
            self.row("R1", "0603", "10K"),
            self.row("C1", "0603S", "100nF"),
            self.row("C2", "0603S", "1uF"),
            self.row("R2", "0805", "1K"),
            self.row("U1", "LQFP-48"),
        ]
        ordered = recommend_sorted(rows)
        self.assertEqual(
            [row.refs[0] for row in ordered], ["C1", "C2", "R1", "R2", "U1"]
        )
        # 0603 与 0603S 归到同一个封装组，不会被拆开
        self.assertEqual(row_package(ordered[0]), row_package(ordered[2]))

    def test_same_package_same_value_adjacent_even_with_different_usage(self):
        rows = [
            self.row("C19,C21", "C0603", "100nF"),  # 2 颗
            self.row("C1,C2,C3", "C0603", "10uF"),  # 3 颗
            self.row("C37,C40,C41,C42", "C0603_NEW", "100nF"),  # 4 颗
        ]
        ordered = recommend_sorted(rows)
        self.assertEqual(
            [row.refs[0] for row in ordered], ["C37", "C19", "C1"]
        )
        # 100nF / 0.1uF 这种同值不同写法也按一个值组排
        rows = [
            self.row("C1", "C0603", "100nF"),
            self.row("C2", "C0603", "10uF"),
            self.row("C3", "C0603_NEW", "0.1uF"),
        ]
        ordered = recommend_sorted(rows)
        self.assertEqual([row.refs[0] for row in ordered], ["C1", "C3", "C2"])

    def test_reflow_parts_always_sort_before_through_hole(self):
        # 贴片连接器 / FPC 软排即便排在「大 IC」档，也必须排在所有直插之前
        rows = [
            self.row("J1", "HDR-TH_1P-V-M"),
            self.row("U1", "LQFP-48"),
            self.row("CN1", "CONN-SMD_1.0T-4P-WT"),
            self.row("R3", "RES-TH_L16.5-W3.5"),
            self.row("FPC1", "FPC_P1.00-10P_软排"),
            self.row("U2", "PWRM-TH_B0505S-1WR3"),
            self.row("C1", "0603", "100nF"),
        ]
        ordered = [row.refs[0] for row in recommend_sorted(rows)]
        self.assertEqual(ordered[-1], "U2")  # 直插电源模块最后
        through = {"J1", "R3", "U2"}
        last_reflow = max(
            index for index, ref in enumerate(ordered) if ref not in through
        )
        first_through = min(
            index for index, ref in enumerate(ordered) if ref in through
        )
        self.assertLess(last_reflow, first_through, ordered)

    def test_row_side_and_phase_split_front_back_through_hole(self):
        top = WeldRow(top_refs=["R1"], value="10K", footprint="0603")
        bottom = WeldRow(bottom_refs=["R9"], value="4K7", footprint="0603")
        both = WeldRow(
            top_refs=["R2"], bottom_refs=["R3"], value="1K",
            footprint="0603",
        )
        through = WeldRow(top_refs=["J1"], footprint="HDR-2.54-4P")
        self.assertEqual(row_side(top), SIDE_TOP)
        self.assertEqual(row_side(bottom), SIDE_BOTTOM)
        self.assertEqual(row_side(both), "both")
        self.assertEqual(side_label(top), "正面")
        self.assertEqual(side_label(bottom), "反面")
        self.assertEqual(side_label(both), "正反面")
        self.assertEqual(side_label(through), "直插")

        self.assertEqual(row_phase(top, SIDE_TOP), 0)
        self.assertEqual(row_phase(bottom, SIDE_TOP), 1)
        self.assertEqual(row_phase(bottom, SIDE_BOTTOM), 0)
        self.assertEqual(row_phase(top, SIDE_BOTTOM), 1)
        self.assertEqual(row_phase(both, SIDE_TOP), 1)
        self.assertEqual(row_phase(through, SIDE_TOP), 2)

        ordered = recommend_sorted([through, bottom, top], SIDE_TOP)
        self.assertEqual([row.refs[0] for row in ordered], ["R1", "R9", "J1"])
        ordered = recommend_sorted([through, bottom, top], SIDE_BOTTOM)
        self.assertEqual([row.refs[0] for row in ordered], ["R9", "R1", "J1"])

    def test_smd_footprints_with_sw_fpc_cap_are_not_through_hole(self):
        # 判据是「能不能上回流焊台」：能回流的一律算贴片
        for footprint in (
            "CAP-SMD_BD6.3-L6.6-W6.6-FD",
            "FPC-SMD_6P-P0.50_XUNPU_FPC-05F-6PH20",
            "SW-SMD_4P-L4.2-W3.2-P2.15-LS4.6-1",
            "SW-4.5x4.5",
            "SMTD-CONN-2P",
            "CONN-表面贴装-2P",
            "CONN-SMD_1.0T-4P-WT",
            "FPC_P1.00-10P_软排",
            "SOT-89-3",
            "SOIC-8_L5.3",
            "QFN-32_L4.0",
            "USB-C_SMD-TYPE-C",
        ):
            row = WeldRow(top_refs=["X1"], footprint=footprint)
            self.assertFalse(is_through_hole(row), footprint)
        for footprint in (
            "CAP-TH_L6.5-W2.5-P7.50-D0.6",
            "RES-TH_L16.5-W3.5-P7.50-D0.8-S2.10",
            "CONN-TH_2P-P5.08_WJ2EDGRC-5.08-2P",
            "DIP-8",
            "SW-TH_4.5",
            "HDR-TH_1P-V-M",
            "PWRM-TH_B0505S-1WR3",
            "TO-220",
            "SIP-3",
        ):
            row = WeldRow(top_refs=["X2"], footprint=footprint)
            self.assertTrue(is_through_hole(row), footprint)
        # 直插电源模块仍按「最后焊」排（13），只影响门禁不影响档位
        self.assertEqual(package_rank("PWRM-TH_B0505S-1WR3"), 13)


if __name__ == "__main__":
    unittest.main()
