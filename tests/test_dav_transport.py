"""WebDAV 中转传输层：用本地假 WebDAV 服务器跑双库对账。

不联网：``ThreadingHTTPServer`` 把 PUT/GET/MOVE/PROPFIND/MKCOL/DELETE 映射到
一个临时目录，行为按 RFC 4918 的最小集：

* PROPFIND ``Depth: 0/1`` 返回 207 + ``<D:multistatus>``；
* ``MOVE`` 带 ``Overwrite: F`` 时目标已存在返回 412；
* ``MKCOL`` 已存在返回 405，父目录缺失返回 409；
* ``PUT`` 带 ``If-None-Match: *`` 且目标存在返回 412。

这些正是真机 WebDAV（坚果云 / Nextcloud）上会遇到的语义边界；差别见交付说明。
"""

try:  # 无头 + 禁弹窗（tests/support.py）
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401


import gzip
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from stockloc.dav import DavSettings, build_transport
from stockloc.replay import assert_same, diff, dump
from stockloc.store import Store

PREFIX = "/dav"


class _FakeDavHandler(BaseHTTPRequestHandler):
    root: Path

    protocol_version = "HTTP/1.1"
    server_version = "FakeDav/1.0"

    # ---------------- 工具 ----------------
    def log_message(self, *args):  # 测试里不要往 stderr 刷请求日志
        pass

    def _local(self) -> Path | None:
        raw = unquote(urlsplit(self.path).path)
        if not raw.startswith(PREFIX):
            return None
        rel = raw[len(PREFIX) :].strip("/")
        root = self.root.resolve()
        target = (root / rel).resolve() if rel else root
        if target != root and root not in target.parents:
            return None
        return target

    def _send(self, status: int, body: bytes = b"", content_type: str = "text/plain"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _href(self, path: Path, is_dir: bool) -> str:
        # _local() 返回的是 resolve() 过的路径；macOS 的 /var 是 /private/var 的
        # 软链接，两边都 resolve 才不会 relative_to 报「不在子目录里」。
        rel = path.resolve().relative_to(self.root.resolve()).as_posix()
        href = f"{PREFIX}/" + quote(rel, safe="/")
        if is_dir and not href.endswith("/"):
            href += "/"
        return href

    # ---------------- 方法 ----------------
    def do_PROPFIND(self):
        target = self._local()
        if target is None or not target.exists():
            return self._send(404)
        items = [target]
        depth = (self.headers.get("Depth") or "0").strip()
        if depth != "0" and target.is_dir():
            items += sorted(target.iterdir(), key=lambda item: item.name)
        parts = [
            '<?xml version="1.0" encoding="utf-8"?>',
            '<D:multistatus xmlns:D="DAV:">',
        ]
        for item in items:
            is_dir = item.is_dir()
            href = self._href(item, is_dir)
            parts.append(
                "<D:response><D:href>"
                + href
                + "</D:href><D:propstat><D:prop><D:resourcetype>"
                + ("<D:collection/>" if is_dir else "")
                + "</D:resourcetype>"
                + (
                    ""
                    if is_dir
                    else f"<D:getcontentlength>{item.stat().st_size}</D:getcontentlength>"
                    f"<D:getetag>\"{item.stat().st_mtime_ns}\"</D:getetag>"
                )
                + "</D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>"
            )
        parts.append("</D:multistatus>")
        body = "".join(parts).encode("utf-8")
        self._send(207, body, "application/xml; charset=utf-8")

    def do_GET(self):
        target = self._local()
        if target is None or not target.is_file():
            return self._send(404)
        self._send(200, target.read_bytes(), "application/octet-stream")

    def do_PUT(self):
        target = self._local()
        if target is None:
            return self._send(400)
        if self.headers.get("If-None-Match") == "*" and target.exists():
            return self._send(412)
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
        self._send(201)

    def do_MOVE(self):
        source = self._local()
        destination = self.headers.get("Destination") or ""
        raw = unquote(urlsplit(destination).path)
        if not raw.startswith(PREFIX):
            return self._send(400)
        rel = raw[len(PREFIX) :].strip("/")
        root = self.root.resolve()
        target = (root / rel).resolve() if rel else root
        if source is None or not source.exists():
            return self._send(404)
        if target.exists() and (self.headers.get("Overwrite") or "T").upper() == "F":
            return self._send(412)
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(source, target)
        self._send(204)

    def do_MKCOL(self):
        target = self._local()
        if target is None:
            return self._send(400)
        if target.exists():
            return self._send(405)
        if not target.parent.exists():
            return self._send(409)
        target.mkdir()
        self._send(201)

    def do_DELETE(self):
        target = self._local()
        if target is None or not target.exists():
            return self._send(404)
        if target.is_dir():
            try:
                target.rmdir()
            except OSError:
                return self._send(409)
        else:
            target.unlink()
        self._send(204)


# 坚果云在父目录缺失时对 PROPFIND 返回 409 + AncestorsNotFound（不是 RFC 的 404）；
# 真机首次建库（stockloc/ 还不存在）就会走到这条分支。
ANCESTORS_NOT_FOUND = (
    '<?xml version="1.0" encoding="UTF-8" standalone="no"?>'
    '<d:error xmlns:d="DAV:" xmlns:s="http://ns.jianguoyun.com">'
    "<s:exception>AncestorsNotFound</s:exception>"
    "<s:message>The ancestors of this location does not found</s:message></d:error>"
).encode("utf-8")


class _JianguoHandler(_FakeDavHandler):
    """模拟坚果云：目标不存在且父目录也缺失时 PROPFIND 返回 409。"""

    def do_PROPFIND(self):
        target = self._local()
        if target is not None and not target.exists() and not target.parent.exists():
            return self._send(
                409, ANCESTORS_NOT_FOUND, "application/xml; charset=utf-8"
            )
        return super().do_PROPFIND()


class FakeDav:
    """把假服务器与它背后的临时目录绑在一起。"""

    handler_base = _FakeDavHandler

    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        handler = type("_Handler", (self.handler_base,), {"root": self.root})
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(
            target=lambda: self.httpd.serve_forever(poll_interval=0.05), daemon=True
        )
        self.thread.start()
        host, port = self.httpd.server_address[:2]
        self.base_url = f"http://{host}:{port}{PREFIX}/"

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


class JianguoFakeDav(FakeDav):
    """像坚果云一样对缺失祖先目录回 409 的假服务器。"""

    handler_base = _JianguoHandler


class DavTransportBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.server = FakeDav(self.dir / "webdav")
        self._stores: list[Store] = []

    def tearDown(self):
        for store in self._stores:
            try:
                store.conn.close()
            except Exception:
                pass
        self.server.stop()
        self.tmp.cleanup()

    # ---------------- 脚手架 ----------------
    def new_store(self, name: str) -> Store:
        store = Store(self.dir / f"{name}.db")
        self._stores.append(store)
        return store

    def sync(self, store: Store, library: str = "lib1"):
        settings = DavSettings(
            enabled=True,
            base_url=self.server.base_url,
            username="tester",
            password="secret",
            library=library,
        )
        return build_transport(store, settings, retry_delays=())

    def library_dir(self, library: str = "lib1") -> Path:
        return self.server.root / "stockloc" / library

    def device_dir(self, store: Store, library: str = "lib1") -> Path:
        return self.library_dir(library) / "devices" / store.device.device

    def segments(self, store: Store, library: str = "lib1") -> list[Path]:
        folder = self.device_dir(store, library)
        if not folder.is_dir():
            return []
        return sorted(folder.glob("*"), key=lambda item: item.name)

    def ops_count(self, store: Store) -> int:
        return int(store.conn.execute("SELECT COUNT(*) FROM ops").fetchone()[0])

    def manifest(self, library: str = "lib1") -> dict:
        path = self.library_dir(library) / "manifest.json"
        return json.loads(path.read_text(encoding="utf-8"))


class RoundTripTest(DavTransportBase):
    def test_two_stores_both_directions(self):
        a = self.new_store("A")
        b = self.new_store("B")
        box = a.add_box("盒1", 2, 3)
        a.set_slot(box, 0, 0, "10K", 100, note="新到")
        a.set_slot(box, 0, 1, "100nF", 50, spec="0603")

        ta = self.sync(a)
        tb = self.sync(b)
        ta.sync_once()
        first_segments = self.segments(a)
        self.assertTrue(first_segments, "A 应该发布了段文件")
        first_bytes = {path.name: path.read_bytes() for path in first_segments}

        tb.sync_once()
        assert_same(dump(a), dump(b), "A → B")

        # B 改同一格，再回到 A
        box_b = b.boxes()[0].id
        b.set_slot(box_b, 0, 0, "10K", 80, note="B 改")
        tb.sync_once()
        ta.sync_once()
        assert_same(dump(a), dump(b), "B → A")

        snapshot = dump(a)
        self.assertEqual(snapshot["boxes"].__len__(), 1)
        self.assertEqual(len(snapshot["slots"]), 2)
        self.assertEqual(
            snapshot["slots"][f"{next(iter(snapshot['boxes']))}/0/0"]["qty"], 80
        )
        # 段文件发布后不可变：原文件还在就逐字节相同；被压实过则 .gz 解压后相同
        for name, expected in first_bytes.items():
            plain = self.device_dir(a) / name
            archived = plain.with_name(plain.name + ".gz")
            if plain.exists():
                self.assertEqual(plain.read_bytes(), expected)
            else:
                self.assertTrue(archived.exists(), "段既不在原处也没有归档")
                self.assertEqual(gzip.decompress(archived.read_bytes()), expected)

    def test_three_arrival_orders_converge(self):
        for index, sequence in enumerate(
            (("A", "B", "A"), ("B", "A", "B"), ("A", "B", "A", "B"))
        ):
            library = f"order{index}"
            with self.subTest(sequence=sequence, library=library):
                a = self.new_store(f"A{index}")
                b = self.new_store(f"B{index}")
                box = a.add_box("盒", 1, 2)
                a.set_slot(box, 0, 0, "10K", 100)
                ta = self.sync(a, library)
                tb = self.sync(b, library)
                # 先让两边都拿到初始状态
                ta.sync_once()
                tb.sync_once()
                # 两边并发改：A 改数量，B 改数量+备注
                a.set_slot(box, 0, 0, "10K", 80)
                b.set_slot(b.boxes()[0].id, 0, 0, "10K", 90, note="B备注")
                for side in sequence:
                    (ta if side == "A" else tb).sync_once()
                assert_same(dump(a), dump(b), f"顺序 {sequence}")
                cell = dump(a)["slots"][f"{next(iter(dump(a)['boxes']))}/0/0"]
                self.assertEqual(cell["note"], "B备注")  # 字段级：A 没改备注，不该丢

    def test_repeated_pull_is_idempotent(self):
        a = self.new_store("A")
        b = self.new_store("B")
        box = a.add_box("盒1", 1, 2)
        a.set_slot(box, 0, 0, "10K", 100)
        ta, tb = self.sync(a), self.sync(b)
        ta.sync_once()
        tb.sync_once()
        count = self.ops_count(b)
        self.assertGreater(count, 0)
        for _ in range(3):
            tb.sync_once()
        self.assertEqual(self.ops_count(b), count)
        assert_same(dump(a), dump(b), "重复拉取")


class FailureTest(DavTransportBase):
    def test_truncated_segment_is_skipped_without_advancing(self):
        a = self.new_store("A")
        b = self.new_store("B")
        box = a.add_box("盒1", 1, 2)
        a.set_slot(box, 0, 0, "10K", 100)
        ta, tb = self.sync(a), self.sync(b)
        ta.sync_once()

        segment = self.segments(a)[-1]
        data = segment.read_bytes()
        segment.write_bytes(data[: len(data) // 2])  # 末行没有换行 = 没传完

        result = tb.sync_once()
        self.assertEqual(result.pulled_ops, 0)
        self.assertEqual(self.ops_count(b), 0)
        self.assertTrue(result.warnings)
        state = json.loads(
            (self.dir / "sync_state-B.json").read_text(encoding="utf-8")
        )
        self.assertEqual(state["cursors"].get(a.device.device, 0), 0)

        # 服务器上的段恢复完整后，下一轮可以正常拉
        segment.write_bytes(data)
        result = tb.sync_once()
        self.assertGreater(result.applied_ops, 0)
        assert_same(dump(a), dump(b), "恢复后")

    def test_bad_json_line_is_skipped(self):
        a = self.new_store("A")
        b = self.new_store("B")
        box = a.add_box("盒1", 1, 2)
        a.set_slot(box, 0, 0, "10K", 100)
        ta, tb = self.sync(a), self.sync(b)
        ta.sync_once()

        segment = self.segments(a)[-1]
        with open(segment, "ab") as handle:
            handle.write(b'{"v":1,"broken"\n')

        result = tb.sync_once()
        self.assertTrue(result.errors, "坏行应该被记录")
        self.assertGreater(result.applied_ops, 0)
        assert_same(dump(a), dump(b), "坏行之外的数据")

    def test_unknown_op_version_stops_at_that_op(self):
        a = self.new_store("A")
        b = self.new_store("B")
        box = a.add_box("盒1", 1, 2)
        a.set_slot(box, 0, 0, "10K", 100)
        ta, tb = self.sync(a), self.sync(b)
        ta.sync_once()

        segment = self.segments(a)[-1]
        lines = segment.read_text(encoding="utf-8").splitlines()
        last = json.loads(lines[-1])
        last["v"] = 99
        lines[-1] = json.dumps(last, ensure_ascii=False, separators=(",", ":"))
        segment.write_text("\n".join(lines) + "\n", encoding="utf-8")

        result = tb.sync_once()
        self.assertTrue(result.need_upgrade)
        self.assertTrue(result.errors)
        self.assertEqual(self.ops_count(b), len(lines) - 1)
        state = json.loads(
            (self.dir / "sync_state-B.json").read_text(encoding="utf-8")
        )
        self.assertEqual(state["cursors"].get(a.device.device, 0), int(last["seq"]) - 1)
        self.assertTrue(state["need_upgrade"])

    def test_gap_waits_instead_of_skipping(self):
        a = self.new_store("A")
        b = self.new_store("B")
        box = a.add_box("盒1", 1, 2)
        ta, tb = self.sync(a), self.sync(b)
        ta.sync_once()
        a.set_slot(box, 0, 0, "10K", 100)
        ta.sync_once()
        segments = self.segments(a)
        self.assertGreaterEqual(len(segments), 2)
        segments[0].unlink()  # 人为删掉第一段，制造"中间缺段"

        result = tb.sync_once()
        self.assertEqual(self.ops_count(b), 0)
        self.assertTrue(any("缺段" in line for line in result.warnings))


class CompactionTest(DavTransportBase):
    def test_compaction_keeps_tombstones(self):
        a = self.new_store("A")
        b = self.new_store("B")
        box = a.add_box("盒1", 1, 2)
        a.set_slot(box, 0, 0, "10K", 100)
        a.set_slot(box, 0, 1, "100nF", 50)
        ta, tb = self.sync(a), self.sync(b)
        ta.sync_once()
        tb.sync_once()

        # A 删掉一格：产生墓碑 op（field='' kind='del'）
        a.clear_slot(box, 0, 1)
        ta.sync_once()
        tb.sync_once()
        assert_same(dump(a), dump(b), "删除后")

        manifest = self.manifest()
        self.assertEqual(
            manifest["devices"][b.device.device]["acked"][a.device.device],
            int(a.conn.execute("SELECT MAX(seq) FROM ops").fetchone()[0]),
        )

        ta.sync_once()  # 触发压实
        own = self.device_dir(a)
        self.assertFalse(list(own.glob("*.jsonl")), "段应该都归档成 .gz")
        self.assertTrue(list(own.glob("*.jsonl.gz")))

        # 新设备只靠 .gz 也要拿到同样的状态（墓碑没丢，格子不会复活）
        c = self.new_store("C")
        tc = self.sync(c)
        tc.sync_once()
        assert_same(dump(a), dump(c), "新设备读归档段")
        self.assertEqual(diff(dump(a), dump(c)), [])

    def test_revoked_device_does_not_block_watermark(self):
        a = self.new_store("A")
        b = self.new_store("B")
        c = self.new_store("C")
        box = a.add_box("盒1", 1, 2)
        a.set_slot(box, 0, 0, "10K", 100)
        ta, tb, tc = self.sync(a), self.sync(b), self.sync(c)
        ta.sync_once()
        tb.sync_once()
        tc.sync_once()  # C 只读到第一段

        a.set_slot(box, 0, 1, "100nF", 50)
        ta.sync_once()
        tb.sync_once()  # B 跟上，C 掉队

        ta.sync_once()
        own = self.device_dir(a)
        self.assertTrue(list(own.glob("*.jsonl")), "C 还没 ack，第二段不能压")
        self.assertTrue(list(own.glob("*.jsonl.gz")), "第一段可以压")

        self.assertTrue(ta.set_device_revoked(c.device.device))
        ta.sync_once()
        self.assertFalse(list(own.glob("*.jsonl")), "吊销 C 之后应压到最新")
        assert_same(dump(a), dump(b), "压实不影响数据")


if __name__ == "__main__":
    unittest.main()
