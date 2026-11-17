"""官网（docs/官网）的图片素材：截图转 WebP、图标、分享大图、演示视频。

    py tools/build_site_assets.py

输入都在仓库里（docs/宣传页/shots、mobile_app/test/promo 等），输出写进
`docs/官网/assets/`。素材换了（重新截图）只要重跑这一条命令，网页不用改。
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "docs" / "官网"
ASSETS = SITE / "assets"

SHOTS = ROOT / "docs" / "宣传页" / "shots"
PROMO_PHONE = ROOT / "mobile_app" / "test" / "promo"
COVER = ROOT / "docs" / "宣传页" / "video" / "封面.png"
DEMO_MP4 = ROOT / "docs" / "宣传页" / "video" / "库位管家-功能演示.mp4"

# 桌面截图：源文件名 → 输出名，宽 1600 足够 2 倍屏的详情图（点开看大图时也清楚）
DESKTOP = {
    "inventory.png": ("inventory.webp", 1600),
    "map.png": ("map.webp", 1600),
    "bom.png": ("bom.webp", 1600),
    "weld.png": ("weld.webp", 1600),
    "purchase.png": ("purchase.webp", 1600),
    "ocr_review.png": ("ocr.webp", 1600),
    "log.png": ("log.webp", 1600),
    "pending.png": ("pending.webp", 1600),
    "ai_order.png": ("order.webp", 1600),
}

# 手机截图：竖屏，限宽 620（卡片里最大显示到 ~300 CSS px，2 倍屏够用）
# 前两张是 Flutter 测试出的图；焊接页那张是桌面仓库里现成的真机截图。
PHONE = {
    "phone_home.png": ("phone-home.webp", 620, PROMO_PHONE),
    "phone_grid.png": ("phone-grid.webp", 620, PROMO_PHONE),
    "phone_weld.png": ("phone-weld.webp", 620, SHOTS),
}

# 应用图标：库位格子阵列（有货浅蓝 / 空格白 / 右上角蓝框 = 选中的那一格）
# 底色比格子再深一点点，32px 的 favicon 上空格才不会糊成一片白。
LOGO_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128" width="128" height="128">
  <rect x="0" y="0" width="128" height="128" rx="28" fill="#f4f8ff"/>
  <g>
    <rect x="21" y="21" width="26" height="26" rx="5" fill="#cfe0ff"/>
    <rect x="51" y="21" width="26" height="26" rx="5" fill="#ffffff"/>
    <rect x="81" y="21" width="26" height="26" rx="5" fill="#ffffff"/>
    <rect x="21" y="51" width="26" height="26" rx="5" fill="#ffffff"/>
    <rect x="51" y="51" width="26" height="26" rx="5" fill="#cfe0ff"/>
    <rect x="81" y="51" width="26" height="26" rx="5" fill="#cfe0ff"/>
    <rect x="21" y="81" width="26" height="26" rx="5" fill="#cfe0ff"/>
    <rect x="51" y="81" width="26" height="26" rx="5" fill="#ffffff"/>
    <rect x="81" y="81" width="26" height="26" rx="5" fill="#cfe0ff"/>
    <rect x="77.5" y="17.5" width="33" height="33" rx="9" fill="none" stroke="#2f6fed" stroke-width="6"/>
  </g>
</svg>
"""


def _pil():
    from PIL import Image

    return Image


def to_webp(src: Path, dst: Path, max_w: int, quality: int = 84) -> None:
    Image = _pil()
    with Image.open(src) as im:
        im = im.convert("RGB")
        if im.width > max_w:
            h = round(im.height * max_w / im.width)
            im = im.resize((max_w, h), Image.LANCZOS)
        dst.parent.mkdir(parents=True, exist_ok=True)
        im.save(dst, "WEBP", quality=quality, method=6)
    print(f"  {dst.relative_to(ROOT)}  {im.width}x{im.height}  {dst.stat().st_size / 1024:.0f} KB")


def build_shots() -> None:
    print("截图 → WebP")
    out = ASSETS / "img" / "shots"
    for name, (dst_name, width) in DESKTOP.items():
        src = SHOTS / name
        if not src.exists():
            print(f"  ! 缺 {src.relative_to(ROOT)}，跳过")
            continue
        to_webp(src, out / dst_name, width)
    for name, (dst_name, width, src_dir) in PHONE.items():
        src = src_dir / name
        if not src.exists():
            print(f"  ! 缺 {src.relative_to(ROOT)}，跳过")
            continue
        to_webp(src, out / dst_name, width)


def build_cover() -> None:
    print("分享大图 / 视频封面")
    Image = _pil()
    img_dir = ASSETS / "img"
    if COVER.exists():
        with Image.open(COVER) as im:
            im = im.convert("RGB")
            # OG 图 1200×630：按比例铺满再居中裁切
            target = (1200, 630)
            scale = max(target[0] / im.width, target[1] / im.height)
            w, h = round(im.width * scale), round(im.height * scale)
            im2 = im.resize((w, h), Image.LANCZOS)
            left, top = (w - target[0]) // 2, (h - target[1]) // 2
            og = im2.crop((left, top, left + target[0], top + target[1]))
            og_path = img_dir / "og.png"
            og.save(og_path, "PNG", optimize=True)
            print(f"  {og_path.relative_to(ROOT)}  {og_path.stat().st_size / 1024:.0f} KB")
            poster = img_dir / "video-poster.webp"
            im2 = im.resize((1280, 720), Image.LANCZOS)
            im2.save(poster, "WEBP", quality=86, method=6)
            print(f"  {poster.relative_to(ROOT)}  {poster.stat().st_size / 1024:.0f} KB")
    else:
        print(f"  ! 缺 {COVER.relative_to(ROOT)}，跳过")


def render_svg(svg_text: str, dst: Path, size: int) -> None:
    """用 Qt 渲染 SVG 成 PNG（PIL 不认 SVG，少装一个 cairo）。"""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QByteArray, QRectF, Qt
    from PySide6.QtGui import QGuiApplication, QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer

    app = QGuiApplication.instance() or QGuiApplication([])
    renderer = QSvgRenderer(QByteArray(svg_text.encode("utf-8")))
    img = QImage(size, size, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
    renderer.render(painter, QRectF(0, 0, size, size))
    painter.end()
    img.save(str(dst), "PNG")
    print(f"  {dst.relative_to(ROOT)}  {size}x{size}  {dst.stat().st_size / 1024:.0f} KB")
    del app


def build_icons() -> None:
    print("图标")
    img_dir = ASSETS / "img"
    (img_dir).mkdir(parents=True, exist_ok=True)
    (img_dir / "logo.svg").write_text(LOGO_SVG, encoding="utf-8")
    print(f"  {(img_dir / 'logo.svg').relative_to(ROOT)}")
    for size, name in ((32, "favicon-32.png"), (180, "apple-touch-icon.png"), (512, "icon-512.png")):
        render_svg(LOGO_SVG, img_dir / name, size)


def build_video() -> None:
    dst = ASSETS / "video" / "demo.mp4"
    if not DEMO_MP4.exists():
        print(f"  ! 缺 {DEMO_MP4.relative_to(ROOT)}，跳过")
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not dst.exists() or dst.stat().st_size != DEMO_MP4.stat().st_size:
        shutil.copy2(DEMO_MP4, dst)
    print(f"  视频 {dst.relative_to(ROOT)}  {dst.stat().st_size / 1024 / 1024:.1f} MB")


def main() -> int:
    print(f"输出目录：{SITE.relative_to(ROOT)}")
    build_shots()
    build_cover()
    build_icons()
    build_video()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
