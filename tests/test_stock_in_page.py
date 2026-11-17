"""入库页：CSV / Excel 读成表格、纯文本还是文本，侧栏收起，列宽分配。"""

from __future__ import annotations

try:
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import tempfile
import unittest
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QTableWidgetItem

from stockloc import importer
from stockloc.store import Store
from stockloc.ui.stock_in_page import HEADERS, MAX_TABLE_ROWS, StockInPage

_app = QApplication.instance() or QApplication([])

CSV_TEXT = (
    "商品名称,规格,封装,数量,单价,备注\n"
    "10kΩ 贴片电阻 1%,0603,0603,100,0.012,C25804\n"
    "100nF 贴片电容 50V X7R,100nF,0603,200,0.018,C14663\n"
    "\n"
    "SS34 肖特基二极管 40V 3A,SMA,SMA,100,0.090,\n"
)

TEXT_ORDER = """立创商城订单 SO2026110700312
C25804  10kΩ  0603  1%  100只
C14663  100nF 0603  50V X7R ±10%  200只
"""

ROWS = [
    ("10K", "贴片电阻", "0603", 100, "", "", "1%", "C25804", "", ""),
    ("100nF", "贴片电容", "0603", 200, "50V", "X7R", "±10%", "C14663", "", ""),
]


class ImporterTableTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _csv(self, text: str = CSV_TEXT, name: str = "order.csv") -> Path:
        path = self.dir / name
        path.write_text(text, encoding="utf-8-sig")
        return path

    def test_table_suffix_detection(self) -> None:
        self.assertTrue(importer.is_table_file("a.csv"))
        self.assertTrue(importer.is_table_file("a.XLSX"))
        self.assertTrue(importer.is_table_file("a.xlsm"))
        self.assertFalse(importer.is_table_file("a.txt"))
        self.assertFalse(importer.is_table_file("a.pdf"))

    def test_read_csv_table(self) -> None:
        rows = importer.read_table(self._csv())
        # 空行丢掉、行尾空列去掉，中间的空格保留
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[0][0], "商品名称")
        self.assertEqual(rows[1][0], "10kΩ 贴片电阻 1%")
        self.assertEqual(rows[3], ["SS34 肖特基二极管 40V 3A", "SMA", "SMA", "100", "0.090"])
        self.assertIsNone(importer.read_table(self.dir / "note.txt"))

    def test_read_xlsx_table(self) -> None:
        from openpyxl import Workbook

        wb = Workbook()
        ws = wb.active
        ws.append(["料号", "数量"])
        ws.append(["10K-0603", 100])
        ws.append([None, None])
        path = self.dir / "order.xlsx"
        wb.save(path)
        self.assertEqual(
            importer.read_table(path), [["料号", "数量"], ["10K-0603", "100"]]
        )

    def test_table_to_text_round_trip(self) -> None:
        rows = [["a", "b", ""], ["c", "", ""], ["", "", ""]]
        self.assertEqual(importer.table_to_text(rows), "a\tb\nc")

    def test_text_to_table_does_not_split_on_spaces(self) -> None:
        rows = importer.text_to_table("100nF 0805 50V C0G\n10K\t0603\t100")
        self.assertEqual(rows[0], ["100nF 0805 50V C0G"])
        self.assertEqual(rows[1], ["10K", "0603", "100"])

    def test_looks_like_header(self) -> None:
        self.assertTrue(importer.looks_like_header(["商品名称", "规格", "封装", "数量"]))
        self.assertTrue(importer.looks_like_header(["料号", "数量"]))
        self.assertFalse(importer.looks_like_header(["10kΩ 贴片电阻 1%", "0603", "100"]))
        self.assertFalse(importer.looks_like_header(["数量"]))  # 一列不算表头

    def test_read_file_still_returns_text(self) -> None:
        path = self._csv()
        text = importer.read_file(path)
        self.assertEqual(text, importer.table_to_text(importer.read_table(path)))


class StockInPageTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.store = Store(self.dir / "stock.db")
        self.page = StockInPage(self.store)
        self.page.resize(1200, 800)
        self.page.show()
        _app.processEvents()

    def tearDown(self) -> None:
        self.page.close()
        self.page.deleteLater()
        _app.processEvents()
        self.store.conn.close()
        self.tmp.cleanup()

    def _csv(self, text: str = CSV_TEXT) -> str:
        path = self.dir / "order.csv"
        path.write_text(text, encoding="utf-8-sig")
        return str(path)

    def test_csv_opens_as_table(self) -> None:
        self.page._apply_path(self._csv())
        self.assertEqual(self.page._mode, "table")
        self.assertEqual(self.page.input_view.currentIndex(), 1)
        self.assertEqual(self.page.view_switch.index(), 1)
        self.assertEqual(self.page.preview.rowCount(), 3)
        self.assertEqual(self.page.preview.columnCount(), 6)
        self.assertEqual(self.page.preview.item(0, 0).text(), "10kΩ 贴片电阻 1%")
        self.assertEqual(
            self.page.preview.horizontalHeaderItem(0).text(), "商品名称"
        )
        self.assertIn("order.csv", self.page.file_label.text())
        self.assertIn("3 行", self.page.file_label.text())

    def test_text_file_opens_as_text(self) -> None:
        path = self.dir / "order.txt"
        path.write_text(TEXT_ORDER, encoding="utf-8")
        self.page._apply_path(str(path))
        self.assertEqual(self.page._mode, "text")
        self.assertEqual(self.page.input_view.currentIndex(), 0)
        self.assertIn("立创商城订单", self.page.text.toPlainText())

    def test_switch_to_table_for_pasted_text(self) -> None:
        self.page.text.setPlainText("10K\t0603\t100\n100nF\t0603\t200")
        self.page._switch_view(1)
        self.assertEqual(self.page._mode, "table")
        self.assertEqual(self.page.preview.rowCount(), 2)
        self.page._switch_view(0)
        self.assertEqual(self.page._mode, "text")
        self.assertIn("10K\t0603\t100", self.page.text.toPlainText())

    def test_switching_back_keeps_table_edits(self) -> None:
        self.page._apply_path(self._csv())
        # 在表格里改一格（走 _preview_changed 的写回路径）
        self.page.preview.setItem(0, 3, QTableWidgetItem("999"))
        self.page._preview_changed(self.page.preview.item(0, 3))
        self.page._switch_view(0)
        self.assertIn("999", self.page.text.toPlainText())
        self.page._switch_view(1)
        self.assertEqual(self.page.preview.item(0, 3).text(), "999")

    def test_ai_uses_current_view_content(self) -> None:
        self.page._apply_path(self._csv())
        self.page.preview.setItem(0, 3, QTableWidgetItem("321"))
        self.page._preview_changed(self.page.preview.item(0, 3))
        self.assertIn("321", self.page._order_text())
        self.page._switch_view(0)
        self.assertIn("321", self.page._order_text())

    def test_sidebar_collapse(self) -> None:
        self.assertTrue(self.page._left_box.isVisible())
        self.page.panel_toggle.setChecked(False)
        self.assertFalse(self.page._left_box.isVisible())
        self.assertIn("展开输入", self.page.panel_toggle.text())
        self.page.panel_toggle.setChecked(True)
        self.assertTrue(self.page._left_box.isVisible())
        self.assertIn("收起输入", self.page.panel_toggle.text())

    def test_clear_resets_to_text_view(self) -> None:
        self.page._apply_path(self._csv())
        self.page._clear_all()
        self.assertEqual(self.page._mode, "text")
        self.assertEqual(self.page.text.toPlainText(), "")
        self.assertEqual(self.page.preview.rowCount(), 0)
        self.assertEqual(self.page.table.rowCount(), 0)

    def test_big_table_is_truncated(self) -> None:
        body = "\n".join(f"P{i},0603,{i}" for i in range(MAX_TABLE_ROWS + 20))
        self.page._apply_path(self._csv("料号,封装,数量\n" + body + "\n"))
        self.assertEqual(self.page.preview.rowCount(), MAX_TABLE_ROWS)
        self.assertIn("只显示前", self.page.file_label.text())

    def test_result_table_filled_and_all_headers(self) -> None:
        self.page._ai_done((ROWS, "", ["价格行已忽略"]))
        self.assertEqual(self.page.table.rowCount(), 2)
        self.assertEqual(
            [self.page.table.horizontalHeaderItem(c).text() for c in range(12)],
            HEADERS,
        )
        # 默认全勾
        for row in range(2):
            self.assertEqual(
                self.page.table.item(row, 0).checkState(), Qt.Checked
            )
        self.assertEqual(self.page.skipped.count(), 1)
        self.assertFalse(self.page.skipped_title.isHidden())
        self.assertTrue(self.page.add_btn.isEnabled())

    def test_add_selected_creates_pending_batch(self) -> None:
        self.page._ai_done((ROWS, "", []))
        self.page._add_selected()
        names = [b.name for b in self.store.pending_batches()]
        self.assertEqual(len(names), 1)
        self.assertEqual(self.store.pending_parts(self.store.pending_batches()[0].id),
                         {"10K-0603", "100nF-0603"})
        self.assertIn("加入待入库", self.page.status.text())

    def test_offline_button_parses_and_merges(self) -> None:
        self.page.text.setPlainText(
            "C25804 10kΩ 0603 1% 100只\n"
            "10kΩ 0603 1% 50只\n"
            "100nF 0603 50V X7R ±10% 200只\n"
        )
        self.page.offline_btn.click()
        self.assertEqual(self.page.table.rowCount(), 2)
        self.assertEqual(self.page._cell(0, 1), "10kΩ")
        self.assertEqual(self.page._cell(0, 5), "150")
        self.assertEqual(self.page._cell(1, 6), "50V")
        self.assertIn("离线解析", self.page.ai_info.text())
        self.assertIn("合并", self.page.ai_info.text())

    def test_offline_parse_uses_table_view_content(self) -> None:
        self.page._apply_path(self._csv())
        self.page.preview.setItem(0, 3, QTableWidgetItem("7"))
        self.page._preview_changed(self.page.preview.item(0, 3))
        self.page.offline_btn.click()
        self.assertGreaterEqual(self.page.table.rowCount(), 1)

    def test_split_is_half_and_half(self) -> None:
        self.page.resize(1600, 800)
        for _ in range(5):
            _app.processEvents()
        left, right = self.page.split.sizes()
        self.assertLessEqual(abs(left - right), 12)
        self.assertGreater(left, 600)

    def test_columns_do_not_stretch_to_fill(self) -> None:
        self.page.resize(1600, 800)
        self.page.panel_toggle.setChecked(False)  # 收起侧栏，结果表很宽
        for _ in range(5):
            _app.processEvents()
        self.page._ai_done((ROWS, "", []))
        for _ in range(5):
            _app.processEvents()
        header = self.page.table.horizontalHeader()
        total = sum(header.sectionSize(c) for c in range(len(HEADERS)))
        self.assertEqual(self.page.table.horizontalScrollBar().maximum(), 0)
        # 宽了就留白，不把剩下的宽度塞给某一列
        self.assertLess(total, self.page.table.viewport().width())
        # 分类名和封装还是按内容给宽，不会被省略号截掉
        self.assertGreaterEqual(header.sectionSize(3), 100)
        self.assertGreaterEqual(header.sectionSize(4), 60)

    def test_columns_shrink_to_floors_but_stay_readable(self) -> None:
        self.page.resize(1100, 800)
        self.page._ai_done((ROWS, "", []))
        for _ in range(5):
            _app.processEvents()
        header = self.page.table.horizontalHeader()
        # 挤窄时保底宽度挡住「全都变成省略号」：分类和编码类列还要认得出来
        self.assertGreaterEqual(header.sectionSize(3), StockInPage.COL_FLOOR[3])
        self.assertGreaterEqual(header.sectionSize(9), StockInPage.COL_FLOOR[9])
        for col in range(len(HEADERS)):
            self.assertGreaterEqual(header.sectionSize(col), StockInPage.COL_MIN)


if __name__ == "__main__":
    unittest.main()
