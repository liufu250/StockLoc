"""把 ops 重放进一个空库，并与源库做逐表比较（阶段 2 的机械门禁）。

漏挂任何一条写路径 → 重放结果与实库不等 → ``tests/test_ops.py`` 变红。
合并规则按 docs/同步方案.md §5：set 走 LWW，qty 走 §5.3.1 的折叠求值。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Iterable

from .ops import (
    BOARD_FIELDS,
    BOX_FIELDS,
    MISSING,
    PART_FIELDS,
    SLOT_FIELDS,
    WELD_FIELDS,
    decode_value,
    hlc_observe,
    same_value,
)
from .store import Store

# stock_log 是本机 UI 视图（§2.2 不进同步），不参与 dump 比较


def _num(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return round(float(value), 6)
    return value


def dump(store: Store) -> dict:
    """同步范围（boxes/slots/parts/bom/pending）的规范化快照。

    盒子用 uid 做键，格位用 "<uid>/<row>/<col>"，所以自增 id 不同不影响比较。
    """
    uid_by_id = {
        r["id"]: r["uid"] for r in store.conn.execute("SELECT id, uid FROM boxes")
    }
    boxes: dict[str, dict] = {}
    for r in store.conn.execute("SELECT * FROM boxes ORDER BY id"):
        boxes[r["uid"]] = {name: _num(r[name]) for name in BOX_FIELDS}
    slots: dict[str, dict] = {}
    for r in store.conn.execute("SELECT * FROM slots ORDER BY box_id, row, col"):
        uid = uid_by_id.get(r["box_id"])
        if not uid:
            continue
        key = f"{uid}/{r['row']}/{r['col']}"
        slots[key] = {name: _num(r[name]) for name in SLOT_FIELDS}
    parts = {
        r["pn"]: {name: r[name] for name in PART_FIELDS}
        for r in store.conn.execute("SELECT * FROM parts ORDER BY pn")
    }
    bom = {
        f"{r['parent']}\x1f{r['child']}": {"qty": _num(r["qty"])}
        for r in store.conn.execute("SELECT parent, child, qty FROM bom ORDER BY id")
    }
    pending = {
        r["pn"]: {"qty": _num(r["qty"])}
        for r in store.conn.execute("SELECT pn, qty FROM pending_parts ORDER BY pn")
    }
    boards = {}
    for r in store.conn.execute(
        "SELECT uid, name, created_at, root, source, kind, rows_json, image_sha1,"
        " files_json, assembly_json FROM bom_boards WHERE uid<>'' ORDER BY id"
    ):
        item = {
            "name": r["name"],
            "created_at": r["created_at"],
            "root": r["root"] or "",
            "source": r["source"] or "",
            "kind": r["kind"] or "bom",
            "rows_json": r["rows_json"] or "[]",
            "image": r["image_sha1"] or "",
            "files": store.files_from_json(r["files_json"] or "{}"),
            "assembly": store.assembly_from_text(r["assembly_json"] or "{}"),
        }
        boards[r["uid"]] = item
    weld = {
        r["board"]: json.loads(r["record"] or "{}")
        for r in store.conn.execute("SELECT board, record FROM weld_marks ORDER BY board")
    }
    return {
        "boxes": boxes,
        "slots": slots,
        "parts": parts,
        "bom": bom,
        "pending": pending,
        "boards": boards,
        "weld": weld,
    }


def diff(left: dict, right: dict) -> list[str]:
    """逐表逐键逐字段比较，返回人类可读的差异（最多由调用方截断）。"""
    problems: list[str] = []
    for table in left:
        a = left[table]
        b = right.get(table, {})
        for key in sorted(set(a) | set(b)):
            if key not in a:
                problems.append(f"{table}[{key}] 只在重放库")
                continue
            if key not in b:
                problems.append(f"{table}[{key}] 重放库缺失")
                continue
            for field in sorted(set(a[key]) | set(b[key])):
                va, vb = a[key].get(field, MISSING), b[key].get(field, MISSING)
                if va is MISSING or vb is MISSING or not same_value(va, vb):
                    problems.append(
                        f"{table}[{key}].{field}: 实库={va!r} 重放={vb!r}"
                    )
    return problems


def assert_same(left: dict, right: dict, label: str = "回放") -> None:
    problems = diff(left, right)
    if problems:
        head = "\n".join(f"  - {line}" for line in problems[:20])
        more = f"\n  …共 {len(problems)} 处" if len(problems) > 20 else ""
        raise AssertionError(f"{label}不一致：\n{head}{more}")


# ---------------- 应用 op ----------------
def op_rows(store: Store) -> list[dict]:
    rows = [
        dict(r)
        for r in store.conn.execute(
            "SELECT * FROM ops ORDER BY hlc, device, seq"
        )
    ]
    for row in rows:
        row["old"] = decode_value(row["old_json"])
        row["new"] = decode_value(row["new_json"])
        row["key"] = json.loads(row["key_json"])
    return rows


def _clock(store: Store, tbl: str, key_json: str, field: str) -> str:
    row = store.conn.execute(
        "SELECT hlc FROM op_clock WHERE tbl=? AND key_json=? AND field=?",
        (tbl, key_json, field),
    ).fetchone()
    return str(row[0]) if row else ""


def _set_clock(store: Store, op: dict, field: str | None = None) -> None:
    store.conn.execute(
        "INSERT INTO op_clock(tbl, key_json, field, hlc, op_id) VALUES(?,?,?,?,?)"
        " ON CONFLICT(tbl, key_json, field) DO UPDATE SET"
        " hlc=excluded.hlc, op_id=excluded.op_id"
        " WHERE excluded.hlc > op_clock.hlc",
        (op["tbl"], op["key_json"], field or (op["field"] or "*"), op["hlc"], op["op_id"]),
    )


def _blocked(store: Store, op: dict) -> bool:
    """墓碑或更晚的字段时钟挡住这条 op（§5.2 / §5.5）。"""
    tomb = _clock(store, op["tbl"], op["key_json"], "*")
    if tomb and tomb > op["hlc"]:
        return True
    if op["field"]:
        current = _clock(store, op["tbl"], op["key_json"], op["field"])
        if current and current > op["hlc"]:
            return True
    return False


def _box_id(store: Store, uid: str) -> int | None:
    row = store.conn.execute("SELECT id FROM boxes WHERE uid=?", (uid,)).fetchone()
    return int(row[0]) if row else None


def _insert_op(store: Store, op: dict) -> bool:
    cur = store.conn.execute(
        "INSERT OR IGNORE INTO ops(op_id, device, seq, hlc, ts_utc, batch, action,"
        " tbl, key_json, field, kind, old_json, new_json, delta, schema_v, published)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)",
        (
            op["op_id"],
            op["device"],
            op["seq"],
            op["hlc"],
            op["ts_utc"],
            op["batch"],
            op["action"],
            op["tbl"],
            op["key_json"],
            op["field"],
            op["kind"],
            op["old_json"],
            op["new_json"],
            op["delta"],
            op["schema_v"],
        ),
    )
    return cur.rowcount > 0


def _apply_box(store: Store, op: dict) -> None:
    key = op["key"]
    uid = key.get("uid", "")
    kind = op["kind"]
    if kind in ("create", "adopt"):
        if _blocked(store, op):
            return
        payload = dict(op["new"] or {})
        payload.setdefault("storage_type", "散料")
        existing = store.conn.execute(
            "SELECT id FROM boxes WHERE uid=?", (uid,)
        ).fetchone()
        if existing:
            # 迁移重入/重复 adopt：以 op 为准覆盖
            sets = ", ".join(f"{name}=?" for name in BOX_FIELDS)
            store.conn.execute(
                f"UPDATE boxes SET {sets} WHERE uid=?",
                [payload.get(name) for name in BOX_FIELDS] + [uid],
            )
        else:
            store.conn.execute(
                "INSERT INTO boxes(name, rows, cols, blocks, cell_w, cell_h,"
                " photo, rect, note, quad, storage_type, uid)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                [payload.get(name) for name in BOX_FIELDS] + [uid],
            )
        _set_clock(store, op, "*")
        return
    if kind == "del":
        if _blocked(store, op):
            return
        store.conn.execute("DELETE FROM boxes WHERE uid=?", (uid,))
        _set_clock(store, op, "*")
        return
    # 字段级 set
    if op["field"] not in BOX_FIELDS:
        return
    if _blocked(store, op):
        return
    box_id = _box_id(store, uid)
    if box_id is None:
        return
    store.conn.execute(
        f"UPDATE boxes SET {op['field']}=? WHERE id=?",
        (None if op["new"] is MISSING else op["new"], box_id),
    )
    _set_clock(store, op)


def _ensure_slot(store: Store, box_id: int, row: int, col: int) -> None:
    exists = store.conn.execute(
        "SELECT 1 FROM slots WHERE box_id=? AND row=? AND col=?",
        (box_id, row, col),
    ).fetchone()
    if exists:
        return
    store.conn.execute(
        "INSERT INTO slots(box_id, row, col, pn, qty, note, spec, voltage)"
        " VALUES(?,?,?,?,?,?,?,?)",
        (box_id, row, col, "", None, "", "", ""),
    )


def _apply_slot(store: Store, op: dict) -> None:
    key = op["key"]
    uid = key.get("box", "")
    row, col = int(key.get("row", 0)), int(key.get("col", 0))
    box_id = _box_id(store, uid)
    if box_id is None:
        return  # box_gone：不让幽灵格位回来
    kind = op["kind"]
    if kind in ("create", "adopt"):
        if _blocked(store, op):
            return
        payload = op["new"] or {}
        _ensure_slot(store, box_id, row, col)
        store.conn.execute(
            "UPDATE slots SET pn=?, qty=?, note=?, spec=?, voltage=?"
            " WHERE box_id=? AND row=? AND col=?",
            (
                payload.get("pn"),
                payload.get("qty"),
                payload.get("note") or "",
                payload.get("spec") or "",
                payload.get("voltage") or "",
                box_id,
                row,
                col,
            ),
        )
        _set_clock(store, op, "*")
        return
    if kind == "del":
        if _blocked(store, op):
            return
        store.conn.execute(
            "DELETE FROM slots WHERE box_id=? AND row=? AND col=?",
            (box_id, row, col),
        )
        _set_clock(store, op, "*")
        return
    # set 字段；qty 统一由折叠求值，不在这里写
    if op["field"] not in SLOT_FIELDS or op["field"] == "qty":
        return
    if _blocked(store, op):
        return
    _ensure_slot(store, box_id, row, col)
    store.conn.execute(
        f"UPDATE slots SET {op['field']}=? WHERE box_id=? AND row=? AND col=?",
        (None if op["new"] is MISSING else op["new"], box_id, row, col),
    )
    _set_clock(store, op)


def _apply_part(store: Store, op: dict) -> None:
    pn = op["key"].get("pn", "")
    kind = op["kind"]
    if kind in ("create", "adopt"):
        if _blocked(store, op):
            return
        payload = op["new"] or {}
        store.conn.execute(
            "INSERT INTO parts(pn, name, spec, unit, voltage, note, lcsc,"
            " dielectric, tolerance, link) VALUES(?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(pn) DO UPDATE SET"
            " name=excluded.name, spec=excluded.spec, unit=excluded.unit,"
            " voltage=excluded.voltage, note=excluded.note, lcsc=excluded.lcsc,"
            " dielectric=excluded.dielectric, tolerance=excluded.tolerance,"
            " link=excluded.link",
            [pn] + [payload.get(name, "") for name in PART_FIELDS],
        )
        _set_clock(store, op, "*")
        return
    if kind == "del":
        if _blocked(store, op):
            return
        store.conn.execute("DELETE FROM parts WHERE pn=?", (pn,))
        _set_clock(store, op, "*")
        return
    if op["field"] not in PART_FIELDS or _blocked(store, op):
        return
    store.conn.execute(
        f"UPDATE parts SET {op['field']}=? WHERE pn=?",
        ("" if op["new"] is MISSING else op["new"], pn),
    )
    _set_clock(store, op)


def _apply_bom(store: Store, op: dict) -> None:
    parent = op["key"].get("parent", "")
    child = op["key"].get("child", "")
    kind = op["kind"]
    if kind in ("create", "adopt"):
        if _blocked(store, op):
            return
        qty = (op["new"] or {}).get("qty")
        store.conn.execute(
            "INSERT INTO bom(parent, child, qty) VALUES(?,?,?)"
            " ON CONFLICT(parent,child) DO UPDATE SET qty=excluded.qty",
            (parent, child, 1.0 if qty is None else float(qty)),
        )
        _set_clock(store, op, "*")
        return
    if kind == "del":
        if _blocked(store, op):
            return
        store.conn.execute("DELETE FROM bom WHERE parent=? AND child=?", (parent, child))
        _set_clock(store, op, "*")
        return
    if op["field"] != "qty" or _blocked(store, op):
        return
    store.conn.execute(
        "UPDATE bom SET qty=? WHERE parent=? AND child=?",
        (0.0 if op["new"] is MISSING else float(op["new"]), parent, child),
    )
    _set_clock(store, op)


def _apply_pending(store: Store, op: dict) -> None:
    pn = op["key"].get("pn", "")
    kind = op["kind"]
    if kind in ("create", "adopt"):
        if _blocked(store, op):
            return
        qty = (op["new"] or {}).get("qty")
        batch_id = store._ensure_pending_batch()
        store.conn.execute(
            "INSERT INTO pending_parts(pn, qty, batch_id) VALUES(?,?,?)"
            " ON CONFLICT(pn) DO UPDATE SET qty=excluded.qty",
            (pn, qty, batch_id),
        )
        _set_clock(store, op, "*")
        return
    if kind == "del":
        if _blocked(store, op):
            return
        store.conn.execute("DELETE FROM pending_parts WHERE pn=?", (pn,))
        _set_clock(store, op, "*")
        return
    if op["field"] != "qty" or _blocked(store, op):
        return
    store.conn.execute(
        "UPDATE pending_parts SET qty=? WHERE pn=?",
        (None if op["new"] is MISSING else op["new"], pn),
    )
    _set_clock(store, op)


def _apply_board(store: Store, op: dict) -> None:
    """板子档案：整份快照一条 op（create/adopt/set/del），按 uid 落库。"""
    uid = op["key"].get("uid", "")
    if not uid:
        return
    kind = op["kind"]
    if kind == "del":
        if _blocked(store, op):
            return
        store.conn.execute("DELETE FROM bom_boards WHERE uid=?", (uid,))
        _set_clock(store, op, "*")
        return
    if kind not in ("create", "adopt", "set"):
        return
    if _blocked(store, op):
        return
    payload = op["new"] if isinstance(op["new"], dict) else {}
    if not payload:
        return
    # 档案行可能是远端给的 JSON 文本，也可能是数组：统一成文本再落库。
    rows_json = payload.get("rows_json", "[]")
    if not isinstance(rows_json, str):
        rows_json = json.dumps(rows_json, ensure_ascii=False)
        # 行内容两边写法不同（空格、字段顺序）会让 dump 比较失败：过一次规范化
        try:
            rows_json = json.dumps(
                [store._board_row(item) for item in json.loads(rows_json)],
                ensure_ascii=False,
            )
        except (ValueError, TypeError):
            rows_json = "[]"
    image_sha1 = str(payload.get("image") or "")
    # 附件：老客户端（不认识 files）写回来时没有这个键 —— 那就保持本机现有的，
    # 别把本机已经上传的制版 / 坐标抹掉；键在（哪怕是空对象）才按它覆盖。
    raw_files = payload.get("files", MISSING)
    files = _board_files(store, raw_files) if raw_files is not MISSING else None
    # 装配进度同理：老客户端不认识 assembly，写回来时没有这个键 —— 保留本机进度；
    # 键在（哪怕是空对象）才按它覆盖（空对象 = 对方「装配重置」过）。
    raw_assembly = payload.get("assembly", MISSING)
    assembly = (
        None
        if raw_assembly is MISSING
        else store.assembly_from_text(raw_assembly)
    )
    exists = store.conn.execute(
        "SELECT id, image_sha1 FROM bom_boards WHERE uid=?", (uid,)
    ).fetchone()
    name = str(payload.get("name") or "未命名 BOM")
    created_at = str(payload.get("created_at") or "")
    root = str(payload.get("root") or "")
    source = str(payload.get("source") or "")
    raw_kind = str(payload.get("kind") or "")
    board_kind = raw_kind if raw_kind in ("weld", "fab") else "bom"
    if exists is None:
        store.conn.execute(
            "INSERT INTO bom_boards(name, created_at, root, source, kind, rows_json,"
            " image, image_sha1, uid, files_json, assembly_json)"
            " VALUES(?,?,?,?,?,?,NULL,?,?,?,?)",
            (
                name,
                created_at,
                root,
                source,
                board_kind,
                rows_json,
                image_sha1,
                uid,
                json.dumps(files or {}, ensure_ascii=False),
                json.dumps(assembly or {}, ensure_ascii=False, sort_keys=True),
            ),
        )
        _set_clock(store, op, "*")
        return
    # 已有的档案：不要用空的 image_sha1 盖掉本机已经有图的板（对方可能只是还没传图）；
    # 附件同理：对方没给 files 就保留本机这份（老客户端写回的快照里没这个键）
    keep_sha1 = str(exists["image_sha1"] or "")
    store.conn.execute(
        "UPDATE bom_boards SET name=?, created_at=?, root=?, source=?, kind=?,"
        " rows_json=?, image_sha1=?, files_json=?, assembly_json=? WHERE uid=?",
        (
            name,
            created_at,
            root,
            source,
            board_kind,
            rows_json,
            image_sha1 or keep_sha1,
            (
                json.dumps(files, ensure_ascii=False)
                if files is not None
                else store.conn.execute(
                    "SELECT files_json FROM bom_boards WHERE uid=?", (uid,)
                ).fetchone()["files_json"]
            ),
            (
                json.dumps(assembly, ensure_ascii=False, sort_keys=True)
                if assembly is not None
                else store.conn.execute(
                    "SELECT assembly_json FROM bom_boards WHERE uid=?", (uid,)
                ).fetchone()["assembly_json"]
            ),
            uid,
        ),
    )
    _set_clock(store, op)


def _board_files(store: Store, raw) -> dict[str, dict]:
    """附件表规范化：对方可能只给了角色和 sha1，缺的字段补空。"""
    text = raw if isinstance(raw, str) else json.dumps(raw or {})
    return store.files_from_json(text)


def _apply_weld(store: Store, op: dict) -> None:
    """焊接进度：整块板一条记录，字段级 LWW 落在「这块板」这一层。"""
    board = op["key"].get("board", "")
    if not board:
        return
    kind = op["kind"]
    if kind == "del":
        if _blocked(store, op):
            return
        store.conn.execute("DELETE FROM weld_marks WHERE board=?", (board,))
        _set_clock(store, op, "*")
        return
    if op["field"] not in WELD_FIELDS and op["field"]:
        return
    if _blocked(store, op):
        return
    payload = op["new"]
    if not isinstance(payload, dict) or not payload:
        return
    store.conn.execute(
        "INSERT INTO weld_marks(board, record) VALUES(?,?)"
        " ON CONFLICT(board) DO UPDATE SET record=excluded.record",
        (board, json.dumps(payload, ensure_ascii=False, sort_keys=True)),
    )
    _set_clock(store, op)


_APPLIERS = {
    "boxes": _apply_box,
    "slots": _apply_slot,
    "parts": _apply_part,
    "bom": _apply_bom,
    "pending": _apply_pending,
    "boards": _apply_board,
    "weld": _apply_weld,
}


def fold_qty(store: Store, key_json: str) -> float | None:
    """按 §5.3.1 折叠某格位的 qty：与 op 到达顺序无关。

    行级 create/adopt 是折叠的起点（重新录入后从它的数量继续），del 之后
    的旧 qty op 不再参与；set 覆盖之前的 delta，其后的 delta 叠加。
    """
    boundary = store.conn.execute(
        "SELECT hlc, kind, new_json FROM ops WHERE tbl='slots' AND key_json=?"
        " AND field='' AND kind IN ('create','adopt','del')"
        " ORDER BY hlc DESC, device DESC, seq DESC LIMIT 1",
        (key_json,),
    ).fetchone()
    qty: float | None = None
    base = ""
    if boundary is not None:
        base = boundary["hlc"]
        if boundary["kind"] != "del":
            payload = decode_value(boundary["new_json"])
            if isinstance(payload, dict):
                qty = payload.get("qty")
                qty = None if qty is None else float(qty)
    sql = (
        "SELECT hlc, kind, new_json, delta FROM ops"
        " WHERE tbl='slots' AND key_json=? AND field='qty'"
    )
    args: list = [key_json]
    if base:
        sql += " AND hlc > ?"
        args.append(base)
    sql += " ORDER BY hlc, device, seq"
    for row in store.conn.execute(sql, args):
        if row["kind"] == "set":
            value = decode_value(row["new_json"])
            qty = None if value is MISSING or value is None else float(value)
            base = row["hlc"]
        elif row["kind"] == "delta" and row["hlc"] > base:
            qty = (0.0 if qty is None else qty) + float(row["delta"] or 0)
    return qty


def _recalc_qty(store: Store, key_json: str) -> None:
    key = json.loads(key_json)
    box_id = _box_id(store, key.get("box", ""))
    if box_id is None:
        return
    row = store.conn.execute(
        "SELECT 1 FROM slots WHERE box_id=? AND row=? AND col=?",
        (box_id, int(key.get("row", 0)), int(key.get("col", 0))),
    ).fetchone()
    if row is None:
        return
    store.conn.execute(
        "UPDATE slots SET qty=? WHERE box_id=? AND row=? AND col=?",
        (fold_qty(store, key_json), box_id, int(key["row"]), int(key["col"])),
    )


def apply_ops(store: Store, rows: Iterable[dict], *, project: bool = False) -> int:
    """把一批 op 应用到 store；按 (hlc, device, seq) 排序，返回新应用条数。

    ``project=True`` 时同时把格位 op 投影成 stock_log 行（拉取远端时用），
    靠 op_id 唯一索引幂等。本机自检用 project=False：stock_log 是本机视图，
    老库里同步之前的历史行无法从 ops 重建。
    """
    ordered = sorted(rows, key=lambda r: (r["hlc"], r["device"], int(r["seq"])))
    for op in ordered:
        if "key" not in op:
            op["key"] = json.loads(op["key_json"])
        if "old" not in op:
            op["old"] = decode_value(op.get("old_json", ""))
        if "new" not in op:
            op["new"] = decode_value(op.get("new_json", ""))
    inserted: list[dict] = []
    for op in ordered:
        if _insert_op(store, op):
            inserted.append(op)
    touched: set[str] = set()
    for op in inserted:
        ms, counter = hlc_observe(op["hlc"], store._hlc_ms, store._hlc_counter)
        store._hlc_ms, store._hlc_counter = ms, counter
        applier = _APPLIERS.get(op["tbl"])
        if applier is None:
            continue
        if op["tbl"] == "slots" and op["field"] == "qty":
            # 数量最后统一折叠，先记下受影响的格位
            if op["kind"] in ("set", "delta"):
                touched.add(op["key_json"])
                continue
        applier(store, op)
    for key_json in touched:
        _recalc_qty(store, key_json)
    if project:
        for op in inserted:
            _project_stock_log(store, op)
    for key_name, value in (
        ("hlc_ms", store._hlc_ms),
        ("hlc_counter", store._hlc_counter),
    ):
        store.conn.execute(
            "INSERT INTO meta(key, value) VALUES(?,?)"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key_name, str(value)),
        )
    store.conn.commit()
    return len(inserted)


# ---------------- 远端 op 的 stock_log 投影 ----------------
def _local_ts(ts_utc: str) -> str:
    try:
        moment = datetime.strptime(ts_utc, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc
        )
    except ValueError:
        moment = datetime.now(timezone.utc)
    return moment.astimezone().strftime("%Y-%m-%d %H:%M:%S")


def _project_stock_log(store: Store, op: dict) -> None:
    """§3.4：只投影"料号或数量变化"的格位 op；op_id 唯一索引去重。"""
    if op["tbl"] != "slots" or not op["op_id"]:
        return
    field = op["field"]
    kind = op["kind"]
    if kind in ("adopt", "baseline"):
        # 整库接入走 baseline，不把几百条 adopt 灌进「变动记录」
        return
    if kind in ("set",) and field not in ("pn", "qty"):
        return
    key = op["key"]
    box = store.conn.execute(
        "SELECT id, name, cols, blocks FROM boxes WHERE uid=?", (key.get("box", ""),)
    ).fetchone()
    if box is None:
        return
    row, col = int(key.get("row", 0)), int(key.get("col", 0))
    slot = store.conn.execute(
        "SELECT pn, qty FROM slots WHERE box_id=? AND row=? AND col=?",
        (box["id"], row, col),
    ).fetchone()
    old_pn, new_pn = "", (slot["pn"] if slot else "") or ""
    old_qty, new_qty = None, None if slot is None else slot["qty"]
    if kind == "set" and field == "pn":
        old_pn = "" if op["old"] is MISSING else (op["old"] or "")
        new_pn = "" if op["new"] is MISSING else (op["new"] or "")
        old_qty = new_qty = None if slot is None else slot["qty"]
    elif kind == "set" and field == "qty":
        old_qty = None if op["old"] is MISSING else op["old"]
        new_qty = None if op["new"] is MISSING else op["new"]
    elif kind == "delta":
        old_pn = new_pn
        old_qty = None if op["old"] is MISSING else op["old"]
        new_qty = None if op["new"] is MISSING else op["new"]
    elif kind == "del":
        payload = op["old"] if isinstance(op["old"], dict) else {}
        old_pn = payload.get("pn", "")
        new_pn = ""
        old_qty = payload.get("qty")
        new_qty = None
    elif kind in ("create", "adopt"):
        payload = op["new"] if isinstance(op["new"], dict) else {}
        old_pn = ""
        new_pn = payload.get("pn", "")
        old_qty = None
        new_qty = payload.get("qty")
    else:
        return
    pn = (new_pn or old_pn or "").strip()
    name = ""
    if pn:
        part = store.conn.execute("SELECT name FROM parts WHERE pn=?", (pn,)).fetchone()
        name = (part["name"] if part else "") or ""
    before = (
        ""
        if kind in ("create", "adopt")
        else json.dumps(
            {"pn": old_pn, "qty": old_qty}, ensure_ascii=False
        )
    )
    after = (
        ""
        if kind == "del"
        else json.dumps({"pn": new_pn, "qty": new_qty}, ensure_ascii=False)
    )
    store.conn.execute(
        "INSERT OR IGNORE INTO stock_log(ts, action, batch, box_id, box, row, col,"
        " label, pn, name, old_qty, new_qty, before_json, after_json, op_id, device)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            _local_ts(op["ts_utc"]),
            op["action"],
            op["batch"],
            box["id"],
            box["name"],
            row,
            col,
            _cell_label(row, col, box["cols"], box["blocks"]),
            pn,
            name,
            old_qty,
            new_qty,
            before,
            after,
            op["op_id"],
            op["device"],
        ),
    )


def _cell_label(row: int, col: int, cols: int, blocks: int) -> str:
    from .store import cell_label

    return cell_label(row, col, cols, blocks)
