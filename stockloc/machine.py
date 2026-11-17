"""机贴资料：读贴片机 / 立创导出的坐标文件（CPL、PickAndPlace），
知道这块板哪些位号交给机器贴、按什么顺序贴。

焊接页的「机贴」模式靠它把 BOM 分成两半：坐标文件里有的位号算机贴，
没有的留给人手贴 / 手焊。各家软件的列名、分隔符都不一样，这里只认
「位号」这一列，坐标、角度、层能读到就顺手记下，读不到也不影响判断。

纯数据逻辑，不依赖 Qt；界面在 ui/machine_dialog.py。
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from .weld import clean, split_refs

MACHINE_FILE = "weld_machine.json"
VERSION = 1
MAX_REFS = 5000
MAX_FEEDERS = 100

# 列名 → 我们认的角色。比较前统一小写、把符号折成空格，
# 所以 "Mid X"、"mid_x"、"MidX" 都是同一个键。
_COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "ref": (
        "ref", "refs", "refdes", "ref des", "reference", "references",
        "designator", "designators", "reference designator", "part",
        "parts", "component", "components", "component designator",
        "位号", "元件位号", "器件位号", "位号列表", "设计ator",
    ),
    "value": (
        "value", "val", "comment", "comments", "value comment", "part type",
        "参数", "值", "元件", "元件值", "元件参数", "型号",
    ),
    "footprint": (
        "footprint", "footprints", "package", "packages", "footprintref",
        "封装", "元件封装", "器件封装",
    ),
    "layer": (
        "layer", "side", "board side", "层", "面", "板面", "贴装面", "层别",
    ),
    "x": (
        "mid x", "midx", "posx", "pos x", "x", "x mm", "xmm", "x坐标",
        "坐标x", "中心x", "中心 x", "center x", "centerx",
    ),
    "y": (
        "mid y", "midy", "posy", "pos y", "y", "y mm", "ymm", "y坐标",
        "坐标y", "中心y", "中心 y", "center y", "centery",
    ),
    "rotation": (
        "rotation", "rot", "angle", "rotation angle", "角度", "旋转",
        "旋转角度",
    ),
    "dnp": ("dnp", "do not populate", "不贴", "免贴"),
    "fit": ("fit", "fitted", "populate", "placed", "mount", "贴装", "贴片"),
}

_ALIAS_TO_ROLE = {
    alias: role for role, aliases in _COLUMN_ALIASES.items() for alias in aliases
}

_SKIP_VALUES = {
    "dnp", "yes", "y", "true", "1", "是", "不贴", "免贴", "空贴", "skip",
    "do not populate", "not fitted", "no fit",
}
_FIT_VALUES = {"no", "n", "false", "0", "不贴", "否", "no fit", "not fitted"}

_SIDE_TOP = {
    "top", "t", "1", "f", "front", "component", "top layer", "top side",
    "topside", "toplayer", "component side", "顶层", "正面", "上", "上面",
}
_SIDE_BOTTOM = {
    "bottom", "b", "2", "back", "solder", "bottom layer", "bottom side",
    "bottomside", "bottomlayer", "solder side", "底层", "背面", "反面", "下", "下面",
}

# smtez / 拼板坐标里会把同一个位号写成 C1_1_1、C1_2_1（第几块子板、第几个
# 重复位置）。判断「这块板的 C1 归机贴还是手贴」时按 C1 算，但预览里仍保留
# 原始写法，免得同一个位号看起来凭空少了很多颗。
_DESIGNATOR_SUFFIX_RE = re.compile(r"(?:_\d+)+$")

# smtez 的元件表里还有 RES / BOOT / GND / VIN / SCREW1 这类非标准位号：
# 它们确实对应要装的元件，不能按封装名一律丢掉。
_SPECIAL_REF_WORDS = frozenset({
    "RES", "BOOT", "GND", "VIN", "VBUS", "VCC", "VDD",
})
_SPECIAL_REF_RE = re.compile(r"^(?:SCREW|MOUNT|HOLE)\d+$")


def special_ref(ref: str) -> str:
    """非标准但确实是位号的写法（smtez 的 RES / SCREW1 等）。"""
    text = str(ref or "").strip().upper()
    if text in _SPECIAL_REF_WORDS or _SPECIAL_REF_RE.match(text):
        return text
    return ""


def base_designator(ref: str) -> str:
    """把 ``C1_1_1`` 还原成 ``C1``；本来就是合法位号的原样返回。

    只去掉末尾连续的数字段，不动 ``R1-R4`` 这类范围（它先被 split_refs
    展开），也不碰 ``MARK1`` / ``FID1``。
    """
    text = str(ref or "").strip().upper()
    if not text:
        return ""
    if split_refs(text):
        return text
    stripped = _DESIGNATOR_SUFFIX_RE.sub("", text)
    if stripped != text and split_refs(stripped):
        return stripped
    return ""


def normalize_refs(text) -> list[str]:
    """从一格文本里取出位号；smtez 的 ``_1_1`` 后缀会折成基础位号。"""
    return [base for _raw, base in normalize_ref_pairs(text)]


def normalize_ref_pairs(text) -> list[tuple[str, str]]:
    """返回 ``(原始写法, 用于匹配的位号)``，顺序不变。"""
    raw = str(text or "").strip()
    if not raw:
        return []
    direct = split_refs(raw)
    if direct:
        return [(ref, ref) for ref in direct]
    pairs: list[tuple[str, str]] = []
    seen: set[str] = set()
    for token in re.split(r"[,;\s]+", raw):
        token = token.strip()
        base = base_designator(token) or special_ref(token)
        if not base or base in seen:
            continue
        seen.add(base)
        pairs.append((token or base, base))
    return pairs

_NUMBER_RE = re.compile(r"[-+]?\d+(?:[.,]\d+)?")


def _key(text: object) -> str:
    """列名比较键：小写、符号折成空格、去掉多余空白。"""
    raw = str(text or "").replace("\ufeff", "").lower()
    raw = re.sub(r"[_/\\|:;()\[\]{}]+", " ", raw)
    raw = re.sub(r"[^0-9a-z\u4e00-\u9fff.]+", " ", raw)
    return re.sub(r"\s+", " ", raw).strip()


def _role(text: object) -> str:
    key = _key(text)
    role = _ALIAS_TO_ROLE.get(key)
    if role:
        return role
    # "PosX(mm)"、"Mid X (mm)" 这类带单位的列名：去掉单位再认一次
    trimmed = re.sub(r"\b(mm|cm|mil|mils|inch|in|deg|degree|degrees)\b", " ", key)
    return _ALIAS_TO_ROLE.get(re.sub(r"\s+", " ", trimmed).strip(), "")


def _side(text: object) -> str:
    key = _key(text)
    if key in _SIDE_TOP:
        return "top"
    if key in _SIDE_BOTTOM:
        return "bottom"
    return ""


def _number(text: object) -> float | None:
    match = _NUMBER_RE.search(str(text or ""))
    if not match:
        return None
    try:
        return float(match.group(0).replace(",", "."))
    except ValueError:
        return None


def _delimiter(lines: list[str]) -> str:
    """看前几行里哪种分隔符出现得最多；单列文件返回空串。"""
    sample = lines[:6]
    counts = {
        "\t": sum(line.count("\t") for line in sample),
        ";": sum(line.count(";") for line in sample),
        ",": sum(line.count(",") for line in sample),
    }
    best = max(counts, key=counts.get)
    return best if counts[best] else ""


def _rows_of(text: str, delimiter: str) -> list[list[str]]:
    if not delimiter:
        return [[line] for line in text.split("\n")]
    try:
        rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    except csv.Error:
        rows = [[line] for line in text.split("\n")]
    return [[cell.strip() for cell in row] for row in rows]


def _header(rows: list[list[str]]) -> tuple[int, dict[str, int]]:
    """在前 10 行里找带「位号」表头的那一行。"""
    for index, cells in enumerate(rows[:10]):
        columns: dict[str, int] = {}
        for position, cell in enumerate(cells):
            role = _role(cell)
            if role and role not in columns:
                columns[role] = position
        if "ref" in columns:
            return index, columns
    return -1, {}


def _guess_ref_column(rows: list[list[str]]) -> int:
    """没有表头时，找「大多数行都像位号」的那一列。

    分母用全部行，不只用非空格子：一列里只有一两行有字、恰好都是
    位号（比如 `C1, C2` 的第二列），不能把整列当成位号列。
    """
    sample = rows[:60]
    total = max(len(sample), 1)
    width = max((len(row) for row in sample), default=0)
    best_column, best_score, best_hits = -1, 0.0, 0
    for column in range(width):
        hits = sum(
            1
            for row in sample
            if column < len(row) and row[column].strip()
            and split_refs(row[column])
        )
        score = hits / total
        if score > best_score or (score == best_score and hits > best_hits):
            best_column, best_score, best_hits = column, score, hits
    return best_column if best_score >= 0.5 else -1


def _skip_row(cells: list[str], columns: dict[str, int]) -> bool:
    """DNP / 不贴 列明确标了不贴的行直接跳过。"""
    for role, values in (("dnp", _SKIP_VALUES), ("fit", _FIT_VALUES)):
        position = columns.get(role)
        if position is None or position >= len(cells):
            continue
        if _key(cells[position]) in values:
            return True
    for cell in cells:
        if _key(cell) in ("不贴", "免贴"):
            return True
    return False


def _cell(cells: list[str], columns: dict[str, int], role: str) -> str:
    position = columns.get(role)
    if position is None or position >= len(cells):
        return ""
    return cells[position].strip()


@dataclass(frozen=True)
class Placement:
    """坐标文件里的一颗：位号是唯一有用的，其它列读到就存。"""

    ref: str
    value: str = ""
    footprint: str = ""
    side: str = ""
    x: float | None = None
    y: float | None = None
    rotation: float | None = None
    raw_ref: str = ""

    @property
    def label(self) -> str:
        """预览用：优先显示坐标文件里的原始位号（如 C1_1_1）。"""
        return self.raw_ref or self.ref


@dataclass
class MachineData:
    """一次解析的结果。refs 按文件里的顺序排（贴片机就按这个顺序贴）。"""

    placements: tuple[Placement, ...] = ()
    source: str = ""
    skipped: int = 0
    duplicates: int = 0
    note: str = ""

    @property
    def refs(self) -> tuple[str, ...]:
        """用于跟 BOM 对齐的基础位号，按第一次出现排序、去重。"""
        out: list[str] = []
        seen: set[str] = set()
        for placement in self.placements:
            if placement.ref in seen:
                continue
            seen.add(placement.ref)
            out.append(placement.ref)
        return tuple(out)

    @property
    def ref_set(self) -> frozenset[str]:
        return frozenset(self.refs)

    def side_count(self, side: str) -> int:
        return sum(1 for item in self.placements if item.side == side)

    def summary(self) -> str:
        if not self.placements:
            return self.note or "没有读到位号"
        unique = len(self.ref_set)
        if unique < len(self.placements):
            parts = [f"识别 {len(self.placements)} 颗（{unique} 个位号）"]
        else:
            parts = [f"识别 {unique} 个位号"]
        top, bottom = self.side_count("top"), self.side_count("bottom")
        if top or bottom:
            parts.append(f"顶层 {top} / 底层 {bottom}")
        if self.duplicates:
            parts.append(f"重复 {self.duplicates} 个只算一次")
        if self.skipped:
            parts.append(f"跳过 {self.skipped} 行非位号 / 不贴")
        if self.note:
            parts.append(self.note)
        return " · ".join(parts)


def parse_placements(text: str, source: str = "") -> MachineData:
    """把坐标文件内容解析成 MachineData。

    支持：KiCad / 立创的 `Ref,Val,Package,PosX,PosY,Rot,Side`、嘉立创
    `Designator,Footprint,Mid X,Mid Y,Layer,Rotation`、Altium 的制表符
    文件、中文表头（位号 / 封装 / 层 / X / Y / 角度），以及没有表头、
    只有一列位号（`C1, C2` 或 `R1-R4`）的清单。
    """
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    raw = raw.lstrip("\ufeff")
    lines = [line for line in raw.split("\n") if line.strip()]
    if not lines:
        return MachineData(source=source, note="文件是空的")
    delimiter = _delimiter(lines)
    rows = _rows_of(raw, delimiter)
    rows = [row for row in rows if any(cell.strip() for cell in row)]
    if not rows:
        return MachineData(source=source, note="文件是空的")

    header_index, columns = _header(rows)
    if header_index >= 0:
        body = rows[header_index + 1:]
        ref_column = columns["ref"]
    else:
        ref_column = _guess_ref_column(rows)
        body = rows
        if ref_column < 0:
            # 实在找不到列：整段文本按位号清单再拆一次（"C1, C2, R1-R4"）
            refs = normalize_refs(raw)
            if not refs:
                return MachineData(source=source, note="没有认到位号列")
            placements = tuple(Placement(ref=ref) for ref in refs[:MAX_REFS])
            return MachineData(placements=placements, source=source)

    placements: list[Placement] = []
    seen: set[tuple] = set()
    skipped = duplicates = 0
    for cells in body:
        if ref_column >= len(cells):
            skipped += 1
            continue
        pairs = normalize_ref_pairs(cells[ref_column])
        if not pairs:
            skipped += 1
            continue
        if _skip_row(cells, columns):
            skipped += len(pairs)
            continue
        value = clean(_cell(cells, columns, "value"))
        footprint = clean(_cell(cells, columns, "footprint"))
        side = _side(_cell(cells, columns, "layer"))
        x = _number(_cell(cells, columns, "x"))
        y = _number(_cell(cells, columns, "y"))
        rotation = _number(_cell(cells, columns, "rotation"))
        for raw_ref, ref in pairs:
            key = (raw_ref, ref, value, footprint, side, x, y, rotation)
            if key in seen:
                duplicates += 1
                continue
            seen.add(key)
            placements.append(
                Placement(
                    ref=ref,
                    value=value,
                    footprint=footprint,
                    side=side,
                    x=x,
                    y=y,
                    rotation=rotation,
                    raw_ref=raw_ref if raw_ref != ref else "",
                )
            )
        if len(placements) >= MAX_REFS:
            break
    note = ""
    if not placements:
        note = "没有认到位号列"
    elif header_index < 0:
        # 没有表头的清单可能把一串位号写在一行（`C1, C2`）：整段再拆一遍，
        # 能拆出更多位号就以整段为准，免得按列切只拿到第一个。
        whole = normalize_refs(raw)
        if len(whole) > len(placements):
            placements = [Placement(ref=ref) for ref in whole[:MAX_REFS]]
    return MachineData(
        placements=tuple(placements[:MAX_REFS]),
        source=source,
        skipped=skipped,
        duplicates=duplicates,
        note=note,
    )


def read_text(path) -> str:
    """按常见编码读坐标文件；读不出来返回空串。"""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return ""
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return ""


def coverage(row_refs, machine_refs) -> str:
    """一组 BOM 和机贴资料的关系：

    - ``machine``：整组位号都在坐标文件里，交给贴片机；
    - ``partial``：只有一部分位号在，剩下的还得手贴 / 手焊；
    - ``hand``：都不在（或没有机贴资料），按手贴走。
    """
    if not machine_refs or not row_refs:
        return "hand"
    known = {
        str(ref).strip().upper()
        for ref in machine_refs
        if str(ref).strip()
    }
    hits = sum(1 for ref in row_refs if str(ref).strip().upper() in known)
    if hits == 0:
        return "hand"
    if hits == len(row_refs):
        return "machine"
    return "partial"


def machine_path(store_path) -> Path:
    """机贴资料和库存数据库放同一个目录。"""
    return Path(store_path).parent / MACHINE_FILE


def _clean_refs(raw) -> list[str]:
    refs: list[str] = []
    seen: set[str] = set()
    if not isinstance(raw, (list, tuple)):
        return refs
    for item in raw:
        # 用 normalize_refs 校验并折掉 smtez 的 _1_1 后缀；它会挡住
        # SOT23、C1206 这类长得像位号的封装名。
        for ref in normalize_refs(item):
            if ref in seen:
                continue
            seen.add(ref)
            refs.append(ref)
            if len(refs) >= MAX_REFS:
                return refs
    return refs


def _clean_feeders(raw) -> list[dict]:
    """飞达快照只留显示 / 匹配用得到的字段，跟机贴资料一起存本地。"""
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[dict] = []
    for item in raw[:MAX_FEEDERS]:
        if isinstance(item, dict):
            get = item.get
        else:
            get = lambda name, default=None, _item=item: getattr(  # noqa: E731
                _item, name, default
            )
        slot = str(get("slot") or "").strip()[:40]
        part = str(get("part") or "").strip()[:120]
        if not slot and not part:
            continue
        try:
            used = int(float(get("used") or 0))
        except (TypeError, ValueError):
            used = 0
        try:
            count = int(float(get("count") or 0))
        except (TypeError, ValueError):
            count = 0
        out.append(
            {
                "slot": slot,
                "kind": str(get("kind") or "").strip()[:40],
                "part": part,
                "value": str(get("value") or "").strip()[:80],
                "footprint": str(get("footprint") or "").strip()[:80],
                "enabled": bool(get("enabled", True)),
                "used": max(0, used),
                "count": max(0, count),
                "x": get("x"),
                "y": get("y"),
            }
        )
    return out


def _clean_record(record) -> dict:
    if not isinstance(record, dict):
        return {}
    refs = _clean_refs(record.get("refs"))
    if not refs:
        return {}
    out: dict = {"refs": refs}
    for name in ("file", "imported_at"):
        text = record.get(name)
        if isinstance(text, str) and text.strip():
            out[name] = text.strip()[:200]
    feeders = _clean_feeders(record.get("feeders"))
    if feeders:
        out["feeders"] = feeders
    return out


class MachineStore:
    """按板子标识存机贴资料（只存位号顺序和来源文件名，很小）。

    跟焊接进度分开存：手机端 / 旧版客户端不认这个文件也不会把它写坏；
    换一台电脑想用，重新导入一次坐标文件即可。
    """

    def __init__(self, path) -> None:
        self.path = Path(path)
        self.boards: dict[str, dict] = self._load()

    def _load(self) -> dict[str, dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        raw = data.get("boards") if isinstance(data, dict) else None
        if not isinstance(raw, dict):
            return {}
        boards: dict[str, dict] = {}
        for key, record in raw.items():
            if not isinstance(key, str) or not key:
                continue
            clean_record = _clean_record(record)
            if clean_record:
                boards[key] = clean_record
        return boards

    def get(self, board_key: str) -> dict | None:
        return self.boards.get(str(board_key or ""))

    def refs(self, board_key: str) -> set[str]:
        record = self.get(board_key)
        return set(record["refs"]) if record else set()

    def set(
        self,
        board_key: str,
        refs,
        source: str = "",
        imported_at: str = "",
        feeders=(),
    ) -> dict | None:
        key = str(board_key or "")
        clean_refs = _clean_refs(list(refs or []))
        if not key or not clean_refs:
            return None
        record = {
            "refs": clean_refs,
            "file": str(source or "").strip()[:200],
            "imported_at": str(imported_at or "").strip()[:32],
        }
        clean_feeders = _clean_feeders(feeders)
        if clean_feeders:
            record["feeders"] = clean_feeders
        self.boards[key] = record
        self.save()
        return record

    def clear(self, board_key: str) -> bool:
        key = str(board_key or "")
        if key not in self.boards:
            return False
        self.boards.pop(key, None)
        self.save()
        return True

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
