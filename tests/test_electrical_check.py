try:  # 无头 + 禁弹窗（tests/support.py）：discover 与 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import unittest

from stockloc.electrical_check import GREEN, ORANGE, RED, check_candidate


def cap(value="100nF", voltage="50V", tolerance="±5%",
        package="C0603", part_type="电容", **extra):
    part = {
        "value": value,
        "voltage": voltage,
        "tolerance": tolerance,
        "package": package,
        "type": part_type,
    }
    part.update(extra)
    return part


class ElectricalCheckTest(unittest.TestCase):
    def test_voltage_too_low_is_red(self):
        result = check_candidate(cap(voltage="25V"), cap(voltage="16V"))
        self.assertEqual(result.level, RED)
        self.assertTrue(any("耐压" in reason for reason in result.reasons))

    def test_tolerance_too_loose_is_red(self):
        result = check_candidate(cap(tolerance="±1%"), cap(tolerance="±5%"))
        self.assertEqual(result.level, RED)
        self.assertTrue(any("精度" in reason for reason in result.reasons))

    def test_value_within_5_percent_is_green(self):
        result = check_candidate(cap(value="100nF"), cap(value="101.2nF"))
        self.assertEqual(result.level, GREEN)
        self.assertTrue(any("偏差" in reason for reason in result.reasons))

    def test_value_beyond_5_percent_is_red(self):
        result = check_candidate(cap(value="100nF"), cap(value="108nF"))
        self.assertEqual(result.level, RED)
        self.assertTrue(any("偏差" in reason for reason in result.reasons))

    def test_package_mismatch_is_red(self):
        result = check_candidate(cap(package="C0603"), cap(package="R0603"))
        self.assertEqual(result.level, RED)
        self.assertTrue(any("封装" in reason for reason in result.reasons))

    def test_missing_parameters_is_orange(self):
        result = check_candidate(
            cap(),
            {"value": "100nF", "package": "C0603", "type": "电容"},
        )
        self.assertEqual(result.level, ORANGE)
        self.assertTrue(any("缺参数" in reason for reason in result.reasons))

    def test_104_100nf_01uf_are_equivalent(self):
        writings = ("104", "100nF", "0.1uF")
        for need_value in writings:
            for cand_value in writings:
                with self.subTest(need=need_value, candidate=cand_value):
                    result = check_candidate(
                        cap(value=need_value), cap(value=cand_value)
                    )
                    self.assertEqual(result.level, GREEN, result.reasons)

    def test_type_mismatch_is_red(self):
        result = check_candidate(cap(), cap(part_type="电阻"))
        self.assertEqual(result.level, RED)
        self.assertTrue(any("类型" in reason for reason in result.reasons))

    def test_better_parameters_are_green(self):
        result = check_candidate(
            cap(voltage="25V", tolerance="±5%"),
            cap(voltage="50V", tolerance="±1%"),
        )
        self.assertEqual(result.level, GREEN)
        self.assertTrue(any("耐压 50V ≥ 25V" in reason for reason in result.reasons))
        self.assertTrue(any("精度 1% ≤ 5%" in reason for reason in result.reasons))


if __name__ == "__main__":
    unittest.main()
