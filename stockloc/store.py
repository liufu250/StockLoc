"""SQLite 数据层：盒子 / 格位 / 物料 / BOM。"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Iterable, Sequence
from uuid import uuid4

from .oplog import OplogMixin
from .ops import (
    BOX_FIELDS,
    MISSING,
    SLOT_FIELDS,
    OpChange,
    encode_key,
    same_value,
    stock_key,
)

BOX_STORAGE_TYPES = ("散料", "编带", "飞达")


SCHEMA = """
CREATE TABLE IF NOT EXISTS boxes (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    name   TEXT NOT NULL UNIQUE,
    rows   INTEGER NOT NULL,
    cols   INTEGER NOT NULL,
    blocks INTEGER NOT NULL DEFAULT 1,
    cell_w REAL NOT NULL DEFAULT 25.0,
    cell_h REAL NOT NULL DEFAULT 22.0,
    photo  TEXT,
    rect   TEXT NOT NULL DEFAULT '0,0,1,1',
    note   TEXT NOT NULL DEFAULT '',
    quad   TEXT NOT NULL DEFAULT '',
    storage_type TEXT NOT NULL DEFAULT '散料',
    uid    TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS parts (
    pn         TEXT PRIMARY KEY,
    name       TEXT NOT NULL DEFAULT '',
    spec       TEXT NOT NULL DEFAULT '',
    unit       TEXT NOT NULL DEFAULT '',
    voltage    TEXT NOT NULL DEFAULT '',
    note       TEXT NOT NULL DEFAULT '',
    lcsc       TEXT NOT NULL DEFAULT '',
    dielectric TEXT NOT NULL DEFAULT '',
    tolerance  TEXT NOT NULL DEFAULT '',
    link       TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS slots (
    box_id  INTEGER NOT NULL REFERENCES boxes(id) ON DELETE CASCADE,
    row     INTEGER NOT NULL,
    col     INTEGER NOT NULL,
    pn      TEXT,
    qty     REAL,
    note    TEXT NOT NULL DEFAULT '',
    spec    TEXT NOT NULL DEFAULT '',
    voltage TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (box_id, row, col)
);
CREATE INDEX IF NOT EXISTS idx_slots_pn ON slots(pn);
CREATE TABLE IF NOT EXISTS bom (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    parent TEXT NOT NULL,
    child  TEXT NOT NULL,
    qty    REAL NOT NULL DEFAULT 1,
    UNIQUE (parent, child)
);
CREATE TABLE IF NOT EXISTS bom_boards (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,
    created_at TEXT NOT NULL,
    root       TEXT NOT NULL DEFAULT '',
    source     TEXT NOT NULL DEFAULT '',
    kind       TEXT NOT NULL DEFAULT 'bom',
    rows_json  TEXT NOT NULL DEFAULT '[]',
    image      BLOB,
    uid        TEXT NOT NULL DEFAULT '',
    image_sha1 TEXT NOT NULL DEFAULT '',
    files_json TEXT NOT NULL DEFAULT '{}',
    assembly_json TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS weld_marks (
    board  TEXT PRIMARY KEY,
    record TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS bom_board_images (
    sha1  TEXT PRIMARY KEY,
    bytes INTEGER NOT NULL DEFAULT 0,
    data  BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS pending_batches (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    source     TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS pending_parts (
    pn       TEXT PRIMARY KEY,
    qty      REAL,
    batch_id INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS stock_log (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      TEXT NOT NULL,
    action  TEXT NOT NULL DEFAULT '',
    batch   TEXT NOT NULL DEFAULT '',
    box_id  INTEGER NOT NULL,
    box     TEXT NOT NULL DEFAULT '',
    row     INTEGER NOT NULL,
    col     INTEGER NOT NULL,
    label   TEXT NOT NULL DEFAULT '',
    pn      TEXT NOT NULL DEFAULT '',
    name    TEXT NOT NULL DEFAULT '',
    old_qty REAL,
    new_qty REAL,
    before_json TEXT NOT NULL DEFAULT '',
    after_json  TEXT NOT NULL DEFAULT '',
    undone  INTEGER NOT NULL DEFAULT 0,
    op_id   TEXT NOT NULL DEFAULT '',
    device  TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS ops (
    op_id     TEXT PRIMARY KEY,
    device    TEXT NOT NULL,
    seq       INTEGER NOT NULL,
    hlc       TEXT NOT NULL,
    ts_utc    TEXT NOT NULL,
    batch     TEXT NOT NULL DEFAULT '',
    action    TEXT NOT NULL DEFAULT '',
    tbl       TEXT NOT NULL,
    key_json  TEXT NOT NULL,
    field     TEXT NOT NULL DEFAULT '',
    kind      TEXT NOT NULL DEFAULT 'set',
    old_json  TEXT NOT NULL DEFAULT '',
    new_json  TEXT NOT NULL DEFAULT '',
    delta     REAL,
    schema_v  INTEGER NOT NULL DEFAULT 1,
    published INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_ops_device_seq ON ops(device, seq);
CREATE INDEX IF NOT EXISTS idx_ops_unpub   ON ops(published, seq);
CREATE INDEX IF NOT EXISTS idx_ops_target  ON ops(tbl, key_json, field, hlc);
CREATE TABLE IF NOT EXISTS op_clock (
    tbl      TEXT NOT NULL,
    key_json TEXT NOT NULL,
    field    TEXT NOT NULL,
    hlc      TEXT NOT NULL,
    op_id    TEXT NOT NULL,
    PRIMARY KEY (tbl, key_json, field)
);
"""


LOG_GROUP_GAP = 60  # 秒：相邻两条变动记录间隔不超过这么久算同一次


def _key_sort(key: tuple[str, float | None]) -> tuple[str, float]:
    return (key[0], -1e18 if key[1] is None else key[1])


def _parse_ts(ts: str) -> datetime:
    try:
        return datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return datetime.fromtimestamp(0)


def fmt_qty(value: float | None) -> str:
    if value is None:
        return ""
    value = float(value or 0)
    if abs(value - round(value)) < 1e-9:
        return str(int(round(value)))
    return f"{value:.3f}".rstrip("0").rstrip(".")


def fmt_count(value: float | None) -> str:
    """格位角标用的短数量：未知就空着。"""
    return "" if value is None else fmt_qty(value)


VOLTAGE_RE = re.compile(r"^\d+(?:\.\d+)?\s*V$", re.IGNORECASE)


def spec_lines(package: str, voltage: str = "") -> list[str]:
    """标签上的规格行：封装一行、耐压一行；没有就空着。"""
    package = (package or "").strip()
    voltage = (voltage or "").strip()
    if not voltage:
        # 兼容旧数据把耐压写在封装里：0805 50V
        tokens = package.split()
        volts = [t for t in tokens if VOLTAGE_RE.match(t)]
        if len(volts) == 1:
            rest = [t for t in tokens if t != volts[0]]
            package = " ".join(rest)
            voltage = volts[0]
    return [text for text in (package, voltage) if text]


def cell_label(row: int, col: int, cols: int, blocks: int = 1) -> str:
    """格位编号。分两区时是「区-格内序号」，否则是全局序号（1 起）。"""
    if blocks > 1 and cols % blocks == 0:
        width = cols // blocks
        block, offset = divmod(col, width)
        return f"{block + 1}-{row * width + offset + 1}"
    return str(row * cols + col + 1)


@dataclass(frozen=True)
class Box:
    id: int
    name: str
    rows: int
    cols: int
    blocks: int = 1
    cell_w: float = 25.0
    cell_h: float = 22.0
    photo: str | None = None
    rect: str = "0,0,1,1"
    note: str = ""
    quad: str = ""
    uid: str = ""
    storage_type: str = "散料"

    @property
    def cells(self) -> int:
        return self.rows * self.cols

    @property
    def block_width(self) -> int:
        if self.blocks > 1 and self.cols % self.blocks == 0:
            return self.cols // self.blocks
        return self.cols

    def rect_values(self) -> tuple[float, float, float, float]:
        try:
            x0, y0, x1, y1 = (float(v) for v in self.rect.split(","))
        except (ValueError, AttributeError):
            return (0.0, 0.0, 1.0, 1.0)
        x0, x1 = sorted((max(0.0, x0), min(1.0, x1)))
        y0, y1 = sorted((max(0.0, y0), min(1.0, y1)))
        if x1 - x0 < 0.02 or y1 - y0 < 0.02:
            return (0.0, 0.0, 1.0, 1.0)
        return (x0, y0, x1, y1)

    def quad_values(self) -> tuple[tuple[float, float], ...] | None:
        if not self.quad:
            return None
        try:
            nums = [float(v) for v in self.quad.split(",")]
        except (ValueError, AttributeError):
            return None
        if len(nums) != 8:
            return None
        points = tuple((nums[i], nums[i + 1]) for i in range(0, 8, 2))
        from .geometry import normalize_quad

        return normalize_quad(points)


@dataclass(frozen=True)
class PendingBatch:
    id: int
    name: str
    created_at: str
    source: str = ""


@dataclass(frozen=True)
class BomBoard:
    """一份存起来的 BOM（板子）。名字可以重复，靠 created_at 区分。

    ``uid`` 是跨设备标识（同步用，本地自增 ``id`` 不进 op）；老库里空字符串，
    打开数据库时按 ``id`` 回填（见 ``_backfill_board_uids``）。``image_sha1``
    是板图的哈希，图片本身存在 ``bom_board_images``，重放只需要这个哈希。
    ``files`` 是附件（立创 Html / BOM / 制版 / 坐标）：角色 →
    ``{sha1, name, bytes, added}``，字节同样走内容寻址通道。
    ``assembly`` 是装配进度（首页四步打勾 / 装配完成时间）：
    ``{"marks": {步: 时间}, "completed": 时间}``，跟着档案一起进同步。
    """

    id: int
    name: str
    created_at: str
    root: str = ""
    source: str = ""
    kind: str = "bom"
    rows: int = 0
    has_image: bool = False
    uid: str = ""
    image_sha1: str = ""
    files: dict[str, dict] = field(default_factory=dict)
    assembly: dict = field(default_factory=dict)

    @property
    def label(self) -> str:
        return f"{self.name}　{self.created_at}"

    @property
    def kind_text(self) -> str:
        return {"weld": "焊接", "fab": "制版"}.get(self.kind, "BOM")

    def file(self, role: str) -> dict | None:
        """某个角色的附件记录（没有返回 None）。"""
        return self.files.get(str(role or ""))


@dataclass(frozen=True)
class Slot:
    box_id: int
    box: str
    cols: int
    blocks: int
    row: int
    col: int
    pn: str
    qty: float | None
    note: str = ""
    name: str = ""
    unit: str = ""
    spec: str = ""
    voltage: str = ""
    lcsc: str = ""

    @property
    def counted(self) -> bool:
        return self.qty is not None

    @property
    def label(self) -> str:
        return cell_label(self.row, self.col, self.cols, self.blocks)

    @property
    def number(self) -> int:
        return self.row * self.cols + self.col + 1


def _slot_from_row(r: sqlite3.Row) -> Slot:
    return Slot(
        box_id=r["box_id"],
        box=r["box"],
        cols=r["cols"],
        blocks=r["blocks"],
        row=r["row"],
        col=r["col"],
        pn=r["pn"] or "",
        qty=None if r["qty"] is None else float(r["qty"]),
        note=r["note"] or "",
        name=r["name"] or "",
        unit=r["unit"] or "",
        spec=r["spec"] or "",
        voltage=r["voltage"] or "",
        lcsc=r["lcsc"] or "",
    )


class Store(OplogMixin):
    def __init__(self, path: str | Path, *, check_same_thread: bool = True):
        self.path = Path(path)
        self.base_dir = self.path.parent
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, check_same_thread=check_same_thread)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)
        columns = {r[1] for r in self.conn.execute("PRAGMA table_info(boxes)")}
        if "blocks" not in columns:
            self.conn.execute(
                "ALTER TABLE boxes ADD COLUMN blocks INTEGER NOT NULL DEFAULT 1"
            )
        slot_columns = {r[1] for r in self.conn.execute("PRAGMA table_info(slots)")}
        if "spec" not in slot_columns:
            self.conn.execute(
                "ALTER TABLE slots ADD COLUMN spec TEXT NOT NULL DEFAULT ''"
            )
        if "voltage" not in slot_columns:
            self.conn.execute(
                "ALTER TABLE slots ADD COLUMN voltage TEXT NOT NULL DEFAULT ''"
            )
        if "quad" not in columns:
            self.conn.execute("ALTER TABLE boxes ADD COLUMN quad TEXT NOT NULL DEFAULT ''")
        if "storage_type" not in columns:
            self.conn.execute(
                "ALTER TABLE boxes ADD COLUMN storage_type TEXT NOT NULL DEFAULT '散料'"
            )
        if "cell_w" not in columns:
            self.conn.execute(
                "ALTER TABLE boxes ADD COLUMN cell_w REAL NOT NULL DEFAULT 25.0"
            )
        if "cell_h" not in columns:
            self.conn.execute(
                "ALTER TABLE boxes ADD COLUMN cell_h REAL NOT NULL DEFAULT 22.0"
            )
        part_columns = {r[1] for r in self.conn.execute("PRAGMA table_info(parts)")}
        if "voltage" not in part_columns:
            self.conn.execute(
                "ALTER TABLE parts ADD COLUMN voltage TEXT NOT NULL DEFAULT ''"
            )
        if "note" not in part_columns:
            self.conn.execute(
                "ALTER TABLE parts ADD COLUMN note TEXT NOT NULL DEFAULT ''"
            )
        for name in ("lcsc", "dielectric", "tolerance", "link"):
            if name not in part_columns:
                self.conn.execute(
                    f"ALTER TABLE parts ADD COLUMN {name} TEXT NOT NULL DEFAULT ''"
                )
        pending_columns = {
            r[1] for r in self.conn.execute("PRAGMA table_info(pending_parts)")
        }
        if "qty" not in pending_columns:
            self.conn.execute("ALTER TABLE pending_parts ADD COLUMN qty REAL")
        if "batch_id" not in pending_columns:
            self.conn.execute(
                "ALTER TABLE pending_parts ADD COLUMN batch_id INTEGER NOT NULL DEFAULT 0"
            )
        orphan = self.conn.execute(
            "SELECT COUNT(*) FROM pending_parts WHERE batch_id IS NULL OR batch_id=0"
        ).fetchone()[0]
        if orphan:
            row = self.conn.execute(
                "SELECT id FROM pending_batches WHERE name='历史数据'"
            ).fetchone()
            if row is None:
                cur = self.conn.execute(
                    "INSERT INTO pending_batches(name, created_at, source)"
                    " VALUES(?,?,?)",
                    (
                        "历史数据",
                        datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "历史数据",
                    ),
                )
                batch_id = int(cur.lastrowid)
            else:
                batch_id = int(row["id"])
            self.conn.execute(
                "UPDATE pending_parts SET batch_id=? WHERE batch_id IS NULL OR batch_id=0",
                (batch_id,),
            )
        log_columns = {
            r[1] for r in self.conn.execute("PRAGMA table_info(stock_log)")
        }
        for name in ("before_json", "after_json"):
            if name not in log_columns:
                self.conn.execute(
                    f"ALTER TABLE stock_log ADD COLUMN {name} TEXT NOT NULL DEFAULT ''"
                )
        for name in ("op_id", "device"):
            if name not in log_columns:
                self.conn.execute(
                    f"ALTER TABLE stock_log ADD COLUMN {name} TEXT NOT NULL DEFAULT ''"
                )
        board_columns = {
            r[1] for r in self.conn.execute("PRAGMA table_info(bom_boards)")
        }
        if "image" not in board_columns:
            # 板图（焊接辅助抓下来的缩略图）；老库补一列，纯 BOM 档案留空
            self.conn.execute("ALTER TABLE bom_boards ADD COLUMN image BLOB")
        for name, ddl in (
            ("uid", "TEXT NOT NULL DEFAULT ''"),
            ("image_sha1", "TEXT NOT NULL DEFAULT ''"),
            # 附件（立创 Html / BOM / 制版 / 坐标）：角色 → {sha1, name, bytes, added}
            ("files_json", "TEXT NOT NULL DEFAULT '{}'"),
            # 装配进度（首页四步打勾 / 装配完成时间），跟着板子档案进同步
            ("assembly_json", "TEXT NOT NULL DEFAULT '{}'"),
        ):
            if name not in board_columns:
                self.conn.execute(f"ALTER TABLE bom_boards ADD COLUMN {name} {ddl}")
        self.conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_bom_boards_uid"
            " ON bom_boards(uid) WHERE uid<>''"
        )
        self.conn.commit()

        # ops 追加日志：设备标识 + 老库迁移（uid 回填、已有行转 adopt op）
        self._pending_slots: dict[tuple[int, int, int], list[tuple[str, str]]] = {}
        self._init_meta()
        self._ensure_schema_v2()

    # ---------------- 盒子 ----------------
    def boxes(self) -> list[Box]:
        rows = self.conn.execute(
            "SELECT * FROM boxes ORDER BY name COLLATE NOCASE"
        ).fetchall()
        return [Box(**dict(r)) for r in rows]

    def box(self, box_id: int) -> Box | None:
        r = self.conn.execute("SELECT * FROM boxes WHERE id=?", (box_id,)).fetchone()
        return Box(**dict(r)) if r else None

    def add_box(
        self,
        name: str,
        rows: int,
        cols: int,
        note: str = "",
        blocks: int = 1,
        cell_w: float = 25.0,
        cell_h: float = 22.0,
        storage_type: str = "散料",
    ) -> int:
        name = name.strip()
        if not name:
            raise ValueError("盒子名称不能为空")
        if not (1 <= rows <= 40 and 1 <= cols <= 40):
            raise ValueError("行列数需在 1~40 之间")
        if not (1 <= blocks <= 4) or cols % blocks:
            raise ValueError("分区数必须能整除列数")
        if not (0 < cell_w <= 500 and 0 < cell_h <= 500):
            raise ValueError("格子尺寸需在 0~500 mm 之间")
        if storage_type not in BOX_STORAGE_TYPES:
            raise ValueError("存储方式必须是散料、编带或飞达")
        uid = uuid4().hex
        try:
            cur = self.conn.execute(
                "INSERT INTO boxes(name, rows, cols, blocks, note, cell_w, cell_h, uid,"
                " storage_type) VALUES(?,?,?,?,?,?,?,?,?)",
                (name, rows, cols, blocks, note.strip(), cell_w, cell_h, uid, storage_type),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"盒子名称「{name}」已存在") from exc
        box_id = int(cur.lastrowid)
        box = self.box(box_id)
        if box is not None:
            self._record_ops(
                "新建盒子",
                [
                    OpChange(
                        "boxes",
                        {"uid": uid},
                        "",
                        MISSING,
                        {field: getattr(box, field) for field in BOX_FIELDS},
                        "create",
                    )
                ],
            )
        self._commit()
        return box_id

    def update_box(
        self,
        box_id: int,
        name: str,
        rows: int,
        cols: int,
        note: str = "",
        blocks: int = 1,
        cell_w: float = 25.0,
        cell_h: float = 22.0,
        storage_type: str | None = None,
    ) -> None:
        name = name.strip()
        if not name:
            raise ValueError("盒子名称不能为空")
        if not (1 <= blocks <= 4) or cols % blocks:
            raise ValueError("分区数必须能整除列数")
        if not (0 < cell_w <= 500 and 0 < cell_h <= 500):
            raise ValueError("格子尺寸需在 0~500 mm 之间")
        old = self.box(box_id)
        if old is None:
            raise ValueError("盒子不存在")
        storage_type = old.storage_type if storage_type is None else storage_type
        if storage_type not in BOX_STORAGE_TYPES:
            raise ValueError("存储方式必须是散料、编带或飞达")
        try:
            self.conn.execute(
                "UPDATE boxes SET name=?, rows=?, cols=?, blocks=?, note=?,"
                " cell_w=?, cell_h=?, storage_type=? WHERE id=?",
                (name, rows, cols, blocks, note.strip(), cell_w, cell_h, storage_type, box_id),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"盒子名称「{name}」已存在") from exc
        after = self.box(box_id)
        changes: list[OpChange] = []
        if after is not None:
            for field_name in (
                "name", "rows", "cols", "blocks", "note", "cell_w", "cell_h",
                "storage_type",
            ):
                before_value, after_value = getattr(old, field_name), getattr(after, field_name)
                if not same_value(before_value, after_value):
                    changes.append(
                        OpChange(
                            "boxes", {"uid": old.uid}, field_name, before_value, after_value
                        )
                    )
        # 缩小尺寸时丢掉越界格位，避免数据藏在看不见的地方。
        # 这些 DELETE 以前是静默的，必须补 op，否则另一台设备的格子永远不消失。
        if rows < old.rows or cols < old.cols:
            victims = self.conn.execute(
                "SELECT * FROM slots WHERE box_id=? AND (row>=? OR col>=?)",
                (box_id, rows, cols),
            ).fetchall()
            for victim in victims:
                changes.append(
                    OpChange(
                        "slots",
                        {"box": old.uid, "row": victim["row"], "col": victim["col"]},
                        "",
                        {field_name: victim[field_name] for field_name in SLOT_FIELDS},
                        MISSING,
                        "del",
                    )
                )
        self._record_ops("编辑盒子信息", changes)
        if rows < old.rows or cols < old.cols:
            self.conn.execute(
                "DELETE FROM slots WHERE box_id=? AND (row>=? OR col>=?)",
                (box_id, rows, cols),
            )
        self._commit()

    def delete_box(self, box_id: int) -> None:
        box = self.box(box_id)
        if box is None:
            self._commit()
            return
        # FK 级联删格位是静默的；先把每一格记成 del op
        changes: list[OpChange] = []
        for r in self.conn.execute(
            "SELECT * FROM slots WHERE box_id=? ORDER BY row, col", (box_id,)
        ):
            changes.append(
                OpChange(
                    "slots",
                    {"box": box.uid, "row": r["row"], "col": r["col"]},
                    "",
                    {field_name: r[field_name] for field_name in SLOT_FIELDS},
                    MISSING,
                    "del",
                )
            )
        changes.append(
            OpChange(
                "boxes",
                {"uid": box.uid},
                "",
                {field_name: getattr(box, field_name) for field_name in BOX_FIELDS},
                MISSING,
                "del",
            )
        )
        self._record_ops("删除盒子", changes)
        self.conn.execute("DELETE FROM boxes WHERE id=?", (box_id,))
        self._commit()

    def set_box_photo(self, box_id: int, photo: str | None) -> None:
        old = self.box(box_id)
        self.conn.execute("UPDATE boxes SET photo=? WHERE id=?", (photo, box_id))
        if old is not None and not same_value(old.photo, photo):
            self._record_ops(
                "更换照片",
                [OpChange("boxes", {"uid": old.uid}, "photo", old.photo, photo)],
            )
        self._commit()

    def set_box_rect(self, box_id: int, rect: Sequence[float]) -> None:
        text = ",".join(f"{float(v):.5f}" for v in rect)
        old = self.box(box_id)
        self.conn.execute("UPDATE boxes SET rect=? WHERE id=?", (text, box_id))
        if old is not None and not same_value(old.rect, text):
            self._record_ops(
                "校正盒子",
                [OpChange("boxes", {"uid": old.uid}, "rect", old.rect, text)],
            )
        self._commit()

    def set_box_quad(self, box_id: int, quad: Sequence[Sequence[float]] | None) -> None:
        if quad is None:
            text = ""
        else:
            flat = [float(v) for point in quad for v in point]
            if len(flat) != 8:
                raise ValueError("四角坐标必须是 4 个点")
            text = ",".join(f"{v:.5f}" for v in flat)
        old = self.box(box_id)
        self.conn.execute("UPDATE boxes SET quad=? WHERE id=?", (text, box_id))
        if old is not None and not same_value(old.quad, text):
            self._record_ops(
                "校正四角",
                [OpChange("boxes", {"uid": old.uid}, "quad", old.quad, text)],
            )
        self._commit()

    def photo_path(self, box: Box) -> Path | None:
        if not box.photo:
            return None
        p = Path(box.photo)
        if not p.is_absolute():
            p = self.base_dir / p
        return p if p.exists() else None

    # ---------------- 物料 ----------------
    def upsert_part(
        self,
        pn: str,
        name: str = "",
        spec: str = "",
        unit: str = "",
        voltage: str = "",
        note: str = "",
        lcsc: str = "",
        dielectric: str = "",
        tolerance: str = "",
        link: str = "",
    ) -> None:
        pn = pn.strip()
        if not pn:
            return
        before = self.part(pn)
        self.conn.execute(
            """INSERT INTO parts(
                   pn, name, spec, unit, voltage, note,
                   lcsc, dielectric, tolerance, link
               ) VALUES(?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(pn) DO UPDATE SET
                 name=excluded.name,
                 spec=CASE WHEN excluded.spec<>'' THEN excluded.spec ELSE parts.spec END,
                 unit=excluded.unit,
                 voltage=CASE WHEN excluded.voltage<>'' THEN excluded.voltage
                              ELSE parts.voltage END,
                 note=CASE WHEN excluded.note<>'' THEN excluded.note ELSE parts.note END,
                 lcsc=CASE WHEN excluded.lcsc<>'' THEN excluded.lcsc ELSE parts.lcsc END,
                 dielectric=CASE WHEN excluded.dielectric<>'' THEN excluded.dielectric
                                 ELSE parts.dielectric END,
                 tolerance=CASE WHEN excluded.tolerance<>'' THEN excluded.tolerance
                                ELSE parts.tolerance END,
                 link=CASE WHEN excluded.link<>'' THEN excluded.link ELSE parts.link END""",
            (
                pn,
                name.strip(),
                spec.strip(),
                unit.strip(),
                voltage.strip(),
                note.strip(),
                lcsc.strip(),
                dielectric.strip(),
                tolerance.strip(),
                link.strip(),
            ),
        )
        self._record_part_diff("补全料号", pn, before, self.part(pn))
        self._commit()

    def save_part_meta(
        self,
        pn: str,
        name: str = "",
        spec: str = "",
        voltage: str = "",
        note: str = "",
        lcsc: str = "",
        dielectric: str = "",
        tolerance: str = "",
        link: str = "",
    ) -> None:
        """待入库页编辑用：空值也覆盖，能清掉错误信息。"""
        pn = pn.strip()
        if not pn:
            return
        before = self.part(pn)
        unit = (before or {}).get("unit", "")
        self.conn.execute(
            """INSERT INTO parts(
                   pn, name, spec, unit, voltage, note,
                   lcsc, dielectric, tolerance, link
               ) VALUES(?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(pn) DO UPDATE SET
                 name=excluded.name,
                 spec=excluded.spec,
                 unit=parts.unit,
                 voltage=excluded.voltage,
                 note=excluded.note,
                 lcsc=excluded.lcsc,
                 dielectric=excluded.dielectric,
                 tolerance=excluded.tolerance,
                 link=excluded.link""",
            (
                pn,
                name.strip(),
                spec.strip(),
                unit.strip(),
                voltage.strip(),
                note.strip(),
                lcsc.strip(),
                dielectric.strip(),
                tolerance.strip(),
                link.strip(),
            ),
        )
        self._record_part_diff("编辑料号档案", pn, before, self.part(pn))
        self._commit()

    def set_part_lcsc(self, pn: str, lcsc: str) -> None:
        """只改立创编号，保留名称/单位/封装等其它档案字段。

        ``upsert_part`` 会把 name/unit 一起覆盖成空，采购单补编号时不能用它。
        """
        pn = pn.strip()
        if not pn:
            return
        lcsc = lcsc.strip().upper()
        before = self.part(pn)
        if before is None and not lcsc:
            return
        if before is None:
            self.conn.execute(
                "INSERT INTO parts(pn, lcsc) VALUES(?,?)", (pn, lcsc)
            )
        else:
            self.conn.execute(
                "UPDATE parts SET lcsc=? WHERE pn=?", (lcsc, pn)
            )
        self._record_part_diff("补全料号", pn, before, self.part(pn))
        self._commit()

    def set_part_name(self, pn: str, name: str) -> None:
        """只改名称/类型（BOM 页双击改类型用），其它档案字段保持不动。"""
        pn = pn.strip()
        if not pn:
            return
        before = self.part(pn)
        value = name.strip()
        if before is None:
            self.conn.execute("INSERT INTO parts(pn, name) VALUES(?,?)", (pn, value))
        else:
            self.conn.execute("UPDATE parts SET name=? WHERE pn=?", (value, pn))
        self._record_part_diff("改料号名称", pn, before, self.part(pn))
        self._commit()

    def part(self, pn: str) -> dict | None:
        r = self.conn.execute("SELECT * FROM parts WHERE pn=?", (pn.strip(),)).fetchone()
        return dict(r) if r else None

    def part_map(self) -> dict[str, dict]:
        rows = self.conn.execute("SELECT * FROM parts").fetchall()
        return {r["pn"]: dict(r) for r in rows}

    def parts(self) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM parts ORDER BY pn COLLATE NOCASE").fetchall()
        return [dict(r) for r in rows]

    # ---------------- 格位 ----------------
    def slots(self, box_id: int) -> dict[tuple[int, int], Slot]:
        rows = self.conn.execute(
            """SELECT s.box_id, b.name AS box, b.cols, b.blocks, s.row, s.col, s.pn, s.qty, s.note, s.voltage,
                      COALESCE(p.name,'') AS name, COALESCE(p.unit,'') AS unit,
                      COALESCE(p.lcsc,'') AS lcsc,
                      COALESCE(s.spec,'') AS spec
               FROM slots s
               JOIN boxes b ON b.id = s.box_id
               LEFT JOIN parts p ON p.pn = s.pn
               WHERE s.box_id=? AND s.pn IS NOT NULL AND s.pn<>''""",
            (box_id,),
        ).fetchall()
        return {(r["row"], r["col"]): _slot_from_row(r) for r in rows}

    def set_slot(
        self,
        box_id: int,
        row: int,
        col: int,
        pn: str,
        qty: float | None,
        note: str = "",
        spec: str = "",
        voltage: str = "",
    ) -> None:
        pn = pn.strip()
        if not pn:
            self.clear_slot(box_id, row, col)
            return
        value = None if qty is None else float(qty)
        self._write_slot(
            box_id,
            row,
            col,
            {
                "pn": pn,
                "qty": value,
                "note": note.strip(),
                "spec": spec.strip(),
                "voltage": voltage.strip(),
            },
            "编辑格位",
        )
        self._commit()

    def adjust_slot_qtys(self, changes: list[tuple[int, int, int, float]]) -> None:
        """批量加减格位数量；允许扣成负数。写 delta op（并发两笔都能生效）。"""
        if not changes:
            return
        ops: list[OpChange] = []
        spans: list[tuple[tuple[int, int, int], int, int]] = []
        for box_id, row, col, delta in changes:
            before = self._slot_row(box_id, row, col)
            box = self.box(int(box_id))
            if before is None or box is None:
                continue
            base = 0.0 if before["qty"] is None else before["qty"]
            new_qty = base + float(delta)
            self.conn.execute(
                "UPDATE slots SET qty=? WHERE box_id=? AND row=? AND col=?",
                (new_qty, int(box_id), int(row), int(col)),
            )
            key = {"box": box.uid, "row": int(row), "col": int(col)}
            start = len(ops)
            ops.append(
                OpChange("slots", key, "qty", before["qty"], new_qty, "delta", float(delta))
            )
            spans.append(((int(box_id), int(row), int(col)), start, len(ops)))
        batch, op_ids = self._record_ops("调整数量", ops)
        for cell, start, end in spans:
            self._pending_slots[cell] = [(op_ids[i], "qty") for i in range(start, end)]
        self._commit()

    def set_slot_qtys(
        self, changes: list[tuple[int, int, int, float | None]], action: str = ""
    ) -> None:
        """批量设置格位数量；None 表示数量未知。action 非空时记入库存变动。"""
        if not changes:
            return
        logged: list[tuple[int, int, int, dict | None, dict | None]] = []
        cells: list[tuple[int, int, int, dict | None, dict | None]] = []
        for box_id, row, col, qty in changes:
            value = None if qty is None else float(qty)
            before = self.slot_state(box_id, row, col)
            raw = self._slot_row(box_id, row, col)
            self.conn.execute(
                "UPDATE slots SET qty=? WHERE box_id=? AND row=? AND col=?",
                (value, int(box_id), int(row), int(col)),
            )
            if raw is not None:
                cells.append(
                    (int(box_id), int(row), int(col), raw, {**raw, "qty": value})
                )
            if before is not None:
                logged.append(
                    (int(box_id), int(row), int(col), before, {**before, "qty": value})
                )
        self._record_slot_changes(action or "修改数量", cells)
        self._commit()
        if action:
            self.log_stock(action, logged)

    def clear_slot(self, box_id: int, row: int, col: int) -> None:
        self._write_slot(box_id, row, col, None, "删除格位")
        self._commit()

    def clear_box(self, box_id: int) -> None:
        rows = self.conn.execute(
            "SELECT * FROM slots WHERE box_id=? ORDER BY row, col", (box_id,)
        ).fetchall()
        if not rows:
            self._commit()
            return
        self._record_slot_changes(
            "清空盒子",
            [
                (
                    int(box_id),
                    r["row"],
                    r["col"],
                    {field_name: r[field_name] for field_name in SLOT_FIELDS},
                    None,
                )
                for r in rows
            ],
        )
        self.conn.execute("DELETE FROM slots WHERE box_id=?", (box_id,))
        self._commit()

    def search(self, keyword: str = "") -> list[Slot]:
        kw = keyword.strip()
        sql = """SELECT s.box_id, b.name AS box, b.cols, b.blocks, s.row, s.col, s.pn, s.qty, s.note, s.voltage,
                        COALESCE(p.name,'') AS name, COALESCE(p.unit,'') AS unit,
                        COALESCE(p.lcsc,'') AS lcsc,
                        COALESCE(s.spec,'') AS spec
                 FROM slots s
                 JOIN boxes b ON b.id = s.box_id
                 LEFT JOIN parts p ON p.pn = s.pn
                 WHERE s.pn IS NOT NULL AND s.pn<>''"""
        args: list = []
        if kw:
            like = f"%{kw}%"
            sql += " AND (s.pn LIKE ? OR p.name LIKE ? OR b.name LIKE ? OR s.note LIKE ?)"
            args = [like] * 4
        sql += " ORDER BY b.name COLLATE NOCASE, s.row, s.col"
        return [_slot_from_row(r) for r in self.conn.execute(sql, args).fetchall()]

    def stock_map(self) -> dict[str, float]:
        rows = self.conn.execute(
            """SELECT pn, SUM(qty) AS qty FROM slots
               WHERE pn IS NOT NULL AND pn<>'' AND qty IS NOT NULL GROUP BY pn"""
        ).fetchall()
        return {r["pn"]: float(r["qty"] or 0) for r in rows}

    def uncounted_set(self) -> set[str]:
        rows = self.conn.execute(
            """SELECT DISTINCT pn FROM slots
               WHERE pn IS NOT NULL AND pn<>'' AND qty IS NULL"""
        ).fetchall()
        return {r["pn"] for r in rows}

    def locations(self, pn: str) -> list[Slot]:
        rows = self.conn.execute(
            """SELECT s.box_id, b.name AS box, b.cols, b.blocks, s.row, s.col, s.pn, s.qty, s.note, s.voltage,
                      COALESCE(p.name,'') AS name, COALESCE(p.unit,'') AS unit,
                      COALESCE(p.lcsc,'') AS lcsc,
                      COALESCE(s.spec,'') AS spec
               FROM slots s
               JOIN boxes b ON b.id = s.box_id
               LEFT JOIN parts p ON p.pn = s.pn
               WHERE s.pn=?
               ORDER BY b.name COLLATE NOCASE, s.row, s.col""",
            (pn.strip(),),
        ).fetchall()
        return [_slot_from_row(r) for r in rows]

    def locations_map(self) -> dict[str, list[Slot]]:
        result: dict[str, list[Slot]] = {}
        for slot in self.search():
            result.setdefault(slot.pn, []).append(slot)
        return result

    # ---------------- BOM ----------------
    def add_bom_rows(self, rows: Iterable[tuple[str, str, float]], replace: bool = False) -> int:
        count = 0
        existing = {
            (r["parent"], r["child"]): float(r["qty"])
            for r in self.conn.execute("SELECT parent, child, qty FROM bom")
        }
        changes: list[OpChange] = []
        if replace:
            for (parent, child), old_qty in existing.items():
                changes.append(
                    OpChange(
                        "bom",
                        {"parent": parent, "child": child},
                        "",
                        {"qty": old_qty},
                        MISSING,
                        "del",
                    )
                )
            self.conn.execute("DELETE FROM bom")
            existing = {}
        for parent, child, qty in rows:
            parent, child = parent.strip(), child.strip()
            if not parent or not child:
                continue
            value = max(0.0, float(qty))
            self.conn.execute(
                """INSERT INTO bom(parent, child, qty) VALUES(?,?,?)
                   ON CONFLICT(parent,child) DO UPDATE SET qty=excluded.qty""",
                (parent, child, value),
            )
            key = {"parent": parent, "child": child}
            if (parent, child) not in existing:
                changes.append(
                    OpChange("bom", key, "", MISSING, {"qty": value}, "create")
                )
            elif not same_value(existing[(parent, child)], value):
                changes.append(
                    OpChange("bom", key, "qty", existing[(parent, child)], value)
                )
            existing[(parent, child)] = value
            count += 1
        self._record_ops("替换 BOM" if replace else "导入 BOM", changes)
        self._commit()
        return count

    def replace_bom_child(self, old_child: str, new_child: str) -> float:
        """把所有 BOM 里的 old_child 换成 new_child，用量原样保留。

        同一块板子已经有 new_child 时数量相加、删掉旧行（表上
        UNIQUE(parent, child) 不允许两行同名子件）。返回合并后的用量。
        """
        old_child = old_child.strip()
        new_child = new_child.strip()
        if not old_child or not new_child or old_child == new_child:
            return 0.0
        rows = self.conn.execute(
            "SELECT parent, qty FROM bom WHERE child=? ORDER BY id", (old_child,)
        ).fetchall()
        if not rows:
            return 0.0
        changes: list[OpChange] = []
        total = 0.0
        for r in rows:
            parent = r["parent"]
            qty = float(r["qty"])
            existing = self.conn.execute(
                "SELECT qty FROM bom WHERE parent=? AND child=?", (parent, new_child)
            ).fetchone()
            if existing is None:
                self.conn.execute(
                    "UPDATE bom SET child=? WHERE parent=? AND child=?",
                    (new_child, parent, old_child),
                )
                changes.append(
                    OpChange(
                        "bom",
                        {"parent": parent, "child": old_child},
                        "child",
                        old_child,
                        new_child,
                    )
                )
                total += qty
            else:
                merged = float(existing["qty"]) + qty
                self.conn.execute(
                    "DELETE FROM bom WHERE parent=? AND child=?", (parent, old_child)
                )
                self.conn.execute(
                    "UPDATE bom SET qty=? WHERE parent=? AND child=?",
                    (merged, parent, new_child),
                )
                changes.append(
                    OpChange(
                        "bom",
                        {"parent": parent, "child": new_child},
                        "qty",
                        float(existing["qty"]),
                        merged,
                    )
                )
                total += merged
        self._record_ops("替换 BOM 物料", changes)
        self._commit()
        return round(total, 6)

    def clear_bom(self) -> None:
        changes = [
            OpChange(
                "bom",
                {"parent": r["parent"], "child": r["child"]},
                "",
                {"qty": float(r["qty"])},
                MISSING,
                "del",
            )
            for r in self.conn.execute("SELECT parent, child, qty FROM bom ORDER BY id")
        ]
        self.conn.execute("DELETE FROM bom")
        self._record_ops("清空 BOM", changes)
        self._commit()

    def bom_count(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM bom").fetchone()[0])

    def bom_children(self) -> dict[str, list[tuple[str, float]]]:
        result: dict[str, list[tuple[str, float]]] = {}
        for r in self.conn.execute("SELECT parent, child, qty FROM bom ORDER BY id"):
            result.setdefault(r["parent"], []).append((r["child"], float(r["qty"])))
        return result

    def bom_parents(self) -> list[str]:
        rows = self.conn.execute(
            "SELECT DISTINCT parent FROM bom ORDER BY parent COLLATE NOCASE"
        ).fetchall()
        return [r["parent"] for r in rows]

    # ---------------- BOM 档案（多份板子） ----------------
    @staticmethod
    def _board_row(row: object) -> dict:
        """档案行统一成 dict：分析用 parent/child/qty，焊接用 refs/value/model。"""
        if isinstance(row, dict):
            item = dict(row)
            item['parent'] = str(item.get('parent') or '')
            item['child'] = str(item.get('child') or '')
            try:
                item['qty'] = float(item.get('qty') or 0)
            except (TypeError, ValueError):
                item['qty'] = 0.0
            refs = item.get('refs')
            item['refs'] = [str(ref) for ref in refs] if isinstance(refs, list) else []
            for name in ('value', 'model', 'footprint', 'name'):
                item[name] = str(item.get(name) or '')
            return item
        parent, child, qty = row  # type: ignore[misc]
        return {
            'parent': str(parent),
            'child': str(child),
            'qty': float(qty),
            'refs': [],
            'value': '',
            'model': '',
            'footprint': '',
            'name': '',
        }

    # 板子库的列（查询与重放共用一份，避免两处漏字段）
    _BOARD_COLUMNS = (
        'id, uid, name, created_at, root, source, kind,'
        ' json_array_length(rows_json) AS rows,'
        ' ((image IS NOT NULL AND length(image) > 0) OR image_sha1<>\'\') AS has_image,'
        ' image_sha1, files_json, assembly_json'
    )

    def _board_payload(self, board_id: int) -> dict:
        """整份档案的可同步快照（不含图片字节，只带 sha1）。"""
        row = self.conn.execute(
            'SELECT name, created_at, root, source, kind, rows_json, image_sha1,'
            ' files_json, assembly_json FROM bom_boards WHERE id=?',
            (int(board_id),),
        ).fetchone()
        if row is None:
            return {}
        return {
            'name': row['name'],
            'created_at': row['created_at'],
            'root': row['root'] or '',
            'source': row['source'] or '',
            'kind': row['kind'] if row['kind'] in ('weld', 'fab') else 'bom',
            'rows_json': row['rows_json'] or '[]',
            'image': row['image_sha1'] or '',
            'files': self.files_from_json(row['files_json'] or '{}'),
            'assembly': self.assembly_from_text(row['assembly_json'] or '{}'),
        }

    def _record_board_diff(
        self,
        action: str,
        board_id: int,
        before: dict | None,
        after: dict | None,
        *,
        uid: str = '',
    ) -> None:
        """板子档案按整份快照记 op（板子很少，不必逐字段）。"""
        if after is None:
            if before:
                self._record_ops(
                    action,
                    [
                        OpChange(
                            'boards',
                            {'uid': uid},
                            '',
                            dict(before),
                            MISSING,
                            'del',
                        )
                    ],
                )
            return
        if before is None:
            self._record_ops(
                action,
                [OpChange('boards', {'uid': uid}, '', MISSING, dict(after), 'create')],
            )
            return
        changes = [
            OpChange('boards', {'uid': uid}, '', dict(before), dict(after), 'set')
            for _ in (0,)
            if dict(before) != dict(after)
        ]
        self._record_ops(action, changes)

    def _store_board_image(self, data: bytes | None) -> str:
        """板图入库（内容寻址）：返回 sha1；空字节返回空串。"""
        if not data:
            return ''
        sha1 = hashlib.sha1(data).hexdigest()
        self.conn.execute(
            'INSERT OR IGNORE INTO bom_board_images(sha1, bytes, data) VALUES(?,?,?)',
            (sha1, len(data), data),
        )
        return sha1

    def add_bom_board(
        self,
        name: str,
        rows: Iterable[object],
        root: str = '',
        source: str = '',
        kind: str = 'bom',
        created_at: str | None = None,
        image: bytes | None = None,
    ) -> int:
        """把一份 BOM 存进档案库；名字允许重复，时间用来区分。"""
        items = [self._board_row(row) for row in rows]
        board_kind = kind if kind in ('weld', 'fab') else 'bom'
        if not items and board_kind != 'fab':
            raise ValueError('BOM 是空的，没法存档案')
        title = (name or '').strip() or '未命名 BOM'
        stamp = created_at or datetime.now().strftime('%Y-%m-%d %H:%M')
        uid = uuid4().hex
        sha1 = self._store_board_image(image)
        cur = self.conn.execute(
            'INSERT INTO bom_boards'
            ' (name, created_at, root, source, kind, rows_json, image, uid, image_sha1)'
            ' VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (
                title,
                stamp,
                (root or '').strip(),
                source or '',
                board_kind,
                json.dumps(items, ensure_ascii=False),
                image or None,
                uid,
                sha1,
            ),
        )
        board_id = int(cur.lastrowid or 0)
        self._record_board_diff(
            '存板子档案', board_id, None, self._board_payload(board_id), uid=uid
        )
        self._commit()
        return board_id

    def bom_boards(self, search: str = '', kind: str = '') -> list[BomBoard]:
        sql = f'SELECT {self._BOARD_COLUMNS} FROM bom_boards'
        where: list[str] = []
        args: list[str] = []
        keyword = search.strip()
        if keyword:
            where.append(
                '(name LIKE ? OR root LIKE ? OR source LIKE ? OR created_at LIKE ?)'
            )
            args += [f'%{keyword}%'] * 4
        if kind:
            where.append('kind = ?')
            args.append(kind)
        if where:
            sql += ' WHERE ' + ' AND '.join(where)
        sql += ' ORDER BY created_at DESC, id DESC'
        rows = self.conn.execute(sql, tuple(args)).fetchall()
        return [self._board_from_row(r) for r in rows]

    @staticmethod
    def _board_from_row(r: sqlite3.Row) -> BomBoard:
        keys = r.keys()
        return BomBoard(
            id=int(r['id']),
            name=r['name'],
            created_at=r['created_at'],
            root=r['root'] or '',
            source=r['source'] or '',
            kind=r['kind'] or 'bom',
            rows=int(r['rows'] or 0),
            has_image=bool(r['has_image']),
            uid=(r['uid'] or '') if 'uid' in keys else '',
            image_sha1=(r['image_sha1'] or '') if 'image_sha1' in keys else '',
            files=Store.files_from_json(
                (r['files_json'] or '{}') if 'files_json' in keys else '{}'
            ),
            assembly=Store.assembly_from_text(
                (r['assembly_json'] or '{}') if 'assembly_json' in keys else '{}'
            ),
        )

    def bom_board(self, board_id: int) -> BomBoard | None:
        row = self.conn.execute(
            f'SELECT {self._BOARD_COLUMNS} FROM bom_boards WHERE id=?',
            (int(board_id),),
        ).fetchone()
        return self._board_from_row(row) if row is not None else None

    def bom_board_by_uid(self, uid: str) -> BomBoard | None:
        """同步重放/手机端按 uid 找档案（自增 id 不进 op）。"""
        if not uid:
            return None
        row = self.conn.execute(
            f'SELECT {self._BOARD_COLUMNS} FROM bom_boards WHERE uid=?',
            (str(uid),),
        ).fetchone()
        return self._board_from_row(row) if row is not None else None

    def bom_board_image(self, board_id: int) -> bytes | None:
        """库里的板图（PNG）；没有图（还没截到 / 纯 BOM 档案）就返回 None。"""
        row = self.conn.execute(
            'SELECT image, image_sha1 FROM bom_boards WHERE id=?', (int(board_id),)
        ).fetchone()
        if row is None:
            return None
        data = bytes(row['image']) if row['image'] is not None else b''
        if not data and row['image_sha1']:
            # 板图是从别的设备同步来的：字节在内容寻址表里
            cached = self.conn.execute(
                'SELECT data FROM bom_board_images WHERE sha1=?', (row['image_sha1'],)
            ).fetchone()
            if cached is not None:
                data = bytes(cached['data'])
        return data or None

    def board_image_bytes(self, sha1: str) -> bytes | None:
        """内容寻址的板图字节；没有就 None（照片通道还没补齐时就是这种）。"""
        if not sha1:
            return None
        row = self.conn.execute(
            'SELECT data FROM bom_board_images WHERE sha1=?', (str(sha1),)
        ).fetchone()
        return bytes(row['data']) if row is not None and row['data'] else None

    def cache_board_image(self, sha1: str, data: bytes) -> None:
        """从同步盘补回来的板图字节入内容寻址表；不动档案、不记 op。"""
        if not data or not sha1:
            return
        self.conn.execute(
            'INSERT OR IGNORE INTO bom_board_images(sha1, bytes, data) VALUES(?,?,?)',
            (str(sha1), len(data), data),
        )
        self.conn.commit()

    def missing_board_images(self) -> dict[str, str]:
        """本机缺字节、只有 sha1 的板图：{sha1: 所在 board uid}（同步时据此补齐）。"""
        out: dict[str, str] = {}
        for row in self.conn.execute(
            'SELECT uid, image_sha1 FROM bom_boards'
            " WHERE image_sha1<>'' AND (image IS NULL OR length(image)=0)"
        ):
            out[str(row['image_sha1'])] = str(row['uid'])
        return out

    def set_bom_board_image(self, board_id: int, data: bytes | None) -> None:
        """写/清板图（焊接辅助抓到 3D 画布后调用）；空字节等于抹掉。"""
        board = self.bom_board(board_id)
        before = self._board_payload(board_id)
        sha1 = self._store_board_image(data)
        self.conn.execute(
            'UPDATE bom_boards SET image=?, image_sha1=? WHERE id=?',
            (data or None, sha1, int(board_id)),
        )
        after = self._board_payload(board_id)
        self._record_board_diff(
            '更新板图', board_id, before, after, uid=(board.uid if board else '')
        )
        self._commit()

    def set_bom_board_rows(
        self, board_id: int, rows: Iterable[object], root: str = ''
    ) -> int:
        """整份换掉档案里的行（上传/替换 BOM 时用），返回写入行数。

        名字、时间、附件都不动：换的是「这块板要焊什么」。
        """
        items = [self._board_row(row) for row in rows]
        board = self.bom_board(board_id)
        before = self._board_payload(board_id)
        self.conn.execute(
            'UPDATE bom_boards SET rows_json=?, root=? WHERE id=?',
            (
                json.dumps(items, ensure_ascii=False),
                (root or '').strip() or (before.get('root') or ''),
                int(board_id),
            ),
        )
        after = self._board_payload(board_id)
        if before != after:
            self._record_board_diff(
                '更新板子 BOM', board_id, before, after, uid=(board.uid if board else '')
            )
        self._commit()
        return len(items)

    def bom_board_file(self, board_id: int, role: str) -> tuple[str, bytes, str] | None:
        """档案附件（立创 Html / BOM / 制版 / 坐标）：返回 (文件名, 字节, sha1)。"""
        record = self.bom_board_files(board_id).get(str(role or ''))
        if not record:
            return None
        sha1 = str(record.get('sha1') or '')
        data = self.board_image_bytes(sha1)
        if not data:
            return None
        return str(record.get('name') or ''), data, sha1

    def bom_board_files(self, board_id: int) -> dict[str, dict]:
        """档案记着的附件（角色 → {sha1, name, bytes, added}），不含字节。"""
        row = self.conn.execute(
            'SELECT files_json FROM bom_boards WHERE id=?', (int(board_id),)
        ).fetchone()
        if row is None:
            return {}
        return self.files_from_json(row['files_json'])

    @staticmethod
    def files_from_json(text: str) -> dict[str, dict]:
        try:
            data = json.loads(text or '{}')
        except json.JSONDecodeError:
            return {}
        if not isinstance(data, dict):
            return {}
        out: dict[str, dict] = {}
        for role, record in data.items():
            if not isinstance(role, str) or not isinstance(record, dict):
                continue
            sha1 = str(record.get('sha1') or '').strip()
            if not sha1:
                continue
            out[role] = {
                'sha1': sha1,
                'name': str(record.get('name') or ''),
                'bytes': int(record.get('bytes') or 0),
                'added': str(record.get('added') or ''),
            }
        return out

    def set_bom_board_file(
        self, board_id: int, role: str, name: str, data: bytes | None
    ) -> str:
        """写/替换/删掉一份附件；返回 sha1（删掉返回空串）。

        ``data`` 为 None 或空字节等于删掉这个角色。内容按 sha1 存在内容寻址
        表里，和板图共用一条同步通道。
        """
        board = self.bom_board(board_id)
        before = self._board_payload(board_id)
        files = self.bom_board_files(board_id)
        key = str(role or '')
        if not key:
            return ''
        if data:
            sha1 = self._store_board_image(data)
            files[key] = {
                'sha1': sha1,
                'name': str(name or ''),
                'bytes': len(data),
                'added': datetime.now().strftime('%Y-%m-%d %H:%M'),
            }
        else:
            files.pop(key, None)
            sha1 = ''
        self.conn.execute(
            'UPDATE bom_boards SET files_json=? WHERE id=?',
            (json.dumps(files, ensure_ascii=False), int(board_id)),
        )
        after = self._board_payload(board_id)
        if before != after:
            self._record_board_diff(
                '更新板子附件', board_id, before, after, uid=(board.uid if board else '')
            )
        self._commit()
        return sha1

    @staticmethod
    def assembly_from_text(text: object) -> dict:
        """装配进度（``assembly_json``）→ 干净 dict；坏数据当空进度。"""
        from .assembly import parse

        return parse(text)

    def bom_board_assembly(self, board_id: int) -> dict:
        """一块板的装配进度（四步打勾 / 完成时间）；没有就空 dict。"""
        row = self.conn.execute(
            'SELECT assembly_json FROM bom_boards WHERE id=?', (int(board_id),)
        ).fetchone()
        if row is None:
            return {}
        return self.assembly_from_text(row['assembly_json'] or '{}')

    def set_bom_board_assembly(self, board_id: int, record: dict | None) -> bool:
        """写/清一块板的装配进度（``None`` 或空记录等于清空），并记 op。

        进度放在板子快照里（``assembly`` 键），所以跟板子本身一起同步：
        换台电脑接着焊、手机上看的也是同一份。库存和档案行都不动。
        """
        from .assembly import dump

        board = self.bom_board(board_id)
        before = self._board_payload(board_id)
        text = dump(record or {})
        self.conn.execute(
            'UPDATE bom_boards SET assembly_json=? WHERE id=?',
            (text, int(board_id)),
        )
        after = self._board_payload(board_id)
        if before != after:
            self._record_board_diff(
                '装配进度', board_id, before, after, uid=(board.uid if board else '')
            )
        self._commit()
        return bool(board)

    def missing_board_files(self) -> dict[str, str]:
        """本机缺字节的附件 sha1 → 所属 board uid（同步时据此补齐）。"""
        out: dict[str, str] = {}
        for row in self.conn.execute(
            "SELECT uid, files_json FROM bom_boards WHERE files_json<>''"
        ):
            for record in self.files_from_json(row['files_json']).values():
                sha1 = str(record.get('sha1') or '')
                if sha1 and not self.board_image_bytes(sha1):
                    out[sha1] = str(row['uid'])
        return out

    def bom_board_items(self, board_id: int) -> list[dict]:
        """档案原始行（dict）：焊接辅助据此还原位号/值/封装。"""
        row = self.conn.execute(
            'SELECT rows_json FROM bom_boards WHERE id=?', (int(board_id),)
        ).fetchone()
        if row is None:
            return []
        return self.board_items_from_json(row['rows_json'])

    @staticmethod
    def board_items_from_json(text: str) -> list[dict]:
        try:
            items = json.loads(text or '[]')
        except json.JSONDecodeError:
            return []
        if not isinstance(items, list):
            return []
        return [Store._board_row(item) for item in items]

    def bom_board_rows(self, board_id: int) -> list[tuple[str, str, float]]:
        """档案里能参与分析的行（parent, child, qty）。"""
        return [
            (item['parent'], item['child'], float(item['qty']))
            for item in self.bom_board_items(board_id)
            if item['child']
        ]

    def rename_bom_board(self, board_id: int, name: str) -> None:
        title = (name or '').strip()
        if not title:
            return
        board = self.bom_board(board_id)
        before = self._board_payload(board_id)
        self.conn.execute(
            'UPDATE bom_boards SET name=? WHERE id=?', (title, int(board_id))
        )
        after = self._board_payload(board_id)
        if before != after:
            self._record_board_diff(
                '重命名板子', board_id, before, after, uid=(board.uid if board else '')
            )
        self._commit()

    def delete_bom_board(self, board_id: int) -> None:
        board = self.bom_board(board_id)
        before = self._board_payload(board_id)
        self.conn.execute('DELETE FROM bom_boards WHERE id=?', (int(board_id),))
        if before:
            self._record_board_diff(
                '删除板子', board_id, before, None, uid=(board.uid if board else '')
            )
        self._commit()

    def load_bom_board(self, board_id: int) -> int:
        """把档案里的行写回当前 BOM 表（覆盖），返回写入行数。"""
        rows = self.bom_board_rows(board_id)
        if not rows:
            return 0
        self.add_bom_rows(rows, replace=True)
        return len(rows)

    # ---------------- 焊接进度（进同步） ----------------
    # 一块板一条记录，键是「板子标识」（`weld_state.board_key`：整份 BOM 的行
    # token 排序后取 sha256 前 16 位）。值是一整条进度的 JSON 文本：勾选、扣减
    # 记录、已焊接、跳过、活动库位。焊在手机上、电脑上都能接着焊同一块板。
    def weld_record(self, board: str) -> dict | None:
        """一条焊接进度（解析好的 dict）；没有就 None。"""
        row = self.conn.execute(
            'SELECT record FROM weld_marks WHERE board=?', (str(board),)
        ).fetchone()
        if row is None:
            return None
        try:
            data = json.loads(row['record'] or '{}')
        except json.JSONDecodeError:
            return None
        return data if isinstance(data, dict) else None

    def weld_records(self) -> dict[str, dict]:
        """全部焊接进度（板子标识 → 记录）；焊接页与手机端共用。"""
        out: dict[str, dict] = {}
        for row in self.conn.execute('SELECT board, record FROM weld_marks'):
            try:
                data = json.loads(row['record'] or '{}')
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict):
                out[str(row['board'])] = data
        return out

    def set_weld_record(self, board: str, record: dict | None) -> None:
        """写/清一条焊接进度（空记录等于删掉这块板的进度），并记 op。"""
        key = str(board or '')
        if not key:
            return
        before = self.weld_record(key)
        text = json.dumps(record, ensure_ascii=False, sort_keys=True) if record else ''
        if record:
            self.conn.execute(
                'INSERT INTO weld_marks(board, record) VALUES(?,?)'
                ' ON CONFLICT(board) DO UPDATE SET record=excluded.record',
                (key, text),
            )
        else:
            self.conn.execute('DELETE FROM weld_marks WHERE board=?', (key,))
        after = self.weld_record(key)
        if before is None and after is None:
            self._commit()
            return
        if before is None:
            self._record_ops(
                '焊接进度',
                [OpChange('weld', {'board': key}, '', MISSING, dict(after or {}), 'create')],
            )
        elif after is None:
            self._record_ops(
                '焊接进度',
                [OpChange('weld', {'board': key}, '', dict(before), MISSING, 'del')],
            )
        elif before != after:
            self._record_ops(
                '焊接进度',
                [OpChange('weld', {'board': key}, 'record', before, after, 'set')],
            )
        self._commit()

    # ---------------- 待入库 ----------------
    @staticmethod
    def default_pending_batch_name(now: datetime | None = None) -> str:
        moment = now or datetime.now()
        return moment.strftime("%Y-%m-%d %H:%M") + " 导入"

    def _pending_batch_named(self, name: str) -> PendingBatch | None:
        row = self.conn.execute(
            "SELECT * FROM pending_batches WHERE name=?", (name,)
        ).fetchone()
        return PendingBatch(**dict(row)) if row else None

    def pending_batches(self) -> list[PendingBatch]:
        rows = self.conn.execute(
            "SELECT * FROM pending_batches"
            " ORDER BY created_at DESC, id DESC"
        ).fetchall()
        return [PendingBatch(**dict(r)) for r in rows]

    def pending_batch(self, batch_id: int) -> PendingBatch | None:
        row = self.conn.execute(
            "SELECT * FROM pending_batches WHERE id=?", (int(batch_id),)
        ).fetchone()
        return PendingBatch(**dict(row)) if row else None

    def pending_batch_name_for_pn(self, pn: str) -> str:
        row = self.conn.execute(
            "SELECT b.name FROM pending_parts p"
            " JOIN pending_batches b ON b.id=p.batch_id"
            " WHERE p.pn=?",
            ((pn or "").strip(),),
        ).fetchone()
        return str(row["name"]) if row else ""

    def pending_batch_for_pn(self, pn: str) -> int:
        row = self.conn.execute(
            "SELECT batch_id FROM pending_parts WHERE pn=?",
            ((pn or "").strip(),),
        ).fetchone()
        return int(row["batch_id"]) if row and row["batch_id"] else 0

    def unique_pending_batch_name(self, name: str) -> str:
        base = (name or "").strip() or self.default_pending_batch_name()
        if self._pending_batch_named(base) is None:
            return base
        number = 2
        while self._pending_batch_named(f"{base}#{number}") is not None:
            number += 1
        return f"{base}#{number}"

    def create_pending_batch(
        self,
        name: str,
        source: str,
        items: Iterable[tuple[str, float | None] | dict],
        created_at: str | None = None,
    ) -> int:
        """新建一个待入库批次；名字重复时自动加 #2 / #3。"""
        batch_name = self.unique_pending_batch_name(name)
        when = created_at or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cur = self.conn.execute(
            "INSERT INTO pending_batches(name, created_at, source) VALUES(?,?,?)",
            (batch_name, when, (source or "").strip()),
        )
        batch_id = int(cur.lastrowid)
        for item in items:
            if isinstance(item, dict):
                pn = str(item.get("pn") or "").strip()
                qty = item.get("qty")
            else:
                pn = str(item[0] or "").strip() if item else ""
                qty = item[1] if len(item) > 1 else None
            if not pn:
                continue
            self.conn.execute(
                """INSERT INTO pending_parts(pn, qty, batch_id) VALUES(?,?,?)
                   ON CONFLICT(pn) DO UPDATE SET
                     qty=excluded.qty, batch_id=excluded.batch_id""",
                (pn, None if qty is None else float(qty), batch_id),
            )
        self._commit()
        return batch_id

    def rename_pending_batch(self, batch_id: int, name: str) -> str:
        new_name = (name or "").strip()
        if not new_name:
            raise ValueError("批次名不能为空")
        other = self._pending_batch_named(new_name)
        if other is not None and other.id != int(batch_id):
            raise ValueError("这个批次名已经有了")
        self.conn.execute(
            "UPDATE pending_batches SET name=? WHERE id=?",
            (new_name, int(batch_id)),
        )
        self._commit()
        return new_name

    def delete_pending_batch(self, batch_id: int) -> None:
        """只删这一批待入库零件；焊接记录和库存不动。"""
        self.conn.execute(
            "DELETE FROM pending_parts WHERE batch_id=?", (int(batch_id),)
        )
        self.conn.execute(
            "DELETE FROM pending_batches WHERE id=?", (int(batch_id),)
        )
        self._commit()

    def _ensure_pending_batch(self) -> int:
        row = self.conn.execute(
            "SELECT id FROM pending_batches WHERE name='历史数据'"
        ).fetchone()
        if row is not None:
            return int(row["id"])
        cur = self.conn.execute(
            "INSERT INTO pending_batches(name, created_at, source) VALUES(?,?,?)",
            (
                "历史数据",
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "历史数据",
            ),
        )
        return int(cur.lastrowid)

    def pending_parts(self, batch_id: int | None = None) -> set[str]:
        if batch_id is None:
            rows = self.conn.execute("SELECT pn FROM pending_parts")
        else:
            rows = self.conn.execute(
                "SELECT pn FROM pending_parts WHERE batch_id=?", (int(batch_id),)
            )
        return {r["pn"] for r in rows}

    def pending_qtys(self, batch_id: int | None = None) -> dict[str, float]:
        if batch_id is None:
            rows = self.conn.execute(
                "SELECT pn, qty FROM pending_parts WHERE qty IS NOT NULL"
            )
        else:
            rows = self.conn.execute(
                "SELECT pn, qty FROM pending_parts"
                " WHERE qty IS NOT NULL AND batch_id=?",
                (int(batch_id),),
            )
        return {r["pn"]: float(r["qty"]) for r in rows}

    def _pending_row(self, pn: str) -> dict | None:
        r = self.conn.execute(
            "SELECT qty FROM pending_parts WHERE pn=?", (pn,)
        ).fetchone()
        if r is None:
            return None
        return {"qty": None if r["qty"] is None else float(r["qty"])}

    def _pending_diff(
        self, pn: str, before: dict | None, after: dict | None
    ) -> list[OpChange]:
        key = {"pn": pn}
        if before is None and after is None:
            return []
        if before is None:
            return [OpChange("pending", key, "", MISSING, after, "create")]
        if after is None:
            return [OpChange("pending", key, "", before, MISSING, "del")]
        if not same_value(before.get("qty"), after.get("qty")):
            return [OpChange("pending", key, "qty", before.get("qty"), after.get("qty"))]
        return []

    def set_pending(
        self,
        pn: str,
        pending: bool,
        qty: float | None = None,
        batch_id: int | None = None,
    ) -> None:
        pn = (pn or "").strip()
        if not pn:
            return
        before = self._pending_row(pn)
        if pending:
            current_batch = self.pending_batch_for_pn(pn)
            if batch_id is None:
                batch_id = current_batch or self._ensure_pending_batch()
            if qty is None:
                self.conn.execute(
                    "INSERT OR IGNORE INTO pending_parts(pn, batch_id) VALUES(?,?)",
                    (pn, int(batch_id)),
                )
            else:
                self.conn.execute(
                    """INSERT INTO pending_parts(pn, qty, batch_id) VALUES(?,?,?)
                       ON CONFLICT(pn) DO UPDATE SET
                         qty=excluded.qty, batch_id=excluded.batch_id""",
                    (pn, qty if qty > 0 else None, int(batch_id)),
                )
        else:
            self.conn.execute("DELETE FROM pending_parts WHERE pn=?", (pn,))
        self._record_ops(
            "编辑待入库", self._pending_diff(pn, before, self._pending_row(pn))
        )
        self._commit()

    def set_pending_qty(self, pn: str, qty: float | None) -> None:
        pn = pn.strip()
        before = self._pending_row(pn)
        self.conn.execute(
            "UPDATE pending_parts SET qty=? WHERE pn=?",
            (qty if qty is not None and qty > 0 else None, pn),
        )
        if before is not None:
            self._record_ops(
                "修改待入库数量",
                self._pending_diff(pn, before, self._pending_row(pn)),
            )
        self._commit()

    def adjust_pending(self, pn: str, delta: float, action: str = "") -> None:
        """焊接确认用：允许把待入库扣成负数，恢复时再加回来。"""
        pn = (pn or "").strip()
        if not pn:
            return
        before = self._pending_row(pn)
        current = 0.0 if before is None or before.get("qty") is None else float(
            before["qty"]
        )
        new_qty = current + float(delta)
        batch_id = self.pending_batch_for_pn(pn) or self._ensure_pending_batch()
        self.conn.execute(
            """INSERT INTO pending_parts(pn, qty, batch_id) VALUES(?,?,?)
               ON CONFLICT(pn) DO UPDATE SET qty=excluded.qty""",
            (pn, new_qty, batch_id),
        )
        self._record_ops(
            action or "修改待入库数量",
            self._pending_diff(pn, before, self._pending_row(pn)),
        )
        self._commit()

    # ---------------- 库存变动记录 ----------------
    def slot_state(self, box_id: int, row: int, col: int) -> dict | None:
        """格位快照；空格返回 None。"""
        r = self.conn.execute(
            "SELECT pn, qty, note, spec, voltage FROM slots"
            " WHERE box_id=? AND row=? AND col=?",
            (int(box_id), int(row), int(col)),
        ).fetchone()
        if r is None or not (r["pn"] or "").strip():
            return None
        return {
            "pn": r["pn"],
            "qty": None if r["qty"] is None else float(r["qty"]),
            "note": r["note"] or "",
            "spec": r["spec"] or "",
            "voltage": r["voltage"] or "",
        }

    def log_stock(
        self,
        action: str,
        changes: Iterable[tuple[int, int, int, dict | None, dict | None]],
    ) -> str:
        """记一次库存变动；同一次操作共用一个 batch，撤销时按批回滚。

        changes 每项是 (box_id, row, col, 变动前, 变动后)，前后都是
        {"pn","qty","note","spec","voltage"} 或 None（空格）。
        料号和数量都没变的格位不记；整批只是换格子（总量没变）也不记。

        ops 已经在数据方法里写过（set_slot / clear_slot …），这里只做两件事：
        给那批 op 补上用户可见的动作名并归到同一个 batch；把「料号/数量变化」
        投影成 stock_log 行。直接调用 log_stock（测试/脚本）时，只有库里确实
        已经是 after 才补记 op，避免写出与数据不符的日志。
        """
        entries = [
            (int(box_id), int(row), int(col), before, after)
            for box_id, row, col, before, after in changes
        ]
        batch = uuid4().hex
        cell_ops: dict[tuple[int, int, int], list[tuple[str, str]]] = {}

        # 1) 数据方法刚写下的 op：补动作名 + 归批（只动本机未发布的行）
        for cell in dict.fromkeys(entry[:3] for entry in entries):
            pending = self._pending_slots.pop(cell, [])
            if not pending:
                continue
            marks = ",".join("?" * len(pending))
            self.conn.execute(
                f"UPDATE ops SET batch=?, action=? WHERE op_id IN ({marks})"
                " AND published=0",
                [batch, action, *[op_id for op_id, _field in pending]],
            )
            cell_ops[cell] = pending

        # 2) 没经过数据方法的调用：库里已经是目标状态才补记
        for box_id, row, col, before, after in entries:
            cell = (box_id, row, col)
            if cell in cell_ops:
                continue
            current = self._norm_slot(self._slot_row(box_id, row, col))
            target = self._norm_slot(after)
            if not self._same_slot(current, target):
                continue
            _batch, op_ids = self._record_slot_changes(
                action,
                [(box_id, row, col, self._norm_slot(before), target)],
                batch=batch,
            )
            if op_ids:
                cell_ops[cell] = [
                    (op_id, field_name)
                    for op_id, field_name in self._pending_slots.pop(cell, [])
                ]

        # 3) stock_log 投影（跳过规则与以前完全一致）
        rows = []
        for box_id, row, col, before, after in entries:
            if stock_key(before) == stock_key(after):
                continue
            rows.append((box_id, row, col, before, after))
        if not rows:
            self._commit()
            return ""
        if sorted((stock_key(b[3]) for b in rows), key=_key_sort) == sorted(
            (stock_key(b[4]) for b in rows), key=_key_sort
        ):
            self._commit()
            return ""

        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        names: dict[str, str] = {}
        for box_id, row, col, before, after in rows:
            box = self.box(box_id)
            if box is None:
                continue
            pn = (stock_key(after)[0] or stock_key(before)[0]).strip()
            if pn not in names:
                names[pn] = (self.part(pn) or {}).get("name", "") if pn else ""
            op_id = self._primary_op_id(cell_ops.get((box_id, row, col)), before, after)
            self.conn.execute(
                "INSERT INTO stock_log(ts, action, batch, box_id, box, row, col,"
                " label, pn, name, old_qty, new_qty, before_json, after_json,"
                " op_id, device)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    ts,
                    action,
                    batch,
                    box_id,
                    box.name,
                    int(row),
                    int(col),
                    cell_label(int(row), int(col), box.cols, box.blocks),
                    pn,
                    names[pn],
                    None if before is None else before.get("qty"),
                    None if after is None else after.get("qty"),
                    "" if before is None else json.dumps(before, ensure_ascii=False),
                    "" if after is None else json.dumps(after, ensure_ascii=False),
                    op_id,
                    "",
                ),
            )
        self._commit()
        return batch

    def stock_log(self, keyword: str = "", limit: int = 1000) -> list[dict]:
        """变动记录，新的在前；附带 old_pn / old_empty / new_empty 方便显示。"""
        sql = "SELECT * FROM stock_log"
        args: list = []
        kw = keyword.strip()
        if kw:
            like = f"%{kw}%"
            sql += (
                " WHERE pn LIKE ? OR name LIKE ? OR box LIKE ? OR label LIKE ?"
                " OR action LIKE ?"
            )
            args = [like] * 5
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(int(limit))
        rows = [dict(r) for r in self.conn.execute(sql, args).fetchall()]
        for r in rows:
            before = json.loads(r["before_json"]) if r["before_json"] else None
            after = json.loads(r["after_json"]) if r["after_json"] else None
            r["old_pn"] = (before or {}).get("pn", "")
            r["old_empty"] = before is None
            r["new_empty"] = after is None
        # 按次分组：相邻两条间隔 <= LOG_GROUP_GAP 秒算同一次；
        # 时间正序编号（1 起），列表里新的一次编号大。
        group = 0
        prev_ts: datetime | None = None
        for r in reversed(rows):
            ts = _parse_ts(r["ts"])
            if prev_ts is None or abs((ts - prev_ts).total_seconds()) > LOG_GROUP_GAP:
                group += 1
            r["group"] = group
            prev_ts = ts
        return rows

    def stock_batches_for_ops(self, op_ids: Iterable[str]) -> list[str]:
        """op_id → stock_log.batch（手机端「按 op 撤销」用；老日志没有 op_id 的忽略）。"""
        wanted = [str(op_id) for op_id in op_ids if str(op_id)]
        if not wanted:
            return []
        marks = ",".join("?" * len(wanted))
        rows = self.conn.execute(
            f"SELECT DISTINCT batch FROM stock_log"
            f" WHERE op_id IN ({marks}) AND batch<>''",
            wanted,
        ).fetchall()
        return [row["batch"] for row in rows]

    def undo_stock_batch(self, batch: str) -> tuple[int, int]:
        """按批撤销，返回 (已恢复, 跳过)。"""
        return self.undo_stock_batches([batch])

    def undo_stock_batches(self, batches: Iterable[str]) -> tuple[int, int]:
        """多批一起撤销（新的一批先撤），返回 (已恢复, 跳过)。

        只有格位还是变动后的样子（料号、数量都没再动过）才回滚；
        新增的入库会删掉，删除的格位连规格/备注一起恢复。
        同一格位跨批连续变动会一层层退回去，留痕合并成一条。
        """
        wanted = list(dict.fromkeys(b for b in batches if b))
        if not wanted:
            return 0, 0
        marks = ",".join("?" * len(wanted))
        rows = self.conn.execute(
            f"SELECT * FROM stock_log WHERE batch IN ({marks}) AND undone=0"
            " ORDER BY id DESC",
            wanted,
        ).fetchall()
        if not rows:
            return 0, 0
        merged: dict[tuple[int, int, int], tuple[dict | None, dict | None]] = {}
        skipped = 0
        for r in rows:
            if not r["before_json"] and not r["after_json"]:
                # 旧版只记数量、没有格位快照，没法安全回滚
                skipped += 1
                continue
            before = json.loads(r["before_json"]) if r["before_json"] else None
            after = json.loads(r["after_json"]) if r["after_json"] else None
            current = self.slot_state(r["box_id"], r["row"], r["col"])
            if stock_key(current) != stock_key(after):
                skipped += 1
                continue
            self._write_slot(r["box_id"], r["row"], r["col"], before, "撤销")
            slot = (r["box_id"], r["row"], r["col"])
            # 新的先撤：格位最初的 current 保留，目标退到更早的 before
            merged[slot] = (merged[slot][0], before) if slot in merged else (current, before)
        self.conn.execute(
            f"UPDATE stock_log SET undone=1 WHERE batch IN ({marks})", wanted
        )
        self.conn.commit()
        if merged:
            done = list(dict.fromkeys(r["batch"] for r in rows))
            label = f"撤销「{rows[0]['action']}」"
            if len(done) > 1:
                label += f"等 {len(done)} 次"
            self.log_stock(
                label,
                [(b, x, y, cur, bef) for (b, x, y), (cur, bef) in merged.items()],
            )
        return len(merged), skipped

    def undo_stock_rows(self, ids: Iterable[int]) -> tuple[int, int]:
        """按变动记录行撤销整批，返回 (已恢复, 跳过)。

        和 ``undo_stock_batches`` 的区别：整批只写**一条**合并撤销记录（带自己的
        batch）；被撤销的原记录标成 ``undone=1``，同一批再撤一次返回 ``(0, 0)``。
        格位回滚仍走 ``_write_slot``，op 归到撤销记录那个 batch，库存数字不直接
        UPDATE。只有格位还是变动后的样子（料号、数量都没再动过）才回滚；
        单格批次写成普通记录，多格批次写成一条汇总记录（影响处数放在 label）。
        """
        wanted = list(dict.fromkeys(int(i) for i in ids))
        if not wanted:
            return 0, 0
        marks = ",".join("?" * len(wanted))
        rows = self.conn.execute(
            f"SELECT * FROM stock_log WHERE id IN ({marks}) AND undone=0"
            " ORDER BY id DESC",
            wanted,
        ).fetchall()
        if not rows:
            return 0, 0

        merged: dict[tuple[int, int, int], tuple[dict | None, dict | None]] = {}
        skipped = 0
        action = "撤销「" + (rows[0]["action"] or "库存变动") + "」"
        for r in rows:
            if not r["before_json"] and not r["after_json"]:
                skipped += 1
                continue
            before = json.loads(r["before_json"]) if r["before_json"] else None
            after = json.loads(r["after_json"]) if r["after_json"] else None
            current = self.slot_state(r["box_id"], r["row"], r["col"])
            if stock_key(current) != stock_key(after):
                skipped += 1
                continue
            self._write_slot(r["box_id"], r["row"], r["col"], before, "撤销")
            slot = (r["box_id"], r["row"], r["col"])
            merged[slot] = (
                merged[slot][0] if slot in merged else current,
                before,
            )
        self.conn.execute(
            f"UPDATE stock_log SET undone=1 WHERE id IN ({marks})", wanted
        )
        if not merged:
            self.conn.commit()
            return 0, skipped

        undo_batch = uuid4().hex
        # _write_slot 写下的 op 归到这条撤销记录上（和 log_stock 的做法一致）
        for cell in merged:
            pending = self._pending_slots.pop(cell, [])
            if not pending:
                continue
            cell_marks = ",".join("?" * len(pending))
            self.conn.execute(
                f"UPDATE ops SET batch=?, action=? WHERE op_id IN ({cell_marks})"
                " AND published=0",
                [undo_batch, action, *[op_id for op_id, _field in pending]],
            )

        def qty(state: dict | None) -> float:
            return 0.0 if state is None or state.get("qty") is None else float(
                state["qty"]
            )

        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if len(merged) == 1:
            (box_id, row, col), (current, before) = next(iter(merged.items()))
            box = self.box(box_id)
            if box is not None:
                pn = (stock_key(before)[0] or stock_key(current)[0]).strip()
                self.conn.execute(
                    "INSERT INTO stock_log(ts, action, batch, box_id, box, row, col,"
                    " label, pn, name, old_qty, new_qty, before_json, after_json,"
                    " op_id, device)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        ts,
                        action,
                        undo_batch,
                        int(box_id),
                        box.name,
                        int(row),
                        int(col),
                        cell_label(int(row), int(col), box.cols, box.blocks),
                        pn,
                        (self.part(pn) or {}).get("name", "") if pn else "",
                        None if current is None else current.get("qty"),
                        None if before is None else before.get("qty"),
                        "" if current is None else json.dumps(current, ensure_ascii=False),
                        "" if before is None else json.dumps(before, ensure_ascii=False),
                        "",
                        "",
                    ),
                )
        else:
            first = rows[0]
            box = self.box(first["box_id"])
            net = sum(
                qty(before) - qty(current)
                for current, before in merged.values()
            )
            self.conn.execute(
                "INSERT INTO stock_log(ts, action, batch, box_id, box, row, col,"
                " label, pn, name, old_qty, new_qty, before_json, after_json,"
                " op_id, device)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    ts,
                    action,
                    undo_batch,
                    int(first["box_id"]),
                    box.name if box is not None else first["box"],
                    int(first["row"]),
                    int(first["col"]),
                    f"{len(merged)} 处",
                    "",
                    "",
                    None,
                    net,
                    "",
                    "",
                    "",
                    "",
                ),
            )
        self.conn.commit()
        return len(merged), skipped

    # ---------------- 统计 ----------------
    def stats(self) -> dict[str, int]:
        boxes = int(self.conn.execute("SELECT COUNT(*) FROM boxes").fetchone()[0])
        filled = int(
            self.conn.execute(
                "SELECT COUNT(*) FROM slots WHERE pn IS NOT NULL AND pn<>''"
            ).fetchone()[0]
        )
        parts = int(self.conn.execute("SELECT COUNT(*) FROM parts").fetchone()[0])
        return {"boxes": boxes, "filled": filled, "parts": parts}

    # ---------------- 手机只读查询（阶段 2） ----------------
    # 全是 SELECT：给移动端的增量/版本号用，不写任何表，也不改 ops 语义。
    def db_info(self) -> dict:
        """库的元信息：schema 版本、本机设备 id、库 uuid。"""
        return {
            "schema": int(self._meta_get("schema_version") or 1),
            "device": self.device.device,
            "db_uuid": str(getattr(self, "_db_uuid", "")),
        }

    def clock_watermark(self) -> str:
        """同步水位 = op_clock 里的最大 HLC（每键只留最大值，水位天然单调）。"""
        row = self.conn.execute("SELECT MAX(hlc) FROM op_clock").fetchone()
        return str(row[0]) if row is not None and row[0] else ""

    def clock_oldest(self) -> str:
        """库里最早的一条时钟记录；游标比它旧说明这份库已经换过。"""
        row = self.conn.execute("SELECT MIN(hlc) FROM op_clock").fetchone()
        return str(row[0]) if row is not None and row[0] else ""

    def clock_since(self, since: str, limit: int) -> tuple[list[dict], bool]:
        """op_clock 里 hlc 严格大于 since 的行，升序；多取一条判断有没有下一页。"""
        limit = max(1, int(limit))
        rows = self.conn.execute(
            "SELECT tbl, key_json, field, hlc FROM op_clock WHERE hlc > ?"
            " ORDER BY hlc, tbl, key_json, field LIMIT ?",
            (since or "", limit + 1),
        ).fetchall()
        return [dict(row) for row in rows[:limit]], len(rows) > limit

    def clock_fields(self, tbl: str, key: dict) -> dict[str, str]:
        """某个键的逐字段最新 HLC；field 为 '*' 时是整行墓碑。"""
        rows = self.conn.execute(
            "SELECT field, hlc FROM op_clock WHERE tbl=? AND key_json=?",
            (tbl, encode_key(key)),
        ).fetchall()
        return {row["field"]: row["hlc"] for row in rows}

    def box_rev(self, uid: str) -> str:
        """盒子的状态版本：盒子自身与它所有格位在 op_clock 里的最大 hlc。"""
        row = self.conn.execute(
            "SELECT MAX(hlc) FROM op_clock"
            " WHERE (tbl='boxes' AND key_json LIKE ?)"
            "    OR (tbl='slots' AND key_json LIKE ?)",
            (f'{{"uid":"{uid}"%', f'{{"box":"{uid}",%'),
        ).fetchone()
        return str(row[0]) if row is not None and row[0] else ""

    def box_revs(self) -> dict[str, str]:
        """一次扫 op_clock 算所有盒子的 box_rev（列表页用；单个盒子用 box_rev）。"""
        result: dict[str, str] = {}
        rows = self.conn.execute(
            "SELECT tbl, key_json, hlc FROM op_clock WHERE tbl IN ('boxes','slots')"
        ).fetchall()
        for row in rows:
            try:
                key = json.loads(row["key_json"])
            except ValueError:
                continue
            if not isinstance(key, dict):
                continue
            uid = key.get("uid") if row["tbl"] == "boxes" else key.get("box")
            if not isinstance(uid, str) or not uid:
                continue
            if row["hlc"] > result.get(uid, ""):
                result[uid] = row["hlc"]
        return result

    def slot_keys(self, box_uid: str) -> list[tuple[int, int]]:
        """这个盒子在 op_clock 里出现过的格位；盒子被删后靠它补墓碑格位。"""
        rows = self.conn.execute(
            "SELECT DISTINCT key_json FROM op_clock"
            " WHERE tbl='slots' AND key_json LIKE ?",
            (f'{{"box":"{box_uid}",%',),
        ).fetchall()
        cells: set[tuple[int, int]] = set()
        for row in rows:
            try:
                key = json.loads(row["key_json"])
                cells.add((int(key["row"]), int(key["col"])))
            except (ValueError, KeyError, TypeError):
                continue
        return sorted(cells)

    def ops_since(self, since: str, limit: int) -> tuple[list[dict], bool]:
        """ops 原始日志，hlc 严格大于 since，按 (hlc, op_id) 升序。"""
        limit = max(1, int(limit))
        rows = self.conn.execute(
            "SELECT op_id, device, seq, hlc, ts_utc, batch, action, tbl, key_json,"
            " field, kind, old_json, new_json, schema_v"
            " FROM ops WHERE hlc > ? ORDER BY hlc, op_id LIMIT ?",
            (since or "", limit + 1),
        ).fetchall()
        return [dict(row) for row in rows[:limit]], len(rows) > limit
