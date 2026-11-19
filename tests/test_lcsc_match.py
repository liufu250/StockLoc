try:  # 无头 + 禁弹窗（tests/support.py）
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import unittest
from types import SimpleNamespace

from stockloc.jlc import JlcPart
from stockloc.lcsc_match import (
    KIND_CAPACITANCE,
    KIND_MODEL,
    KIND_RESISTANCE,
    evaluate_part,
    find_cheapest,
    format_capacitance,
    format_resistance,
    parse_capacitance,
    parse_dielectric,
    parse_resistance,
    parse_tolerance,
    parse_voltage,
    rank_parts,
    spec_from_fields,
    spec_from_line,
)


def make_part(
    code="C1",
    model="",
    package="0603",
    attrs=(),
    price=0.01,
    stock=100000,
    min_qty=1,
    library="base",
    tiers=None,
):
    return JlcPart(
        code=code,
        model=model,
        package=package,
        attrs=list(attrs),
        stock=stock,
        price_tiers=list(tiers or [(1, -1, price)]),
        initial_price=price,
        min_qty=min_qty,
        library=library,
    )


class ParseTests(unittest.TestCase):
    def test_resistance(self):
        self.assertEqual(parse_resistance("10kΩ"), 10000)
        self.assertEqual(parse_resistance("4K7"), 4700)
        self.assertAlmostEqual(parse_resistance("0R1"), 0.1)
        self.assertAlmostEqual(parse_resistance("R100"), 0.1)
        self.assertEqual(parse_resistance("1M"), 1e6)
        self.assertEqual(parse_resistance("100R"), 100)
        self.assertAlmostEqual(parse_resistance("10mΩ"), 0.01)
        self.assertIsNone(parse_resistance("SS34"))

    def test_capacitance(self):
        self.assertAlmostEqual(parse_capacitance("100nF"), 1e-7)
        self.assertAlmostEqual(parse_capacitance("4.7uF"), 4.7e-6)
        self.assertAlmostEqual(parse_capacitance("22pF"), 22e-12)
        self.assertAlmostEqual(parse_capacitance("100N"), 1e-7)
        self.assertAlmostEqual(parse_capacitance("10µF"), 1e-5)
        self.assertIsNone(parse_capacitance("10uH"))

    def test_voltage(self):
        self.assertEqual(parse_voltage("50V"), 50)
        self.assertEqual(parse_voltage("6.3V"), 6.3)
        self.assertEqual(parse_voltage("1kV"), 1000)
        self.assertEqual(parse_voltage("50VDC"), 50)
        self.assertIsNone(parse_voltage("0603"))

    def test_tolerance(self):
        self.assertEqual(parse_tolerance("±1%"), 1)
        self.assertEqual(parse_tolerance("0.1%"), 0.1)
        self.assertEqual(parse_tolerance("-20%~+80%"), 80)
        self.assertIsNone(parse_tolerance("0603"))

    def test_dielectric(self):
        self.assertEqual(parse_dielectric("NP0"), "C0G")
        self.assertEqual(parse_dielectric("NPO"), "C0G")
        self.assertEqual(parse_dielectric("X7R"), "X7R")
        self.assertEqual(parse_dielectric("Y5V"), "Y5V")
        self.assertEqual(parse_dielectric("-"), "")

    def test_format_roundtrip(self):
        self.assertEqual(format_resistance(10000), "10K")
        self.assertEqual(format_resistance(4700), "4.7K")
        self.assertEqual(format_resistance(100), "100R")
        self.assertEqual(format_capacitance(1e-7), "100nF")
        self.assertEqual(format_capacitance(4.7e-6), "4.7uF")
        self.assertEqual(format_capacitance(22e-12), "22pF")


class SpecTests(unittest.TestCase):
    def test_resistor_spec(self):
        spec = spec_from_fields(
            "10K-0603",
            "贴片电阻 10kΩ",
            "0603",
            tolerance="1%",
            qty=5,
        )
        self.assertEqual(spec.kind, KIND_RESISTANCE)
        self.assertEqual(spec.value, 10000)
        self.assertEqual(spec.package, "0603")
        self.assertEqual(spec.tolerance, 1)
        self.assertEqual(spec.qty, 5)
        self.assertEqual(spec.category, "电阻")

    def test_capacitor_spec(self):
        spec = spec_from_fields(
            "100nF-0603",
            "贴片电容 100nF",
            "0603",
            voltage="50V",
            dielectric="X7R",
            tolerance="10%",
            qty=5,
        )
        self.assertEqual(spec.kind, KIND_CAPACITANCE)
        self.assertAlmostEqual(spec.value, 1e-7)
        self.assertEqual(spec.voltage, 50)
        self.assertEqual(spec.dielectric, "X7R")
        self.assertEqual(spec.tolerance, 10)

    def test_model_spec(self):
        spec = spec_from_fields(
            "STM32F103C8T6", "主控 MCU STM32F103C8T6", "LQFP48"
        )
        self.assertEqual(spec.kind, KIND_MODEL)
        self.assertEqual(spec.category, "芯片")
        self.assertIsNone(spec.value)

    def test_spec_from_purchase_line(self):
        line = SimpleNamespace(
            pn="10K-0603",
            name="贴片电阻 10kΩ",
            note="",
            package="0603",
            voltage="",
            dielectric="",
            tolerance="1%",
            buy_qty=8,
            group="电阻",
        )
        spec = spec_from_line(line)
        self.assertEqual(spec.value, 10000)
        self.assertEqual(spec.tolerance, 1)
        self.assertEqual(spec.qty, 8)


class CompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.resistor = spec_from_fields(
            "10K-0603", "贴片电阻 10kΩ", "0603", tolerance="1%", qty=5
        )
        self.good_resistor = make_part(
            "C25804",
            "0603WAF1002T5E",
            "0603",
            [
                ("阻值", "10kΩ"),
                ("精度", "±1%"),
                ("最大电压", "75V"),
            ],
            price=0.002,
        )
        self.bad_tolerance = make_part(
            "C15401",
            "0603WAJ0103T5E",
            "0603",
            [("阻值", "10kΩ"), ("精度", "±5%")],
            price=0.0015,
        )

    def test_value_package_tolerance(self):
        good = evaluate_part(self.resistor, self.good_resistor)
        self.assertTrue(good.compatible)
        self.assertEqual(good.total_price, 0.01)

        bad = evaluate_part(self.resistor, self.bad_tolerance)
        self.assertFalse(bad.compatible)
        self.assertTrue(any("精度不足" in text for text in bad.reasons))

    def test_package_must_match(self):
        wrong = make_part(
            "C999",
            "0805WAF1002T5E",
            "0805",
            [("阻值", "10kΩ"), ("精度", "±1%")],
        )
        scored = evaluate_part(self.resistor, wrong)
        self.assertFalse(scored.compatible)
        self.assertTrue(any("封装不符" in text for text in scored.reasons))

    def test_stock_must_cover_quantity(self):
        low = make_part(
            "C999",
            "0603WAF1002T5E",
            "0603",
            [("阻值", "10kΩ"), ("精度", "±1%")],
            stock=2,
        )
        scored = evaluate_part(self.resistor, low)
        self.assertFalse(scored.compatible)
        self.assertTrue(any("库存不足" in text for text in scored.reasons))

    def test_cheapest_compatible_wins_over_cheaper_incompatible(self):
        another = make_part(
            "C98220",
            "RC0603FR-0710KL",
            "0603",
            [("阻值", "10kΩ"), ("精度", "±1%")],
            price=0.0023,
        )
        ranked = rank_parts(
            self.resistor, [self.bad_tolerance, another, self.good_resistor]
        )
        self.assertEqual(
            [item.part.code for item in ranked],
            ["C25804", "C98220", "C15401"],
        )
        self.assertTrue(ranked[0].compatible)
        self.assertFalse(ranked[-1].compatible)


class CapacitorTests(unittest.TestCase):
    def setUp(self):
        self.spec = spec_from_fields(
            "100nF-0603",
            "贴片电容 100nF",
            "0603",
            voltage="50V",
            dielectric="X7R",
            tolerance="10%",
            qty=5,
        )

    def _part(self, code, dielectric="X7R", voltage="50V", tolerance="±10%"):
        return make_part(
            code,
            code,
            "0603",
            [
                ("容值", "100nF"),
                ("精度", tolerance),
                ("耐压", voltage),
                ("温度系数/介质", dielectric),
            ],
            price=0.005,
        )

    def test_x7r_50v_passes(self):
        scored = evaluate_part(self.spec, self._part("C1591"))
        self.assertTrue(scored.compatible)

    def test_lower_dielectric_rejected(self):
        scored = evaluate_part(self.spec, self._part("C1688", "Y5V"))
        self.assertFalse(scored.compatible)
        self.assertTrue(any("介质不符" in text for text in scored.reasons))

    def test_lower_voltage_rejected(self):
        scored = evaluate_part(self.spec, self._part("C1", voltage="25V"))
        self.assertFalse(scored.compatible)
        self.assertTrue(any("耐压不足" in text for text in scored.reasons))

    def test_c0g_requirement_rejects_x7r(self):
        c0g = spec_from_fields(
            "100nF-0603",
            "贴片电容 100nF",
            "0603",
            voltage="50V",
            dielectric="C0G",
            tolerance="10%",
            qty=5,
        )
        self.assertFalse(evaluate_part(c0g, self._part("C1591")).compatible)
        self.assertTrue(
            evaluate_part(c0g, self._part("C1", dielectric="C0G")).compatible
        )


class ModelTests(unittest.TestCase):
    def setUp(self):
        self.spec = spec_from_fields(
            "STM32F103C8T6", "主控 MCU", "LQFP48"
        )

    def test_exact_model_and_reel_suffix(self):
        good = make_part("C8734", "STM32F103C8T6", "LQFP-48(7x7)")
        reel = make_part("C2969777", "STM32F103C8T6TR", "LQFP-48(7x7)")
        self.assertTrue(evaluate_part(self.spec, good).compatible)
        self.assertTrue(evaluate_part(self.spec, reel).compatible)

    def test_clone_rejected(self):
        clone = make_part("C393540", "APM32F103C8T6", "LQFP-48(7x7)")
        scored = evaluate_part(self.spec, clone)
        self.assertFalse(scored.compatible)
        self.assertTrue(any("型号不符" in text for text in scored.reasons))

    def test_package_still_checked(self):
        wrong = make_part("C1", "STM32F103C8T6", "LQFP-64")
        self.assertFalse(evaluate_part(self.spec, wrong).compatible)

    def test_designator_prefix_is_ignored(self):
        diode_spec = spec_from_fields(
            "D-SS34", "肖特基二极管 SS34", "SMA"
        )
        diode = make_part("C8678", "SS34", "SMA(DO-214AC)")
        self.assertTrue(evaluate_part(diode_spec, diode).compatible)

        mcu_spec = spec_from_fields(
            "IC-STM32F103C8", "主控 MCU", "LQFP48"
        )
        mcu = make_part("C8734", "STM32F103C8T6", "LQFP-48(7x7)")
        self.assertTrue(evaluate_part(mcu_spec, mcu).compatible)


class PriceTests(unittest.TestCase):
    def test_tier_price_at_quantity(self):
        part = make_part(
            "C1",
            "0603WAF1002T5E",
            "0603",
            [("阻值", "10kΩ"), ("精度", "±1%")],
            tiers=[(1, 999, 0.01), (1000, -1, 0.005)],
            stock=10000,
        )
        spec = spec_from_fields(
            "10K-0603", "贴片电阻", "0603", tolerance="1%", qty=1000
        )
        scored = evaluate_part(spec, part)
        self.assertEqual(scored.unit_price, 0.005)
        self.assertEqual(scored.total_price, 5.0)

    def test_min_order_quantity_is_used_for_price_and_stock(self):
        part = make_part(
            "C1",
            "0603WAF1002T5E",
            "0603",
            [("阻值", "10kΩ"), ("精度", "±1%")],
            tiers=[(1, 999, 0.01), (1000, -1, 0.005)],
            stock=10000,
            min_qty=5000,
        )
        spec = spec_from_fields(
            "10K-0603", "贴片电阻", "0603", tolerance="1%", qty=5
        )
        scored = evaluate_part(spec, part)
        self.assertEqual(scored.order_qty, 5000)
        self.assertEqual(scored.unit_price, 0.005)
        self.assertEqual(scored.total_price, 25.0)


class FakeLookup:
    def __init__(self, parts):
        self.parts = list(parts)
        self.calls = []
        self.last_error = ""

    def search(self, query, limit=30, refresh=False):
        self.calls.append(query)
        return list(self.parts)


class FindCheapestTests(unittest.TestCase):
    def test_returns_cheapest_compatible_and_queries(self):
        spec = spec_from_fields(
            "10K-0603", "贴片电阻 10kΩ", "0603", tolerance="1%", qty=5
        )
        cheap_bad = make_part(
            "C15401",
            "0603WAJ0103T5E",
            "0603",
            [("阻值", "10kΩ"), ("精度", "±5%")],
            price=0.0015,
        )
        cheap_good = make_part(
            "C25804",
            "0603WAF1002T5E",
            "0603",
            [("阻值", "10kΩ"), ("精度", "±1%")],
            price=0.002,
        )
        lookup = FakeLookup([cheap_bad, cheap_good])
        result = find_cheapest(lookup, spec)
        self.assertEqual(result.best.part.code, "C25804")
        self.assertEqual(result.error, "")
        self.assertEqual(lookup.calls, ["10K 0603"])

    def test_no_compatible_returns_reason(self):
        spec = spec_from_fields(
            "10K-0603", "贴片电阻 10kΩ", "0603", tolerance="1%", qty=5
        )
        lookup = FakeLookup(
            [
                make_part(
                    "C15401",
                    "0603WAJ0103T5E",
                    "0603",
                    [("阻值", "10kΩ"), ("精度", "±5%")],
                )
            ]
        )
        result = find_cheapest(lookup, spec)
        self.assertIsNone(result.best)
        self.assertIn("没有符合性能", result.error)
        self.assertTrue(result.candidates)

    def test_passive_without_package_is_not_matched(self):
        spec = spec_from_fields("10K", "贴片电阻", "", tolerance="1%")
        lookup = FakeLookup(
            [
                make_part(
                    "C25804",
                    "0603WAF1002T5E",
                    "0603",
                    [("阻值", "10kΩ"), ("精度", "±1%")],
                )
            ]
        )
        result = find_cheapest(lookup, spec)
        self.assertIsNone(result.best)
        self.assertIn("缺少封装", result.error)
        self.assertEqual(lookup.calls, [])

    def test_lookup_failure_is_reported(self):
        class FailingLookup:
            last_error = "请求失败：断网"

            def search(self, query, limit=30, refresh=False):
                return []

        spec = spec_from_fields(
            "10K-0603", "贴片电阻 10kΩ", "0603", tolerance="1%", qty=5
        )
        result = find_cheapest(FailingLookup(), spec)
        self.assertIsNone(result.best)
        self.assertIn("请求失败", result.error)


if __name__ == "__main__":
    unittest.main()
