try:  # 无头 + 禁弹窗（tests/support.py）：discover 与 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import unittest

from stockloc.inventory_match import (
    ALT,
    BAD,
    EXACT,
    NEAR,
    SAME,
    build_catalog,
    candidates_for,
    catalog_brief,
    need_from,
    validate_ai_match,
)
from stockloc.store import Slot


def mk_slot(box, row, col, qty, pn, spec="", voltage=""):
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
        voltage=voltage,
    )


class CatalogTest(unittest.TestCase):
    def test_groups_by_pn_and_package_and_sums_qty(self):
        parts = {"10K": {"name": "贴片电阻"}}
        locations = {
            "10K": [
                mk_slot("A盒", 0, 0, 5, "10K", "0603"),
                mk_slot("B盒", 0, 0, 7, "10K", "0603"),
                mk_slot("A盒", 0, 1, 2, "10K", "0805"),
            ]
        }
        catalog = build_catalog(parts, locations)
        self.assertEqual(len(catalog), 2)
        by_package = {part.package: part for part in catalog}
        self.assertEqual(by_package["0603"].qty, 12)
        self.assertEqual(by_package["0603"].name, "贴片电阻")
        self.assertEqual(by_package["0805"].qty, 2)

    def test_package_from_pn_when_slot_spec_empty(self):
        catalog = build_catalog(
            {}, {"10K-0603": [mk_slot("A盒", 0, 0, 1, "10K-0603")]}
        )
        self.assertEqual(catalog[0].package, "0603")
        self.assertEqual(catalog[0].bom_child, "10K-0603")

    def test_uncounted_slot_keeps_unknown_stock(self):
        catalog = build_catalog(
            {}, {"10K": [mk_slot("A盒", 0, 0, None, "10K", "0603")]}
        )
        self.assertFalse(catalog[0].counted)
        self.assertEqual(catalog[0].qty_text, "?")

    def test_bom_child_adds_package_for_passive(self):
        catalog = build_catalog(
            {}, {"0.1uF": [mk_slot("A盒", 0, 0, 1, "0.1uF", "0603")]}
        )
        self.assertEqual(catalog[0].bom_child, "0.1uF-0603")


class CandidateTest(unittest.TestCase):
    def setUp(self):
        self.catalog = build_catalog(
            {
                "10K": {"name": "贴片电阻", "tolerance": "±1%"},
                "0.1uF": {
                    "name": "贴片电容(MLCC)",
                    "voltage": "50V",
                    "dielectric": "X7R",
                },
                "STM32F103C8T6TR": {"name": "单片机(MCU / MPU / SOC)"},
            },
            {
                "10K": [mk_slot("A盒", 0, 0, 10, "10K", "0603")],
                "0.1uF": [mk_slot("A盒", 0, 1, 20, "0.1uF", "0603")],
                "STM32F103C8T6TR": [
                    mk_slot("B盒", 0, 0, 2, "STM32F103C8T6TR", "LQFP48")
                ],
            },
        )

    def test_exact_pn_same_package(self):
        candidates = candidates_for(need_from("10K-0603"), self.catalog)
        self.assertEqual(candidates[0].part.pn, "10K")
        self.assertEqual(candidates[0].level, EXACT)
        self.assertTrue(candidates[0].auto)

    def test_passive_value_spelling_is_same(self):
        candidates = candidates_for(need_from("100nF-0603"), self.catalog)
        self.assertEqual(candidates[0].part.pn, "0.1uF")
        self.assertEqual(candidates[0].level, SAME)
        self.assertTrue(candidates[0].auto)
        self.assertEqual(candidates[0].part.bom_child, "0.1uF-0603")

    def test_passive_child_suffix_wins_over_conflicting_meta(self):
        need = need_from("10K-0603", package="0805")
        self.assertEqual(need.package, "0603")
        self.assertEqual(need.base, "10K")

    def test_package_mismatch_needs_confirmation(self):
        candidates = candidates_for(need_from("10K-0805"), self.catalog)
        self.assertEqual(candidates[0].level, NEAR)
        self.assertFalse(candidates[0].auto)
        self.assertIn("封装不同", candidates[0].reason)

    def test_voltage_shortage_is_bad(self):
        candidates = candidates_for(
            need_from("100nF-0603", voltage="100V"), self.catalog
        )
        self.assertEqual(candidates[0].level, BAD)
        self.assertFalse(candidates[0].auto)
        self.assertIn("耐压", candidates[0].reason)

    def test_model_package_suffix_is_same(self):
        candidates = candidates_for(
            need_from("STM32F103C8T6", package="LQFP48"), self.catalog
        )
        self.assertEqual(candidates[0].part.pn, "STM32F103C8T6TR")
        self.assertEqual(candidates[0].level, SAME)
        self.assertTrue(candidates[0].auto)

    def test_model_short_form_is_same(self):
        candidates = candidates_for(
            need_from("STM32F103C8", package="LQFP48"), self.catalog
        )
        self.assertEqual(candidates[0].part.pn, "STM32F103C8T6TR")
        self.assertEqual(candidates[0].level, SAME)

    def test_different_model_numbers_are_not_matched(self):
        catalog = build_catalog(
            {"SS34": {"name": "肖特基二极管"}},
            {"SS34": [mk_slot("A盒", 0, 0, 10, "SS34", "SMA")]},
        )
        self.assertEqual(
            candidates_for(need_from("SS14", package="SMA"), catalog), []
        )


class AIValidationTest(unittest.TestCase):
    def setUp(self):
        self.catalog = build_catalog(
            {"0.1uF": {"name": "贴片电容(MLCC)", "voltage": "50V"}},
            {"0.1uF": [mk_slot("A盒", 0, 0, 20, "0.1uF", "0603")]},
        )

    def test_unknown_pn_is_rejected(self):
        candidate, warning = validate_ai_match(
            need_from("100nF-0603"), "C12345", self.catalog
        )
        self.assertIsNone(candidate)
        self.assertIn("不在库存里", warning)

    def test_valid_pn_is_accepted_and_marked_ai(self):
        candidate, warning = validate_ai_match(
            need_from("100nF-0603"), "0.1uF", self.catalog, "同值同封装"
        )
        self.assertIsNotNone(candidate)
        self.assertEqual(candidate.source, "ai")
        self.assertIn("同值同封装", candidate.reason)
        self.assertEqual(warning, "")

    def test_bad_voltage_is_rejected(self):
        candidate, warning = validate_ai_match(
            need_from("100nF-0603", voltage="100V"), "0.1uF", self.catalog
        )
        self.assertIsNone(candidate)
        self.assertIn("不满足", warning)

    def test_ai_match_accepts_package_suffix(self):
        candidate, warning = validate_ai_match(
            need_from("100nF-0603"), "0.1uF-0603", self.catalog
        )
        self.assertIsNotNone(candidate)
        self.assertEqual(warning, "")


class BriefTest(unittest.TestCase):
    def test_brief_has_header_and_stock(self):
        catalog = build_catalog(
            {"10K": {"name": "贴片电阻"}},
            {"10K": [mk_slot("A盒", 0, 0, 10, "10K", "0603")]},
        )
        text = catalog_brief(catalog)
        self.assertIn("料号 | 名称 | 封装", text)
        self.assertIn("10K", text)
        self.assertIn("贴片电阻", text)
        self.assertIn("0603", text)

    def test_brief_is_capped(self):
        catalog = build_catalog(
            {f"PN{i}": {"name": "x"} for i in range(20)},
            {
                f"PN{i}": [mk_slot("A盒", 0, i, 1, f"PN{i}", "0603")]
                for i in range(20)
            },
        )
        text = catalog_brief(catalog, max_chars=100)
        self.assertIn("已截断", text)


if __name__ == "__main__":
    unittest.main()
