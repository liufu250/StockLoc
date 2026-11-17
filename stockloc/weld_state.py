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
    """焊接进度：一块板一条记录。

    **有 ``store`` 时数据库是真相**（``weld_marks`` 表）：这样焊接进度跟库存一样
    进 ops、能同步到手机与另一台电脑，手机焊完一半的板子在电脑上接着焊。
    ``weld_state.json`` 只有两种情况还在用：老版本留下的文件（第一次打开时导入
    数据库，见 ``legacy_imported``），以及没给 ``store`` 的纯逻辑测试。

    记录里只有 ``saved_at`` / ``title`` / ``picked`` / ``solder`` / ``welded`` /
    ``active_slot``；``_clean_record`` 会把坏条目丢掉，不抛异常。
    """

    def __init__(self, path, store=None):
        self.path = Path(path)
        self.corrupt = False
        self.store = store
        self.boards: dict[str, dict] = {}
        self._load()

    # ---------------- 读 ----------------
    def _load(self) -> None:
        if self.store is not None:
            self._import_legacy()
            self.boards = self.store.weld_records()
            return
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

    def _import_legacy(self) -> None:
        """老版本的 weld_state.json 搬进 ``weld_marks``（一块板搬一次）。

        文件每次都读一遍（很小），有两个理由：① 坏了要能提示「读不出来」——
        这是老版本的可见行为，不能因为换成数据库就丢掉；② 是否已经搬过是
        **按板子记的**（``meta.weld_state_imported`` 存已搬过的板子标识列表），
        所以「先建了页面、后写了老文件」也能补上，而已搬过 / 数据库里已有的
        板子永远不会被旧文件盖回去。
        """
        store = self.store
        try:
            imported_raw = store._meta_get("weld_state_imported")
        except Exception:  # noqa: BLE001 - 不是完整的 Store 就当没有文件
            return
        imported: set[str] = set()
        if imported_raw:
            try:
                data = json.loads(imported_raw)
                if isinstance(data, list):
                    imported = {str(item) for item in data if item}
            except ValueError:
                imported = set()
        legacy: dict[str, dict] = {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raw = None
        except (OSError, ValueError):
            # 老文件坏了：标 corrupt，焊接页会提示「读不出来」，但不拦使用
            self.corrupt = True
            raw = None
        if isinstance(raw, dict) and isinstance(raw.get("boards"), dict):
            for key, record in raw["boards"].items():
                if not isinstance(key, str) or not key:
                    continue
                clean = _clean_record(record)
                if not _is_empty(clean):
                    legacy[key] = clean
        # 数据库里已经有同一块板的进度就不动它（那是用户改过或别的设备同步来的）
        existing = store.weld_records()
        changed = False
        for key, record in legacy.items():
            if key in existing or key in imported:
                continue
            store.set_weld_record(key, record)
            imported.add(key)
            changed = True
        if changed:
            store._meta_set(
                "weld_state_imported",
                json.dumps(sorted(imported), ensure_ascii=False),
            )
            store.conn.commit()

    # ---------------- 写 ----------------
    def record(self, key: str) -> dict:
        """一块板子的记录；没有就返回空 dict（调用方只读）。"""
        if self.store is not None:
            return self.store.weld_record(key) or {}
        return self.boards.get(key) or {}

    def set_board(self, key: str, record: dict) -> bool:
        """写一块板子；记录空了就把这块板删掉。返回是否写成功。"""
        clean = _clean_record(record)
        if self.store is not None:
            if _is_empty(clean):
                self.boards.pop(key, None)
                try:
                    self.store.set_weld_record(key, None)
                except Exception:  # noqa: BLE001 - 写库失败不拦焊接页
                    return False
                return True
            try:
                self.store.set_weld_record(key, clean)
            except Exception:  # noqa: BLE001
                return False
            self.boards[key] = clean
            return True
        if _is_empty(clean):
            self.boards.pop(key, None)
        else:
            self.boards[key] = clean
        return self.save()

    def drop(self, key: str) -> bool:
        self.boards.pop(key, None)
        if self.store is not None:
            try:
                self.store.set_weld_record(key, None)
            except Exception:  # noqa: BLE001
                return False
            return True
        return self.save()

    def refresh(self) -> None:
        """重新从数据库读一遍（同步拉回了别的设备的进度时调用）。"""
        if self.store is not None:
            self.boards = self.store.weld_records()

    def save(self) -> bool:
        if self.store is not None:
            return True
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
