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

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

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

    def _qty(self, box: int) -> float:
        state = self.store.slot_state(box, 0, 0)
        return None if state is None else float(state["qty"])

    def _saved(self) -> dict:
        data = json.loads(state_path(self.store.path).read_text(encoding="utf-8"))
        return next(iter(data["boards"].values()))

    # ---- 1. 三块对比表 + 点第 2 块 ----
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

    # ---- 6. 展开表里单击匹配库位行也能切换 ----
    def test_panel_click_switches_active(self):
        row = self._load()
        token = WeldPage._row_token(row)
        slot_b = row.slots[1]
        panel = self.page.panel
        panel.set_mode("search")
        panel._cell_clicked(0, 0)
        panel._cell_clicked(0, 0)
        QTest.qWait(220)
        inline = panel._inline_table
        self.assertIsNotNone(inline)
        self.assertEqual(inline.item(1, 0).data(Qt.ItemDataRole.UserRole), "active")
        inline.cellClicked.emit(2, 0)
        for _ in range(4):
            _app.processEvents()
        self.assertEqual(self.page._active[token], (slot_b.box_id, 0, 0))
        self.assertIn(token, self.page._active_explicit)
        inline = panel._inline_table
        self.assertEqual(inline.item(2, 0).data(Qt.ItemDataRole.UserRole), "active")
        self.assertFalse(self.page._solder_state)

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
