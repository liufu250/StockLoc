"""立创商城人民币阶梯价：解析、落档、起订量、小计（买这么多一共多少钱）。"""

from __future__ import annotations

try:  # 无头 + 禁弹窗（tests/support.py）
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import json
import tempfile
import unittest
from pathlib import Path

from stockloc.buylist import BuyItem
from stockloc.lcsc_cny import (
    LcscQuote,
    normalize_code,
    parse_item_detail,
    parse_ladder_lines,
    parse_ladder_rows,
    quote_total,
    required_qty,
    taobao_total,
    tier_price,
)

FIXTURES = Path(__file__).parent / "fixtures" / "lcsc"


def fixture(pid: str) -> dict:
    return json.loads((FIXTURES / f"{pid}.json").read_text(encoding="utf-8"))


class LadderParseTest(unittest.TestCase):
    def test_real_item_rows(self) -> None:
        """真实商品页的逐行 span（抓下来存在 fixtures/lcsc）。"""
        rows = [
            {"start": "100", "parts": ["100+", "￥0.0133"]},
            {"start": "1000", "parts": ["1000+", "￥0.0109"]},
            {"start": "5000", "parts": ["5000+", "￥0.0097", "￥48.5"]},
            {"start": "10000", "parts": ["10000+", "￥0.00648", "￥0.009", "￥45"]},
        ]
        tiers = parse_ladder_rows(rows)
        self.assertEqual(
            tiers,
            [(100, 0.0133), (1000, 0.0109), (5000, 0.0097), (10000, 0.00648)],
        )

    def test_original_price_is_ignored(self) -> None:
        """同一行里「折扣价 / 原价 / 折合整盘」并排：只认第一个价格。"""
        rows = [{"start": "50000", "parts": ["50000+", "￥0.00612", "￥0.0085", "￥42.5"]}]
        self.assertEqual(parse_ladder_rows(rows), [(50000, 0.00612)])

    def test_bad_rows_are_skipped(self) -> None:
        rows = [
            {"start": "0603", "parts": ["0603"]},
            {"start": "0", "parts": ["0+", "￥1"]},
            {"start": None, "parts": ["￥1"]},
            {"start": "100"},
            {"start": "100+", "parts": ["100+", "￥0.01"]},
        ]
        self.assertEqual(parse_ladder_rows(rows), [(100, 0.01)])

    def test_duplicate_tier_keeps_first(self) -> None:
        rows = [
            {"start": "100", "parts": ["100+", "￥0.0133"]},
            {"start": "100", "parts": ["100+", "￥0.0200"]},
        ]
        self.assertEqual(parse_ladder_rows(rows), [(100, 0.0133)])

    def test_ladder_lines_need_separators(self) -> None:
        """分行的文字能读；粘连的（textContent 拼起来）读不出来——宁可不给价。"""
        self.assertEqual(
            parse_ladder_lines("最新价格\n100+\t￥0.0133\n1000+\t￥0.0109\n"),
            [(100, 0.0133), (1000, 0.0109)],
        )
        self.assertEqual(parse_ladder_lines("100+￥0.01331000+￥0.0109"), [])

    def test_fixture_ladders(self) -> None:
        for pid, first in (("26547", 0.0133), ("9243", 8.93), ("5634", 2.1136)):
            data = fixture(pid)
            tiers = parse_ladder_rows(data["rows"])
            self.assertTrue(tiers, pid)
            self.assertEqual(tiers[0][1], first, pid)
            self.assertEqual(tiers[0][0], int(data["moq"]), pid)
            self.assertTrue(data["stock"] or data["moq"])


class DetailParseTest(unittest.TestCase):
    def test_moq_reel_stock(self) -> None:
        text = (
            "购买数量 | (5000个/圆盘，最小起订量 100 个) | 个 | 起订量：100 个\n"
            "现货：2,751,100"
        )
        self.assertEqual(
            parse_item_detail(text), {"moq": 100, "reel": 5000, "stock": 2751100}
        )

    def test_missing_fields_are_zero(self) -> None:
        self.assertEqual(
            parse_item_detail(""), {"moq": 0, "reel": 0, "stock": 0}
        )

    def test_normalize_code(self) -> None:
        self.assertEqual(normalize_code("c25804"), "C25804")
        self.assertEqual(normalize_code("立创 C25804"), "C25804")
        self.assertEqual(normalize_code("https://x.test/?q=C25804"), "C25804")
        self.assertEqual(normalize_code("ABC123"), "")
        self.assertEqual(normalize_code(""), "")


class MoneyTest(unittest.TestCase):
    TIERS = [(100, 0.0133), (1000, 0.0109), (10000, 0.00648)]

    def test_tier_price_lands_on_quantity(self) -> None:
        self.assertAlmostEqual(tier_price(self.TIERS, 100), 0.0133)
        self.assertAlmostEqual(tier_price(self.TIERS, 999), 0.0133)
        self.assertAlmostEqual(tier_price(self.TIERS, 1000), 0.0109)
        self.assertAlmostEqual(tier_price(self.TIERS, 12000), 0.00648)
        self.assertAlmostEqual(tier_price(self.TIERS, 1), 0.0133)  # 不够起订量用第一档
        self.assertIsNone(tier_price([], 10))

    def test_required_qty_respects_moq(self) -> None:
        self.assertEqual(required_qty(15, 100), 100)
        self.assertEqual(required_qty(1500, 100), 1500)
        self.assertEqual(required_qty(2.4, 1), 3)
        self.assertEqual(required_qty(None, 100), 100)
        self.assertEqual(required_qty(None, 0), None)

    def test_quote_total_is_what_you_actually_pay(self) -> None:
        """缺口 15 个、100 起订：买 100 个 × 0.0133 = 1.33 元，而不是 15 × 0.0133。"""
        buy, unit, total = quote_total(self.TIERS, 15, 100)
        self.assertEqual(buy, 100)
        self.assertAlmostEqual(unit, 0.0133)
        self.assertAlmostEqual(total, 1.33)

        buy, unit, total = quote_total(self.TIERS, 12000, 100)
        self.assertEqual(buy, 12000)
        self.assertAlmostEqual(unit, 0.00648)
        self.assertAlmostEqual(total, 77.76)

    def test_quote_total_without_price(self) -> None:
        self.assertEqual(quote_total([], 15, 0), (15, None, None))
        self.assertEqual(quote_total([], None, 0), (None, None, None))

    def test_taobao_total_rounds_up_packs(self) -> None:
        """淘宝 100 只/包 卖 1.2 元：缺口 250 个 → 买 3 包 300 个 = 3.6 元。"""
        self.assertEqual(taobao_total(250, 1.2, 100), (300, 3.6))
        self.assertEqual(taobao_total(250, 1.2, 1), (250, 300.0))
        self.assertEqual(taobao_total(250, None, 1), (None, None))
        self.assertEqual(taobao_total(None, 1.2, 100), (None, None))


class QuoteTest(unittest.TestCase):
    def test_roundtrip(self) -> None:
        quote = LcscQuote(
            code="C25804",
            tiers=[(100, 0.0133), (1000, 0.0109)],
            moq=100,
            reel=5000,
            stock=2700000,
            url="https://item.szlcsc.com/26547.html",
            fetched_at="2026-11-13 10:00",
        )
        back = LcscQuote.from_dict(quote.to_dict())
        self.assertEqual(back.code, "C25804")
        self.assertEqual(back.tiers, [(100, 0.0133), (1000, 0.0109)])
        self.assertEqual(back.moq, 100)
        self.assertEqual(back.stock, 2700000)
        self.assertTrue(back.ok)

    def test_error_quote_is_not_ok(self) -> None:
        quote = LcscQuote(code="C1", error="没登录")
        self.assertFalse(quote.ok)
        self.assertIsNone(quote.first_price)

    def test_ladder_text(self) -> None:
        quote = LcscQuote(code="C1", tiers=[(100, 0.0133), (1000, 0.0109)])
        self.assertEqual(quote.ladder_text, "100+￥0.0133 / 1000+￥0.0109")

    def test_total_uses_moq(self) -> None:
        quote = LcscQuote(code="C1", tiers=[(100, 0.0133)], moq=100)
        self.assertEqual(quote.total(15), (100, 0.0133, 1.33))


class BuyItemMoneyTest(unittest.TestCase):
    def test_lcsc_buy_and_amount(self) -> None:
        item = BuyItem(
            pn="10K-0603", base="10K", qty=15,
            lcsc_tiers=[(100, 0.0133), (1000, 0.0109)], lcsc_moq=100,
        )
        self.assertEqual(item.lcsc_buy, (100, 0.0133, 1.33))
        self.assertAlmostEqual(item.amount, 1.33)
        self.assertEqual(item.best_price_source, "立创")

    def test_cheaper_side_wins(self) -> None:
        item = BuyItem(
            pn="100nF-0402", base="100nF", qty=250,
            lcsc_tiers=[(100, 0.0175), (1000, 0.0129)], lcsc_moq=100,
            taobao_price=1.2, taobao_pack=100,
        )
        self.assertEqual(item.lcsc_buy, (250, 0.0175, 4.375))
        self.assertEqual(item.taobao_buy, (300, 3.6))
        self.assertAlmostEqual(item.amount, 3.6)
        self.assertEqual(item.best_price_source, "淘宝")

    def test_moq_can_make_lcsc_expensive(self) -> None:
        """起订量 100 的 100nF：小批量的淘宝整包反而更便宜。"""
        item = BuyItem(
            pn="100nF", base="100nF", qty=3,
            lcsc_tiers=[(100, 0.0175)], lcsc_moq=100,
            taobao_price=1.2, taobao_pack=100,
        )
        self.assertAlmostEqual(item.lcsc_buy[2], 1.75)
        self.assertAlmostEqual(item.taobao_buy[1], 1.2)
        self.assertEqual(item.best_price_source, "淘宝")


class FetcherCacheTest(unittest.TestCase):
    """采集器的缓存：3 天内不重扫；坏文件当空。"""

    def test_cache_roundtrip(self) -> None:
        from stockloc.ui import lcsc_fetch

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / lcsc_fetch.CACHE_NAME
            fetcher = lcsc_fetch.LcscFetcher(cache_path=path, use_cache=True)
            quote = LcscQuote(
                code="C25804", tiers=[(100, 0.0133)], moq=100,
                fetched_at=lcsc_fetch.LcscFetcher._now(),
            )
            fetcher._store_cache(quote)
            again = lcsc_fetch.LcscFetcher(cache_path=path, use_cache=True)
            cached = again.cached("C25804")
            self.assertIsNotNone(cached)
            self.assertEqual(cached.tiers, [(100, 0.0133)])
            self.assertFalse(again.is_running)

    def test_broken_cache_is_empty(self) -> None:
        from stockloc.ui import lcsc_fetch

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / lcsc_fetch.CACHE_NAME
            path.write_text("{broken", encoding="utf-8")
            fetcher = lcsc_fetch.LcscFetcher(cache_path=path)
            self.assertIsNone(fetcher.cached("C25804"))


if __name__ == "__main__":
    unittest.main()
