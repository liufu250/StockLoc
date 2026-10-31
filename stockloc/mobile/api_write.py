"""手机写接口（契约 §6）：格位字段级写入、待入库、入库结果、变动记录撤销。

分工固定：

- HTTP 线程只做「读请求体 + 校验格式 + 生成一个 fn」，**不碰 Store**；
- 真正的写库代码全部包在 `MobileApp.submit_write` 的 fn 里，由 Qt 主线程的
  写队列串行执行（同一时刻只有一个写事务在跑）；
- 幂等在这里统一处理：fn 一进来先查 `IntentLog`，命中就原样回放首次响应，
  不再写库。

字段级写入的关键是「只写 set 里出现的字段」：格位字段先读当前行再合并，
料号档案字段先读档案再合并，因此电脑端在手机离线期间对**其它字段**的修改
不会被整格快照吞掉（契约 §6.2）。
"""

from __future__ import annotations

import math
import re
from typing import Any, Callable

from ..bom import PASSIVE_VALUE_RE, default_part_name, package_of, split_spec
from ..categories import split_category
from ..store import cell_label
from . import API_VERSION
from .api_read import ApiError, cell_state, check_uid, part_entry, path_int, utc_now

# 格位本身的字段（slots 表）与料号档案字段（parts 表）。
SLOT_FIELDS = ("pn", "qty", "note", "spec", "voltage")
PART_FIELDS = ("name", "name_major", "name_minor", "unit", "lcsc", "link")
SET_FIELDS = SLOT_FIELDS + PART_FIELDS

MAX_TEXT = 200
MAX_PN = 120
MAX_ACTION = 40
MAX_PENDING_ITEMS = 200
MAX_COMMIT_ROWS = 500
MAX_UNDO_IDS = 200
MAX_QTY = 1e9

INTENT_RE = re.compile(r"^[A-Za-z0-9._:-]{8,64}$")


# ---------------- 请求体校验（HTTP 线程） ----------------
def _text(value: Any, field: str, *, limit: int = MAX_TEXT, allow_empty: bool = True) -> str:
    if not isinstance(value, str):
        raise ApiError(422, "validation", f"{field} 必须是字符串", {"field": field})
    text = value.strip()
    if not allow_empty and not text:
        raise ApiError(422, "validation", f"{field} 不能为空", {"field": field})
    if len(text) > limit:
        raise ApiError(422, "validation", f"{field} 太长", {"field": field, "max": limit})
    return text


def _qty(value: Any) -> float | None:
    """数量：数字或 null；不接受 NaN / Infinity / 超范围。"""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ApiError(422, "validation", "qty 必须是数字或 null", {"field": "qty"})
    number = float(value)
    if not math.isfinite(number) or abs(number) > MAX_QTY:
        raise ApiError(422, "validation", "qty 超出范围", {"field": "qty"})
    return number


def _intent_id(payload: dict) -> str:
    raw = payload.get("intent_id")
    if not isinstance(raw, str) or not raw.strip():
        raise ApiError(400, "intent_required", "写请求必须带 intent_id（幂等键）")
    text = raw.strip()
    if not INTENT_RE.match(text):
        raise ApiError(
            400, "intent_required", "intent_id 只能是 8~64 位字母数字与 ._:-"
        )
    return text


def _action(payload: dict, default: str) -> str:
    raw = payload.get("action")
    if raw is None or raw == "":
        return default
    return _text(raw, "action", limit=MAX_ACTION) or default


def _base(payload: dict) -> dict:
    """base.hlc：字段名 → 客户端上次读到的 HLC（没记录过就是 null）。"""
    base = payload.get("base")
    if base is None:
        return {"hlc": None}
    if not isinstance(base, dict):
        raise ApiError(422, "validation", "base 必须是对象")
    hlc = base.get("hlc")
    if hlc is not None and not isinstance(hlc, dict):
        raise ApiError(422, "validation", "base.hlc 必须是对象")
    return {"hlc": hlc}


def parse_set(raw: Any) -> dict:
    """set 白名单与类型；空对象与未知字段都是 422。"""
    if not isinstance(raw, dict):
        raise ApiError(422, "validation", "set 必须是对象")
    if not raw:
        raise ApiError(422, "validation", "set 不能为空")
    unknown = [key for key in raw if key not in SET_FIELDS]
    if unknown:
        raise ApiError(
            422, "validation", "set 里有不支持的字段", {"fields": unknown}
        )
    result: dict[str, Any] = {}
    for key, value in raw.items():
        if key == "qty":
            result[key] = _qty(value)
        elif key == "pn":
            result[key] = _text(value, key, limit=MAX_PN)
        else:
            result[key] = _text(value, key)
    return result


def parse_cell(row_text: str, col_text: str) -> tuple[int, int]:
    return path_int(row_text, "row"), path_int(col_text, "col")


def parse_pending_item(raw: Any) -> dict:
    """一条待入库/入库结果行：pn 必填，其余可选。

    `given` 记下**请求里真的出现过**的键：写格位时只合并这些字段，
    没给的字段保持库里现值（字段级语义）。
    """
    if not isinstance(raw, dict):
        raise ApiError(422, "validation", "items 里每一项都必须是对象")
    item = {
        "pn": _text(raw.get("pn"), "pn", limit=MAX_PN, allow_empty=False),
        "qty": _qty(raw.get("qty")),
        "spec": _text(raw.get("spec") or "", "spec"),
        "voltage": _text(raw.get("voltage") or "", "voltage"),
        "name": _text(raw.get("name") or "", "name"),
        "name_minor": _text(raw.get("name_minor") or "", "name_minor"),
        "lcsc": _text(raw.get("lcsc") or "", "lcsc"),
        "link": _text(raw.get("link") or "", "link"),
        "note": _text(raw.get("note") or "", "note"),
    }
    item["given"] = {
        key
        for key in (
            "pn", "qty", "spec", "voltage", "name", "name_minor",
            "lcsc", "link", "note",
        )
        if key in raw
    }
    return item


def parse_commit_row(raw: Any) -> dict:
    item = parse_pending_item(raw)
    action = raw.get("action")
    if action is None or action == "":
        action = "pending"
    if action not in ("pending", "slot"):
        raise ApiError(
            422, "validation", "action 只能是 pending 或 slot", {"action": action}
        )
    item["action"] = action
    if action == "slot":
        if not raw.get("box_uid"):
            raise ApiError(
                422, "validation", "写入格位时缺少 box_uid", {"field": "box_uid"}
            )
        item["box_uid"] = check_uid(raw.get("box_uid"))
        item["row"] = _cell_index(raw.get("row"), "row")
        item["col"] = _cell_index(raw.get("col"), "col")
    return item


def _cell_index(value: Any, field: str) -> int:
    if isinstance(value, bool):
        raise ApiError(422, "validation", f"{field} 必须是整数", {"field": field})
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ApiError(
            422, "validation", f"{field} 必须是整数", {"field": field}
        ) from None
    if number < 0:
        raise ApiError(422, "validation", f"{field} 不能是负数", {"field": field})
    return number


def _string_list(payload: dict, name: str) -> list[str]:
    raw = payload.get(name)
    if raw is None:
        return []
    if not isinstance(raw, list) or any(not isinstance(x, str) for x in raw):
        raise ApiError(422, "validation", f"{name} 必须是字符串数组")
    values = [x.strip() for x in raw if x.strip()]
    if len(values) > MAX_UNDO_IDS:
        raise ApiError(422, "validation", f"{name} 最多 {MAX_UNDO_IDS} 条")
    return list(dict.fromkeys(values))


# ---------------- 落库（写队列里执行） ----------------
def box_by_uid(store, uid: str):
    """按 uid 找盒子：先精确匹配，再退回大小写不敏感（与读接口一致）。"""
    boxes = store.boxes()
    for box in boxes:
        if box.uid == uid:
            return box
    folded = uid.casefold()
    for box in boxes:
        if box.uid.casefold() == folded:
            return box
    return None


def _cell_of(store, box, row: int, col: int) -> tuple[int, int, int]:
    if not (0 <= row < box.rows and 0 <= col < box.cols):
        raise ApiError(422, "validation", "行列越界", {"row": row, "col": col})
    return box.id, row, col


def _check_base(store, box, row: int, col: int, fields: list[str], base: dict) -> None:
    """字段级前置校验：没给 → 412；对不上 → 409（契约 §1.8 的界线）。"""
    hlc = base.get("hlc")
    if not isinstance(hlc, dict):
        raise ApiError(
            412,
            "precondition_required",
            "写请求必须带 base.hlc（每个要写的字段都要给出上次读到的 HLC）",
            {"missing": list(fields)},
        )
    missing = [name for name in fields if name not in hlc]
    if missing:
        raise ApiError(
            412,
            "precondition_required",
            "base.hlc 缺少要写字段的前置值",
            {"missing": missing},
        )
    clock = store.clock_fields("slots", {"box": box.uid, "row": row, "col": col})
    for name in fields:
        wanted = hlc.get(name) or None
        current = clock.get(name) or None
        if wanted == current:
            continue
        # 客户端给了、服务端没有：那条记录可能已被压实，按通过处理。
        if wanted and not current:
            continue
        raise ApiError(
            409,
            "conflict_stale",
            "这个格位在你离线期间被改过",
            {
                "field": name,
                "base_hlc": wanted,
                "current_hlc": current,
                "current": cell_state(store.slot_state(box.id, row, col)),
            },
        )


def _slot_hlc(store, box, row: int, col: int) -> dict:
    clock = store.clock_fields("slots", {"box": box.uid, "row": row, "col": col})
    base = {name: clock.get(name) for name in SLOT_FIELDS}
    base["*"] = clock.get("*")
    return base


def _merge_slot(store, box_id: int, row: int, col: int, set_fields: dict) -> dict:
    """当前行 + set：pn 为空串等价删格（与 Store.set_slot 语义一致）。"""
    current = store.slot_state(box_id, row, col) or {
        "pn": "",
        "qty": None,
        "note": "",
        "spec": "",
        "voltage": "",
    }
    merged = {name: current.get(name) for name in SLOT_FIELDS}
    for name in SLOT_FIELDS:
        if name in set_fields:
            merged[name] = set_fields[name]
    merged["pn"] = _text(merged.get("pn") or "", "pn", limit=MAX_PN)
    return merged


def _name_from_set(set_fields: dict, current_name: str) -> str:
    """name 与 name_minor 是同一个 parts.name；name_major 只校验不落库。"""
    given = [set_fields[key] for key in ("name", "name_minor") if key in set_fields]
    if len(given) == 2 and given[0] != given[1]:
        raise ApiError(422, "validation", "name 与 name_minor 必须一致")
    name = given[0] if given else (current_name or "")
    major = set_fields.get("name_major") or None
    if major is not None:
        derived = split_category(name)[0]
        if major != derived:
            raise ApiError(
                422,
                "validation",
                "name_major 由小类推出，不能单独改（请改 name/name_minor）",
                {"name_major": major, "derived": derived, "name": name},
            )
    return name


def apply_part_fields(store, pn: str, set_fields: dict) -> dict:
    """字段级写料号档案：只写 set 里出现的字段，其余保持库里现值。"""
    if not pn:
        return {}
    before = store.part(pn) or {}
    wants = [key for key in ("name", "name_minor", "lcsc", "link") if key in set_fields]
    if wants:
        name = _name_from_set(set_fields, before.get("name", ""))
        store.save_part_meta(
            pn,
            name,
            before.get("spec", ""),
            before.get("voltage", ""),
            before.get("note", ""),
            set_fields.get("lcsc", before.get("lcsc", "")),
            before.get("dielectric", ""),
            before.get("tolerance", ""),
            set_fields.get("link", before.get("link", "")),
        )
    if "unit" in set_fields:
        # save_part_meta 不动 unit，只能走 upsert_part；把其余字段按现值一起传，
        # 免得它的「空值不覆盖」规则把刚写进去的值又改回去。
        after = store.part(pn) or before
        store.upsert_part(
            pn,
            after.get("name", ""),
            after.get("spec", ""),
            set_fields["unit"],
            after.get("voltage", ""),
            after.get("note", ""),
            after.get("lcsc", ""),
            after.get("dielectric", ""),
            after.get("tolerance", ""),
            after.get("link", ""),
        )
    return store.part(pn) or {}


def _apply_slot_write(
    store,
    *,
    uid: str,
    row: int,
    col: int,
    set_fields: dict,
    base: dict,
    action: str,
    precondition: list[str],
) -> dict:
    """PATCH / DELETE 的公共实现。"""
    box = box_by_uid(store, uid)
    if box is None:
        raise ApiError(404, "not_found", "盒子不存在")
    box_id, row, col = _cell_of(store, box, row, col)
    _check_base(store, box, row, col, precondition, base)

    current = store.slot_state(box_id, row, col)
    before = dict(current) if current else None
    merged = _merge_slot(store, box_id, row, col, set_fields)
    pn = merged["pn"]
    part_fields = {k: v for k, v in set_fields.items() if k in PART_FIELDS}
    if part_fields:
        if not pn:
            raise ApiError(422, "validation", "删格时不能再改料号档案字段", {"pn": ""})
        # 先写档案：stock_log 的 name 列要取到新名字。
        apply_part_fields(store, pn, part_fields)

    store.set_slot(
        box_id,
        row,
        col,
        pn,
        merged["qty"],
        merged["note"],
        merged["spec"],
        merged["voltage"],
    )
    after = store.slot_state(box_id, row, col)
    batch = store.log_stock(action, [(box_id, row, col, before, after)])

    part = store.part(pn) if pn else None
    return {
        "api": API_VERSION,
        "applied": True,
        "now": utc_now(),
        "box_uid": box.uid,
        "row": row,
        "col": col,
        "label": cell_label(row, col, box.cols, box.blocks),
        "cell": cell_state(after),
        "part": part_entry(part) if part else None,
        "batch": batch,
        "box_rev": store.box_rev(box.uid),
        "base": {"hlc": _slot_hlc(store, box, row, col)},
    }


def _display_pn(pn: str, spec: str) -> tuple[str, str, str]:
    """照抄 ui/stock_in_page.py:_split_pn：值 + 封装拼成待入库的 display pn。"""
    text = (pn or "").strip().replace("Ω", "R").replace("ω", "R")
    package = package_of(spec) if spec else ""
    base, suffix = split_spec(text)
    if suffix and not PASSIVE_VALUE_RE.match(base):
        base, suffix = text, ""
    if not suffix and package and PASSIVE_VALUE_RE.match(text):
        suffix = package
    if suffix and not text.endswith(f"-{suffix}"):
        display = f"{text}-{suffix}"
    else:
        display = text
    return display, (base or text), suffix


def _apply_pending_item(store, item: dict) -> dict:
    display, base, suffix = _display_pn(item["pn"], item.get("spec") or "")
    existing = store.part(base) or {}
    name = item.get("name") or item.get("name_minor") or existing.get("name", "")
    if not existing.get("pn"):
        name = name or default_part_name(base)
    store.upsert_part(
        base,
        name,
        suffix or existing.get("spec", ""),
        "",
        item.get("voltage", ""),
        item.get("note", ""),
        item.get("lcsc", ""),
        "",
        "",
        item.get("link", ""),
    )
    store.set_pending(display, True, item.get("qty"))
    return {
        "pn": display,
        "base_pn": base,
        "spec": suffix,
        "qty": item.get("qty"),
    }


def _pending_row(store, pn: str) -> dict:
    """一条待入库行的当前样子（与 GET /api/pending 的单行同形）。"""
    base_pn, spec = split_spec(pn)
    part = part_entry(store.part(base_pn) or store.part(pn) or {})
    part.pop("name_text", None)
    return {
        "pn": pn,
        "base_pn": base_pn,
        "spec": spec,
        "qty": store.pending_qtys().get(pn),
        "name": part["name"],
        "name_major": part["name_major"],
        "name_minor": part["name_minor"],
        "voltage": part["voltage"],
        "lcsc": part["lcsc"],
        "link": part["link"],
        "note": part["note"],
    }


def _apply_stock_in_slot(store, item: dict) -> dict:
    """入库结果直接写格位：字段级合并，没有 base 前置校验（行是刚解析出来的）。"""
    box = box_by_uid(store, item["box_uid"])
    if box is None:
        raise ApiError(404, "not_found", "盒子不存在")
    box_id, row, col = _cell_of(store, box, item["row"], item["col"])
    current = store.slot_state(box_id, row, col)
    before = dict(current) if current else None
    given = item.get("given") or set()
    set_fields = {"pn": item["pn"]}
    if "qty" in given:
        set_fields["qty"] = item["qty"]
    for key in ("spec", "voltage", "note"):
        if key in given:
            set_fields[key] = item[key]
    merged = _merge_slot(store, box_id, row, col, set_fields)
    part_fields = {
        key: item[key]
        for key in ("name", "name_minor", "lcsc", "link")
        if key in given and item.get(key)
    }
    if part_fields:
        apply_part_fields(store, merged["pn"], part_fields)
    store.set_slot(
        box_id,
        row,
        col,
        merged["pn"],
        merged["qty"],
        merged["note"],
        merged["spec"],
        merged["voltage"],
    )
    after = store.slot_state(box_id, row, col)
    batch = store.log_stock("手机入库", [(box_id, row, col, before, after)])
    return {
        "pn": merged["pn"],
        "box_uid": box.uid,
        "row": row,
        "col": col,
        "cell": cell_state(after),
        "batch": batch,
    }


class WriteApi:
    """HTTP 线程的入口：校验 + 投递，返回首次或回放的响应体。"""

    def __init__(self, app):
        self.app = app

    # ---------------- 幂等 + 队列 ----------------
    def _submit(
        self, endpoint: str, intent_id: str, fn: Callable[[Any], dict]
    ) -> dict:
        def job(store):
            hit = self.app.intents.get(intent_id)
            if hit is not None:
                body = dict(hit["body"])
                body["replayed"] = True
                # 游标是单调水位，回放时给最新的（契约 §6.7）。
                body["cursor"] = store.clock_watermark()
                return body
            body = fn(store)
            body["intent_id"] = intent_id
            body["replayed"] = False
            body["cursor"] = store.clock_watermark()
            self.app.intents.put(intent_id, endpoint, body)
            return body

        return self.app.submit_write(job)

    # ---------------- 格位 ----------------
    def patch_slot(self, uid: str, row_text: str, col_text: str, payload: dict) -> dict:
        set_fields = parse_set(payload.get("set"))
        base = _base(payload)
        action = _action(payload, "手机编辑格位")
        intent_id = _intent_id(payload)
        row, col = parse_cell(row_text, col_text)
        uid = check_uid(uid)
        # 前置校验按 set 里的格位字段；只改档案字段时校验 pn 一条即可。
        precondition = [name for name in SLOT_FIELDS if name in set_fields] or ["pn"]
        return self._submit(
            "slot_patch",
            intent_id,
            lambda store: _apply_slot_write(
                store,
                uid=uid,
                row=row,
                col=col,
                set_fields=set_fields,
                base=base,
                action=action,
                precondition=precondition,
            ),
        )

    def delete_slot(
        self, uid: str, row_text: str, col_text: str, payload: dict
    ) -> dict:
        base = _base(payload)
        action = _action(payload, "手机清空格位")
        intent_id = _intent_id(payload)
        row, col = parse_cell(row_text, col_text)
        uid = check_uid(uid)
        return self._submit(
            "slot_delete",
            intent_id,
            lambda store: _apply_slot_write(
                store,
                uid=uid,
                row=row,
                col=col,
                set_fields={"pn": ""},
                base=base,
                action=action,
                precondition=["pn", "*"],
            ),
        )

    # ---------------- 待入库 ----------------
    def add_pending(self, payload: dict) -> dict:
        raw = payload.get("items")
        if not isinstance(raw, list) or not raw:
            raise ApiError(422, "validation", "items 必须是非空数组")
        if len(raw) > MAX_PENDING_ITEMS:
            raise ApiError(422, "validation", f"items 最多 {MAX_PENDING_ITEMS} 条")
        items = [parse_pending_item(item) for item in raw]
        intent_id = _intent_id(payload)

        def job(store):
            rows = [_apply_pending_item(store, item) for item in items]
            return {
                "api": API_VERSION,
                "applied": True,
                "now": utc_now(),
                "count": len(rows),
                "items": rows,
            }

        return self._submit("pending_add", intent_id, job)

    def patch_pending(self, pending_id: str, payload: dict) -> dict:
        pn = _text(pending_id, "pn", limit=MAX_PN, allow_empty=False)
        set_fields = parse_set(payload.get("set"))
        intent_id = _intent_id(payload)

        def job(store):
            if pn not in store.pending_parts():
                raise ApiError(404, "not_found", "待入库里没有这一项")
            if "pn" in set_fields and set_fields["pn"] != pn:
                raise ApiError(422, "validation", "待入库的料号不能直接改名")
            if "qty" in set_fields:
                store.set_pending_qty(pn, set_fields["qty"])
            part_fields = {k: v for k, v in set_fields.items() if k in PART_FIELDS}
            if part_fields:
                base_pn, _spec = split_spec(pn)
                apply_part_fields(store, base_pn or pn, part_fields)
            return {
                "api": API_VERSION,
                "applied": True,
                "now": utc_now(),
                "item": _pending_row(store, pn),
            }

        return self._submit("pending_patch", intent_id, job)

    def delete_pending(self, pending_id: str, payload: dict) -> dict:
        pn = _text(pending_id, "pn", limit=MAX_PN, allow_empty=False)
        intent_id = _intent_id(payload)

        def job(store):
            if pn not in store.pending_parts():
                raise ApiError(404, "not_found", "待入库里没有这一项")
            store.set_pending(pn, False)
            return {
                "api": API_VERSION,
                "applied": True,
                "now": utc_now(),
                "pn": pn,
                "removed": True,
            }

        return self._submit("pending_delete", intent_id, job)

    # ---------------- 入库结果 ----------------
    def stock_in_commit(self, payload: dict) -> dict:
        raw = payload.get("rows")
        if not isinstance(raw, list) or not raw:
            raise ApiError(422, "validation", "rows 必须是非空数组")
        if len(raw) > MAX_COMMIT_ROWS:
            raise ApiError(422, "validation", f"rows 最多 {MAX_COMMIT_ROWS} 条")
        rows = [parse_commit_row(row) for row in raw]
        intent_id = _intent_id(payload)

        def job(store):
            # 先校验所有写格位的行，避免写了一半才发现第 5 行越界。
            boxes: dict[str, Any] = {}
            for item in rows:
                if item["action"] != "slot":
                    continue
                box = boxes.get(item["box_uid"])
                if box is None:
                    box = box_by_uid(store, item["box_uid"])
                    if box is None:
                        raise ApiError(
                            404,
                            "not_found",
                            "盒子不存在",
                            {"box_uid": item["box_uid"]},
                        )
                    boxes[item["box_uid"]] = box
                _cell_of(store, box, item["row"], item["col"])

            results = []
            pending_count = 0
            slot_count = 0
            for index, item in enumerate(rows):
                if item["action"] == "pending":
                    done = _apply_pending_item(store, item)
                    pending_count += 1
                    results.append({"index": index, "action": "pending", **done})
                    continue
                slot = _apply_stock_in_slot(store, item)
                slot_count += 1
                results.append({"index": index, "action": "slot", **slot})
            return {
                "api": API_VERSION,
                "applied": True,
                "now": utc_now(),
                "counts": {"pending": pending_count, "slot": slot_count},
                "results": results,
            }

        return self._submit("stock_in", intent_id, job)

    # ---------------- 变动记录撤销 ----------------
    def undo_stock_log(self, payload: dict) -> dict:
        op_ids = _string_list(payload, "op_ids")
        batch_ids = _string_list(payload, "batch_ids")
        if bool(op_ids) == bool(batch_ids):
            raise ApiError(422, "validation", "op_ids 与 batch_ids 必须且只能给一个")
        intent_id = _intent_id(payload)

        def job(store):
            batches = list(batch_ids)
            if op_ids:
                batches += store.stock_batches_for_ops(op_ids)
            batches = [batch for batch in dict.fromkeys(batches) if batch]
            if not batches:
                raise ApiError(404, "not_found", "没有可撤销的变动记录")
            restored, skipped = store.undo_stock_batches(batches)
            return {
                "api": API_VERSION,
                "applied": True,
                "now": utc_now(),
                "restored": restored,
                "skipped": skipped,
                "batches": batches,
            }

        return self._submit("stock_log_undo", intent_id, job)
