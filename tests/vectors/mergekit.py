"""golden 合并向量的夹具工具：线格式 op → replay 行、快照装卸、分批应用。

只给 ``tests/vectors/build_vectors.py`` 与 ``tests/test_vectors.py`` 用，
不碰 ``stockloc/`` 业务代码。

这里的函数就是「向量怎样变成一次合并」的唯一定义，Dart 端对齐时照它做：

* ``wire_to_row``：线格式（``docs/远程同步方案.md`` §4.4）→ ``replay.apply_ops``
  要的行；``key`` 用 ``ops.encode_key`` 规范化（键排序、无空格），
  ``old`` / ``new`` 里 ``""`` 表示「不存在」（与 ``ops.encode_value(MISSING)`` 同义）。
* ``load_snapshot``：把 ``initial`` 的 5 张表装进一个空库（自增 id 不参与比较）。
* ``split_batches`` + ``apply_batches``：按 ``batches`` 切点分批调用 ``apply_ops``
  （= 多轮 pull），批内由 ``apply_ops`` 按 ``(hlc, device, seq)`` 自己排序。
* ``merged_state``：上面三步 + ``replay.dump``，返回最终 5 张表状态。
"""

from __future__ import annotations

from pathlib import Path

from stockloc.ops import PART_FIELDS, encode_key, encode_value
from stockloc.replay import apply_ops, dump
from stockloc.store import Store


def empty_snapshot() -> dict:
    """空库的 dump 形态：5 张同步表。"""
    return {"boxes": {}, "slots": {}, "parts": {}, "bom": {}, "pending": {}}


def wire_to_row(op: dict) -> dict:
    """线格式 op → ops 表行。``""`` 当「不存在」，其它值按 JSON 原样编码。"""
    return {
        "op_id": op["op_id"],
        "device": op["dev"],
        "seq": int(op["seq"]),
        "hlc": op["hlc"],
        "ts_utc": op.get("ts", ""),
        "batch": op.get("batch", ""),
        "action": op.get("action", ""),
        "tbl": op["tbl"],
        "key_json": encode_key(op["key"]),
        "field": op.get("field", ""),
        "kind": op.get("kind", "set"),
        "old_json": _wire_value(op.get("old", "")),
        "new_json": _wire_value(op.get("new", "")),
        "delta": op.get("delta"),
        "schema_v": int(op.get("v", 1)),
    }


def _wire_value(value):
    return "" if value == "" else encode_value(value)


def load_snapshot(store: Store, snapshot: dict) -> None:
    """把 dump 形态的快照写进空库；缺省值取 ``store.SCHEMA`` 的列默认值。"""
    for uid, box in sorted(snapshot.get("boxes", {}).items()):
        store.conn.execute(
            "INSERT INTO boxes(name, rows, cols, blocks, cell_w, cell_h,"
            " photo, rect, note, quad, uid) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            [
                box.get("name"),
                box.get("rows"),
                box.get("cols"),
                box.get("blocks", 1),
                box.get("cell_w", 25.0),
                box.get("cell_h", 22.0),
                box.get("photo"),
                box.get("rect", "0,0,1,1"),
                box.get("note", ""),
                box.get("quad", ""),
                uid,
            ],
        )
    for key, slot in sorted(snapshot.get("slots", {}).items()):
        uid, row, col = key.rsplit("/", 2)
        box_id = _box_id(store, uid)
        if box_id is None:
            raise ValueError(f"快照里的格位指向不存在的盒子：{key}")
        store.conn.execute(
            "INSERT INTO slots(box_id, row, col, pn, qty, note, spec, voltage)"
            " VALUES(?,?,?,?,?,?,?,?)",
            [
                box_id,
                int(row),
                int(col),
                slot.get("pn", ""),
                slot.get("qty"),
                slot.get("note", ""),
                slot.get("spec", ""),
                slot.get("voltage", ""),
            ],
        )
    for pn, part in sorted(snapshot.get("parts", {}).items()):
        columns = ", ".join(("pn",) + tuple(PART_FIELDS))
        marks = ", ".join("?" * (len(PART_FIELDS) + 1))
        store.conn.execute(
            f"INSERT INTO parts({columns}) VALUES({marks})",
            [pn] + [part.get(name, "") for name in PART_FIELDS],
        )
    for key, row in sorted(snapshot.get("bom", {}).items()):
        parent, child = key.split("\x1f", 1)
        store.conn.execute(
            "INSERT INTO bom(parent, child, qty) VALUES(?,?,?)",
            [parent, child, row.get("qty", 1.0)],
        )
    for pn, row in sorted(snapshot.get("pending", {}).items()):
        store.conn.execute(
            "INSERT INTO pending_parts(pn, qty) VALUES(?,?)",
            [pn, row.get("qty")],
        )
    store.conn.commit()


def _box_id(store: Store, uid: str) -> int | None:
    row = store.conn.execute("SELECT id FROM boxes WHERE uid=?", (uid,)).fetchone()
    return int(row[0]) if row else None


def split_batches(ops: list[dict], splits: list[int] | None = None) -> list[list[dict]]:
    """按切点把 op 分成多批（= 多次 pull）；``splits`` 省略就是一批。"""
    cuts = [0] + list(splits or []) + [len(ops)]
    return [ops[start:end] for start, end in zip(cuts, cuts[1:])]


def apply_batches(store: Store, batches: list[list[dict]]) -> int:
    """逐批调用 ``replay.apply_ops``，返回新应用条数之和。"""
    applied = 0
    for batch in batches:
        applied += apply_ops(store, [wire_to_row(op) for op in batch])
    return applied


def merged_state(snapshot: dict, ops: list[dict], path: str | Path,
                 splits: list[int] | None = None) -> tuple[dict, int]:
    """装载快照 → 分批应用 ops → 返回 (最终 dump, 实际新应用条数)。"""
    store = Store(path)
    try:
        load_snapshot(store, snapshot)
        applied = apply_batches(store, split_batches(ops, splits))
        return dump(store), applied
    finally:
        store.conn.close()


__all__ = [
    "apply_batches",
    "empty_snapshot",
    "load_snapshot",
    "merged_state",
    "split_batches",
    "wire_to_row",
]
