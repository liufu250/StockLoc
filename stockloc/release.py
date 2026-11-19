"""三端发布：把 Windows / macOS / Android 产物汇总成一份 ``update.json``。

流程（``tools/release.py`` 调用）::

    收集产物 → 算 size/sha256 → 写 update.json →（可选）传 Gitee Release
              → 同步本机 app_dist/（手机在同一局域网直接升级）

这里只做「文件 → 清单」的纯逻辑，网络动作集中在 :func:`upload_release` 和
:func:`upload_manifest`，两者都需要 ``GITEE_TOKEN`` 环境变量；没有 token 时
脚本只写清单，提示用户手动把安装包拖到 Gitee Release 页。
"""

from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .update import (
    MANIFEST_PATH,
    PLATFORM_ANDROID,
    PLATFORM_MACOS,
    PLATFORM_WINDOWS,
    PLATFORM_SUFFIXES,
    UpdateError,
    check_download_url,
    default_repo,
    normalize_repo,
    parse_version,
)

GITEE_API = "https://gitee.com/api/v5"
_CHUNK = 1024 * 1024
_APK_RE = re.compile(r"^app-(\d{1,9})\.apk$", re.IGNORECASE)
# 只认纯数字版本号（不允许把 1.1.17-universal 里的 -universal 当成预发布标识）
_VERSION_IN_NAME = re.compile(r"(?<![\d.])(\d+\.\d+(?:\.\d+)*)(?![\d.])")
_TOKEN_ENV = "GITEE_TOKEN"


class ReleaseError(RuntimeError):
    """发布过程的错误；message 是给用户看的中文。"""


@dataclass
class Artifact:
    """一个待发布的安装包。"""

    platform: str
    path: Path
    version: str
    version_code: int = 0

    @property
    def kind(self) -> str:
        return self.path.suffix.lstrip(".").lower()

    @property
    def size(self) -> int:
        return self.path.stat().st_size

    def sha256(self) -> str:
        digest = hashlib.sha256()
        with open(self.path, "rb") as handle:
            for chunk in iter(lambda: handle.read(_CHUNK), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def entry(self, url: str) -> dict:
        data = {
            "version": self.version,
            "kind": self.kind,
            "size": self.size,
            "sha256": self.sha256(),
            "url": url,
        }
        if self.platform == PLATFORM_ANDROID and self.version_code:
            data["version_code"] = self.version_code
        return data


def guess_version(path: Path, fallback: str = "") -> str:
    """从文件名里抠版本号，如 ``StockLoc-Setup-1.2.0.exe`` → ``1.2.0``。"""
    match = _VERSION_IN_NAME.search(path.stem)
    if not match:
        return fallback
    try:
        parse_version(match.group(1))
    except UpdateError:
        return fallback
    return match.group(1)


def guess_version_code(path: Path) -> int:
    """从安卓包名/包里取 versionCode；认不出返回 0。

    优先级：APK 内的 Manifest（aapt2/apkanalyzer）> 文件名 ``app-29.apk``。
    ``StockLoc-mobile-1.1.17-universal.apk`` 这种名字里的 1.1.17 是版本名，
    不是 versionCode，不能瞎猜。
    """
    try:
        from .mobile.ota import read_apk_version

        parsed = read_apk_version(path)
    except Exception:  # noqa: BLE001 —— 缺工具/坏包都只是「认不出」
        parsed = None
    if parsed is not None and parsed[0] > 0:
        return int(parsed[0])
    match = _APK_RE.match(path.name)
    return int(match.group(1)) if match else 0


def read_pubspec_version(path: str | Path = "mobile_app/pubspec.yaml") -> tuple[str, int]:
    """读 Flutter 的 ``version: 1.1.17+28``，返回 ``(版本名, versionCode)``。

    读不到返回 ``("", 0)``；只在打不出 aapt 信息时兜底。
    """
    target = Path(path)
    try:
        text = target.read_text(encoding="utf-8")
    except OSError:
        return "", 0
    match = re.search(r"^version:\s*([^\s#]+)", text, re.MULTILINE)
    if not match:
        return "", 0
    name, _, code = match.group(1).partition("+")
    try:
        return name.strip(), int(code.strip() or 0)
    except ValueError:
        return name.strip(), 0


def guess_version_name(path: Path, fallback: str = "") -> str:
    """安卓包显示用的版本名：先看包名里的纯数字版本，再退回文件名规则。"""
    match = _VERSION_IN_NAME.search(path.stem)
    return match.group(1) if match else fallback


def _platform_of(path: Path) -> str:
    suffix = path.suffix.lower()
    for platform, allowed in PLATFORM_SUFFIXES.items():
        if suffix in allowed:
            return platform
    return ""


def collect(
    dist: str | Path = "dist",
    mobile_dist: str | Path = "mobile_app/dist",
    *,
    version: str = "",
) -> dict[str, Artifact]:
    """扫 ``dist/`` 与安卓产物目录，一个平台取最新的一份。

    同名格式取修改时间最新的：发布前刚打的包一定比旧包新。找不到某个平台
    不算错——三端可以分批发，清单里缺的平台客户端会自己跳过。
    """
    found: dict[str, Artifact] = {}
    android_name, android_code = read_pubspec_version()
    for folder in (Path(dist), Path(mobile_dist)):
        if not folder.is_dir():
            continue
        for path in folder.iterdir():
            if not path.is_file():
                continue
            platform = _platform_of(path)
            if not platform:
                continue
            current = found.get(platform)
            if current is not None and current.path.stat().st_mtime >= path.stat().st_mtime:
                continue
            if platform == PLATFORM_ANDROID:
                # 安卓包的版本名/versionCode 得从包里读，不能拿桌面端的版本号。
                found[platform] = Artifact(
                    platform=platform,
                    path=path,
                    version=guess_version_name(path, android_name),
                    version_code=guess_version_code(path) or android_code,
                )
            else:
                found[platform] = Artifact(
                    platform=platform,
                    path=path,
                    version=version or guess_version(path, __version__),
                )
    return found


def release_asset_url(repo: str, tag: str, filename: str) -> str:
    target = normalize_repo(repo) or default_repo()
    return f"https://gitee.com/{target}/releases/download/{tag}/{urllib.parse.quote(filename)}"


def build_manifest(
    version: str,
    notes: str,
    artifacts: dict[str, Artifact],
    *,
    repo: str = "",
    tag: str = "",
    published_at: str = "",
    channel: str = "stable",
) -> dict:
    """拼出三端清单。顶层扁平字段取 Windows 包，兼容旧客户端。"""
    parse_version(version)
    target = normalize_repo(repo) or default_repo()
    tag = tag or f"v{version}"
    platforms: dict[str, dict] = {}
    for platform in (PLATFORM_WINDOWS, PLATFORM_MACOS, PLATFORM_ANDROID):
        artifact = artifacts.get(platform)
        if artifact is None:
            continue
        url = release_asset_url(target, tag, artifact.path.name)
        check_download_url(url, target)
        entry = artifact.entry(url)
        if platform != PLATFORM_ANDROID and version:
            entry["version"] = version
        platforms[platform] = entry

    data: dict = {
        "version": version,
        "notes": notes or "",
        "channels": {channel: version},
        "platforms": platforms,
    }
    win = platforms.get(PLATFORM_WINDOWS)
    if win is not None:
        data["size"] = win["size"]
        data["sha256"] = win["sha256"]
        data["url"] = win["url"]
    else:
        data["size"] = 0
        data["sha256"] = ""
        data["url"] = ""
    data["published_at"] = published_at or datetime.now(timezone.utc).astimezone().isoformat(
        timespec="seconds"
    )
    return data


def write_manifest(path: str | Path, data: dict) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    target.write_text(text, encoding="utf-8")
    return target


# ---------------- Gitee ----------------
def _token() -> str:
    return str(os.environ.get(_TOKEN_ENV) or "").strip()


def has_token() -> bool:
    return bool(_token())


def _request(
    url: str,
    data: bytes | None = None,
    headers: dict | None = None,
    method: str | None = None,
    timeout: float = 60.0,
) -> dict:
    request = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read()
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:400]
        except Exception:  # noqa: BLE001
            pass
        exc.close()
        raise ReleaseError(f"Gitee 接口返回 HTTP {exc.code}：{detail or exc.reason}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ReleaseError(f"连不上 Gitee：{exc}") from exc
    if not body:
        return {}
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ReleaseError(f"Gitee 返回的不是 JSON：{exc}") from exc


def find_release(repo: str, tag: str) -> dict | None:
    target = normalize_repo(repo) or default_repo()
    url = f"{GITEE_API}/repos/{target}/releases/tags/{urllib.parse.quote(tag)}"
    url += "?" + urllib.parse.urlencode({"access_token": _token()})
    try:
        return _request(url)
    except ReleaseError as exc:
        if "HTTP 404" in str(exc):
            return None
        raise


def ensure_release(repo: str, tag: str, name: str, body: str) -> dict:
    """有同名 tag 的 Release 就复用，没有就新建。"""
    existing = find_release(repo, tag)
    if existing:
        return existing
    target = normalize_repo(repo) or default_repo()
    payload = urllib.parse.urlencode(
        {
            "access_token": _token(),
            "tag_name": tag,
            "name": name or tag,
            "body": body or "",
            "target_commitish": "main",
        }
    ).encode("utf-8")
    return _request(
        f"{GITEE_API}/repos/{target}/releases",
        data=payload,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )


def upload_asset(repo: str, release_id: int | str, path: str | Path) -> str:
    """传一个附件，返回 Gitee 给的下载地址（可能是空字符串）。"""
    target = normalize_repo(repo) or default_repo()
    file_path = Path(path)
    boundary = "----stockloc" + base64.urlsafe_b64encode(os.urandom(12)).decode().rstrip("=")
    content_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{file_path.name}"\r\n'
        f"Content-Type: {content_type}\r\n\r\n"
    ).encode("utf-8")
    tail = f"\r\n--{boundary}--\r\n".encode("utf-8")
    body = head + file_path.read_bytes() + tail
    url = (
        f"{GITEE_API}/repos/{target}/releases/{release_id}/attach_files"
        f"?{urllib.parse.urlencode({'access_token': _token()})}"
    )
    data = _request(
        url,
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    if isinstance(data, dict):
        return str(data.get("browser_download_url") or data.get("url") or "")
    return ""


def upload_manifest(repo: str, path: str | Path, *, message: str = "chore: 更新 update.json") -> str:
    """把清单写回仓库根目录（Gitee contents 接口，需要 token 有仓库写权限）。"""
    target = normalize_repo(repo) or default_repo()
    file_path = Path(path)
    content = base64.b64encode(file_path.read_bytes()).decode("ascii")
    lookup = (
        f"{GITEE_API}/repos/{target}/contents/{MANIFEST_PATH}"
        f"?{urllib.parse.urlencode({'access_token': _token()})}"
    )
    sha = ""
    try:
        existing = _request(lookup)
        if isinstance(existing, dict):
            sha = str(existing.get("sha") or "")
    except ReleaseError as exc:
        if "HTTP 404" not in str(exc):
            raise
    payload: dict[str, str] = {
        "access_token": _token(),
        "content": content,
        "message": message,
    }
    if sha:
        payload["sha"] = sha
    result = _request(
        f"{GITEE_API}/repos/{target}/contents/{MANIFEST_PATH}",
        data=urllib.parse.urlencode(payload).encode("utf-8"),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    return str(result.get("commit", {}).get("sha", "")) if isinstance(result, dict) else ""


# ---------------- 本机手机访问目录 ----------------
def sync_app_dist(
    apk: str | Path,
    app_dist: str | Path = "data/app_dist",
    *,
    version_name: str = "",
    version_code: int = 0,
    notes: str = "",
) -> dict:
    """把安卓包放进电脑端 ``app_dist/``，手机连同一局域网就能直接升级。

    返回 ``AppDist.publish`` 的载荷（含 version_code / size / sha256）。
    """
    source = Path(apk)
    if not source.is_file():
        raise ReleaseError(f"安卓包不存在：{source}")
    from .mobile.ota import AppDist

    code = int(version_code or guess_version_code(source))
    if not code:
        raise ReleaseError(
            f"认不出 {source.name} 的 versionCode；请在文件名里带上，或直接传 version_code"
        )
    dist = AppDist(Path(app_dist))
    return dist.publish(
        source,
        version_code=code,
        version_name=version_name or guess_version(source, ""),
        notes=notes,
    )
