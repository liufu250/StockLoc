"""一键发布三端更新：``py -3.12 tools/release.py --version 1.2.0``。

默认只写本地清单（dry-run），把 ``update.json`` 里的 url 指到 Gitee Release；
加 ``--upload`` 才真的调 Gitee 接口（需要 ``GITEE_TOKEN`` 环境变量）：

1. 创建/复用 tag 为 ``v<版本>`` 的 Release；
2. 把每个平台的安装包当附件传上去；
3. 把 ``update.json`` 提交回仓库根目录（客户端读的就是这份）。

常用参数::

    --version 1.2.0           发布版本（默认取 stockloc.__version__）
    --notes "修复…"           更新说明，也可以用 --notes-file
    --win PATH --mac PATH     指定安装包（不给就在 dist/ 里自动找最新的）
    --android PATH            指定 apk（默认 mobile_app/dist/app-<code>.apk）
    --app-dist PATH           同步一份到本机手机访问目录（默认 app_dist）
    --upload                  真的上传（没有 GITEE_TOKEN 就报错退出）
    --no-app-dist             不同步本机 app_dist
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from stockloc import __version__, release  # noqa: E402
from stockloc.update import (  # noqa: E402
    PLATFORM_ANDROID,
    PLATFORM_MACOS,
    PLATFORM_WINDOWS,
    UpdateError,
    default_repo,
)

PLATFORM_FLAGS = {
    PLATFORM_WINDOWS: "--win",
    PLATFORM_MACOS: "--mac",
    PLATFORM_ANDROID: "--android",
}


def _notes(args) -> str:
    if args.notes_file:
        path = Path(args.notes_file)
        if not path.is_file():
            raise release.ReleaseError(f"更新说明文件不存在：{path}")
        return path.read_text(encoding="utf-8").strip()
    return (args.notes or "").strip()


def _pick(args, found: dict, platform: str) -> str:
    explicit = getattr(args, platform, None) or ""
    if explicit:
        path = Path(explicit)
        if not path.is_file():
            raise release.ReleaseError(f"{PLATFORM_FLAGS[platform]} 指向的文件不存在：{path}")
        return str(path)
    artifact = found.get(platform)
    return str(artifact.path) if artifact is not None else ""


def run(args) -> int:
    version = (args.version or __version__).strip()
    notes = _notes(args)
    repo = args.repo or default_repo()
    tag = args.tag or f"v{version}"

    found = release.collect(args.dist, args.mobile_dist, version=version)
    artifacts: dict[str, release.Artifact] = {}
    for platform in (PLATFORM_WINDOWS, PLATFORM_MACOS, PLATFORM_ANDROID):
        chosen = _pick(args, found, platform)
        if not chosen:
            print(f"· {platform:<8} 没有产物，清单里跳过（客户端会自己忽略）")
            continue
        path = Path(chosen)
        if platform == PLATFORM_ANDROID:
            code = release.guess_version_code(path) or args.android_code or release.read_pubspec_version()[1]
            name = release.guess_version_name(path, release.read_pubspec_version()[0])
        else:
            code = 0
            name = version
        artifacts[platform] = release.Artifact(
            platform=platform,
            path=path,
            version=name or version,
            version_code=code,
        )

    if not artifacts:
        raise release.ReleaseError(
            "一个安装包都没找到：先跑 build/build.bat、build/build_macos.sh、"
            "flutter build apk，或用 --win/--mac/--android 指定路径"
        )

    data = release.build_manifest(version, notes, artifacts, repo=repo, tag=tag)
    manifest_path = Path(args.out or (ROOT / "update.json"))
    if not args.dry_run:
        release.write_manifest(manifest_path, data)
        print(f"已写入清单：{manifest_path}")
    else:
        print("—— 清单预览（dry-run，不落盘）——")
        print(json.dumps(data, ensure_ascii=False, indent=2))

    for platform, artifact in artifacts.items():
        print(
            f"· {platform:<8} {artifact.path.name}  "
            f"{artifact.size / 1024 / 1024:.1f} MB  sha256={artifact.sha256()[:12]}…"
        )

    if args.upload:
        if args.dry_run:
            raise release.ReleaseError("--upload 和 --dry-run 不能同时用")
        if not release.has_token():
            raise release.ReleaseError(
                "没有 GITEE_TOKEN 环境变量：先在 Gitee「设置 → 私人令牌」建一个带 "
                "projects 权限的 token，再设置环境变量后重试"
            )
        info = release.ensure_release(repo, tag, f"StockLoc {version}", notes or version)
        release_id = info.get("id")
        if not release_id:
            raise release.ReleaseError(f"Gitee 没返回 Release id：{info}")
        print(f"Release {tag} 就绪（id={release_id}），开始上传附件…")
        for artifact in artifacts.values():
            url = release.upload_asset(repo, release_id, artifact.path)
            print(f"  已上传 {artifact.path.name} → {url or '（Gitee 未返回地址）'}")
        sha = release.upload_manifest(repo, manifest_path, message=f"chore: 发布 {version}")
        print(f"update.json 已提交：{sha or '（接口未返回 commit）'}")
    else:
        print(
            "没有 --upload：安装包请手动拖到 "
            f"https://gitee.com/{repo}/releases/new?tag={tag} ，"
            f"并把 {manifest_path.name} 提交到仓库根目录。"
        )

    if args.app_dist and not args.no_app_dist and not args.dry_run:
        android = artifacts.get(PLATFORM_ANDROID)
        if android is None:
            print("没有安卓包，跳过 app_dist 同步")
        elif not android.version_code:
            print("认不出安卓包的 versionCode，跳过 app_dist 同步（可用 --android-code 指定）")
        else:
            payload = release.sync_app_dist(
                android.path,
                args.app_dist,
                version_name=android.version,
                version_code=android.version_code,
                notes=notes,
            )
            print(
                f"已同步到 {args.app_dist}/app-{payload.get('version_code')}.apk "
                f"（手机同一局域网可直接升级）"
            )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="一键发布三端更新清单")
    parser.add_argument("--version", default="", help=f"发布版本，默认 {__version__}")
    parser.add_argument("--notes", default="", help="更新说明")
    parser.add_argument("--notes-file", default="", help="从文件读更新说明")
    parser.add_argument("--win", default="", help="Windows 安装包路径")
    parser.add_argument("--mac", default="", help="macOS 安装包路径（.dmg/.pkg）")
    parser.add_argument("--android", default="", help="安卓 APK 路径")
    parser.add_argument(
        "--android-code", type=int, default=0, help="安卓 versionCode（读不到时手动指定）"
    )
    parser.add_argument("--repo", default="", help="Gitee owner/repo，默认内置仓库")
    parser.add_argument("--tag", default="", help="Release tag，默认 v<版本>")
    parser.add_argument("--dist", default=str(ROOT / "dist"), help="电脑端产物目录")
    parser.add_argument(
        "--mobile-dist", default=str(ROOT / "mobile_app" / "dist"), help="安卓产物目录"
    )
    parser.add_argument(
        "--app-dist",
        default=str(ROOT / "data" / "app_dist"),
        help="本机手机访问目录（默认 data/app_dist，和桌面端 OTA 用同一个）",
    )
    parser.add_argument("--no-app-dist", action="store_true", help="不同步本机 app_dist")
    parser.add_argument("--out", default="", help="清单输出路径，默认仓库根 update.json")
    parser.add_argument("--dry-run", action="store_true", help="只打印清单，不写文件")
    parser.add_argument("--upload", action="store_true", help="上传 Gitee Release 并提交清单")
    args = parser.parse_args(argv)
    try:
        return run(args)
    except (release.ReleaseError, UpdateError) as exc:
        print(f"发布失败：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
