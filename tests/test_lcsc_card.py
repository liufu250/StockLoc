"""立创搜索结果卡片解析：卡片文字 → 候选料 + 商城阶梯价。"""

from __future__ import annotations

try:  # 无头 + 禁弹窗（tests/support.py）
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import unittest

from stockloc.lcsc_card import (
    card_attrs,
    card_category,
    card_to_part,
    cards_parts,
    cards_tiers,
)
from stockloc.lcsc_cny import card_quotes, parse_card_tiers
from stockloc.lcsc_match import (
    KIND_CAPACITANCE,
    KIND_RESISTANCE,
    evaluate_part,
    spec_from_fields,
)

# 真卡片（2026-11 抓下来的原文，只截到参数段）
RES_CARD = {
    "pid": "3180495",
    "code": "C2906982",
    "tiers": [[100, 0.008096], [1000, 0.00616], [5000, 0.005192]],
    "text": (
        "爆款FRC0603F1002TS品牌FOJAN(富捷)封装0603类目贴片电阻编号C2906982"
        "电阻类型厚膜电阻阻值10kΩ精度±1%功率100mW描述通用型，工业级标准，ROHSRoHSSMT扩展库"
    ),
}

CAP_CARD = {
    "pid": "43544",
    "code": "C66501",
    "tiers": [[100, 0.0135], [1000, 0.0103]],
    "text": (
        "爆款CL10B104KO8NNNC品牌SAMSUNG(三星)封装0603类目贴片电容(MLCC)编号C66501"
        "容值100nF精度±10%额定电压16V温度系数X7RRoHSSMT扩展库"
    ),
}

CHIP_CARD = {
    "pid": "17264",
    "code": "C16581",
    "tiers": [[5, 1.121], [50, 0.8852]],
    "text": (
        "爆款TP4056-42-ESOP8品牌TOPPOWER(南京拓微)封装ESOP-8类目电池管理编号C16581"
        "芯片类型充电芯片工作电压4V~8V最大充电电流1A"
    ),
}


class CardParseTests(unittest.TestCase):
    def test_resistor_card(self) -> None:
        part = card_to_part(RES_CARD)
        self.assertEqual(part.code, "C2906982")
        self.assertEqual(part.model, "FRC0603F1002TS")
        self.assertEqual(part.brand, "FOJAN(富捷)")
        self.assertEqual(part.package, "0603")
        self.assertEqual(part.category, "电阻")
        self.assertEqual(
            dict(part.attrs).get("阻值"), "10kΩ", "阻值要能被 lcsc_match 读到"
        )
        self.assertEqual(dict(part.attrs).get("精度"), "±1%")
        # 卡片上的「现货 16KK+」是约数，不写进库存
        self.assertEqual(part.stock, 0)
        self.assertEqual(part.url, "https://item.szlcsc.com/3180495.html")
        self.assertIsNone(part.cny_price, "卡片价才是钱，别再制造第二套参考价")

    def test_capacitor_card_keeps_dielectric(self) -> None:
        part = card_to_part(CAP_CARD)
        self.assertEqual(part.category, "电容")
        self.assertEqual(dict(part.attrs).get("容值"), "100nF")
        self.assertEqual(dict(part.attrs).get("耐压"), "16V")
        # 介质必须是 X7R，不能把后面的 RoHS 吃进来
        self.assertEqual(dict(part.attrs).get("温度系数/介质"), "X7R")

    def test_chip_card_without_attrs(self) -> None:
        part = card_to_part(CHIP_CARD)
        self.assertEqual(part.model, "TP4056-42-ESOP8")
        self.assertEqual(part.package, "ESOP-8")
        self.assertEqual(part.category, "其他")
        self.assertEqual(part.attrs, [])

    def test_card_without_code_is_dropped(self) -> None:
        self.assertIsNone(card_to_part({"text": "品牌X封装0603类目贴片电阻"}))
        self.assertIsNone(card_to_part("not a card"))

    def test_duplicate_codes_keep_the_first(self) -> None:
        parts = cards_parts([RES_CARD, dict(RES_CARD, pid="999")])
        self.assertEqual([p.code for p in parts], ["C2906982"])

    def test_category_helper(self) -> None:
        self.assertEqual(card_category("阻值10kΩ"), "电阻")
        self.assertEqual(card_category("容值100nF"), "电容")
        self.assertEqual(card_category("芯片类型充电芯片"), "其他")


class CardTierTests(unittest.TestCase):
    def test_tiers_parse_both_shapes(self) -> None:
        self.assertEqual(
            parse_card_tiers([[100, 0.01], [1000, "￥0.008"]]),
            [(100, 0.01), (1000, 0.008)],
        )
        self.assertEqual(parse_card_tiers([["100+", "￥0.0133"]]), [(100, 0.0133)])

    def test_bad_rows_are_skipped(self) -> None:
        self.assertEqual(
            parse_card_tiers([[0, 0.01], [100, None], ["x", "y"], [1000, 0.008]]),
            [(1000, 0.008)],
        )

    def test_cards_tiers_only_priced_cards(self) -> None:
        self.assertEqual(
            [code for code, _tiers in cards_tiers([RES_CARD, {"code": "C1", "tiers": []}])],
            ["C2906982"],
        )


class CardQuoteTests(unittest.TestCase):
    def test_card_becomes_a_quote(self) -> None:
        (quote,) = card_quotes([RES_CARD], fetched_at="2026-11-23 14:00")
        self.assertEqual(quote.code, "C2906982")
        self.assertTrue(quote.ok)
        self.assertEqual(quote.moq, 100, "起订量就是第一档起点")
        self.assertEqual(quote.source, "search")
        self.assertEqual(quote.url, "https://item.szlcsc.com/3180495.html")
        self.assertEqual(quote.stock, 0)

    def test_duplicate_codes_keep_one_quote(self) -> None:
        quotes = card_quotes([RES_CARD, dict(RES_CARD, pid="999")])
        self.assertEqual(len(quotes), 1)

    def test_card_without_price_is_not_a_quote(self) -> None:
        self.assertEqual(card_quotes([{"code": "C1", "tiers": []}]), [])


class CardMatchTests(unittest.TestCase):
    """卡片解析出来的料要能被同一套等价规则判对。"""

    def test_resistor_card_matches_a_1pct_0603_row(self) -> None:
        spec = spec_from_fields("10K", name="贴片电阻", spec="0603", tolerance="1%")
        self.assertEqual(spec.kind, KIND_RESISTANCE)
        scored = evaluate_part(spec, card_to_part(RES_CARD))
        self.assertTrue(scored.perf_ok)
        self.assertFalse(scored.stock_ok, "卡片没写库存，按没读到处理")

    def test_5pct_card_cannot_cover_1pct_row(self) -> None:
        spec = spec_from_fields("10K", name="贴片电阻", spec="0603", tolerance="1%")
        card = dict(
            RES_CARD,
            text=RES_CARD["text"].replace("精度±1%", "精度±5%"),
        )
        scored = evaluate_part(spec, card_to_part(card))
        self.assertFalse(scored.perf_ok)
        self.assertIn("精度不足", scored.reasons[-1])

    def test_capacitor_card_matches_voltage_and_dielectric(self) -> None:
        spec = spec_from_fields(
            "100nF 0603 16V X7R",
            name="贴片电容",
            spec="0603",
            voltage="16V",
            dielectric="X7R",
        )
        self.assertEqual(spec.kind, KIND_CAPACITANCE)
        scored = evaluate_part(spec, card_to_part(CAP_CARD))
        self.assertTrue(
            scored.perf_ok, f"卡片参数应该够用：{scored.reasons}"
        )

    def test_lower_dielectric_card_is_rejected(self) -> None:
        spec = spec_from_fields(
            "100nF 0603 16V X7R", spec="0603", voltage="16V", dielectric="X7R"
        )
        card = dict(CAP_CARD, text=CAP_CARD["text"].replace("X7R", "Y5V"))
        scored = evaluate_part(spec, card_to_part(card))
        self.assertFalse(scored.perf_ok)
        self.assertIn("介质不符", scored.reasons[-1])


if __name__ == "__main__":
    unittest.main()
