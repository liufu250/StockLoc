try:  # 无头 + 禁弹窗（tests/support.py）：discover 与 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import unittest

from stockloc.bom import (
    NeedRow,
    analyze,
    default_part_name,
    explode,
    group_needs,
    needs_csv,
    part_group,
    pending_sort_key,
    sort_value,
    split_needs,
    value_key,
)
from stockloc.importer import parse_bom_meta, parse_bom_text
from stockloc.store import Slot, cell_label, fmt_qty


def mk_slot(box, row, col, qty, pn="X", cols=8, spec=""):
    return Slot(
        box_id=1, box=box, cols=cols, blocks=1, row=row, col=col, pn=pn, qty=qty,
        spec=spec,
    )


class ExplodeTest(unittest.TestCase):
    def test_single_level(self):
        children = {"A": [("B", 2), ("C", 3)]}
        needs, warnings = explode("A", 2, children)
        self.assertEqual(needs, {"B": 4.0, "C": 6.0})
        self.assertEqual(warnings, [])

    def test_multi_level(self):
        children = {"A": [("B", 2)], "B": [("C", 3)]}
        needs, _ = explode("A", 1, children)
        self.assertEqual(needs, {"C": 6.0})

    def test_cycle_is_reported(self):
        children = {"A": [("B", 1)], "B": [("A", 1)]}
        needs, warnings = explode("A", 1, children)
        self.assertEqual(needs, {})
        self.assertTrue(any("循环" in w for w in warnings))

    def test_zero_quantity_is_skipped(self):
        children = {"A": [("B", 0)]}
        needs, warnings = explode("A", 1, children)
        self.assertEqual(needs, {})
        self.assertTrue(warnings)


class AnalyzeTest(unittest.TestCase):
    def test_shortage_and_locations(self):
        children = {"P": [("R1", 3)]}
        parts = {"R1": {"name": "电阻", "unit": "个"}}
        stock = {"R1": 4}
        locations = {"R1": [mk_slot("B盒", 0, 2, 3), mk_slot("A盒", 1, 1, 1)]}

        result = analyze("P", 2, children, parts, stock, locations)

        self.assertEqual(len(result.needs), 1)
        row = result.needs[0]
        self.assertEqual(row.need, 6)
        self.assertEqual(row.shortage, 2)
        self.assertEqual(row.status, "缺料")
        self.assertEqual(result.shortage_lines, 1)
        self.assertIn("A盒", row.locations)
        self.assertIn("B盒", row.locations)

    def test_uncounted_is_not_shortage(self):
        children = {"P": [("R1", 5)]}
        result = analyze(
            "P", 1, children, {"R1": {"name": "", "unit": ""}}, {},
            {"R1": [mk_slot("A盒", 0, 0, None)]}, uncounted={"R1"},
        )
        row = result.needs[0]
        self.assertEqual(row.status, "")
        self.assertEqual(result.shortage_lines, 0)
        self.assertEqual(result.uncounted_lines, 1)
        self.assertIsNone(result.ready_rate)

    def test_missing_part_is_warned(self):
        result = analyze("P", 1, {"P": [("X", 1)]}, {}, {}, {})
        self.assertTrue(any("未建档" in w for w in result.warnings))
        self.assertEqual(result.needs[0].status, "缺料")


class PackageMatchTest(unittest.TestCase):
    def setUp(self):
        self.parts = {"10K": {"name": "贴片电阻", "unit": "个"}}
        self.stock = {"10K": 15}
        self.locations = {
            "10K": [
                mk_slot("A盒", 0, 0, 5, pn="10K", spec="0603"),
                mk_slot("A盒", 0, 1, 10, pn="10K", spec="0805"),
            ]
        }

    def test_package_specific_match(self):
        result = analyze(
            "P", 1, {"P": [("10K-0603", 6)]}, self.parts, self.stock, self.locations
        )
        row = result.needs[0]
        self.assertEqual(row.pn, "10K-0603")
        self.assertEqual(row.part_pn, "10K")
        self.assertEqual(row.stock, 5)
        self.assertEqual(row.shortage, 1)
        self.assertIn("A盒 1×5", row.locations)

    def test_package_mismatch_is_reported(self):
        result = analyze(
            "P", 1, {"P": [("10K-1206", 1)]}, self.parts, self.stock, self.locations
        )
        row = result.needs[0]
        self.assertEqual(row.stock, 0)
        self.assertEqual(row.status, "缺料")
        self.assertTrue(any("封装" in w for w in result.warnings))

    def test_plain_pn_merges_packages_and_warns(self):
        result = analyze(
            "P", 1, {"P": [("10K", 1)]}, self.parts, self.stock, self.locations
        )
        self.assertEqual(result.needs[0].stock, 15)
        self.assertTrue(any("未注明封装" in w for w in result.warnings))

    def test_exact_pn_wins_over_suffix(self):
        parts = dict(self.parts, **{"10K-0603": {"name": "特殊料号", "unit": "个"}})
        stock = dict(self.stock, **{"10K-0603": 99})
        locations = dict(
            self.locations,
            **{"10K-0603": [mk_slot("B盒", 0, 0, 99, pn="10K-0603")]},
        )
        result = analyze(
            "P", 1, {"P": [("10K-0603", 1)]}, parts, stock, locations
        )
        self.assertEqual(result.needs[0].stock, 99)
        self.assertEqual(result.needs[0].name, "特殊料号")

    def test_non_passive_suffix_is_not_split(self):
        result = analyze("P", 1, {"P": [("ABC-0603", 1)]}, {}, {}, {})
        self.assertEqual(result.needs[0].pn, "ABC-0603")
        self.assertEqual(result.needs[0].part_pn, "ABC-0603")

    def test_unicode_value_suffix_is_split(self):
        # 10µF-0402 / 20mΩ-1206 的封装必须拆出来，否则整行永远匹配不到库存。
        result = analyze(
            "P",
            1,
            {"P": [("10µF-0402", 2), ("20mΩ-1206", 1), ("1kΩ-0402", 3)]},
            {},
            {},
            {},
        )
        rows = {row.pn: row for row in result.needs}
        self.assertEqual(rows["10µF-0402"].part_pn, "10µF")
        self.assertEqual(rows["20mΩ-1206"].part_pn, "20mΩ")
        self.assertEqual(rows["1kΩ-0402"].part_pn, "1kΩ")

    def test_value_alias_finds_stock_spelling(self):
        # BOM 写 10µF-0402，库存存 10uF，按同值同封装落到 10uF 上。
        parts = {"10uF": {"name": "MLCC", "unit": "个"}}
        locations = {"10uF": [mk_slot("A盒", 0, 0, 5000, pn="10uF", spec="0402")]}
        result = analyze("P", 1, {"P": [("10µF-0402", 2)]}, parts, {"10uF": 5000}, locations)
        row = result.needs[0]
        self.assertEqual(row.pn, "10µF-0402")  # 显示仍用 BOM 写法
        self.assertEqual(row.part_pn, "10uF")
        self.assertEqual(row.stock, 5000)
        self.assertEqual(row.status, "齐套")

    def test_value_alias_needs_same_package(self):
        parts = {"10uF": {"name": "MLCC", "unit": "个"}}
        locations = {"10uF": [mk_slot("A盒", 0, 0, 5000, pn="10uF", spec="0603")]}
        result = analyze("P", 1, {"P": [("10µF-0402", 2)]}, parts, {"10uF": 5000}, locations)
        row = result.needs[0]
        self.assertEqual(row.part_pn, "10uF")
        self.assertEqual(row.stock, 0)
        self.assertEqual(row.status, "缺料")

    def test_value_alias_is_not_guessed_when_ambiguous(self):
        parts = {
            "0.02R": {"name": "采样电阻", "unit": "个"},
            "20mR-2512": {"name": "采样电阻", "unit": "个"},
        }
        result = analyze(
            "P", 1, {"P": [("20mΩ-1206", 1)]}, parts, {}, {}
        )
        self.assertEqual(result.needs[0].part_pn, "20mΩ")

    def test_frequency_value_stays_out_of_resistors(self):
        # 24MHz 曾被当成 24MΩ 电阻：分组、排序、默认名称都不能错。
        result = analyze(
            "P",
            1,
            {"P": [("24MHz", 1), ("32.768KHz", 1)]},
            {},
            {},
            {},
        )
        for row in result.needs:
            self.assertEqual(row.group, "其他")
            self.assertEqual(row.name, "无源晶振")
            self.assertIsNone(row.sort_value)

    def test_stale_resistor_name_is_healed_for_crystal(self):
        # 档案把 24MHz 误建成“贴片电阻”时，显示按型号纠正，但不能把有源晶振改掉。
        parts = {"24MHz": {"name": "贴片电阻", "unit": "个"}}
        row = analyze("P", 1, {"P": [("24MHz", 1)]}, parts, {}, {}).needs[0]
        self.assertEqual(row.name, "无源晶振")
        self.assertEqual(row.group, "其他")

        parts = {"24MHz": {"name": "有源晶振", "unit": "个"}}
        row = analyze("P", 1, {"P": [("24MHz", 1)]}, parts, {}, {}).needs[0]
        self.assertEqual(row.name, "有源晶振")


class ValueParseTest(unittest.TestCase):
    def test_resistance_requires_whole_value(self):
        self.assertAlmostEqual(sort_value("20mΩ", "电阻"), 0.02)
        self.assertAlmostEqual(sort_value("20mR", "电阻"), 0.02)
        self.assertAlmostEqual(sort_value("0.02R", "电阻"), 0.02)
        self.assertAlmostEqual(sort_value("4K7", "电阻"), 4700)
        self.assertAlmostEqual(sort_value("1K5R", "电阻"), 1500)
        self.assertAlmostEqual(sort_value("100kΩ", "电阻"), 100000)
        self.assertIsNone(sort_value("24MHz", "电阻"))
        self.assertIsNone(sort_value("32.768KHz", "电阻"))
        self.assertIsNone(sort_value("4.7uH", "电阻"))

    def test_capacitance_requires_whole_value(self):
        self.assertAlmostEqual(sort_value("10µF", "电容"), 10e-6)
        self.assertAlmostEqual(sort_value("10uF", "电容"), 10e-6)
        self.assertAlmostEqual(sort_value("100nF", "电容"), 100e-9)
        self.assertIsNone(sort_value("4.7uH", "电容"))

    def test_value_key_matches_spelling_variants(self):
        self.assertEqual(value_key("10µF"), value_key("10uF"))
        self.assertEqual(value_key("10uF"), value_key("10000nF"))
        self.assertEqual(value_key("1kΩ-0402"), value_key("1K"))
        self.assertEqual(value_key("20mΩ"), value_key("0.02R"))
        self.assertNotEqual(value_key("20mΩ"), value_key("20M"))
        self.assertIsNone(value_key("24MHz"))
        self.assertIsNone(value_key("4.7uH"))


class GroupSortTest(unittest.TestCase):
    def test_part_groups(self):
        self.assertEqual(part_group("10K-0603", "贴片电阻"), "电阻")
        self.assertEqual(part_group("100nF-0805", "MLCC"), "电容")
        self.assertEqual(part_group("IC-STM32F103C8", "芯片"), "芯片")
        self.assertEqual(part_group("USB-C-16P", "连接器"), "连接器")
        self.assertEqual(part_group("FUSE-0.1A", "保险丝"), "其他")
        self.assertEqual(part_group("100R-0805", ""), "电阻")
        self.assertEqual(part_group("100nF-1206", ""), "电容")
        self.assertEqual(part_group("0805L005/60XR", ""), "其他")

    def test_default_names(self):
        self.assertEqual(default_part_name("1.2R-1206"), "贴片电阻")
        self.assertEqual(default_part_name("100nF-0805"), "MLCC")
        self.assertEqual(default_part_name("USB-C-16P"), "连接器")
        self.assertEqual(default_part_name("STM32F103C8T6"), "单片机(MCU / MPU / SOC)")
        self.assertEqual(default_part_name("HT7533-3V_C5296738"), "线性稳压器(LDO)")

    def test_analyze_fills_unknown_name_from_model(self):
        result = analyze("P", 1, {"P": [("W25Q64JVSSIQ", 1)]}, {}, {}, {})
        self.assertEqual(result.needs[0].name, "NOR FLASH")
        self.assertEqual(result.needs[0].group, "芯片")

    def test_analyze_replaces_other_with_model_name(self):
        parts = {"AMS1117-3.3": {"name": "其他", "unit": ""}}
        result = analyze("P", 1, {"P": [("AMS1117-3.3", 1)]}, parts, {}, {})
        self.assertEqual(result.needs[0].name, "线性稳压器(LDO)")

    def test_analyze_keeps_other_for_unrecognized_model(self):
        parts = {"XYZ-1": {"name": "其他", "unit": ""}}
        result = analyze("P", 1, {"P": [("XYZ-1", 1)]}, parts, {}, {})
        self.assertEqual(result.needs[0].name, "其他")

    def test_resistors_sort_by_value(self):
        children = {
            "P": [
                ("100K-0603", 1),
                ("10K-0603", 1),
                ("1K-0603", 1),
                ("0R-0603", 1),
                ("100nF-0603", 1),
            ]
        }
        result = analyze("P", 1, children, {}, {}, {})
        groups = group_needs(result.needs)
        self.assertEqual([group for group, _ in groups], ["电阻", "电容"])
        self.assertEqual(
            [row.pn for row in groups[0][1]],
            ["0R-0603", "1K-0603", "10K-0603", "100K-0603"],
        )

    def test_passive_sort_by_package_then_value(self):
        children = {
            "P": [
                ("10K-0603", 1),
                ("1K-0805", 1),
                ("2K-0603", 1),
                ("100R-1206", 1),
                ("100nF-0805", 1),
                ("1nF-0603", 1),
            ]
        }
        result = analyze("P", 1, children, {}, {}, {})
        groups = dict(group_needs(result.needs))
        self.assertEqual(
            [row.pn for row in groups["电阻"]],
            ["2K-0603", "10K-0603", "1K-0805", "100R-1206"],
        )
        self.assertEqual(
            [row.pn for row in groups["电容"]],
            ["1nF-0603", "100nF-0805"],
        )

    def test_pending_sort(self):
        pns = [
            "USB-C-16P",
            "100nF-0805",
            "10K-0603",
            "1K-0805",
            "2K-0603",
            "ABC-0603",
        ]
        self.assertEqual(
            sorted(pns, key=pending_sort_key),
            ["2K-0603", "10K-0603", "1K-0805", "100nF-0805", "USB-C-16P", "ABC-0603"],
        )

    def test_group_order(self):
        children = {
            "P": [
                ("USB-C-16P", 1),
                ("IC-STM32F103C8", 1),
                ("FUSE-0.1A", 1),
                ("10K-0603", 1),
                ("100nF-0603", 1),
            ]
        }
        result = analyze("P", 1, children, {}, {}, {})
        self.assertEqual(
            [group for group, _ in group_needs(result.needs)],
            ["电阻", "电容", "芯片", "连接器", "其他"],
        )


class SplitNeedsTest(unittest.TestCase):
    @staticmethod
    def row(pn: str, locations: str, counted: bool, stock: float) -> NeedRow:
        return NeedRow(
            pn=pn, name="", unit="", need=1, stock=stock, shortage=0,
            locations=locations, counted=counted,
        )

    def test_split_matched_and_buy(self):
        unknown = self.row("10K-0603", "A盒 1 ?", counted=False, stock=0)
        empty = self.row("1K-0603", "A盒 2 ?", counted=True, stock=0)
        missing = self.row("100nF-0603", "", counted=True, stock=0)
        matched, buy = split_needs([unknown, empty, missing])
        self.assertEqual(matched, [unknown])
        self.assertEqual(buy, [empty, missing])


class ImportTest(unittest.TestCase):
    def test_three_columns(self):
        rows, errors = parse_bom_text("父件,子件,用量\nP,R1,4\nP,R2,2\n")
        self.assertEqual(rows, [("P", "R1", 4.0), ("P", "R2", 2.0)])
        self.assertEqual(errors, [])

    def test_two_columns_with_default_parent(self):
        rows, _ = parse_bom_text("R1,4\nR2 2", default_parent="P")
        self.assertEqual(rows, [("P", "R1", 4.0), ("P", "R2", 2.0)])

    def test_two_columns_without_number(self):
        rows, _ = parse_bom_text("P,R1")
        self.assertEqual(rows, [("P", "R1", 1.0)])

    def test_bad_quantity_is_reported(self):
        rows, errors = parse_bom_text("P,R1,abc")
        self.assertEqual(rows, [])
        self.assertEqual(len(errors), 1)

    def test_tab_separated(self):
        rows, _ = parse_bom_text("P\tR1\t3")
        self.assertEqual(rows, [("P", "R1", 3.0)])

    def test_metadata_columns(self):
        rows, meta, errors = parse_bom_meta(
            "P,1.2R-1206,2,贴片电阻,1206,50V,C0G,±1%,C25804,"
            "https://item.taobao.com/item.htm?id=1,不贴\n"
            "P,1.2R-1206,1,,1206,,,,\n"
        )
        self.assertEqual(rows, [("P", "1.2R-1206", 2.0), ("P", "1.2R-1206", 1.0)])
        self.assertEqual(errors, [])
        self.assertEqual(
            meta["1.2R-1206"],
            {
                "name": "贴片电阻",
                "package": "1206",
                "voltage": "50V",
                "dielectric": "C0G",
                "tolerance": "±1%",
                "lcsc": "C25804",
                "link": "https://item.taobao.com/item.htm?id=1",
                "note": "不贴",
            },
        )


class MiscTest(unittest.TestCase):
    def test_cell_label(self):
        self.assertEqual(cell_label(0, 0, 8), "1")
        self.assertEqual(cell_label(6, 7, 8), "56")
        self.assertEqual(cell_label(0, 25, 26), "26")

    def test_two_block_numbering(self):
        # 56 格盒：中间分两区，每区 4 列 × 7 行
        self.assertEqual(cell_label(0, 0, 8, 2), "1-1")
        self.assertEqual(cell_label(0, 3, 8, 2), "1-4")
        self.assertEqual(cell_label(0, 4, 8, 2), "2-1")
        self.assertEqual(cell_label(1, 0, 8, 2), "1-5")
        self.assertEqual(cell_label(6, 7, 8, 2), "2-28")

    def test_fmt_qty(self):
        self.assertEqual(fmt_qty(3.0), "3")
        self.assertEqual(fmt_qty(3.5), "3.5")
        self.assertEqual(fmt_qty(None), "")

    def test_csv_has_two_sections(self):
        result = analyze("P", 1, {"P": [("R1", 1)]}, {}, {}, {})
        text = needs_csv(result)
        self.assertIn("分组,料号,名称,需求", text)
        self.assertIn("# 已匹配", text)
        self.assertIn("# 需要采购", text)
        self.assertNotIn("# 拣货单", text)


class CategoryTest(unittest.TestCase):
    def test_jlc_category(self):
        from stockloc.ui.label import display_pn, jlc_category

        self.assertEqual(jlc_category("贴片电阻 10kΩ", "10K"), "电阻")
        self.assertEqual(jlc_category("热敏电阻 NTC 10K", "NTC-10K"), "热敏电阻")
        self.assertEqual(jlc_category("贴片电容 100nF", "100nF"), "电容")
        self.assertEqual(jlc_category("铝电解电容 100uF", "100uF"), "铝电解电容")
        self.assertEqual(jlc_category("薄膜电容 100nF", "100nF"), "薄膜电容")
        self.assertEqual(jlc_category("主控 MCU STM32F103C8T6", "IC-STM32F103C8"), "单片机")
        self.assertEqual(jlc_category("USB 转串口 CH340C", "IC-CH340C"), "接口芯片")
        self.assertEqual(jlc_category("发光二极管 红", "LED-RED"), "光电器件")
        self.assertEqual(jlc_category("贴片保险丝 0.1A", "FUSE-0.1A"), "保险丝")
        self.assertEqual(jlc_category("N-MOS AO3400", "MOS-AO3400"), "MOS")
        self.assertEqual(jlc_category("触摸芯片 TTP223", "TTP223"), "触摸芯片")
        self.assertEqual(jlc_category("Type-C 母座 16P", "USB-C-16P"), "连接器")
        self.assertEqual(jlc_category("MLCC", "100nF"), "电容")
        self.assertEqual(jlc_category("LED", "LED-RED"), "光电器件")
        self.assertEqual(jlc_category("芯片", "IC-CH340C"), "集成电路")
        self.assertEqual(jlc_category("MCU", "IC-STM32F103C8"), "单片机")
        self.assertEqual(
            jlc_category("LDO 线性稳压器 AMS1117", "IC-AMS1117"), "LDO"
        )
        self.assertEqual(
            jlc_category("DC-DC 降压芯片 MP1584", "IC-MP1584"), "DC-DC"
        )
        self.assertEqual(
            jlc_category("红外二极管 IR333", "IR-333"), "红外二极管"
        )
        self.assertEqual(jlc_category("", "IRLED-333"), "红外二极管")
        self.assertEqual(
            jlc_category("肖特基二极管 SS34", "SS34"), "肖特基二极管"
        )
        self.assertEqual(
            jlc_category("快恢复二极管 FR107", "FR107"), "快恢复二极管"
        )
        self.assertEqual(jlc_category("TVS 二极管", "SMAJ5.0A"), "TVS")
        self.assertEqual(jlc_category("整流桥 MB10F", "MB10F"), "整流桥")
        self.assertEqual(jlc_category("运放 LM358", "LM358"), "运放")
        self.assertEqual(jlc_category("比较器 LM393", "LM393"), "比较器")
        self.assertEqual(jlc_category("存储器 EEPROM", "24C02"), "存储器")
        self.assertEqual(jlc_category("射频模块 蓝牙", "HC-05"), "射频芯片")
        self.assertEqual(jlc_category("温度传感器", "DS18B20"), "传感器")
        self.assertEqual(jlc_category("蜂鸣器 5V", "BUZZER-5V"), "蜂鸣器")
        self.assertEqual(jlc_category("晶振 8MHz", "8M"), "晶振")
        self.assertEqual(jlc_category("磁珠 600Ω", "600R"), "磁珠")
        self.assertEqual(display_pn("IC-STM32F103C8"), "STM32F103C8")
        self.assertEqual(display_pn("1.2R"), "1.2Ω")
        self.assertEqual(display_pn("51R"), "51Ω")
        self.assertEqual(display_pn("0R"), "0Ω")
        self.assertEqual(display_pn("1.2R-1206"), "1.2Ω-1206")
        self.assertEqual(display_pn("10K-0603"), "10K-0603")

    def test_lcsc_catalog_size(self):
        from stockloc.categories import CATEGORY_GROUPS, NAME_PRESETS

        self.assertEqual(len(CATEGORY_GROUPS), 33)
        self.assertEqual(len(NAME_PRESETS), 454)

    def test_picker_nav_groups_cover_all_majors(self):
        from stockloc.categories import CATEGORY_GROUPS
        from stockloc.ui.category_picker import NAV_GROUPS

        covered = [major for _title, majors in NAV_GROUPS for major in majors]
        self.assertEqual(
            sorted(covered),
            sorted(major for major, _leaves in CATEGORY_GROUPS),
        )

    def test_lcsc_major_minor(self):
        from stockloc.categories import category_text, split_category

        self.assertEqual(
            split_category("直插可调电阻"),
            ("电阻", "可调电阻 / 电位器"),
        )
        self.assertEqual(
            split_category("触摸芯片"),
            ("传感器", "触摸芯片"),
        )
        self.assertEqual(
            split_category("DCDC"),
            ("电源管理", "DC-DC电源芯片"),
        )
        self.assertEqual(
            split_category("MLCC"), ("电容", "贴片电容(MLCC)")
        )
        self.assertEqual(
            split_category("NTC热敏电阻"),
            ("传感器", "NTC热敏电阻"),
        )
        self.assertEqual(
            split_category("压敏电阻"),
            ("TVS / 保险丝 / 板级保护", "压敏电阻"),
        )
        self.assertEqual(
            split_category("EEPROM"), ("存储器", "EEPROM")
        )
        self.assertEqual(
            split_category("数字隔离器"),
            ("信号隔离器件", "数字隔离器"),
        )
        # 旧泛称能确定大类时归到正确大类，但不硬塞具体小类。
        self.assertEqual(
            split_category("连接器"), ("连接器", "连接器")
        )
        self.assertEqual(split_category("母座"), ("连接器", "母座"))
        self.assertEqual(
            split_category("存储芯片"), ("存储器", "存储芯片")
        )
        self.assertEqual(
            split_category("热敏电阻"), ("传感器", "热敏电阻")
        )
        # 分不清的旧泛称不硬猜，留在“其他”让用户确认。
        self.assertEqual(
            split_category("驱动芯片"), ("其他", "驱动芯片")
        )
        self.assertEqual(category_text("贴片电阻"), "电阻 › 贴片电阻")

    def test_name_presets(self):
        from stockloc.dialogs import guess_name_preset

        self.assertEqual(guess_name_preset("DC-DC 降压芯片"), "DC-DC电源芯片")
        self.assertEqual(guess_name_preset("LDO 线性稳压器"), "线性稳压器(LDO)")
        self.assertEqual(
            guess_name_preset("红外接收头"), "红外遥控接收头(IRM)"
        )
        self.assertEqual(guess_name_preset("肖特基二极管 SS34"), "肖特基二极管")
        self.assertEqual(
            guess_name_preset("USB 转串口 CH340C"), "USB转换芯片"
        )
        self.assertEqual(guess_name_preset("驱动芯片"), "其他")
        self.assertEqual(guess_name_preset("N-MOS AO3400"), "场效应管(MOSFET)")
        self.assertEqual(guess_name_preset("热敏电阻 NTC"), "NTC热敏电阻")
        self.assertEqual(guess_name_preset("温度传感器"), "温度传感器")
        self.assertEqual(guess_name_preset("触摸芯片 TTP223"), "触摸芯片")
        self.assertEqual(
            guess_name_preset("直插可调电阻"), "可调电阻 / 电位器"
        )
        self.assertEqual(guess_name_preset("蜂鸣器 5V"), "蜂鸣器")
        self.assertEqual(
            guess_name_preset("直插铝电解电容 100uF"), "直插铝电解电容"
        )
        self.assertEqual(guess_name_preset("电解电容 100uF"), "其他")
        self.assertEqual(part_group("XYZ123", "DCDC"), "芯片")
        self.assertEqual(part_group("XYZ123", "运放"), "芯片")
        self.assertEqual(part_group("XYZ123", "存储器"), "芯片")
        self.assertEqual(part_group("XYZ123", "稳压二极管"), "其他")
        self.assertEqual(part_group("XYZ123", "射频连接器"), "连接器")

    def test_label_tag(self):
        from stockloc.ui.label import label_tag

        slot = Slot(
            box_id=1, box="盒", cols=8, blocks=1, row=0, col=0,
            pn="10K", qty=None, name="贴片电阻 10kΩ", spec="0603",
        )
        self.assertEqual(label_tag(slot), "贴片电阻")
        slot = Slot(
            box_id=1, box="盒", cols=8, blocks=1, row=0, col=0,
            pn="HX1838", qty=None, name="红外二极管",
        )
        self.assertEqual(label_tag(slot), "红外")
        slot = Slot(
            box_id=1, box="盒", cols=8, blocks=1, row=0, col=0,
            pn="SS34", qty=None, name="肖特基二极管",
        )
        self.assertEqual(label_tag(slot), "肖特基")
        slot = Slot(
            box_id=1, box="盒", cols=8, blocks=1, row=0, col=0,
            pn="IC-AMS1117", qty=None, name="LDO 线性稳压器",
        )
        self.assertEqual(label_tag(slot), "LDO")
        slot = Slot(
            box_id=1, box="盒", cols=8, blocks=1, row=0, col=0,
            pn="IC-MP1584", qty=None, name="DC-DC 降压芯片",
        )
        self.assertEqual(label_tag(slot), "DCDC")
        slot = Slot(
            box_id=1, box="盒", cols=8, blocks=1, row=0, col=0,
            pn="TTP223", qty=None, name="触摸芯片",
        )
        self.assertEqual(label_tag(slot), "TOUCH")
        slot = Slot(
            box_id=1, box="盒", cols=8, blocks=1, row=0, col=0,
            pn="100nF", qty=None, name="薄膜电容",
        )
        self.assertEqual(label_tag(slot), "FILM")
        slot = Slot(
            box_id=1, box="盒", cols=8, blocks=1, row=0, col=0,
            pn="NTC-10K", qty=None, name="热敏电阻",
        )
        self.assertEqual(label_tag(slot), "NTC")
        slot = Slot(
            box_id=1, box="盒", cols=8, blocks=1, row=0, col=0,
            pn="LM358", qty=None, name="运放",
        )
        self.assertEqual(label_tag(slot), "OPAMP")
        slot = Slot(
            box_id=1, box="盒", cols=8, blocks=1, row=0, col=0,
            pn="SMAJ5.0A", qty=None, name="TVS",
        )
        self.assertEqual(label_tag(slot), "TVS")
        slot = Slot(
            box_id=1, box="盒", cols=8, blocks=1, row=0, col=0,
            pn="MB10F", qty=None, name="整流桥",
        )
        self.assertEqual(label_tag(slot), "BRIDGE")
        slot = Slot(
            box_id=1, box="盒", cols=8, blocks=1, row=0, col=0,
            pn="DS18B20", qty=None, name="温度传感器",
        )
        self.assertEqual(label_tag(slot), "SENSOR")

    def test_tspl_payload(self):
        from stockloc.ui.printer_hprt import tspl_payload

        raster = b"\xff" * (20 * 120)
        data = tspl_payload(20, 15, 203, 2, 2, raster, 20, 120)
        self.assertTrue(data.startswith(b"SIZE 20 mm,15 mm\r\n"))
        self.assertIn(b"GAP 2 mm,0 mm", data)
        self.assertIn(b"BITMAP 0,0,20,120,0,", data)
        self.assertTrue(data.endswith(b"PRINT 2,1\r\n"))


if __name__ == "__main__":
    unittest.main()
