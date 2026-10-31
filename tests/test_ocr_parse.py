try:  # 无头 + 禁弹窗（tests/support.py）：discover 与 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import unittest

from stockloc.ocr import parse_label


class OcrParseTest(unittest.TestCase):
    def test_resistance(self):
        self.assertEqual(parse_label("49.9k")["pn"], "49.9K")
        self.assertEqual(parse_label("330Ω")["pn"], "330R")
        self.assertEqual(parse_label("0.1Ω")["pn"], "0.1R")
        self.assertEqual(parse_label("1KΩ")["pn"], "1K")
        self.assertEqual(parse_label("5.1K")["name"], "贴片电阻")

    def test_capacitance_and_annotations(self):
        result = parse_label("100NF 50V 10%")
        self.assertEqual(result["pn"], "100nF")
        self.assertEqual(result["name"], "贴片电容(MLCC)")
        self.assertEqual(result["voltage"], "50V 10%")
        self.assertEqual(parse_label("4.7uF")["pn"], "4.7uF")

    def test_fuse_and_led(self):
        fuse = parse_label("0.1A")
        self.assertEqual(fuse["pn"], "FUSE-0.1A")
        self.assertEqual(fuse["name"], "一次性保险丝")
        self.assertEqual(parse_label("LED red")["pn"], "LED-RED")

    def test_package_only_is_not_a_part(self):
        result = parse_label("0805")
        self.assertEqual(result["pn"], "")
        self.assertEqual(result["spec"], "0805")

    def test_tolerance_only_is_annotation(self):
        result = parse_label("0603 1%")
        self.assertEqual(result["pn"], "")
        self.assertEqual(result["spec"], "0603")
        self.assertEqual(result["voltage"], "1%")

    def test_trimmer_type(self):
        result = parse_label("蓝白可调电阻 直插 10K")
        self.assertEqual(result["pn"], "10K")
        self.assertEqual(result["name"], "可调电阻 / 电位器")
        self.assertEqual(result["spec"], "直插")
        self.assertEqual(parse_label("可调电阻 10K")["name"], "可调电阻 / 电位器")
        self.assertEqual(
            parse_label("直插电解电容 100uF")["name"], "直插铝电解电容"
        )
        self.assertEqual(parse_label("直插电解电容 100uF")["spec"], "直插")
        self.assertEqual(
            parse_label("直插独石电容 100nF")["name"],
            "直插独石电容(MLCC)",
        )
        self.assertEqual(
            parse_label("插件电感 10uH")["name"], "色环 / 插件电感"
        )

    def test_touch_chip_type(self):
        self.assertEqual(parse_label("触摸芯片 TTP223")["name"], "触摸芯片")

    def test_connector_types(self):
        self.assertEqual(
            parse_label("MX1.25端子 3pin")["name"],
            "胶壳(线对板 / 线对线)",
        )
        self.assertEqual(parse_label("MX1.25端子 1pin")["name"], "胶壳端子")
        self.assertEqual(
            parse_label("MX1.25端子3pin")["name"],
            "胶壳(线对板 / 线对线)",
        )
        self.assertEqual(
            parse_label("MX1.25母座 4Pin")["name"],
            "胶壳(线对板 / 线对线)",
        )
        self.assertEqual(parse_label("SH2.54 2Pin")["name"], "连接器")
        self.assertEqual(
            parse_label("FPC 6pin 卧贴")["name"], "FFC / FPC连接器"
        )
        self.assertEqual(
            parse_label("TypeC 16pin 母口立贴")["name"], "USB连接器"
        )
        self.assertEqual(parse_label("USB转串口 CH340")["name"], "")
        self.assertEqual(
            parse_label("MX1.25端子 胶壳 3pin")["pn"],
            "MX1.25 3Pin 胶壳",
        )
        self.assertEqual(
            parse_label("TypeC 16pin 公口立贴")["pn"],
            "TypeC 16Pin 公口 立贴",
        )
        self.assertEqual(
            parse_label("超短typec母座 长度5.1mm 6Pin")["pn"],
            "TypeC 6Pin 母口 超短 5.1mm",
        )

    def test_inductor_and_bead_type(self):
        result = parse_label("10uH")
        self.assertEqual(result["pn"], "10uH")
        self.assertEqual(result["name"], "贴片电感")
        self.assertEqual(parse_label("10uH 1A")["pn"], "10uH")
        self.assertEqual(parse_label("10uH 1A")["name"], "贴片电感")
        self.assertEqual(parse_label("磁珠 600R")["name"], "磁珠")
        self.assertEqual(parse_label("NTC 10K")["name"], "NTC热敏电阻")
        self.assertEqual(
            parse_label("自恢复保险丝 0.5A")["name"], "自恢复保险丝"
        )
        self.assertEqual(parse_label("DCDC 5V")["name"], "DC-DC电源芯片")

    def test_power_chip_type(self):
        self.assertEqual(
            parse_label("LDO降压 5V")["name"], "线性稳压器(LDO)"
        )
        self.assertEqual(
            parse_label("降压芯片 5V")["name"], "DC-DC电源芯片"
        )

    def test_blank(self):
        self.assertEqual(parse_label("")["pn"], "")


if __name__ == "__main__":
    unittest.main()
