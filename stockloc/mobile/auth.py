"""配对码与长期 token。

- 6 位一次性配对码，TTL 180 秒，按来源 IP 限速（连续错 5 次锁 5 分钟）。
- 配对成功换 secrets.token_urlsafe(32)；磁盘只存 sha256(token)。
- 记录放 <数据目录>/mobile_tokens.json，原子写；文件损坏时当作空表，不崩。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("stockloc.mobile")

CODE_TTL = 180.0
MAX_FAILS = 5
LOCK_SECONDS = 300.0
MAX_DEVICES = 8


class AuthError(Exception):
    def __init__(self, code: str, message: str, status: int = 401):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


@dataclass(frozen=True)
class PairResult:
    token: str
    token_id: str
    device_name: str


def _utc_now() -> str:
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


class AuthStore:
    def __init__(
        self,
        path: str | Path,
        *,
        clock=time.time,
        code_ttl: float = CODE_TTL,
        max_devices: int = MAX_DEVICES,
    ):
        self.path = Path(path)
        self.code_ttl = float(code_ttl)
        self.max_devices = int(max_devices)
        self._clock = clock
        self._lock = threading.RLock()
        self._devices: dict[str, dict] = {}
        self._code: str | None = None
        self._code_expires = 0.0
        self._fails: dict[str, int] = {}
        self._locked_until: dict[str, float] = {}
        self._last_save = 0.0
        self._load()

    # ---------------- 配对码 ----------------
    def issue_code(self) -> str:
        with self._lock:
            self._code = f"{secrets.randbelow(1_000_000):06d}"
            self._code_expires = self._clock() + self.code_ttl
            return self._code

    def code_info(self) -> tuple[str | None, float]:
        """返回 (当前码, 剩余秒)。过期后码为 None。"""
        with self._lock:
            if self._code is None:
                return None, 0.0
            left = self._code_expires - self._clock()
            if left <= 0:
                self._code = None
                return None, 0.0
            return self._code, left

    # ---------------- 配对 ----------------
    def pair(
        self, code: str, device_name: str = "", platform: str = "", ip: str = ""
    ) -> PairResult:
        with self._lock:
            now = self._clock()
            locked = self._locked_until.get(ip, 0.0)
            if locked > now:
                raise AuthError(
                    "pair_locked",
                    f"这台设备试错太多，请 {int(locked - now) + 1} 秒后再试",
                    429,
                )

            if self._code is None or now >= self._code_expires:
                self._code = None
                raise AuthError("pair_expired", "配对码已过期，请在电脑上刷新", 401)

            candidate = str(code).strip()
            if not (len(candidate) == 6 and candidate.isascii() and candidate.isdigit()):
                self._fail(ip, now)
                raise AuthError("pair_invalid", "配对码不对", 401)
            if not hmac.compare_digest(candidate, self._code):
                self._fail(ip, now)
                raise AuthError("pair_invalid", "配对码不对", 401)

            active = [d for d in self._devices.values() if not d.get("revoked")]
            if len(active) >= self.max_devices:
                raise AuthError(
                    "device_limit",
                    f"已配对 {self.max_devices} 台设备，请先在电脑上吊销一台",
                    409,
                )

            self._code = None
            self._fails.pop(ip, None)
            self._locked_until.pop(ip, None)

            token = secrets.token_urlsafe(32)
            digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
            token_id = digest[:8]
            while token_id in self._devices:
                token_id = digest[: len(token_id) + 1]

            name = " ".join((device_name or "").split())[:64] or "未命名设备"
            stamp = _utc_now()
            self._devices[token_id] = {
                "token_id": token_id,
                "name": name,
                "platform": " ".join((platform or "").split())[:64],
                "sha256": digest,
                "created": stamp,
                "last_seen": stamp,
                "last_ip": ip,
                "revoked": False,
            }
            self._save()
            log.info("手机设备已配对：%s (%s)", name, ip)
            return PairResult(token=token, token_id=token_id, device_name=name)

    def _fail(self, ip: str, now: float) -> None:
        count = self._fails.get(ip, 0) + 1
        self._fails[ip] = count
        if count >= MAX_FAILS:
            self._fails[ip] = 0
            self._locked_until[ip] = now + LOCK_SECONDS
            log.warning("配对码连续错误 %d 次，已锁定来源 %s", MAX_FAILS, ip)

    # ---------------- token ----------------
    def verify(self, token: str, ip: str = "") -> dict | None:
        """token 有效返回设备信息（不含哈希），否则 None。"""
        if not token or len(token) > 200:
            return None
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        with self._lock:
            for device in self._devices.values():
                if device.get("revoked"):
                    continue
                if hmac.compare_digest(device.get("sha256", ""), digest):
                    now = _utc_now()
                    device["last_seen"] = now
                    if ip:
                        device["last_ip"] = ip
                    if self._clock() - self._last_save >= 30:
                        self._save()
                    return _public(device)
        return None

    def revoke(self, token_id: str) -> bool:
        with self._lock:
            device = self._devices.get(token_id)
            if device is None:
                return False
            if not device.get("revoked"):
                device["revoked"] = True
                self._save()
                log.info("已吊销手机设备：%s", device.get("name", token_id))
            return True

    def revoke_all(self) -> int:
        with self._lock:
            count = 0
            for device in self._devices.values():
                if not device.get("revoked"):
                    device["revoked"] = True
                    count += 1
            if count:
                self._save()
            return count

    def devices(self) -> list[dict]:
        with self._lock:
            rows = [
                _public(device) | {"revoked": bool(device.get("revoked"))}
                for device in self._devices.values()
            ]
        return sorted(rows, key=lambda row: row.get("created", ""))

    @property
    def configured(self) -> bool:
        with self._lock:
            return any(not d.get("revoked") for d in self._devices.values())

    @property
    def paired_count(self) -> int:
        with self._lock:
            return sum(1 for d in self._devices.values() if not d.get("revoked"))

    # ---------------- 持久化 ----------------
    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            log.warning("配对记录读取失败，按空表处理：%s", exc)
            return
        rows = payload.get("devices") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            log.warning("配对记录格式不对，按空表处理：%s", self.path)
            return
        for row in rows:
            if not isinstance(row, dict):
                continue
            token_id = row.get("token_id")
            digest = row.get("sha256")
            if not isinstance(token_id, str) or not token_id:
                continue
            if not isinstance(digest, str) or len(digest) != 64:
                continue
            self._devices[token_id] = {
                "token_id": token_id[:16],
                "name": str(row.get("name") or "未命名设备")[:64],
                "platform": str(row.get("platform") or "")[:64],
                "sha256": digest,
                "created": str(row.get("created") or ""),
                "last_seen": str(row.get("last_seen") or ""),
                "last_ip": str(row.get("last_ip") or ""),
                "revoked": bool(row.get("revoked")),
            }

    def _save(self) -> None:
        payload = {
            "v": 1,
            "devices": [dict(device) for device in self._devices.values()],
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            text = json.dumps(payload, ensure_ascii=False, indent=1)
            tmp = self.path.with_name(self.path.name + ".tmp")
            with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.path)
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
            self._last_save = self._clock()
        except OSError as exc:
            log.error("配对记录写入失败：%s", exc)


def _public(device: dict) -> dict:
    """对外只给名字/时间/IP，哈希永远不出 AuthStore。"""
    return {
        "token_id": device.get("token_id", ""),
        "name": device.get("name", ""),
        "platform": device.get("platform", ""),
        "created": device.get("created", ""),
        "last_seen": device.get("last_seen", ""),
        "last_ip": device.get("last_ip", ""),
    }
