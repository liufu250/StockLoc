"""把离屏截图拼成三张宣传图（1440×1680 PNG）。

用法：
    py tools/promo_cards.py

依赖：Pillow + Windows 自带字体（微软雅黑）。
截图来源：
    docs/宣传页/shots/*.png     ← py tools/promo_shots.py / promo_shots2.py / _probe_weld2.py
    mobile_app/test/promo/*.png ← flutter test --update-goldens test/promo_shots_test.dart
    .promo_tmp/label_dialog.png ← tools/promo_shots2.py 顺带存的格位对话框截图

输出：docs/宣传页/宣传图/宣传图-0X-*.png（恰好三张，覆盖全部功能）
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parents[1]
SHOT_DIR = ROOT / "docs" / "宣传页" / "shots"
PHONE_DIR = ROOT / "mobile_app" / "test" / "promo"
TMP_DIR = ROOT / ".promo_tmp"
OUT_DIR = ROOT / "docs" / "宣传页" / "宣传图"

FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_REG = r"C:\Windows\Fonts\msyh.ttc"

W, H = 1440, 1680
MARGIN = 72

# 版面锚点：三张图共用，保证系列感（改这里三张一起变）
HEADLINE_Y = 252
HEADLINE_LH = 108
SUB_Y = 480
SUB_LH = 48
FRAME_Y = 608

INK = (27, 35, 49)
INK_SOFT = (70, 83, 106)
MUTE = (121, 131, 154)
BLUE = (47, 111, 237)
BLUE_INK = (28, 79, 208)
LINE = (228, 233, 241)

# 行首/行尾的禁区（中文避头尾）
_NO_LINE_START = "，。、；：！？）】」』”’,.!?:;)]}"
_NO_LINE_END = "（【「『“‘([{"

# 桌面截图原生 2880×1650（1.7455），裁成 1.6 才不变形。
# 只从右边切 240px（右边是 3D 板子 / 备注列，切了不心疼），左边一整块留着——
# 左边往往是面板，左右对切会把「立创焊接 HTML」「位号」这些字切掉。
_WIDE = (0.0, 0.0, 1 - 240 / 2880, 1.0)
# 库位图：只截格子本身（右上角工具栏那行字缩到这么小只剩噪点），放大了才看得清料号
_MAP_ZOOM = (0.225, 0.125, 0.82, 0.63)
# 标签面板：从标签框上面开始，到「打印」按钮下面为止（把「尺寸」那行切掉）
_LABEL_STRIP = (0.0, 0.135, 0.855, 0.96)

CARDS = [
    {
        "file": "宣传图-01-拍照入库与AI排序.png",
        "tag": "01 · 拍照入库 / AI 排序",
        "lines": [("拍一张照就入库", INK), ("格位 AI 自己排好", BLUE)],
        "sub": "标签手写也能认：拍一张盒子照片，AI 逐格读出货号、封装、规格，勾选写入就入库；格子乱了点「AI 重排」，自动对回正确格位。",
        "shot": "ocr_review.png",
        # 顶部那段说明文字在卡片上太小、裁一半又像断句，直接整个切掉，从表头开始
        "crop": (0.0, 0.055, 1.0, 1.0),
        "insets": [
            {"shot": "phone_grid.png", "w": 195, "pos": ("bl", 12, 12)},
        ],
        "chips": ["拍照建档", "AI 逐格认料入库", "AI 重排对回格位"],
        "more": "还有 · 料号 / 名称 / 封装随便搜 · 双击跳库位图看第几盒第几格 · 备料（递归展开 / 齐套率 / 缺料清单）",
    },
    {
        "file": "宣传图-02-焊接辅助.png",
        "tag": "02 · 焊接辅助",
        "lines": [("边焊边数料", INK), ("焊完自动扣库存", BLUE)],
        "sub": "一组组往下焊，右边 3D 板子跟着亮；鼠标停在库位名上会弹出盒子缩略图，是哪一格直接标出来，焊完按一下自动扣料。",
        "shot": "weld.png",
        "crop": "right",
        "insets": [
            {"shot": "phone_weld.png", "w": 200, "pos": ("br", 12, 12)},
        ],
        "chips": ["3D 板子联动高亮", "悬停库位看盒子图", "焊完自动扣库存"],
        "more": "还有 · 按组推荐库位（顶面 / 底面 / 直插）· 立创在线搜元件 · 同一块板多份 BOM 各自记进度",
    },
    {
        "file": "宣传图-03-AI采购与标签手机.png",
        "tag": "03 · AI 采购 / 标签 / 手机",
        "lines": [("订单粘进来", INK), ("AI 拆成入库单", BLUE)],
        "sub": "立创、淘宝的订单文本直接粘进来，AI 解析出料号、封装、数量、立创编号和链接；核对后一键进待入库，标签也能自动打印。",
        "shot": "ai_order.png",
        "crop": "right",
        "badge": "Windows 桌面版 + 手机 App",
        "insets": [
            {
                "shot": "phone_pending.png",
                "crop": (0.0, 0.056, 1.0, 1.0),
                "w": 215,
                "pos": ("br", 12, 12),
            },
            {
                "shot": "label_panel.png",
                "crop": _LABEL_STRIP,
                "w": 300,
                "pos": ("br", 12 + 215 + 18, 12),
            },
        ],
        "chips": ["AI 解析订单", "标签自动打印", "手机看待入库"],
        "more": "还有 · 购买订单入库 / 待入库（勾选后一次上架）· 手机拍照建档 · 可选 WebDAV 多设备同步",
    },
]


def font(path: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, size, index=0)


def text_w(draw: ImageDraw.ImageDraw, text: str, f: ImageFont.FreeTypeFont) -> int:
    box = draw.textbbox((0, 0), text, font=f)
    return box[2] - box[0]


def _tokens(text: str) -> list[str]:
    tokens: list[str] = []
    buf = ""
    for ch in text:
        if ch.isascii() and (ch.isalnum() or ch in "-+./"):
            buf += ch
            continue
        if buf:
            tokens.append(buf)
            buf = ""
        tokens.append(ch)
    if buf:
        tokens.append(buf)
    return tokens


def wrap(
    draw: ImageDraw.ImageDraw,
    text: str,
    f: ImageFont.FreeTypeFont,
    max_w: int,
) -> list[str]:
    """按字符/单词贪心折行（中文按字，英文按词）。"""
    lines: list[str] = []
    cur = ""
    for tok in _tokens(text):
        cand = cur + tok
        if cur and text_w(draw, cand, f) > max_w:
            lines.append(cur.rstrip())
            cur = tok.lstrip()
        else:
            cur = cand
    if cur.strip():
        lines.append(cur.rstrip())
    return lines


def wrap2(
    draw: ImageDraw.ImageDraw,
    text: str,
    f: ImageFont.FreeTypeFont,
    max_w: int,
) -> list[str]:
    """两行以内、尽量对半分的折行：三张图副标行数一致，版面才齐。

    中文可以在任意字之间断，但行首不能是标点（，。、；：！？）和右括号，
    行尾也不能是左括号——否则排出来像错字。断在标点后面再额外加一点分。
    """
    tokens = _tokens(text)
    best: tuple[float, int] | None = None
    for k in range(1, len(tokens)):
        head = "".join(tokens[:k])
        tail = "".join(tokens[k:])
        if not head.strip() or not tail.strip():
            continue
        if tail[0] in _NO_LINE_START or head[-1] in _NO_LINE_END:
            continue
        hw, tw = text_w(draw, head, f), text_w(draw, tail, f)
        if hw > max_w or tw > max_w:
            continue
        score = max(hw, tw) - 0.15 * min(hw, tw)
        if head[-1] in "，。、；：！？）":
            score -= 46
        if best is None or score < best[0]:
            best = (score, k)
    if best is None:
        return wrap(draw, text, f, max_w)
    k = best[1]
    head, tail = "".join(tokens[:k]), "".join(tokens[k:])
    # 两行都短（比如整句本来就一半宽）就保持一行，否则一律两行
    if max(text_w(draw, head, f), text_w(draw, tail, f)) < max_w * 0.42:
        return [text.strip()]
    return [head, tail]


def fit_font(
    draw: ImageDraw.ImageDraw,
    text: str,
    path: str,
    start: int,
    max_w: int,
    min_size: int = 18,
) -> ImageFont.FreeTypeFont:
    size = start
    while size > min_size:
        f = font(path, size)
        if text_w(draw, text, f) <= max_w:
            return f
        size -= 2
    return font(path, min_size)


def background() -> Image.Image:
    """白到浅蓝的竖向渐变 + 两团柔光，别用纯白，印刷/屏幕都更耐看。"""
    import numpy as np

    top = np.array([255, 255, 255], dtype=np.float64)
    bottom = np.array([233, 240, 253], dtype=np.float64)
    t = np.clip((np.linspace(0.0, 1.0, H) - 0.35) / 0.65, 0.0, 1.0) ** 1.15
    ramp = top[None, :] + (bottom - top)[None, :] * t[:, None]
    base = Image.fromarray(
        np.repeat(ramp[:, None, :], W, axis=1).round().astype(np.uint8), "RGB"
    )

    glow = Image.new("RGB", (W, H), (0, 0, 0))
    g = ImageDraw.Draw(glow)
    g.ellipse((W - 420, -260, W + 260, 420), fill=(47, 111, 237))
    g.ellipse((-260, H - 520, 420, H + 220), fill=(47, 111, 237))
    glow = glow.filter(ImageFilter.GaussianBlur(180))
    return Image.blend(base, Image.composite(glow, base, glow.convert("L")), 0.10)


def rounded_shadow(
    size: tuple[int, int], radius: int, blur: int, alpha: int
) -> tuple[Image.Image, tuple[int, int]]:
    pad = blur * 2
    layer = Image.new("L", (size[0] + pad * 2, size[1] + pad * 2), 0)
    d = ImageDraw.Draw(layer)
    d.rounded_rectangle((pad, pad, pad + size[0], pad + size[1]), radius, fill=alpha)
    layer = layer.filter(ImageFilter.GaussianBlur(blur))
    return layer, (pad, pad)


def paste_shadow(
    canvas: Image.Image, box: tuple[int, int, int, int], radius: int, alpha: int = 52
) -> None:
    x0, y0, x1, y1 = box
    size = (x1 - x0, y1 - y0)
    layer, pad = rounded_shadow(size, radius, 26, alpha)
    canvas.paste((10, 20, 45), (x0 - pad[0], y0 - pad[1] + 14), layer)


def shot_path(name: str) -> Path:
    p = Path(name)
    if p.is_absolute():
        return p
    for base in (SHOT_DIR, PHONE_DIR):
        cand = base / name
        if cand.exists():
            return cand
    return SHOT_DIR / name


def load_shot(name: str, crop=None) -> Image.Image:
    """crop 可以是比例四元组，也可以是 "right"：只从右边裁，裁到正好 1.6。"""
    img = Image.open(shot_path(name)).convert("RGB")
    if crop == "right":
        sw, sh = img.size
        keep = min(sw, round(sh * 1.6))
        crop = (0.0, 0.0, keep / sw, 1.0)
    if crop:
        sw, sh = img.size
        x0, y0, x1, y1 = crop
        img = img.crop(
            (
                max(0, round(x0 * sw)),
                max(0, round(y0 * sh)),
                min(sw, round(x1 * sw)),
                min(sh, round(y1 * sh)),
            )
        )
    return img


def paste_photo(
    canvas: Image.Image, img: Image.Image, box: tuple[int, int, int, int], radius: int = 18
) -> None:
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    if img.size != (w, h):
        img = img.resize((w, h), Image.LANCZOS)
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius, fill=255)
    canvas.paste(img, (x0, y0), mask)
    ImageDraw.Draw(canvas).rounded_rectangle(
        (x0, y0, x1 - 1, y1 - 1), radius, outline=(203, 213, 231), width=2
    )


def place(
    pos: tuple[str, int, int], w: int, h: int, frame: tuple[int, int, int, int]
) -> tuple[int, int, int, int]:
    fx0, fy0, fx1, fy1 = frame
    anchor, dx, dy = pos
    if anchor == "br":
        x1, y1 = fx1 - dx, fy1 - dy
        return (x1 - w, y1 - h, x1, y1)
    if anchor == "bl":
        x0, y0 = fx0 + dx, fy1 - dy - h
        return (x0, y0, x0 + w, y0 + h)
    if anchor == "tr":
        x1, y1 = fx1 - dx, fy0 + dy + h
        return (x1 - w, y1 - h, x1, y1)
    x0, y0 = fx0 + dx, fy0 + dy
    return (x0, y0, x0 + w, y0 + h)


def draw_insets(
    canvas: Image.Image, insets: list[dict], frame: tuple[int, int, int, int]
) -> list[tuple[int, int, int, int]]:
    """画浮动插图：一层投影 + 一圈白边，压在主截图的角上。"""
    boxes: list[tuple[int, int, int, int]] = []
    for spec in insets:
        img = load_shot(spec["shot"], spec.get("crop"))
        w = spec["w"]
        h = round(w * img.height / img.width)
        x0, y0, x1, y1 = place(spec["pos"], w, h, frame)
        paste_shadow(canvas, (x0 - 8, y0 - 8, x1 + 8, y1 + 8), 24, alpha=64)
        d = ImageDraw.Draw(canvas)
        d.rounded_rectangle(
            (x0 - 8, y0 - 8, x1 + 7, y1 + 7),
            24,
            fill=(255, 255, 255),
            outline=(203, 213, 231),
            width=2,
        )
        paste_photo(canvas, img, (x0, y0, x1, y1), radius=16)
        boxes.append((x0, y0, x1, y1))
    return boxes


def draw_chips(canvas: Image.Image, chips: list[str], y: int) -> None:
    """三块等宽的功能条，正好铺满正文宽度，比居中短药丸更稳。"""
    d = ImageDraw.Draw(canvas)
    f = font(FONT_REG, 28)
    gap, height = 20, 60
    total = W - MARGIN * 2
    cw = (total - gap * (len(chips) - 1)) // len(chips)
    x = MARGIN
    for text in chips:
        d.rounded_rectangle(
            (x, y, x + cw, y + height), 30, fill=(255, 255, 255), outline=LINE, width=2
        )
        cy = y + height // 2
        icon, gap_icon = 10, 12
        tw = text_w(d, text, f)
        start = x + (cw - (icon + gap_icon + tw)) // 2
        d.ellipse((start, cy - icon // 2, start + icon, cy + icon // 2), fill=BLUE)
        d.text((start + icon + gap_icon, cy), text, font=f, fill=INK_SOFT, anchor="lm")
        if tw > cw - 60:
            print(f"  ! 胶囊文字太宽：{text} {tw}px > {cw - 60}px", file=sys.stderr)
        x += cw + gap


def draw_header(canvas: Image.Image, badge: str) -> None:
    d = ImageDraw.Draw(canvas)
    top = 64
    # 图标：圆角方块 + 白色「库」
    d.rounded_rectangle((MARGIN, top, MARGIN + 64, top + 64), 18, fill=BLUE)
    d.text(
        (MARGIN + 32, top + 33),
        "库",
        font=font(FONT_BOLD, 38),
        fill=(255, 255, 255),
        anchor="mm",
    )
    d.text(
        (MARGIN + 84, top + 20),
        "库位管家",
        font=font(FONT_BOLD, 32),
        fill=INK,
        anchor="lt",
    )
    d.text(
        (MARGIN + 84, top + 60),
        "StockLoc · 元件库位与 BOM 分析",
        font=font(FONT_REG, 22),
        fill=MUTE,
        anchor="lt",
    )

    fb = font(FONT_REG, 22)
    bw = text_w(d, badge, fb) + 40
    d.rounded_rectangle(
        (W - MARGIN - bw, top + 12, W - MARGIN, top + 52), 20, fill=(232, 239, 255)
    )
    d.text(
        (W - MARGIN - bw // 2, top + 32),
        badge,
        font=fb,
        fill=BLUE_INK,
        anchor="mm",
    )


def build(card: dict) -> Path:
    canvas = background()
    d = ImageDraw.Draw(canvas)
    draw_header(canvas, card.get("badge", "Windows 桌面版 · 离线可用"))

    # 小节标签：一根短蓝条 + 「01 · 找料 / 库位图」
    tag_y = 196
    d.rounded_rectangle((MARGIN, tag_y + 6, MARGIN + 36, tag_y + 12), 3, fill=BLUE)
    d.text(
        (MARGIN + 52, tag_y - 6),
        card["tag"],
        font=font(FONT_BOLD, 26),
        fill=BLUE_INK,
        anchor="lt",
    )

    # 主标题：两行，第二行蓝色
    y = HEADLINE_Y
    for text, color in card["lines"]:
        f = fit_font(d, text, FONT_BOLD, 88, W - MARGIN * 2)
        d.text((MARGIN, y), text, font=f, fill=color, anchor="lt")
        y += HEADLINE_LH

    # 副标题：固定两行，位置写死，三张图的截图框才能对齐
    fs = font(FONT_REG, 32)
    sub_lines = wrap2(d, card["sub"], fs, 1120)
    if len(sub_lines) != 2:
        print(f"  ! 副标行数 {len(sub_lines)}：{sub_lines}", file=sys.stderr)
    for i, line in enumerate(sub_lines[:2]):
        d.text((MARGIN, SUB_Y + i * SUB_LH), line, font=fs, fill=INK_SOFT, anchor="lt")

    # 主截图：等比放进 1.6 的框里
    frame_w = W - MARGIN * 2
    frame_h = round(frame_w / 1.6)
    frame = (MARGIN, FRAME_Y, MARGIN + frame_w, FRAME_Y + frame_h)
    paste_shadow(canvas, frame, 18)
    main = load_shot(card["shot"], card.get("crop"))
    if abs(main.width / main.height - frame_w / frame_h) > 0.02:
        print(
            f"  ! 主图比例 {main.width}x{main.height} 不是 1.6，会被拉伸",
            file=sys.stderr,
        )
    paste_photo(canvas, main, frame)

    if card.get("insets"):
        for box in draw_insets(canvas, card["insets"], frame):
            if box[0] < frame[0] or box[1] < frame[1] or box[2] > frame[2] or box[3] > frame[3]:
                print(f"  ! 插图超出截图框：{box} vs {frame}", file=sys.stderr)

    chips_y = frame[3] + 36
    draw_chips(canvas, card["chips"], chips_y)

    # 「还有……」一行，把剩下的功能收在底部
    d.text(
        (W // 2, chips_y + 60 + 26),
        card["more"],
        font=font(FONT_REG, 24),
        fill=MUTE,
        anchor="mm",
    )

    # 页脚
    footer = "演示数据 · 离线可用 · 数据存在本机 · 可选 WebDAV 多设备同步 · Windows 10 / 11"
    d.line((MARGIN, H - 96, W - MARGIN, H - 96), fill=LINE, width=2)
    d.text(
        (W // 2, H - 56),
        footer,
        font=font(FONT_REG, 22),
        fill=MUTE,
        anchor="mm",
    )
    if chips_y + 60 + 52 > H - 96:
        print(
            f"  ! 版面挤了：底部 {chips_y + 60 + 52}，分隔线 {H - 96}",
            file=sys.stderr,
        )

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / card["file"]
    canvas.save(path, "PNG", optimize=True)
    print(f"{path}  {canvas.width}x{canvas.height}")
    return path


def main() -> int:
    missing = []
    for card in CARDS:
        for name in [card["shot"], *[i["shot"] for i in card.get("insets", [])]]:
            if not shot_path(name).exists():
                missing.append(name)
    if missing:
        print(f"缺少截图：{missing}", file=sys.stderr)
        return 1
    for card in CARDS:
        build(card)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
