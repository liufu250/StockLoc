"""焊接进度的状态文件：按板子分组记下勾选，重启后恢复。

板子用 BOM 行内容（位号/参数/型号/封装）的 hash 标识，重新导出的 HTML
哪怕文件名带新日期也认得出是同一块板。文件很小，每次勾选变化整份重写，
写临时文件再 rename，半路退出不会留下半截 JSON。
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

STATE_FILE = "weld_state.json"
VERSION = 1


def state_path(store_path) -> Path:
    """状态文件和库存数据库放在同一个目录。"""
    return Path(store_path).parent / STATE_FILE


def board_key(tokens) -> str:
    """板子标识：整张 BOM 的行 token 排序后取 sha256 前 16 位。"""
    joined = "\n".join(sorted(str(token) for token in tokens))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]


def _number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _position(value) -> list[int] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return None
    out = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, int) or item < 0:
            return None
        out.append(item)
    return out


def _clean_record(record) -> dict:
    """只留下结构正确的字段；坏掉的条目直接丢掉，不抛异常。"""
    if not isinstance(record, dict):
        return {}
    clean: dict = {}
    for name in ("saved_at", "title"):
        text = record.get(name)
        if isinstance(text, str) and text:
            clean[name] = text

    picked: dict[str, list[int]] = {}
    raw_picked = record.get("picked")
    if isinstance(raw_picked, dict):
        for token, slot in raw_picked.items():
            pos = _position(slot)
            if isinstance(token, str) and token and pos:
                picked[token] = pos
    if picked:
        clean["picked"] = picked

    active: dict[str, list[int]] = {}
    raw_active = record.get("active_slot")
    if isinstance(raw_active, dict):
        for token, slot in raw_active.items():
            pos = _position(slot)
            if isinstance(token, str) and token and pos:
                active[token] = pos
    if active:
        clean["active_slot"] = active

    solder: list[dict] = []
    seen: set[str] = set()
    raw_solder = record.get("solder")
    if isinstance(raw_solder, list):
        for item in raw_solder:
            if not isinstance(item, dict):
                continue
            token = item.get("token")
            pos = _position([item.get("box"), item.get("row"), item.get("col")])
            used = _number(item.get("used"))
            before = item.get("before")
            if before is not None:
                before = _number(before)
                if before is None:
                    continue
            if not (isinstance(token, str) and token and pos and used is not None):
                continue
            if token in seen:  # 一行只认一个库位
                continue
            seen.add(token)
            solder.append(
                {
                    "token": token,
                    "box": pos[0],
                    "row": pos[1],
                    "col": pos[2],
                    "before": before,
                    "used": used,
                }
            )
    if solder:
        clean["solder"] = solder

    welded: list[str] = []
    raw_welded = record.get("welded")
    if isinstance(raw_welded, list):
        welded = [token for token in raw_welded if isinstance(token, str) and token]
    if welded:
        clean["welded"] = welded
    return clean


def _is_empty(record: dict) -> bool:
    return not (
        record.get("picked")
        or record.get("solder")
        or record.get("welded")
        or record.get("active_slot")
    )


class WeldState:
    """weld_state.json：{version, boards: {板子标识: {picked, solder, welded}}}。"""

    def __init__(self, path):
        self.path = Path(path)
        self.corrupt = False
        self.boards: dict[str, dict] = {}
        self._load()

    def _load(self) -> None:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except OSError:
            self.corrupt = True
            return
        if not raw.strip():
            return
        try:
            data = json.loads(raw)
        except ValueError:
            self.corrupt = True
            return
        boards = data.get("boards") if isinstance(data, dict) else None
        if not isinstance(boards, dict):
            self.corrupt = True
            return
        for key, record in boards.items():
            if not isinstance(key, str) or not key:
                continue
            clean = _clean_record(record)
            if not _is_empty(clean):
                self.boards[key] = clean

    def record(self, key: str) -> dict:
        """一块板子的记录；没有就返回空 dict（调用方只读）。"""
        return self.boards.get(key) or {}

    def set_board(self, key: str, record: dict) -> bool:
        """写一块板子；记录空了就把这块板删掉。返回是否写成功。"""
        clean = _clean_record(record)
        if _is_empty(clean):
            self.boards.pop(key, None)
        else:
            self.boards[key] = clean
        return self.save()

    def drop(self, key: str) -> bool:
        if self.boards.pop(key, None) is None:
            return True
        return self.save()

    def save(self) -> bool:
        data = {"version": VERSION, "boards": self.boards}
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(
                json.dumps(data, ensure_ascii=False, indent=1) + "\n",
                encoding="utf-8",
            )
            os.replace(tmp, self.path)
        except OSError:
            return False
        return True
