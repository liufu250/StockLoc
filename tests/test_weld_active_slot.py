"""一行多个匹配库位：对比表里「用这个」切换活动库位、扣减迁移、状态持久化。"""

from __future__ import annotations

try:  # 无头 + 禁弹窗
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import json
import tempfile
import unittest
from pathlib import Path

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication, QCheckBox

from stockloc.store import Store
from stockloc.ui.weld_page import WeldPage
from stockloc.weld import rows_from_scraped
from stockloc.weld_state import board_key, state_path

_app = QApplication.instance() or QApplication([])


def scraped_row(value: str = "13K", footprint: str = "R0603", need: int = 3) -> dict:
    return {
        "headers": [
            "已焊接",
            "顶层位号",
            "底层位号",
            "参数",
            "元件型号",
            "元件封装",
            "立创编号",
            "用量",
        ],
        "rows": [
            {
                "cells": ["", "R1, R2, R3", "", value, value, footprint, "", f"使用:{need}"],
                "checked": False,
                "has_check": True,
                "key": f"row-{value}-{footprint}",
            }
        ],
    }


class ActiveSlotTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "stock.db")
        self.boxes = {}
        for name, qty in (("A 盒", 5), ("B 盒", 4), ("C 盒", 0)):
            box = self.store.add_box(name, 1, 1, "", 1)
            self.store.set_slot(box, 0, 0, "13K", qty, spec="0603")
            self.boxes[name] = box
        self.page = WeldPage(self.store)

    def tearDown(self) -> None:
        self.page.close()
        self.page.deleteLater()
        _app.processEvents()
        self.store.conn.close()
        self.tmp.cleanup()

    def _load(self, page=None, value: str = "13K", footprint: str = "R0603"):
        page = page or self.page
        rows = rows_from_scraped([scraped_row(value, footprint)])
        page._rows = rows
        page._index_loaded = False
        page._match_rows()
        page._ensure_board()
        page._refresh_panel()
        page.panel.resize(680, 700)
        page.panel.grab()
        _app.processEvents()
        return rows[0]

    def _open_tip(self, row_index: int = 0):
        self.page.panel._show_row_tip(row_index, QPoint(10, 10))
        for _ in range(4):
            _app.processEvents()
        self.assertTrue(self.page.panel._tip_shown())
        return self.page.panel._tip.blocks

    def _qty(self, box: int) -> float:
        state = self.store.slot_state(box, 0, 0)
        return None if state is None else float(state["qty"])

    def _saved(self) -> dict:
        data = json.loads(state_path(self.store.path).read_text(encoding="utf-8"))
        return next(iter(data["boards"].values()))

    def _label(self, slot):
        for label, item, _text in self.page.panel._cell_lines[0]:
            if item.box_id == slot.box_id:
                return label
        raise AssertionError("找不到库位标签")

    # ---- 1. 三块对比表 + 点第 2 块 ----
    def test_three_slots_have_use_buttons_and_switch(self):
        row = self._load()
        token = WeldPage._row_token(row)
        blocks = self._open_tip()
        self.assertEqual(len(blocks), 3)
        self.assertTrue(all(block.matched for block in blocks))
        self.assertTrue(all(not block.use_btn.isHidden() for block in blocks))
        self.assertTrue(all(block.active_label.isHidden() for block in blocks))

        blocks[1].use_btn.click()
        for _ in range(4):
            _app.processEvents()

        slot_b = row.slots[1]
        self.assertEqual(self.page._active[token], (slot_b.box_id, 0, 0))
        saved = self._saved()
        self.assertEqual(saved["active_slot"][token], [slot_b.box_id, 0, 0])
        # 浮层没关；第 2 块变「✓ 正在用这个」，其余恢复按钮
        self.assertTrue(self.page.panel._tip_shown())
        self.assertFalse(blocks[1].active_label.isHidden())
        self.assertTrue(blocks[1].use_btn.isHidden())
        self.assertFalse(blocks[0].use_btn.isHidden())
        # 清单：第 2 个加粗强调，第 1 个灰
        active_label = self._label(slot_b)
        self.assertIn("font-weight:600", active_label.styleSheet())
        self.assertIn("#2f6fed", active_label.styleSheet())
        first = self._label(row.slots[0])
        self.assertIn("#8b95a7", first.styleSheet())
        self.assertNotIn("font-weight:600", first.styleSheet())

    # ---- 2. 已勾选时切换：旧 +1、新 -1 ----
    def test_switch_after_pick_restores_and_deducts(self):
        row = self._load()
        token = WeldPage._row_token(row)
        slot_a, slot_b = row.slots[0], row.slots[1]
        self.page.set_slot_pick(token, slot_a.box_id, 0, 0, True, 3)
        self.assertEqual(self._qty(slot_a.box_id), 2.0)

        self.page.set_active_slot(token, slot_b.box_id, 0, 0)
        self.assertEqual(self._qty(slot_a.box_id), 5.0)  # 旧库位恢复
        self.assertEqual(self._qty(slot_b.box_id), 1.0)  # 新库位扣 3
        self.assertEqual(
            list(self.page._solder_state), [(token, slot_b.box_id, 0, 0)]
        )
        self.assertIn("已改从 B 盒", self.page.status.text())
        self.assertIn("已恢复", self.page.status.text())
        self.assertIn("A 盒", self.page.status.text())
        self.assertEqual(self.page._active[token], (slot_b.box_id, 0, 0))

    # ---- 3. 新库位没货：不切换 ----
    def test_switch_to_empty_slot_fails(self):
        row = self._load()
        token = WeldPage._row_token(row)
        slot_a, slot_c = row.slots[0], row.slots[2]
        self.page.set_slot_pick(token, slot_a.box_id, 0, 0, True, 3)
        before = self._qty(slot_a.box_id)
        self.page.set_active_slot(token, slot_c.box_id, 0, 0)
        self.assertEqual(self.page._active[token], (slot_a.box_id, 0, 0))
        self.assertEqual(self._qty(slot_a.box_id), before)
        self.assertEqual(self._qty(slot_c.box_id), 0.0)
        self.assertIn("没有库存", self.page.status.text())

    # ---- 6. 清单里单击库位行也能切换 ----
    def test_panel_click_switches_active(self):
        row = self._load()
        token = WeldPage._row_token(row)
        slot_b = row.slots[1]
        self._label(slot_b).clicked.emit()
        for _ in range(3):
            _app.processEvents()
        self.assertEqual(self.page._active[token], (slot_b.box_id, 0, 0))
        self.assertIn(token, self.page._active_explicit)
        # 活动库位的勾选框可用，其它禁用
        cell = self.page.panel.table.cellWidget(0, 4)
        boxes = cell.findChildren(QCheckBox)
        self.assertEqual(len(boxes), 3)
        self.assertFalse(boxes[0].isEnabled())
        self.assertTrue(boxes[1].isEnabled())
        self.assertFalse(boxes[2].isEnabled())

    # ---- 持久化：重启后还是这块 ----
    def test_active_survives_restart(self):
        row = self._load()
        token = WeldPage._row_token(row)
        slot_b = row.slots[1]
        self.page.set_active_slot(token, slot_b.box_id, 0, 0)
        page = WeldPage(self.store)
        try:
            page._rows = rows_from_scraped([scraped_row()])
            page._index_loaded = False
            page._match_rows()
            page._ensure_board()
            page._refresh_panel()
            self.assertEqual(page._active[token], (slot_b.box_id, 0, 0))
            self.assertIn(token, page._active_explicit)
        finally:
            page.close()

    # ---- 4. 单库位：没有「用这个」 ----
    def test_single_slot_has_no_use_button(self):
        single = self.store.add_box("独 盒", 1, 1, "", 1)
        self.store.set_slot(single, 0, 0, "22K", 5, spec="0603")
        row = self._load(value="22K", footprint="R0603")
        self.assertEqual(len(row.slots), 1)
        blocks = self._open_tip()
        self.assertEqual(len(blocks), 1)
        self.assertFalse(blocks[0].spec.show_action)
        self.assertTrue(blocks[0].use_btn.isHidden())
        self.assertTrue(blocks[0].active_label.isHidden())

    # ---- 5. 旧状态文件（无 active_slot） ----
    def test_legacy_state_without_active_slot_keeps_pick(self):
        rows = rows_from_scraped([scraped_row()])
        token = WeldPage._row_token(rows[0])
        board = board_key([token])
        slots = self.store.search("13K")
        first, picked_slot = slots[0], slots[1]
        # 旧文件勾在第二个库位上：before 4 - used 3 = 现存 1
        self.store.set_slot_qtys([(picked_slot.box_id, 0, 0, 1.0)])
        state_path(self.store.path).write_text(
            json.dumps(
                {
                    "version": 1,
                    "boards": {
                        board: {
                            "picked": {token: [picked_slot.box_id, 0, 0]},
                            "solder": [
                                {
                                    "token": token,
                                    "box": picked_slot.box_id,
                                    "row": 0,
                                    "col": 0,
                                    "before": 4.0,
                                    "used": 3.0,
                                }
                            ],
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        page = WeldPage(self.store)
        try:
            page._rows = rows
            page._index_loaded = False
            page._match_rows()
            page._ensure_board()
            page._refresh_panel()
            self.assertFalse(page._state.corrupt)
            # 勾选记录还在
            self.assertIn((token, picked_slot.box_id, 0, 0), page._solder_state)
            # 没写 active_slot → 默认第一个匹配库位，不报错
            self.assertEqual(page._active[token], (first.box_id, 0, 0))
            # 旧勾选在第二个上：点「用这个」只改活动库位，不再搬库存
            page.set_active_slot(token, picked_slot.box_id, 0, 0)
            self.assertEqual(page._active[token], (picked_slot.box_id, 0, 0))
            state = self.store.slot_state(picked_slot.box_id, 0, 0)
            self.assertEqual(float(state["qty"]), 1.0)
            self.assertNotIn("没有库存", page.status.text())
        finally:
            page.close()


if __name__ == "__main__":
    unittest.main()
