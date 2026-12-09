"""ops 通过 WebDAV 中转：发布 / 拉取 / 游标 / 压实。

目录布局（``<根>`` = 配置的 WebDAV 地址，``<库>`` = 两台电脑填同一个库标识）::

    <根>/stockloc/<库>/manifest.json
    <根>/stockloc/<库>/devices/<device_id>/000123.jsonl

约定（照 ``docs/同步方案.md`` §4 与 ``docs/远程同步方案.md`` §3.4 / §4）：

* **每台设备只写自己的目录**；段文件发布后不可变，先写 ``.tmp`` 再 ``MOVE`` 到正式名。
* **游标是每设备已读到的最大 seq**，不是全局 HLC：时钟慢的设备补传旧 HLC op 也不会丢
  （``docs/远程同步方案.md`` §4.3 的反例）。
* 拉取时整轮候选 op 合并后交给 ``replay.apply_ops``，按 ``(hlc, device, seq)`` 排序，
  所以到达顺序不影响结果；同一段重复拉取靠 ``op_id`` 去重。
* 压实只动自己发布的段，水位 = 其它**未吊销**设备对我这个设备 ack 的最小 seq。
  归档成 ``.jsonl.gz``（不删行），因此墓碑永远保留，新设备仍能拉全量。
* 网络错误退避重试；``409/412`` 是语义错误，不重试。
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import platform
import re
import socket
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from ..board_files import source_prefix
from ..ops import (
    MISSING,
    OP_SCHEMA_VERSION,
    BOX_FIELDS,
    PART_FIELDS,
    SLOT_FIELDS,
    WELD_FIELDS,
    DeviceIdConflict,
    decode_value,
    encode_key,
    encode_value,
)
from ..replay import apply_ops
from ..weld_html import HtmlSourceStore, html_path
from .client import DavClient, DavConflict, DavError, DavNotFound
from .config import DavSettings, normalize_base_url, normalize_library
from .state import HTML_DELETED, HTML_MARKED, SyncState, state_path

SEGMENT_MAX_OPS = 500
SEGMENT_MAX_BYTES = 256 * 1024
# 单份离线 Html 的上限：一块板十几 MB，超过这个多半是导出时把整片拼板都塞进去了
HTML_MAX_BYTES = 40 * 1024 * 1024
SEGMENT_RE = re.compile(r"^(\d{6,})\.jsonl(\.gz)?$")
DEVICE_RE = re.compile(r"^[0-9a-f]{12}$")
HLC_RE = re.compile(r"^\d{13}-\d{4}-[0-9a-f]{12}$")

TABLE_FIELDS: dict[str, tuple[str, ...]] = {
    "boxes": BOX_FIELDS,
    "slots": SLOT_FIELDS,
    "parts": PART_FIELDS,
    "bom": ("qty",),
    "pending": ("qty",),
    # 板子库：整份快照一条 op；焊接进度：整块板一条记录（见 ops.BOARD_FIELDS / WELD_FIELDS）
    "boards": ("",),
    "weld": WELD_FIELDS,
}
REQUIRED_KEY = {
    "boxes": ("uid",),
    "slots": ("box", "row", "col"),
    "parts": ("pn",),
    "bom": ("parent", "child"),
    "pending": ("pn",),
    "boards": ("uid",),
    "weld": ("board",),
}
KINDS = {"set", "delta", "del", "create", "adopt", "baseline"}
NUMERIC_KEY = {"row", "col"}
RETRY_DELAYS = (0.6, 2.0, 6.0)


def _now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _now_local() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class _Corrupt(Exception):
    """这一行不符合线格式：跳过并记录，不中断整轮。"""


class _Upgrade(Exception):
    """op 的版本比本机新：不应用、不越过它（读端保守）。"""

    def __init__(self, seq: int):
        super().__init__(f"op 版本过新（seq {seq}）")
        self.seq = int(seq)


class SyncCancelled(RuntimeError):
    """程序退出时中断同步；已经提交的段/游标都是完整的，下一轮照常继续。"""


@dataclass
class SyncResult:
    ok: bool = False
    published_ops: int = 0
    published_segments: int = 0
    pulled_ops: int = 0
    applied_ops: int = 0
    compacted_segments: int = 0
    unrecognized: int = 0
    board_images_uploaded: int = 0
    board_images_fetched: int = 0
    board_html_uploaded: int = 0
    board_html_fetched: int = 0
    need_upgrade: bool = False
    manifest_ok: bool = True
    devices: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    started: str = ""
    finished: str = ""

    def summary(self) -> str:
        parts = [
            f"发布 {self.published_ops} 条（{self.published_segments} 段）",
            f"拉取 {self.pulled_ops} 条",
            f"应用 {self.applied_ops} 条",
        ]
        if self.compacted_segments:
            parts.append(f"压实 {self.compacted_segments} 段")
        if self.board_images_uploaded or self.board_images_fetched:
            parts.append(
                f"板图 上{self.board_images_uploaded}/下{self.board_images_fetched}"
            )
        if self.board_html_uploaded or self.board_html_fetched:
            parts.append(
                f"3D版图 上{self.board_html_uploaded}/下{self.board_html_fetched}"
            )
        if self.errors:
            parts.append(f"{len(self.errors)} 个错误")
        if self.warnings:
            parts.append(f"{len(self.warnings)} 个提示")
        return " · ".join(parts)

    def as_dict(self) -> dict:
        return {
            "ok": bool(self.ok),
            "published_ops": int(self.published_ops),
            "published_segments": int(self.published_segments),
            "pulled_ops": int(self.pulled_ops),
            "applied_ops": int(self.applied_ops),
            "compacted_segments": int(self.compacted_segments),
            "unrecognized": int(self.unrecognized),
            "board_images_uploaded": int(self.board_images_uploaded),
            "board_images_fetched": int(self.board_images_fetched),
            "board_html_uploaded": int(self.board_html_uploaded),
            "board_html_fetched": int(self.board_html_fetched),
            "need_upgrade": bool(self.need_upgrade),
            "devices": {key: int(value) for key, value in self.devices.items()},
            "warnings": list(self.warnings)[:20],
            "errors": list(self.errors)[:20],
            "started": self.started,
            "finished": self.finished,
            "summary": self.summary(),
        }


@dataclass(frozen=True)
class LibraryInfo:
    """登录时探测/建库的结果；``created`` 表示这次新建了库目录。"""

    library: str
    created: bool = False
    manifest_created: bool = False


def ensure_library(client: DavClient, library: str) -> LibraryInfo:
    """登录验证：PROPFIND 目标库目录，不存在就 MKCOL，并保证 manifest.json 在。

    复用 ``DavClient`` 的逐级建目录与 ``transport`` 的目录布局；不碰本机数据库。
    坚果云只接受一次建一层目录，所以 ``ensure_collection`` 会先建 ``stockloc``
    再建 ``stockloc/<库>``；PROPFIND 用 Depth 0，目录 URL 由客户端补结尾斜杠。
    账号/密码错误会由客户端抛 ``DavAuthError``，调用方负责转成用户能看懂的话。
    """
    library = normalize_library(library)
    root = f"stockloc/{library}"
    created = False
    try:
        client.propfind(root, 0)
    except (DavNotFound, DavConflict):
        # 目标还不存在时两种服务端答法都要当「没建过」：RFC 的 404，以及坚果云
        # 在父目录 ``stockloc/`` 也缺失时回的 409（AncestorsNotFound）。逐级 MKCOL
        # 会先补上父目录，再建库目录。
        client.ensure_collection(root)
        created = True
    manifest_rel = f"{root}/manifest.json"
    manifest_created = False
    try:
        client.get(manifest_rel)
    except DavNotFound:
        body = json.dumps(
            {"v": 1, "devices": {}}, ensure_ascii=False, sort_keys=True, indent=1
        ).encode("utf-8")
        try:
            client.put(manifest_rel, body, if_none_match=True)
            manifest_created = True
        except DavConflict:
            pass  # 另一台设备刚好同时建好了
    return LibraryInfo(
        library=library, created=created, manifest_created=manifest_created
    )


def build_transport(
    store,
    settings: DavSettings,
    *,
    retry_delays: tuple[float, ...] | None = None,
    timeout: float = 20.0,
    cancel: threading.Event | None = None,
) -> "DavTransport":
    """从配置造一个传输对象；不联网（第一次真正请求发生在 sync_once 里）。"""
    library = normalize_library(settings.library)
    client = DavClient(
        normalize_base_url(settings.base_url),
        settings.username,
        settings.password,
        timeout=timeout,
    )
    state = SyncState(state_path(store.path))
    changed = state.bind(library, client.base_url)
    if changed:
        # 换了库/服务器：旧的 published 标记属于另一个目录，必须全部重发。
        store.conn.execute(
            "UPDATE ops SET published=0 WHERE device=?", (store.device.device,)
        )
        store.conn.commit()
        state.log("同步目标已变化：本机 ops 将在下一轮重新发布")
    return DavTransport(
        store,
        client,
        state,
        retry_delays=retry_delays if retry_delays is not None else RETRY_DELAYS,
        cancel=cancel,
    )


class DavTransport:
    def __init__(
        self,
        store,
        client: DavClient,
        state: SyncState,
        *,
        retry_delays: tuple[float, ...] = RETRY_DELAYS,
        segment_max_ops: int = SEGMENT_MAX_OPS,
        segment_max_bytes: int = SEGMENT_MAX_BYTES,
        cancel: threading.Event | None = None,
    ):
        self.store = store
        self.client = client
        self.state = state
        self.retry_delays = tuple(retry_delays)
        self.cancel = cancel
        self.segment_max_ops = max(1, int(segment_max_ops))
        self.segment_max_bytes = max(1024, int(segment_max_bytes))
        self.device = store.device.device
        self.library = normalize_library(state.library)
        state.library = self.library

    # ---------------- 路径 ----------------
    @property
    def root(self) -> str:
        return f"stockloc/{self.library}"

    @property
    def devices_rel(self) -> str:
        return f"{self.root}/devices"

    @property
    def own_dir(self) -> str:
        return f"{self.devices_rel}/{self.device}"

    @property
    def manifest_rel(self) -> str:
        return f"{self.root}/manifest.json"

    # ---------------- 重试 ----------------
    def _check_cancel(self) -> None:
        if self.cancel is not None and self.cancel.is_set():
            raise SyncCancelled("同步已取消")

    def _retry(self, operation):
        """只重试网络类错误；401/403/409/412 立刻抛出。"""
        attempt = 0
        while True:
            self._check_cancel()
            try:
                return operation()
            except DavError as exc:
                if not exc.retryable or attempt >= len(self.retry_delays):
                    raise
                # 退避期间也要能被打断：程序退出时不该在 sleep 里干等 6 秒。
                deadline = time.monotonic() + float(self.retry_delays[attempt])
                while True:
                    self._check_cancel()
                    left = deadline - time.monotonic()
                    if left <= 0:
                        break
                    time.sleep(min(0.1, left))
                attempt += 1

    # ---------------- 主流程 ----------------
    def sync_once(self, *, pull: bool = True, compact: bool = True) -> SyncResult:
        started = time.time()
        result = SyncResult(started=_now_local())
        self._check_cancel()
        self.store.check_publish()
        try:
            self._ensure_layout()
            self._publish(result)
            if pull:
                self._pull(result)
            # 板图走独立的内容寻址通道：op 只带 sha1，字节在这里补（不阻塞 op 同步）
            self._sync_board_images(result)
            # 离线立创 Html（能画出真 3D 的那份）也上云：按档案 uid 一份
            self._sync_board_html(result)
            if compact:
                self._compact(result)
            # manifest 最后写：段列表已经包含压实后的 .gz 名字
            self._write_own_entry(result)
        except SyncCancelled:
            self.state.log("同步已取消（程序退出），已提交的段与游标保留")
            self.state.save()
            raise
        except Exception as exc:
            self.state.last_run = _now_local()
            self.state.last_result = {
                "ok": False,
                "error": str(exc),
                "finished": self.state.last_run,
            }
            self.state.log(f"同步失败：{exc}")
            self.state.save()
            raise
        result.ok = True
        result.finished = _now_local()
        result.devices = dict(sorted(self.state.cursors.items()))
        self.state.need_upgrade = bool(result.need_upgrade)
        self.state.last_run = result.finished
        self.state.last_result = result.as_dict()
        self.state.log(result.summary())
        self.state.save()
        return result

    def pending_count(self) -> int:
        row = self.store.conn.execute(
            "SELECT COUNT(*) FROM ops WHERE device=? AND published=0",
            (self.device,),
        ).fetchone()
        return int(row[0] if row else 0)

    def _ensure_layout(self) -> None:
        self._retry(lambda: self.client.ensure_collection(self.own_dir))

    # ---------------- 板图（内容寻址） ----------------
    @property
    def images_rel(self) -> str:
        return f"{self.root}/board-images"

    def _sync_board_images(self, result: SyncResult) -> None:
        """板图按 sha1 上传/补齐：一张一块钱也没有，缺图降级本来就能用。

        规则与 ``同步方案.md`` §7 的照片通道一致：文件名为 ``<sha1>.png``，
        发上去用 ``If-None-Match: *``（已存在就是别人先传了，直接当作有）；
        拉取时只补本机缺的字节，**不改 op、不动游标**，所以这一步失败不影响同步。
        """
        try:
            self._retry(lambda: self.client.ensure_collection(self.images_rel))
        except DavError as exc:
            result.warnings.append(f"板图通道不可用：{exc}")
            return

        # 上传：本机有字节的都尝试发一次；远端已有（412）就是幂等，不发第二遍。
        # 已发布过的 sha1 记在 state.json 里，不必每轮都去问一遍 WebDAV。
        uploaded = 0
        for sha1 in self._own_board_images():
            if sha1 in self.state.board_images:
                continue
            if self._push_board_image(sha1, result):
                uploaded += 1
            else:
                # 412 也算「远端已经有了」：只有真的失败才下轮重试
                self.state.board_images.add(sha1)
        if uploaded:
            self.state.log(f"上传板图 {uploaded} 张")
            result.board_images_uploaded = uploaded

        # 拉取：本机只有 sha1、没有字节的板图 / 附件（同一张内容寻址表）
        missing = self.store.missing_board_images()
        missing.update(self.store.missing_board_files())
        if not missing:
            return
        fetched = 0
        for sha1 in sorted(missing):
            self._check_cancel()
            rel = f"{self.images_rel}/{sha1}.png"
            try:
                data = self._retry(lambda: self.client.get(rel))
            except DavNotFound:
                result.warnings.append(
                    f"板图 {sha1[:8]} 还没传上来（缺图不影响使用，下轮再试）"
                )
                continue
            except DavError as exc:
                result.warnings.append(f"拉取板图 {sha1[:8]} 失败：{exc}")
                continue
            if hashlib.sha1(data).hexdigest() != sha1:
                result.warnings.append(
                    f"板图 {sha1[:8]} 内容与哈希不符，已跳过（远端文件可能损坏）"
                )
                continue
            self.store.cache_board_image(sha1, data)
            fetched += 1
        if fetched:
            self.state.log(f"补齐板图 {fetched} 张")
            result.board_images_fetched = fetched

    def _own_board_images(self) -> list[str]:
        """本机存着的板图 sha1（内容寻址表里的全部）：远端缺哪个就补哪个。"""
        try:
            rows = self.store.conn.execute(
                "SELECT sha1 FROM bom_board_images WHERE length(data)>0"
            ).fetchall()
        except Exception:  # noqa: BLE001 - 老库没有这张表时跳过
            return []
        return [str(r[0]) for r in rows if r[0]]

    def _push_board_image(self, sha1: str, result: SyncResult) -> bool:
        data = self.store.board_image_bytes(sha1)
        if not data:
            return False
        rel = f"{self.images_rel}/{sha1}.png"
        try:
            self._retry(lambda: self.client.put(rel, data, if_none_match=True))
            return True
        except DavConflict:
            # 412：远端已经有同一个 sha1（内容相同，天然幂等）
            return False
        except DavError as exc:
            result.warnings.append(f"上传板图 {sha1[:8]} 失败：{exc}")
            return False

    # ---------------- 离线立创 Html（3D 版图，按档案 uid） ----------------
    @property
    def html_rel(self) -> str:
        """``stockloc/<库>/board-html``：库标识就在路径里，别的库看不到。"""
        return f"{self.root}/board-html"

    def _sync_board_html(self, result: SyncResult) -> None:
        """先读远端目录，再逐块对账。只有显式恢复可以覆盖远端删除标记。"""
        boards = self.store.bom_boards()
        if not boards:
            return
        try:
            self._retry(lambda: self.client.ensure_collection(self.html_rel))
            entries = self._retry(lambda: self.client.propfind(self.html_rel, depth=1))
        except DavError as exc:
            result.warnings.append(f"3D 版图通道不可用：{exc}")
            return
        remote = {entry.name for entry in entries if not entry.is_dir}
        sources = HtmlSourceStore(html_path(self.store.path))
        deleted = sources.deleted_uids()
        restored = sources.restored_uids()
        folder = Path(self.store.path).parent.resolve() / "board_html"
        for board in boards:
            self._check_cancel()
            uid = board.uid
            if not re.fullmatch(r"[\w.-]+", uid):  # 远端 op 里的 uid 也必须是单个文件名
                continue
            prefix = source_prefix(board)
            target = folder / f"{uid}.html"
            rel = f"{self.html_rel}/{uid}"
            present = target.name in remote
            marked = f"{uid}.deleted" in remote
            last = self.state.board_html.get(uid)
            deletion_seen = last in (HTML_MARKED, HTML_DELETED)
            restore = uid in restored
            try:
                if uid in deleted and not deletion_seen:
                    if not marked:
                        self._retry(lambda: self.client.put(rel + ".deleted", b""))
                        marked = True
                    self.state.board_html[uid] = HTML_MARKED
                if marked and not restore:
                    # 只有发布删除的一方清正文；失败后只补这一步，不重发标记。
                    if present and self.state.board_html.get(uid) == HTML_MARKED:
                        self._retry(lambda: self.client.delete(rel + ".html"))
                    sources.drop_uid(uid, prefix)
                    self.state.board_html[uid] = HTML_DELETED
                    # 只清按 uid 命名的本机缓存，不删用户登记的源文件。
                    if folder.resolve() == folder:
                        target.unlink(missing_ok=True)
                    continue

                # 已确认的删除不是新指令：对端恢复后以下载为准。v1 来源按前缀找。
                source = sources.find_by_uid(uid) if restore else None
                if not restore and not deletion_seen:
                    source = sources.find_by_uid(uid) or sources.find(prefix, uid)
                if source:
                    self._push_board_html(uid, source[1], restore, marked, sources, result)
                elif present and not restore:
                    if folder.resolve() != folder:
                        raise OSError(f"缓存目录指向其它位置：{folder}")
                    data = self._retry(lambda: self.client.get(rel + ".html"))
                    folder.mkdir(parents=True, exist_ok=True)
                    tmp = target.with_name(target.name + ".tmp")
                    tmp.write_bytes(data)
                    os.replace(tmp, target)
                    sources.set_file(uid, str(target))
                    sources.clear_restored(uid)  # 补回远端文件不是本机的显式重传
                    self.state.board_html[uid] = hashlib.sha1(data).hexdigest()
                    result.board_html_fetched += 1
            except (DavError, OSError) as exc:
                result.warnings.append(f"同步 3D 版图 {uid[:8]} 失败：{exc}")
        if result.board_html_uploaded:
            self.state.log(f"上传 3D 版图 {result.board_html_uploaded} 份")
        if result.board_html_fetched:
            self.state.log(f"补齐 3D 版图 {result.board_html_fetched} 份")

    def _push_board_html(
        self, uid: str, file: Path, restore: bool, marked: bool,
        sources: HtmlSourceStore, result: SyncResult,
    ) -> None:
        size = file.stat().st_size
        if size > HTML_MAX_BYTES:
            result.warnings.append(
                f"{file.name} 有 {size // (1024 * 1024)} MB，超过上限没上传"
                "（换台电脑只能看到板图）"
            )
            return
        data = file.read_bytes()
        sha1 = hashlib.sha1(data).hexdigest()
        if not restore and self.state.board_html.get(uid) == sha1:
            return
        rel = f"{self.html_rel}/{uid}"
        self._retry(lambda: self.client.put(rel + ".html", data))
        if marked:  # 仅显式恢复能走到这里，先传成功再撤标记
            self._retry(lambda: self.client.delete(rel + ".deleted"))
        if restore:
            sources.clear_restored(uid)
        self.state.board_html[uid] = sha1
        result.board_html_uploaded += 1

    # ---------------- 发布 ----------------
    def _publish(self, result: SyncResult) -> None:
        rows = self.store.conn.execute(
            "SELECT op_id, device, seq, hlc, ts_utc, batch, action, tbl, key_json,"
            " field, kind, old_json, new_json, delta, schema_v"
            " FROM ops WHERE device=? AND published=0 ORDER BY seq",
            (self.device,),
        ).fetchall()
        if not rows:
            return
        chunks: list[list[tuple[object, bytes]]] = []
        current: list[tuple[object, bytes]] = []
        size = 0
        for row in rows:
            line = self._encode_row(row)
            if current and (
                len(current) >= self.segment_max_ops
                or size + len(line) > self.segment_max_bytes
            ):
                chunks.append(current)
                current = []
                size = 0
            current.append((row, line))
            size += len(line)
        if current:
            chunks.append(current)

        for chunk in chunks:
            self._check_cancel()
            first = int(chunk[0][0]["seq"])
            last = int(chunk[-1][0]["seq"])
            name = f"{first:06d}.jsonl"
            data = b"".join(line for _row, line in chunk)
            self._publish_segment(name, data)
            ids = [str(row["op_id"]) for row, _line in chunk]
            marks = ",".join("?" * len(ids))
            self.store.conn.execute(
                f"UPDATE ops SET published=1 WHERE op_id IN ({marks})", ids
            )
            self.store.conn.commit()
            self.state.mark_published(name, first, last, len(chunk))
            result.published_ops += len(chunk)
            result.published_segments += 1
            self.state.log(f"发布 {name}（seq {first}-{last}，{len(chunk)} 条）")

    def _encode_row(self, row) -> bytes:
        """SQLite 行 → 线格式一行（UTF-8，带结尾换行）。

        ``old`` / ``new`` 是**裸 JSON 值**；字段不存在时**省略这个键**。
        文档里"用 ``''`` 表示不存在"会把"清空备注"（真实的空字符串）也变成
        "不存在"，重放时 box/slot 的 NOT NULL 文本列会写成 NULL 而报错；
        省略键在 JSON 里同样无歧义，且真实空串能原样传过去。
        """
        item = {
            "v": int(row["schema_v"] or 1),
            "op_id": str(row["op_id"]),
            "dev": str(row["device"]),
            "seq": int(row["seq"]),
            "hlc": str(row["hlc"]),
            "ts": str(row["ts_utc"] or ""),
            "batch": str(row["batch"] or ""),
            "action": str(row["action"] or ""),
            "tbl": str(row["tbl"]),
            "key": json.loads(row["key_json"]),
            "field": str(row["field"] or ""),
            "kind": str(row["kind"] or "set"),
        }
        old = decode_value(str(row["old_json"] or ""))
        new = decode_value(str(row["new_json"] or ""))
        if old is not MISSING:
            item["old"] = old
        if new is not MISSING:
            item["new"] = new
        if row["delta"] is not None:
            item["delta"] = float(row["delta"])
        text = json.dumps(item, ensure_ascii=False, separators=(",", ":"))
        return (text + "\n").encode("utf-8")

    def _publish_segment(self, name: str, data: bytes) -> None:
        rel = f"{self.own_dir}/{name}"
        tmp = f"{self.own_dir}/.{name}.tmp-{uuid4().hex[:8]}"

        def send() -> None:
            self.client.put(tmp, data)
            # 发布后不可变：目标已存在就不覆盖（Overwrite: F）。
            self.client.move(tmp, rel, overwrite=False)

        try:
            self._retry(send)
        except DavConflict:
            # 同名段已存在：上次发完没来得及标记 published（内容一致，无害）；
            # 内容不同 = 两台机器共用一个设备标识，必须人工介入。
            try:
                existing = self._retry(lambda: self.client.get(rel))
            except DavError:
                existing = None
            if existing == data:
                return
            raise DeviceIdConflict(
                f"同步目录里已有同名段 {name} 且内容不同：另一台设备用了同一个设备标识，"
                "请重置设备标识后再同步"
            )
        finally:
            try:
                self.client.delete(tmp)
            except DavError:
                pass

    # ---------------- 拉取 ----------------
    def _pull(self, result: SyncResult) -> None:
        try:
            entries = self._retry(lambda: self.client.propfind(self.devices_rel, 1))
        except DavNotFound:
            entries = []
        devices: list[str] = []
        for entry in entries:
            if entry.is_dir and DEVICE_RE.match(entry.name):
                if entry.name != self.device:
                    devices.append(entry.name)
            else:
                # 同步盘里的「冲突副本」、手写文件、旧版本残留：只计数，不猜名字。
                result.unrecognized += 1

        candidates: list[dict] = []
        targets: dict[str, int] = {}
        manifest = self._read_manifest(result)
        for device in sorted(devices):
            self._check_cancel()
            rows, cutoff, blocked = self._pull_device(device, result, manifest)
            candidates.extend(rows)
            if cutoff is not None:
                targets[device] = cutoff
            if blocked:
                result.need_upgrade = True

        if candidates:
            result.pulled_ops = len(candidates)
            result.applied_ops = int(apply_ops(self.store, candidates, project=True))
            for device, cutoff in targets.items():
                self.state.set_cursor(device, cutoff)
            self.state.log(
                f"拉取 {result.pulled_ops} 条，应用 {result.applied_ops} 条"
                + ("（有更新版本的 op，已停下等待升级）" if result.need_upgrade else "")
            )
        else:
            for device, cutoff in targets.items():
                self.state.set_cursor(device, cutoff)
        self.state.save()

    def _pull_device(
        self, device: str, result: SyncResult, manifest: dict
    ) -> tuple[list[dict], int | None, bool]:
        """读一台设备的段；返回 (候选 op, 新游标, 是否遇到更高版本)。"""
        directory = f"{self.devices_rel}/{device}"
        try:
            entries = self._retry(lambda: self.client.propfind(directory, 1))
        except DavNotFound:
            return [], None, False

        # 同一个首 seq 同时有 .jsonl 和 .jsonl.gz 时以 .jsonl 为准（压实中途崩溃）。
        files: dict[int, tuple[str, bool]] = {}
        for entry in entries:
            if entry.is_dir:
                continue
            match = SEGMENT_RE.match(entry.name)
            if not match:
                result.unrecognized += 1
                continue
            first = int(match.group(1))
            gz = bool(match.group(2))
            previous = files.get(first)
            if previous is None or (previous[1] and not gz):
                files[first] = (entry.name, gz)

        cursor = self.state.cursor(device)
        # manifest 里的段元数据能让"早就读过的段"不必再 GET 一遍
        # （坚果云对密集请求会 429，少一次是一次）。
        known: dict[str, int] = {}
        info = manifest.get("devices", {}).get(device)
        if isinstance(info, dict):
            for item in info.get("segments") or []:
                if not isinstance(item, dict) or not item.get("name"):
                    continue
                try:
                    known[str(item["name"])] = int(item.get("last") or 0)
                except (TypeError, ValueError):
                    continue
        rows: list[dict] = []
        cutoff = cursor
        blocked = False
        for first in sorted(files):
            self._check_cancel()
            name, _gz = files[first]
            if known.get(name, 0) and known[name] <= cutoff:
                continue  # 这一段已经读到过，避免重复下载
            if first > cutoff + 1:
                result.warnings.append(
                    f"设备 {device[:8]} 缺段：等待 {first:06d} 起（已读到 {cutoff}）"
                )
                break
            try:
                data = self._retry(
                    lambda path=f"{directory}/{name}": self.client.get(path)
                )
            except DavNotFound:
                result.warnings.append(f"设备 {device[:8]} 的 {name} 刚被移走，下轮再试")
                break
            parsed, last, problem, blocked_at, errors = self._parse_segment(
                device, name, data, first
            )
            result.errors.extend(errors)
            if problem == "incomplete":
                result.warnings.append(
                    f"设备 {device[:8]} 的 {name} 不完整（末行没写完），"
                    f"本轮跳过，游标停在 {cutoff}"
                )
                break
            if problem == "corrupt":
                result.warnings.append(
                    f"设备 {device[:8]} 的 {name} 无法解析，本轮跳过，游标停在 {cutoff}"
                )
                break
            rows.extend(parsed)
            if blocked_at:
                cutoff = max(cutoff, blocked_at - 1)
                result.errors.append(
                    f"设备 {device[:8]} 有比本机新的 op 版本（seq {blocked_at}），"
                    "已跳过该条并停在这里；请升级本机程序"
                )
                blocked = True
                break
            cutoff = max(cutoff, last)
        return rows, cutoff, blocked

    def _parse_segment(
        self, device: str, name: str, data: bytes, first: int
    ) -> tuple[list[dict], int, str, int, list[str]]:
        """解析一个段：返回 (行, 已处理到的 seq, 问题, 阻塞 seq, 错误列表)。

        末行没有换行 = 还没传完：整段本轮不用、游标不前进（宁可下轮重读，
        也不把半条数据当成完整的）。坏行只跳过这一行，其余照常应用。
        """
        errors: list[str] = []
        if name.endswith(".gz"):
            try:
                data = gzip.decompress(data)
            except (OSError, EOFError) as exc:
                errors.append(f"{device[:8]}/{name} 解压失败：{exc}，已跳过整段")
                return [], first - 1, "corrupt", 0, errors
        if not data.endswith(b"\n"):
            return [], first - 1, "incomplete", 0, errors
        text = data.decode("utf-8", "replace")
        lines = text.split("\n")[:-1]
        rows: list[dict] = []
        last = first - 1
        for offset, line in enumerate(lines):
            if not line.strip():
                continue
            try:
                raw = json.loads(line)
            except ValueError:
                # 坏 JSON 不知道它原本是第几条：不能拿"行号"当 seq 推进游标，
                # 否则会跳过对方还没写出来的 op。只记错误，游标停在上一条有效 seq。
                errors.append(f"{device[:8]}/{name} 第 {offset + 1} 行不是 JSON，已跳过")
                continue
            if not isinstance(raw, dict):
                errors.append(f"{device[:8]}/{name} 第 {offset + 1} 行不是对象，已跳过")
                continue
            try:
                row = self._validate(raw, device, first)
            except _Upgrade as exc:
                return rows, last, "", exc.seq, errors
            except _Corrupt as exc:
                # 这一行能读出 seq 时按"这一条坏了"跳过并越过它；读不出就保守停住。
                seq = raw.get("seq")
                if isinstance(seq, int) and not isinstance(seq, bool) and seq >= first:
                    last = max(last, seq)
                errors.append(f"{device[:8]}/{name} 第 {offset + 1} 行：{exc}，已跳过")
                continue
            rows.append(row)
            last = max(last, int(row["seq"]))
        return rows, last, "", 0, errors

    def _validate(self, raw: dict, device: str, first: int) -> dict:
        version = raw.get("v")
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise _Corrupt("缺少/非法 v")
        seq = raw.get("seq")
        if (
            not isinstance(seq, int)
            or isinstance(seq, bool)
            or seq < first
            or seq >= first + SEGMENT_MAX_OPS
        ):
            raise _Corrupt("seq 不在段范围内")
        if version > OP_SCHEMA_VERSION:
            raise _Upgrade(seq)
        if raw.get("dev") != device:
            raise _Corrupt("dev 与目录名不符")
        op_id = raw.get("op_id")
        if op_id != f"{device}-{seq:08d}":
            raise _Corrupt("op_id 与 dev/seq 不符")
        hlc = raw.get("hlc")
        if not isinstance(hlc, str) or not HLC_RE.match(hlc) or hlc[-12:] != device:
            raise _Corrupt("hlc 非法")
        tbl = raw.get("tbl")
        if tbl not in TABLE_FIELDS:
            raise _Corrupt(f"未知表 {tbl!r}")
        field_name = raw.get("field") or ""
        if field_name and field_name not in TABLE_FIELDS[tbl]:
            raise _Corrupt(f"{tbl} 没有字段 {field_name!r}")
        kind = raw.get("kind") or "set"
        if kind not in KINDS:
            raise _Corrupt(f"未知 kind {kind!r}")

        key = raw.get("key")
        if not isinstance(key, dict):
            raise _Corrupt("key 不是对象")
        for name in REQUIRED_KEY[tbl]:
            if name not in key:
                raise _Corrupt(f"key 缺少 {name}")
            if name in NUMERIC_KEY:
                if not isinstance(key[name], int) or isinstance(key[name], bool):
                    raise _Corrupt(f"key.{name} 不是整数")
            elif not isinstance(key[name], str):
                raise _Corrupt(f"key.{name} 不是字符串")

        old = raw.get("old", MISSING)
        new = raw.get("new", MISSING)
        if field_name == "qty":
            for value in (old, new):
                if value is not MISSING and value is not None and not isinstance(
                    value, (int, float)
                ):
                    raise _Corrupt("qty 不是数字")
        if kind in ("create", "adopt", "baseline") and tbl in (
            "boxes",
            "slots",
            "parts",
        ):
            if not isinstance(new, dict):
                raise _Corrupt("整行 op 的 new 不是对象")
        if tbl == "boards":
            if field_name:
                raise _Corrupt("boards 只有整份快照 op")
            if kind in ("create", "adopt", "set") and not isinstance(new, dict):
                raise _Corrupt("板子档案的 new 不是对象")
            if isinstance(new, dict) and not isinstance(
                new.get("rows_json", "[]"), (str, list)
            ):
                raise _Corrupt("板子档案的 rows_json 既不是字符串也不是数组")
            if isinstance(new, dict) and not isinstance(
                new.get("files", {}), (dict, str)
            ):
                raise _Corrupt("板子档案的 files 既不是对象也不是字符串")
            if isinstance(new, dict) and not isinstance(
                new.get("assembly", {}), (dict, str)
            ):
                raise _Corrupt("板子档案的 assembly 既不是对象也不是字符串")
        if tbl == "weld":
            if field_name not in ("", "record"):
                raise _Corrupt("weld 只有 record 字段")
            if kind in ("create", "adopt", "set") and not isinstance(new, dict):
                raise _Corrupt("焊接进度的 new 不是对象")
        if kind == "delta" and tbl == "slots" and field_name == "qty":
            if not isinstance(raw.get("delta"), (int, float)) or isinstance(
                raw.get("delta"), bool
            ):
                raise _Corrupt("delta 不是数字")

        delta = raw.get("delta")
        return {
            "op_id": str(op_id),
            "device": device,
            "seq": int(seq),
            "hlc": hlc,
            "ts_utc": str(raw.get("ts") or ""),
            "batch": str(raw.get("batch") or ""),
            "action": str(raw.get("action") or ""),
            "tbl": str(tbl),
            "key_json": encode_key(key),
            "field": str(field_name),
            "kind": str(kind),
            "old_json": encode_value(old),
            "new_json": encode_value(new),
            "delta": float(delta) if isinstance(delta, (int, float)) else None,
            "schema_v": int(version),
        }

    # ---------------- manifest ----------------
    def _read_manifest(self, result: SyncResult) -> dict:
        result.manifest_ok = True
        try:
            body = self._retry(lambda: self.client.get(self.manifest_rel))
        except DavNotFound:
            return {"v": 1, "devices": {}}
        except DavError as exc:
            # 读失败时绝不能当成空 manifest 写回去：那会把别的设备的 ack /
            # 吊销标记一起抹掉。本轮只同步段，manifest 留到下一轮。
            result.manifest_ok = False
            result.warnings.append(f"读 manifest 失败：{exc}")
            return {"v": 1, "devices": {}}
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            result.manifest_ok = False
            result.warnings.append("manifest.json 不是合法 JSON，本轮不改写它")
            return {"v": 1, "devices": {}}
        if not isinstance(data, dict):
            return {"v": 1, "devices": {}}
        if not isinstance(data.get("devices"), dict):
            data["devices"] = {}
        return data

    def _put_manifest(self, manifest: dict, result: SyncResult) -> bool:
        manifest["v"] = 1
        manifest["updated"] = _now_utc()
        body = json.dumps(
            manifest, ensure_ascii=False, sort_keys=True, indent=1
        ).encode("utf-8")
        tmp = f"{self.root}/manifest.{self.device}.tmp"
        try:
            self._retry(lambda: self.client.put(tmp, body))
            self._retry(lambda: self.client.move(tmp, self.manifest_rel, overwrite=True))
        except DavError as exc:
            result.warnings.append(f"写 manifest 失败：{exc}")
            return False
        return True

    def _write_own_entry(self, result: SyncResult) -> None:
        """把自己的条目合并进共享 manifest；被并发覆盖时重试一次。"""
        stamp = f"{_now_utc()}-{uuid4().hex[:6]}"
        for _attempt in range(2):
            manifest = self._read_manifest(result)
            if not result.manifest_ok:
                result.warnings.append("manifest 读不到，本轮不覆盖它（避免清掉其它设备的 ack）")
                return
            entry = manifest["devices"].get(self.device)
            if not isinstance(entry, dict):
                entry = {}
            manifest["devices"][self.device] = entry
            entry.update(
                {
                    "name": socket.gethostname(),
                    "hostname": socket.gethostname(),
                    "platform": platform.system(),
                    "published_seq": self._own_max_seq(),
                    "last_seen": _now_utc(),
                    "acked": {key: int(value) for key, value in sorted(self.state.cursors.items())},
                    "segments": [dict(item) for item in self.state.published],
                    "schema": int(self.store.db_info().get("schema") or 1),
                    "revoked": bool(entry.get("revoked")),
                    "updated": stamp,
                }
            )
            if not self._put_manifest(manifest, result):
                return
            verify = self._read_manifest(result)
            got = verify.get("devices", {}).get(self.device)
            if isinstance(got, dict) and got.get("updated") == stamp:
                return
        result.warnings.append("manifest 可能被其它设备同时改写，已重试一次（下轮会再写）")

    def _own_max_seq(self) -> int:
        row = self.store.conn.execute(
            "SELECT MAX(seq) FROM ops WHERE device=?", (self.device,)
        ).fetchone()
        return int(row[0]) if row and row[0] is not None else 0

    def set_device_revoked(self, device: str, revoked: bool = True) -> bool:
        """把某台设备标记为已吊销（压实水位不再被它卡住）。

        WebDAV 只有文件级权限，做不到真正的 ACL；这里用 manifest 里的标记表达
        「这台设备已经不在了」，与 ``docs/远程同步方案.md`` §6.5 的语义一致。
        """
        result = SyncResult()
        manifest = self._read_manifest(result)
        entry = manifest["devices"].get(device)
        if not isinstance(entry, dict):
            entry = {}
        manifest["devices"][device] = entry
        entry["revoked"] = bool(revoked)
        entry["updated"] = f"{_now_utc()}-{uuid4().hex[:6]}"
        ok = self._put_manifest(manifest, result)
        self.state.log(f"设备 {device[:8]} 标记为{'已吊销' if revoked else '未吊销'}")
        self.state.save()
        return ok

    # ---------------- 压实 ----------------
    def _compact(self, result: SyncResult) -> None:
        manifest = self._read_manifest(result)
        if not result.manifest_ok:
            return  # 不知道别人的 ack，绝不猜水位
        watermark = self._watermark(manifest, result)
        if watermark <= 0:
            return
        for segment in list(self.state.published):
            self._check_cancel()
            if segment.get("archived"):
                continue
            try:
                last = int(segment.get("last") or 0)
            except (TypeError, ValueError):
                continue
            name = str(segment.get("name") or "")
            if not name:
                continue
            if name.endswith(".gz"):
                segment["archived"] = True
                continue
            if last > watermark:
                continue
            rel = f"{self.own_dir}/{name}"
            try:
                data = self._retry(lambda: self.client.get(rel))
            except DavNotFound:
                segment["archived"] = True  # 远端已经不在（手工清理过）
                continue
            gz_name = name + ".gz"
            gz_rel = f"{self.own_dir}/{gz_name}"
            body = gzip.compress(data, mtime=0)
            tmp = f"{self.own_dir}/.{gz_name}.tmp-{uuid4().hex[:8]}"

            def send() -> None:
                self.client.put(tmp, body)
                self.client.move(tmp, gz_rel, overwrite=False)

            try:
                try:
                    self._retry(send)
                except DavConflict:
                    pass  # 上一次压实已经写成 gz，只差删除原文件
                self._retry(lambda: self.client.delete(rel))
            except DavError as exc:
                result.warnings.append(f"压实 {name} 失败：{exc}")
                continue
            finally:
                try:
                    self.client.delete(tmp)
                except DavError:
                    pass
            segment["name"] = gz_name
            segment["archived"] = True
            result.compacted_segments += 1
            self.state.log(f"压实 {name} → {gz_name}（水位 {watermark}）")

    def _watermark(self, manifest: dict, result: SyncResult) -> int:
        """其它在线设备对我这个设备 ack 的最小 seq；没有别的设备时不压（保守）。"""
        try:
            entries = self._retry(lambda: self.client.propfind(self.devices_rel, 1))
        except DavNotFound:
            return 0
        watermarks: list[int] = []
        for entry in entries:
            if not entry.is_dir or not DEVICE_RE.match(entry.name):
                continue
            if entry.name == self.device:
                continue
            info = manifest.get("devices", {}).get(entry.name)
            if not isinstance(info, dict):
                info = {}
            if info.get("revoked"):
                continue  # 已吊销设备不能把水位永远压在 0
            acked = info.get("acked")
            try:
                ack = int((acked or {}).get(self.device) or 0)
            except (TypeError, ValueError, AttributeError):
                ack = 0
            watermarks.append(ack)
        if not watermarks:
            return 0
        return min(watermarks)
