"""打包官网：把 docs/官网 收成一个可以直接上传的目录 + zip。

默认不带安装包（免费静态托管基本都放不下 189 MB 的 exe），
安装包走 releases.js 的 mirror 指到发行版附件；自己有服务器时加 --with-downloads。

    py tools/make_site_bundle.py                     # build/site-upload + zip
    py tools/make_site_bundle.py --with-downloads    # 连安装包一起，约 238 MB
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "docs" / "官网"
DEFAULT_OUT = ROOT / "build" / "site-upload"
DEFAULT_ZIP = ROOT / "build" / "site-upload.zip"

SKIP_DIRS = {"__pycache__", ".git", ".idea", ".vscode"}
SKIP_ROOT_FILES = {"README.md"}  # 站点说明不进上传包
BIG_SUFFIXES = {".exe", ".apk", ".dmg", ".ipa", ".zip", ".7z", ".msi"}


def collect(with_downloads: bool):
    keep: list[tuple[Path, Path]] = []
    dropped: list[tuple[Path, Path]] = []
    for path in sorted(SITE.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(SITE)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        if len(rel.parts) == 1 and rel.name in SKIP_ROOT_FILES:
            continue
        if not with_downloads:
            if rel.parts[:2] == ("assets", "downloads") or path.suffix.lower() in BIG_SUFFIXES:
                dropped.append((path, rel))
                continue
        keep.append((path, rel))
    return keep, dropped


def copy_tree(files, out: Path) -> None:
    if out.exists():
        shutil.rmtree(out)
    for src, rel in files:
        dst = out / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def make_zip(out: Path, zip_path: Path) -> int:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for path in sorted(out.rglob("*")):
            if path.is_file():
                zf.write(path, path.relative_to(out).as_posix())
    return zip_path.stat().st_size


def check_refs(out: Path, with_downloads: bool) -> tuple[list[str], list[str]]:
    html = (out / "index.html").read_text("utf-8")
    refs = set(re.findall(r'(?:src|href|poster)="((?!https?:|#|mailto:)[^"]+)"', html))
    broken, deferred = [], []
    for ref in sorted(refs):
        if (out / ref).exists():
            continue
        (deferred if ref.startswith("assets/downloads/") and not with_downloads else broken).append(ref)
    return broken, deferred


def pending_mirrors() -> list[str]:
    js = (SITE / "assets" / "js" / "releases.js").read_text("utf-8")
    ids = re.findall(r'id:\s*"([^"]+)"', js)
    empty = []
    for item_id in ids:
        block = re.search(r'id:\s*"' + re.escape(item_id) + r'"[\s\S]{0,1200}?available:\s*(true|false)', js)
        if not block or block.group(1) == "false":
            continue
        chunk = js[block.start(): block.end()]
        if re.search(r'mirror:\s*""', chunk):
            empty.append(item_id)
    return empty


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return f"{n:.1f} GB"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="打包官网成可上传的目录和 zip")
    parser.add_argument("--with-downloads", action="store_true", help="连 assets/downloads 里的安装包一起打包")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help=f"输出目录（默认 {DEFAULT_OUT.relative_to(ROOT)}）")
    parser.add_argument("--zip", type=Path, default=DEFAULT_ZIP, help=f"zip 路径（默认 {DEFAULT_ZIP.relative_to(ROOT)}）")
    parser.add_argument("--no-zip", action="store_true", help="只出目录，不打 zip")
    args = parser.parse_args(argv)

    if not (SITE / "index.html").exists():
        print(f"找不到站点目录：{SITE}", file=sys.stderr)
        return 1

    files, dropped = collect(args.with_downloads)
    copy_tree(files, args.out)

    total = sum((args.out / rel).stat().st_size for _, rel in files)
    print(f"站点目录：{args.out}")
    print(f"文件数：{len(files)}    合计：{human(total)}")
    if dropped:
        inside = [(p, r) for p, r in dropped if r.parts[:2] == ("assets", "downloads")]
        outside = [(p, r) for p, r in dropped if r.parts[:2] != ("assets", "downloads")]
        if inside:
            print(f"跳过 assets/downloads/：{len(inside)} 个文件（{human(sum(p.stat().st_size for p, _ in inside))}，安装包改走 mirror 外链）")
        if outside:
            print(f"跳过大文件：{len(outside)} 个（{human(sum(p.stat().st_size for p, _ in outside))}）")
            for path, rel in outside:
                print(f"  - {rel.as_posix()}  ({human(path.stat().st_size)})")

    broken, deferred = check_refs(args.out, args.with_downloads)
    if broken:
        print("\n[警告] 这些本地引用在打包结果里找不到：", file=sys.stderr)
        for ref in broken:
            print(f"  - {ref}", file=sys.stderr)
    if deferred:
        print("\n[提示] 安装包没打包，页面里的直链会 404（按钮会自动显示成「暂未上传」）：")
        for ref in deferred:
            print(f"  - {ref}")

    empty = pending_mirrors()
    if empty and not args.with_downloads:
        print("\n[提醒] releases.js 里这些平台的 mirror 还是空的：")
        print("  " + "、".join(empty))
        print("  没打包安装包时，请把它们指向发行版附件地址，否则下载按钮不可用。")

    if not args.no_zip:
        size = make_zip(args.out, args.zip)
        print(f"\nzip：{args.zip}  ({human(size)})")
        print("直传到 Cloudflare Pages / Netlify Drop，或解压到服务器站点根目录。")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
