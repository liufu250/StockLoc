"""写请求的幂等日志（契约 §6.7）：intent_id → 首次响应体。

- 存 <数据目录>/mobile/intents.jsonl，一行一条、只追加；重启后仍然有效。
- 不进 stock.db（不改 store.py 的写入语义），也不参与 ops 同步：它只是
  「这个 intent_id 已经执行过、首次结果长这样」的本地回放表。
- 只保留 7 天、最多 MAX_RECORDS 条；启动时压实一次（重写文件用临时文件替换，
  半截文件不会留下）。
"""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger("stockloc.mobile")

INTENT_TTL = timedelta(days=7)
MAX_RECORDS = 5000
INTENT_DIR = "mobile"
INTENT_FILE = "intents.jsonl"


def _now() -> datetime:
    return datetime.now(timezone.utc)


class IntentLog:
    """线程安全的内存字典 + 磁盘追加日志。"""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._items: dict[str, dict] = {}
        self._load()

    # ---------------- 对外 ----------------
    def get(self, intent_id: str) -> dict | None:
        """命中返回 {"endpoint", "body", "ts"}；没命中返回 None。"""
        with self._lock:
            hit = self._items.get(intent_id)
            return None if hit is None else dict(hit)

    def put(self, intent_id: str, endpoint: str, body: dict) -> None:
        if not intent_id:
            return
        record = {"intent_id": intent_id, "endpoint": endpoint,
                  "ts": _now().isoformat(), "body": body}
        with self._lock:
            self._items[intent_id] = record
            self._prune()
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            except OSError as exc:
                # 落盘失败只影响「重启后的幂等」，不能把已经成功的写入报成失败。
                log.warning("幂等日志写入失败：%s", exc)

    def close(self) -> None:
        """压实一次：去掉过期与重复行。服务停止/退出时调用。"""
        with self._lock:
            self._prune()
            self._rewrite()

    # ---------------- 内部 ----------------
    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            log.warning("幂等日志读取失败：%s", exc)
            return
        dropped = False
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                dropped = True
                continue
            intent_id = record.get("intent_id")
            if not isinstance(intent_id, str) or not intent_id:
                dropped = True
                continue
            body = record.get("body")
            if not isinstance(body, dict):
                dropped = True
                continue
            self._items[intent_id] = record
        with self._lock:
            self._prune()
            if dropped:
                self._rewrite()

    def _prune(self) -> None:
        """丢掉过期的；再按时间保留最近的 MAX_RECORDS 条。"""
        cutoff = _now() - INTENT_TTL
        alive = {}
        for intent_id, record in self._items.items():
            if _ts(record.get("ts")) >= cutoff:
                alive[intent_id] = record
        if len(alive) > MAX_RECORDS:
            ordered = sorted(alive.values(), key=lambda r: _ts(r.get("ts")))
            alive = {r["intent_id"]: r for r in ordered[-MAX_RECORDS:]}
        self._items = alive

    def _rewrite(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.path.with_name(self.path.name + ".tmp")
            with temp.open("w", encoding="utf-8") as handle:
                for record in sorted(self._items.values(), key=lambda r: _ts(r.get("ts"))):
                    handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            os.replace(temp, self.path)
        except OSError as exc:
            log.warning("幂等日志压实失败：%s", exc)


def _ts(text) -> datetime:
    """记录时间；解析不了当成很久以前（会被清理掉）。"""
    try:
        value = datetime.fromisoformat(str(text))
    except (TypeError, ValueError):
        return datetime.min.replace(tzinfo=timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value
