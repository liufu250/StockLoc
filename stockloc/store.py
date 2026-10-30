"""SQLite 数据层：盒子 / 格位 / 物料 / BOM。"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable, Sequence
from uuid import uuid4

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
    quad   TEXT NOT NULL DEFAULT ''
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
CREATE TABLE IF NOT EXISTS pending_parts (
    pn  TEXT PRIMARY KEY,
    qty REAL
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
    undone  INTEGER NOT NULL DEFAULT 0
);
"""


LOG_GROUP_GAP = 60  # 秒：相邻两条变动记录间隔不超过这么久算同一次


def stock_key(state: dict | None) -> tuple[str, float | None]:
    """比较用：格位的 (料号, 数量)，空格是 ('', None)。"""
    if not state:
        return ("", None)
    qty = state.get("qty")
    return (
        (state.get("pn") or "").strip(),
        None if qty is None else round(float(qty), 6),
    )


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


class Store:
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
        log_columns = {
            r[1] for r in self.conn.execute("PRAGMA table_info(stock_log)")
        }
        for name in ("before_json", "after_json"):
            if name not in log_columns:
                self.conn.execute(
                    f"ALTER TABLE stock_log ADD COLUMN {name} TEXT NOT NULL DEFAULT ''"
                )
        self.conn.commit()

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
        try:
            cur = self.conn.execute(
                "INSERT INTO boxes(name, rows, cols, blocks, note, cell_w, cell_h)"
                " VALUES(?,?,?,?,?,?,?)",
                (name, rows, cols, blocks, note.strip(), cell_w, cell_h),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"盒子名称「{name}」已存在") from exc
        self.conn.commit()
        return int(cur.lastrowid)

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
        try:
            self.conn.execute(
                "UPDATE boxes SET name=?, rows=?, cols=?, blocks=?, note=?,"
                " cell_w=?, cell_h=? WHERE id=?",
                (name, rows, cols, blocks, note.strip(), cell_w, cell_h, box_id),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"盒子名称「{name}」已存在") from exc
        # 缩小尺寸时丢掉越界格位，避免数据藏在看不见的地方
        if rows < old.rows or cols < old.cols:
            self.conn.execute(
                "DELETE FROM slots WHERE box_id=? AND (row>=? OR col>=?)",
                (box_id, rows, cols),
            )
        self.conn.commit()

    def delete_box(self, box_id: int) -> None:
        self.conn.execute("DELETE FROM boxes WHERE id=?", (box_id,))
        self.conn.commit()

    def set_box_photo(self, box_id: int, photo: str | None) -> None:
        self.conn.execute("UPDATE boxes SET photo=? WHERE id=?", (photo, box_id))
        self.conn.commit()

    def set_box_rect(self, box_id: int, rect: Sequence[float]) -> None:
        text = ",".join(f"{float(v):.5f}" for v in rect)
        self.conn.execute("UPDATE boxes SET rect=? WHERE id=?", (text, box_id))
        self.conn.commit()

    def set_box_quad(self, box_id: int, quad: Sequence[Sequence[float]] | None) -> None:
        if quad is None:
            text = ""
        else:
            flat = [float(v) for point in quad for v in point]
            if len(flat) != 8:
                raise ValueError("四角坐标必须是 4 个点")
            text = ",".join(f"{v:.5f}" for v in flat)
        self.conn.execute("UPDATE boxes SET quad=? WHERE id=?", (text, box_id))
        self.conn.commit()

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
        self.conn.commit()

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
        unit = (self.part(pn) or {}).get("unit", "")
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
        self.conn.commit()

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
        self.conn.execute(
            """INSERT INTO slots(box_id, row, col, pn, qty, note, spec, voltage)
               VALUES(?,?,?,?,?,?,?,?)
               ON CONFLICT(box_id,row,col) DO UPDATE SET
                 pn=excluded.pn, qty=excluded.qty, note=excluded.note,
                 spec=excluded.spec, voltage=excluded.voltage""",
            (box_id, row, col, pn, value, note.strip(), spec.strip(), voltage.strip()),
        )
        self.conn.commit()

    def adjust_slot_qtys(self, changes: list[tuple[int, int, int, float]]) -> None:
        """批量加减格位数量；允许扣成负数。"""
        if not changes:
            return
        for box_id, row, col, delta in changes:
            self.conn.execute(
                "UPDATE slots SET qty=COALESCE(qty,0)+? WHERE box_id=? AND row=? AND col=?",
                (float(delta), int(box_id), int(row), int(col)),
            )
        self.conn.commit()

    def set_slot_qtys(
        self, changes: list[tuple[int, int, int, float | None]], action: str = ""
    ) -> None:
        """批量设置格位数量；None 表示数量未知。action 非空时记入库存变动。"""
        if not changes:
            return
        logged: list[tuple[int, int, int, dict | None, dict | None]] = []
        for box_id, row, col, qty in changes:
            value = None if qty is None else float(qty)
            before = self.slot_state(box_id, row, col)
            self.conn.execute(
                "UPDATE slots SET qty=? WHERE box_id=? AND row=? AND col=?",
                (value, int(box_id), int(row), int(col)),
            )
            if before is not None:
                logged.append(
                    (int(box_id), int(row), int(col), before, {**before, "qty": value})
                )
        self.conn.commit()
        if action:
            self.log_stock(action, logged)

    def clear_slot(self, box_id: int, row: int, col: int) -> None:
        self.conn.execute(
            "DELETE FROM slots WHERE box_id=? AND row=? AND col=?", (box_id, row, col)
        )
        self.conn.commit()

    def clear_box(self, box_id: int) -> None:
        self.conn.execute("DELETE FROM slots WHERE box_id=?", (box_id,))
        self.conn.commit()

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
        if replace:
            self.conn.execute("DELETE FROM bom")
        for parent, child, qty in rows:
            parent, child = parent.strip(), child.strip()
            if not parent or not child:
                continue
            self.conn.execute(
                """INSERT INTO bom(parent, child, qty) VALUES(?,?,?)
                   ON CONFLICT(parent,child) DO UPDATE SET qty=excluded.qty""",
                (parent, child, max(0.0, float(qty))),
            )
            count += 1
        self.conn.commit()
        return count

    def clear_bom(self) -> None:
        self.conn.execute("DELETE FROM bom")
        self.conn.commit()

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

    # ---------------- 待入库 ----------------
    def pending_parts(self) -> set[str]:
        return {r["pn"] for r in self.conn.execute("SELECT pn FROM pending_parts")}

    def pending_qtys(self) -> dict[str, float]:
        return {
            r["pn"]: float(r["qty"])
            for r in self.conn.execute(
                "SELECT pn, qty FROM pending_parts WHERE qty IS NOT NULL"
            )
        }

    def set_pending(
        self, pn: str, pending: bool, qty: float | None = None
    ) -> None:
        pn = (pn or "").strip()
        if not pn:
            return
        if pending:
            if qty is None:
                self.conn.execute(
                    "INSERT OR IGNORE INTO pending_parts(pn) VALUES(?)", (pn,)
                )
            else:
                self.conn.execute(
                    """INSERT INTO pending_parts(pn, qty) VALUES(?,?)
                       ON CONFLICT(pn) DO UPDATE SET qty=excluded.qty""",
                    (pn, qty if qty > 0 else None),
                )
        else:
            self.conn.execute("DELETE FROM pending_parts WHERE pn=?", (pn,))
        self.conn.commit()

    def set_pending_qty(self, pn: str, qty: float | None) -> None:
        self.conn.execute(
            "UPDATE pending_parts SET qty=? WHERE pn=?",
            (qty if qty is not None and qty > 0 else None, pn.strip()),
        )
        self.conn.commit()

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
        """
        rows = []
        for box_id, row, col, before, after in changes:
            if stock_key(before) == stock_key(after):
                continue
            rows.append((int(box_id), int(row), int(col), before, after))
        if not rows:
            return ""
        if sorted((stock_key(b[3]) for b in rows), key=_key_sort) == sorted(
            (stock_key(b[4]) for b in rows), key=_key_sort
        ):
            return ""

        batch = uuid4().hex
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        names: dict[str, str] = {}
        for box_id, row, col, before, after in rows:
            box = self.box(box_id)
            if box is None:
                continue
            pn = (stock_key(after)[0] or stock_key(before)[0]).strip()
            if pn not in names:
                names[pn] = (self.part(pn) or {}).get("name", "") if pn else ""
            self.conn.execute(
                "INSERT INTO stock_log(ts, action, batch, box_id, box, row, col,"
                " label, pn, name, old_qty, new_qty, before_json, after_json)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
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
                ),
            )
        self.conn.commit()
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
            if before is None:
                self.conn.execute(
                    "DELETE FROM slots WHERE box_id=? AND row=? AND col=?",
                    (r["box_id"], r["row"], r["col"]),
                )
            else:
                self.conn.execute(
                    "INSERT INTO slots(box_id, row, col, pn, qty, note, spec, voltage)"
                    " VALUES(?,?,?,?,?,?,?,?)"
                    " ON CONFLICT(box_id,row,col) DO UPDATE SET"
                    " pn=excluded.pn, qty=excluded.qty, note=excluded.note,"
                    " spec=excluded.spec, voltage=excluded.voltage",
                    (
                        r["box_id"],
                        r["row"],
                        r["col"],
                        before["pn"],
                        before.get("qty"),
                        before.get("note", ""),
                        before.get("spec", ""),
                        before.get("voltage", ""),
                    ),
                )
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
