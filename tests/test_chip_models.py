"""型号/立创类目 → 小类的固定规则测试（不联网）。"""

from __future__ import annotations

import re
import unittest

from stockloc.categories import MINOR_TO_MAJOR, canonical_minor
from stockloc.chip_models import (
    _CATEGORY_RULES,
    _MODEL_RULES,
    guess_minor,
    minor_from_category,
    normalize_model,
    same_model,
)


class RuleTableTest(unittest.TestCase):
    def test_every_rule_compiles(self):
        for pattern, _minor in _MODEL_RULES:
            re.compile(pattern)

    def test_every_emitted_minor_exists(self):
        minors = {minor for _pattern, minor in _MODEL_RULES}
        minors |= {minor for _words, minor in _CATEGORY_RULES}
        bogus = sorted(m for m in minors if m not in MINOR_TO_MAJOR)
        self.assertEqual(bogus, [], f"这些小类不在目录里，会退化成“其他”：{bogus}")


class ModelGuessTest(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(normalize_model("ht7533-3v_c5296738"), "HT7533-3V")
        self.assertEqual(normalize_model("  w25q64jvssiq "), "W25Q64JVSSIQ")
        self.assertEqual(normalize_model(""), "")

    def test_same_model(self):
        self.assertTrue(same_model("HT7533-3V", "ht7533-3v_C5296738"))
        self.assertTrue(same_model("W25Q64JV", "W25Q64JVSSIQ"))
        self.assertFalse(same_model("W25Q64", "W25Q128"))
        self.assertFalse(same_model("", ""))

    def test_real_inventory_models(self):
        cases = {
            "HT7533-3V_C5296738": "线性稳压器(LDO)",
            "AMS1117-3.3": "线性稳压器(LDO)",
            "TPS5430DDAR": "DC-DC电源芯片",
            "TP4056": "电池管理",
            "PAM8302AASCR": "音频功率放大器",
            "LM358DR": "运算放大器",
            "LM393DR": "比较器",
            "W25Q64JVSSIQ": "NOR FLASH",
            "W9825G6KH-6": "同步动态随机存取内存(SDRAM)",
            "STM32F103C8T6": "单片机(MCU / MPU / SOC)",
            "CH340C": "USB转换芯片",
            "MCP4725A0T-E/CH": "数模转换芯片DAC",
            "ADS1115IDGSR": "模数转换芯片ADC",
            "SRV05-4_C7420376": "静电和浪涌保护(TVS / ESD)",
            "ASDM100R045NQ-R": "场效应管(MOSFET)",
            "SS8050": "三极管(BJT)",
            "SS34": "肖特基二极管",
            "1N4148W": "通用二极管",
            "SDNT2012X104F3950FTF": "NTC热敏电阻",
            "BLM21PG221SN1D": "磁珠",
            "4.7uH": "贴片电感",
            "TS3320A": "轻触开关",
            "XL-2020RGBC-2812B": "RGB LED(内置IC)",
            "NE555P": "555定时器 / 计时器",
            "typeC5.0": "USB连接器",
            "1.0T-2P-WT": "胶壳(线对板 / 线对线)",
        }
        for model, minor in cases.items():
            with self.subTest(model=model):
                self.assertEqual(guess_minor(model), minor)

    def test_frequency_models_are_crystals(self):
        # 24MHz / 32.768KHz 这类纯频率值是晶振；GHz 多半是射频/天线，不认。
        for model in ("24MHz", "32.768KHz", "12MHZ", "16MHz"):
            with self.subTest(model=model):
                self.assertEqual(guess_minor(model), "无源晶振")
        self.assertEqual(guess_minor("2.4GHz"), "")

    def test_unknown_stays_unknown(self):
        for text in ("", "焊接导线", "doBT蓝牙天线", "10k-0603", "100nF-0805", "74HC595D"):
            with self.subTest(text=text):
                self.assertEqual(guess_minor(text), "")


class CategoryRuleTest(unittest.TestCase):
    def test_lcsc_categories(self):
        cases = [
            (("MOSFETs", "Transistors"), "场效应管(MOSFET)"),
            (
                ("Voltage Regulators - Linear, Low Drop Out (LDO) Regulators",),
                "线性稳压器(LDO)",
            ),
            (("Tactile Switches", "Switches"), "轻触开关"),
            (("NTC Thermistors", "Sensors"), "NTC热敏电阻"),
            (("Audio Power Amplifiers", "Amplifiers"), "音频功率放大器"),
            (("NOR FLASH", "Memory"), "NOR FLASH"),
            (
                ("Static Electricity and Surge Protection (TVS / ESD)",),
                "静电和浪涌保护(TVS / ESD)",
            ),
            (("RGB LED(内置IC)", "Optoelectronics"), "RGB LED(内置IC)"),
            (("Crystals", "Passive Components"), "无源晶振"),
            (("Crystal Oscillators",), "有源晶振"),
        ]
        for texts, minor in cases:
            with self.subTest(texts=texts):
                self.assertEqual(minor_from_category(*texts), minor)

    def test_vague_text_stays_unknown(self):
        for text in ("", "Connectors", "Capacitors", "其他"):
            with self.subTest(text=text):
                self.assertEqual(minor_from_category(text), "")


class CanonicalMinorTest(unittest.TestCase):
    def test_chip_models_flow_through_canonical_minor(self):
        self.assertEqual(canonical_minor("HT7533-3V_C5296738"), "线性稳压器(LDO)")
        self.assertEqual(canonical_minor("W25Q64JVSSIQ"), "NOR FLASH")
        self.assertEqual(canonical_minor("typeC5.0"), "USB连接器")

    def test_chinese_keywords_still_win(self):
        self.assertEqual(canonical_minor("贴片电阻"), "贴片电阻")
        self.assertEqual(canonical_minor("发光二极管 / LED"), "发光二极管 / LED")
        self.assertEqual(canonical_minor("焊接导线"), "焊接导线")


if __name__ == "__main__":
    unittest.main()
