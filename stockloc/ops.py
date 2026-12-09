"""ops 追加日志的纯逻辑：设备标识、HLC、键值编码。

写库那一侧在 ``Store._record_ops``（见 store.py），这里只放不依赖
SQLite 的部分，避免把 store.py 撑成一坨。

设计见 docs/同步方案.md §2（数据模型）、§3.5（HLC）、§8（设备 id 冲突）。
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import socket
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

# op 线格式版本；与数据库 schema_version 是两件事。
# 2 = 新增 boards（板子库）与 weld（焊接进度）两张表。
# 3 = 盒子新增 storage_type 字段；只认 v2 的客户端会停在新 op 前，升级后再继续。
# 板子附件（`files`：立创 Html / BOM / 制版 / 坐标）只是 boards 快照里可选的键，
# 不增加字段 op；老客户端没写这个键时，重放会保留本机已有附件（见 replay._apply_board）。
# 升版本是最后手段：老客户端会「跳过一行并把游标推过去」，等它升级时那批 op
# 已经算读过了，数据会永久缺一段。升版本让老客户端停在原地说「请升级」，是
# 唯一不会留下永久空洞的做法（与 docs/远程同步方案.md §4.6 的读端保守一致）。
OP_SCHEMA_VERSION = 3
DEVICE_LEN = 12

# 各表进同步的字段（顺序固定，diff 与回放都按它走）
BOX_FIELDS = (
    "name", "rows", "cols", "blocks", "cell_w", "cell_h", "photo", "rect",
    "note", "quad", "storage_type",
)
PART_FIELDS = (
    "name",
    "spec",
    "unit",
    "voltage",
    "note",
    "lcsc",
    "dielectric",
    "tolerance",
    "link",
)
SLOT_FIELDS = ("pn", "qty", "note", "spec", "voltage")
# 板子库（每份 BOM / 焊接 BOM 一份档案）。`rows_json` 是档案行数组的 JSON 文本，
# `image` 是板图的 sha1（**不是字节**）：图片走内容寻址的独立通道（board_images 表），
# 重放只要求 sha1 一致，字节可以从 WebDAV 的 board-images/<sha1>.png 补。
# `files` 是附件表（角色 → {sha1, name, bytes, added}），字节同样走那个通道。
BOARD_FIELDS = (
    "name",
    "created_at",
    "root",
    "source",
    "kind",
    "rows_json",
    "image",
    "files",
)
# 焊接进度（一块板一条记录）。`record` 是整条进度的 JSON 文本（勾选/扣减/跳过），
# 字段级 LWW 落在「整块板」这一层：两块设备同时勾同一块板时后写者赢，留痕在
# 变动记录里；同一块板并发勾不同行不合并（记录很小，先保证实现简单可靠）。
WELD_FIELDS = ("record",)

_DEVICE_LOCK = threading.Lock()


class DeviceIdConflict(RuntimeError):
    """同一个设备标识被两台机器（或两个库）使用：拒绝继续发布。

    本地写入不受影响——ops 先落库，等用户重置设备标识后再发布。
    """


class _Missing:
    """字段/整行不存在。与 None（值是 null）、''（空串）严格区分。"""

    __slots__ = ()

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return "MISSING"

    def __bool__(self) -> bool:
        return False


MISSING = _Missing()


@dataclass(frozen=True)
class OpChange:
    """一条待写入的 op；old/new 用 MISSING 表示"不存在"。"""

    tbl: str
    key: dict
    field: str = ""
    old: Any = MISSING
    new: Any = MISSING
    kind: str = "set"  # set | delta | del | create | adopt
    delta: float | None = None


@dataclass
class DeviceIdentity:
    """data/device.json 的内存形态。"""

    path: Path
    device: str
    seq: int
    machine: str
    hostname: str
    db_uuid: str
    created: str
    clash: str = ""  # "" | machine | db | seq
    clash_detail: str = ""
    updated: str = ""

    def check_publish(self) -> None:
        if self.clash:
            raise DeviceIdConflict(self.clash_detail or f"设备标识冲突：{self.clash}")

    def payload(self) -> dict:
        return {
            "device": self.device,
            "seq": int(self.seq),
            "machine": self.machine,
            "hostname": self.hostname,
            "db_uuid": self.db_uuid,
            "created": self.created,
            "updated": now_utc(),
        }

    def save(self, seq: int | None = None) -> None:
        if seq is not None:
            self.seq = int(seq)
        data = self.payload()
        with _DEVICE_LOCK:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
            with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)


def now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def machine_fingerprint() -> str:
    """本机指纹：主机名 + 系统 + 架构的短 sha1。

    刻意不掺 MAC：macOS 的「私密 Wi-Fi 地址」会随网络变化，掺进去会把同一台
    机器误判成两台。主机名 + 系统 + 架构在重启/换网络后稳定；真正的换机
    （主机名通常不同）能检测出来。更严格的判定留给阶段 3 的
    ``devices/<id>.json`` hostname + published_seq 检查。
    """
    parts = [socket.gethostname(), platform.system(), platform.machine()]
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:16]


def new_device_id() -> str:
    return uuid4().hex[:DEVICE_LEN]


def identity_path(db_path: Path) -> Path:
    """设备标识文件的位置。

    主库 ``data/stock.db`` 用 ``data/device.json``（文档约定的布局）；
    同一目录下的其它库（demo.db、测试库）用 ``<库名>.device.json``，
    否则两个库会抢同一份 seq / db_uuid。
    """
    db_path = Path(db_path)
    if db_path.stem == "stock":
        return db_path.with_name("device.json")
    return db_path.with_name(f"device-{db_path.stem}.json")


def read_identity(path: Path) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def load_identity(
    path: Path,
    *,
    db_uuid: str,
    db_seq: int,
    meta_device: str = "",
) -> DeviceIdentity:
    """读 device.json，做同 id 双机/双库检测。

    设备 id 的权威顺序：meta（本库历史上用过的 id）> device.json > 新生成。
    冲突只打标记（``clash``），不抛异常，避免把本地写入也拦住；发布前调
    ``check_publish()``。
    """
    raw = read_identity(path)
    file_device = str(raw.get("device") or "")
    try:
        file_seq = int(raw.get("seq") or 0)
    except (TypeError, ValueError):
        file_seq = 0
    file_uuid = str(raw.get("db_uuid") or "")
    file_machine = str(raw.get("machine") or "")

    device = meta_device or (file_device if file_uuid == db_uuid else "") or new_device_id()
    now = now_utc()
    ident = DeviceIdentity(
        path=path,
        device=device,
        seq=max(int(db_seq), file_seq if file_device == device else 0),
        machine=machine_fingerprint(),
        hostname=socket.gethostname(),
        db_uuid=db_uuid,
        created=str(raw.get("created") or now),
        updated=str(raw.get("updated") or ""),
    )
    if raw and file_device:
        if file_device != device:
            # 文件里的 id 和本库 meta 不一致：文件属于另一个库。
            ident.clash = "db"
            ident.clash_detail = (
                f"设备标识文件属于另一个库（{file_device}），请确认没有把两个 data 目录混在一起"
            )
        elif file_uuid != db_uuid:
            ident.clash = "db"
            ident.clash_detail = (
                f"设备标识被另一个数据库复用（{file_device}），请重置设备标识后再同步"
            )
        elif file_machine and file_machine != ident.machine:
            ident.clash = "machine"
            ident.clash_detail = (
                f"这台机器和「{raw.get('hostname') or '另一台机器'}」用了同一个设备标识，"
                "请重置设备标识"
            )
        elif file_seq > int(db_seq) > 0:
            ident.clash = "seq"
            ident.clash_detail = (
                f"device.json 的序号（{file_seq}）比本库（{db_seq}）新，"
                "本库可能是从旧备份恢复的，请重置设备标识"
            )
    return ident


# ---------------- HLC ----------------
# hlc = "000001761800000123-0000-a1b2c3d4e5f6"，字典序 == (ms, counter, device) 序


def hlc_tick(last_ms: int, counter: int, device: str) -> tuple[str, int, int]:
    ms = int(time.time() * 1000)
    if ms <= last_ms:
        counter += 1
        ms = last_ms
    else:
        counter = 0
    return f"{ms:013d}-{counter:04d}-{device}", ms, counter


def hlc_parts(hlc: str) -> tuple[int, int, str]:
    try:
        ms, counter, device = hlc.split("-", 2)
        return int(ms), int(counter), device
    except (ValueError, AttributeError):
        return 0, 0, ""


def hlc_observe(remote: str, last_ms: int, counter: int) -> tuple[int, int]:
    """收到远端 hlc 时把本机时钟抬到不低于对方（§3.5 规则 2）。"""
    ms, rcounter, _ = hlc_parts(remote)
    if ms > last_ms:
        return ms, rcounter
    if ms == last_ms and rcounter > counter:
        return last_ms, rcounter
    return last_ms, counter


def hlc_with_device(hlc: str, device: str) -> str:
    ms, counter, _ = hlc_parts(hlc)
    return f"{ms:013d}-{counter:04d}-{device}"


# ---------------- 键值编码 ----------------


def encode_key(key: dict) -> str:
    return json.dumps(key, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def encode_value(value: Any) -> str:
    """MISSING → ''；其它一律 json.dumps（None → 'null'）。"""
    if value is MISSING:
        return ""
    return json.dumps(value, ensure_ascii=False)


def decode_value(text: str) -> Any:
    if text == "":
        return MISSING
    try:
        return json.loads(text)
    except ValueError:
        return MISSING


def encode_row(values: dict) -> str:
    return json.dumps(values, ensure_ascii=False, sort_keys=True)


def stock_key(state: dict | None) -> tuple[str, float | None]:
    """比较用：格位的 (料号, 数量)，空格是 ('', None)。"""
    if not state:
        return ("", None)
    qty = state.get("qty")
    return (
        (state.get("pn") or "").strip(),
        None if qty is None else round(float(qty), 6),
    )


def same_value(a: Any, b: Any) -> bool:
    """比较用：None/''/数值/字符串严格区分，浮点按 6 位。"""
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return round(float(a), 6) == round(float(b), 6)
    return a == b
