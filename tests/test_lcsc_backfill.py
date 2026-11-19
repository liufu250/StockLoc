try:  # 无头 + 禁弹窗（tests/support.py）：discover 与 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import json
import tempfile
import unittest
from pathlib import Path

from stockloc.jlc import JlcLookup, JlcPart
from stockloc.lcsc_backfill import (
    BackfillItem,
    BackfillSession,
    Candidate,
    find_candidates,
    high_confidence_choices,
    normalize_code,
    pending_items,
)
from stockloc.store import Store

FIXTURES = Path(__file__).parent / "fixtures" / "jlc"


def fixture(code: str) -> dict:
    return json.loads((FIXTURES / f"{code}.json").read_text(encoding="utf-8"))


class FastLimiter:
    def __init__(self) -> None:
        self.calls = 0

    def acquire(self) -> None:
        self.calls += 1


class CountingTransport:
    def __init__(self, response: dict | None = None) -> None:
        self.response = response
        self.calls: list[str] = []

    def __call__(self, keyword: str, timeout: float) -> dict:
        self.calls.append(keyword)
        if self.response is None:
            raise OSError("断网")
        return self.response


class StoreCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "t.db")

    def tearDown(self) -> None:
        self.store.conn.close()
        self.tmp.cleanup()


class SetPartLcscTests(StoreCase):
    def test_only_lcsc_changes(self) -> None:
        self.store.upsert_part(
            "R1",
            name="电阻",
            spec="0603",
            unit="个",
            voltage="50V",
            note="常用",
            dielectric="",
            tolerance="1%",
            link="https://example.com/R1",
        )
        before = self.store.part("R1")
        self.store.set_part_lcsc("R1", "C25804")
        after = self.store.part("R1")

        self.assertEqual(after["lcsc"], "C25804")
        for field in ("pn", "name", "spec", "unit", "voltage", "note",
                      "dielectric", "tolerance", "link"):
            self.assertEqual(after[field], before[field], field)

    def test_pending_items_only_empty_lcsc(self) -> None:
        self.store.upsert_part(
            "R1",
            name="电阻",
            spec="0603",
            voltage="50V",
            tolerance="1%",
        )
        self.store.upsert_part("R2", name="电容", spec="0402")
        self.store.set_part_lcsc("R2", "C1525")
        items = pending_items(self.store)
        self.assertEqual([item.pn for item in items], ["R1"])
        self.assertEqual(items[0].voltage, "50V")
        self.assertEqual(items[0].tolerance, "1%")


class SessionTests(StoreCase):
    def test_apply_then_undo_restores_old_values(self) -> None:
        self.store.upsert_part("R1", name="电阻", spec="0603", unit="个")
        self.store.upsert_part("R2", name="电容", spec="0402", unit="个")
        session = BackfillSession(self.store)

        applied = session.apply({"R1": "C25804", "R2": "C1525"})
        self.assertEqual([change.pn for change in applied], ["R1", "R2"])
        self.assertEqual(self.store.part("R1")["lcsc"], "C25804")
        self.assertEqual(self.store.part("R2")["lcsc"], "C1525")
        self.assertEqual(self.store.part("R1")["unit"], "个")

        self.assertEqual(session.undo(), 2)
        self.assertEqual(self.store.part("R1")["lcsc"], "")
        self.assertEqual(self.store.part("R2")["lcsc"], "")
        self.assertEqual(session.changes, [])
        self.assertEqual(self.store.part("R1")["unit"], "个")

    def test_invalid_code_rejected_before_any_write(self) -> None:
        self.store.upsert_part("R1", name="电阻", spec="0603")
        session = BackfillSession(self.store)

        for bad in ("12345", "C", "C12X", " C123 45 "):
            with self.assertRaises(ValueError):
                normalize_code(bad)
        with self.assertRaises(ValueError):
            session.apply({"R1": "12345"})
        self.assertEqual(self.store.part("R1")["lcsc"], "")
        self.assertEqual(session.changes, [])

    def test_normalize_code_uppercases(self) -> None:
        self.assertEqual(normalize_code(" c25804 "), "C25804")


class HighConfidenceTests(unittest.TestCase):
    def test_low_confidence_and_error_rows_are_excluded(self) -> None:
        low = BackfillItem(
            "R1",
            candidates=[Candidate("C1", confidence=0.89, price=0.01)],
            status="ok",
        )
        high = BackfillItem(
            "R2",
            candidates=[Candidate("C2", confidence=0.90, price=0.01)],
            status="ok",
        )
        failed = BackfillItem(
            "R3",
            candidates=[Candidate("C3", confidence=1.0, price=0.01)],
            status="error",
            error="请求失败",
        )
        self.assertEqual(
            high_confidence_choices([low, high, failed]), {"R2": "C2"}
        )


class FindCandidateTests(unittest.TestCase):
    def test_failure_retries_once_and_records_error(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            transport = CountingTransport(None)
            limiter = FastLimiter()
            lookup = JlcLookup(
                Path(folder) / "jlc_cache.json",
                transport=transport,
                limiter=limiter,
                retry_delay=0,
            )
            item = BackfillItem("STM32F103C8T6")
            find_candidates(item, lookup)

            self.assertEqual(item.status, "error")
            self.assertIn("请求失败", item.error)
            self.assertEqual(len(transport.calls), 2)  # 首次 + 重试 1 次
            self.assertEqual(limiter.calls, 2)  # 每次请求都过限速器

    def test_exact_model_scores_high_and_uses_limiter(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            transport = CountingTransport(fixture("C8734"))
            limiter = FastLimiter()
            lookup = JlcLookup(
                Path(folder) / "jlc_cache.json",
                transport=transport,
                limiter=limiter,
                retry_delay=0,
            )
            item = BackfillItem("STM32F103C8T6", spec="LQFP-48(7x7)")
            find_candidates(item, lookup)

            self.assertEqual(item.status, "ok")
            self.assertEqual(item.candidates[0].code, "C8734")
            self.assertEqual(item.candidates[0].model, "STM32F103C8T6")
            self.assertGreaterEqual(item.candidates[0].confidence, 0.9)
            self.assertTrue(item.high_confidence)
            self.assertGreaterEqual(limiter.calls, 1)

    def test_value_and_package_match_is_auto_selected(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            transport = CountingTransport(fixture("C25804"))
            lookup = JlcLookup(
                Path(folder) / "jlc_cache.json",
                transport=transport,
                limiter=FastLimiter(),
                retry_delay=0,
            )
            item = BackfillItem("10K", spec="0603")
            find_candidates(item, lookup)

            self.assertEqual(item.status, "ok")
            self.assertTrue(item.candidates[0].compatible)
            self.assertTrue(item.high_confidence)
            self.assertEqual(
                high_confidence_choices([item]), {"10K": "C25804"}
            )

    def test_package_mismatch_is_not_auto_selected(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            transport = CountingTransport(fixture("C25804"))
            lookup = JlcLookup(
                Path(folder) / "jlc_cache.json",
                transport=transport,
                limiter=FastLimiter(),
                retry_delay=0,
            )
            item = BackfillItem("10K", spec="0805")
            find_candidates(item, lookup)

            self.assertEqual(item.status, "ok")
            self.assertFalse(item.candidates[0].compatible)
            self.assertFalse(item.high_confidence)
            self.assertEqual(high_confidence_choices([item]), {})

    def test_cheapest_compatible_candidate_is_first(self) -> None:
        class FakeLookup:
            last_error = ""

            def __init__(self, parts):
                self.parts = list(parts)
                self.calls = []

            def search(self, query, limit=30, refresh=False):
                self.calls.append(query)
                return list(self.parts)

        def part(code, model, tolerance, price):
            return JlcPart(
                code=code,
                model=model,
                package="0603",
                attrs=[("阻值", "10kΩ"), ("精度", tolerance)],
                stock=100000,
                price_tiers=[(1, -1, price)],
                initial_price=price,
                min_qty=1,
                library="base",
            )

        lookup = FakeLookup(
            [
                part("C15401", "0603WAJ0103T5E", "±5%", 0.0015),
                part("C25804", "0603WAF1002T5E", "±1%", 0.002),
            ]
        )
        item = BackfillItem("10K", spec="0603", tolerance="1%")
        find_candidates(item, lookup)

        self.assertEqual(item.status, "ok")
        self.assertEqual(item.candidates[0].code, "C25804")
        self.assertTrue(item.candidates[0].compatible)
        self.assertEqual(item.candidates[0].price, 0.002)
        self.assertTrue(item.high_confidence)
        self.assertEqual(
            high_confidence_choices([item]), {"10K": "C25804"}
        )
        self.assertEqual(lookup.calls, ["10K 0603"])

    def test_incompatible_models_sorted_by_similarity(self) -> None:
        class FakeLookup:
            last_error = ""

            def __init__(self, parts):
                self.parts = list(parts)

            def search(self, query, limit=30, refresh=False):
                return list(self.parts)

        def part(code, model):
            return JlcPart(
                code=code,
                model=model,
                package="LQFP-48(7x7)",
                attrs=[],
                stock=1000,
                price_tiers=[(1, -1, 0.01)],
                initial_price=0.01,
                min_qty=1,
                library="expand",
            )

        lookup = FakeLookup(
            [
                part("C1", "APM32F103C8T6"),
                part("C2", "STM32F103C8T6-YJLTY"),
            ]
        )
        item = BackfillItem("STM32F103C8T6", spec="LQFP-48(7x7)")
        find_candidates(item, lookup)

        self.assertFalse(item.has_compatible)
        self.assertEqual(
            [candidate.code for candidate in item.candidates],
            ["C2", "C1"],
        )

    def test_no_valid_part_marked_not_found(self) -> None:
        empty = {"data": {"componentPageInfo": {"list": []}}}
        with tempfile.TemporaryDirectory() as folder:
            lookup = JlcLookup(
                Path(folder) / "jlc_cache.json",
                transport=CountingTransport(empty),
                limiter=FastLimiter(),
                retry_delay=0,
            )
            item = BackfillItem("不存在的型号")
            find_candidates(item, lookup)
            self.assertEqual(item.status, "not_found")
            self.assertEqual(item.candidates, [])


if __name__ == "__main__":
    unittest.main()
