"""离线解析订单文本：拆行、识别字段、把同值同封装的重复行合并。"""

from __future__ import annotations

import unittest

from stockloc.order_parse import describe, parse_order_text


def _fields(row: list) -> dict:
    keys = (
        "pn",
        "name",
        "package",
        "qty",
        "voltage",
        "dielectric",
        "tolerance",
        "lcsc",
        "link",
        "note",
    )
    return dict(zip(keys, row))


def _rows(text: str) -> list[dict]:
    rows, _skipped, _merged = parse_order_text(text)
    return [_fields(row) for row in rows]


class OrderParseTest(unittest.TestCase):
    def test_lcsc_line(self) -> None:
        row = _rows("C25804  10kΩ  0603  1%  100只")[0]
        self.assertEqual(row["pn"], "10kΩ")
        self.assertEqual(row["name"], "贴片电阻")
        self.assertEqual(row["package"], "0603")
        self.assertEqual(row["qty"], 100)
        self.assertEqual(row["tolerance"], "±1%")
        self.assertEqual(row["lcsc"], "C25804")

    def test_passive_with_voltage_and_dielectric(self) -> None:
        row = _rows("100nF 贴片电容 50V X7R ±10% 0603 200只")[0]
        self.assertEqual(row["pn"], "100nF")
        self.assertEqual(row["name"], "贴片电容(MLCC)")
        self.assertEqual(row["voltage"], "50V")
        self.assertEqual(row["dielectric"], "X7R")
        self.assertEqual(row["tolerance"], "±10%")
        self.assertEqual(row["qty"], 200)

    def test_chip_with_link(self) -> None:
        row = _rows(
            "AMS1117-3.3 线性稳压器 SOT-223 3.3V 40个"
        )[0]
        self.assertEqual(row["pn"], "AMS1117-3.3")
        self.assertEqual(row["package"], "SOT-223")
        self.assertEqual(row["voltage"], "3.3V")
        self.assertEqual(row["qty"], 40)

        row = _rows(
            "ESP32-C3-MINI-1 无线模块 SMD 2只 "
            "https://item.taobao.com/item.htm?id=684512300912"
        )[0]
        self.assertEqual(row["pn"], "ESP32-C3-MINI-1")
        self.assertEqual(row["package"], "SMD")
        self.assertEqual(row["qty"], 2)
        self.assertEqual(
            row["link"], "https://item.taobao.com/item.htm?id=684512300912"
        )

    def test_bare_url_without_scheme(self) -> None:
        row = _rows("TP4056 SOP-8 5只 item.taobao.com/item.htm?id=123456")[0]
        self.assertEqual(row["link"], "item.taobao.com/item.htm?id=123456")
        self.assertEqual(row["qty"], 5)

    def test_quantity_forms(self) -> None:
        self.assertEqual(_rows("NE555 SOP-8 ×3")[0]["qty"], 3)
        self.assertEqual(_rows("NE555 SOP-8 数量：5")[0]["qty"], 5)
        self.assertEqual(_rows("NE555 SOP-8 1pcs")[0]["qty"], 1)

    def test_same_value_package_voltage_tolerance_merges(self) -> None:
        rows, _skipped, merged = parse_order_text(
            "10K 0603 1% 100只\n"
            "10kΩ 0603 1% 50只\n"
            "100nF 0603 50V X7R ±10% 200只\n"
            "100nF 0603 50V X7R ±10% 300只\n"
        )
        self.assertEqual(merged, 2)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][3], 150)
        self.assertEqual(rows[1][3], 500)

    def test_different_package_or_voltage_does_not_merge(self) -> None:
        rows, _skipped, merged = parse_order_text(
            "100nF 0603 50V X7R ±10% 200只\n"
            "100nF 0805 50V X7R ±10% 200只\n"
            "100nF 0603 25V X7R ±10% 200只\n"
        )
        self.assertEqual(merged, 0)
        self.assertEqual(len(rows), 3)

    def test_bom_export_columns(self) -> None:
        """立创 / 嘉立创 BOM 导出的列：英文表头、焊盘尺寸串、C0402 这种封装。"""
        rows, skipped, _merged = parse_order_text(
            "Comment  Designator  Footprint  Quantity  Manufacturer Part  LCSC\n"
            "SY8301ABC  U1  SOT-23-6_L2.9-W1.6-P0.95-LS2.8-BL  1  SY8301ABC  C2835723\n"
            "1kΩ  R1,R2  R0402  6  FRC0402F1001TS  C11702\n"
            "100nF  C1  C0402  2  CC0402KRX7R9BB103  C14663\n"
        )
        self.assertEqual(len(rows), 3)
        self.assertEqual(len(skipped), 1)
        self.assertIn("表头", skipped[0])

        chip = _fields(rows[0])
        self.assertEqual(chip["pn"], "SY8301ABC")
        self.assertEqual(chip["package"], "SOT-23-6")
        self.assertEqual(chip["qty"], 1)
        self.assertEqual(chip["lcsc"], "C2835723")

        resistor = _fields(rows[1])
        self.assertEqual(resistor["pn"], "1kΩ")
        self.assertEqual(resistor["package"], "0402")
        self.assertEqual(resistor["qty"], 6)
        self.assertEqual(resistor["lcsc"], "C11702")

        # 封装列写成 C0402 时不能被当成立创编号
        capacitor = _fields(rows[2])
        self.assertEqual(capacitor["pn"], "100nF")
        self.assertEqual(capacitor["package"], "0402")
        self.assertEqual(capacitor["lcsc"], "C14663")

    def test_merge_ignores_missing_dielectric(self) -> None:
        # 订单里同一颗料有时写 X7R、有时不写，按「值 + 封装 + 耐压 + 精度」照样合并
        rows, _skipped, merged = parse_order_text(
            "100nF 0603 50V X7R ±10% 200只\n"
            "100nF 0603 50V ±10% 100只\n"
        )
        self.assertEqual(merged, 1)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][3], 300)
        self.assertEqual(rows[0][5], "X7R")

    def test_merge_keeps_lcsc_link_and_sums_qty(self) -> None:
        rows, _skipped, _merged = parse_order_text(
            "C25804 10K 0603 1% 100只\n"
            "10K 0603 1% 20只 https://item.taobao.com/item.htm?id=42\n"
        )
        self.assertEqual(len(rows), 1)
        row = _fields(rows[0])
        self.assertEqual(row["qty"], 120)
        self.assertEqual(row["lcsc"], "C25804")
        self.assertEqual(row["link"], "https://item.taobao.com/item.htm?id=42")

    def test_noise_lines_are_skipped(self) -> None:
        rows, skipped, _merged = parse_order_text(
            "立创商城订单 SO2026110700312\n"
            "料号 规格 封装 数量 单价\n"
            "C25804 10kΩ 0603 1% 100只\n"
            "合计 1234.50\n"
            "运费 10.00\n"
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "10kΩ")
        self.assertEqual(len(skipped), 4)
        self.assertTrue(any("表头" in line for line in skipped))
        self.assertTrue(any("订单标题" in line for line in skipped))

    def test_line_without_quantity_is_skipped(self) -> None:
        rows, skipped, _merged = parse_order_text("SS34 SMA 40V 3A\n")
        self.assertEqual(rows, [])
        self.assertEqual(len(skipped), 1)
        self.assertIn("没看出数量", skipped[0])

    def test_order_prefix_with_quantity_is_a_part_line(self) -> None:
        # 界面上的示例就是这种写法，带数量就不能当标题扔掉
        rows, _skipped, _merged = parse_order_text(
            "立创订单：C25804 1.2Ω 1206 1% 100只\n"
            "淘宝订单：100nF 0805 50V C0G ±5% 100只\n"
            "淘宝订单 7788990011\n"
        )
        self.assertEqual(len(rows), 2)
        first = _fields(rows[0])
        self.assertEqual(first["pn"], "1.2Ω")
        self.assertEqual(first["package"], "1206")
        self.assertEqual(first["qty"], 100)
        self.assertEqual(first["lcsc"], "C25804")
        second = _fields(rows[1])
        self.assertEqual(second["pn"], "100nF")
        self.assertEqual(second["dielectric"], "C0G")

    def test_empty_text(self) -> None:
        self.assertEqual(parse_order_text(""), ([], [], 0))
        self.assertIn("没认出", describe(""))

    def test_describe_mentions_merged(self) -> None:
        text = "10K 0603 1% 100只\n10K 0603 1% 50只\n"
        self.assertIn("离线解析 1 行", describe(text))
        self.assertIn("合并 1 行", describe(text))


if __name__ == "__main__":
    unittest.main()
