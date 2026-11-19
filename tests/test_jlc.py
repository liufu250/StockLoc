try:  # 无头 + 禁弹窗（tests/support.py）：discover 和 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import json
import tempfile
import unittest
from pathlib import Path

from stockloc.jlc import (
    ATTR_ZH,
    JlcLookup,
    JlcPart,
    _RateLimiter,
    attr_zh,
    classify,
    compare_rows,
)

FIXTURES = Path(__file__).parent / "fixtures" / "jlc"


def fixture(code: str) -> dict:
    """读取真实接口响应的原样存档（测试不联网）。"""
    return json.loads((FIXTURES / f"{code}.json").read_text(encoding="utf-8"))


class FastLimiter:
    """测试用的假限速器：只计数，不真的等。"""

    def __init__(self) -> None:
        self.calls = 0

    def acquire(self) -> None:
        self.calls += 1


class CountingTransport:
    def __init__(self, response: dict | None = None) -> None:
        self.response = response
        self.calls: list[tuple[str, float]] = []

    def __call__(self, keyword: str, timeout: float) -> dict:
        self.calls.append((keyword, timeout))
        if self.response is None:
            raise OSError("断网")
        return self.response


def make_lookup(folder: str, transport, **kwargs) -> JlcLookup:
    return JlcLookup(
        Path(folder) / "jlc_cache.json",
        transport=transport,
        limiter=FastLimiter(),
        retry_delay=0,
        **kwargs,
    )


class CacheTests(unittest.TestCase):
    def test_hit_does_not_request_again(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            transport = CountingTransport(fixture("C25804"))
            lookup = make_lookup(folder, transport)
            first = lookup.get("C25804")
            self.assertIsNotNone(first)
            self.assertEqual(first.code, "C25804")
            self.assertEqual(len(transport.calls), 1)

            second = lookup.get("C25804")
            self.assertEqual(second.code, "C25804")
            self.assertEqual(len(transport.calls), 1)  # 命中缓存，没再发请求
            self.assertEqual(lookup.last_error, "")

            cache = json.loads(
                (Path(folder) / "jlc_cache.json").read_text(encoding="utf-8")
            )
            self.assertIn("C25804", cache)
            self.assertTrue(cache["C25804"]["fetched_at"].endswith("Z"))

    def test_expired_entry_is_refetched(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            transport = CountingTransport(fixture("C1525"))
            lookup = make_lookup(folder, transport)
            lookup.get("C1525")
            self.assertEqual(len(transport.calls), 1)

            # 把内存里的时间戳改旧，模拟 TTL 到期。
            lookup._cache["C1525"]["fetched_at"] = "2020-01-01T00:00:00Z"
            again = lookup.get("C1525")
            self.assertIsNotNone(again)
            self.assertEqual(len(transport.calls), 2)

    def test_refresh_forces_request(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            transport = CountingTransport(fixture("C1525"))
            lookup = make_lookup(folder, transport)
            lookup.get("C1525")
            lookup.get("C1525", refresh=True)
            self.assertEqual(len(transport.calls), 2)


class FailureTests(unittest.TestCase):
    def test_failure_returns_none_and_records_error(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            transport = CountingTransport(None)
            lookup = make_lookup(folder, transport)
            self.assertIsNone(lookup.get("C25804"))
            self.assertIn("请求失败", lookup.last_error)
            self.assertEqual(len(transport.calls), 2)  # 首次 + 重试 1 次
            self.assertFalse((Path(folder) / "jlc_cache.json").exists())

    def test_code_mismatch_rejected(self) -> None:
        bad = {
            "data": {
                "componentPageInfo": {
                    "list": [
                        {
                            "componentCode": "C11111",
                            "componentModelEn": "别的料",
                        }
                    ]
                }
            }
        }
        with tempfile.TemporaryDirectory() as folder:
            lookup = make_lookup(folder, CountingTransport(bad))
            self.assertIsNone(lookup.get("C25804"))
            self.assertIn("没有有效的元件", lookup.last_error)

    def test_invalid_code_shape_ignored(self) -> None:
        rows = {
            "data": {
                "componentPageInfo": {
                    "list": [
                        {"componentCode": "X1", "componentModelEn": "假的"},
                        {"componentCode": "c99999", "componentModelEn": "真的"},
                    ]
                }
            }
        }
        with tempfile.TemporaryDirectory() as folder:
            lookup = make_lookup(folder, CountingTransport(rows))
            part = lookup.get("某个型号")
            self.assertIsNotNone(part)
            self.assertEqual(part.code, "C99999")
            self.assertEqual(part.matched_by, "keyword")
            self.assertEqual(len(part.attrs), 0)


class KeywordTests(unittest.TestCase):
    def test_keyword_match_is_marked(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            lookup = make_lookup(folder, CountingTransport(fixture("C8734")))
            part = lookup.get("STM32F103C8T6")
            self.assertIsNotNone(part)
            self.assertEqual(part.code, "C8734")
            self.assertEqual(part.matched_by, "keyword")
            # 关键词结果同时按真实编号缓存，下次查编号不再请求。
            lookup.get("C8734")
            self.assertEqual(len(lookup._transport.calls), 1)

    def test_exact_code_is_marked_code(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            lookup = make_lookup(folder, CountingTransport(fixture("C5213")))
            part = lookup.get("c5213")
            self.assertEqual(part.code, "C5213")
            self.assertEqual(part.matched_by, "code")


class RateLimitTests(unittest.TestCase):
    def test_gap_is_at_least_one_second(self) -> None:
        state = {"now": 100.0}
        sleeps: list[float] = []

        def clock() -> float:
            return state["now"]

        def sleep(seconds: float) -> None:
            sleeps.append(seconds)
            state["now"] += seconds

        limiter = _RateLimiter(min_interval=1.0, clock=clock, sleep=sleep)
        limiter.acquire()  # t=100.0，第一次不等待
        state["now"] += 0.2
        limiter.acquire()  # 还差 0.8 秒
        limiter.acquire()  # 紧接着再来，等满 1 秒
        self.assertEqual(len(sleeps), 2)
        self.assertAlmostEqual(sleeps[0], 0.8)
        self.assertAlmostEqual(sleeps[1], 1.0)
        self.assertGreaterEqual(state["now"], 102.0)


class ClassifyTests(unittest.TestCase):
    def test_four_categories(self) -> None:
        self.assertEqual(classify("Resistors", "Chip Resistor"), "电阻")
        self.assertEqual(classify("Capacitors", "MLCC"), "电容")
        self.assertEqual(classify("Integrated Circuits (ICs)", "MCU"), "IC")
        self.assertEqual(classify("Connectors", "Header"), "其他")

    def test_attribute_fallback(self) -> None:
        self.assertEqual(classify("", "", [("Resistance", "10kΩ")]), "电阻")
        self.assertEqual(classify("", "", [("Capacitance", "100nF")]), "电容")
        self.assertEqual(classify("", "", [("Foo", "bar")]), "其他")

    def test_fixture_categories(self) -> None:
        expected = {
            "C25804": "电阻",
            "C1525": "电容",
            "C8734": "IC",
            "C5213": "IC",
        }
        with tempfile.TemporaryDirectory() as folder:
            for code, category in expected.items():
                lookup = make_lookup(folder, CountingTransport(fixture(code)))
                part = lookup.get(code)
                self.assertEqual(part.category, category, code)


class AttrNameTests(unittest.TestCase):
    def test_sample_translations(self) -> None:
        samples = {
            "Resistance": "阻值",
            "Capacitance": "容值",
            "Tolerance": "精度",
            "Voltage Rating": "耐压",
            "Power(Watts)": "功率",
            "Gain Bandwidth Product": "增益带宽积",
            "CPU Maximum Speed": "主频",
            "RAM Size": "RAM",
        }
        for english, chinese in samples.items():
            self.assertEqual(attr_zh(english), chinese, english)
            self.assertEqual(ATTR_ZH[english], chinese)

    def test_unmapped_keeps_english(self) -> None:
        self.assertEqual(attr_zh("Some New Attribute"), "Some New Attribute")
        # 大小写/空格/连字符差异也能命中已有翻译。
        self.assertEqual(attr_zh("voltage - supply"), "供电电压")


class ParsedPartTests(unittest.TestCase):
    def test_real_fixture_fields(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            lookup = make_lookup(folder, CountingTransport(fixture("C25804")))
            part = lookup.get("C25804")
            self.assertEqual(part.model, "0603WAF1002T5E")
            self.assertEqual(part.brand, "UNI-ROYAL(Uniroyal Elec)")
            self.assertEqual(part.package, "0603")
            self.assertGreater(part.stock, 0)
            self.assertTrue(part.url.endswith("C25804"))
            self.assertTrue(part.fetched_at.endswith("Z"))
            attrs = dict(part.attrs)
            self.assertEqual(attrs["阻值"], "10kΩ")
            self.assertEqual(attrs["精度"], "±1%")
            self.assertEqual(attrs["功率"], "100mW")
            self.assertEqual(attrs["最大电压"], "75V")

    def test_unmapped_attribute_survives(self) -> None:
        payload = {
            "data": {
                "componentPageInfo": {
                    "list": [
                        {
                            "componentCode": "C10000",
                            "componentTypeEn": "Resistors",
                            "attributes": [
                                {
                                    "attribute_name_en": "Mystery Spec",
                                    "attribute_value_name": "42",
                                }
                            ],
                        }
                    ]
                }
            }
        }
        with tempfile.TemporaryDirectory() as folder:
            lookup = make_lookup(folder, CountingTransport(payload))
            part = lookup.get("C10000")
            self.assertEqual(part.attrs, [("Mystery Spec", "42")])


class SearchTests(unittest.TestCase):
    def test_search_returns_multiple_with_prices(self) -> None:
        first = fixture("C25804")["data"]["componentPageInfo"]["list"][0]
        second = fixture("C8734")["data"]["componentPageInfo"]["list"][0]
        response = {
            "data": {"componentPageInfo": {"list": [first, second]}}
        }
        with tempfile.TemporaryDirectory() as folder:
            transport = CountingTransport(response)
            lookup = make_lookup(folder, transport)
            parts = lookup.search("10K 0603", limit=5)
            self.assertEqual([part.code for part in parts], ["C25804", "C8734"])
            self.assertEqual(len(transport.calls), 1)
            self.assertEqual(parts[0].unit_price(1), 0.0024)
            self.assertGreater(len(parts[0].price_tiers), 0)
            self.assertEqual(parts[0].min_qty, 1)
            self.assertEqual(parts[0].library, "base")
            self.assertEqual(parts[1].library, "expand")

    def test_search_is_cached(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            transport = CountingTransport(fixture("C25804"))
            lookup = make_lookup(folder, transport)
            lookup.search("10K 0603", limit=5)
            lookup.search("10K 0603", limit=5)
            self.assertEqual(len(transport.calls), 1)

    def test_search_retries_and_records_error(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            transport = CountingTransport(None)
            lookup = make_lookup(folder, transport)
            self.assertEqual(lookup.search("10K 0603"), [])
            self.assertEqual(len(transport.calls), 2)
            self.assertIn("请求失败", lookup.last_error)

    def test_unit_price_uses_quantity_tier(self) -> None:
        part = JlcPart(
            code="C1",
            price_tiers=[(1, 999, 0.002), (1000, -1, 0.0016)],
            initial_price=0.002,
        )
        self.assertEqual(part.unit_price(1), 0.002)
        self.assertEqual(part.unit_price(500), 0.002)
        self.assertEqual(part.unit_price(1000), 0.0016)
        self.assertEqual(part.unit_price(5000), 0.0016)


class CompareRowTests(unittest.TestCase):
    def _part(self, code: str) -> JlcPart:
        with tempfile.TemporaryDirectory() as folder:
            lookup = make_lookup(folder, CountingTransport(fixture(code)))
            return lookup.get(code)

    def test_resistor_three_rows(self) -> None:
        part = self._part("C25804")
        rows = compare_rows("电阻", {"value": "10kΩ", "tolerance": "1%"}, part)
        self.assertEqual([row[0] for row in rows], ["阻值", "精度", "封装"])
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0][1], "10kΩ")
        self.assertEqual(rows[1][2], "±1%")
        self.assertEqual(rows[2][2], "0603")

    def test_capacitor_four_rows(self) -> None:
        part = self._part("C1525")
        rows = compare_rows("电容", {"value": "100nF", "voltage": "16V"}, part)
        self.assertEqual(
            [row[0] for row in rows], ["容值", "精度", "耐压", "封装"]
        )
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[2][1], "16V")
        self.assertEqual(rows[2][2], "16V")

    def test_ic_lists_attributes(self) -> None:
        part = self._part("C8734")
        rows = compare_rows("IC", {"model": "STM32F103C8T6"}, part)
        self.assertGreaterEqual(len(rows), 3)
        self.assertEqual([row[0] for row in rows[:3]], ["型号", "品牌", "封装"])
        names = [row[0] for row in rows]
        self.assertIn("内核", names)
        self.assertIn("主频", names)
        self.assertEqual(len(rows), 15)  # 3 行基础 + 12 条属性，未超过 16

    def test_missing_values_use_dash(self) -> None:
        part = self._part("C25804")
        rows = compare_rows("电阻", {}, part)
        self.assertEqual(rows[0][1], "—")
        self.assertEqual(rows[1][1], "—")
        self.assertEqual(rows[2][1], "—")

    def test_cap_ic_rows_at_most_sixteen(self) -> None:
        part = self._part("C5213")
        rows = compare_rows("IC", {}, part)
        self.assertEqual(len(rows), 16)


class WarmTests(unittest.TestCase):
    def test_warm_dedupes_and_skips_cached(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            transport = CountingTransport(fixture("C25804"))
            lookup = make_lookup(folder, transport)
            done = lookup.warm(["C25804", "C25804", "C25804"])
            self.assertEqual(done.result(timeout=10), 1)
            self.assertEqual(len(transport.calls), 1)

            again = lookup.warm(["C25804"])
            self.assertEqual(again.result(timeout=10), 0)
            self.assertEqual(len(transport.calls), 1)


if __name__ == "__main__":
    unittest.main()
