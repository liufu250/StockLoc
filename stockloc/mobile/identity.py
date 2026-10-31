"""手机服务的稳定标识 server_id：每台电脑、每个库一份。

手机记住配对信息后，靠 ``/api/health`` 里的 server_id 判断「还是不是那台电脑」，
所以这个值必须重启不变、两台电脑不同、复制 data 目录后能被认出来。

来源与策略：
- 库侧已经有设备 id（``ops.load_identity``，12 位 hex，存在 data/device.json）。
  这里不新造第二套：12 位不够 16 位 hex 的契约，就派生 ``sha256(设备 id)[:16]``。
  已经是 16 位 hex 的设备 id 直接沿用。
- 派生值缓存在 ``<数据目录>/mobile_server.json``（临时文件 + fsync + os.replace 原子写），
  所以同一个库重启后不变；文件删了也能从设备 id 重新算回同一个值。
- 其它库共用同一个数据目录时按库名分文件（``mobile_server-<库名>.json``），
  命名与 ``ops.identity_path`` 一致，两个库不会互相覆盖。
- 重号检测：文件里同时记 ``device`` 与 ``machine``（``ops.machine_fingerprint()``，
  主机名 + 系统 + 架构），调用方还可以把库自己的 ``device.clash`` 传进来
  （device.json 已经在说「这个设备标识被另一台机器用过」）。
    * 缓存文件的 device/machine 与当前一致 → 用缓存值；
    * device 相同、machine 不同，或者库自己报了重号 → 整个 data 目录被拷到了
      另一台电脑，两台机器会广播同一个 server_id，手机分不清。这时改用
      ``sha256("设备 id|本机指纹")[:16]`` 生成只属于本机的新标识并写回文件；
      原机器的文件不动，仍用原标识（新机器上重启也保持这个新标识）。
    * 其余情况（文件缺失/损坏/属于别的库）→ 按当前库重新派生。
  代价：改主机名也会被当成换机（与 device.json 的 machine 判定一致）。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import threading
from dataclasses import dataclass
from pathlib import Path

from ..ops import machine_fingerprint, now_utc

SERVER_ID_LEN = 16
SERVER_FILE = "mobile_server.json"

_HEX16 = re.compile(r"^[0-9a-f]{16}$")
_LOCK = threading.Lock()


def derive_server_id(device_id: str) -> str:
    """设备 id → 16 位小写 hex 的 server_id。"""
    text = str(device_id or "").strip().lower()
    if _HEX16.match(text):
        return text
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:SERVER_ID_LEN]


def derive_copied_id(device_id: str, machine: str) -> str:
    """data 目录被拷到另一台电脑时用的新标识：与本机指纹绑定，之后重启不变。"""
    seed = f"{str(device_id or '').lower()}|{machine}"
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:SERVER_ID_LEN]


def server_file(db_path: str | Path) -> Path:
    """server_id 缓存文件的位置：主库 data/mobile_server.json，其它库带库名。"""
    db_path = Path(db_path)
    if db_path.stem == "stock":
        return db_path.with_name(SERVER_FILE)
    return db_path.with_name(f"mobile_server-{db_path.stem}.json")


def server_name() -> str:
    """电脑显示名：默认主机名；空主机名回退一个固定词，别把 TXT 写成空值。"""
    try:
        name = socket.gethostname().strip()
    except OSError:
        name = ""
    return name or "StockLoc"


@dataclass(frozen=True)
class ServerIdentity:
    """一台电脑上的一个库在手机眼里的身份。"""

    server_id: str
    name: str
    path: Path
    device: str
    machine: str

    @property
    def short_id(self) -> str:
        """mDNS 实例名里的短 id。"""
        return self.server_id[:6]


def _read(path: Path) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(path: Path, payload: dict) -> None:
    """原子写：写坏了也不会留下半截 JSON，手机不会因此换标识。"""
    with _LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)


def load_server_identity(
    db_path: str | Path,
    device_id: str,
    *,
    name: str | None = None,
    machine: str | None = None,
    clash: bool = False,
) -> ServerIdentity:
    """读（或算并缓存）server_id；文件坏了、目录只读都不抛异常，返回内存值。

    name 默认主机名；machine 默认 ``machine_fingerprint()``（测试可显式传，
    用来模拟「data 目录被拷到另一台电脑」）；clash=True 表示库自己已经认定
    这个设备标识被另一台机器用过（``store.device.clash``）。
    """
    path = server_file(db_path)
    device = str(device_id or "").strip().lower()
    fingerprint = machine if machine is not None else machine_fingerprint()
    raw = _read(path)
    cached = str(raw.get("server_id") or "").lower()

    same_db = str(raw.get("device") or "").lower() == device
    same_machine = str(raw.get("machine") or "") == fingerprint

    if _HEX16.match(cached) and same_db and same_machine:
        server_id = cached
    elif clash or (same_db and raw.get("machine") and not same_machine):
        # data 目录被拷到了另一台电脑：换一个只属于本机的新标识。
        server_id = derive_copied_id(device, fingerprint)
    else:
        server_id = derive_server_id(device)

    if server_id != cached or not same_db or not same_machine:
        payload = {
            "server_id": server_id,
            "device": device,
            "machine": fingerprint,
            "created": str(raw.get("created") or now_utc()),
            "updated": now_utc(),
        }
        try:
            _write(path, payload)
        except OSError:
            # 数据目录只读：这次仍然用算出来的值，只是下次启动要重算。
            pass

    return ServerIdentity(
        server_id=server_id,
        name=(name or "").strip() or server_name(),
        path=path,
        device=device,
        machine=fingerprint,
    )
