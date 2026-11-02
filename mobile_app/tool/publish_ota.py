"""把构建好的 APK 发布到桌面端 OTA 目录（`<数据目录>/app_dist/`）。

    py -3.12 mobile_app/tool/publish_ota.py dist/StockLoc-mobile-1.0.8-arm64-v8a.apk ^
        --version-code 2009 --version-name 1.0.8 --notes "修同步冲突"

    py -3.12 mobile_app/tool/publish_ota.py <apk> --version-code 2009 --version-name 1.0.8 --dry-run
    py -3.12 mobile_app/tool/publish_ota.py <apk> --version-code 2009 --version-name 1.0.8 --dist %TEMP%/ota_test

真正干活的是 `stockloc.mobile.ota.AppDist.publish`：校验 → 拷成 `app-<code>.apk` →
原子写 `latest.json`（size/sha256/notes/published_at）。这里只做参数检查和结果回显，
不碰 HTTP，也不重启服务（服务端 `AppDist.ensure()` 下次启动会自己认）。

约定（重要）：
- `--version-code` 必须等于 APK 包内的真实 versionCode。`--split-per-abi` 的包带
  ABI 偏移（arm64-v8a = 1000*2 + pubspec 的 code），手机上报的是包内那个数，
  写小了手机就不会认为有新版本。
- 一个 version_code 只对应一个 APK：`app-<code>.apk` 是固定文件名，重复发布会覆盖。
  ABI 拆分包就只发 arm64-v8a 那个（见 tool/README 的发布形态结论）。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from stockloc.mobile.ota import MAX_VERSION_CODE, AppDist, read_apk_version, sha256_file  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="发布一个 APK 到 app_dist/（OTA）")
    parser.add_argument("apk", type=Path, help="APK 路径")
    parser.add_argument("--version-code", type=int, required=True, help="包内真实 versionCode")
    parser.add_argument("--version-name", default="", help="显示用版本名，如 1.0.8")
    parser.add_argument("--notes", default="", help="更新说明")
    parser.add_argument(
        "--dist",
        type=Path,
        default=ROOT / "data" / "app_dist",
        help="OTA 目录（默认 data/app_dist）",
    )
    parser.add_argument("--dry-run", action="store_true", help="只校验并打印，不写文件")
    args = parser.parse_args(argv)

    apk = args.apk
    if not apk.is_file():
        print(f"错误：找不到 APK：{apk}", file=sys.stderr)
        return 2
    if not 0 < args.version_code <= MAX_VERSION_CODE:
        print(f"错误：version_code 必须在 1..{MAX_VERSION_CODE}", file=sys.stderr)
        return 2

    inside = read_apk_version(apk)
    if inside is None:
        print("警告：读不出包内版本号（缺 aapt/apkanalyzer，文件名也不像发布包名）", file=sys.stderr)
    elif inside[0] != args.version_code:
        print(
            f"错误：包内 versionCode={inside[0]}，与 --version-code {args.version_code} 不一致。"
            "拆分包的 code 带 ABI 偏移，用 release_apk.ps1 生成的 release-summary.json 里的值。",
            file=sys.stderr,
        )
        return 2

    print(f"APK       : {apk}  ({apk.stat().st_size:,} B)")
    print(f"sha256    : {sha256_file(apk)}")
    print(f"包内版本  : {inside}")
    print(f"OTA 目录  : {args.dist}")

    if args.dry_run:
        print("dry-run：没有写任何文件")
        return 0

    dist = AppDist(args.dist)
    result = dist.publish(
        apk,
        version_code=args.version_code,
        version_name=args.version_name,
        notes=args.notes,
    )
    print("已发布，latest.json:")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    print(f"包位置    : {dist.apk_path(args.version_code)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
