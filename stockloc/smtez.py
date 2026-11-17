"""只读读取 smtez（青蛙贴片机）保存的板子、飞达和贴装状态。

smtez 的工程数据在安装目录（默认 ``C:\\smtez``）：

- ``.data.json``：当前板子、飞达、封装、吸嘴等；
- ``pcbs/*.json``：以前保存 / 校准过的板子；
- ``.cfg.json``：机器行程、相机校准（这里不碰）。

StockLoc 不控制贴片机，也不改 smtez 的文件；只把「这块板哪些位号已经
排给机器、飞达上装了什么料」读出来，供焊接页的「机贴」模式对照。
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from .machine import MachineData, Placement, base_designator, read_text


class SmtezError(ValueError):
    """找不到 smtez，或者它的数据文件读不出来。"""


_DEFAULT_DIRS = (
    r"C:\smtez",
    r"D:\smtez",
    r"E:\smtez",
    r"F:\smtez",
    r"C:\Program Files\smtez",
    r"C:\Program Files (x86)\smtez",
)

_FEEDER_KINDS = {
    "stripfeeder": "编带",
    "loosepartsfeeder": "散料",
    "trayfeeder": "托盘",
    "electricfeeder": "电动",
    "vibrationfeeder": "振动",
}


def find_install() -> Path | None:
    """找 smtez 安装目录；找不到返回 None。只认带 ``.data.json`` 的目录。"""
    candidates: list[Path] = []
    for name in ("SMTEZ_DIR", "SMTEZ_HOME", "SMTEZ_PATH"):
        raw = os.environ.get(name, "").strip().strip('"')
        if raw:
            path = Path(raw).expanduser()
            candidates.append(path.parent if path.is_file() else path)
    candidates.extend(Path(item) for item in _DEFAULT_DIRS)
    home = Path.home()
    candidates.extend(
        (
            home / "smtez",
            home / "Desktop" / "smtez",
            Path(os.environ.get("LOCALAPPDATA", "")) / "smtez",
            Path(os.environ.get("APPDATA", "")) / "smtez",
        )
    )
    seen: set[str] = set()
    for path in candidates:
        try:
            key = str(path.resolve()).lower()
        except OSError:
            key = str(path).lower()
        if not key or key in seen:
            continue
        seen.add(key)
        if (path / ".data.json").is_file():
            return path
    return None


def _text(value) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _number(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _side(value, fallback: str = "") -> str:
    text = _text(value).lower()
    if text in {"top", "t", "1", "f", "front", "顶层", "正面"}:
        return "top"
    if text in {"bottom", "b", "2", "back", "底层", "背面", "反面"}:
        return "bottom"
    return fallback


def _side_label(side: str) -> str:
    return {"top": "顶层", "bottom": "底层"}.get(side, "双面" if not side else side)


def _uuid(value) -> str:
    text = _text(value)
    return text


# smtez 的元件列表里除了常规 C1/R1，还会出现 RES、BOOT、SCREW1 这种
# 非标准位号（按键、螺丝、测试点）。坐标 CSV 里这些不是位号列，但在
# smtez 的元件表里它们确实是要贴 / 要装的，不能按 SOT23 那种封装名丢掉。
_SMTEZ_REF_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_+\-.]{0,39}$")
_SMTEZ_NOT_REF_RE = re.compile(
    r"^(?:"
    r"[RC]\d{3,5}(?:[_-].*)?|"
    r"SOT|SOIC|QFN|BGA|SOD|SMA|SMB|SMC|LL-|IND-|SW-|USB|HDR|DIP|"
    r"TSSOP|MSOP|LQFP|WIRELM|M3|COMMENT|DESIGNATOR\d*"
    r")",
    re.IGNORECASE,
)


def _smtez_ref(raw: str) -> str:
    """smtez 板子里的位号：常规的走 base_designator，特殊的保留原样。"""
    text = _text(raw).upper()
    base = base_designator(text)
    if base:
        return base
    if not _SMTEZ_REF_RE.match(text) or _SMTEZ_NOT_REF_RE.match(text):
        return ""
    # 纯数值 / 网络名（0V、+5V、A3.3V）不当位号，避免把电源网当元件。
    if re.fullmatch(r"[+\-]?\d+(?:\.\d+)?[A-Z]?", text):
        return ""
    if re.fullmatch(r"[A-Z]?\d+(?:\.\d+)?V", text):
        return ""
    return text


def _clean_display_name(name: str, uuid: str = "", saved: bool = False) -> str:
    """smtez 里有些中文名在它自己的 JSON 里已经变成乱码，给个能认的替代名。"""
    text = _text(name)
    if text and "\ufffd" not in text:
        return text
    suffix = uuid[-6:] if uuid else ""
    label = "已保存的板子" if saved else "smtez 板子"
    return f"{label} {suffix}".strip()


@dataclass(frozen=True)
class SmtezPart:
    ref: str
    raw_ref: str
    value: str = ""
    footprint: str = ""
    side: str = ""
    x: float | None = None
    y: float | None = None
    rotation: float | None = None
    status: str = ""
    enabled: bool = True

    @property
    def done(self) -> bool:
        return self.status.strip().lower() in {"done", "placed", "ok", "完成", "已贴"}

    @property
    def side_label(self) -> str:
        return _side_label(self.side)


@dataclass(frozen=True)
class SmtezBoard:
    name: str
    side: str
    parts: tuple[SmtezPart, ...] = ()
    uuid: str = ""
    active: bool = False
    saved: bool = False
    source: str = ""

    @property
    def display_name(self) -> str:
        return _clean_display_name(self.name, self.uuid, self.saved)

    @property
    def side_label(self) -> str:
        return _side_label(self.side)

    @property
    def refs(self) -> tuple[str, ...]:
        out: list[str] = []
        seen: set[str] = set()
        for part in self.parts:
            if part.ref in seen:
                continue
            seen.add(part.ref)
            out.append(part.ref)
        return tuple(out)

    @property
    def done_count(self) -> int:
        return sum(1 for part in self.parts if part.done)

    def summary(self) -> str:
        parts = [self.display_name, self.side_label]
        parts.append(f"{len(self.parts)} 颗 / {len(self.refs)} 个位号")
        if self.done_count:
            parts.append(f"已完成 {self.done_count}/{len(self.parts)}")
        if self.active:
            parts.append("smtez 当前板")
        return " · ".join(parts)

    def to_machine_data(self) -> MachineData:
        placements = tuple(
            Placement(
                ref=part.ref,
                value=part.value,
                footprint=part.footprint,
                side=part.side,
                x=part.x,
                y=part.y,
                rotation=part.rotation,
                raw_ref=part.raw_ref if part.raw_ref != part.ref else "",
            )
            for part in self.parts
        )
        return MachineData(
            placements=placements,
            source=f"smtez：{self.display_name}",
            note=f"smtez {self.side_label}",
        )


@dataclass(frozen=True)
class SmtezFeeder:
    slot: str
    kind: str
    part: str
    value: str = ""
    footprint: str = ""
    enabled: bool = True
    used: int = 0
    count: int = 0
    x: float | None = None
    y: float | None = None

    @classmethod
    def from_record(cls, raw) -> "SmtezFeeder | None":
        """把 MachineStore 里存下来的飞达快照还原成对象。"""
        if not isinstance(raw, dict):
            return None
        part = _text(raw.get("part"))
        value = _text(raw.get("value"))
        footprint = _text(raw.get("footprint"))
        if not value and "=" in part:
            value, footprint = (item.strip() for item in part.split("=", 1))
        try:
            used = int(float(raw.get("used") or 0))
        except (TypeError, ValueError):
            used = 0
        try:
            count = int(float(raw.get("count") or 0))
        except (TypeError, ValueError):
            count = 0
        return cls(
            slot=_text(raw.get("slot")),
            kind=_text(raw.get("kind")).lower(),
            part=part,
            value=value,
            footprint=footprint,
            enabled=bool(raw.get("enabled", True)),
            used=used,
            count=count,
            x=_number(raw.get("x")),
            y=_number(raw.get("y")),
        )

    @property
    def kind_label(self) -> str:
        return _FEEDER_KINDS.get(self.kind, self.kind or "飞达")

    @property
    def label(self) -> str:
        slot = self.slot or "—"
        return f"飞达 {slot} · {self.kind_label} · {self.part or '未装料'}"

    @property
    def loaded(self) -> bool:
        return bool(self.part.strip())

    def matches(self, value: str, footprint: str = "") -> int:
        """给 BOM 行打匹配分；0 表示不是这颗料。"""
        feeder_value = _norm_value(self.value)
        row_value = _norm_value(value)
        if not feeder_value or not row_value:
            return 0
        # 只认归一化后完全相同的值：470Ω 和 0Ω 不能因为字符串包含就指到同一条飞达。
        if feeder_value != row_value:
            return 0
        score = 6
        feeder_fp = _norm_footprint(self.footprint)
        row_fp = _norm_footprint(footprint)
        if feeder_fp and row_fp:
            if feeder_fp == row_fp:
                score += 3
            elif feeder_fp in row_fp or row_fp in feeder_fp:
                score += 1
            else:
                # 值一样但封装不同，多半是另一颗料；宁可不说，也别指错飞达。
                return 0
        return score


@dataclass
class SmtezSnapshot:
    install: Path | None
    data_file: Path | None
    boards: tuple[SmtezBoard, ...]
    feeders: tuple[SmtezFeeder, ...]
    active: SmtezBoard | None
    loaded_at: str

    def board_labels(self) -> list[str]:
        labels: list[str] = []
        for board in self.boards:
            text = board.summary()
            if board.active:
                text += "（当前）"
            labels.append(text)
        return labels


def parse_board(raw, active: bool = False, saved: bool = False, source: str = "") -> SmtezBoard:
    """从 smtez 的 board 字典里取板名、层和元件。"""
    if not isinstance(raw, dict):
        return SmtezBoard(name="", side="", active=active, saved=saved, source=source)
    name = _text(raw.get("Boardid") or raw.get("boardid") or raw.get("name"))
    uuid = _uuid(raw.get("uuid") or raw.get("id"))
    board_side = _side(raw.get("Side") or raw.get("side"))
    parts_raw = _part_dicts(raw)
    parts: list[SmtezPart] = []
    seen: set[tuple] = set()
    for item in parts_raw:
        if not isinstance(item, dict):
            continue
        raw_ref = _text(item.get("Ref") or item.get("ref") or item.get("Designator"))
        ref = _smtez_ref(raw_ref)
        if not ref:
            continue
        side = _side(item.get("Side") or item.get("side"), board_side)
        x = _number(item.get("PosX") if "PosX" in item else item.get("x"))
        y = _number(item.get("PosY") if "PosY" in item else item.get("y"))
        rotation = _number(item.get("Rot") if "Rot" in item else item.get("rotation"))
        key = (raw_ref, side, x, y, rotation)
        if key in seen:
            continue
        seen.add(key)
        parts.append(
            SmtezPart(
                ref=ref,
                raw_ref=raw_ref,
                value=_text(item.get("Val") or item.get("value") or item.get("Comment")),
                footprint=_text(item.get("Package") or item.get("package") or item.get("Footprint")),
                side=side,
                x=x,
                y=y,
                rotation=rotation,
                status=_text(item.get("status")),
                enabled=bool(item.get("enable", True)),
            )
        )
    return SmtezBoard(
        name=name,
        side=board_side,
        parts=tuple(parts),
        uuid=uuid,
        active=active,
        saved=saved,
        source=source,
    )


def _part_dicts(raw: dict) -> list[dict]:
    parts = raw.get("allparts")
    if isinstance(parts, list) and parts and all(isinstance(item, dict) for item in parts):
        return parts
    out: list[dict] = []
    children = raw.get("allchildparts")
    if isinstance(children, list):
        for child in children:
            if isinstance(child, dict):
                child_parts = child.get("allparts")
                if isinstance(child_parts, list):
                    out.extend(item for item in child_parts if isinstance(item, dict))
            elif isinstance(child, list):
                out.extend(item for item in child if isinstance(item, dict))
    if out:
        return out
    if isinstance(parts, list):
        return [item for item in parts if isinstance(item, dict)]
    return []


def parse_feeder(raw, index: int = 1) -> SmtezFeeder | None:
    if not isinstance(raw, dict):
        return None
    part = _text(raw.get("part") or raw.get("Part"))
    if "=" in part:
        value, footprint = part.split("=", 1)
        value, footprint = value.strip(), footprint.strip()
    else:
        value, footprint = part, ""
    slot = _text(raw.get("id") or raw.get("label") or raw.get("name"))
    if not slot:
        slot = f"#{index}"
    data = raw.get("data") if isinstance(raw.get("data"), dict) else {}
    pos = data.get("pos") if isinstance(data.get("pos"), dict) else {}
    used = data.get("usecount_0")
    count = data.get("count_0")
    try:
        used_int = int(float(used or 0))
    except (TypeError, ValueError):
        used_int = 0
    try:
        count_int = int(float(count or 0))
    except (TypeError, ValueError):
        count_int = 0
    return SmtezFeeder(
        slot=slot,
        kind=_text(raw.get("type") or raw.get("Type")).lower(),
        part=part,
        value=value,
        footprint=footprint,
        enabled=bool(raw.get("enable", True)),
        used=used_int,
        count=count_int,
        x=_number(pos.get("x")),
        y=_number(pos.get("y")),
    )


def _norm_value(value: str) -> str:
    text = _text(value).upper()
    text = text.replace("Ω", "R").replace("OHM", "R")
    text = text.replace("μ", "U").replace("µ", "U")
    text = re.sub(r"[^0-9A-Z.]", "", text)
    if text.endswith("R") and text[:-1].replace(".", "").isdigit():
        text = text[:-1]
    return text


def _norm_footprint(footprint: str) -> str:
    text = re.sub(r"[^0-9A-Z]", "", _text(footprint).upper())
    if len(text) >= 5 and text[0] in "RC" and text[1:5].isdigit():
        text = text[1:]
    return text


def feeder_for(value: str, footprint: str = "", feeders=()) -> SmtezFeeder | None:
    """在 smtez 飞达里找跟 BOM 行最像的一条。"""
    best: SmtezFeeder | None = None
    best_score = 0
    for feeder in feeders or ():
        score = feeder.matches(value, footprint)
        if score > best_score:
            best = feeder
            best_score = score
    return best if best_score >= 4 else None


def load_snapshot(install=None, path=None) -> SmtezSnapshot:
    """读 ``.data.json``，同时把 ``pcbs/*.json`` 里保存的板子列出来。"""
    if path:
        data_file = Path(path).expanduser()
        if data_file.is_dir():
            data_file = data_file / ".data.json"
        # 明确给了一个数据文件时，只从它旁边找 pcbs/，不要跑到本机
        # 默认的 C:\smtez 去混进别的板子。
        install_path = (
            Path(install).expanduser() if install else data_file.parent
        )
    else:
        install_path = Path(install).expanduser() if install else find_install()
        if install_path is None:
            raise SmtezError("没找到 smtez 安装目录（默认找 C:\\smtez）")
        data_file = Path(install_path) / ".data.json"
    if not data_file.is_file():
        raise SmtezError(f"smtez 数据文件不存在：{data_file}")
    try:
        data = json.loads(read_text(data_file))
    except (TypeError, ValueError) as exc:
        raise SmtezError(f"smtez 数据文件不是有效 JSON：{data_file}") from exc
    if not isinstance(data, dict):
        raise SmtezError(f"smtez 数据文件格式不认识：{data_file}")

    setting = data.get("setting") if isinstance(data.get("setting"), dict) else {}
    history = setting.get("PcbHistoryPath")
    history = history if isinstance(history, list) else []
    active_uuid = ""
    for item in history:
        if isinstance(item, dict) and item.get("use"):
            active_uuid = _uuid(item.get("uuid"))
            break

    boards: list[SmtezBoard] = []
    seen_uuids: set[str] = set()
    raw_boards = data.get("boards")
    for raw in raw_boards if isinstance(raw_boards, list) else []:
        board = parse_board(raw, source=str(data_file))
        if board.uuid:
            seen_uuids.add(board.uuid)
        boards.append(board)
    if boards:
        active_index = next(
            (index for index, board in enumerate(boards) if board.uuid and board.uuid == active_uuid),
            0,
        )
        boards = [
            replace(board, active=index == active_index)
            for index, board in enumerate(boards)
        ]
    else:
        active_index = -1

    pcbs_dir = (install_path or data_file.parent) / "pcbs"
    if pcbs_dir.is_dir():
        project_files = sorted(
            pcbs_dir.glob("*.json"),
            key=lambda item: item.stat().st_mtime if item.exists() else 0,
        )
        for project_file in project_files:
            try:
                project = json.loads(read_text(project_file))
            except (TypeError, ValueError):
                continue
            raw_project_boards = (
                project.get("boards") if isinstance(project, dict) else None
            )
            if not isinstance(raw_project_boards, list):
                continue
            for raw in raw_project_boards:
                board = parse_board(raw, saved=True, source=str(project_file))
                if board.uuid and board.uuid in seen_uuids:
                    continue
                if board.uuid:
                    seen_uuids.add(board.uuid)
                board = replace(
                    board,
                    active=bool(board.uuid) and board.uuid == active_uuid,
                )
                boards.append(board)

    feeders: list[SmtezFeeder] = []
    raw_feeders = data.get("feeders")
    for index, raw in enumerate(raw_feeders if isinstance(raw_feeders, list) else [], 1):
        feeder = parse_feeder(raw, index)
        if feeder is not None:
            feeders.append(feeder)

    active = next((board for board in boards if board.active), None)
    if active is None and boards:
        active = boards[0]
    return SmtezSnapshot(
        install=install_path,
        data_file=data_file,
        boards=tuple(boards),
        feeders=tuple(feeders),
        active=active,
        loaded_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    )
