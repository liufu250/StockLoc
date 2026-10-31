try:  # 无头 + 禁弹窗（tests/support.py）：discover 与 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import tempfile
import unittest
from pathlib import Path

from stockloc.store import Store


def st(pn, qty, note="", spec="", voltage=""):
    return {"pn": pn, "qty": qty, "note": note, "spec": spec, "voltage": voltage}


class StockLogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "t.db")
        self.box = self.store.add_box("盒1", 2, 4)
        self.store.set_slot(self.box, 0, 0, "10K", 100, "旧备注", "0603", "50V")
        self.store.upsert_part("10K", "电阻", "0603", "个")

    def tearDown(self):
        self.store.conn.close()
        self.tmp.cleanup()

    def qty(self, row=0, col=0):
        return self.store.slots(self.box)[(row, col)].qty

    def test_log_records_change(self):
        batch = self.store.log_stock(
            "编辑格位", [(self.box, 0, 0, st("10K", 100), st("10K", 80))]
        )
        self.assertTrue(batch)
        entry = self.store.stock_log()[0]
        self.assertEqual(entry["old_qty"], 100)
        self.assertEqual(entry["new_qty"], 80)
        self.assertEqual(entry["name"], "电阻")
        self.assertEqual(entry["label"], "1")
        self.assertEqual(entry["box"], "盒1")
        self.assertFalse(entry["undone"])
        self.assertFalse(entry["old_empty"])
        self.assertFalse(entry["new_empty"])

    def test_log_skips_unchanged_stock(self):
        batch = self.store.log_stock(
            "编辑格位", [(self.box, 0, 0, st("10K", 5), st("10K", 5))]
        )
        self.assertEqual(batch, "")
        self.assertEqual(self.store.stock_log(), [])

    def test_log_skips_pure_move(self):
        """换格子时总量没变，不算库存变动。"""
        batch = self.store.log_stock(
            "移动格位",
            [
                (self.box, 0, 0, st("10K", 100), None),
                (self.box, 0, 1, None, st("10K", 100)),
            ],
        )
        self.assertEqual(batch, "")
        self.assertEqual(self.store.stock_log(), [])

    def test_stock_in_is_logged_and_undo_clears_cell(self):
        """空格录入（新增入库）要记，撤销后恢复空格。"""
        batch = self.store.log_stock(
            "编辑格位", [(self.box, 0, 1, None, st("22R", 50, "新到", "0805"))]
        )
        self.assertTrue(batch)
        entry = self.store.stock_log()[0]
        self.assertTrue(entry["old_empty"])
        self.assertEqual(entry["pn"], "22R")
        self.assertIsNone(entry["old_qty"])
        self.assertEqual(entry["new_qty"], 50)
        self.store.set_slot(self.box, 0, 1, "22R", 50, "新到", "0805")
        self.assertEqual(self.store.undo_stock_batch(batch), (1, 0))
        self.assertNotIn((0, 1), self.store.slots(self.box))

    def test_delete_is_logged_and_undo_restores_cell(self):
        batch = self.store.log_stock(
            "删除格位",
            [
                (
                    self.box,
                    0,
                    0,
                    st("10K", 100, "旧备注", "0603", "50V"),
                    None,
                )
            ],
        )
        entry = self.store.stock_log()[0]
        self.assertTrue(entry["new_empty"])
        self.assertEqual(entry["pn"], "10K")
        self.store.clear_slot(self.box, 0, 0)
        self.assertEqual(self.store.undo_stock_batch(batch), (1, 0))
        slot = self.store.slots(self.box)[(0, 0)]
        self.assertEqual((slot.pn, slot.qty, slot.note, slot.spec, slot.voltage),
                         ("10K", 100, "旧备注", "0603", "50V"))

    def test_part_change_is_logged(self):
        batch = self.store.log_stock(
            "编辑格位", [(self.box, 0, 0, st("20K", 5), st("10K", 100))]
        )
        entry = self.store.stock_log()[0]
        self.assertEqual(entry["pn"], "10K")
        self.assertEqual(entry["old_pn"], "20K")
        self.store.set_slot(self.box, 0, 0, "10K", 100)
        self.assertEqual(self.store.undo_stock_batch(batch), (1, 0))
        self.assertEqual(self.store.slots(self.box)[(0, 0)].pn, "20K")

    def test_undo_restores_qty_and_logs_itself(self):
        batch = self.store.log_stock(
            "编辑格位", [(self.box, 0, 0, st("10K", 100), st("10K", 80))]
        )
        self.store.set_slot(self.box, 0, 0, "10K", 80)
        self.assertEqual(self.store.undo_stock_batch(batch), (1, 0))
        self.assertEqual(self.qty(), 100)
        latest = self.store.stock_log()[0]
        self.assertEqual(latest["action"], "撤销「编辑格位」")
        self.assertEqual((latest["old_qty"], latest["new_qty"]), (80, 100))
        # 同一批不能撤销两次
        self.assertEqual(self.store.undo_stock_batch(batch), (0, 0))

    def test_undo_skips_cell_changed_afterwards(self):
        batch = self.store.log_stock(
            "编辑格位", [(self.box, 0, 0, st("10K", 100), st("10K", 80))]
        )
        self.store.set_slot(self.box, 0, 0, "10K", 60)
        self.assertEqual(self.store.undo_stock_batch(batch), (0, 1))
        self.assertEqual(self.qty(), 60)

    def test_undo_skips_cell_with_other_part(self):
        batch = self.store.log_stock(
            "编辑格位", [(self.box, 0, 0, st("10K", 100), st("10K", 80))]
        )
        self.store.set_slot(self.box, 0, 0, "20K", 80)
        self.assertEqual(self.store.undo_stock_batch(batch), (0, 1))
        self.assertEqual(self.store.slots(self.box)[(0, 0)].pn, "20K")

    def test_set_slot_qtys_logs_with_action(self):
        self.store.set_slot_qtys([(self.box, 0, 0, 90)], action="焊接扣减")
        entry = self.store.stock_log()[0]
        self.assertEqual(entry["action"], "焊接扣减")
        self.assertEqual((entry["old_qty"], entry["new_qty"]), (100.0, 90.0))
        self.assertEqual(self.qty(), 90)

    def test_set_slot_qtys_without_action_is_silent(self):
        self.store.set_slot_qtys([(self.box, 0, 0, 90)])
        self.assertEqual(self.store.stock_log(), [])
        self.assertEqual(self.qty(), 90)

    def test_log_groups_nearby_entries(self):
        """60 秒内的记录合并为「一次」，隔远了分成两次。"""
        b1 = self.store.log_stock(
            "编辑格位", [(self.box, 0, 0, st("10K", 100), st("10K", 80))]
        )
        b2 = self.store.log_stock(
            "焊接扣减", [(self.box, 0, 0, st("10K", 80), st("10K", 60))]
        )
        rows = self.store.stock_log()
        self.assertEqual(rows[0]["group"], rows[1]["group"])
        self.store.conn.execute(
            "UPDATE stock_log SET ts='2020-01-01 00:00:00' WHERE batch=?", (b1,)
        )
        self.store.conn.commit()
        rows = self.store.stock_log()
        self.assertEqual(rows[0]["group"], rows[1]["group"] + 1)
        # 时间倒挂（后记的一条时间更早）也要断组
        self.store.conn.execute(
            "UPDATE stock_log SET ts='2020-01-01 00:00:00' WHERE batch=?", (b2,)
        )
        self.store.conn.execute(
            "UPDATE stock_log SET ts='2026-01-01 10:00:00' WHERE batch=?", (b1,)
        )
        self.store.conn.commit()
        rows = self.store.stock_log()
        self.assertNotEqual(rows[0]["group"], rows[1]["group"])

    def test_log_group_gap_boundary(self):
        """间隔 60 秒还算一次，61 秒就分成两次。"""
        self.store.log_stock(
            "编辑格位", [(self.box, 0, 0, st("10K", 100), st("10K", 80))]
        )
        self.store.log_stock(
            "焊接扣减", [(self.box, 0, 0, st("10K", 80), st("10K", 60))]
        )
        self.store.conn.execute(
            "UPDATE stock_log SET ts='2026-01-01 10:00:00' WHERE id=1"
        )
        self.store.conn.execute(
            "UPDATE stock_log SET ts='2026-01-01 10:01:00' WHERE id=2"
        )
        self.store.conn.commit()
        rows = self.store.stock_log()
        self.assertEqual(rows[0]["group"], rows[1]["group"])
        self.store.conn.execute(
            "UPDATE stock_log SET ts='2026-01-01 10:01:01' WHERE id=2"
        )
        self.store.conn.commit()
        rows = self.store.stock_log()
        self.assertNotEqual(rows[0]["group"], rows[1]["group"])

    def test_undo_multiple_batches_unwinds_newest_first(self):
        """同一格位连着改两次，两批一起撤要退回最早的状态，留痕合并成一条。"""
        b1 = self.store.log_stock(
            "编辑格位", [(self.box, 0, 0, st("10K", 100), st("10K", 80))]
        )
        self.store.set_slot(self.box, 0, 0, "10K", 80)
        b2 = self.store.log_stock(
            "焊接扣减", [(self.box, 0, 0, st("10K", 80), st("10K", 60))]
        )
        self.store.set_slot(self.box, 0, 0, "10K", 60)
        self.assertEqual(self.store.undo_stock_batches([b1, b2]), (1, 0))
        self.assertEqual(self.qty(), 100)
        latest = self.store.stock_log()[0]
        self.assertEqual(latest["action"], "撤销「焊接扣减」等 2 次")
        self.assertEqual((latest["old_qty"], latest["new_qty"]), (60, 100))

    def test_undo_batches_skip_already_undone(self):
        b1 = self.store.log_stock(
            "编辑格位", [(self.box, 0, 0, st("10K", 100), st("10K", 80))]
        )
        self.store.set_slot(self.box, 0, 0, "10K", 80)
        b2 = self.store.log_stock(
            "焊接扣减", [(self.box, 0, 0, st("10K", 80), st("10K", 60))]
        )
        self.store.set_slot(self.box, 0, 0, "10K", 60)
        self.assertEqual(self.store.undo_stock_batch(b2), (1, 0))
        self.assertEqual(self.store.undo_stock_batches([b1, b2]), (1, 0))
        self.assertEqual(self.qty(), 100)
        self.assertEqual(self.store.undo_stock_batches([]), (0, 0))


if __name__ == "__main__":
    unittest.main()
