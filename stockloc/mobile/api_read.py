"""手机只读接口（契约 §3）的载荷构造。

HTTP 层（server.py）只管路由与收发；这里只做「读库 → 契约里的 JSON」。
所有读都走 MobileApp.read_store（ReadStore：WAL + 单锁），不碰 Store 的写方法。

字段、状态码、游标语义一律照 docs/手机API契约.md，不自己加东西。
"""

from __future__ import annotations

import hashlib
import re
import threading
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote

from PySide6.QtCore import QBuffer, QIODevice

from .. import __version__
from ..bom import pending_sort_key, split_spec
from ..box_thumb import render_box_thumb
from ..categories import category_text, split_category
from ..store import cell_label
from . import API_VERSION, APP_NAME

# 契约 §3.2 的 limits（服务端硬上限，客户端只用来预判）
LIMITS = {
    "search_limit_max": 200,
    "changes_limit_max": 2000,
    "photo_bytes_max": 12 * 1024 * 1024,
    "job_seconds_max": 300,
}

SEARCH_LIMIT_DEFAULT = 50
SEARCH_LIMIT_MAX = 200
PENDING_LIMIT_DEFAULT = 500
PENDING_LIMIT_MAX = 2000
BOM_LIMIT_DEFAULT = 2000
BOM_LIMIT_MAX = 5000
STOCK_LOG_LIMIT_DEFAULT = 100
STOCK_LOG_LIMIT_MAX = 500
# 偏移游标要「读到这里」才能判断 has_more：一次最多从库里取这么多行，避免无限翻页。
STOCK_LOG_PAGE_MAX = 5000
SAME_PN_MAX = 20

THUMB_W_DEFAULT = 320
THUMB_W_MIN = 120
THUMB_W_MAX = 960
THUMB_CACHE_MAX = 64
# 与 box_thumb.render_box_thumb 里的内边距一致：算缓存键里的高度要用它。
THUMB_PAD = 6
# 1×40 这种极端盒子按宽度算高度会得到几万像素的图，超过这个高度就按高度缩。
THUMB_MAX_HEIGHT = 1024

CELL_RE = re.compile(r"^\d{1,3}-\d{1,3}$")
# 盒子 uid 的语法范围：新盒子是 uuid4 hex，老库迁移出来的是 legacy-<id>-<sha1[:8]>，
# 以后也可能带点或冒号，所以只挡明显不合法的（超长、含 /、空白、控制字符）。
UID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")


class ApiError(Exception):
    """带 HTTP 状态码的接口错误；server 层负责转成契约错误体（§1.7）。"""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        detail: dict | None = None,
    ):
        super().__init__(message)
        self.status = int(status)
        self.code = code
        self.message = message
        self.detail = detail


def utc_now() -> str:
    """墙上时间：ISO8601 UTC，秒精度，Z 结尾（契约 §1.4）。"""
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


# ---------------- 参数 ----------------
def int_param(params: dict, name: str, default: int, lo: int, hi: int) -> int:
    """整数参数：越界夹紧（不报错），非数字才算请求不合法。"""
    raw = (params.get(name) or "").strip()
    if not raw:
        return int(default)
    try:
        value = int(raw)
    except ValueError:
        raise ApiError(400, "bad_request", f"{name} 必须是整数") from None
    return max(int(lo), min(int(hi), value))


def offset_param(params: dict) -> int:
    """偏移游标 o<offset>；客户端只做原样回传，这里只认这一种形式。"""
    raw = (params.get("cursor") or "").strip()
    if not raw:
        return 0
    if not raw.startswith("o") or not raw[1:].isdigit():
        raise ApiError(400, "bad_request", "cursor 不合法")
    return int(raw[1:])


def bool_param(params: dict, name: str) -> bool:
    return (params.get(name) or "").strip().lower() in {"1", "true", "yes"}


def path_int(text: str, name: str) -> int:
    try:
        return int(unquote(text))
    except (TypeError, ValueError):
        raise ApiError(422, "validation", f"{name} 必须是整数") from None


def check_uid(uid: str) -> str:
    """盒子标识的语法检查：只拒绝明显不合法的值，不判断盒子是否存在。

    uid 不一定是 32 位 hex（老库是 `legacy-<id>-<sha1[:8]>`），所以这里不做
    格式归一化，也不盲目小写 —— 大小写敏感的 uid 交给 `_box_by_uid` 先精确匹配。
    """
    uid = unquote(uid or "").strip()
    if not UID_RE.match(uid):
        raise ApiError(404, "not_found", "盒子不存在")
    return uid


# ---------------- 行 → JSON ----------------
def part_entry(part: dict) -> dict:
    """parts 表一行 + 大类/小类派生字段（契约 §3.9 的 part / §4.3 的 parts[]）。"""
    name = part.get("name") or ""
    major, minor = split_category(name)
    return {
        "pn": part.get("pn") or "",
        "name": name,
        "name_major": major,
        "name_minor": minor,
        "name_text": category_text(name),
        "spec": part.get("spec") or "",
        "voltage": part.get("voltage") or "",
        "unit": part.get("unit") or "",
        "note": part.get("note") or "",
        "lcsc": part.get("lcsc") or "",
        "dielectric": part.get("dielectric") or "",
        "tolerance": part.get("tolerance") or "",
        "link": part.get("link") or "",
    }


def cell_state(state: dict | None) -> dict | None:
    """格位当前值：空格位就是 null（契约 §3.9）。"""
    if not state:
        return None
    return {
        "pn": state.get("pn") or "",
        "qty": state.get("qty"),
        "note": state.get("note") or "",
        "spec": state.get("spec") or "",
        "voltage": state.get("voltage") or "",
    }


def quad_json(box) -> list[list[float]] | None:
    quad = box.quad_values()
    if quad is None:
        return None
    return [[float(x), float(y)] for x, y in quad]


class ReadApi:
    """只读接口 + 缩略图 LRU。一个进程一份，由 MobileApp 持有。"""

    def __init__(self, app):
        self.app = app
        # 键 = (box_id, box_rev, marks, w, h)：box_rev 变了就是新键，旧键自然淘汰。
        self._thumbs: OrderedDict[tuple, bytes] = OrderedDict()
        self._thumb_lock = threading.Lock()

    # ---------------- 基础 ----------------
    @property
    def read(self):
        read = self.app.read_store
        if read is None:
            raise ApiError(503, "not_running", "手机访问已关闭")
        return read

    def _db_info(self) -> dict:
        info = self.read.db_info()
        return {
            "schema": int(info.get("schema") or 0),
            "device": str(info.get("device") or ""),
            "db_uuid": str(info.get("db_uuid") or ""),
        }

    def _box_by_uid(self, uid: str):
        """按 uid 找盒子：先精确匹配（uid 可能大小写敏感），再退回大小写不敏感。"""
        uid = check_uid(uid)
        boxes = self.read.boxes()
        for box in boxes:
            if box.uid == uid:
                return box
        folded = uid.casefold()
        for box in boxes:
            if box.uid.casefold() == folded:
                return box
        return None

    def _filled_map(self) -> dict[int, int]:
        counts: dict[int, int] = {}
        for slot in self.read.search(""):
            counts[slot.box_id] = counts.get(slot.box_id, 0) + 1
        return counts

    # ---------------- 无状态信息 ----------------
    def health(self, *, tls: bool) -> dict:
        info = self._db_info()
        configured = bool(self.app.configured)
        return {
            "ok": True,
            "app": APP_NAME,
            "app_version": __version__,
            "api": API_VERSION,
            "schema": info["schema"],
            "tls": bool(tls),
            # 手机靠 server_id 判断「还是不是那台电脑」；scheme/port 用于重组地址。
            "server_id": str(self.app.server_id),
            "server_name": str(self.app.server_name),
            "port": int(self.app.port),
            "scheme": "https" if tls else "http",
            "needs_pair": not configured,
            "paired": int(self.app.paired_count),
            # 阶段 1 的页面用这个字段；保留它不破坏老客户端。
            "configured": configured,
            "server_time": utc_now(),
        }

    def meta(self, device: dict) -> dict:
        info = self._db_info()
        return {
            "api": API_VERSION,
            "schema": info["schema"],
            "app_version": __version__,
            "server_time": utc_now(),
            "device": {
                "token_id": device.get("token_id", ""),
                "name": device.get("name", ""),
                "platform": device.get("platform", ""),
            },
            "server": {
                "name": APP_NAME,
                "device_id": info["device"],
                "db_uuid": info["db_uuid"],
            },
            "cursor": self.read.clock_watermark(),
            "limits": dict(LIMITS),
            "features": {
                "write": bool(self.app.writes_enabled),
                "ocr": bool(self.app.ocr_enabled),
                "weld": bool(self.app.writes_enabled),
            },
        }

    # ---------------- 搜索 ----------------
    def search(self, params: dict) -> dict:
        keyword = (
            (params.get("q") or "")
            .strip()
            .replace("Ω", "R")
            .replace("ω", "R")
        )
        limit = int_param(params, "limit", SEARCH_LIMIT_DEFAULT, 1, SEARCH_LIMIT_MAX)
        offset = offset_param(params)

        slots = self._keyword_slots(keyword)
        uid_by_id = {box.id: box.uid for box in self.read.boxes()}
        total = len(slots)
        page = slots[offset : offset + limit]

        items = []
        for slot in page:
            major, minor = split_category(slot.name)
            items.append(
                {
                    "pn": slot.pn,
                    "name": slot.name,
                    "name_major": major,
                    "name_minor": minor,
                    "name_text": category_text(slot.name),
                    "qty": slot.qty,
                    "unit": slot.unit,
                    "spec": slot.spec,
                    "voltage": slot.voltage,
                    "lcsc": slot.lcsc,
                    "note": slot.note,
                    "box_uid": uid_by_id.get(slot.box_id, ""),
                    "box_name": slot.box,
                    "row": slot.row,
                    "col": slot.col,
                    "label": slot.label,
                    "cell_number": slot.number,
                }
            )
        return {
            "api": API_VERSION,
            "cursor": f"o{offset + len(page)}",
            "has_more": offset + len(page) < total,
            "total_estimate": total,
            "items": items,
        }

    def _keyword_slots(self, keyword: str) -> list:
        """照抄 ui/inventory_page.py:_keyword_slots（契约 §3.3 的 q 语义）。"""
        read = self.read
        is_cell = bool(CELL_RE.match(keyword))
        slots = read.search("" if is_cell else keyword)
        if is_cell:
            return [slot for slot in slots if slot.label == keyword]
        if not keyword:
            return slots
        needle = keyword.lower()
        matched = {(slot.box_id, slot.row, slot.col) for slot in slots}
        all_slots = read.search("")
        return [
            slot
            for slot in all_slots
            if (slot.box_id, slot.row, slot.col) in matched
            or (
                bool(slot.name.strip())
                and needle in category_text(slot.name).lower()
            )
        ]

    # ---------------- 盒子 ----------------
    def boxes(self) -> dict:
        read = self.read
        revs = read.box_revs()
        filled = self._filled_map()
        entries = [
            self._box_brief(box, revs.get(box.uid, ""), filled.get(box.id, 0))
            for box in read.boxes()
        ]
        return {
            "api": API_VERSION,
            "cursor": "o0",
            "has_more": False,
            "boxes": entries,
        }

    def _box_brief(self, box, rev: str, filled: int) -> dict:
        photo = self.read.photo_path(box)
        return {
            "uid": box.uid,
            "name": box.name,
            "rows": box.rows,
            "cols": box.cols,
            "blocks": box.blocks,
            "storage_type": box.storage_type,
            "block_width": box.block_width,
            "cell_w": float(box.cell_w),
            "cell_h": float(box.cell_h),
            "note": box.note,
            "filled": filled,
            "empty": box.cells - filled,
            "cells": box.cells,
            "has_photo": photo is not None,
            "photo_url": f"/api/boxes/{box.uid}/photo" if photo else None,
            "box_rev": rev,
            "thumb_url": f"/api/boxes/{box.uid}/thumb.png",
        }

    def box(self, uid: str) -> dict:
        box = self._box_by_uid(uid)
        if box is None:
            raise ApiError(404, "not_found", "盒子不存在")
        read = self.read
        photo = read.photo_path(box)
        filled = self._filled_map().get(box.id, 0)
        entry = self._box_brief(box, read.box_rev(box.uid), filled)
        entry.update(
            {
                "rect": list(box.rect_values()),
                "quad": quad_json(box),
                "photo_etag": _photo_etag(photo),
            }
        )
        return {"api": API_VERSION, "box": entry}

    # ---------------- 库位图 ----------------
    def grid(self, uid: str, params: dict) -> dict:
        box = self._box_by_uid(uid)
        if box is None:
            raise ApiError(404, "not_found", "盒子不存在")
        cells = self.read.slots(box.id)
        filled_only = bool_param(params, "filled")
        items = []
        for row in range(box.rows):
            for col in range(box.cols):
                slot = cells.get((row, col))
                has = slot is not None and bool(slot.pn)
                if filled_only and not has:
                    continue
                items.append(
                    {
                        "row": row,
                        "col": col,
                        "label": cell_label(row, col, box.cols, box.blocks),
                        "cell_number": row * box.cols + col + 1,
                        "has": has,
                        "pn": slot.pn if has else "",
                        "qty": slot.qty if has else None,
                        "unit": slot.unit if has else "",
                        "note": slot.note if has else "",
                    }
                )
        return {
            "api": API_VERSION,
            "box_uid": box.uid,
            "rows": box.rows,
            "cols": box.cols,
            "blocks": box.blocks,
            "box_rev": self.read.box_rev(box.uid),
            "cells": items,
        }

    # ---------------- 缩略图 ----------------
    def thumb(self, uid: str, params: dict) -> tuple[bytes, dict]:
        box = self._box_by_uid(uid)
        if box is None:
            raise ApiError(404, "not_found", "盒子不存在")
        width = int_param(params, "w", THUMB_W_DEFAULT, THUMB_W_MIN, THUMB_W_MAX)
        marks = _parse_marks(params.get("cells") or "")
        rev = self.read.box_rev(box.uid)
        version = (params.get("v") or "").strip()
        out_w, out_h = _thumb_size(box, width)

        key = (box.id, rev, marks, out_w, out_h)
        with self._thumb_lock:
            data = self._thumbs.get(key)
            if data is not None:
                self._thumbs.move_to_end(key)
        if data is None:
            # 不用 box_thumb.thumb_png：它的 _CACHE 是桌面悬停预览共用的，且不含数据版本。
            image = render_box_thumb(box, marks, max_width=out_w, max_height=out_h)
            buffer = QBuffer()
            buffer.open(QIODevice.WriteOnly)
            image.save(buffer, "PNG")
            data = bytes(buffer.data())
            buffer.close()
            with self._thumb_lock:
                self._thumbs[key] = data
                self._thumbs.move_to_end(key)
                while len(self._thumbs) > THUMB_CACHE_MAX:
                    self._thumbs.popitem(last=False)

        marks_hash = hashlib.sha1(
            ";".join(f"{row},{col}" for row, col in marks).encode("utf-8")
        ).hexdigest()[:8]
        etag = f'"{box.uid}-{rev}-{width}-{marks_hash}"'
        if version and version == rev:
            cache = "private, max-age=31536000, immutable"
        else:
            cache = "no-cache"
        return data, {"ETag": etag, "Cache-Control": cache}

    # ---------------- 照片 ----------------
    def photo(self, uid: str, if_none_match: str) -> tuple[int, bytes, str, dict]:
        box = self._box_by_uid(uid)
        if box is None:
            raise ApiError(404, "not_found", "盒子不存在")
        path = self.read.photo_path(box)
        if path is None:
            raise ApiError(404, "not_found", "这个盒子没有照片")
        try:
            stat = path.stat()
            etag = f'"{stat.st_size:x}-{int(stat.st_mtime):x}"'
        except OSError:
            raise ApiError(404, "not_found", "照片文件不存在") from None
        headers = {"ETag": etag, "Cache-Control": "private, max-age=86400"}
        if (if_none_match or "").strip() == etag:
            return 304, b"", "text/plain; charset=utf-8", headers
        try:
            data = Path(path).read_bytes()
        except OSError:
            raise ApiError(404, "not_found", "照片文件不存在") from None
        return 200, data, _image_type(Path(path)), headers

    # ---------------- 格位详情 ----------------
    def slot(self, uid: str, row_text: str, col_text: str) -> dict:
        box = self._box_by_uid(uid)
        if box is None:
            raise ApiError(404, "not_found", "盒子不存在")
        row = path_int(row_text, "row")
        col = path_int(col_text, "col")
        # 越界是 422 不是 404：客户端要能区分「盒子没了」和「这格不存在」。
        if not (0 <= row < box.rows and 0 <= col < box.cols):
            raise ApiError(422, "validation", "行列越界")

        read = self.read
        state = read.slot_state(box.id, row, col)
        pn = (state or {}).get("pn") or ""
        part = read.part(pn) if pn else None

        same_pn: list[dict] = []
        truncated = False
        if pn:
            uid_by_id = {b.id: b.uid for b in read.boxes()}
            others = [
                other
                for other in read.locations(pn)
                if not (
                    other.box_id == box.id and other.row == row and other.col == col
                )
            ]
            truncated = len(others) > SAME_PN_MAX
            same_pn = [
                {
                    "box_uid": uid_by_id.get(other.box_id, ""),
                    "box_name": other.box,
                    "row": other.row,
                    "col": other.col,
                    "label": other.label,
                    "qty": other.qty,
                }
                for other in others[:SAME_PN_MAX]
            ]

        clock = read.clock_fields(
            "slots", {"box": box.uid, "row": row, "col": col}
        )
        base = {field: clock.get(field) for field in ("pn", "qty", "note", "spec", "voltage")}
        base["*"] = clock.get("*")

        payload = {
            "api": API_VERSION,
            "box_uid": box.uid,
            "row": row,
            "col": col,
            "label": cell_label(row, col, box.cols, box.blocks),
            "cell_number": row * box.cols + col + 1,
            "box_rev": read.box_rev(box.uid),
            "writable": bool(self.app.writes_enabled),
            "cell": cell_state(state),
            "part": part_entry(part) if part else None,
            "same_pn": same_pn,
            "pending": self._pending_rows(),
            "base": {"hlc": base},
        }
        if truncated:
            payload["same_pn_truncated"] = True
        return payload

    # ---------------- 待入库 ----------------
    def _pending_rows(self) -> list[dict]:
        """格位对话框右侧那块：整份下发，客户端本地搜索（契约 §3.9）。"""
        read = self.read
        qtys = read.pending_qtys()
        parts = read.part_map()
        rows = []
        for pn in sorted(read.pending_parts(), key=pending_sort_key):
            base_pn, spec = split_spec(pn)
            part = _pending_part(parts, pn, base_pn)
            rows.append(
                {
                    "pn": pn,
                    "base_pn": base_pn,
                    "spec": spec,
                    "name": part.get("name") or "",
                    "qty": qtys.get(pn),
                    "voltage": part.get("voltage") or "",
                    "lcsc": part.get("lcsc") or "",
                }
            )
        return rows

    def pending(self, params: dict) -> dict:
        limit = int_param(
            params, "limit", PENDING_LIMIT_DEFAULT, 1, PENDING_LIMIT_MAX
        )
        offset = offset_param(params)
        read = self.read
        qtys = read.pending_qtys()
        parts = read.part_map()
        pns = sorted(read.pending_parts(), key=pending_sort_key)
        total = len(pns)
        items = []
        for pn in pns[offset : offset + limit]:
            base_pn, spec = split_spec(pn)
            part = _pending_part(parts, pn, base_pn)
            major, minor = split_category(part.get("name") or "")
            items.append(
                {
                    "pn": pn,
                    "base_pn": base_pn,
                    "spec": spec,
                    "qty": qtys.get(pn),
                    "name": part.get("name") or "",
                    "name_major": major,
                    "name_minor": minor,
                    "voltage": part.get("voltage") or "",
                    "dielectric": part.get("dielectric") or "",
                    "tolerance": part.get("tolerance") or "",
                    "lcsc": part.get("lcsc") or "",
                    "link": part.get("link") or "",
                    "note": part.get("note") or "",
                }
            )
        return {
            "api": API_VERSION,
            "cursor": f"o{offset + len(items)}",
            "has_more": offset + len(items) < total,
            "total": total,
            "items": items,
        }

    # ---------------- 变动记录 ----------------
    def stock_log(self, params: dict) -> dict:
        """GET /api/stock-log（契约 §6.6）：新的在前，游标是偏移量 o<offset>。"""
        limit = int_param(
            params, "limit", STOCK_LOG_LIMIT_DEFAULT, 1, STOCK_LOG_LIMIT_MAX
        )
        offset = offset_param(params)
        read = self.read
        rows = read.stock_log("", min(offset + limit + 1, STOCK_LOG_PAGE_MAX))
        page = rows[offset : offset + limit]
        uids = {box.id: box.uid for box in read.boxes()}
        return {
            "api": API_VERSION,
            "cursor": f"o{offset + len(page)}",
            "has_more": len(rows) > offset + limit,
            "items": [_log_entry(row, uids) for row in page],
        }

    # ---------------- BOM ----------------
    def bom_rows(self, params: dict) -> dict:
        limit = int_param(params, "limit", BOM_LIMIT_DEFAULT, 1, BOM_LIMIT_MAX)
        offset = offset_param(params)
        parent = (params.get("parent") or "").strip()
        read = self.read
        parents = read.bom_parents()
        if parent:
            parents = [name for name in parents if name == parent]
        children = read.bom_children()
        rows = [
            {"parent": name, "child": child, "qty": qty}
            for name in parents
            for child, qty in children.get(name, [])
        ]
        total = len(rows)
        page = rows[offset : offset + limit]
        return {
            "api": API_VERSION,
            "cursor": f"o{offset + len(page)}",
            "has_more": offset + len(page) < total,
            "parents": parents,
            "count": {"rows": total, "parents": len(parents)},
            "rows": page,
        }


# ---------------- 小工具 ----------------
def _log_entry(row: dict, uids: dict[int, str]) -> dict:
    """一条库存变动记录；can_undo 与 store.undo_stock_batches 的可回滚条件一致。"""
    return {
        "id": int(row["id"]),
        "ts": row["ts"],
        "action": row["action"],
        "batch": row["batch"],
        "box_uid": uids.get(int(row["box_id"]), ""),
        "box": row["box"],
        "row": int(row["row"]),
        "col": int(row["col"]),
        "label": row["label"],
        "pn": row["pn"],
        "name": row["name"],
        "old_qty": row["old_qty"],
        "new_qty": row["new_qty"],
        "old_pn": row["old_pn"],
        "undone": bool(row["undone"]),
        "device": row["device"],
        "op_id": row["op_id"],
        "can_undo": bool(row["batch"])
        and not row["undone"]
        and bool(row["before_json"] or row["after_json"]),
    }


def _pending_part(parts: dict, pn: str, base_pn: str) -> dict:
    """待入库的料号可能带封装后缀：先按拆出来的 base_pn 找档案（与桌面一致），
    再退回完整 pn（档案可能就是以带后缀的料号建的）。"""
    return parts.get(base_pn) or parts.get(pn) or {}


def _parse_marks(text: str) -> tuple[tuple[int, int], ...]:
    """cells=r,c;r,c：排序去重；格式不对是 422（不是 400，方便客户端区分）。"""
    marks: set[tuple[int, int]] = set()
    for item in (text or "").split(";"):
        item = item.strip()
        if not item:
            continue
        parts = item.split(",")
        if len(parts) != 2:
            raise ApiError(422, "validation", "cells 参数格式应为 r,c;r,c")
        try:
            marks.add((int(parts[0]), int(parts[1])))
        except ValueError:
            raise ApiError(422, "validation", "cells 参数格式应为 r,c;r,c") from None
    return tuple(sorted(marks))


def _thumb_size(box, width: int) -> tuple[int, int]:
    """按格子实际宽高比算输出尺寸（宽度主导；极端细长的盒子按高度封顶）。"""
    unit_w = box.cols * box.cell_w
    unit_h = box.rows * box.cell_h
    if unit_w <= 0 or unit_h <= 0:
        unit_w, unit_h = float(box.cols), float(box.rows)
    scale = min(
        (width - 2 * THUMB_PAD) / unit_w,
        (THUMB_MAX_HEIGHT - 2 * THUMB_PAD) / unit_h,
    )
    return (
        int(round(unit_w * scale)) + 2 * THUMB_PAD,
        int(round(unit_h * scale)) + 2 * THUMB_PAD,
    )


def _photo_etag(path) -> str | None:
    if path is None:
        return None
    try:
        stat = Path(path).stat()
    except OSError:
        return None
    return f'"{stat.st_size:x}-{int(stat.st_mtime):x}"'


def _image_type(path: Path) -> str:
    return {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
    }.get(path.suffix.lower(), "application/octet-stream")
