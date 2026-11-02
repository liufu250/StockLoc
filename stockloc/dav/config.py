"""WebDAV 同步的配置与凭据。

* 地址 / 账号 / 库标识 / 启用开关存 ``QSettings("stockloc", "dav")``；
* 密码用系统凭据保护后存同一个 QSettings 值（写法参考 ``ai_client._protect_key``）：
  Windows 走 DPAPI，macOS 走钥匙串（``security`` 命令，服务名 ``stockloc.dav``），
  其它平台退化为 base64（仅用于开发机，Mac/Win 不会走到）。

默认 **不启用**。未启用时 UI 不会构造任何网络对象，也就不会发请求。
"""

from __future__ import annotations

import base64
import ctypes
import subprocess
import sys
from dataclasses import dataclass, field

ORG = "stockloc"
APP = "dav"
KEYCHAIN_SERVICE = "stockloc.dav"
KEYCHAIN_ACCOUNT = "webdav"


class DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi(data: bytes, protect: bool) -> bytes:
    """Windows DPAPI；与 ai_client 里那份实现相同，但这里不 import 它（避免拖进 PIL/OCR）。"""
    if not data:
        return b""
    buffer = ctypes.create_string_buffer(data)
    in_blob = DATA_BLOB(
        len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))
    )
    out_blob = DATA_BLOB()
    crypt = (
        ctypes.windll.crypt32.CryptProtectData
        if protect
        else ctypes.windll.crypt32.CryptUnprotectData
    )
    args = (ctypes.byref(in_blob), None, None, None, None, 1, ctypes.byref(out_blob))
    if not crypt(*args):
        raise OSError("Windows 凭据加密失败")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out_blob.pbData)


def _keychain_store(secret: str) -> None:
    subprocess.run(
        [
            "security",
            "add-generic-password",
            "-U",
            "-a",
            KEYCHAIN_ACCOUNT,
            "-s",
            KEYCHAIN_SERVICE,
            "-w",
            secret,
        ],
        check=True,
        capture_output=True,
    )


def _keychain_load() -> str:
    try:
        proc = subprocess.run(
            [
                "security",
                "find-generic-password",
                "-a",
                KEYCHAIN_ACCOUNT,
                "-s",
                KEYCHAIN_SERVICE,
                "-w",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return ""
    return proc.stdout.strip()


def protect_secret(secret: str) -> str:
    if not secret:
        return ""
    if sys.platform == "darwin":
        _keychain_store(secret)
        return "keychain"
    if sys.platform == "win32":
        return base64.b64encode(_dpapi(secret.encode("utf-8"), True)).decode("ascii")
    return "b64:" + base64.b64encode(secret.encode("utf-8")).decode("ascii")


def unprotect_secret(stored: str) -> str:
    if not stored:
        return ""
    if stored == "keychain":
        return _keychain_load()
    try:
        if stored.startswith("b64:"):
            return base64.b64decode(stored[4:]).decode("utf-8")
        return _dpapi(base64.b64decode(stored), False).decode("utf-8")
    except Exception:
        # 换了机器/换用户后 DPAPI 解不开：当作没配密码，让用户重填。
        return ""


def normalize_base_url(url: str) -> str:
    """只去空白和结尾斜杠；不改大小写与协议（WebDAV 路径可能大小写敏感）。"""
    return (url or "").strip().rstrip("/")


def normalize_library(text: str) -> str:
    """库标识会进 URL 路径：只留字母/数字/下划线/点/横线，其它字符换成横线。"""
    raw = (text or "").strip()
    cleaned = "".join(
        ch if (ch.isascii() and (ch.isalnum() or ch in "._-")) else "-" for ch in raw
    ).strip(".-")
    while "--" in cleaned:
        cleaned = cleaned.replace("--", "-")
    # 路径大小写：WebDAV 一般区分大小写，两台电脑一个填 Home 一个填 home 会变成
    # 两个库。统一小写，避免这种最难查的"看不到对方数据"。
    return cleaned.lower() or "default"


@dataclass(frozen=True)
class DavSettings:
    enabled: bool = False
    base_url: str = ""
    username: str = ""
    password: str = field(default="", repr=False)
    library: str = "default"

    @property
    def configured(self) -> bool:
        return bool(self.base_url.strip())

    def display(self) -> str:
        if not self.configured:
            return "未配置地址"
        return f"{normalize_base_url(self.base_url)} · 库 {normalize_library(self.library)}"


def load_settings() -> DavSettings:
    from PySide6.QtCore import QSettings

    settings = QSettings(ORG, APP)
    try:
        enabled = str(settings.value("enabled", "false")).lower() in (
            "1",
            "true",
            "yes",
        )
    except Exception:
        enabled = False
    return DavSettings(
        enabled=enabled,
        base_url=str(settings.value("base_url", "") or ""),
        username=str(settings.value("username", "") or ""),
        password=unprotect_secret(str(settings.value("password_enc", "") or "")),
        library=normalize_library(str(settings.value("library", "") or "default")),
    )


def save_settings(settings: DavSettings) -> None:
    from PySide6.QtCore import QSettings

    store = QSettings(ORG, APP)
    store.setValue("enabled", "true" if settings.enabled else "false")
    store.setValue("base_url", normalize_base_url(settings.base_url))
    store.setValue("username", (settings.username or "").strip())
    store.setValue("library", normalize_library(settings.library))
    if settings.password:
        try:
            store.setValue("password_enc", protect_secret(settings.password))
        except OSError:
            # 系统凭据不可用时宁可让用户下次重填，也不明文落盘。
            store.remove("password_enc")
    else:
        store.remove("password_enc")
    store.sync()
