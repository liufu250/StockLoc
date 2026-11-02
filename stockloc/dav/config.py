"""WebDAV 同步的配置与凭据。

* 地址 / 账号 / 库标识 / 是否记住密码存 ``QSettings("stockloc", "dav")``；
* 密码用系统凭据保护后存同一个 QSettings 值（写法参考 ``ai_client._protect_key``）：
  Windows 走 DPAPI，macOS 走钥匙串（``security`` 命令，服务名 ``stockloc.dav``），
  其它平台退化为 base64（仅用于开发机，Mac/Win 不会走到）。

登录 = 用这份 WebDAV 账号验证；``remember`` 为假时 ``save_settings`` **不落盘密码**，
退出登录/清除凭据时连 macOS 钥匙串里的那一份也一起删掉。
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

# 内置同步服务：用户没有自己的服务器，默认就用坚果云 WebDAV。
# 保留结尾斜杠，拼 URL 时不会再出现 "dav" + "stockloc" 粘在一起的问题。
DAV_BASE = "https://dav.jianguoyun.com/dav/"

# 坚果云网页入口（注册向导用，手机端 mobile_app/lib/cloud/config.dart 里是同一组）：
# 注册是 /d/signup、账户页是 /d/account（「账户信息 → 安全选项 → 第三方应用管理」
# 在账户页里）。坚果云没有 /d/register 与 /d/develop，那两个地址实测返回
# HTTP 501「当前无法使用此页面」，别改回去。
SIGNUP_URL = "https://www.jianguoyun.com/d/signup"
ACCOUNT_URL = "https://www.jianguoyun.com/d/account"
LOGIN_URL = "https://www.jianguoyun.com/d/login"
TUTORIAL_URL = "https://www.jianguoyun.com/s/tutorial"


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


def _keychain_delete() -> None:
    """退出登录时把钥匙串里的密码也删掉；本来就没有时忽略错误。"""
    try:
        subprocess.run(
            [
                "security",
                "delete-generic-password",
                "-a",
                KEYCHAIN_ACCOUNT,
                "-s",
                KEYCHAIN_SERVICE,
            ],
            check=False,
            capture_output=True,
        )
    except OSError:
        pass


def delete_secret() -> None:
    """删除系统凭据里的密码（Windows 由 QSettings 里那份密文负责）。"""
    if sys.platform == "darwin":
        _keychain_delete()


def _settings():
    """测试可替换的 QSettings 入口；生产固定 ``stockloc/dav``。"""
    from PySide6.QtCore import QSettings

    return QSettings(ORG, APP)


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


def effective_base_url(url: str = "") -> str:
    """没有保存过地址时使用内置坚果云地址；返回带结尾斜杠的可显示地址。"""
    return (normalize_base_url(url) or normalize_base_url(DAV_BASE)) + "/"


def is_builtin_base_url(url: str = "") -> bool:
    return normalize_base_url(url) == normalize_base_url(DAV_BASE)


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
    remember: bool = False
    # 用户主动选过「仅本机使用，暂不同步」：下次启动直接进主窗口，不再弹登录。
    # 不保存账号/密码；与「从没登录过」区分开。
    local_only: bool = False

    @property
    def configured(self) -> bool:
        return bool(self.base_url.strip())

    @property
    def can_auto_login(self) -> bool:
        """有地址、勾了「记住密码」、而且密码真的解密出来了。"""
        return bool(
            not self.local_only
            and self.configured
            and self.remember
            and self.password
        )

    def display(self) -> str:
        if self.local_only or not self.enabled:
            return "本机模式（未同步）"
        if not self.configured:
            return "未配置地址"
        return f"{normalize_base_url(self.base_url)} · 库 {normalize_library(self.library)}"


def load_settings() -> DavSettings:
    settings = _settings()
    try:
        enabled = str(settings.value("enabled", "false")).lower() in (
            "1",
            "true",
            "yes",
        )
    except Exception:
        enabled = False
    stored_base = normalize_base_url(str(settings.value("base_url", "") or ""))
    if not stored_base:
        # 迁移：老用户没有地址就写入内置坚果云地址；有自定义地址的原样沿用。
        stored_base = normalize_base_url(DAV_BASE)
        try:
            settings.setValue("base_url", stored_base)
            settings.sync()
        except Exception:
            # 设置只读（便携盘/权限问题）时仍返回可用地址，不影响本次登录。
            pass
    base_url = stored_base
    password_enc = str(settings.value("password_enc", "") or "")
    raw_remember = settings.value("remember", None)
    if raw_remember is None:
        # 旧版本没有 remember：只要存过密码就沿用「下次免登录」，升级后不用重填。
        remember = bool(password_enc)
    else:
        remember = str(raw_remember).lower() in ("1", "true", "yes")
    local_only = str(settings.value("local_only", "false")).lower() in (
        "1",
        "true",
        "yes",
    )
    if local_only:
        # 本机模式按约定不保留任何账号；即使旧配置里残留也一并忽略。
        username = ""
        password_enc = ""
        remember = False
    else:
        username = str(settings.value("username", "") or "")
    return DavSettings(
        enabled=enabled and not local_only,
        base_url=base_url,
        username=username,
        password=unprotect_secret(password_enc),
        library=normalize_library(str(settings.value("library", "") or "default")),
        remember=remember,
        local_only=local_only,
    )


def save_settings(settings: DavSettings) -> None:
    store = _settings()
    local_only = bool(settings.local_only)
    store.setValue(
        "enabled", "true" if (settings.enabled and not local_only) else "false"
    )
    store.setValue(
        "base_url", normalize_base_url(settings.base_url) or normalize_base_url(DAV_BASE)
    )
    store.setValue("username", "" if local_only else (settings.username or "").strip())
    store.setValue("library", normalize_library(settings.library))
    store.setValue(
        "remember", "true" if (settings.remember and not local_only) else "false"
    )
    store.setValue("local_only", "true" if local_only else "false")
    if local_only:
        # 本机模式不保存账号：连旧的密码也一起清掉。
        store.remove("password_enc")
        delete_secret()
    elif settings.password and settings.remember:
        try:
            store.setValue("password_enc", protect_secret(settings.password))
        except OSError:
            # 系统凭据不可用时宁可让用户下次重填，也不明文落盘。
            store.remove("password_enc")
    else:
        store.remove("password_enc")
        if not settings.remember:
            delete_secret()
    store.sync()


def save_local_mode(*, base_url: str = "", library: str = "default") -> DavSettings:
    """选「仅本机使用」：记住这个选择，但不留下任何账号/密码。

    下次启动 ``ensure_login`` 看到 ``local_only`` 就直接进主窗口；
    主窗口的「设置 → 登录并同步…」会重新走登录并清掉这个标记。
    """
    settings = DavSettings(
        enabled=False,
        base_url=effective_base_url(base_url),
        username="",
        password="",
        library=normalize_library(library),
        remember=False,
        local_only=True,
    )
    save_settings(settings)
    return settings


def clear_credentials() -> None:
    """退出登录：删密码与「记住」开关，保留地址/账号/库标识方便下次预填。"""
    store = _settings()
    store.remove("password_enc")
    store.setValue("remember", "false")
    store.setValue("enabled", "false")
    store.remove("local_only")
    store.sync()
    delete_secret()
