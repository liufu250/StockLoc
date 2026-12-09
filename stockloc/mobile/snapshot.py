"""手机读端的增量与全量：/api/changes、/api/ops、/api/snapshot（契约 §4）。

游标一律是 HLC 字符串（op_clock 的 MAX），语义是严格大于；不用自增 seq。
只读：全部走 ReadStore，不写库、不产生 op。
"""

from __future__ import annotations

import gzip
import json

from .. import __version__
from ..bom import pending_sort_key, split_spec
from ..ops import MISSING, decode_value
from . import API_VERSION
from .api_read import ApiError, int_param, part_entry, quad_json, utc_now

CHANGES_LIMIT_DEFAULT = 500
CHANGES_LIMIT_MAX = 2000
OPS_LIMIT_DEFAULT = 200
OPS_LIMIT_MAX = 1000


# ---------------- 行 → JSON（与 /api/changes 同形，快照也复用） ----------------
def sync_box(box, rev: str, read) -> dict:
    """§4.3 的 boxes[] 条目。"""
    return {
        "uid": box.uid,
        "deleted": False,
        "name": box.name,
        "rows": box.rows,
        "cols": box.cols,
        "blocks": box.blocks,
        "storage_type": box.storage_type,
        "block_width": box.block_width,
        "cell_w": float(box.cell_w),
        "cell_h": float(box.cell_h),
        "note": box.note,
        "rect": list(box.rect_values()),
        "quad": quad_json(box),
        "has_photo": read.photo_path(box) is not None,
        "box_rev": rev,
    }


def _sync_part(part: dict) -> dict:
    entry = part_entry(part)
    entry["deleted"] = False
    return entry


def _pending_entry(pn: str, qty) -> dict:
    base_pn, spec = split_spec(pn)
    return {
        "pn": pn,
        "deleted": False,
        "qty": qty,
        "base_pn": base_pn,
        "spec": spec,
    }


def _bom_entry(parent: str, child: str, qty: float) -> dict:
    return {"parent": parent, "child": child, "deleted": False, "qty": qty}


def _counts(entries: dict[str, list]) -> dict:
    return {
        "boxes": len(entries["boxes"]),
        "cells": len(entries["cells"]),
        "parts": len(entries["parts"]),
        "pending": len(entries["pending"]),
        "bom": len(entries["bom"]),
    }


# ---------------- /api/changes ----------------
def changes(api, params: dict) -> dict:
    read = api.read
    since = (params.get("since") or params.get("cursor") or "").strip()
    limit = int_param(params, "limit", CHANGES_LIMIT_DEFAULT, 1, CHANGES_LIMIT_MAX)
    water = read.clock_watermark()

    if since and since > water:
        # 客户端比服务端新：多半连到了另一个库（§4.2）
        raise ApiError(
            409, "cursor_ahead", "本地游标比电脑上的新，请重新全量同步"
        )

    oldest = read.clock_oldest()
    if since and oldest and since < oldest:
        # 比库里最早的记录还旧：无法证明连续性，只能走快照（§4.3 第 7 条）
        return {
            "api": API_VERSION,
            "cursor": water,
            "has_more": False,
            "reset_required": True,
            "boxes": [],
            "cells": [],
            "parts": [],
            "pending": [],
            "bom": [],
            "counts": _counts(
                {"boxes": [], "cells": [], "parts": [], "pending": [], "bom": []}
            ),
        }

    rows, has_more = read.clock_since(since, limit)
    keys: list[tuple[str, dict]] = []
    seen: set[tuple[str, str]] = set()
    for row in rows:
        marker = (row["tbl"], row["key_json"])
        if marker in seen:
            continue
        seen.add(marker)
        try:
            key = json.loads(row["key_json"])
        except ValueError:
            continue
        if isinstance(key, dict):
            keys.append((row["tbl"], key))

    wanted = {tbl for tbl, _key in keys}
    boxes_by_uid = (
        {box.uid: box for box in read.boxes()}
        if wanted & {"boxes", "slots"}
        else {}
    )
    revs = read.box_revs() if "boxes" in wanted else {}
    pending_set = read.pending_parts() if "pending" in wanted else set()
    pending_qtys = read.pending_qtys() if "pending" in wanted else {}
    bom_children = read.bom_children() if "bom" in wanted else {}

    boxes: list[dict] = []
    parts: list[dict] = []
    pending: list[dict] = []
    bom: list[dict] = []
    cells: list[dict] = []
    cell_index: dict[tuple[str, int, int], dict] = {}

    def add_cell(uid: str, row: int, col: int, cell: dict | None) -> None:
        """同一格只出一条；删除优先（避免「删了又被读成有料」的混排）。"""
        marker = (uid, row, col)
        entry = {"box_uid": uid, "row": row, "col": col, "deleted": cell is None}
        if cell is not None:
            entry["cell"] = cell
        old = cell_index.get(marker)
        if old is not None:
            if cell is None:
                old["deleted"] = True
                old.pop("cell", None)
            return
        cell_index[marker] = entry
        cells.append(entry)

    for tbl, key in keys:
        if tbl == "boxes":
            uid = str(key.get("uid") or "")
            box = boxes_by_uid.get(uid)
            if box is None:
                boxes.append({"uid": uid, "deleted": True})
            else:
                boxes.append(sync_box(box, revs.get(uid, ""), read))
        elif tbl == "slots":
            uid = str(key.get("box") or "")
            try:
                row = int(key.get("row"))
                col = int(key.get("col"))
            except (TypeError, ValueError):
                continue
            box = boxes_by_uid.get(uid)
            state = read.slot_state(box.id, row, col) if box is not None else None
            if state is not None:
                state = {
                    "pn": state.get("pn") or "",
                    "qty": state.get("qty"),
                    "note": state.get("note") or "",
                    "spec": state.get("spec") or "",
                    "voltage": state.get("voltage") or "",
                }
            add_cell(uid, row, col, state)
        elif tbl == "parts":
            pn = str(key.get("pn") or "")
            part = read.part(pn)
            if part is None:
                parts.append({"pn": pn, "deleted": True})
            else:
                parts.append(_sync_part(part))
        elif tbl == "pending":
            pn = str(key.get("pn") or "")
            if pn and pn in pending_set:
                pending.append(_pending_entry(pn, pending_qtys.get(pn)))
            else:
                pending.append({"pn": pn, "deleted": True})
        elif tbl == "bom":
            parent = str(key.get("parent") or "")
            child = str(key.get("child") or "")
            qty = dict(bom_children.get(parent, [])).get(child)
            if qty is None:
                bom.append({"parent": parent, "child": child, "deleted": True})
            else:
                bom.append(_bom_entry(parent, child, qty))

    # 盒子被删：它名下的格位也要下发墓碑，否则客户端会留一堆孤儿格位（§4.3 第 5 条）
    for entry in boxes:
        if entry.get("deleted"):
            for row, col in read.slot_keys(entry["uid"]):
                add_cell(entry["uid"], row, col, None)

    return {
        "api": API_VERSION,
        "cursor": rows[-1]["hlc"] if has_more and rows else water,
        "has_more": bool(has_more),
        "reset_required": False,
        "boxes": boxes,
        "cells": cells,
        "parts": parts,
        "pending": pending,
        "bom": bom,
        "counts": _counts(
            {"boxes": boxes, "cells": cells, "parts": parts, "pending": pending, "bom": bom}
        ),
    }


# ---------------- /api/ops ----------------
def ops(api, params: dict) -> dict:
    read = api.read
    since = (params.get("since") or params.get("cursor") or "").strip()
    limit = int_param(params, "limit", OPS_LIMIT_DEFAULT, 1, OPS_LIMIT_MAX)
    water = read.clock_watermark()
    if since and since > water:
        raise ApiError(409, "cursor_ahead", "本地游标比电脑上的新，请重新全量同步")

    rows, has_more = read.ops_since(since, limit)
    items = []
    for row in rows:
        try:
            key = json.loads(row["key_json"])
        except ValueError:
            key = {}
        items.append(
            {
                "v": int(row["schema_v"] or 1),
                "op_id": row["op_id"],
                "dev": row["device"],
                "seq": int(row["seq"]),
                "hlc": row["hlc"],
                "ts": row["ts_utc"],
                "batch": row["batch"],
                "action": row["action"],
                "tbl": row["tbl"],
                "key": key,
                "field": row["field"],
                "kind": row["kind"],
                # MISSING 编码成 ""（与 ops.encode_value 一致），其余是裸 JSON 值
                "old": _wire_value(row["old_json"]),
                "new": _wire_value(row["new_json"]),
            }
        )
    return {
        "api": API_VERSION,
        "cursor": rows[-1]["hlc"] if has_more and rows else water,
        "has_more": bool(has_more),
        "ops": items,
    }


def _wire_value(text: str):
    value = decode_value(text or "")
    return "" if value is MISSING else value


# ---------------- /api/snapshot ----------------
def snapshot(api, *, with_gzip: bool) -> tuple[bytes, dict]:
    read = api.read
    # 一个读事务里取全量，避免「盒子已建、格位还没写完」的混合快照（§4.4）
    with read.transaction():
        boxes = read.boxes()
        revs = read.box_revs()
        slots = read.search("")
        parts = read.parts()
        pending_pns = sorted(read.pending_parts(), key=pending_sort_key)
        pending_qtys = read.pending_qtys()
        bom_children = read.bom_children()
        water = read.clock_watermark()
        info = read.db_info()
        box_entries = [sync_box(box, revs.get(box.uid, ""), read) for box in boxes]
        part_entries = [_sync_part(part) for part in parts]

    uid_by_id = {box.id: box.uid for box in boxes}
    cells = []
    for slot in slots:
        uid = uid_by_id.get(slot.box_id)
        if not uid:
            continue
        cells.append(
            {
                "box_uid": uid,
                "row": slot.row,
                "col": slot.col,
                "deleted": False,
                "cell": {
                    "pn": slot.pn,
                    "qty": slot.qty,
                    "note": slot.note,
                    "spec": slot.spec,
                    "voltage": slot.voltage,
                },
            }
        )
    pending = [
        _pending_entry(pn, pending_qtys.get(pn)) for pn in pending_pns
    ]
    bom = [
        _bom_entry(parent, child, qty)
        for parent, children in bom_children.items()
        for child, qty in children
    ]

    payload = {
        "api": API_VERSION,
        "schema": int(info.get("schema") or 0),
        "device": str(info.get("device") or ""),
        "db_uuid": str(info.get("db_uuid") or ""),
        "app_version": __version__,
        "server_time": utc_now(),
        "cursor": water,
        "boxes": box_entries,
        "cells": cells,
        "parts": part_entries,
        "pending": pending,
        "bom": bom,
        "counts": _counts(
            {"boxes": box_entries, "cells": cells, "parts": part_entries,
             "pending": pending, "bom": bom}
        ),
        "bytes_hint": 0,
    }
    # 体积提示：先量一次未压缩的 JSON，再把它写进响应体。
    payload["bytes_hint"] = len(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    headers: dict = {}
    if with_gzip:
        headers["Content-Encoding"] = "gzip"
        headers["Vary"] = "Accept-Encoding"
        body = gzip.compress(body, 6)
    return body, headers
