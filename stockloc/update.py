"""电脑端 OTA：从 Gitee 读版本清单、下载安装包、校验后交给安装器。

契约（发布流程与这里共用，别改字段名）::

    {
      "version": "0.3.0",              # 语义化版本，可带 -beta
      "notes": "本次更新说明，可多行",
      "size": 81234567,                # 兼容字段：Windows 安装包字节数
      "sha256": "小写 hex",             # 兼容字段：Windows 安装包 sha256
      "url": "https://gitee.com/<owner>/<repo>/releases/download/v0.3.0/StockLoc-Setup-0.3.0.exe",
      "channels": {"stable": "0.3.0"},  # 预留；当前只用 version
      "platforms": {                    # 三端共用一份清单，各自取自己的包
        "windows": {"version": "0.3.0", "kind": "exe", "size": 81234567,
                    "sha256": "...", "url": "https://gitee.com/.../StockLoc-Setup-0.3.0.exe"},
        "macos":   {"version": "0.3.0", "kind": "dmg", "size": 90123456,
                    "sha256": "...", "url": "https://gitee.com/.../StockLoc-0.3.0.dmg"},
        "android": {"version": "1.2.0", "version_code": 29, "kind": "apk", "size": 23456789,
                    "sha256": "...", "url": "https://gitee.com/.../app-29.apk"}
      }
    }

顶层的 ``version/size/sha256/url`` 永远跟 Windows 包一致，这样还没升级的旧
客户端（以及只认扁平字段的脚本）继续能更新；新客户端按 ``platforms`` 取自己
平台那份。三个平台各写各的 ``version``，安卓按 ``version_code`` 递增判断新旧。

清单固定放在仓库根目录 ``update.json``，地址
``https://gitee.com/<owner>/<repo>/raw/main/update.json``；下载只用清单里的
``url``（Gitee Releases 附件），不拼接、不猜路径。

安全边界：

* 清单与安装包只走 https（本地回环地址例外，供测试假服务器用）；
* 清单里的下载地址必须属于同一个 Gitee 仓库的 ``releases/download``；
* sha256 不符不安装（调用方删文件并报错）；
* 不静默安装：只有用户点「安装并重启」才调 :func:`launch_installer`；
* 自动检查失败不弹窗，只有手动检查才把错误给用户看。
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import __version__

# 发布仓库：Gitee 公开仓库。换仓库时改这两行，或让用户在「检查更新」里覆盖。
OWNER = "lfsm66"
REPO = "YuanJianCunChu"
DEFAULT_MANIFEST_URL = (
    "https://gitee.com/lfsm66/YuanJianCunChu/raw/main/update.json"
)
MANIFEST_PATH = "update.json"

# 三端统一清单里的平台键；与 ``platforms`` 对象的键一一对应。
PLATFORM_WINDOWS = "windows"
PLATFORM_MACOS = "macos"
PLATFORM_ANDROID = "android"
PLATFORMS = (PLATFORM_WINDOWS, PLATFORM_MACOS, PLATFORM_ANDROID)
PLATFORM_NAMES = {
    PLATFORM_WINDOWS: "Windows",
    PLATFORM_MACOS: "macOS",
    PLATFORM_ANDROID: "Android",
}
# 各平台认的安装包后缀；发布脚本与检查更新共用，免得两边写岔。
PLATFORM_SUFFIXES = {
    PLATFORM_WINDOWS: (".exe", ".msi"),
    PLATFORM_MACOS: (".dmg", ".pkg"),
    PLATFORM_ANDROID: (".apk",),
}

CHUNK = 256 * 1024
DOWNLOAD_RETRIES = 2
RETRY_DELAYS = (0.4, 1.0)
MAX_MANIFEST_BYTES = 2 * 1024 * 1024
_USER_AGENT = f"StockLoc/{__version__} (Gitee OTA)"

# Inno Setup：静默但保留进度窗口（/SILENT），抑制安装器自己的消息框；
# /CLOSEAPPLICATIONS 关掉占用目标文件的进程，/RESTARTAPPLICATIONS 尽量重启它们；
# /SP- 去掉开头的「This will install...」确认。
# https://jrsoftware.org/ishelp/topic_setupcmdline.htm
INSTALL_ARGS = (
    "/SILENT",
    "/SUPPRESSMSGBOXES",
    "/CLOSEAPPLICATIONS",
    "/RESTARTAPPLICATIONS",
    "/SP-",
)

_OPENER: urllib.request.OpenerDirector | None = None
_VERSION_RE = re.compile(r"^v?(\d+(?:\.\d+)*)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$")
_SHA_RE = re.compile(r"^[0-9a-fA-F]{64}$")


class UpdateError(RuntimeError):
    """检查/下载/安装失败；message 已经是给用户看的中文。"""


class UpdateCancelled(RuntimeError):
    """用户点了取消；调用方按「什么都没发生」处理。"""


# ---------------- 配置 ----------------
def _settings():
    """测试可替换的 QSettings 入口；生产固定 ``stockloc/update``。"""
    from PySide6.QtCore import QSettings

    return QSettings("stockloc", "update")


def normalize_repo(text: str) -> str:
    """接受 ``owner/repo``、仓库网页地址或 git 远端，返回 ``owner/repo``。

    认不出来返回空字符串（调用方回退默认仓库）。
    """
    raw = (text or "").strip()
    if not raw:
        return ""
    # git@gitee.com:owner/repo.git → owner/repo
    raw = re.sub(r"^[^/@]+@[^:/]+:", "", raw)
    path = urllib.parse.urlsplit(raw).path if "://" in raw else raw
    path = path.split("?", 1)[0].split("#", 1)[0].strip("/")
    if path.endswith(".git"):
        path = path[:-4]
    segments = [seg for seg in path.split("/") if seg]
    # 网页地址会带 /tree/main 之类后缀，只认前两段。
    if len(segments) < 2:
        return ""
    owner, repo = segments[0], segments[1]
    for part in (owner, repo):
        if not part or any(ch in part for ch in " \\:@?#"):
            return ""
    return f"{owner}/{repo}"


def default_repo() -> str:
    return f"{OWNER}/{REPO}"


def load_repo() -> str:
    """设置里覆盖的仓库；没填或填坏时回退默认（不再禁用检查更新）。"""
    try:
        raw = str(_settings().value("repo", "") or "")
    except Exception:
        raw = ""
    return normalize_repo(raw) or default_repo()


def save_repo(text: str) -> str:
    """保存覆盖仓库；空/等于默认时删掉覆盖项，返回生效的 ``owner/repo``。"""
    repo = normalize_repo(text)
    store = _settings()
    if repo and repo.lower() == default_repo().lower():
        repo = default_repo()
    if not repo:
        store.remove("repo")
    else:
        store.setValue("repo", repo)
    store.sync()
    return repo or default_repo()


def auto_check_enabled() -> bool:
    """启动后 5 秒的静默检查是否开启（默认开）。"""
    try:
        value = str(_settings().value("auto_check", "true") or "true")
    except Exception:
        return True
    return value.strip().lower() not in ("0", "false", "no", "off")


def save_auto_check(enabled: bool) -> None:
    """设置页的「启动时自动检查更新」开关；下次启动生效（当次已排好的定时器不动）。"""
    store = _settings()
    store.setValue("auto_check", "true" if enabled else "false")
    store.sync()


def manifest_url(repo: str | None = None) -> str:
    """清单地址；``repo`` 为空/不合法时回退默认仓库。"""
    target = normalize_repo(repo) if repo is not None else load_repo()
    if not target:
        target = default_repo()
    if target.lower() == default_repo().lower():
        return DEFAULT_MANIFEST_URL
    return f"https://gitee.com/{target}/raw/main/{MANIFEST_PATH}"


def release_page(repo: str | None = None) -> str:
    target = normalize_repo(repo) if repo is not None else load_repo()
    if not target:
        target = default_repo()
    return f"https://gitee.com/{target}/releases"


def current_version() -> str:
    return __version__


def platform_key(platform: str | None = None) -> str:
    """当前（或指定）平台在清单 ``platforms`` 里的键。

    只认识 windows / macos / android；其它系统（Linux 开发机）按 windows
    处理——桌面端只有那两个平台有安装包，Linux 上本来也不装。
    """
    if platform:
        key = platform.strip().lower()
        if key in ("darwin", "mac", "osx", "macos"):
            return PLATFORM_MACOS
        if key in ("win", "win32", "win64", "windows"):
            return PLATFORM_WINDOWS
        if key in ("apk", "android"):
            return PLATFORM_ANDROID
        return key
    if sys.platform == "darwin":
        return PLATFORM_MACOS
    if sys.platform == "win32":
        return PLATFORM_WINDOWS
    return PLATFORM_WINDOWS


def platform_label(key: str) -> str:
    return PLATFORM_NAMES.get(key, key or "本机")


# ---------------- 版本比较 ----------------
def parse_version(text: str) -> tuple[tuple[int, ...], tuple[tuple[int, object], ...] | None]:
    """拆成语义化版本：核心数字 + 预发布标识（无预发布为 None）。

    支持 ``0.10.0``、``v1.2``、``1.0.0-beta.2``、``1.0.0+build``。
    """
    cleaned = (text or "").strip()
    match = _VERSION_RE.match(cleaned)
    if not match:
        raise UpdateError(f"版本号格式不正确：{text!r}")
    core = tuple(int(part) for part in match.group(1).split("."))
    pre_text = match.group(2)
    if pre_text is None:
        return core, None
    if not pre_text:
        raise UpdateError(f"版本号格式不正确：{text!r}")
    identifiers: list[tuple[int, object]] = []
    for item in pre_text.split("."):
        if not item:
            raise UpdateError(f"版本号格式不正确：{text!r}")
        if item.isdigit():
            identifiers.append((0, int(item)))
        else:
            identifiers.append((1, item))
    return core, tuple(identifiers)


def _version_key(text: str) -> tuple[tuple[int, ...], tuple[int, tuple]]:
    core, pre = parse_version(text)
    padded = tuple(core) + (0,) * max(0, 8 - len(core))
    if pre is None:
        return padded, (1, ())
    return padded, (0, pre)


def compare_version(cur: str, new: str) -> int:
    """语义化比较：``0.9.0 < 0.10.0``、``1.0.0-beta < 1.0.0``；返回 -1/0/1。"""
    left = _version_key(cur)
    right = _version_key(new)
    return (left > right) - (left < right)


# ---------------- 清单 ----------------
@dataclass(frozen=True)
class Package:
    """某个平台的安装包信息。"""

    platform: str
    version: str = ""
    url: str = ""
    size: int = 0
    sha256: str = ""
    kind: str = ""
    version_code: int = 0
    min_version: str = ""

    @property
    def ready(self) -> bool:
        """填好了 url/size/sha256，可以下载。"""
        return bool(self.url and self.sha256 and self.size > 0)


@dataclass(frozen=True)
class Manifest:
    version: str
    notes: str = ""
    size: int = 0
    sha256: str = ""
    url: str = ""
    channels: dict[str, str] = field(default_factory=dict)
    platforms: dict[str, Package] = field(default_factory=dict)

    @property
    def published(self) -> bool:
        """清单是否已经填好安装包信息（模板里 url/size/sha256 留空）。"""
        return bool(self.url and self.sha256 and self.size > 0)

    def package_for(self, platform: str | None = None) -> Package | None:
        """取指定平台的包；清单里没有就回退顶层扁平字段（旧清单）。"""
        key = platform_key(platform)
        found = self.platforms.get(key)
        if found is not None and found.ready:
            return found
        if key == PLATFORM_WINDOWS and self.published:
            return Package(
                platform=PLATFORM_WINDOWS,
                version=self.version,
                url=self.url,
                size=self.size,
                sha256=self.sha256,
                kind=Path(urllib.parse.urlsplit(self.url).path).suffix.lstrip(".")
                or "exe",
            )
        return found if found is not None and found.ready else None

    def has_update(
        self,
        platform: str | None = None,
        current: str = "",
        current_code: int = 0,
    ) -> bool:
        """这个平台有没有更新的包。

        ``current`` 是当前版本名（留空用本机版本）；安卓先比 ``version_code``，
        没有 code 时退回比版本名。清单里没有该平台的包返回 False。
        """
        package = self.package_for(platform)
        if package is None:
            return False
        key = platform_key(platform)
        if key == PLATFORM_ANDROID and package.version_code and current_code:
            return package.version_code > current_code
        base = current or current_version()
        try:
            return compare_version(base, package.version or self.version) < 0
        except UpdateError:
            # 版本号写坏了就当成有新版本，让用户自己决定要不要装。
            return True


def _opener() -> urllib.request.OpenerDirector:
    global _OPENER
    if _OPENER is None:
        _OPENER = urllib.request.build_opener()
    return _OPENER


def _host_of(url: str) -> str:
    try:
        return (urllib.parse.urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _is_loopback(url: str) -> bool:
    return _host_of(url) in ("127.0.0.1", "localhost", "::1")


def _check_url(url: str, what: str) -> str:
    """只允许 https；回环 http 仅用于本地假服务器（测试）。"""
    value = (url or "").strip()
    try:
        parts = urllib.parse.urlsplit(value)
    except ValueError as exc:
        raise UpdateError(f"{what}地址不合法：{value}") from exc
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise UpdateError(f"{what}地址不合法：{value}")
    if parts.scheme == "http" and not _is_loopback(value):
        raise UpdateError(f"{what}必须走 https，已拒绝：{value}")
    return value


def _repo_from_url(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    segments = [urllib.parse.unquote(seg) for seg in parts.path.split("/") if seg]
    if len(segments) < 2:
        return ""
    return f"{segments[0]}/{segments[1]}"


def check_download_url(url: str, repo: str = "") -> str:
    """下载地址必须属于同一个 Gitee 仓库的 Releases 附件。"""
    value = _check_url(url, "下载")
    if _is_loopback(value):
        return value
    host = _host_of(value)
    if not (host == "gitee.com" or host.endswith(".gitee.com")):
        raise UpdateError(f"下载地址不在 Gitee：{value}")
    target = normalize_repo(repo) or default_repo()
    if _repo_from_url(value).lower() != target.lower():
        raise UpdateError(f"下载地址不属于 {target}：{value}")
    if "/releases/download/" not in urllib.parse.urlsplit(value).path:
        raise UpdateError(f"下载地址不是 Release 附件：{value}")
    return value


def _make_package(raw: dict, platform: str, fallback_version: str, repo: str) -> Package:
    """把一个 ``platforms.<key>`` 对象校验成 :class:`Package`。

    字段允许缺省：没填 url/sha256/size 的平台视为「这次没给这个平台发包」，
    客户端会跳过它而不是报错。
    """
    if not isinstance(raw, dict):
        raise UpdateError(f"检查更新失败：platforms.{platform} 应该是对象")

    version = str(raw.get("version") or fallback_version or "").strip()
    if not version:
        raise UpdateError(f"检查更新失败：platforms.{platform} 缺少 version")
    parse_version(version)

    url = str(raw.get("url") or "").strip()
    sha = str(raw.get("sha256") or "").strip()
    size = _size_field(raw.get("size", 0), f"platforms.{platform}.size")
    if url:
        check_download_url(url, repo)
    if sha and not _SHA_RE.match(sha):
        raise UpdateError(
            f"检查更新失败：platforms.{platform}.sha256 应为 64 位十六进制"
        )
    if bool(url) != bool(sha) or (url and not size):
        raise UpdateError(
            f"检查更新失败：platforms.{platform} 的 url / size / sha256 要么都填，要么都留空"
        )

    kind = str(raw.get("kind") or "").strip().lower()
    if not kind and url:
        kind = Path(urllib.parse.urlsplit(url).path).suffix.lstrip(".").lower()
    allowed = PLATFORM_SUFFIXES.get(platform)
    if kind and allowed and not kind.startswith(tuple(s.lstrip(".") for s in allowed)):
        raise UpdateError(
            f"检查更新失败：platforms.{platform} 的安装包类型 {kind!r} 不对，"
            f"应为 {'/'.join(allowed)}"
        )

    code = _size_field(raw.get("version_code", 0), f"platforms.{platform}.version_code")
    return Package(
        platform=platform,
        version=version,
        url=url,
        size=size,
        sha256=sha.lower(),
        kind=kind,
        version_code=code,
        min_version=str(raw.get("min_version") or "").strip(),
    )


def _size_field(value, name: str) -> int:
    """把 size / version_code 这类非负整数解析出来；写坏就报中文错。"""
    if isinstance(value, bool):
        raise UpdateError(f"检查更新失败：{name} 不是整数")
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return 0
        if not text.isdigit():
            raise UpdateError(f"检查更新失败：{name} 不是整数")
        return int(text)
    if isinstance(value, int):
        number = value
    elif value is None:
        return 0
    else:
        raise UpdateError(f"检查更新失败：{name} 不是整数")
    if number < 0:
        raise UpdateError(f"检查更新失败：{name} 不能是负数")
    return number


def parse_manifest(data: bytes | str, *, repo: str = "") -> Manifest:
    if isinstance(data, bytes):
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise UpdateError("检查更新失败：清单不是 UTF-8 文本") from exc
    else:
        text = data
    try:
        raw = json.loads(text)
    except (json.JSONDecodeError, TypeError) as exc:
        raise UpdateError(f"检查更新失败：清单不是合法 JSON（{exc}）") from exc
    if not isinstance(raw, dict):
        raise UpdateError("检查更新失败：清单顶层应为对象")

    platforms_raw = raw.get("platforms") or {}
    if platforms_raw and not isinstance(platforms_raw, dict):
        raise UpdateError("检查更新失败：platforms 应该是对象")

    # 顶层 version 可以省略：三端都写了各自版本时，取 Windows 的（或第一个）。
    version = str(raw.get("version") or "").strip()
    if not version and isinstance(platforms_raw, dict):
        for key in (PLATFORM_WINDOWS, *PLATFORMS):
            entry = platforms_raw.get(key)
            if isinstance(entry, dict) and str(entry.get("version") or "").strip():
                version = str(entry.get("version")).strip()
                break
    if not version:
        raise UpdateError("检查更新失败：清单缺少 version")
    parse_version(version)  # 格式不对直接抛 UpdateError

    notes = raw.get("notes") or ""
    if not isinstance(notes, str):
        notes = str(notes)

    channels_raw = raw.get("channels") or {}
    channels: dict[str, str] = {}
    if isinstance(channels_raw, dict):
        channels = {
            str(key): str(value)
            for key, value in channels_raw.items()
            if value not in (None, "")
        }

    platforms: dict[str, Package] = {}
    if isinstance(platforms_raw, dict):
        for key, entry in platforms_raw.items():
            name = platform_key(str(key))
            if name not in PLATFORMS:
                continue
            platforms[name] = _make_package(entry, name, version, repo)

    size = _size_field(raw.get("size", 0), "size")
    sha = str(raw.get("sha256") or "").strip()
    if sha and not _SHA_RE.match(sha):
        raise UpdateError("检查更新失败：sha256 应为 64 位十六进制")
    sha = sha.lower()

    url = str(raw.get("url") or "").strip()
    if url:
        check_download_url(url, repo)
    if bool(url) != bool(sha) or (url and not size):
        raise UpdateError("检查更新失败：url / size / sha256 要么都填，要么都留空")

    # 新清单可以只写 platforms.windows：顶层字段自动补齐，旧客户端照样能升级。
    win = platforms.get(PLATFORM_WINDOWS)
    if win is not None and win.ready:
        if not url:
            url, size, sha = win.url, win.size, win.sha256
        if not version:
            version = win.version

    return Manifest(
        version=version,
        notes=notes,
        size=size,
        sha256=sha,
        url=url,
        channels=channels,
        platforms=platforms,
    )


def fetch_manifest(url: str | None = None, timeout: float = 15.0, *, repo: str = "") -> Manifest:
    """拉 ``update.json``；网络/格式错误都转成中文 ``UpdateError``。"""
    target = _check_url(url or manifest_url(repo or None), "清单")
    request = urllib.request.Request(target, headers={"User-Agent": _USER_AGENT})
    try:
        with _opener().open(request, timeout=timeout) as response:
            body = response.read(MAX_MANIFEST_BYTES + 1)
    except urllib.error.HTTPError as exc:
        exc.close()
        if exc.code == 404:
            raise UpdateError(
                "检查更新失败：Gitee 上还没有 update.json（HTTP 404）"
            ) from exc
        if exc.code in (401, 403):
            raise UpdateError(
                f"检查更新失败：Gitee 拒绝访问清单（HTTP {exc.code}），仓库可能是私有的"
            ) from exc
        raise UpdateError(f"检查更新失败：Gitee 返回 HTTP {exc.code}") from exc
    except (urllib.error.URLError, socket.timeout, TimeoutError) as exc:
        reason = getattr(exc, "reason", exc)
        raise UpdateError(f"检查更新失败：无法访问 Gitee（{reason}）") from exc
    except OSError as exc:
        raise UpdateError(f"检查更新失败：无法访问 Gitee（{exc}）") from exc
    if len(body) > MAX_MANIFEST_BYTES:
        raise UpdateError("检查更新失败：清单过大，已拒绝")
    return parse_manifest(body, repo=repo)


# ---------------- 下载 / 校验 ----------------
def _cancelled(cancel) -> bool:
    return cancel is not None and cancel.is_set()


def _pause(cancel, seconds: float) -> None:
    if cancel is not None:
        if cancel.wait(seconds):
            raise UpdateCancelled("已取消")
    else:
        time.sleep(seconds)


def download(
    url: str,
    dest: str | Path,
    on_progress: Callable[[int, int], None] | None = None,
    cancel=None,
) -> Path:
    """流式下载到 ``dest``，256 KB 一块；失败重试 2 次；可取消。

    ``on_progress(已下载字节, 总字节)``，总字节未知时为 0。
    取消抛 :class:`UpdateCancelled`，最终失败抛 :class:`UpdateError`。
    """
    target_url = _check_url(url, "下载")
    target = Path(dest)
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    progress = on_progress or (lambda done, total: None)
    last_error: Exception | None = None

    for attempt in range(DOWNLOAD_RETRIES + 1):
        if _cancelled(cancel):
            raise UpdateCancelled("已取消")
        if attempt:
            _pause(cancel, RETRY_DELAYS[min(attempt - 1, len(RETRY_DELAYS) - 1)])
            if _cancelled(cancel):
                raise UpdateCancelled("已取消")
        done = 0
        total = 0
        progress(0, 0)
        request = urllib.request.Request(target_url, headers={"User-Agent": _USER_AGENT})
        try:
            with _opener().open(request, timeout=30.0) as response:
                total = int(response.headers.get("Content-Length") or 0)
                with open(partial, "wb") as handle:
                    while True:
                        if _cancelled(cancel):
                            raise UpdateCancelled("已取消")
                        chunk = response.read(CHUNK)
                        if not chunk:
                            break
                        handle.write(chunk)
                        done += len(chunk)
                        progress(done, total)
            if total and done != total:
                raise UpdateError(f"下载不完整：期望 {total} 字节，实际 {done} 字节")
            os.replace(partial, target)
            progress(done, total or done)
            return target
        except UpdateCancelled:
            partial.unlink(missing_ok=True)
            raise
        except urllib.error.HTTPError as exc:
            exc.close()
            partial.unlink(missing_ok=True)
            if exc.code in (401, 403, 404, 410):
                raise UpdateError(
                    f"下载失败：安装包地址不可用（HTTP {exc.code}），可能还没上传到 Gitee Release"
                ) from exc
            last_error = exc
        except (urllib.error.URLError, http.client.HTTPException, socket.timeout, TimeoutError, ConnectionError) as exc:
            partial.unlink(missing_ok=True)
            last_error = exc
        except OSError as exc:
            # 磁盘满、无权限、杀软拦截都会落在这里；重试没意义，但统一出口。
            partial.unlink(missing_ok=True)
            if isinstance(exc, PermissionError):
                raise UpdateError(
                    f"下载失败：写入被拒绝，可能被杀毒软件拦截：{target}"
                ) from exc
            raise UpdateError(f"下载失败：写入 {target} 出错（{exc}）") from exc
        except UpdateError as exc:
            partial.unlink(missing_ok=True)
            last_error = exc

    if isinstance(last_error, UpdateError):
        raise UpdateError(f"{last_error}（已重试 {DOWNLOAD_RETRIES} 次）")
    detail = str(last_error) if last_error else "网络中断"
    raise UpdateError(f"下载失败：{detail}（已重试 {DOWNLOAD_RETRIES} 次）")


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify(path: str | Path, size: int, sha256: str) -> tuple[bool, str]:
    """校验大小与 sha256；返回 ``(通过?, 中文原因)``。空 sha256 视为不通过。"""
    target = Path(path)
    if not target.is_file():
        return False, f"安装包不存在：{target}"
    actual_size = target.stat().st_size
    if actual_size <= 0:
        return False, "安装包是空文件，可能被杀毒软件拦截"
    expected_size = int(size or 0)
    if expected_size and actual_size != expected_size:
        return False, f"大小不符：期望 {expected_size} 字节，实际 {actual_size} 字节"
    expected_sha = (sha256 or "").strip().lower()
    if not expected_sha:
        return False, "清单缺少 sha256，无法校验安装包"
    actual_sha = sha256_file(target)
    if actual_sha != expected_sha:
        return False, "sha256 校验失败，安装包可能损坏或被篡改"
    return True, ""


# ---------------- 安装 ----------------
def install_command(path: str | Path) -> tuple[str, str]:
    """返回 ``(可执行文件, 参数串)``，给 ShellExecute 用。"""
    target = Path(path)
    if sys.platform == "win32" and target.suffix.lower() in (".bat", ".cmd"):
        # 测试用假安装器；生产是 .exe，走 ShellExecute 的真实文件关联。
        return "cmd.exe", f'/c ""{target}" {" ".join(INSTALL_ARGS)}"'
    return str(target), " ".join(INSTALL_ARGS)


def launch_installer(path: str | Path) -> None:
    """启动 Inno Setup 安装包；失败抛 ``UpdateError``（带手动安装路径）。

    用 ShellExecute（Windows）而不是 ``subprocess``：Inno 安装包通常带
    ``requireAdministrator`` 清单，直接 CreateProcess 会 WinError 740，而
    ShellExecute 会正常弹 UAC。用户取消 UAC / 杀软拦截时抛出可读错误，
    由界面提示「手动运行」。
    """
    target = Path(path)
    if not target.is_file():
        raise UpdateError(f"安装包不存在：{target}")

    if sys.platform == "win32":
        import ctypes

        program, params = install_command(target)
        show = 0 if target.suffix.lower() in (".bat", ".cmd") else 1
        result = ctypes.windll.shell32.ShellExecuteW(
            None, "open", program, params, str(target.parent), show
        )
        code = int(result or 0)
        if code <= 32:
            if code in (5, 1223):
                raise UpdateError(
                    "安装没有启动：管理员确认被取消。\n"
                    f"可以手动双击安装包完成更新：{target}"
                )
            raise UpdateError(
                f"安装没有启动（ShellExecute 返回 {code}），可能被杀毒软件拦截。\n"
                f"可以手动双击安装包完成更新：{target}"
            )
        return

    if sys.platform == "darwin":
        try:
            subprocess.Popen(["open", str(target)])
        except OSError as exc:
            raise UpdateError(
                f"安装没有启动（{exc}）。\n可以手动打开安装包：{target}"
            ) from exc
        return

    try:
        subprocess.Popen([str(target), *INSTALL_ARGS])
    except OSError as exc:
        raise UpdateError(
            f"安装没有启动（{exc}）。\n可以手动打开安装包：{target}"
        ) from exc
