"""ops 追加日志：写路径覆盖、回放一致性、qty 折叠、迁移、设备冲突。"""

try:  # 无头 + 禁弹窗（tests/support.py）：discover 与 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401


import json
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from stockloc.ops import (
    MISSING,
    DeviceIdConflict,
    encode_key,
    encode_value,
)
from stockloc.replay import apply_ops, assert_same, dump, op_rows
from stockloc.store import Store

REPO = Path(__file__).resolve().parents[1]


def st(pn, qty, note="", spec="", voltage=""):
    return {"pn": pn, "qty": qty, "note": note, "spec": spec, "voltage": voltage}


def op(
    op_id,
    device,
    seq,
    ms,
    tbl,
    key,
    field="",
    kind="set",
    old=MISSING,
    new=MISSING,
    delta=None,
    action="测试",
):
    return {
        "op_id": op_id,
        "device": device,
        "seq": seq,
        "hlc": f"{ms:013d}-0000-{device}",
        "ts_utc": "2026-01-01T00:00:00Z",
        "batch": "b",
        "action": action,
        "tbl": tbl,
        "key_json": encode_key(key),
        "field": field,
        "kind": kind,
        "old_json": encode_value(old),
        "new_json": encode_value(new),
        "delta": delta,
        "schema_v": 1,
    }


class OpsBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.store = Store(self.dir / "t.db")

    def tearDown(self):
        for store in getattr(self, "_extra", []):
            try:
                store.conn.close()
            except Exception:
                pass
        try:
            self.store.conn.close()
        except Exception:
            pass
        self.tmp.cleanup()

    def extra_store(self, name="r.db"):
        store = Store(self.dir / name)
        self._extra = getattr(self, "_extra", []) + [store]
        return store

    def ops(self, **where):
        sql = "SELECT * FROM ops"
        args = []
        if where:
            sql += " WHERE " + " AND ".join(f"{k}=?" for k in where)
            args = list(where.values())
        sql += " ORDER BY seq"
        return [dict(r) for r in self.store.conn.execute(sql, args)]

    def assert_replay_equal(self):
        target = self.extra_store("replay.db")
        applied = apply_ops(target, op_rows(self.store))
        self.assertGreater(applied, 0)
        assert_same(dump(self.store), dump(target), "回放")
        # 再重放一次：ops 主键 + 数据幂等
        again = apply_ops(target, op_rows(self.store))
        self.assertEqual(again, 0)
        assert_same(dump(self.store), dump(target), "二次回放")
        return target


class WritePathTest(OpsBase):
    def test_add_box_emits_create_with_uid(self):
        box_id = self.store.add_box("盒1", 2, 3)
        box = self.store.box(box_id)
        self.assertEqual(len(box.uid), 32)
        rows = self.ops(tbl="boxes", kind="create")
        self.assertEqual(len(rows), 1)
        payload = json.loads(rows[0]["new_json"])
        self.assertEqual(payload["name"], "盒1")
        self.assertEqual(payload["storage_type"], "散料")
        self.assertEqual(json.loads(rows[0]["key_json"]), {"uid": box.uid})

    def test_box_storage_type_is_synced_and_old_create_defaults(self):
        box_id = self.store.add_box("盒1", 2, 3, storage_type="编带")
        box = self.store.box(box_id)
        self.store.update_box(
            box_id, box.name, box.rows, box.cols, storage_type="飞达"
        )

        rows = self.ops(tbl="boxes", field="storage_type")
        self.assertEqual(len(rows), 1)
        self.assertEqual(json.loads(rows[0]["new_json"]), "飞达")
        self.assertEqual(rows[0]["schema_v"], 3)
        self.assert_replay_equal()

        old_op = op_rows(self.store)[0]
        old_payload = dict(old_op["new"])
        old_payload.pop("storage_type")
        old_op["new"] = old_payload
        old_op["new_json"] = encode_value(old_payload)
        target = self.extra_store("old-create.db")
        apply_ops(target, [old_op])
        self.assertEqual(target.boxes()[0].storage_type, "散料")

    def test_slot_ops_cover_create_set_and_delete(self):
        box = self.store.add_box("盒1", 2, 2)
        self.store.set_slot(box, 0, 0, "10K", 100, "备注", "0603", "50V")
        self.assertEqual(self.ops(tbl="slots", kind="create")[0]["field"], "")
        self.store.set_slot(box, 0, 0, "10K", 100, "新备注", "0603", "50V")
        rows = self.ops(tbl="slots", field="note")
        self.assertEqual(len(rows), 1)
        self.assertEqual(json.loads(rows[0]["old_json"]), "备注")
        self.assertEqual(json.loads(rows[0]["new_json"]), "新备注")
        self.store.clear_slot(box, 0, 0)
        deleted = self.ops(tbl="slots", kind="del")
        self.assertEqual(len(deleted), 1)
        self.assertEqual(json.loads(deleted[0]["old_json"])["pn"], "10K")
        target = self.assert_replay_equal()
        self.assertNotIn((0, 0), target.slots(target.boxes()[0].id))

    def test_note_only_change_is_recorded_but_not_logged(self):
        box = self.store.add_box("盒1", 1, 1)
        self.store.set_slot(box, 0, 0, "10K", 100, "旧", "0603", "50V")
        before = st("10K", 100, "旧", "0603", "50V")
        self.store.set_slot(box, 0, 0, "10K", 100, "新", "0603", "50V")
        logged = self.store.log_stock("编辑格位", [(box, 0, 0, before, st("10K", 100, "新", "0603", "50V"))])
        self.assertEqual(logged, "")
        self.assertEqual(self.store.stock_log(), [])
        self.assertTrue(self.ops(tbl="slots", field="note"))
        self.assert_replay_equal()

    def test_move_is_one_batch_and_keeps_stock_log_empty(self):
        box = self.store.add_box("盒1", 2, 2)
        src = st("10K", 100, "备注", "0603", "50V")
        self.store.set_slot(box, 0, 0, src["pn"], src["qty"], src["note"], src["spec"], src["voltage"])
        # 移动 = 写目标格 + 清源格，两步在同一个 log_stock 里归批
        self.store.set_slot(box, 1, 1, src["pn"], src["qty"], src["note"], src["spec"], src["voltage"])
        self.store.clear_slot(box, 0, 0)
        batch = self.store.log_stock("移动格位", [(box, 0, 0, src, None), (box, 1, 1, None, src)])
        self.assertEqual(batch, "")
        self.assertEqual(self.store.stock_log(), [])
        rows = self.ops(tbl="slots", action="移动格位")
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["batch"] for r in rows}, {rows[0]["batch"]})
        self.assertEqual({r["kind"] for r in rows}, {"create", "del"})
        self.assert_replay_equal()

    def test_shrink_and_delete_box_emit_slot_dels(self):
        box = self.store.add_box("盒1", 3, 3)
        self.store.set_slot(box, 2, 2, "10K", 10)
        self.store.update_box(box, "盒1", 2, 2)
        shrink = [r for r in self.ops(tbl="slots", kind="del") if r["action"] == "编辑盒子信息"]
        self.assertEqual(len(shrink), 1)
        self.assertEqual(json.loads(shrink[0]["key_json"])["row"], 2)
        self.assert_replay_equal()

        self.store.set_slot(box, 0, 0, "22R", 5)
        before_ops = len(self.ops())
        self.store.delete_box(box)
        new_rows = self.ops()[before_ops:]
        self.assertTrue(any(r["tbl"] == "boxes" and r["kind"] == "del" for r in new_rows))
        self.assertTrue(any(r["tbl"] == "slots" and r["kind"] == "del" for r in new_rows))
        target = self.assert_replay_equal()
        self.assertEqual(target.boxes(), [])

    def test_part_bom_pending_ops(self):
        self.store.upsert_part("10K", "电阻", "0603", "个", "50V")
        self.assertEqual(self.ops(tbl="parts", kind="create")[0]["field"], "")
        self.store.upsert_part("10K", "电阻", "0603", "个", "50V", note="新备注")
        self.assertEqual(len(self.ops(tbl="parts", field="note")), 1)
        self.store.save_part_meta("10K", "电阻", "0603", "50V", "档案备注")
        self.assertEqual(len(self.ops(tbl="parts", field="note")), 2)

        self.store.add_bom_rows([("P", "10K", 2), ("P", "22R", 1)])
        self.assertEqual(len(self.ops(tbl="bom", kind="create")), 2)
        self.store.add_bom_rows([("P", "10K", 3)])
        self.assertEqual(len(self.ops(tbl="bom", field="qty")), 1)
        self.store.add_bom_rows([("P", "1K", 1)], replace=True)
        self.assertTrue(self.ops(tbl="bom", kind="del"))

        self.store.set_pending("10K", True, 50)
        self.store.set_pending_qty("10K", 60)
        self.store.set_pending("22R", True)
        self.store.set_pending("22R", False)
        self.assertEqual(len(self.ops(tbl="pending", kind="create")), 2)
        self.assertEqual(len(self.ops(tbl="pending", field="qty")), 1)
        self.assertEqual(len(self.ops(tbl="pending", kind="del")), 1)
        self.assert_replay_equal()

    def test_undo_records_ops_and_replays(self):
        box = self.store.add_box("盒1", 1, 2)
        self.store.set_slot(box, 0, 0, "10K", 100)
        before = st("10K", 100)
        self.store.set_slot(box, 0, 0, "10K", 80)
        batch = self.store.log_stock("编辑格位", [(box, 0, 0, before, st("10K", 80))])
        self.assertTrue(batch)
        log_row = self.store.stock_log()[0]
        self.assertTrue(log_row["op_id"])
        self.assertEqual(
            self.store.conn.execute(
                "SELECT batch, action FROM ops WHERE op_id=?", (log_row["op_id"],)
            ).fetchone()[0],
            batch,
        )
        self.assertEqual(self.store.undo_stock_batch(batch), (1, 0))
        self.assertEqual(self.store.slots(box)[(0, 0)].qty, 100)
        self.assert_replay_equal()


class ReplayTest(OpsBase):
    def _exercise(self, store: Store):
        b1 = store.add_box("盒1", 4, 4, note="备注", blocks=2)
        b2 = store.add_box("盒2", 3, 3)
        store.set_slot(b1, 0, 0, "10K", 100, "旧备注", "0603", "50V")
        store.set_slot(b1, 0, 1, "22R", None)
        store.set_slot(b1, 1, 0, "1K", 7)
        store.upsert_part("10K", "电阻", "0603", "个", "50V")
        store.save_part_meta("22R", "电阻", "0805", "50V", "档案备注")

        # 正常编辑 → 变动记录
        store.set_slot(b1, 0, 0, "10K", 80, "旧备注", "0603", "50V")
        store.log_stock(
            "编辑格位",
            [(b1, 0, 0, st("10K", 100, "旧备注", "0603", "50V"), st("10K", 80, "旧备注", "0603", "50V"))],
        )
        # 只改备注 → ops 有、日志没有
        store.set_slot(b1, 0, 0, "10K", 80, "新备注", "0603", "50V")
        store.log_stock(
            "编辑格位",
            [(b1, 0, 0, st("10K", 80, "旧备注", "0603", "50V"), st("10K", 80, "新备注", "0603", "50V"))],
        )
        # 移动
        src = st("10K", 80, "新备注", "0603", "50V")
        store.set_slot(b1, 2, 2, src["pn"], src["qty"], src["note"], src["spec"], src["voltage"])
        store.clear_slot(b1, 0, 0)
        store.log_stock("移动格位", [(b1, 0, 0, src, None), (b1, 2, 2, None, src)])
        # 数量类
        store.set_slot_qtys([(b1, 2, 2, 90)], action="焊接扣减")
        store.set_slot_qtys([(b1, 0, 1, 5)])
        store.adjust_slot_qtys([(b1, 2, 2, -10), (b1, 1, 0, 3)])
        # 清格 / 清盒
        store.clear_slot(b1, 0, 1)
        store.set_slot(b2, 0, 0, "22R", 3)
        store.clear_box(b2)
        # 盒子字段
        store.update_box(b1, "盒1 改名", 3, 4, note="新备注", blocks=2)
        store.set_box_photo(b1, "photos/x.jpg")
        store.set_box_rect(b1, (0.1, 0.2, 0.9, 0.8))
        store.set_box_quad(b1, [(0, 0), (1, 0), (1, 1), (0, 1)])
        # BOM / 待入库
        store.add_bom_rows([("P", "10K", 2), ("P", "22R", 1)], replace=True)
        store.add_bom_rows([("P", "10K", 3), ("P", "1K", 4)])
        store.clear_bom()
        store.add_bom_rows([("P", "1K", 1)])
        store.set_pending("10K", True, 50)
        store.set_pending_qty("10K", 60)
        store.set_pending("22R", True)
        store.set_pending("22R", False)
        # 撤销：先真实改成 4，再撤回到 10
        before = st("1K", 10)
        store.set_slot(b1, 1, 0, "1K", 4)
        batch = store.log_stock("编辑格位", [(b1, 1, 0, before, st("1K", 4))])
        self.assertTrue(batch)
        self.assertEqual(store.undo_stock_batch(batch), (1, 0))
        # 删盒
        store.delete_box(b2)

    def test_replay_matches_after_mixed_operations(self):
        self._exercise(self.store)
        self.assertGreater(len(self.ops()), 30)
        target = self.assert_replay_equal()
        self.assertEqual(len(target.boxes()), 1)

    def test_ops_are_append_only_and_unique(self):
        self._exercise(self.store)
        ids = [r["op_id"] for r in self.ops()]
        self.assertEqual(len(ids), len(set(ids)))
        seqs = [r["seq"] for r in self.ops()]
        self.assertEqual(seqs, list(range(1, len(seqs) + 1)))
        self.assertEqual(
            self.store.conn.execute(
                "SELECT value FROM meta WHERE key='schema_version'"
            ).fetchone()[0],
            "3",
        )

    def test_repo_db_copy_replays(self):
        source = REPO / "data" / "stock.db"
        if not source.exists():
            self.skipTest("没有 data/stock.db")
        copy = self.dir / "stock.db"
        shutil.copy2(source, copy)
        legacy = Store(copy)
        target = Store(self.dir / "replay.db")
        applied = apply_ops(target, op_rows(legacy))
        self.assertGreater(applied, 0)
        assert_same(dump(legacy), dump(target), "仓库库副本回放")
        again = apply_ops(target, op_rows(legacy))
        self.assertEqual(again, 0)
        legacy.conn.close()
        target.conn.close()


class QtyFoldTest(OpsBase):
    def _box_and_slot(self, store, box_uid, device="aaaaaaaaaaaa", base=1):
        box_op = op(f"{device}-{base:08d}", device, base, 1, "boxes",
                    {"uid": box_uid}, kind="create",
                    new={"name": "B", "rows": 1, "cols": 1, "blocks": 1,
                         "cell_w": 25.0, "cell_h": 22.0, "photo": None,
                         "rect": "0,0,1,1", "note": "", "quad": ""})
        slot_op = op(f"{device}-{base+1:08d}", device, base + 1, 2, "slots",
                     {"box": box_uid, "row": 0, "col": 0}, kind="create",
                     new={"pn": "10K", "qty": 0, "note": "", "spec": "", "voltage": ""})
        return [box_op, slot_op]

    def test_set_then_delta_in_any_order(self):
        box_uid = "u" * 32
        device = "aaaaaaaaaaaa"
        prefix = self._box_and_slot(self.store, box_uid, device)
        set_op = op(f"{device}-00000003", device, 3, 10, "slots",
                    {"box": box_uid, "row": 0, "col": 0}, field="qty",
                    kind="set", old=0, new=100)
        delta_op = op(f"{device}-00000004", device, 4, 20, "slots",
                      {"box": box_uid, "row": 0, "col": 0}, field="qty",
                      kind="delta", old=100, new=80, delta=-20)

        one = self.extra_store("one.db")
        apply_ops(one, prefix + [set_op, delta_op])
        two = self.extra_store("two.db")
        # 到达顺序反过来：内部仍按 hlc 排序 + 折叠，结果必须一样
        apply_ops(two, list(reversed(prefix + [set_op, delta_op])))
        qty_one = one.conn.execute("SELECT qty FROM slots").fetchone()[0]
        qty_two = two.conn.execute("SELECT qty FROM slots").fetchone()[0]
        self.assertEqual(qty_one, 80)
        self.assertEqual(qty_two, 80)

    def test_delta_earlier_than_set_is_overridden(self):
        box_uid = "v" * 32
        device = "bbbbbbbbbbbb"
        prefix = self._box_and_slot(self.store, box_uid, device)
        delta_op = op(f"{device}-00000003", device, 3, 5, "slots",
                      {"box": box_uid, "row": 0, "col": 0}, field="qty",
                      kind="delta", old=0, new=-20, delta=-20)
        set_op = op(f"{device}-00000004", device, 4, 10, "slots",
                    {"box": box_uid, "row": 0, "col": 0}, field="qty",
                    kind="set", old=-20, new=100)
        apply_ops(self.store, prefix + [set_op, delta_op])
        self.assertEqual(
            self.store.conn.execute("SELECT qty FROM slots").fetchone()[0], 100
        )


class MigrationTest(OpsBase):
    def _degrade(self, path: Path):
        store = Store(path)
        box = store.add_box("老盒", 2, 3)
        store.set_slot(box, 0, 0, "10K", 100, "旧备注", "0603", "50V")
        store.upsert_part("10K", "电阻", "0603", "个")
        store.add_bom_rows([("P", "10K", 2)])
        store.set_pending("22R", True, 5)
        store.log_stock(
            "编辑格位",
            [(box, 0, 0, st("10K", 100, "旧备注", "0603", "50V"),
              st("10K", 80, "旧备注", "0603", "50V"))],
        )
        store.conn.commit()
        store.conn.executescript(
            """
            DROP INDEX IF EXISTS idx_boxes_uid;
            DROP INDEX IF EXISTS idx_stock_log_op;
            ALTER TABLE boxes DROP COLUMN uid;
            ALTER TABLE stock_log DROP COLUMN op_id;
            ALTER TABLE stock_log DROP COLUMN device;
            DROP TABLE ops;
            DROP TABLE op_clock;
            DROP TABLE meta;
            """
        )
        store.conn.commit()
        device_path = store.device.path
        store.conn.close()
        device_path.unlink(missing_ok=True)

    def test_legacy_database_upgrades_without_losing_data(self):
        path = self.dir / "legacy.db"
        self._degrade(path)
        conn = sqlite3.connect(path)
        before = {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("boxes", "slots", "parts", "bom", "pending_parts", "stock_log")
        }
        self.assertNotIn("uid", {r[1] for r in conn.execute("PRAGMA table_info(boxes)")})
        conn.close()

        store = Store(path)
        self._extra = [store]
        after = {
            table: store.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in before
        }
        self.assertEqual(before, after)
        uids = [r[0] for r in store.conn.execute("SELECT uid FROM boxes")]
        self.assertEqual(len(uids), 1)
        self.assertTrue(uids[0].startswith("legacy-1-"))
        self.assertEqual(
            store.conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0],
            "3",
        )
        self.assertEqual(
            len(store.conn.execute("SELECT 1 FROM ops WHERE kind='adopt'").fetchall()),
            1 + 1 + 1 + 1 + 1,  # boxes / slots / parts / bom / pending 各一行
        )
        # 老 stock_log 行还在、undone 语义不变
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM stock_log").fetchone()[0], 1)
        target = Store(self.dir / "migrated-replay.db")
        self._extra.append(target)
        apply_ops(target, op_rows(store))
        assert_same(dump(store), dump(target), "迁移后回放")


class DeviceTest(OpsBase):
    def test_new_device_ids_are_stable_and_per_database(self):
        first = self.store.device.device
        self.assertEqual(len(first), 12)
        self.store.add_box("盒1", 1, 1)
        self.store.flush_device()
        again = Store(self.dir / "t.db")
        self._extra = [again]
        self.assertEqual(again.device.device, first)

        other = Store(self.dir / "other.db")
        self._extra.append(other)
        self.assertNotEqual(other.device.device, first)
        self.assertNotEqual(other.device.path, again.device.path)

    def test_machine_fingerprint_clash_refuses_publish(self):
        self.store.add_box("盒1", 1, 1)
        self.store.flush_device()
        data = json.loads(self.store.device.path.read_text(encoding="utf-8"))
        data["machine"] = "ffffffffffffffff"
        self.store.device.path.write_text(json.dumps(data), encoding="utf-8")
        self.store.conn.close()

        reopened = Store(self.dir / "t.db")
        self._extra = [reopened]
        self.assertEqual(reopened.device_clash, "machine")
        with self.assertRaises(DeviceIdConflict):
            reopened.check_publish()
        # 本地写入不受影响，ops 继续落库
        reopened.add_box("盒2", 1, 1)
        self.assertEqual(
            reopened.conn.execute(
                "SELECT COUNT(*) FROM ops WHERE tbl='boxes'"
            ).fetchone()[0],
            2,
        )

    def test_seq_rollback_clash_and_reset(self):
        self.store.add_box("盒1", 1, 1)
        self.store.flush_device()
        data = json.loads(self.store.device.path.read_text(encoding="utf-8"))
        data["seq"] = int(data["seq"]) + 5
        self.store.device.path.write_text(json.dumps(data), encoding="utf-8")
        self.store.conn.close()

        reopened = Store(self.dir / "t.db")
        self._extra = [reopened]
        self.assertEqual(reopened.device_clash, "seq")
        with self.assertRaises(DeviceIdConflict):
            reopened.check_publish()

        old = reopened.device.device
        new = reopened.reset_device_id()
        self.assertNotEqual(new, old)
        self.assertEqual(reopened.device_clash, "")
        reopened.check_publish()
        devices = {r[0] for r in reopened.conn.execute("SELECT DISTINCT device FROM ops")}
        self.assertEqual(devices, {new})
        reopened.add_box("盒2", 1, 1)
        self.assertEqual(reopened.conn.execute("SELECT DISTINCT device FROM ops").fetchone()[0], new)


class ProjectionTest(OpsBase):
    def test_remote_projection_is_idempotent(self):
        box = self.store.add_box("盒1", 1, 2)
        self.store.set_slot(box, 0, 0, "10K", 100)
        before = st("10K", 100)
        self.store.set_slot(box, 0, 0, "10K", 80)
        self.store.log_stock("编辑格位", [(box, 0, 0, before, st("10K", 80))])

        target = self.extra_store("remote.db")
        apply_ops(target, op_rows(self.store), project=True)
        rows = target.conn.execute("SELECT op_id, device, old_qty, new_qty FROM stock_log").fetchall()
        self.assertTrue(rows)
        self.assertTrue(all(r["op_id"] for r in rows))
        self.assertTrue(all(r["device"] for r in rows))
        self.assertTrue(any(r["old_qty"] == 100 and r["new_qty"] == 80 for r in rows))
        count = len(rows)

        apply_ops(target, op_rows(self.store), project=True)
        self.assertEqual(
            target.conn.execute("SELECT COUNT(*) FROM stock_log").fetchone()[0], count
        )

    def test_adopt_ops_do_not_flood_stock_log(self):
        box_uid = "w" * 32
        device = "cccccccccccc"
        rows = [
            op(f"{device}-00000001", device, 1, 1, "boxes", {"uid": box_uid},
               kind="adopt",
               new={"name": "B", "rows": 1, "cols": 1, "blocks": 1,
                    "cell_w": 25.0, "cell_h": 22.0, "photo": None,
                    "rect": "0,0,1,1", "note": "", "quad": ""}),
            op(f"{device}-00000002", device, 2, 2, "slots",
               {"box": box_uid, "row": 0, "col": 0}, kind="adopt",
               new={"pn": "10K", "qty": 100, "note": "", "spec": "", "voltage": ""}),
        ]
        target = self.extra_store("adopt.db")
        apply_ops(target, rows, project=True)
        self.assertEqual(
            target.conn.execute("SELECT COUNT(*) FROM stock_log").fetchone()[0], 0
        )


if __name__ == "__main__":
    unittest.main()
