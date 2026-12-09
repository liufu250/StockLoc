try:  # 无头 + 禁弹窗（tests/support.py）
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import tempfile
import unittest
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from stockloc.buy_cheapest import (
    CheapestOption,
    apply_option,
    compare_text,
    item_qty,
    merge_plans,
    order_options,
    plan_for_item,
    plan_from_cards,
    plan_text,
    spec_for_item,
)
from stockloc.buylist import BuyItem, BuyListStore
from stockloc.jlc import JlcPart
from stockloc.lcsc_cny import LcscQuote
from stockloc.store import Store
from stockloc.ui.buy_page import COL_LCSC, BuyPage, _CandidateDialog

_app = QApplication.instance() or QApplication([])


def make_part(
    code="C1",
    model="",
    package="0603",
    attrs=(),
    price=0.01,
    stock=100000,
    min_qty=1,
    library="base",
):
    """一颗选料接口返回的料（``price`` 是参考价，不是商城价）。"""
    return JlcPart(
        code=code,
        model=model,
        package=package,
        attrs=list(attrs),
        stock=stock,
        price_tiers=[(1, -1, price)],
        initial_price=price,
        min_qty=min_qty,
        library=library,
        cny_price=price,
    )


def resistor(code, price, tolerance="±1%", package="0603", stock=100000, min_qty=1):
    return make_part(
        code,
        "0603WAF1002T5E",
        package,
        [("阻值", "10kΩ"), ("精度", tolerance)],
        price=price,
        stock=stock,
        min_qty=min_qty,
    )


def make_item(**kwargs) -> BuyItem:
    base = dict(
        pn="10K-0603",
        base="10K",
        name="贴片电阻",
        package="0603",
        tolerance="1%",
        need=100,
        stock=0,
        gap=100,
        qty=100,
    )
    base.update(kwargs)
    return BuyItem(**base)


def quote(code, tiers, moq=0, stock=100000, fetched_at="2026-11-20 10:00"):
    return LcscQuote(
        code=code,
        tiers=list(tiers),
        moq=moq,
        stock=stock,
        fetched_at=fetched_at,
    )


def card(code, tiers, pid="1", tolerance="±1%", value="10kΩ", package="0603"):
    """一张立创搜索结果卡片（带商城阶梯价和参数文字）。"""
    text = (
        f"{code}型号品牌TEST封装{package}类目贴片电阻编号{code}"
        f"阻值{value}精度{tolerance}功率100mW"
    )
    return {
        "pid": pid,
        "code": code,
        "tiers": [[int(start), float(price)] for start, price in tiers],
        "text": text,
    }


class FakeLookup:
    """按关键词返回同一批候选；记下查了哪些词。"""

    last_error = ""

    def __init__(self, parts=()):
        self.parts = list(parts)
        self.calls: list[str] = []

    def search(self, query, limit=30, refresh=False):
        self.calls.append(query)
        return list(self.parts)


class CardPlanTests(unittest.TestCase):
    """搜索页卡片直接带商城价：一页结果就是最终结论。"""

    def test_cheapest_card_wins_by_real_total(self) -> None:
        plan = plan_from_cards(
            make_item(qty=100),
            [
                card("C10001", [(100, 0.02), (1000, 0.01)]),
                card("C20002", [(100, 0.008), (1000, 0.006)]),
            ],
        )
        self.assertEqual(plan.best.code, "C20002")
        self.assertAlmostEqual(plan.best.total, 0.8)
        self.assertEqual(plan.best.moq, 100)
        self.assertTrue(plan.best.priced)
        self.assertEqual(plan.best.buy_qty, 100)
        # 卡片没写库存（按「不知道」），不该每行挂一句「库存不足」
        self.assertFalse(plan.best.stock_short)
        self.assertNotIn("库存不足", plan.best.why)

    def test_big_quantity_falls_into_a_cheaper_tier(self) -> None:
        """买 5000 个时落档变便宜，排名会跟着变——不是简单按首档价排。"""
        plan = plan_from_cards(
            make_item(qty=5000, gap=5000, need=5000),
            [
                card("C10001", [(100, 0.005), (5000, 0.0048)]),
                card("C20002", [(100, 0.006), (5000, 0.0045)]),
            ],
        )
        self.assertEqual(plan.best.code, "C20002")
        self.assertAlmostEqual(plan.best.total, 22.5)

    def test_incompatible_cards_never_win(self) -> None:
        plan = plan_from_cards(
            make_item(),
            [
                card("C10001", [(100, 0.0001)], tolerance="±5%"),
                card("C20002", [(100, 0.008)], tolerance="±1%"),
            ],
        )
        self.assertEqual(plan.best.code, "C20002")
        self.assertIn("精度不足", plan.options[-1].why)

    def test_cards_without_prices_are_kept_but_unpriced(self) -> None:
        plan = plan_from_cards(
            make_item(), [card("C10001", []), card("C20002", [(100, 0.01)])]
        )
        self.assertEqual(plan.best.code, "C20002")
        self.assertEqual([o.code for o in plan.options if not o.priced], ["C10001"])

    def test_empty_cards_report_a_reason(self) -> None:
        plan = plan_from_cards(make_item(), [])
        self.assertEqual(plan.options, [])
        self.assertIn("没有可用", plan.error)

    def test_merge_keeps_the_priced_one(self) -> None:
        """搜索页和选料接口各给一份：同编号留有商城价的那条。"""
        base = plan_from_cards(make_item(), [card("C10001", [(100, 0.01)])])
        extra = plan_for_item(make_item(), FakeLookup([resistor("C10001", 0.02)]))
        merged = merge_plans(base, extra)
        self.assertEqual([o.code for o in merged.options], ["C10001"])
        self.assertTrue(merged.options[0].priced)


class ItemQtyTests(unittest.TestCase):
    def test_prefers_purchase_qty(self):
        self.assertEqual(item_qty(make_item(qty=8, gap=99)), 8)

    def test_falls_back_to_gap_and_rounds_up(self):
        self.assertEqual(item_qty(make_item(qty=None, gap=15.2)), 16)

    def test_last_resort_is_one(self):
        self.assertEqual(item_qty(make_item(qty=None, gap=None)), 1)


class SpecTests(unittest.TestCase):
    def test_resistor_spec_from_item(self):
        spec = spec_for_item(make_item())
        self.assertEqual(spec.package, "0603")
        self.assertEqual(spec.tolerance, 1)
        self.assertEqual(spec.qty, 100)

    def test_note_is_ignored(self):
        """备注是自由文本：「50V」写在备注里不该把匹配条件改严。"""
        spec = spec_for_item(make_item(note="备件 50V 1% 别买错"))
        self.assertIsNone(spec.voltage)


class PlanTests(unittest.TestCase):
    def test_picks_cheapest_compatible_by_reference_price(self):
        lookup = FakeLookup(
            [
                resistor("C100", 0.004),  # 参考价贵
                resistor("C200", 0.001),  # 参考价便宜 → 先选中
                resistor("C300", 0.0005, package="0805"),  # 封装不符，不能要
            ]
        )
        plan = plan_for_item(make_item(), lookup)
        self.assertEqual(plan.best.code, "C200")
        self.assertEqual(plan.error, "")
        # 兼容的在前，不兼容的只留几条给人看
        self.assertEqual([o.code for o in plan.compatible], ["C200", "C100"])
        self.assertEqual(plan.options[-1].code, "C300")
        self.assertFalse(plan.options[-1].compatible)

    def test_cheaper_but_worse_part_is_not_used(self):
        """「最便宜的功能」——性能先过关，再谈价：±5% 顶不了 ±1% 的行。"""
        lookup = FakeLookup(
            [
                resistor("C1", 0.0002, tolerance="±5%"),  # 便宜但精度不够
                resistor("C2", 0.002, tolerance="±1%"),
            ]
        )
        plan = plan_for_item(make_item(), lookup)
        self.assertEqual(plan.best.code, "C2")
        self.assertIn("精度不足", plan.options[-1].why)

    def test_all_keywords_are_queried(self):
        """只查一个关键词容易漏掉更便宜的那颗，两个都要查。"""
        lookup = FakeLookup([resistor("C1", 0.002)])
        plan = plan_for_item(make_item(), lookup)
        self.assertEqual(plan.queries, ["10K 0603", "10K 0603 1%"])
        self.assertEqual(lookup.calls, plan.queries)

    def test_no_compatible_reports_reason(self):
        lookup = FakeLookup([resistor("C1", 0.001, package="0805")])
        plan = plan_for_item(make_item(), lookup)
        self.assertIsNone(plan.best)
        self.assertIn("没有符合性能", plan.error)
        self.assertTrue(plan.options)

    def test_passive_without_package_is_reported(self):
        plan = plan_for_item(make_item(package=""), FakeLookup())
        self.assertIsNone(plan.best)
        self.assertIn("缺少封装", plan.error)

    def test_shortlist_is_cheapest_few(self):
        lookup = FakeLookup(
            [
                resistor("C1", 0.004),
                resistor("C2", 0.001),
                resistor("C3", 0.003),
                resistor("C4", 0.002),
            ]
        )
        plan = plan_for_item(make_item(), lookup, shortlist=2)
        self.assertEqual(plan.shortlist, ["C2", "C4"])

    def test_short_stock_is_soft(self):
        """接口报库存 0 不算「性能不符」，只排到后面（商城现货才算数）。"""
        lookup = FakeLookup(
            [
                resistor("C1", 0.0005, stock=0),
                resistor("C2", 0.002, stock=100000),
            ]
        )
        plan = plan_for_item(make_item(), lookup)
        self.assertEqual([o.code for o in plan.compatible], ["C2", "C1"])
        self.assertTrue(plan.compatible[1].stock_short)
        self.assertEqual(plan.best.code, "C2")

    def test_short_stock_does_not_rescue_a_wrong_part(self):
        """库存不够是软条件，但「性能不符 + 库存不够」仍然是不能买。"""
        lookup = FakeLookup([resistor("C1", 0.0001, tolerance="±5%", stock=0)])
        plan = plan_for_item(make_item(), lookup)
        self.assertIsNone(plan.best)
        self.assertFalse(plan.options[0].compatible)
        self.assertTrue(plan.options[0].stock_short)
        self.assertIn("精度不足", plan.options[0].why)

    def test_lookup_failure_is_reported(self):
        class FailingLookup:
            last_error = "请求失败：断网"

            def search(self, query, limit=30, refresh=False):
                return []

        plan = plan_for_item(make_item(), FailingLookup())
        self.assertIsNone(plan.best)
        self.assertIn("请求失败", plan.error)


class QuoteTests(unittest.TestCase):
    def test_mall_price_beats_reference_price(self):
        """参考价便宜的那颗，商城价可能反而贵——以商城小计为准。"""
        lookup = FakeLookup(
            [
                resistor("C100", 0.002),  # 参考价便宜，商城 100 个要 2.00
                resistor("C200", 0.005),  # 参考价贵，商城 100 个只要 0.80
            ]
        )
        plan = plan_for_item(make_item(), lookup)
        self.assertEqual(plan.best.code, "C100")
        priced = plan.with_quotes(
            {
                "C100": quote("C100", [(100, 0.02)], moq=100),
                "C200": quote("C200", [(1, 0.008)]),
            }
        )
        self.assertEqual(priced.best.code, "C200")
        self.assertAlmostEqual(priced.best.total, 0.8)
        self.assertAlmostEqual(priced.best.unit, 0.008)
        self.assertEqual(priced.best.buy_qty, 100)

    def test_moq_raises_the_quantity_and_the_total(self):
        """起订量 1000 的便宜料，买 100 个的行真花的钱是 1000×单价。"""
        lookup = FakeLookup(
            [
                resistor("C1", 0.0001, min_qty=1000),
                resistor("C2", 0.0005),
            ]
        )
        plan = plan_for_item(make_item(), lookup).with_quotes(
            {
                "C1": quote("C1", [(1000, 0.0009)], moq=1000),
                "C2": quote("C2", [(1, 0.0015)]),
            }
        )
        self.assertEqual(plan.best.code, "C2")
        moq_option = next(o for o in plan.options if o.code == "C1")
        self.assertEqual(moq_option.buy_qty, 1000)
        self.assertAlmostEqual(moq_option.total, 0.9)

    def test_unpriced_candidate_never_wins_over_a_priced_one(self):
        lookup = FakeLookup(
            [
                resistor("C1", 0.0001),  # 参考价最便宜，但商城价没读回来
                resistor("C2", 0.005),
            ]
        )
        plan = plan_for_item(make_item(), lookup).with_quotes(
            {"C2": quote("C2", [(1, 0.008)])}
        )
        self.assertEqual(plan.best.code, "C2")
        self.assertIsNone(
            next(o for o in plan.options if o.code == "C1").total
        )

    def test_bad_quote_is_ignored(self):
        lookup = FakeLookup([resistor("C1", 0.002)])
        plan = plan_for_item(make_item(), lookup).with_quotes(
            {"C1": LcscQuote(code="C1", tiers=[], error="页面没渲染完")}
        )
        self.assertIsNone(plan.best.total)
        self.assertFalse(plan.best.priced)

    def test_compare_text_lists_money(self):
        lookup = FakeLookup(
            [resistor("C1", 0.002), resistor("C2", 0.003)]
        )
        plan = plan_for_item(make_item(), lookup).with_quotes(
            {
                "C1": quote("C1", [(1, 0.002)]),
                "C2": quote("C2", [(1, 0.003)]),
            }
        )
        text = compare_text(plan)
        self.assertIn("C1", text)
        self.assertIn("C2", text)
        self.assertIn("对比", text)


class ApplyTests(unittest.TestCase):
    def _option(self, **kwargs) -> CheapestOption:
        base = dict(
            code="C25804",
            model="0603WAF1002T5E",
            package="0603",
            stock=5200,
            compatible=True,
        )
        base.update(kwargs)
        return CheapestOption(**base)

    def test_writes_code_and_mall_price(self):
        item = make_item()
        option = self._option(
            tiers=[(100, 0.0133), (1000, 0.0109)],
            moq=100,
            buy_qty=100,
            unit=0.0133,
            total=1.33,
            fetched_at="2026-11-20 10:00",
        )
        self.assertTrue(apply_option(item, option, "2026-11-20 11:00"))
        self.assertEqual(item.lcsc, "C25804")
        self.assertEqual(item.lcsc_model, "0603WAF1002T5E")
        self.assertEqual(item.lcsc_stock, 5200)
        self.assertEqual(item.lcsc_tiers, [(100, 0.0133), (1000, 0.0109)])
        self.assertEqual(item.lcsc_moq, 100)
        self.assertAlmostEqual(item.lcsc_price, 0.0133)
        self.assertEqual(item.lcsc_at, "2026-11-20 10:00")
        self.assertEqual(item.updated_at, "2026-11-20 11:00")

    def test_changing_code_drops_the_old_price(self):
        item = make_item(
            lcsc="C99999",
            lcsc_tiers=[(100, 0.05)],
            lcsc_moq=100,
            lcsc_price=0.05,
            lcsc_at="2026-11-01 09:00",
        )
        self.assertTrue(apply_option(item, self._option(), "2026-11-20 11:00"))
        self.assertEqual(item.lcsc, "C25804")
        self.assertEqual(item.lcsc_tiers, [])
        self.assertEqual(item.lcsc_moq, 0)
        self.assertIsNone(item.lcsc_price)
        self.assertEqual(item.lcsc_at, "")

    def test_same_code_keeps_existing_price(self):
        item = make_item(
            lcsc="C25804",
            lcsc_tiers=[(100, 0.0133)],
            lcsc_moq=100,
            lcsc_price=0.0133,
            lcsc_at="2026-11-01 09:00",
        )
        apply_option(item, self._option(), "2026-11-20 11:00")
        self.assertEqual(item.lcsc_tiers, [(100, 0.0133)])
        self.assertEqual(item.lcsc_at, "2026-11-01 09:00")

    def test_incompatible_is_refused(self):
        item = make_item(lcsc="C1")
        self.assertFalse(apply_option(item, self._option(compatible=False)))
        self.assertEqual(item.lcsc, "C1")

    def test_empty_code_is_refused(self):
        item = make_item()
        self.assertFalse(apply_option(item, self._option(code="")))
        self.assertEqual(item.lcsc, "")


class TextTests(unittest.TestCase):
    def test_plan_text_with_money(self):
        lookup = FakeLookup([resistor("C25804", 0.002)])
        plan = plan_for_item(make_item(), lookup).with_quotes(
            {"C25804": quote("C25804", [(100, 0.0133)], moq=100)}
        )
        text = plan_text(plan)
        self.assertIn("10K-0603", text)
        self.assertIn("C25804", text)
        self.assertIn("1.33", text)

    def test_plan_text_without_price_says_so(self):
        plan = plan_for_item(make_item(), FakeLookup([resistor("C25804", 0.002)]))
        self.assertIn("还没读商城价", plan_text(plan))

    def test_plan_text_without_candidate_shows_reason(self):
        plan = plan_for_item(make_item(package=""), FakeLookup())
        self.assertIn("缺少封装", plan_text(plan))

    def test_order_options_puts_compatible_first(self):
        options = [
            CheapestOption(code="C1", compatible=False, ref_total=0.001),
            CheapestOption(code="C2", compatible=True, ref_total=0.5),
        ]
        self.assertEqual([o.code for o in order_options(options)], ["C2", "C1"])


class _FakeFetcher:
    """替掉真浏览器：记下搜了哪些关键词 / 读了哪些编号，结果由测试自己塞回去。"""

    is_running = False

    def __init__(self):
        self.queries: list[str] = []
        self.codes: list[str] = []
        self.stopped = False

    def search(self, queries):
        self.queries = list(queries)

    def start(self, codes):
        self.codes = list(codes)

    def stop(self):
        self.stopped = True

    def close(self):
        return None


class BuyPageCheapestTest(unittest.TestCase):
    """页面整条链路：候选 → 读商城价 → 挑最便宜 → 写进清单。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "stock.db")
        self.buy = BuyListStore(self.store.path)
        self.buy.add_item(make_item(pn="10K-0603", qty=100))
        self.page = BuyPage(self.store, self.buy)
        self.page.show()
        _app.processEvents()
        self.fetcher = _FakeFetcher()
        self.page._fetcher = self.fetcher  # 不真开浏览器

    def tearDown(self) -> None:
        self.page.close()
        self.page.deleteLater()
        _app.processEvents()
        self.store.conn.close()
        self.tmp.cleanup()

    def test_button_shows_live_progress_while_searching(self) -> None:
        """点了「找最便宜」按钮上就要有进度和计时，不能一动不动像卡死。"""
        page = self.page
        page.find_cheapest([self.buy.get("10K-0603")])
        # 一进搜索页，按钮立刻变成「停止 · 步骤 · 已等时间」
        self.assertIn("停止", page.cheapest_btn.text())
        self.assertIn("搜立创", page.cheapest_btn.text())
        self.assertIn("秒", page.cheapest_btn.text())
        self.assertTrue(page.cheapest_btn.isEnabled(), "按钮要能再点（点了就是停）")
        self.assertFalse(page.lcsc_btn.isEnabled(), "另一个联网按钮先关掉")
        # 心跳会持续刷新计时
        page._tick.timeout.emit()
        page._tick.timeout.emit()
        _app.processEvents()
        self.assertIn("秒", page.cheapest_btn.text())
        self.assertIn("已等", page.status.text())
        # 跑完之后按钮恢复原文
        page._end()
        self.assertEqual(page.cheapest_btn.text(), "找最便宜（立创）")
        self.assertTrue(page.lcsc_btn.isEnabled())

    def test_progress_text_updates_per_step(self) -> None:
        """搜索、补查候选、读单价各阶段都要换一句看得懂的话。"""
        page = self.page
        page.find_cheapest([self.buy.get("10K-0603")])
        page._say("正在读立创商城价 1/3：C25804", step="读商城价（1/3 颗）")
        self.assertIn("读商城价", page.cheapest_btn.text())
        self.assertIn("C25804", page.status.text())

    def _run(self, parts, quotes, *, stop=False):
        """跑一遍「找最便宜」：搜索页没给卡片 → 退回选料接口 + 逐颗读价。

        真实流程里这一步要转两圈（卡片没覆盖 → 补选料接口 → 读价），这里用「读价
        → 收尾」循环喂到结束，别把页面的状态机写死在测试里。``stop`` 在**读到价**
        之后才置位，模拟「读到一半按停」。
        """
        page = self.page
        lookup = FakeLookup(parts)
        page._lookup = lookup
        self.read_codes: list[str] = []

        def fake_plans(items, text):
            for item in items:
                page._on_plan(plan_for_item(item, lookup))
            page._on_codes_done()

        page._start_plans = fake_plans
        page.find_cheapest([self.buy.get("10K-0603")])
        for _ in range(4):
            if page._mode != "cheapest":
                break
            codes = list(self.fetcher.codes)
            self.read_codes.extend(codes)
            for code in codes:
                if code in quotes:
                    page._on_quote(quotes[code])
            if stop and page._plans:
                page._stop_requested = True
            self.fetcher.codes = []
            page._on_fetch_done()

    def _run_cards(self, cards, *, stop=False):
        """跑一遍「找最便宜」：搜索页一次给整页候选（带商城阶梯价）。"""
        page = self.page
        page.find_cheapest([self.buy.get("10K-0603")])
        for query in self.fetcher.queries:
            page._on_cards({"query": query, "cards": list(cards)})
        if stop:
            page._stop_requested = True
        page._on_fetch_done()

    def test_search_cards_pick_the_cheapest_in_one_pass(self) -> None:
        """搜索页卡片自带价：一页结果就挑出最便宜的，不用再一颗颗开商品页。"""
        self._run_cards(
            [
                card("C2906982", [(100, 0.0081), (1000, 0.0062)], pid="3180495"),
                card("C25804", [(100, 0.0101), (1000, 0.0079)], pid="26547"),
                card("C98220", [(100, 0.0135), (1000, 0.0103)], pid="99429"),
            ]
        )
        item = self.buy.get("10K-0603")
        self.assertEqual(item.lcsc, "C2906982")
        self.assertEqual(item.lcsc_tiers, [(100, 0.0081), (1000, 0.0062)])
        self.assertEqual(item.lcsc_moq, 100)
        self.assertAlmostEqual(item.lcsc_buy[2], 0.81)
        # 一次搜索就够：没有再去读单颗商品页
        self.assertEqual(self.fetcher.codes, [])
        self.assertEqual(self.fetcher.queries, ["10K 0603"])
        self.assertIn("找最便宜：1 行已定编号", self.page.status.text())

    def test_search_card_wrong_tolerance_is_never_written(self) -> None:
        """卡片上写着 ±5% 的料不能顶 ±1% 的缺口，再便宜也不选。"""
        self._run_cards([card("C2906982", [(100, 0.001)], tolerance="±5%")])
        item = self.buy.get("10K-0603")
        self.assertEqual(item.lcsc, "")
        self.assertFalse(self.page.warn.isHidden())
        self.assertIn("精度不足", self.page.warn.text())

    def test_picks_mall_cheapest_and_writes_the_row(self) -> None:
        """搜索页没覆盖时退回选料接口 + 逐颗读价，按商城小计挑最便宜的。"""
        self._run(
            [resistor("C1", 0.002), resistor("C2", 0.005)],
            {
                "C1": quote("C1", [(100, 0.02)], moq=100),
                "C2": quote("C2", [(1, 0.008)]),
            },
        )
        item = self.buy.get("10K-0603")
        self.assertEqual(item.lcsc, "C2")
        self.assertEqual(item.lcsc_tiers, [(1, 0.008)])
        self.assertAlmostEqual(item.lcsc_price, 0.008)
        self.assertTrue(item.lcsc_at)
        # 参考价更便宜的 C1 也读了价，只是没被选中
        self.assertEqual(self.read_codes, ["C1", "C2"])
        self.assertIn("找最便宜：1 行已定编号", self.page.status.text())
        row = self.page._row_for("10K-0603")
        self.assertEqual(self.page.table.item(row, COL_LCSC).text(), "C2")

    def test_incompatible_candidate_is_never_written(self) -> None:
        self._run(
            [resistor("C1", 0.0001, tolerance="±5%")],
            {"C1": quote("C1", [(1, 0.0001)])},
        )
        item = self.buy.get("10K-0603")
        self.assertEqual(item.lcsc, "")
        self.assertFalse(self.page.warn.isHidden())
        self.assertIn("精度不足", self.page.warn.text())

    def test_stopping_does_not_guess_from_partial_prices(self) -> None:
        """只读到一半就挑，很可能不是最便宜的——宁可不定。"""
        self._run(
            [resistor("C1", 0.002), resistor("C2", 0.005)],
            {"C1": quote("C1", [(1, 0.02)])},
            stop=True,
        )
        self.assertEqual(self.buy.get("10K-0603").lcsc, "")
        self.assertIn("没读完", self.page.warn.text())

    def test_existing_code_is_replaced(self) -> None:
        """「找最便宜」就是来改编号的：手填的旧编号会被更便宜的换掉。"""
        self.buy.get("10K-0603").lcsc = "C99999"
        self._run(
            [resistor("C2", 0.005)],
            {"C2": quote("C2", [(1, 0.008)])},
        )
        self.assertEqual(self.buy.get("10K-0603").lcsc, "C2")


class CandidateDialogTest(unittest.TestCase):
    """候选弹窗：性能对不上的勾不上，默认勾最便宜的那条。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "stock.db")
        self.buy = BuyListStore(self.store.path)
        self.buy.add_item(make_item(pn="10K-0603", qty=100))
        self.line = self.buy.get("10K-0603")

    def tearDown(self) -> None:
        self.store.conn.close()
        self.tmp.cleanup()

    def test_columns_and_default_check(self) -> None:
        lookup = FakeLookup(
            [
                resistor("C1", 0.0001, tolerance="±5%"),  # 性能不符，排最后
                resistor("C2", 0.002),
                resistor("C3", 0.005),
            ]
        )
        plan = plan_for_item(self.line, lookup).with_quotes(
            {
                "C2": quote("C2", [(100, 0.0133)], moq=100),
                "C3": quote("C3", [(1, 0.02)]),
            }
        )
        dlg = _CandidateDialog(plan, self.line)
        try:
            self.assertEqual(dlg.table.columnCount(), 10)
            self.assertEqual(dlg.table.horizontalHeaderItem(6).text(), "商城单价")
            # 第一行是最便宜的兼容候选，默认勾上
            self.assertEqual(dlg.table.item(0, 1).text(), "C2")
            self.assertEqual(dlg.table.item(0, 0).checkState(), Qt.Checked)
            self.assertEqual(dlg.table.item(0, 6).text(), "¥0.0133")
            self.assertEqual(dlg.table.item(0, 8).text(), "¥1.33")
            # 性能不符的那条勾不上
            last = dlg.table.rowCount() - 1
            self.assertEqual(dlg.table.item(last, 1).text(), "C1")
            self.assertFalse(
                dlg.table.item(last, 0).flags() & Qt.ItemIsUserCheckable
            )
            self.assertIn("性能不符", dlg.table.item(last, 9).text())
            # 默认勾的就是最便宜的兼容那条，直接「采用这条」就采纳它
            dlg._use()
            self.assertEqual(dlg.chosen.code, "C2")
        finally:
            dlg.deleteLater()

    def test_use_returns_chosen_option(self) -> None:
        plan = plan_for_item(self.line, FakeLookup([resistor("C2", 0.002)]))
        dlg = _CandidateDialog(plan, self.line)
        try:
            dlg._use()
            self.assertIsNotNone(dlg.chosen)
            self.assertEqual(dlg.chosen.code, "C2")
        finally:
            dlg.deleteLater()


if __name__ == "__main__":
    unittest.main()
