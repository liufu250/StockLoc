"""BOM 行编辑：改类型、从库存换料、双击列的行为。"""

from __future__ import annotations

try:  # 无头 + 禁弹窗（tests/support.py）：discover 与 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog  # noqa: E402

from stockloc.bom import NeedRow, analyze, join_pn  # noqa: E402
from stockloc.store import Store  # noqa: E402
from stockloc.ui.bom_page import BomPage  # noqa: E402
from stockloc.ui.bom_row_dialog import BomRowDialog, PartPickerDialog  # noqa: E402

_app = QApplication.instance() or QApplication([])


class _FakeMenu:
    """QMenu 替身：只记菜单项文字，不真弹窗。"""

    def __init__(self, *args, **kwargs) -> None:
        self.texts: list[str] = []

    def addAction(self, text, *args) -> None:  # noqa: N802 - 跟 Qt 同名
        self.texts.append(text)

    def addSeparator(self) -> None:  # noqa: N802 - 跟 Qt 同名
        self.texts.append("—")

    def exec(self, *args) -> None:  # noqa: A003 - 跟 Qt 同名
        return None


def _find(tree, pn: str):
    """在分组树里按料号找子项。"""
    for i in range(tree.topLevelItemCount()):
        group = tree.topLevelItem(i)
        for j in range(group.childCount()):
            child = group.child(j)
            data = child.data(0, Qt.UserRole)
            if data is not None and getattr(data, "pn", None) == pn:
                return child
    return None


class BomRowEditTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "stock.db")
        self.box = self.store.add_box("A盒", 7, 8)
        self.store.set_slot(self.box, 0, 0, "10K", 10, spec="0603")
        self.store.set_slot(self.box, 0, 1, "0.1uF", 20, spec="0603")
        self.store.set_slot(self.box, 0, 2, "AMS1117-3.3", 5)
        self.store.upsert_part(
            "10K", "贴片电阻", "0603", "", "", "", "", "", "±1%", ""
        )
        self.store.upsert_part(
            "0.1uF", "贴片电容(MLCC)", "0603", "", "50V", "", "", "", "", ""
        )
        self.store.add_bom_rows(
            [
                ("P", "10K-0603", 4),
                ("P", "AMS1117-3.3", 1),
                ("P", "NE555P", 3),
                ("Q", "10K-0603", 6),
            ],
            replace=True,
        )

    def tearDown(self):
        self.store.conn.close()
        self.tmp.cleanup()

    def _needs(self, root: str = "P") -> dict[str, NeedRow]:
        analysis = analyze(
            root=root,
            qty=1,
            children=self.store.bom_children(),
            parts=self.store.part_map(),
            stock=self.store.stock_map(),
            locations=self.store.locations_map(),
            uncounted=self.store.uncounted_set(),
        )
        return {row.pn: row for row in analysis.needs}

    # ---- 改类型 ----
    def test_set_part_name_persists_through_analysis(self):
        self.store.set_part_name("AMS1117-3.3", "稳压芯片")
        row = self._needs()["AMS1117-3.3"]
        self.assertEqual(row.name, "稳压芯片")
        self.assertEqual(self.store.part("AMS1117-3.3")["name"], "稳压芯片")

    def test_dialog_name_is_written_and_shown(self):
        row = self._needs()["AMS1117-3.3"]
        dlg = BomRowDialog(self.store, row)
        self.assertEqual(dlg.name_edit.text(), row.name)
        dlg.name_edit.setText("LDO 稳压器")
        dlg.accept()
        self.assertEqual(dlg.name, "LDO 稳压器")
        self.store.set_part_name(row.part_pn or row.pn, dlg.name)
        self.assertEqual(self._needs()["AMS1117-3.3"].name, "LDO 稳压器")
        dlg.deleteLater()

    # ---- 换料 ----
    def test_replace_child_merges_quantity_per_parent(self):
        self.store.add_bom_rows([("Q", "0.1uF-0603", 2)], replace=False)
        total = self.store.replace_bom_child("10K-0603", "0.1uF-0603")
        self.assertEqual(total, 12.0)  # P:4 + Q:6 + Q:2
        children = self.store.bom_children()
        self.assertEqual(
            children["P"], [("0.1uF-0603", 4.0), ("AMS1117-3.3", 1.0), ("NE555P", 3.0)]
        )
        self.assertEqual(children["Q"], [("0.1uF-0603", 8.0)])
        self.assertNotIn("10K-0603", [child for child, _ in children["P"]])

    def test_replace_child_keeps_other_rows(self):
        self.store.replace_bom_child("10K-0603", "22K-0603")
        children = self.store.bom_children()
        self.assertEqual(set(children["P"]), {("22K-0603", 4.0), ("AMS1117-3.3", 1.0), ("NE555P", 3.0)})
        self.assertEqual(children["Q"], [("22K-0603", 6.0)])

    def test_join_pn_rebuilds_passive_child(self):
        self.assertEqual(join_pn("10K", "0603"), "10K-0603")
        self.assertEqual(join_pn("10K", ""), "10K")
        self.assertEqual(join_pn("AMS1117-3.3", ""), "AMS1117-3.3")

    # ---- 库存挑选 ----
    def test_picker_lists_stock_and_builds_child_key(self):
        dlg = PartPickerDialog(self.store)
        self.assertEqual(dlg.table.rowCount(), 3)
        self.assertTrue(dlg.ok.isEnabled())
        dlg.search.setText("10K")
        self.assertEqual(dlg.table.rowCount(), 1)
        dlg.table.setCurrentCell(0, 0)
        dlg._pick()
        self.assertEqual(dlg.chosen, ("10K", "0603"))
        self.assertEqual(join_pn(*dlg.chosen), "10K-0603")
        dlg.deleteLater()

    def test_picker_search_by_name_and_box(self):
        dlg = PartPickerDialog(self.store, "贴片电容")
        self.assertEqual(dlg.table.rowCount(), 1)
        self.assertEqual(dlg.table.item(0, 0).text(), "0.1uF")
        dlg.search.setText("A盒")
        self.assertEqual(dlg.table.rowCount(), 3)
        dlg.deleteLater()

    # ---- 立创补全 / 替代 ----
    def test_lcsc_fill_uses_category_and_saves_code(self):
        row = self._needs()["AMS1117-3.3"]
        self.assertEqual(row.lcsc, "")
        dlg = BomRowDialog(self.store, row)
        part = mock.Mock(
            code="C6186",
            brand="AMS",
            package="SOT-223",
            stock=1000,
            category="线性稳压器(LDO)",
            name="AMS1117-3.3",
            describe="",
        )
        lookup = mock.Mock(last_error="")
        lookup.get.return_value = part
        with mock.patch(
            "stockloc.ui.bom_row_dialog.JlcLookup", return_value=lookup
        ):
            dlg._lcsc_fill()
        self.assertEqual(dlg.name_edit.text(), "线性稳压器(LDO)")
        self.assertIn("C6186", dlg.lcsc_info.text())
        self.assertEqual(self.store.part("AMS1117-3.3")["lcsc"], "C6186")
        dlg.deleteLater()

    def test_lcsc_fill_reports_miss(self):
        row = self._needs()["NE555P"]
        dlg = BomRowDialog(self.store, row)
        lookup = mock.Mock(last_error="没网")
        lookup.get.return_value = None
        with mock.patch(
            "stockloc.ui.bom_row_dialog.JlcLookup", return_value=lookup
        ):
            dlg._lcsc_fill()
        self.assertEqual(dlg.lcsc_info.text(), "没网")
        dlg.deleteLater()

    def test_replacement_choice_rebuilds_child_key(self):
        row = self._needs()["10K-0603"]
        dlg = BomRowDialog(self.store, row)
        stub = mock.Mock()
        stub.exec.return_value = QDialog.Accepted
        stub.chosen = ("0.1uF", "0603")
        with mock.patch(
            "stockloc.ui.bom_row_dialog.PartPickerDialog", return_value=stub
        ):
            dlg._pick_replacement()
        self.assertEqual(dlg.replacement, "0.1uF-0603")
        self.assertIn("0.1uF-0603", dlg.replace_label.text())
        dlg._clear_replacement()
        self.assertEqual(dlg.replacement, "")
        dlg.deleteLater()

    # ---- 页面交互 ----
    def test_double_click_row_opens_editor(self):
        page = BomPage(self.store)
        page.root.setCurrentText("P")
        page.run()
        item = _find(page.matched_tree, "AMS1117-3.3")
        self.assertIsNotNone(item)
        page._tree_double_click(item, 1)  # exec() 被 tests.support 换成 Rejected
        page.deleteLater()

    def test_row_tsv_has_all_columns(self):
        row = self._needs()["10K-0603"]
        tsv = BomPage._row_tsv(row)
        self.assertEqual(len(tsv.split("\t")), 6)
        self.assertIn("10K-0603", tsv)

    def test_double_click_any_column_does_not_jump(self):
        page = BomPage(self.store)
        page.root.setCurrentText("P")
        page.run()
        item = _find(page.matched_tree, "AMS1117-3.3")
        self.assertIsNotNone(item)
        jumps = []
        page.locateRequested.connect(lambda *args: jumps.append(args))
        for col in (0, 1, 2, 3, 6):
            page._tree_double_click(item, col)
        self.assertEqual(jumps, [])
        page.deleteLater()

    def test_context_menu_has_jump_action(self):
        page = BomPage(self.store)
        page.root.setCurrentText("P")
        page.run()
        item = _find(page.matched_tree, "AMS1117-3.3")
        page.resize(1100, 700)
        page.show()
        QApplication.processEvents()
        page.matched_tree.expandAll()
        QApplication.processEvents()
        menu = _FakeMenu()
        with mock.patch("stockloc.ui.bom_page.QMenu", return_value=menu):
            page._tree_menu(
                page.matched_tree, page.matched_tree.visualItemRect(item).center()
            )
        self.assertIn("定位到库位", menu.texts)
        self.assertIn("改名称/类型…", menu.texts)
        self.assertIn("从库存选替代…", menu.texts)
        page.deleteLater()

    def test_buy_tree_checkbox_marks_pending(self):
        page = BomPage(self.store)
        page.root.setCurrentText("P")
        page.run()
        item = None
        for i in range(page.buy_tree.topLevelItemCount()):
            group = page.buy_tree.topLevelItem(i)
            for j in range(group.childCount()):
                child = group.child(j)
                if child.data(0, Qt.UserRole).pn == "NE555P":
                    item = child
        self.assertIsNotNone(item)
        self.assertEqual(item.checkState(8), Qt.Unchecked)
        item.setCheckState(8, Qt.Checked)
        page._buy_item_changed(item, 8)
        self.assertIn("NE555P", self.store.pending_parts())
        page.deleteLater()

    def test_params_card_sits_beside_table(self):
        """参数卡在左、清单在右：两栏并排，卡片不能把表格压到下一行。"""
        page = BomPage(self.store)
        page.root.setCurrentText("P")
        page.run()
        page.resize(1280, 760)
        page.show()
        QApplication.processEvents()

        card = page._left_box
        table = page.lists_stack
        card_rect = card.geometry()
        table_top = table.mapTo(page, table.rect().topLeft())
        self.assertEqual(type(page.layout()).__name__, "QHBoxLayout")
        # 表格在卡片右侧（而不是卡片下方），且两者有共同的竖直范围
        self.assertGreater(table_top.x(), card_rect.right())
        self.assertLess(table_top.y(), card_rect.bottom())
        self.assertGreater(table.width(), card_rect.width())
        page.deleteLater()

    def test_clicking_root_field_opens_board_library(self):
        """点「根件料号」框先开板子库；已经聚焦时再点文字区只是编辑，不连着弹。"""
        page = BomPage(self.store)
        page.resize(1100, 700)
        page.show()
        QApplication.processEvents()
        calls = []
        page.open_library = lambda: calls.append(1)
        combo, line = page.root, page.root.lineEdit()

        def click(widget, pos=None):
            QTest.mouseClick(
                widget, Qt.LeftButton, pos=pos if pos is not None else widget.rect().center()
            )
            QApplication.processEvents()  # 让 QTimer(0) 里的 open_library 跑掉
            QApplication.processEvents()

        page.qty.setFocus()
        QApplication.processEvents()
        click(line)  # 焦点在别处，点文字区 -> 开库
        self.assertEqual(calls, [1])
        self.assertTrue(line.hasFocus())

        click(line)  # 焦点已在框里：普通编辑，不再弹
        self.assertEqual(calls, [1])

        click(line, QPoint(line.width() - 6, line.height() // 2))  # 最右边=换板子
        self.assertEqual(calls, [1, 1])

        # 焦点离开再回来点，也要重新开库（回归：FocusIn 落在 QComboBox 上）
        click(page.qty)
        self.assertFalse(line.hasFocus())
        click(line)
        self.assertEqual(calls, [1, 1, 1])

        # 框原生箭头区不再弹「只有根件名」的小下拉列表
        click(combo, QPoint(combo.width() - 8, combo.height() // 2))
        self.assertEqual(len(calls), 4)
        self.assertFalse(combo.view().isVisible())

        # 弹窗关掉后焦点被还回来，仍然可以正常打字
        QTest.keyClicks(line, "X")
        QApplication.processEvents()
        self.assertTrue(page.root.currentText().endswith("X"))
        page.deleteLater()


class EmptyStockTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "stock.db")

    def tearDown(self):
        self.store.conn.close()
        self.tmp.cleanup()

    def test_picker_is_empty_without_slots(self):
        dlg = PartPickerDialog(self.store)
        self.assertEqual(dlg.table.rowCount(), 0)
        self.assertFalse(dlg.ok.isEnabled())
        self.assertIsNone(dlg.chosen)
        dlg.deleteLater()


if __name__ == "__main__":
    unittest.main()
