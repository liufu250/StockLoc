"""ops 追加日志的 Store 侧：设备标识、迁移、写入与投影锚点。

单独放一个 mixin，store.py 只保留库存语义（盒子/格位/料号/BOM/待入库）。
纯逻辑（HLC、值编码、表字段）在 ops.py。
"""

from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime, timezone
from typing import Iterable
from uuid import uuid4

from .ops import (
    BOX_FIELDS,
    MISSING,
    OP_SCHEMA_VERSION,
    PART_FIELDS,
    SLOT_FIELDS,
    OpChange,
    encode_key,
    encode_value,
    hlc_tick,
    hlc_with_device,
    identity_path,
    load_identity,
    new_device_id,
    same_value,
    stock_key,
)

SCHEMA_VERSION = 3  # 2 = 有 ops / boxes.uid / stock_log 投影锚点；3 = 板子库 / 焊接进度进同步


class OplogMixin:
    # ---------------- 元信息 / ops 基础设施 ----------------
    def _table_columns(self, table: str) -> set[str]:
        return {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})")}

    def _meta_get(self, key: str) -> str:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return str(row[0]) if row else ""

    def _meta_set(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta(key, value) VALUES(?,?)"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )

    def _init_meta(self) -> None:
        db_uuid = self._meta_get("db_uuid") or uuid4().hex
        self._meta_set("db_uuid", db_uuid)
        self._db_uuid = db_uuid
        self._seq = int(self._meta_get("seq") or 0)
        self._hlc_ms = int(self._meta_get("hlc_ms") or 0)
        self._hlc_counter = int(self._meta_get("hlc_counter") or 0)
        meta_device = self._meta_get("device_id")
        # 同一目录可能放着 stock.db / demo.db 两个库，标识文件按库名区分
        self.device = load_identity(
            identity_path(self.path),
            db_uuid=db_uuid,
            db_seq=self._seq,
            meta_device=meta_device,
        )
        if not meta_device:
            self._meta_set("device_id", self.device.device)
        if self.device.clash:
            self._meta_set("device_clash", self.device.clash)
        self._last_device_save = time.monotonic()

    def _commit(self) -> None:
        """先提交数据，再落 device.json：文件里的 seq 永远不会领先于库。"""
        self.conn.commit()
        self._touch_device()

    def _touch_device(self) -> None:
        now = time.monotonic()
        if self._seq % 25 == 0 or now - self._last_device_save > 5:
            self._save_device()

    def _save_device(self, force: bool = False) -> None:
        try:
            self.device.save(self._seq)
        except OSError:
            # 设备标识写不进去不该影响本地库存写入；seq 以库里的 meta 为准
            pass
        self._last_device_save = time.monotonic()

    def flush_device(self) -> None:
        """把设备序号立刻写进 device.json（测试与退出前用）。"""
        self._save_device(force=True)

    @property
    def device_clash(self) -> str:
        return self.device.clash

    def check_publish(self) -> None:
        """发布前调用；同一设备标识出现在两台机器上时拒绝。"""
        self.device.check_publish()

    def reset_device_id(self) -> str:
        """换一个设备标识。已发布的 ops 保持原 id；未发布的改挂到新 id 下。

        改 op_id/seq/hlc 只发生在"本机还没发布过"的行上，同步盘上没人见过它们，
        所以不会制造歧义；这样避免了克隆出来的库继续用旧 id 撞 seq。
        """
        old = self.device.device
        new = new_device_id()
        while new == old:
            new = new_device_id()
        rows = self.conn.execute(
            "SELECT op_id, hlc FROM ops WHERE device=? AND published=0 ORDER BY seq",
            (old,),
        ).fetchall()
        for index, row in enumerate(rows, start=1):
            new_id = f"{new}-{index:08d}"
            self.conn.execute(
                "UPDATE ops SET op_id=?, device=?, seq=?, hlc=? WHERE op_id=?",
                (new_id, new, index, hlc_with_device(row["hlc"], new), row["op_id"]),
            )
            self.conn.execute(
                "UPDATE stock_log SET op_id=? WHERE op_id=?", (new_id, row["op_id"])
            )
            self.conn.execute(
                "UPDATE op_clock SET op_id=? WHERE op_id=?", (new_id, row["op_id"])
            )
        self._seq = len(rows)
        self._meta_set("device_id", new)
        self._meta_set("seq", str(self._seq))
        self.conn.execute("DELETE FROM meta WHERE key='device_clash'")
        self.device.device = new
        self.device.seq = self._seq
        self.device.clash = ""
        self.device.clash_detail = ""
        self._commit()
        self.flush_device()
        return new

    def _ensure_schema_v2(self) -> None:
        version = int(self._meta_get("schema_version") or 1)
        if "uid" not in self._table_columns("boxes"):
            self.conn.execute("ALTER TABLE boxes ADD COLUMN uid TEXT NOT NULL DEFAULT ''")
        self._backfill_box_uids()
        # 板子库：uid（跨设备标识）与 image_sha1（板图内容寻址）先补齐，
        # 下面的 adopt 才能把板子档案按 uid 重放出去。
        self._backfill_board_uids()
        self._backfill_board_images()
        self.conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_boxes_uid ON boxes(uid) WHERE uid<>''"
        )
        self.conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_stock_log_op"
            " ON stock_log(op_id) WHERE op_id<>''"
        )
        if version < SCHEMA_VERSION:
            # 老库第一次升级：已有行转成 adopt op，ops 才能重放出同一份数据
            self._adopt_existing()
            self._meta_set("schema_version", str(SCHEMA_VERSION))
        self.conn.commit()
        self._save_device()

    def _backfill_board_uids(self) -> None:
        """板子档案补 uid（跨设备标识；老库按 id 稳定生成，重复跑不会变）。"""
        if "uid" not in self._table_columns("bom_boards"):
            return
        rows = self.conn.execute("SELECT id FROM bom_boards WHERE uid=''").fetchall()
        if not rows:
            return
        used = {
            r[0] for r in self.conn.execute("SELECT uid FROM bom_boards WHERE uid<>''")
        }
        for r in rows:
            uid = f"board-{int(r['id'])}"
            while uid in used:
                uid += "-x"
            used.add(uid)
            self.conn.execute("UPDATE bom_boards SET uid=? WHERE id=?", (uid, r["id"]))

    def _backfill_board_images(self) -> None:
        """老库的 `image` 是字节：搬到内容寻址表并写 sha1，同步只传 sha1。"""
        if "image_sha1" not in self._table_columns("bom_boards"):
            return
        rows = self.conn.execute(
            "SELECT id, image FROM bom_boards"
            " WHERE image IS NOT NULL AND length(image)>0 AND image_sha1=''"
        ).fetchall()
        for r in rows:
            data = bytes(r["image"])
            sha1 = hashlib.sha1(data).hexdigest()
            self.conn.execute(
                "INSERT OR IGNORE INTO bom_board_images(sha1, bytes, data)"
                " VALUES(?,?,?)",
                (sha1, len(data), data),
            )
            self.conn.execute(
                "UPDATE bom_boards SET image_sha1=? WHERE id=?", (sha1, r["id"])
            )

    def _backfill_box_uids(self) -> None:
        rows = self.conn.execute("SELECT id, name FROM boxes WHERE uid=''").fetchall()
        if not rows:
            return
        used = {r[0] for r in self.conn.execute("SELECT uid FROM boxes WHERE uid<>''")}
        for r in rows:
            digest = hashlib.sha1((r["name"] or "").encode("utf-8")).hexdigest()[:8]
            uid = f"legacy-{r['id']}-{digest}"
            while uid in used:  # 正常不会撞，留个兜底
                uid += "-x"
            used.add(uid)
            self.conn.execute("UPDATE boxes SET uid=? WHERE id=?", (uid, r["id"]))

    def _adopt_existing(self) -> None:
        """把已有数据写成 adopt op（每行一条），让空白库能重放出同样的库。"""
        changes: list[OpChange] = []
        uid_by_id: dict[int, str] = {}
        for r in self.conn.execute("SELECT * FROM boxes ORDER BY id"):
            uid_by_id[r["id"]] = r["uid"]
            changes.append(
                OpChange(
                    "boxes",
                    {"uid": r["uid"]},
                    "",
                    MISSING,
                    {name: r[name] for name in BOX_FIELDS},
                    "adopt",
                )
            )
        for r in self.conn.execute("SELECT * FROM slots ORDER BY box_id, row, col"):
            uid = uid_by_id.get(r["box_id"])
            if not uid:
                continue
            changes.append(
                OpChange(
                    "slots",
                    {"box": uid, "row": r["row"], "col": r["col"]},
                    "",
                    MISSING,
                    {name: r[name] for name in SLOT_FIELDS},
                    "adopt",
                )
            )
        for r in self.conn.execute("SELECT * FROM parts ORDER BY pn"):
            changes.append(
                OpChange(
                    "parts",
                    {"pn": r["pn"]},
                    "",
                    MISSING,
                    {name: r[name] for name in PART_FIELDS},
                    "adopt",
                )
            )
        for r in self.conn.execute("SELECT * FROM bom ORDER BY id"):
            changes.append(
                OpChange(
                    "bom",
                    {"parent": r["parent"], "child": r["child"]},
                    "",
                    MISSING,
                    {"qty": float(r["qty"])},
                    "adopt",
                )
            )
        for r in self.conn.execute("SELECT * FROM pending_parts ORDER BY pn"):
            changes.append(
                OpChange(
                    "pending",
                    {"pn": r["pn"]},
                    "",
                    MISSING,
                    {"qty": None if r["qty"] is None else float(r["qty"])},
                    "adopt",
                )
            )
        # 板子库 / 焊接进度：整份快照一条，重放时按 uid 建档案、按板子标识建进度。
        if "uid" in self._table_columns("bom_boards"):
            with_files = "files_json" in self._table_columns("bom_boards")
            with_assembly = "assembly_json" in self._table_columns("bom_boards")
            sql = (
                "SELECT uid, name, created_at, root, source, kind, rows_json,"
                " image_sha1" + (", files_json" if with_files else "")
                + (", assembly_json" if with_assembly else "")
                + " FROM bom_boards WHERE uid<>'' ORDER BY id"
            )
            for r in self.conn.execute(sql):
                payload = {
                    "name": r["name"],
                    "created_at": r["created_at"],
                    "root": r["root"] or "",
                    "source": r["source"] or "",
                    "kind": r["kind"] or "bom",
                    "rows_json": r["rows_json"] or "[]",
                    "image": r["image_sha1"] or "",
                    "files": self.files_from_json(
                        (r["files_json"] or "{}") if with_files else "{}"
                    ),
                    "assembly": self.assembly_from_text(
                        (r["assembly_json"] or "{}") if with_assembly else "{}"
                    ),
                }
                changes.append(
                    OpChange(
                        "boards", {"uid": r["uid"]}, "", MISSING, payload, "adopt"
                    )
                )
        for r in self.conn.execute("SELECT board, record FROM weld_marks ORDER BY board"):
            try:
                record = json.loads(r["record"] or "{}")
            except ValueError:
                continue
            if not isinstance(record, dict) or not record:
                continue
            changes.append(
                OpChange(
                    "weld",
                    {"board": r["board"]},
                    "",
                    MISSING,
                    record,
                    "adopt",
                )
            )
        if changes:
            self._record_ops("迁移已有数据", changes)

    def _record_ops(
        self,
        action: str,
        changes: Iterable[OpChange],
        batch: str | None = None,
    ) -> tuple[str, list[str]]:
        """在当前事务内追加 ops 行 + 更新 op_clock；返回 (batch, op_ids)。

        不提交、不写 device.json：调用方先 commit，再让 _commit() 落设备序号。
        """
        changes = list(changes)
        if not changes:
            return "", []
        batch = batch or uuid4().hex
        # 同步服务在后台用自己的连接写库：以 meta 里的序号为准，避免内存副本过期
        self._seq = max(self._seq, int(self._meta_get("seq") or 0))
        self._hlc_ms = max(self._hlc_ms, int(self._meta_get("hlc_ms") or 0))
        op_ids: list[str] = []
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        for change in changes:
            self._seq += 1
            hlc, self._hlc_ms, self._hlc_counter = hlc_tick(
                self._hlc_ms, self._hlc_counter, self.device.device
            )
            op_id = f"{self.device.device}-{self._seq:08d}"
            key_json = encode_key(change.key)
            self.conn.execute(
                "INSERT INTO ops(op_id, device, seq, hlc, ts_utc, batch, action,"
                " tbl, key_json, field, kind, old_json, new_json, delta, schema_v,"
                " published) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)",
                (
                    op_id,
                    self.device.device,
                    self._seq,
                    hlc,
                    ts,
                    batch,
                    action,
                    change.tbl,
                    key_json,
                    change.field,
                    change.kind,
                    encode_value(change.old),
                    encode_value(change.new),
                    change.delta,
                    OP_SCHEMA_VERSION,
                ),
            )
            self.conn.execute(
                "INSERT INTO op_clock(tbl, key_json, field, hlc, op_id)"
                " VALUES(?,?,?,?,?)"
                " ON CONFLICT(tbl, key_json, field) DO UPDATE SET"
                " hlc=excluded.hlc, op_id=excluded.op_id"
                " WHERE excluded.hlc > op_clock.hlc",
                (change.tbl, key_json, change.field or "*", hlc, op_id),
            )
            op_ids.append(op_id)
        self._meta_set("seq", str(self._seq))
        self._meta_set("hlc_ms", str(self._hlc_ms))
        self._meta_set("hlc_counter", str(self._hlc_counter))
        return batch, op_ids

    # ---------------- 格位 op 的小工具 ----------------
    def _slot_row(self, box_id: int, row: int, col: int) -> dict | None:
        """原样读一行格位；存在就返回（包括 pn 为空的行）。"""
        r = self.conn.execute(
            "SELECT pn, qty, note, spec, voltage FROM slots"
            " WHERE box_id=? AND row=? AND col=?",
            (int(box_id), int(row), int(col)),
        ).fetchone()
        if r is None:
            return None
        return {
            "pn": r["pn"],
            "qty": None if r["qty"] is None else float(r["qty"]),
            "note": r["note"] or "",
            "spec": r["spec"] or "",
            "voltage": r["voltage"] or "",
        }

    def _norm_slot(self, state: dict | None) -> dict | None:
        """对外语义：pn 为空就是空格。"""
        if not state:
            return None
        pn = (state.get("pn") or "").strip()
        if not pn:
            return None
        qty = state.get("qty")
        return {
            "pn": pn,
            "qty": None if qty is None else float(qty),
            "note": state.get("note") or "",
            "spec": state.get("spec") or "",
            "voltage": state.get("voltage") or "",
        }

    def _same_slot(self, left: dict | None, right: dict | None) -> bool:
        if left is None or right is None:
            return left is None and right is None
        return all(same_value(left.get(f), right.get(f)) for f in SLOT_FIELDS)

    def _record_slot_changes(
        self,
        action: str,
        cells: Iterable[tuple[int, int, int, dict | None, dict | None]],
        batch: str | None = None,
    ) -> tuple[str, list[str]]:
        """把若干格位的 before/after 拆成字段级 op；记下 op_id 供 log_stock 归批。"""
        changes: list[OpChange] = []
        spans: list[tuple[tuple[int, int, int], int, int]] = []
        for box_id, row, col, before, after in cells:
            box = self.box(int(box_id))
            if box is None:
                continue
            cell = (int(box_id), int(row), int(col))
            # 同一格位在上一轮（没跟 log_stock 的脚本导入）留下的待归批记录作废，
            # 免得新动作把旧 op 一起改名。
            self._pending_slots.pop(cell, None)
            key = {"box": box.uid, "row": int(row), "col": int(col)}
            start = len(changes)
            if before is None and after is None:
                continue
            if before is None:
                changes.append(
                    OpChange("slots", key, "", MISSING, dict(after or {}), "create")
                )
            elif after is None:
                changes.append(
                    OpChange("slots", key, "", dict(before), MISSING, "del")
                )
            else:
                for name in SLOT_FIELDS:
                    old, new = before.get(name), after.get(name)
                    if not same_value(old, new):
                        changes.append(OpChange("slots", key, name, old, new, "set"))
            spans.append(((int(box_id), int(row), int(col)), start, len(changes)))
        batch, op_ids = self._record_ops(action, changes, batch=batch)
        fields = [change.field for change in changes]
        for cell, start, end in spans:
            if end > start:
                self._pending_slots.setdefault(cell, []).extend(
                    (op_ids[i], fields[i]) for i in range(start, end)
                )
        return batch, op_ids

    def _write_slot(
        self,
        box_id: int,
        row: int,
        col: int,
        state: dict | None,
        action: str,
    ) -> None:
        """写一格并记 op；state=None 表示删除。不提交。"""
        before = self._slot_row(box_id, row, col)
        if state is None:
            self.conn.execute(
                "DELETE FROM slots WHERE box_id=? AND row=? AND col=?",
                (int(box_id), int(row), int(col)),
            )
        else:
            self.conn.execute(
                "INSERT INTO slots(box_id, row, col, pn, qty, note, spec, voltage)"
                " VALUES(?,?,?,?,?,?,?,?)"
                " ON CONFLICT(box_id,row,col) DO UPDATE SET"
                " pn=excluded.pn, qty=excluded.qty, note=excluded.note,"
                " spec=excluded.spec, voltage=excluded.voltage",
                (
                    int(box_id),
                    int(row),
                    int(col),
                    # 不在这里 strip：undo 要把 before 快照原样写回；
                    # set_slot 等入口已经自己 strip 过了。
                    state.get("pn") or "",
                    None if state.get("qty") is None else float(state.get("qty")),
                    state.get("note") or "",
                    state.get("spec") or "",
                    state.get("voltage") or "",
                ),
            )
        after = self._slot_row(box_id, row, col)
        self._record_slot_changes(action, [(box_id, row, col, before, after)])

    def _record_part_diff(
        self, action: str, pn: str, before: dict | None, after: dict | None
    ) -> None:
        """料号档案按实际落库结果逐字段记；未变的不发 op。"""
        if after is None:
            return
        if before is None:
            self._record_ops(
                action,
                [
                    OpChange(
                        "parts",
                        {"pn": pn},
                        "",
                        MISSING,
                        {field: after[field] for field in PART_FIELDS},
                        "create",
                    )
                ],
            )
            return
        changes = [
            OpChange("parts", {"pn": pn}, field, before[field], after[field])
            for field in PART_FIELDS
            if not same_value(before[field], after[field])
        ]
        self._record_ops(action, changes)

    @staticmethod
    def _primary_op_id(
        ops: list[tuple[str, str]] | None, before: dict | None, after: dict | None
    ) -> str:
        """一次格位变更投影成一行 stock_log，用最能代表它的那条 op 的 id。"""
        if not ops:
            return ""
        want = ""
        if stock_key(before)[0] != stock_key(after)[0]:
            want = "pn"
        elif not same_value(stock_key(before)[1], stock_key(after)[1]):
            want = "qty"
        for index, (_op_id, field_name) in enumerate(ops):
            if field_name == want:
                return ops.pop(index)[0]
        return ops.pop(0)[0]
