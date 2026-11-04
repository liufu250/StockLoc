"""焊接匹配的归一化用例：型号后缀、封装别名、阻容写法、候选排序。

每类差异都配一条正例和一条「绝不能认」的反例（电流/电压/封装不同）。
"""

try:  # 无头 + 禁弹窗（tests/support.py）：discover 与 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import unittest

from stockloc.store import Slot
from stockloc.weld import (
    InventoryIndex,
    WeldRow,
    digits_ok,
    model_cores,
    parse_passive_text,
    pkg_key,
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


class ModelCoreTest(unittest.TestCase):
    def test_diode_packaging_suffixes(self):
        for text in ("1N4148W", "1N4148WS", "1N4148WT", "1N4148T",
                     "1N4148TR", "1N4148-13-F", "1N4148PBF", "1N4148REEL"):
            self.assertIn("1N4148", model_cores(text), text)

    def test_brand_and_lcsc_prefixes_are_not_the_model(self):
        self.assertIn("1N4148", model_cores("JLC-1N4148WS"))
        self.assertEqual(model_cores("C1591"), set())
        self.assertEqual(model_cores("C6119904,47uF"), set())

    def test_opamp_package_suffix(self):
        self.assertIn("LM358", model_cores("LM358DR"))
        self.assertIn("LM358", model_cores("LM358D"))

    def test_current_class_is_never_stripped(self):
        # SS14 是 1A，SS34 是 3A：剥完也不能一样
        self.assertFalse(model_cores("SS14") & model_cores("SS34"))
        self.assertFalse(model_cores("SS14") & model_cores("SS24"))
        self.assertFalse(model_cores("SS34") & model_cores("SS56"))
        self.assertFalse(digits_ok("14", "34"))

    def test_digits_guard(self):
        self.assertTrue(digits_ok("14148", "14148"))
        self.assertTrue(digits_ok("7333", "73331"))  # HT7333-A / HT7333A-1
        self.assertFalse(digits_ok("358", "393"))     # LM358 / LM393
        self.assertFalse(digits_ok("4d7", "47"))      # 4.7uH / 47uH
        self.assertFalse(digits_ok("111733", "111750"))  # 1117-3.3 / 1117-5.0

    def test_lcsc_packaging_suffix_is_dropped(self):
        self.assertIn("BAT54S", model_cores("BAT54S,215"))
        self.assertIn("SGM61410XN6G", model_cores("SGM61410XN6G/TR"))


class PackageAliasTest(unittest.TestCase):
    def test_sod(self):
        self.assertEqual(pkg_key("SOD323"), pkg_key("SOD-323"))
        self.assertEqual(pkg_key("SOD-323_L1.8-W1.3-LS2.5-RD"), "SOD323")
        self.assertNotEqual(pkg_key("SOD-323"), pkg_key("SOD-123"))

    def test_metric_and_imperial_sizes(self):
        self.assertEqual(pkg_key("0603"), pkg_key("1608"))
        self.assertEqual(pkg_key("0805"), pkg_key("2012"))
        self.assertEqual(pkg_key("0402"), pkg_key("1005"))
        self.assertEqual(pkg_key("1206"), pkg_key("3216"))
        self.assertNotEqual(pkg_key("0603"), pkg_key("0805"))

    def test_diode_packages(self):
        self.assertEqual(pkg_key("SMA"), pkg_key("DO-214AC"))
        self.assertEqual(pkg_key("SMA(DO-214AC)"), "SMA")
        self.assertEqual(pkg_key("SMA_L4.3-W2.6-LS5.0-RD"), "SMA")
        self.assertEqual(pkg_key("DO-214AA"), pkg_key("SMB"))
        self.assertNotEqual(pkg_key("SMA"), pkg_key("SMB"))

    def test_sot(self):
        self.assertEqual(pkg_key("SOT23"), pkg_key("SOT-23"))
        self.assertEqual(pkg_key("SOT-23-3_L2.9-W1.3-P1.90-LS2.4-BR"), "SOT23")
        self.assertNotEqual(pkg_key("SOT-23-6_L2.9-W1.6"), "SOT23")

    def test_pn_is_not_a_package(self):
        # 料号里没有封装时不能把 4.7uH 当成封装键，否则会挡掉自己的匹配
        self.assertEqual(pkg_key("4.7uH"), "47UH")  # 宽松模式保持原行为
        from stockloc.weld import pkg_from_pn

        self.assertEqual(pkg_from_pn("4.7uH"), "")
        self.assertEqual(pkg_from_pn("HT7333A-1"), "")


class PassiveValueTest(unittest.TestCase):
    def test_capacitor_spellings(self):
        for text in ("100N", "100nF", "0.1uF", "0.1UF", "100nF X7R 10%"):
            kind, value = parse_passive_text(text)
            self.assertEqual(kind, "C", text)
            self.assertAlmostEqual(value, 1e-7, places=15)

    def test_resistor_spellings(self):
        for text in ("4K7", "4.7K", "4k7", "4.7kΩ", "4700R"):
            kind, value = parse_passive_text(text)
            self.assertEqual(kind, "R", text)
            self.assertAlmostEqual(value, 4700.0)

    def test_ohm_sign_and_detail_link(self):
        self.assertEqual(parse_passive_text("10kΩ"), ("R", 10000.0))
        self.assertEqual(parse_passive_text("10kΩ详情"), ("R", 10000.0))
        self.assertEqual(parse_passive_text("1kΩ"), ("R", 1000.0))
        self.assertEqual(parse_passive_text("0详情"), None)

    def test_value_with_extra_fields(self):
        kind, value = parse_passive_text("1uF/0603/25V")
        self.assertEqual(kind, "C")
        self.assertAlmostEqual(value, 1e-6)
        kind, value = parse_passive_text("100nF/50V")
        self.assertEqual(kind, "C")
        self.assertAlmostEqual(value, 1e-7)

    def test_inductor_is_not_a_capacitor(self):
        self.assertIsNone(parse_passive_text("4.7uH"))
        self.assertIsNone(parse_passive_text("47uH"))


class NormalizedMatchTest(unittest.TestCase):
    def setUp(self):
        self.index = InventoryIndex(
            [
                mk_slot("1N4148W", "SOD-123", box="二极管盒", row=0, col=0),
                mk_slot("LM358", "SOIC-8", box="芯片盒", row=1, col=0),
                mk_slot("BAT54S", "SOT-23", box="二极管盒", row=2, col=0),
                mk_slot("SGM61410XN6G/TR", "SOT-23-6", box="芯片盒", row=3, col=0),
                mk_slot("SS34", "SMA", box="二极管盒", row=4, col=0),
                mk_slot("LM393", "SOIC-8", box="芯片盒", row=5, col=0),
                mk_slot("100N", "1608", box="电容盒", row=0, col=1),
                mk_slot("4K7", "0603", box="电阻盒", row=1, col=1),
                mk_slot("10K", "0805", box="电阻盒", row=2, col=1),
                mk_slot("47uH", "", box="电感盒", row=3, col=1),
                mk_slot("4.7uH", "", box="电感盒", row=3, col=2),
            ]
        )

    def pns(self, row):
        slots, _ = self.index.match(row)
        return sorted({slot.pn for slot in slots})

    def test_diode_suffix_variants_match(self):
        for model in ("1N4148WS", "1N4148WT", "1N4148"):
            self.assertEqual(
                self.pns(WeldRow(model=model, footprint="SOD-123")), ["1N4148W"]
            )
        # 封装不同的（WS 是 SOD-323）不自动认，只当候选
        self.assertEqual(self.pns(WeldRow(model="1N4148WS", footprint="SOD-323")), [])
        cands = self.index.suggest(WeldRow(model="1N4148WS", footprint="SOD-323"))
        self.assertIn("1N4148W", [slot.pn for slot, _s, _w in cands])

    def test_opamp_suffix_and_package_name(self):
        self.assertEqual(
            self.pns(WeldRow(model="LM358DR", footprint="SOIC-8")), ["LM358"]
        )

    def test_current_class_is_not_interchangeable(self):
        self.assertEqual(self.pns(WeldRow(model="SS14", footprint="SMA")), [])

    def test_different_part_in_same_family(self):
        self.assertEqual(self.pns(WeldRow(model="LM358", footprint="SOIC-8")), ["LM358"])
        self.assertEqual(self.pns(WeldRow(model="LM385", footprint="SOIC-8")), [])

    def test_lcsc_packaging_suffix(self):
        self.assertEqual(
            self.pns(WeldRow(model="BAT54S,215", footprint="SOT-23")), ["BAT54S"]
        )

    def test_manufacturer_suffix_by_containment(self):
        self.assertEqual(
            self.pns(
                WeldRow(
                    model="SGM61410XN6G-JSM",
                    footprint="SOT-23-6_L2.9-W1.6-P0.95-LS2.8-BL",
                )
            ),
            ["SGM61410XN6G/TR"],
        )

    def test_metric_package_alias(self):
        self.assertEqual(
            self.pns(WeldRow(value="0.1uF", footprint="C0603")), ["100N"]
        )

    def test_dielectric_and_tolerance_are_explained_not_matched(self):
        slots, note = self.index.match(
            WeldRow(value="100nF X7R 10%", footprint="C0603")
        )
        self.assertTrue(slots)
        self.assertIn("X7R", note)
        self.assertIn("10%", note)
        # 介质不同也照样按值+封装匹配，只是说明里提醒一句
        slots, note = self.index.match(WeldRow(value="100nF C0G", footprint="C0603"))
        self.assertTrue(slots)
        self.assertIn("C0G", note)

    def test_resistor_and_capacitor_values(self):
        self.assertEqual(self.pns(WeldRow(value="4.7K", footprint="R0603")), ["4K7"])
        self.assertEqual(self.pns(WeldRow(value="10kΩ", footprint="R0805")), ["10K"])

    def test_same_value_different_package_is_rejected(self):
        self.assertEqual(self.pns(WeldRow(value="10K", footprint="R0603")), [])
        self.assertEqual(self.pns(WeldRow(value="10kΩ", footprint="0603")), [])

    def test_opamp_in_other_package_is_rejected(self):
        self.assertEqual(
            self.pns(WeldRow(model="LM358", footprint="SOT-23-5_L2.9-W1.6")), []
        )

    def test_inductance_is_not_confused(self):
        self.assertEqual(self.pns(WeldRow(value="4.7uH", footprint="IND-SMD_L4.0")), ["4.7uH"])
        self.assertEqual(self.pns(WeldRow(value="10uH", footprint="IND-SMD_L4.0")), [])


class SuggestionTest(unittest.TestCase):
    def setUp(self):
        self.index = InventoryIndex(
            [
                mk_slot("LM358", "SOIC-8", box="芯片盒", row=0, col=0),
                mk_slot("HT7333A-1", "SOT-89", box="芯片盒", row=1, col=0),
                mk_slot("SS14", "SMA", box="二极管盒", row=2, col=0),
                mk_slot("10K", "0805", box="电阻盒", row=0, col=1),
            ]
        )

    def test_candidate_does_not_become_a_match(self):
        row = WeldRow(model="LM358", footprint="SOT-23-5_L2.9-W1.6")
        slots, _ = self.index.match(row)
        self.assertEqual(slots, [])
        cands = self.index.suggest(row)
        self.assertTrue(cands)
        slot, score, why = cands[0]
        self.assertEqual(slot.pn, "LM358")
        self.assertGreater(score, 0.8)
        self.assertIn("封装不同", why)
        # 候选只是候选，不能自己变成这一行的库位
        self.assertEqual(row.slots, [])

    def test_near_miss_chip_is_suggested(self):
        cands = self.index.suggest(WeldRow(model="HT7333-A", footprint="SOT-89-3"))
        self.assertEqual(cands[0][0].pn, "HT7333A-1")
        self.assertIn("封装一致", cands[0][2])

    def test_wrong_current_class_is_not_suggested(self):
        cands = self.index.suggest(WeldRow(model="SS34", footprint="SMA"))
        self.assertNotIn("SS14", [slot.pn for slot, _score, _why in cands])

    def test_passive_with_other_package_is_only_a_candidate(self):
        row = WeldRow(value="10K", footprint="R0603")
        self.assertEqual(self.index.match(row)[0], [])
        cands = self.index.suggest(row)
        self.assertEqual(cands[0][0].pn, "10K")
        self.assertIn("封装不同", cands[0][2])
        self.assertLess(cands[0][1], 0.8)

    def test_candidates_are_not_capped(self):
        index = InventoryIndex(
            [mk_slot(f"LM358{chr(65 + i)}", "SOIC-8", row=i, col=0) for i in range(12)]
        )
        self.assertEqual(
            len(index.suggest(WeldRow(model="LM358X", footprint="SOIC-8"))), 12
        )
        # 需要截断时才传 limit
        self.assertEqual(
            len(index.suggest(WeldRow(model="LM358X", footprint="SOIC-8"), 3)), 3
        )


if __name__ == "__main__":
    unittest.main()
