"""待购买清单：文件读写、合并、链接/价格解析、查价规则与页面。"""

from __future__ import annotations

try:  # 无头 + 禁弹窗（tests/support.py）
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import json
import tempfile
import unittest
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from stockloc.buylist import (
    BuyItem,
    BuyListStore,
    STATUS_ARRIVED,
    STATUS_ORDERED,
    buy_path,
    cheapest_offer,
    export_csv,
    fmt_money,
    fmt_total,
    is_stale,
    lcsc_url,
    merge_items,
    parse_price,
    parse_ship,
    save_buy_list,
    taobao_offers,
    taobao_query,
    taobao_url,
    total_amount,
)
from stockloc.buy_search import (
    apply_candidate,
    batch_apply,
    match_confidence,
    search_all,
    search_item,
    search_queries,
    summarize,
    threshold_for,
)
from stockloc.jlc import JlcLookup, JlcPart, _parse_part, _rows
from stockloc.purchase import PurchaseLine
from stockloc.store import Store
from stockloc.ui.buy_page import (
    COL_AMOUNT,
    COL_BEST,
    COL_CHECK,
    COL_TAOBAO_BUY,
    COL_TAOBAO_PAY,
    COL_TAOBAO_PRICE,
    COL_TAOBAO_TOTAL,
    SHOW_TAOBAO,
    BuyPage,
)

_app = QApplication.instance() or QApplication([])

FIXTURES = Path(__file__).parent / "fixtures" / "jlc"


def fixture_payload(code: str) -> dict:
    """接口原始响应（假 transport 要返回它，解析走真实 ``_parse_part``）。"""
    return json.loads((FIXTURES / f"{code}.json").read_text(encoding="utf-8"))


def fixture_part(code: str) -> JlcPart:
    """用真实接口存档造一颗料（不联网）。"""
    return _parse_part(_rows(fixture_payload(code))[0], "code")


def make_item(**kwargs) -> BuyItem:
    base = dict(
        pn="10K-0603",
        base="10K",
        name="贴片电阻",
        package="0603",
        need=10,
        stock=2,
        gap=8,
        qty=8,
    )
    base.update(kwargs)
    return BuyItem(**base)


class PriceParseTest(unittest.TestCase):
    def test_parse_price_forms(self) -> None:
        self.assertEqual(parse_price("¥0.0123"), 0.0123)
        self.assertEqual(parse_price("￥0.01"), 0.01)
        self.assertEqual(parse_price("0.0123/个"), 0.0123)
        self.assertEqual(parse_price("12.5-15.9"), 12.5)
        self.assertEqual(parse_price("12.5～15.9"), 12.5)
        self.assertEqual(parse_price(3.5), 3.5)
        self.assertIsNone(parse_price(""))
        self.assertIsNone(parse_price("abc"))
        self.assertIsNone(parse_price("0"))

    def test_money_format(self) -> None:
        self.assertEqual(fmt_money(0.0041), "0.0041")
        self.assertEqual(fmt_money(0.41), "0.410")
        self.assertEqual(fmt_money(12.5), "12.50")
        self.assertEqual(fmt_money(None), "—")
        # 合计金额：几毛几分也要看得见，不能全变成 0.00
        self.assertEqual(fmt_total(0.0012), "0.0012")
        self.assertEqual(fmt_total(5.1928), "5.19")
        self.assertEqual(fmt_total(None), "—")

    def test_stale(self) -> None:
        self.assertTrue(is_stale(""))
        self.assertTrue(is_stale("2020-01-01 10:00"))
        self.assertFalse(is_stale("2999-01-01 10:00"))

    def test_parse_ship(self) -> None:
        self.assertEqual(parse_ship("包邮"), 0.0)
        self.assertEqual(parse_ship("免运费"), 0.0)
        self.assertEqual(parse_ship("运费 ¥8"), 8.0)
        self.assertEqual(parse_ship("快递: 12.5元"), 12.5)
        self.assertEqual(parse_ship(0), 0.0)
        self.assertIsNone(parse_ship(""))
        self.assertIsNone(parse_ship("不包邮"))

    def test_taobao_pay_is_subtotal_plus_shipping(self) -> None:
        item = make_item(qty=100, taobao_price=0.05, taobao_ship=None)
        self.assertIsNone(item.taobao_pay)  # 运费没读到就不假装包邮
        item.taobao_ship = 0.0
        self.assertAlmostEqual(item.taobao_pay, 5.0)
        item.taobao_ship = 8.0
        self.assertAlmostEqual(item.taobao_pay, 13.0)
        # 整包卖：100 个一份，要 100 个就是一份
        item = make_item(qty=100, taobao_price=1.2, taobao_pack=100, taobao_ship=8)
        self.assertAlmostEqual(item.taobao_pay, 9.2)

    def test_shipping_flips_the_cheaper_side(self) -> None:
        item = make_item(
            qty=100,
            taobao_price=0.05,
            taobao_ship=8,
            lcsc_tiers=[(100, 0.1)],
            lcsc_moq=100,
        )
        # 淘宝 5 + 运费 8 = 13，比立创 10 贵；不知道运费时就只比货价
        self.assertEqual(item.best_price_source, "立创")
        self.assertAlmostEqual(item.amount, 10.0)
        item.taobao_ship = None
        self.assertEqual(item.best_price_source, "淘宝")
        self.assertAlmostEqual(item.amount, 5.0)


class LinkTest(unittest.TestCase):
    def test_taobao_keyword_and_url(self) -> None:
        item = make_item(pn="10kΩ-0402", base="10kΩ", package="0402")
        keyword = taobao_query(item)
        self.assertIn("10kΩ", keyword)
        self.assertIn("0402", keyword)
        url = taobao_url(keyword)
        self.assertTrue(url.startswith("https://s.taobao.com/search?q="))

    def test_lcsc_url(self) -> None:
        self.assertIn("C25804", lcsc_url("c25804"))
        self.assertEqual(lcsc_url(""), "")

    def test_taobao_offers_filter_and_cheapest(self) -> None:
        rows = [
            {"title": "10K 0603 电阻 100只", "href": "https://item.taobao.com/1",
             "price": "¥1.20"},
            {"title": "没有价格的广告", "href": "https://item.taobao.com/2"},
            {"title": "100只 2.5-3.1", "href": "https://item.taobao.com/3",
             "price": "2.5-3.1", "priceHigh": "3.1"},
        ]
        offers = taobao_offers(rows)
        self.assertEqual(len(offers), 2)
        cheapest = cheapest_offer(offers)
        self.assertIsNotNone(cheapest)
        self.assertEqual(cheapest.price, 1.2)
        self.assertIn("2.50", offers[1].price_text)
        self.assertIn("–3.10", offers[1].price_text)


class DocumentTest(unittest.TestCase):
    def test_path_rules(self) -> None:
        self.assertEqual(
            buy_path(Path("data") / "stock.db"), Path("data") / "buy_list.json"
        )
        self.assertEqual(
            buy_path(Path("data") / "demo.db"), Path("data") / "demo_buy_list.json"
        )

    def test_roundtrip_and_corruption(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "buy_list.json"
            items = [
                make_item(lcsc="C25804", lcsc_tiers=[(100, 0.0133)], lcsc_moq=100),
                make_item(pn="100nF-0402", base="100nF", qty=None, counted=False),
            ]
            save_buy_list(path, items)
            store = BuyListStore(Path(tmp) / "stock.db")
            self.assertEqual(len(store.items), 2)
            self.assertEqual(store.items[0].lcsc, "C25804")
            self.assertEqual(store.items[0].lcsc_tiers, [(100, 0.0133)])
            self.assertEqual(store.items[0].lcsc_moq, 100)
            self.assertIsNone(store.items[1].qty)
            self.assertTrue(path.read_text(encoding="utf-8").startswith("{"))
            path.write_text("{broken", encoding="utf-8")
            store.reload()
            self.assertEqual(store.items, [])

    def test_legacy_reference_price_is_dropped(self) -> None:
        """老清单只存了接口参考价（0.00401）没有阶梯价：读进来要丢掉，不能当商城价。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "buy_list.json"
            path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "items": [
                            {
                                "pn": "4.7K-0402", "qty": 100, "lcsc": "C25900",
                                # 这一版之前存的是 jlcpcb 选料接口的 shopCostPrice
                                "lcsc_price": 0.00401,
                                "lcsc_at": "2026-11-12 10:00",
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            store = BuyListStore(Path(tmp) / "stock.db")
            row = store.items[0]
            self.assertEqual(row.lcsc, "C25900")
            self.assertIsNone(row.lcsc_price)
            self.assertEqual(row.lcsc_buy, (100, None, None))
            self.assertIsNone(row.amount)

    def test_merge_keeps_prices_and_raises_qty(self) -> None:
        old = make_item(
            lcsc="C25804", lcsc_tiers=[(100, 0.0133)], lcsc_moq=100,
            qty=5, note="已下单",
        )
        new = make_item(need=20, stock=2, gap=18, qty=18)
        merged = merge_items([old], [new])
        self.assertEqual(len(merged), 1)
        row = merged[0]
        self.assertEqual(row.need, 20)
        self.assertEqual(row.qty, 18)
        self.assertEqual(row.lcsc, "C25804")
        self.assertEqual(row.lcsc_tiers, [(100, 0.0133)])
        self.assertEqual(row.note, "已下单")

        # 缺口变小不缩小已准备的采购数
        smaller = make_item(need=3, stock=2, gap=1, qty=1)
        merged = merge_items([make_item(qty=10)], [smaller])
        self.assertEqual(merged[0].qty, 10)

    def test_merge_keeps_rows_from_other_boards(self) -> None:
        merged = merge_items([make_item(pn="1K-0603")], [make_item(pn="10K-0603")])
        self.assertEqual([row.pn for row in merged], ["10K-0603", "1K-0603"])

    def test_store_add_lines_and_remove(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = BuyListStore(Path(tmp) / "stock.db")
            lines = [
                PurchaseLine(
                    pn="10K-0603", part_pn="10K", name="贴片电阻", unit="个",
                    package="0603", voltage="", group="电阻", need=10, stock=2,
                    shortage=8, buy_qty=8, lcsc="C25804", counted=True,
                ),
                PurchaseLine(
                    pn="1uF-0402", part_pn="1uF", name="贴片电容", unit="个",
                    package="0402", voltage="16V", group="电容", need=2, stock=0,
                    shortage=None, buy_qty=None, counted=False,
                ),
            ]
            added, updated = store.add_lines(lines, "BOM · P")
            self.assertEqual((added, updated), (2, 0))
            self.assertEqual(len(store.items), 2)
            self.assertEqual(store.items[0].source, "BOM · P")
            self.assertEqual(store.items[0].qty, 8)
            self.assertIsNone(store.items[1].qty)
            self.assertEqual(store.remove(["10K-0603"]), 1)
            self.assertEqual([row.pn for row in store.items], ["1uF-0402"])

    def test_total_and_summary(self) -> None:
        items = [
            # 100 个落在 100+ 这一档：100 × ￥0.0102 = ￥1.02（不是 100 × 0.004）
            make_item(
                qty=100, lcsc_tiers=[(100, 0.0102)], lcsc_moq=100,
                lcsc_at="2999-01-01 10:00",
            ),
            make_item(pn="X", qty=2, taobao_price=1.5, taobao_at="2026-11-12 10:00"),
        ]
        self.assertAlmostEqual(total_amount(items), 1.02 + 3.0, places=5)
        stats = summarize(items)
        self.assertEqual(stats["items"], 2)
        self.assertEqual(stats["qty"], 102)
        self.assertEqual(stats["priced"], 2)
        self.assertEqual(stats["unpriced"], 0)

    def test_best_price_prefers_lower(self) -> None:
        item = make_item(
            qty=100, lcsc_tiers=[(100, 0.0036)], lcsc_moq=100, taobao_price=1.0
        )
        self.assertAlmostEqual(item.best_price, 0.0036)
        self.assertEqual(item.best_price_source, "立创")
        # 立创涨价到比淘宝贵：选用自动换边
        item.lcsc_tiers = [(100, 2.0)]
        self.assertAlmostEqual(item.best_price, 1.0)
        self.assertEqual(item.best_price_source, "淘宝")
        # 没有阶梯价就是没价：淘宝那边有价就整侧让给它
        item.lcsc_tiers = []
        self.assertAlmostEqual(item.best_price, 1.0)
        self.assertEqual(item.best_price_source, "淘宝")
        item.taobao_price = None
        self.assertIsNone(item.best_price)
        self.assertEqual(item.best_price_source, "")

    def test_export_csv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "buy.csv"
            export_csv([make_item(lcsc_tiers=[(100, 0.0133)], lcsc_moq=100)], path)
            text = path.read_text(encoding="utf-8-sig")
            self.assertIn("料号", text.splitlines()[0])
            self.assertIn("10K-0603", text)
            self.assertTrue(text.endswith("\n"))

    def test_export_csv_has_shipping_and_pay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "buy.csv"
            item = make_item(
                qty=100, taobao_price=0.05, taobao_ship=8, taobao_pack=1
            )
            export_csv([item], path)
            header, row = path.read_text(encoding="utf-8-sig").splitlines()
            self.assertIn("淘宝运费", header)
            self.assertIn("淘宝实付", header)
            self.assertIn("13.00", row)  # 0.05 × 100 + 8
            self.assertIn("8.00", row)


class MatchTest(unittest.TestCase):
    def test_passive_same_value_same_package(self) -> None:
        item = make_item(pn="10K-0603", base="10K", package="0603")
        part = fixture_part("C25804")  # 10kΩ 0603 电阻
        self.assertGreaterEqual(match_confidence(item, part), 0.9)

    def test_passive_package_mismatch_drops_score(self) -> None:
        item = make_item(pn="10K-0402", base="10K", package="0402")
        self.assertLess(match_confidence(item, fixture_part("C25804")), 0.8)

    def test_capacitor_value_and_voltage(self) -> None:
        cap = fixture_part("C1525")  # 100nF 0402 16V X7R
        same = make_item(pn="100nF-0402", base="100nF", name="贴片电容", package="0402",
                         voltage="16V")
        self.assertGreaterEqual(match_confidence(same, cap), 0.9)
        low_v = make_item(pn="100nF-0402", base="100nF", package="0402", voltage="50V")
        self.assertLess(match_confidence(low_v, cap), match_confidence(same, cap))

    def test_chip_exact_model(self) -> None:
        item = make_item(pn="STM32F103C8T6", base="STM32F103C8T6",
                         name="单片机", package="LQFP-48")
        part = fixture_part("C8734")
        self.assertEqual(match_confidence(item, part), 1.0)
        other = make_item(pn="STM32F103CBT6", base="STM32F103CBT6",
                          name="单片机", package="LQFP-48")
        self.assertLess(match_confidence(other, part), 0.5)

    def test_wrong_value_is_zero(self) -> None:
        item = make_item(pn="1uF-0402", base="1uF", name="贴片电容", package="0402")
        self.assertEqual(match_confidence(item, fixture_part("C1525")), 0.0)

    def test_thresholds(self) -> None:
        self.assertEqual(threshold_for(make_item(pn="10K-0603", base="10K")), 0.6)
        self.assertEqual(
            threshold_for(make_item(pn="CH32X035G8U6", base="CH32X035G8U6")), 0.9
        )

    def test_search_queries(self) -> None:
        item = make_item(lcsc="C25804")
        queries = search_queries(item)
        self.assertEqual(queries[0], "C25804")
        self.assertTrue(any("10K" in query for query in queries))
        self.assertLessEqual(len(queries), 3)


class FakeTransport:
    """假接口：命中关键词就返回对应的原始响应（``_parse_part`` 自己解析）。"""

    def __init__(self, payloads: dict[str, dict]):
        self.payloads = payloads
        self.queries: list[str] = []

    def __call__(self, keyword: str, timeout: float) -> dict:
        self.queries.append(keyword)
        for key, payload in self.payloads.items():
            if keyword.upper() == key.upper():
                return payload
            if keyword.lower().startswith(key.lower()):
                return payload
        raise OSError("没有这个型号")


class SearchTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.lookup = JlcLookup(
            Path(self.tmp.name) / "jlc_cache.json",
            transport=FakeTransport({"10k": fixture_payload("C25804")}),
            limiter=_NullLimiter(),
            retry_delay=0,
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_search_applies_confident_candidate(self) -> None:
        item = make_item(pn="10K-0603", base="10K", package="0603")
        result = search_item(item, self.lookup)
        self.assertIsNotNone(result.best)
        self.assertEqual(result.best.code, "C25804")
        self.assertTrue(apply_candidate(item, result.best, "2026-11-12 10:00"))
        self.assertEqual(item.lcsc, "C25804")
        self.assertEqual(item.lcsc_at, "2026-11-12 10:00")
        # 编号定下来不等于有价：价要另外去立创商城读（这里没去过，所以是 None）
        self.assertIsNone(item.lcsc_price)
        self.assertEqual(item.lcsc_tiers, [])

    def test_low_confidence_needs_force(self) -> None:
        chip = make_item(pn="CH32X035G8U6", base="CH32X035G8U6", package="")
        result = search_item(chip, self.lookup)
        self.assertEqual(result.candidates, [])
        # 手工塞一条低分候选：默认不写，force=True 才写
        from stockloc.buy_search import Candidate

        candidate = Candidate(code="C1", confidence=0.4)
        self.assertFalse(apply_candidate(chip, candidate, "now"))
        self.assertTrue(apply_candidate(chip, candidate, "now", force=True))
        self.assertEqual(chip.lcsc, "C1")

    def test_search_failure_records_error(self) -> None:
        item = make_item(pn="NOPE", base="NOPE")
        result = search_item(item, self.lookup)
        self.assertEqual(result.candidates, [])
        self.assertTrue(result.error)

    def test_batch_apply(self) -> None:
        items = [make_item(pn="10K-0603", base="10K", package="0603")]
        results = search_all(items, self.lookup)
        self.assertEqual(batch_apply(items, results, "2026-11-12 11:00"), 1)
        self.assertEqual(items[0].lcsc, "C25804")


class _NullLimiter:
    def acquire(self) -> None:
        return None


class BuyPageTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "stock.db")
        self.buy = BuyListStore(self.store.path)
        # 立创这边存的是阶梯价 + 起订量：100 起订，1000+ 更便宜
        self.buy.add_item(
            make_item(pn="10K-0603", base="10K", package="0603", lcsc="C25804",
                      lcsc_tiers=[(100, 0.0133), (1000, 0.0109)], lcsc_moq=100,
                      lcsc_at="2026-11-13 10:00")
        )
        self.buy.add_item(
            make_item(pn="1uF-0402", base="1uF", name="贴片电容", package="0402",
                      qty=None, counted=False, lcsc="", lcsc_price=None)
        )
        self.page = BuyPage(self.store, self.buy)
        self.page.show()
        _app.processEvents()

    def tearDown(self) -> None:
        self.page.close()
        self.page.deleteLater()
        _app.processEvents()
        self.store.conn.close()
        self.tmp.cleanup()

    def _row(self, pn: str) -> int:
        return next(row for row, item in enumerate(self.page._rows) if item.pn == pn)

    def test_board_sidebar_lists_home_boards(self) -> None:
        """左边板子栏：列出首页摆着的板 + 每块板有几项缺口；点一块只看它。"""
        from stockloc.ui.home_page import _settings as home_settings

        board_10k = self.store.add_bom_board("控制板", [("PCB-A", "10K-0603", 2)], root="PCB-A")
        board_cap = self.store.add_bom_board("灯板", [("PCB-B", "1uF-0402", 3)], root="PCB-B")
        for item in self.buy.items:
            item.board = board_10k if item.pn == "10K-0603" else board_cap
        self.buy.save()
        home_settings().setValue("shown", f"{board_10k},{board_cap}")
        home_settings().sync()
        self.page.refresh()
        labels = [
            self.page.board_list.item(i).text() for i in range(self.page.board_list.count())
        ]
        self.assertEqual(len(labels), 3, f"全部 + 两块板：{labels}")
        self.assertIn("全部板子", labels[0])
        self.assertIn("控制板", labels[1])
        self.assertIn("灯板", labels[2])
        # 点「控制板」只显示那块板的行
        self.page.focus_board(board_10k)
        self.assertEqual([row.pn for row in self.page._rows], ["10K-0603"])
        self.page.focus_board(0)
        self.assertEqual(len(self.page._rows), 2)

    def test_board_sidebar_follows_home_add_board(self) -> None:
        """首页又加了一块板：待购买刷新后左侧就多一行（跟着首页走）。"""
        from stockloc.ui.home_page import _settings as home_settings

        first = self.store.add_bom_board("控制板", [("PCB-A", "10K-0603", 2)], root="PCB-A")
        home_settings().setValue("shown", str(first))
        home_settings().sync()
        self.page.refresh()
        before = self.page.board_list.count()
        second = self.store.add_bom_board("新板", [("PCB-B", "1uF-0402", 1)], root="PCB-B")
        home_settings().setValue("shown", f"{first},{second}")
        home_settings().sync()
        self.page.refresh()
        self.assertEqual(self.page.board_list.count(), before + 1)
        labels = [
            self.page.board_list.item(i).text()
            for i in range(self.page.board_list.count())
        ]
        self.assertTrue(any("新板" in text for text in labels), labels)

    def test_bom_add_to_buy_records_board(self) -> None:
        """备料页「加入待购买」要把板子 id 带过来，待购买才分得清是哪块板。"""
        board_id = self.store.add_bom_board("控制板", [("PCB-A", "10K-0603", 2)], root="PCB-A")
        line = PurchaseLine(
            pn="10K-0603", part_pn="10K", name="贴片电阻", unit="个",
            package="0603", voltage="", group="电阻", need=10, stock=0,
            shortage=10, buy_qty=10, lcsc="C25804", counted=True,
        )
        added, updated = self.buy.add_lines([line], "BOM · PCB-A", board=board_id)
        # 这个 pn 在 setUp 里已经有一行：这次是「更新」不是「新增」，但板子 id 要记上
        self.assertEqual((added, updated), (0, 1))
        self.assertEqual(self.buy.get("10K-0603").board, board_id)
        # 再并一次同样的行：板子 id 保留
        self.buy.add_lines([line], "BOM · PCB-A", board=board_id)
        self.assertEqual(self.buy.get("10K-0603").board, board_id)

    def test_taobao_ui_is_hidden(self) -> None:
        """淘宝询价入口收起来了：按钮和表格的列都不可见，但列还在、数据照算。"""
        if SHOW_TAOBAO:
            self.skipTest("SHOW_TAOBAO=True 时不隐藏")
        self.assertFalse(self.page.taobao_btn.isVisible())
        self.assertFalse(self.page.auto_btn.isVisible())
        header = self.page.table.horizontalHeader()
        for col in (
            COL_TAOBAO_PRICE, COL_TAOBAO_BUY, COL_TAOBAO_TOTAL,
            COL_TAOBAO_PAY, COL_BEST,
        ):
            self.assertTrue(header.isSectionHidden(col), f"col {col} 应隐藏")
        # 隐藏不等于删数据：小计仍然按两侧更低的一侧算
        row = self._row("10K-0603")
        item = self.page._rows[row]
        self.assertIsNotNone(self.page.table.item(row, COL_TAOBAO_PAY))
        self.assertEqual(item.lcsc, "C25804")

    def test_rows_and_summary(self) -> None:
        self.assertEqual(self.page.table.rowCount(), 2)
        self.assertIn("2 项", self.page.summary.text())
        self.assertIn("有价 1/2 项", self.page.summary.text())

    def test_header_checkbox_selects_all(self) -> None:
        """表头最左边的勾选框：全选 / 取消全选 / 部分勾选显示半选。"""
        head = self.page.table.horizontalHeaderItem(COL_CHECK)
        self.assertIsNotNone(head)
        # 只有第二行没有采购数，默认没勾 → 表头半选
        self.assertEqual(head.checkState(), Qt.PartiallyChecked)
        section = self.page.table.horizontalHeader()
        section.sectionClicked.emit(COL_CHECK)
        _app.processEvents()
        self.assertEqual(head.checkState(), Qt.Checked)
        self.assertEqual(len(self.page._checked_items()), 2)
        section.sectionClicked.emit(COL_CHECK)
        _app.processEvents()
        self.assertEqual(head.checkState(), Qt.Unchecked)
        self.assertEqual(self.page._checked_items(), [])
        # 只勾一行 → 半选；再点表头 → 全选
        self.page.table.item(0, COL_CHECK).setCheckState(Qt.Checked)
        _app.processEvents()
        self.assertEqual(head.checkState(), Qt.PartiallyChecked)
        section.sectionClicked.emit(COL_CHECK)
        _app.processEvents()
        self.assertEqual(head.checkState(), Qt.Checked)
        self.assertEqual(len(self.page._checked_items()), 2)

    def test_edit_qty_updates_amount(self) -> None:
        """改采购数后：按阶梯落档算小计（100 个落在 100+ 那一档）。"""
        row = self._row("10K-0603")
        self.page.table.item(row, 8).setText("100")
        _app.processEvents()
        self.assertEqual(self.buy.get("10K-0603").qty, 100)
        self.assertIn("¥1.33", self.page.table.item(row, COL_AMOUNT).text())

    def test_manual_taobao_price(self) -> None:
        row = self._row("1uF-0402")
        self.page.table.item(row, 13).setText("0.02")
        _app.processEvents()
        item = self.buy.get("1uF-0402")
        self.assertAlmostEqual(item.taobao_price, 0.02)
        self.assertTrue(item.taobao_at)
        self.assertEqual(self.page.table.item(row, 13).text(), "¥0.0200")

    def test_taobao_pay_cell_adds_shipping(self) -> None:
        item = self.buy.get("10K-0603")
        item.qty = 100
        item.taobao_price = 0.05
        item.taobao_pack = 1
        item.taobao_ship = 8
        row = self._row("10K-0603")
        self.page._refresh_row(row, item)
        cell = self.page.table.item(row, COL_TAOBAO_PAY)
        self.assertIn("13.00", cell.text())  # 0.05 × 100 + 8
        item.taobao_ship = None
        self.page._refresh_row(row, item)
        self.assertTrue(self.page.table.item(row, COL_TAOBAO_PAY).text().endswith("*"))

    def test_taobao_price_with_pack_text(self) -> None:
        """「1.20 100只/包」这种写法：顺手记住整包数，小计按包算。"""
        row = self._row("10K-0603")
        self.page.table.item(row, 13).setText("1.20 100只/包")
        _app.processEvents()
        item = self.buy.get("10K-0603")
        self.assertAlmostEqual(item.taobao_price, 1.2)
        self.assertEqual(item.taobao_pack, 100)
        self.assertEqual(item.taobao_buy[0], 100)

    def test_invalid_qty_is_reverted(self) -> None:
        row = self._row("10K-0603")
        item = self.page.table.item(row, 8)
        item.setText("abc")
        _app.processEvents()
        self.assertEqual(item.text(), "8")
        self.assertIn("整数", self.page.status.text())

    def test_quote_writes_ladder_and_total(self) -> None:
        """读到阶梯价：写进这一行，按采购数落档算小计（起订量顶上去时按起订量）。"""
        from stockloc.lcsc_cny import LcscQuote

        self.page._on_quote(
            LcscQuote(
                code="C25804",
                tiers=[(100, 0.0133), (1000, 0.0109)],
                moq=100,
                stock=2700000,
                fetched_at="2026-11-13 10:00",
            )
        )
        item = self.buy.get("10K-0603")
        self.assertEqual(item.lcsc_tiers, [(100, 0.0133), (1000, 0.0109)])
        self.assertEqual(item.lcsc_moq, 100)
        self.assertEqual(item.lcsc_buy[0], 100)  # 采购数 8，按起订量 100 买
        self.assertAlmostEqual(item.lcsc_buy[2], 1.33)
        self.assertAlmostEqual(item.amount, 1.33)

    def test_code_without_ladder_is_not_priced(self) -> None:
        """有编号没阶梯价：显示「待读价」，不进比价也不算钱（不拿旧参考价顶数）。"""
        row = self._row("10K-0603")
        line = self.buy.get("10K-0603")
        line.lcsc = "C25900"
        line.lcsc_tiers = []
        line.lcsc_moq = 0
        line.lcsc_price = 0.00401  # 老接口参考价，不该被当商城价
        line.lcsc_at = "2026-11-12 10:00"
        self.page._refresh_row(row, line)
        _app.processEvents()
        self.assertEqual(self.page.table.item(row, 10).text(), "待读价")
        self.assertEqual(self.page.table.item(row, 11).text(), "—")
        self.assertEqual(self.page.table.item(row, 12).text(), "—")
        self.assertIsNone(line.amount)
        self.assertIn("有价 0/2 项", self.page.summary.text())

    def test_status_filter_and_search(self) -> None:
        self.page.status_filter.setCurrentText(STATUS_ORDERED)
        _app.processEvents()
        self.assertEqual(self.page.table.rowCount(), 0)
        self.page.status_filter.setCurrentText("全部状态")
        self.page.search.setText("1uF")
        _app.processEvents()
        self.assertEqual(self.page.table.rowCount(), 1)

    def test_set_status_persists(self) -> None:
        row = self._row("10K-0603")
        self.page.table.item(row, 0).setCheckState(Qt.Checked)
        self.page.set_status([self.page._rows[row]], STATUS_ORDERED)
        self.assertEqual(self.buy.get("10K-0603").status, STATUS_ORDERED)
        self.page.status_filter.setCurrentText(STATUS_ORDERED)
        _app.processEvents()
        self.assertEqual(self.page.table.rowCount(), 1)
        self.page.set_status([self.buy.get("10K-0603")], STATUS_ARRIVED)
        self.assertEqual(self.buy.get("10K-0603").status, STATUS_ARRIVED)

    def test_add_to_pending_needs_qty(self) -> None:
        row = self._row("1uF-0402")
        self.page.table.item(row, 0).setCheckState(Qt.Checked)
        self.page.table.item(self._row("10K-0603"), 0).setCheckState(Qt.Unchecked)
        self.page.add_to_pending()
        # 缺采购数：不加入，只在状态栏/弹窗提示
        self.assertEqual(self.store.pending_parts(), set())

    def test_uncounted_rows_are_not_checked_by_default(self) -> None:
        """库存未知的行没有采购数，不能默认勾上（否则会被「缺采购数」拦下）。"""
        self.page.refresh()
        self.assertFalse(
            self.page.table.item(self._row("1uF-0402"), 0).checkState() == Qt.Checked
        )
        self.assertTrue(
            self.page.table.item(self._row("10K-0603"), 0).checkState() == Qt.Checked
        )

    def test_checkbox_survives_refresh(self) -> None:
        """查完价/切筛选会重建表格，用户手动勾掉的行不能被重新勾上。"""
        row = self._row("10K-0603")
        self.page.table.item(row, 0).setCheckState(Qt.Unchecked)
        _app.processEvents()
        self.page.refresh()
        _app.processEvents()
        self.assertEqual(
            self.page.table.item(self._row("10K-0603"), 0).checkState(),
            Qt.Unchecked,
        )


if __name__ == "__main__":
    unittest.main()
