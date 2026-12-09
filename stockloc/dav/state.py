"""本地同步状态：已读游标、已发布段号、最近一次结果与日志尾部。

落盘位置：``data/sync_state.json``（主库）。同一目录下的其它库（demo.db、测试库）
用 ``sync_state-<库名>.json``，否则两个库会共用一份游标。

写盘一律 tmp + ``os.replace``，与 ``data/device.json`` 的做法一致：
崩在写一半时不会留下半个 JSON。

这里不存密码、不存远端数据，只存「我读到哪、我发布了哪些段、上次发生了什么」。
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

STATE_VERSION = 1
LOG_LIMIT = 200
HTML_MARKED = ".delete-pending"  # 标记已发布，本机还需清除远端正文
HTML_DELETED = ".deleted"  # 已确认删除，不再向远端发布


def state_path(db_path: str | Path) -> Path:
    """主库用 ``sync_state.json``；其它库按库名区分（与 device.json 同一规则）。"""
    path = Path(db_path)
    if path.stem == "stock":
        return path.with_name("sync_state.json")
    return path.with_name(f"sync_state-{path.stem}.json")


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class SyncState:
    def __init__(self, path: str | Path, *, library: str = "default", base_url: str = ""):
        self.path = Path(path)
        self.library = library or "default"
        self.base_url = (base_url or "").rstrip("/")
        self.cursors: dict[str, int] = {}
        self.published: list[dict] = []
        # 已经确认在远端存在（上传成功或远端 412）的板图 sha1；换库/换服务器时清空
        self.board_images: set[str] = set()
        # uid → 内容 sha1 或删除同步状态；两种标记都不是 sha1，旧状态无需迁移。
        self.board_html: dict[str, str] = {}
        self.need_upgrade = False
        self.last_run = ""
        self.last_result: dict = {}
        self._log: list[str] = []
        self.load()

    # ---------------- 读写 ----------------
    def load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(raw, dict):
            return
        # 文件里的库/地址是判断"用户换了同步目标"的依据，必须读回来。
        self.library = str(raw.get("library") or self.library or "default")
        self.base_url = str(raw.get("base_url") or self.base_url or "").rstrip("/")
        cursors = raw.get("cursors")
        if isinstance(cursors, dict):
            self.cursors = {}
            for device, seq in cursors.items():
                try:
                    value = int(seq)
                except (TypeError, ValueError):
                    continue
                if value > 0:
                    self.cursors[str(device)] = value
        published = raw.get("published")
        if isinstance(published, list):
            self.published = [item for item in published if isinstance(item, dict)]
        images = raw.get("board_images")
        if isinstance(images, list):
            self.board_images = {str(sha) for sha in images if sha}
        html = raw.get("board_html")
        if isinstance(html, dict):
            self.board_html = {
                str(uid): str(sha)
                for uid, sha in html.items()
                if uid and isinstance(sha, str) and sha
            }
        self.need_upgrade = bool(raw.get("need_upgrade"))
        self.last_run = str(raw.get("last_run") or "")
        result = raw.get("last_result")
        self.last_result = result if isinstance(result, dict) else {}
        log = raw.get("log")
        if isinstance(log, list):
            self._log = [str(line) for line in log][-LOG_LIMIT:]

    def to_dict(self) -> dict:
        return {
            "v": STATE_VERSION,
            "library": self.library,
            "base_url": self.base_url,
            "cursors": {key: int(value) for key, value in sorted(self.cursors.items())},
            "published": self.published,
            "board_images": sorted(self.board_images),
            "board_html": dict(sorted(self.board_html.items())),
            "need_upgrade": bool(self.need_upgrade),
            "last_run": self.last_run,
            "last_result": self.last_result,
            "log": self._log[-LOG_LIMIT:],
        }

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(self.to_dict(), ensure_ascii=False, indent=1, sort_keys=True) + "\n"
        tmp = self.path.with_name(self.path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, self.path)

    # ---------------- 远端绑定 ----------------
    def bind(self, library: str, base_url: str) -> bool:
        """换库/换服务器时清掉远端派生状态，返回是否发生变化。

        不重置 ``ops.published``：那是 ``transport`` 的事（它知道自己的 device）。
        """
        library = library or "default"
        base_url = (base_url or "").rstrip("/")
        if library == self.library and base_url == self.base_url:
            return False
        self.library = library
        self.base_url = base_url
        self.cursors = {}
        self.published = []
        self.board_images = set()
        self.board_html = {}
        self.need_upgrade = False
        self.last_result = {}
        return True

    # ---------------- 游标 / 段 ----------------
    def cursor(self, device: str) -> int:
        return int(self.cursors.get(device, 0))

    def set_cursor(self, device: str, seq: int) -> None:
        seq = int(seq)
        if seq > self.cursor(device):
            self.cursors[device] = seq

    def mark_published(self, name: str, first: int, last: int, ops: int) -> None:
        for item in self.published:
            if item.get("name") == name:
                item.update({"first": int(first), "last": int(last), "ops": int(ops)})
                return
        self.published.append(
            {
                "name": name,
                "first": int(first),
                "last": int(last),
                "ops": int(ops),
                "archived": False,
            }
        )
        self.published.sort(key=lambda item: int(item.get("first") or 0))

    # ---------------- 日志 ----------------
    def log(self, message: str) -> None:
        self._log.append(f"{_now()} {message}".strip())
        if len(self._log) > LOG_LIMIT:
            self._log = self._log[-LOG_LIMIT:]

    def tail(self, count: int = 50) -> list[str]:
        return self._log[-max(1, int(count)) :]
