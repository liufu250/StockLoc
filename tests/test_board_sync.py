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
from unittest import mock

from stockloc import board_files
from stockloc.dav import DavSettings, build_transport
from stockloc.dav import transport as transport_module
from stockloc.ops import MISSING, encode_key, encode_value
from stockloc.replay import apply_ops, assert_same, dump, op_rows
from stockloc.store import Store
from stockloc.weld_html import HtmlSourceStore, html_path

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

    def test_fab_board_replays_without_inventing_bom_rows(self):
        board_id = self.store.add_bom_board("光板", [], kind="fab")
        self.store.set_bom_board_file(board_id, "fab", "光板.zip", b"Gerber")
        board = self.store.bom_board(board_id)
        target = self.extra()
        self.replay_into(target)
        copied = target.bom_board_by_uid(board.uid)
        self.assertEqual((copied.kind, copied.rows, copied.files), ("fab", 0, board.files))
        self.assertEqual(target.bom_board_items(copied.id), [])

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
        self.a = Store(self.base / "device-a" / "stock.db")
        self.b = Store(self.base / "device-b" / "stock.db")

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

    # ---- 离线 Html（真 3D 的来源）也上云，按库标识分目录 ----
    def test_board_html_travels_under_its_library(self):
        board_id = self.a.add_bom_board("灯板", board_rows(), kind="weld")
        board = self.a.bom_board(board_id)
        html = self.base / "灯板.html"
        html.write_text("<html>3D</html>", encoding="utf-8")
        HtmlSourceStore(html_path(self.a.path)).set(
            "c7acca52adf77161", str(html), board.uid
        )

        result = self.transport(self.a).sync_once()
        self.assertTrue(result.ok, result.errors)
        self.assertEqual(result.board_html_uploaded, 1)
        # 远端路径带着库标识（home）：别的库是另一个目录，看不到这份
        stored = (
            self.server.root / "stockloc" / "home" / "board-html" / f"{board.uid}.html"
        )
        self.assertTrue(stored.is_file())
        self.assertEqual(stored.read_bytes(), b"<html>3D</html>")

        # 内容没变：下一轮不再重传（十几 MB 的东西不能每轮都发）
        again = self.transport(self.a).sync_once()
        self.assertEqual(again.board_html_uploaded, 0)

        # 另一台电脑：同步时把 Html 补到本地，记进 sources（按 uid）
        pulled = self.transport(self.b).sync_once()
        self.assertTrue(pulled.ok, pulled.errors)
        self.assertEqual(pulled.board_html_fetched, 1)
        b_sources = HtmlSourceStore(html_path(self.b.path))
        found = b_sources.find_by_uid(board.uid)
        self.assertIsNotNone(found)
        self.assertEqual(
            found[1], self.b.path.parent / "board_html" / f"{board.uid}.html"
        )
        self.assertEqual(found[1].read_bytes(), b"<html>3D</html>")
        # 补下来之后不再重复拉，也不把它当「本机新文件」传回去
        again = self.transport(self.b).sync_once()
        self.assertEqual(again.board_html_fetched, 0)
        self.assertEqual(again.board_html_uploaded, 0)

    def test_board_files_travel_with_the_board(self):
        """BOM / 制版 / 坐标这些附件也按 sha1 走板图通道，换台电脑补得下来。"""
        board_id = self.a.add_bom_board("灯板", board_rows(), kind="weld")
        self.a.set_bom_board_file(board_id, "bom", "bom.csv", b"parent,child,qty\n")
        self.a.set_bom_board_file(
            board_id, "fab", "fab.zip", b"PK\x03\x04 fake gerber"
        )
        board = self.a.bom_board(board_id)
        result = self.transport(self.a).sync_once()
        self.assertTrue(result.ok, result.errors)
        self.transport(self.b).sync_once()
        copied = self.b.bom_board_by_uid(board.uid)
        self.assertIsNotNone(copied)
        self.assertEqual(sorted(copied.files), ["bom", "fab"])
        self.assertEqual(copied.files["bom"]["name"], "bom.csv")
        self.assertEqual(
            self.b.bom_board_file(copied.id, "fab")[1], b"PK\x03\x04 fake gerber"
        )

    def test_html_removal_and_explicit_same_file_restore_across_two_devices(self):
        board = self.a.bom_board(self.a.add_bom_board("光板", [], kind="fab"))
        original = self.base / "原始导出.html"
        original.write_bytes(b"<html>board</html>")
        board_files.set_html(self.a, board, original)
        self.assertEqual(self.transport(self.a).sync_once().board_html_uploaded, 1)
        self.assertEqual(self.transport(self.b).sync_once().board_html_fetched, 1)
        copied = self.b.bom_board_by_uid(board.uid)
        cache = board_files.html_of(self.b, copied)
        self.assertEqual(cache.read_bytes(), original.read_bytes())
        remote = self.server.root / "stockloc" / "home" / "board-html" / cache.name
        marker = remote.with_suffix(".deleted")

        self.assertTrue(board_files.forget_html(self.a, board))
        for device in (self.a, self.b, self.a, self.b):
            result = self.transport(device).sync_once()
            self.assertEqual(result.warnings, [])
            self.assertIsNone(board_files.html_of(device, device.bom_board_by_uid(board.uid)))
            self.assertTrue(marker.is_file())
            self.assertFalse(remote.exists())
        self.assertFalse(cache.exists())
        self.assertEqual(original.read_bytes(), b"<html>board</html>")

        self.assertTrue(board_files.set_html(self.a, board, original))
        self.assertEqual(self.transport(self.a).sync_once().board_html_uploaded, 1)
        self.assertEqual(self.transport(self.b).sync_once().board_html_fetched, 1)
        self.assertFalse(marker.exists())
        for device in (self.a, self.b):
            self.assertEqual(HtmlSourceStore(html_path(device.path)).restored_uids(), set())
            again = self.transport(device).sync_once()
            self.assertEqual((again.board_html_uploaded, again.board_html_fetched), (0, 0))
            self.assertEqual(board_files.html_of(device, device.bom_board_by_uid(board.uid)).read_bytes(), original.read_bytes())

    def test_remote_removal_only_affects_known_board_and_wins_over_stale_source(self):
        board = self.a.bom_board(self.a.add_bom_board("灯板", board_rows(), kind="weld"))
        original = self.base / "原始导出.html"
        original.write_bytes(b"original")
        board_files.set_html(self.a, board, original)
        self.transport(self.a).sync_once()
        self.transport(self.b).sync_once()
        copied = self.b.bom_board_by_uid(board.uid)
        local_copy = board_files.html_of(self.b, copied)
        # 一台离线机器上的旧文件有变化，不能把另一台已删掉的附件自动传回来。
        local_copy.write_bytes(b"stale")
        board_files.forget_html(self.a, board)
        self.transport(self.a).sync_once()
        foreign = local_copy.with_name("other-board.html")
        foreign.write_bytes(b"other library")
        sources = HtmlSourceStore(html_path(self.b.path))
        sources.set_file("other-board", foreign)
        sources.drop_uid("gone-board")
        remote = self.server.root / "stockloc" / "home" / "board-html"
        (remote / "other-board.deleted").write_bytes(b"")
        (remote / "gone-board.html").write_bytes(b"keep")
        self.assertEqual(self.transport(self.b).sync_once().board_html_uploaded, 0)
        self.assertIsNone(board_files.html_of(self.b, copied))
        self.assertFalse(local_copy.exists())
        sources.reload()
        self.assertEqual(sources.find_by_uid("other-board"), ("", foreign))
        self.assertEqual(foreign.read_bytes(), b"other library")
        self.assertEqual((remote / "gone-board.html").read_bytes(), b"keep")
        self.assertFalse((remote / "gone-board.deleted").exists())
        self.assertEqual(original.read_bytes(), b"original")

    def test_html_delete_retries_without_destroying_the_unmarked_remote_file(self):
        board = self.a.bom_board(self.a.add_bom_board("灯板", board_rows()))
        cache = board_files.save_html(self.a, board, "灯板.html", b"original")
        self.transport(self.a).sync_once()
        remote = self.server.root / "stockloc" / "home" / "board-html" / cache.name
        marker = remote.with_suffix(".deleted")
        board_files.forget_html(self.a, board)
        transport = self.transport(self.a)
        put = transport.client.put

        def fail_marker(rel, data):
            if rel.endswith(".deleted"):
                raise transport_module.DavError("marker offline")
            put(rel, data)

        with mock.patch.object(transport.client, "put", side_effect=fail_marker):
            self.assertIn("marker offline", " ".join(transport.sync_once().warnings))
        self.assertFalse(marker.exists())
        self.assertEqual(remote.read_bytes(), b"original")

        transport = self.transport(self.a)
        with mock.patch.object(transport.client, "delete", side_effect=transport_module.DavError("delete offline")):
            self.assertIn("delete offline", " ".join(transport.sync_once().warnings))
        self.assertTrue(marker.is_file())
        self.assertEqual(remote.read_bytes(), b"original")
        stamp = marker.stat().st_mtime_ns
        self.assertEqual(self.transport(self.a).sync_once().warnings, [])
        self.assertFalse(remote.exists())
        self.assertFalse(cache.exists())
        self.assertEqual(marker.stat().st_mtime_ns, stamp)

    def test_explicit_restore_without_intervening_sync_bypasses_the_old_hash(self):
        board = self.a.bom_board(self.a.add_bom_board("灯板", board_rows()))
        original = self.base / "灯板.html"
        original.write_bytes(b"same bytes")
        board_files.set_html(self.a, board, original)
        self.assertEqual(self.transport(self.a).sync_once().board_html_uploaded, 1)
        board_files.forget_html(self.a, board)
        board_files.set_html(self.a, board, original)
        self.assertEqual(self.transport(self.a).sync_once().board_html_uploaded, 1)
        self.assertEqual(self.transport(self.a).sync_once().board_html_uploaded, 0)

    def test_missing_board_file_bytes_are_refetched(self):
        board_id = self.a.add_bom_board("灯板", board_rows(), kind="weld")
        self.a.set_bom_board_file(board_id, "bom", "bom.csv", b"a,b")
        self.transport(self.a).sync_once()
        self.transport(self.b).sync_once()
        copied = self.b.bom_board_by_uid(self.a.bom_board(board_id).uid)
        sha1 = copied.files["bom"]["sha1"]
        self.b.conn.execute(
            "DELETE FROM bom_board_images WHERE sha1=?", (sha1,)
        )
        self.b.conn.commit()
        self.assertIsNone(self.b.bom_board_file(copied.id, "bom"))
        again = self.transport(self.b).sync_once()
        self.assertEqual(again.board_images_fetched, 1)
        self.assertEqual(self.b.bom_board_file(copied.id, "bom")[1], b"a,b")

    def test_board_files_are_isolated_between_libraries(self):
        """另一个库名（work）看不到 home 库的附件：目录都不同。"""
        board_id = self.a.add_bom_board("灯板", board_rows(), kind="weld")
        self.a.set_bom_board_file(board_id, "fab", "fab.zip", b"payload")
        self.transport(self.a).sync_once()
        home_dir = self.server.root / "stockloc" / "home" / "board-images"
        self.assertTrue(home_dir.is_dir())
        self.assertTrue(any(home_dir.iterdir()))
        # 另一台只有 work 库的机器：板图目录根本不存在，更拉不到东西
        c = Store(self.base / "c.db")
        try:
            work = build_transport(
                c,
                DavSettings(
                    enabled=True,
                    base_url=self.server.base_url,
                    username="tester",
                    password="secret",
                    library="work",
                ),
                retry_delays=(),
            )
            result = work.sync_once()
            self.assertEqual(result.board_images_fetched, 0)
            self.assertIsNone(
                c.bom_board_by_uid(self.a.bom_board(board_id).uid)
            )
        finally:
            c.conn.close()
        # work 库自己的板图目录是空的：home 那份附件没有跑过来
        work_dir = self.server.root / "stockloc" / "work" / "board-images"
        self.assertEqual(sorted(work_dir.iterdir()) if work_dir.is_dir() else [], [])

    def test_old_snapshot_without_files_keeps_local_attachments(self):
        """老客户端（快照里没有 files）写回来时，不能把本机的附件抹掉。"""
        from stockloc.replay import _apply_board

        board_id = self.a.add_bom_board("灯板", board_rows(), kind="weld")
        self.a.set_bom_board_file(board_id, "fab", "fab.zip", b"payload")
        board = self.a.bom_board(board_id)
        payload = self.a._board_payload(board_id)
        payload.pop("files")
        op = {
            "op_id": "legacy-1",
            "device": self.a.device.device,
            "seq": 1,
            "hlc": "0000000000001-0000-000000000000",
            "action": "改板子",
            "tbl": "boards",
            "key": {"uid": board.uid},
            "key_json": encode_key({"uid": board.uid}),
            "field": "",
            "kind": "set",
            "old": MISSING,
            "new": payload,
            "old_json": encode_value(MISSING),
            "new_json": encode_value(payload),
            "delta": None,
        }
        _apply_board(self.a, op)
        self.assertEqual(self.a.bom_board(board.id).files["fab"]["name"], "fab.zip")
        # 键在（哪怕是空对象）就按它覆盖：这是新客户端「把附件删掉」的表达
        # （时钟要比上一条晚，否则会被 LWW 挡住 —— 现实里后写的本来就晚）
        newer = dict(op, hlc="9999999999999-0000-000000000000")
        newer["new"] = dict(payload, files={})
        _apply_board(self.a, newer)
        self.assertEqual(self.a.bom_board(board.id).files, {})

    def test_board_html_is_not_crossed_between_libraries(self):
        """换了库标识就是另一套目录：别人的 3D 版图不该被拉过来。"""
        board_id = self.a.add_bom_board("灯板", board_rows(), kind="weld")
        board = self.a.bom_board(board_id)
        html = self.base / "灯板.html"
        html.write_text("<html>3D</html>", encoding="utf-8")
        HtmlSourceStore(html_path(self.a.path)).set("abc", str(html), board.uid)
        self.transport(self.a).sync_once()

        other = build_transport(
            self.b,
            DavSettings(
                enabled=True,
                base_url=self.server.base_url,
                username="tester",
                password="secret",
                library="work",
            ),
            retry_delays=(),
        )
        pulled = other.sync_once()
        self.assertEqual(pulled.board_html_fetched, 0)
        self.assertIsNone(
            HtmlSourceStore(html_path(self.b.path)).find_by_uid(board.uid)
        )
        self.assertFalse((self.b.path.parent / "board_html").exists())

    def test_legacy_source_record_uploads_under_the_board_uid(self):
        """v1 的来源记录没记 uid：按来源里的标识前缀也能找回档案，照样上云。"""
        board_id = self.a.add_bom_board(
            "灯板", board_rows(), kind="weld", source="焊接辅助 · 891c9adf75"
        )
        board = self.a.bom_board(board_id)
        html = self.base / "灯板.html"
        html.write_text("<html>3D</html>", encoding="utf-8")
        # 只记板子标识（来源里那 10 位在前），v1 记录没有 uid
        HtmlSourceStore(html_path(self.a.path)).set(
            "891c9adf7544570c", str(html)
        )
        result = self.transport(self.a).sync_once()
        self.assertTrue(result.ok, result.errors)
        self.assertEqual(result.board_html_uploaded, 1)
        self.assertTrue(
            (
                self.server.root
                / "stockloc"
                / "home"
                / "board-html"
                / f"{board.uid}.html"
            ).is_file()
        )

    def test_oversized_board_html_is_skipped(self):
        board_id = self.a.add_bom_board("灯板", board_rows(), kind="weld")
        board = self.a.bom_board(board_id)
        html = self.base / "big.html"
        html.write_bytes(b"x" * 1024)
        HtmlSourceStore(html_path(self.a.path)).set("abc", str(html), board.uid)
        transport = self.transport(self.a)
        with mock.patch.object(transport_module, "HTML_MAX_BYTES", 100):
            result = transport.sync_once()
        self.assertEqual(result.board_html_uploaded, 0)
        self.assertTrue(any("超过上限" in text for text in result.warnings))


if __name__ == "__main__":
    unittest.main()
