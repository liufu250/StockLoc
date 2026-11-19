"""板子库 + 焊接进度进同步：op 生成、重放、WebDAV 跨库对账、板图内容寻址。

这一层的断言都对着 docs/同步方案.md §5（字段级 LWW、可重放）与
docs/远程同步方案.md §4.1（同一个 op 从几条传输到达都幂等）：
板子档案和焊接进度只用「整份快照一条 op」，所以 LWW 的粒度就是整块板。
"""

from __future__ import annotations

try:  # 无头 + 禁弹窗（tests/support.py）：discover 与 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401


import json
import tempfile
import unittest
from pathlib import Path

from stockloc.dav import DavSettings, build_transport
from stockloc.ops import encode_key, encode_value
from stockloc.replay import apply_ops, assert_same, dump, op_rows
from stockloc.store import Store

# tests/test_dav_transport.py 里的假 WebDAV 服务器（同进程、同协议边界）
from tests.test_dav_transport import FakeDav


def board_rows() -> list[dict]:
    return [
        {
            "parent": "PCB-LED",
            "child": "10K-0603",
            "qty": 2,
            "refs": ["R1", "R2"],
            "value": "10K",
            "footprint": "0603",
        }
    ]


class BoardOpBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.store = Store(self.dir / "a.db")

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

    def extra(self, name: str = "b.db") -> Store:
        store = Store(self.dir / name)
        self._extra = getattr(self, "_extra", []) + [store]
        return store

    def replay_into(self, target: Store) -> int:
        return apply_ops(target, op_rows(self.store))


class BoardWriteTest(BoardOpBase):
    def test_add_store_and_delete_record_ops(self):
        board_id = self.store.add_bom_board("灯板", board_rows(), source="weld")
        uid = self.store.bom_board(board_id).uid
        self.assertTrue(uid)
        created = self.store.conn.execute(
            "SELECT * FROM ops WHERE tbl='boards' ORDER BY seq"
        ).fetchall()
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0]["kind"], "create")
        self.assertEqual(json.loads(created[0]["key_json"]), {"uid": uid})
        payload = json.loads(created[0]["new_json"])
        self.assertEqual(payload["name"], "灯板")
        self.assertEqual(payload["kind"], "bom")
        self.assertIn("10K-0603", payload["rows_json"])

        self.store.rename_bom_board(board_id, "灯板 v2")
        renamed = [
            r
            for r in self.store.conn.execute("SELECT * FROM ops WHERE tbl='boards'").fetchall()
            if r["kind"] == "set"
        ]
        self.assertEqual(len(renamed), 1)
        self.assertEqual(json.loads(renamed[0]["new_json"])["name"], "灯板 v2")

        self.store.delete_bom_board(board_id)
        deleted = [
            r
            for r in self.store.conn.execute(
                "SELECT * FROM ops WHERE tbl='boards' AND kind='del'"
            ).fetchall()
        ]
        self.assertEqual(len(deleted), 1)
        self.assertEqual(json.loads(deleted[0]["key_json"]), {"uid": uid})

    def test_no_op_when_nothing_changed(self):
        board_id = self.store.add_bom_board("灯板", board_rows())
        before = self.store.conn.execute("SELECT COUNT(*) FROM ops").fetchone()[0]
        self.store.rename_bom_board(board_id, "灯板")
        self.store.set_bom_board_image(board_id, None)
        self.assertEqual(
            self.store.conn.execute("SELECT COUNT(*) FROM ops").fetchone()[0], before
        )

    def test_board_image_is_content_addressed(self):
        board_id = self.store.add_bom_board("灯板", board_rows())
        sha1 = "ab" * 20
        self.store.cache_board_image(sha1, b"PNG-REMOTE")
        self.store.conn.execute(
            "UPDATE bom_boards SET image_sha1=? WHERE id=?", (sha1, board_id)
        )
        self.store.conn.commit()
        self.assertEqual(self.store.bom_board_image(board_id), b"PNG-REMOTE")
        self.assertTrue(self.store.bom_board(board_id).has_image)
        # 本机有字节：同步时的上传候选里能看到它
        self.assertIsNotNone(self.store.board_image_bytes(sha1))

    def test_rename_and_image_ops_replay(self):
        board_id = self.store.add_bom_board("灯板", board_rows(), kind="weld")
        self.store.set_bom_board_image(board_id, b"PNG-DATA")
        self.store.rename_bom_board(board_id, "灯板 v2")
        target = self.extra()
        self.assertGreater(self.replay_into(target), 0)
        assert_same(dump(self.store), dump(target), "板子库回放")
        # 图片字节不进 op：重放库只有 sha1 指向的内容地址，字节必须能补
        replayed = target.bom_board_by_uid(self.store.bom_board(board_id).uid)
        self.assertIsNotNone(replayed)
        self.assertEqual(replayed.name, "灯板 v2")
        self.assertTrue(replayed.image_sha1)
        self.assertIsNone(target.bom_board_image(replayed.id))


class WeldProgressTest(BoardOpBase):
    def record(self) -> dict:
        return {
            "picked": {"R1,R2|10K|0603": [0, 0, 1]},
            "solder": [
                {"token": "R1,R2|10K|0603", "box": "0", "row": 0, "col": 1,
                 "before": 5.0, "used": 2.0}
            ],
            "welded": ["C1|100nF|0603"],
        }

    def test_record_roundtrip_and_replay(self):
        self.assertTrue(self.store.weld_record("board-key-a") is None)
        self.store.set_weld_record("board-key-a", self.record())
        self.assertEqual(self.store.weld_records()["board-key-a"]["welded"],
                         ["C1|100nF|0603"])
        target = self.extra()
        self.assertGreater(self.replay_into(target), 0)
        assert_same(dump(self.store), dump(target), "焊接进度回放")
        self.assertEqual(target.weld_record("board-key-a"), self.record())

    def test_same_board_newer_write_wins(self):
        self.store.set_weld_record("board-key-a", {"welded": ["R1"]})
        rows = op_rows(self.store)
        self.store.set_weld_record("board-key-a", {"welded": ["R1", "R2"]})
        newer = op_rows(self.store)[len(rows):]
        target = self.extra()
        # 反着重放：老的那条后到，但 hlc 更小 → 不该盖掉新的
        apply_ops(target, list(reversed(newer + rows)))
        self.assertEqual(target.weld_record("board-key-a")["welded"], ["R1", "R2"])

    def test_clearing_a_board_leaves_a_tombstone(self):
        self.store.set_weld_record("board-key-a", self.record())
        self.store.set_weld_record("board-key-a", None)
        target = self.extra()
        self.replay_into(target)
        self.assertIsNone(target.weld_record("board-key-a"))
        assert_same(dump(self.store), dump(target), "清空焊接进度回放")

    def test_empty_record_is_refused_quietly(self):
        before = self.store.conn.execute("SELECT COUNT(*) FROM ops").fetchone()[0]
        self.store.set_weld_record("", self.record())
        self.assertEqual(
            self.store.conn.execute("SELECT COUNT(*) FROM ops").fetchone()[0], before
        )


class DavBoardSyncTest(unittest.TestCase):
    """两台电脑经假 WebDAV 交换板子库与焊接进度（含板图字节）。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.server = FakeDav(self.base / "webdav")
        self.a = Store(self.base / "a.db")
        self.b = Store(self.base / "b.db")

    def tearDown(self):
        for store in (self.a, self.b):
            try:
                store.conn.close()
            except Exception:
                pass
        self.server.stop()
        self.tmp.cleanup()

    def transport(self, store: Store):
        return build_transport(
            store,
            DavSettings(
                enabled=True,
                base_url=self.server.base_url,
                username="tester",
                password="secret",
                library="home",
            ),
            retry_delays=(),
        )

    def test_board_and_weld_progress_travel(self):
        board_id = self.a.add_bom_board(
            "灯板", board_rows(), kind="weld", image=b"\x89PNG-fake"
        )
        self.a.set_weld_record("board-key-a", {"welded": ["R1"]})
        before = {r["op_id"] for r in op_rows(self.a)}
        result = self.transport(self.a).sync_once()
        self.assertTrue(result.ok, result.errors)
        self.assertGreaterEqual(result.published_ops, 2)  # 板子档案 + 焊接进度
        self.assertEqual(result.board_images_uploaded, 1)

        pulled = self.transport(self.b).sync_once()
        self.assertTrue(pulled.ok, pulled.errors)
        self.assertGreaterEqual(pulled.pulled_ops, 2)
        # 板子库：换了设备、换了自增 id，但 uid 一样
        uid = self.a.bom_board(board_id).uid
        copied = self.b.bom_board_by_uid(uid)
        self.assertIsNotNone(copied)
        self.assertEqual(copied.name, "灯板")
        self.assertEqual(copied.rows, 1)
        # 板图字节按 sha1 补齐
        self.assertEqual(
            self.b.bom_board_image(copied.id), b"\x89PNG-fake"
        )
        self.assertEqual(pulled.board_images_fetched, 1)
        # 焊接进度：手机上接着焊同一块板
        self.assertEqual(self.b.weld_record("board-key-a"), {"welded": ["R1"]})
        # 两边最终状态一致（图片字节不进 dump，只比 sha1）
        assert_same(dump(self.a), dump(self.b), "双库对账")
        self.assertTrue(before)

        # 反向：B 改焊接进度 + 删板，A 也能看到
        self.b.set_weld_record("board-key-a", {"welded": ["R1", "R2"]})
        self.b.delete_bom_board(copied.id)
        self.transport(self.b).sync_once()
        self.transport(self.a).sync_once()
        self.assertIsNone(self.a.bom_board_by_uid(uid))
        self.assertEqual(
            self.a.weld_record("board-key-a"), {"welded": ["R1", "R2"]}
        )

    def test_missing_board_image_is_refetched(self):
        board_id = self.a.add_bom_board("灯板", board_rows(), image=b"\x89PNG-fake")
        self.transport(self.a).sync_once()
        self.transport(self.b).sync_once()
        copied = self.b.bom_board_by_uid(self.a.bom_board(board_id).uid)
        self.assertIsNotNone(copied)
        # 模拟手机/另一台机器把字节清了（只留 sha1）：下一轮同步补回来
        self.b.conn.execute(
            "DELETE FROM bom_board_images WHERE sha1=?", (copied.image_sha1,)
        )
        self.b.conn.commit()
        self.assertIsNone(self.b.bom_board_image(copied.id))
        again = self.transport(self.b).sync_once()
        self.assertEqual(again.board_images_fetched, 1)
        self.assertEqual(self.b.bom_board_image(copied.id), b"\x89PNG-fake")


if __name__ == "__main__":
    unittest.main()
