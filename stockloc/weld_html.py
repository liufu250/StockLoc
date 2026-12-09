"""焊接档案的立创 HTML 来源：板子标识 → 本机 HTML 路径（顺便记板子 uid）。

板子库里只存 BOM 行和一张板图，3D 是立创离线 HTML 自己画的。从「板子库…」
挑一份板子时要让右边 3D 跟着换成这块板，就得知道这份档案当初是从哪个
HTML 读出来的 —— 重新打开那个 HTML，立创的 3D 引擎自然画出对应的板子。

路径只是这台电脑上的文件位置，别的设备上不存在，所以单独存
``weld_html.json``（和 ``weld_machine.json`` 一样不进 ops）。这里同时记下
档案的 ``uid``（跨设备标识），同步时按 uid 把 HTML 传到
``stockloc/<库>/board-html/<uid>.html``；换电脑后补下来就能恢复真 3D，
而板图那一份本来就跟着板图通道走。丢了这个文件只会退回板图。
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

HTML_FILE = "weld_html.json"
VERSION = 2
MAX_PATH = 1000
PREFIX_MIN = 8
# 同步线程也会往这份文件里写（补下来的 Html），读改写要串起来，不然会互相
# 把对方刚写的那笔抹掉。RLock：``set`` 里面还会调 ``save``/``reload``。
_LOCK = threading.RLock()


def html_path(store_path) -> Path:
    """来源记录和库存数据库放同一个目录。

    主库（``stock.db``）用 ``weld_html.json``；同目录下的其它库（demo.db、
    测试库）按库名区分，否则两个库会共用一份来源记录、互相认错板子。
    """
    path = Path(store_path)
    if path.stem == "stock":
        return path.with_name(HTML_FILE)
    return path.with_name(f"weld_html-{path.stem}.json")


class HtmlSourceStore:
    """按板子标识记「这份档案是从哪个 HTML 读出来的」，顺带记档案 uid。

    只记路径，不改文件本身；同一个标识换了一个 HTML（重新导出的新文件）
    时后写的那次生效。v1 的文件值是纯路径字符串，读的时候照样认。

    另有一份 ``files``（uid → 路径）：从云端补下来的 Html 还不知道页面上的
    板子标识（要读一遍页面才对得上），先按 uid 记着，等真读到了再并进
    ``boards``。
    """

    def __init__(self, path) -> None:
        self.path = Path(path)
        self.boards: dict[str, dict] = {}
        self.files: dict[str, str] = {}
        self._deleted_uids: set[str] = set()
        self._restored_uids: set[str] = set()
        self._load_into()

    # ---------------- 读 ----------------
    def _load_into(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        raw = data.get("boards")
        if isinstance(raw, dict):
            for key, value in raw.items():
                if not isinstance(key, str) or not key:
                    continue
                if isinstance(value, str):
                    # v1：只存了路径
                    text = value.strip()[:MAX_PATH]
                    if text:
                        self.boards[key] = {"path": text, "uid": ""}
                    continue
                if not isinstance(value, dict):
                    continue
                text = str(value.get("path") or "").strip()[:MAX_PATH]
                if not text:
                    continue
                uid = str(value.get("uid") or "")[:64]
                self.boards[key] = {"path": text, "uid": uid}
        files = data.get("files")
        if isinstance(files, dict):
            for uid, value in files.items():
                if not isinstance(uid, str) or not uid:
                    continue
                text = str(value or "").strip()[:MAX_PATH]
                if text:
                    self.files[uid] = text
        for name, target in (
            ("deleted_uids", self._deleted_uids),
            ("restored_uids", self._restored_uids),
        ):
            values = data.get(name)
            if isinstance(values, list):
                target.update(
                    uid.strip()[:64] for uid in values if isinstance(uid, str) and uid.strip()
                )

    def reload(self) -> None:
        """别的线程可能刚写过（同步线程补下来的 Html）：读之前刷一遍。

        改之前也要刷：``save()`` 写的是内存里的整份，拿旧副本去改会把别处
        刚写进去的记录抹掉。
        """
        with _LOCK:
            self.boards = {}
            self.files = {}
            self._deleted_uids = set()
            self._restored_uids = set()
            self._load_into()

    def get(self, board_key: str) -> str:
        """记下来的 HTML 路径；没记过返回空串（不检查文件是否还在）。"""
        record = self.boards.get(str(board_key or ""))
        return str(record.get("path") or "") if record else ""

    def uid(self, board_key: str) -> str:
        record = self.boards.get(str(board_key or ""))
        return str(record.get("uid") or "") if record else ""

    def records(self) -> dict[str, dict]:
        """全部记录（标识 → {path, uid}），同步通道按这个上传。"""
        return {key: dict(value) for key, value in self.boards.items()}

    def files_by_uid(self) -> dict[str, str]:
        """云端补下来、还没读到页面标识的那些（uid → 路径）。"""
        return dict(self.files)

    def deleted_uids(self) -> set[str]:
        """已由用户删除的 Html 档案 uid，供同步端阻止云端旧文件复活。"""
        return set(self._deleted_uids)

    def restored_uids(self) -> set[str]:
        """本机删除后又登记、尚待同步确认的 uid 快照。"""
        return set(self._restored_uids)

    # ---------------- 写 ----------------
    def clear_restored(self, uid: str) -> bool:
        """恢复同步成功后只清标记，保留 Html 映射。"""
        text = str(uid or "").strip()
        with _LOCK:
            self.reload()
            if text not in self._restored_uids:
                return False
            self._restored_uids.remove(text)
            return self.save()

    def _restore_if_deleted(self, uid: str) -> bool:
        if uid not in self._deleted_uids:
            return False
        self._deleted_uids.remove(uid)
        self._restored_uids.add(uid)
        return True

    def set(self, board_key: str, path, uid: str = "", *, automatic: bool = False) -> str:
        """记一笔；同一个路径 + 同一个 uid 不重复落盘。返回最终记下的路径。"""
        key = str(board_key or "")
        text = str(path or "").strip()[:MAX_PATH]
        if not key or not text:
            return ""
        with _LOCK:
            self.reload()
            old = self.boards.get(key) or {}
            new_uid = str(uid or "")[:64] or str(old.get("uid") or "")
            if automatic and (new_uid in self._deleted_uids or old.get("uid") not in (None, "", uid)):
                return ""
            dirty = self._restore_if_deleted(new_uid)
            if new_uid and self.files.pop(new_uid, None) is not None:
                # 已经并进 boards 了：那份「还不知道标识」的记录可以删掉
                dirty = True
            if old.get("path") == text and old.get("uid") == new_uid:
                if dirty:
                    self.save()
                return text
            self.boards[key] = {"path": text, "uid": new_uid}
            self.save()
            return text

    def set_uid(self, board_key: str, uid: str) -> bool:
        """补上档案 uid（v1 记录、或者先读页面后建档案时用）。"""
        key = str(board_key or "")
        text = str(uid or "")[:64]
        with _LOCK:
            self.reload()
            record = self.boards.get(key)
            if not record or not text:
                return False
            cleared_tombstone = text in self._deleted_uids
            self._deleted_uids.discard(text)
            if record.get("uid") == text:
                if cleared_tombstone:
                    self.save()
                return cleared_tombstone
            record["uid"] = text
            self.save()
            return True

    def set_file(self, uid: str, path) -> str:
        """云端补下来的 Html：先按 uid 记着（还不知道页面标识）。"""
        text_uid = str(uid or "").strip()
        target = str(path or "").strip()[:MAX_PATH]
        if not text_uid or not target:
            return ""
        with _LOCK:
            self.reload()
            cleared_tombstone = self._restore_if_deleted(text_uid)
            for key, record in self.boards.items():
                if record.get("uid") == text_uid:
                    # 已经有认得标识的记录了：只把路径更新过去
                    record["path"] = target
                    self.save()
                    return target
            if self.files.get(text_uid) == target:
                if cleared_tombstone:
                    self.save()
                return target
            self.files[text_uid] = target
            self.save()
            return target

    def drop(self, board_key: str) -> bool:
        key = str(board_key or "")
        with _LOCK:
            self.reload()
            if key not in self.boards:
                return False
            self.boards.pop(key, None)
            self.save()
            return True

    def drop_uid(
        self, uid: str, prefix: str = "", deleted: bool = True
    ) -> bool:
        """按 uid 和来源前缀删记录；deleted 控制是否保留同步删除墓碑。"""
        text = str(uid or "").strip()
        board_prefix = str(prefix or "").strip().lower()
        if not text and not board_prefix:
            return False
        with _LOCK:
            self.reload()
            changed = False
            if text in self._restored_uids:
                self._restored_uids.remove(text)
                changed = True
            if text and deleted and text not in self._deleted_uids:
                self._deleted_uids.add(text)
                changed = True
            elif text and not deleted and text in self._deleted_uids:
                self._deleted_uids.discard(text)
                changed = True
            for key in [
                key for key, record in self.boards.items()
                if (text and record.get("uid") == text)
                or (not record.get("uid") and len(board_prefix) >= PREFIX_MIN
                    and key.lower().startswith(board_prefix))
            ]:
                self.boards.pop(key, None)
                changed = True
            if text and self.files.pop(text, None) is not None:
                changed = True
            # Tombstones must persist even if the local mapping was already absent.
            if changed:
                self.save()
            return changed

    # ---------------- 查 ----------------
    def existing(self, board_key: str) -> Path | None:
        """记下来的 HTML 还在这台电脑上就返回它，否则返回 ``None``。"""
        return self._file(self.get(board_key))

    def find(self, prefix: str, uid: str = "") -> tuple[str, Path] | None:
        """按板子标识前缀找（老档案只有 ``焊接辅助 · c7acca52ad`` 这 10 位）。

        返回 ``(完整标识, 文件)``。前缀太短不猜，免得认错板。
        """
        text = str(prefix or "").strip().lower()
        if len(text) < PREFIX_MIN or uid in self._deleted_uids:
            return None
        for key in sorted(self.boards):
            if not key.lower().startswith(text) or self.uid(key) not in ("", uid):
                continue
            file = self._file(self.get(key))
            if file is not None:
                return key, file
        return None

    def find_by_uid(self, uid: str) -> tuple[str, Path] | None:
        """按档案 uid 找（挑板子时手上有 uid，比前缀可靠）。

        从云端补下来的那份还不知道页面标识：返回空标识 + 文件。
        """
        text = str(uid or "").strip()
        if not text or text in self._deleted_uids:
            return None
        for key in sorted(self.boards):
            record = self.boards[key]
            if record.get("uid") != text:
                continue
            file = self._file(self.get(key))
            if file is not None:
                return key, file
        file = self._file(self.files.get(text))
        if file is not None:
            return "", file
        return None

    def by_uid(self) -> dict[str, str]:
        """uid → 路径（只含文件还在的），同步通道按 uid 上传。"""
        out: dict[str, str] = {}
        for key in sorted(self.boards):
            record = self.boards[key]
            uid = str(record.get("uid") or "")
            if not uid or uid in out:
                continue
            file = self._file(record.get("path"))
            if file is not None:
                out[uid] = str(file)
        for uid, path in sorted(self.files.items()):
            if uid in out:
                continue
            file = self._file(path)
            if file is not None:
                out[uid] = str(file)
        return out

    def entries(self) -> list[tuple[str, str, Path]]:
        """(板子标识, 档案 uid, 文件)：同步上传用，只含文件还在的。

        老记录（v1）没有 uid，标识却记得：调用方可以按标识前缀去档案里找回
        uid，这样不用等用户再打开一次 Html 才传得上去。
        """
        out: list[tuple[str, str, Path]] = []
        for key in sorted(self.boards):
            record = self.boards[key]
            file = self._file(record.get("path"))
            if file is not None:
                out.append((key, str(record.get("uid") or ""), file))
        for uid, path in sorted(self.files.items()):
            file = self._file(path)
            if file is not None:
                out.append(("", uid, file))
        return out

    @staticmethod
    def _file(path) -> Path | None:
        text = str(path or "").strip()
        if not text:
            return None
        file = Path(text)
        return file if file.is_file() else None

    def save(self) -> bool:
        data = {
            "version": VERSION,
            "boards": self.boards,
            "files": self.files,
            "deleted_uids": sorted(self._deleted_uids),
            "restored_uids": sorted(self._restored_uids),
        }
        tmp = self.path.with_name(self.path.name + ".tmp")
        with _LOCK:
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
