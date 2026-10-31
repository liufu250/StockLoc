"""手机 App 更新包（OTA）的本地仓库：`<数据目录>/app_dist/`。

App 是侧载 APK，不走应用商店，所以更新包由桌面端发布：

- 每个包固定叫 `app-<version_code>.apk`；
- `latest.json` 记录当前已发布版本（`version_code/version_name/size/sha256/notes/published_at`），
  写入走「临时文件 + os.replace」的原子替换，手机不会读到半截 JSON；
- 服务启动时若 `latest.json` 丢了（或它指向的 apk 没了）但有 apk，就按文件名里的 code 重建。

这里只管文件和版本信息，不碰 HTTP；下载鉴权与状态码在 server.py。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from .api_read import utc_now

DIST_DIR_NAME = "app_dist"
LATEST_NAME = "latest.json"
APK_RE = re.compile(r"^app-(\d{1,9})\.apk$")
# 发布时从文件名兜底解析：stockloc-<code>-<name>.apk / app-<code>.apk
NAME_RE = re.compile(r"^stockloc-(\d{1,9})-(.+)\.apk$", re.IGNORECASE)
COPY_CHUNK = 1024 * 1024
MAX_VERSION_CODE = 2_100_000_000


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(COPY_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ---------------- 读 APK 的版本信息 ----------------
def _find_tool(name: str) -> str | None:
    """先看 PATH，再在 Android SDK 的 build-tools / cmdline-tools 里找。"""
    found = shutil.which(name)
    if found:
        return found
    for env in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        base = os.environ.get(env)
        if not base:
            continue
        patterns = [
            f"build-tools/*/{name}.exe" if sys.platform == "win32" else f"build-tools/*/{name}",
            f"cmdline-tools/*/bin/{name}.exe"
            if sys.platform == "win32"
            else f"cmdline-tools/*/bin/{name}",
        ]
        for pattern in patterns:
            for candidate in sorted(Path(base).glob(pattern), reverse=True):
                if candidate.is_file():
                    return str(candidate)
    return None


def _run(cmd: list[str], timeout: float = 20.0) -> str | None:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=timeout,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout or ""


def _badging_version(text: str | None) -> tuple[int, str] | None:
    """从 aapt/aapt2 `dump badging` 的 package 行里取版本。"""
    if not text:
        return None
    code = re.search(r"versionCode='(\d+)'", text)
    if not code:
        return None
    name = re.search(r"versionName='([^']*)'", text)
    return int(code.group(1)), (name.group(1) if name else "")


def _tool_version(path: Path) -> tuple[int, str] | None:
    for tool in ("aapt2", "aapt"):
        exe = _find_tool(tool)
        if not exe:
            continue
        parsed = _badging_version(_run([exe, "dump", "badging", str(path)]))
        if parsed:
            return parsed
    exe = _find_tool("apkanalyzer")
    if exe:
        code = _run([exe, "manifest", "version-code", str(path)])
        if code and code.strip().isdigit():
            name = _run([exe, "manifest", "version-name", str(path)]) or ""
            return int(code.strip()), name.strip()
    return None


def _name_version(path: Path) -> tuple[int, str] | None:
    """兜底：按发布时的文件名约定解析。"""
    match = NAME_RE.match(path.name)
    if match:
        return int(match.group(1)), match.group(2)
    match = APK_RE.match(path.name)
    if match:
        return int(match.group(1)), ""
    return None


def read_apk_version(path: str | Path) -> tuple[int, str] | None:
    """解析 APK 的 (versionCode, versionName)：先工具，再文件名，都没有返回 None。"""
    path = Path(path)
    parsed = _tool_version(path) or _name_version(path)
    if parsed is None or parsed[0] <= 0:
        return None
    return parsed


# ---------------- 发布仓库 ----------------
def _empty_meta() -> dict:
    return {
        "has_update_meta": False,
        "version_name": "",
        "version_code": 0,
        "size": 0,
        "sha256": "",
        "notes": "",
        "published_at": "",
        "download_url": "",
    }


class AppDist:
    """`data/app_dist/` 的读写；一个进程一份，由 MobileApp 持有。"""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.meta_path = self.root / LATEST_NAME

    # ---------------- 读 ----------------
    def _read_raw_meta(self) -> dict | None:
        try:
            payload = json.loads(self.meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(payload, dict):
            return None
        try:
            code = int(payload.get("version_code") or 0)
        except (TypeError, ValueError):
            return None
        if code <= 0:
            return None
        return payload

    def apk_path(self, version_code: int) -> Path | None:
        """已发布包的路径；不存在返回 None（参数只可能是路由里的整数）。"""
        path = self.root / f"app-{int(version_code)}.apk"
        return path if path.is_file() else None

    def latest(self) -> dict:
        """契约 GET /api/app/latest 的载荷；没有包时也是 200，只是 has_update_meta=false。"""
        meta = self._read_raw_meta()
        if meta is None:
            return _empty_meta()
        code = int(meta["version_code"])
        if self.apk_path(code) is None:
            # JSON 还在但包被删了：当作没发布，别给客户端一个下载不下来的地址。
            return _empty_meta()
        try:
            size = int(meta.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        return {
            "has_update_meta": True,
            "version_name": str(meta.get("version_name") or code),
            "version_code": code,
            "size": size,
            "sha256": str(meta.get("sha256") or ""),
            "notes": str(meta.get("notes") or ""),
            "published_at": str(meta.get("published_at") or ""),
            "download_url": f"/api/app/download/{code}",
        }

    # ---------------- 写 ----------------
    def _write_meta(self, meta: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.meta_path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        os.replace(tmp, self.meta_path)

    def _meta_for(self, apk: Path, code: int, *, version_name: str, notes: str) -> dict:
        return {
            "version_code": code,
            "version_name": version_name or str(code),
            "size": apk.stat().st_size,
            "sha256": sha256_file(apk),
            "notes": notes,
            "published_at": utc_now(),
        }

    def publish(
        self,
        source: str | Path,
        *,
        version_code: int,
        version_name: str = "",
        notes: str = "",
    ) -> dict:
        """把一份 APK 拷进仓库并写 latest.json，返回 latest() 的载荷。"""
        source = Path(source)
        code = int(version_code)
        if not 0 < code <= MAX_VERSION_CODE:
            raise ValueError(f"versionCode 必须是 1..{MAX_VERSION_CODE} 的整数")
        if not source.is_file():
            raise FileNotFoundError(f"文件不存在：{source}")

        self.root.mkdir(parents=True, exist_ok=True)
        target = self.root / f"app-{code}.apk"
        tmp = self.root / f"app-{code}.apk.tmp"
        try:
            with open(source, "rb") as src, open(tmp, "wb") as dst:
                shutil.copyfileobj(src, dst, COPY_CHUNK)
            os.replace(tmp, target)
        finally:
            if tmp.exists():
                tmp.unlink()
        meta = self._meta_for(target, code, version_name=version_name, notes=notes)
        self._write_meta(meta)
        return self.latest()

    def ensure(self) -> dict | None:
        """服务启动时调用：latest.json 缺失/损坏/指向的包没了，就按现有 apk 重建。"""
        meta = self._read_raw_meta()
        if meta is not None and self.apk_path(int(meta["version_code"])) is not None:
            return None
        try:
            candidates = list(self.root.glob("app-*.apk"))
        except OSError:
            return None
        best: tuple[int, Path] | None = None
        for path in candidates:
            match = APK_RE.match(path.name)
            if not match:
                continue
            code = int(match.group(1))
            if best is None or code > best[0]:
                best = (code, path)
        if best is None:
            return None
        rebuilt = self._meta_for(best[1], best[0], version_name=str(best[0]), notes="")
        self._write_meta(rebuilt)
        return self.latest()
