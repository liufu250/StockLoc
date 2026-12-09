"""封面 / 片头画面：深色底、库位格阵、大标题。

封面和视频片头共用这一套版面，改这里两边一起变。

用法：
    py tools/promo_cover.py            # 出封面图 docs/宣传页/video/封面.png
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "docs" / "宣传页" / "video"

W, H = 1920, 1080
ACCENT = (74, 138, 255)
ACCENT_2 = (120, 200, 255)
WHITE = (240, 246, 255)
MUTED = (140, 162, 196)
DIM = (96, 116, 150)

FONT_DIR = Path(r"C:\Windows\Fonts")


def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    name = "msyhbd.ttc" if bold else "msyh.ttc"
    return ImageFont.truetype(str(FONT_DIR / name), size)


F_TITLE = font(132, True)
F_EYEBROW = font(22)
F_TAG = font(38)
F_CHIP = font(19)
F_SLOT = font(15, True)
F_SLOT_SUB = font(12)
F_FOOT = font(18)

# 格阵几何（右侧那一块）：跟真实盒子一致，8×7 = 56 格
COLS, ROWS, CELL, GAP = 8, 7, 76, 7
GW = COLS * CELL + (COLS - 1) * GAP
GH = ROWS * CELL + (ROWS - 1) * GAP
GX = W - GW - 108
GY = (H - GH) // 2 - 4
HIGHLIGHT = (1, 3)  # 高亮哪一格（行、列）

# 格子里的短名（跟手机端列表里显示的一致，小格子放得下）
CELL_PN = [
    "10K", "1K", "100N", "10U", "10U", "RED", "SS34", "SOP8",
    "6X6", "C-16P", "3400", "2.54", "M3", "M3", "3010", "100N",
    "22R", "47K", "2A", "M3X8", "8M", "32K", "2.54", "3M",
    "CTRL", "10K", "10U", "2A", "2.0", "0402",
]

CHIPS = ["备料", "库存查询", "库位图", "变动记录", "立创在线", "焊接", "购买订单入库", "待入库"]


def ease(p: float) -> float:
    p = max(0.0, min(1.0, p))
    return p * p * (3 - 2 * p)


def _gradient() -> Image.Image:
    """底色：左上偏亮的深蓝渐变，加一团压在标题后面的冷光。"""
    y = np.linspace(0, 1, H, dtype=np.float32)[:, None, None]
    x = np.linspace(0, 1, W, dtype=np.float32)[None, :, None]
    top = np.array([9, 14, 27], dtype=np.float32)
    bot = np.array([15, 22, 40], dtype=np.float32)
    arr = top + (bot - top) * y + np.array([0, 2, 6], np.float32) * (1 - x)

    # 标题后面的光
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    cx, cy = 470, 430
    r = np.sqrt(((xx - cx) / 640) ** 2 + ((yy - cy) / 470) ** 2)
    glow = np.clip(1.0 - r, 0, 1)[:, :, None] ** 2
    arr = arr + glow * np.array([26, 62, 128], np.float32)

    # 右侧格阵后面偏冷
    cx2 = GX + GW / 2
    r2 = np.sqrt(((xx - cx2) / 700) ** 2 + ((yy - H / 2) / 620) ** 2)
    glow2 = np.clip(1.0 - r2, 0, 1)[:, :, None] ** 2
    arr = arr + glow2 * np.array([10, 26, 60], np.float32)

    # 暗角
    dx = (xx - W / 2) / (W / 2)
    dy = (yy - H / 2) / (H / 2)
    vig = 1.0 - 0.34 * np.clip(dx * dx + dy * dy, 0, 1.5)
    arr = arr * vig[:, :, None]
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), "RGB")


def _slots(highlight_alpha: float = 1.0) -> Image.Image:
    """右侧那张「库位图」：一张圆角卡片，格子里只有一格亮着、写着料号。"""
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    rng = np.random.default_rng(11)

    # 卡片本体：比背景亮一点，带一圈细边
    pad = 26
    card = (GX - pad, GY - pad, GX + GW + pad, GY + GH + pad)
    halo = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    hd = ImageDraw.Draw(halo)
    hd.rounded_rectangle(
        (card[0] + 4, card[1] + 16, card[2] + 4, card[3] + 22),
        30,
        fill=(0, 0, 0, 150),
    )
    halo = halo.filter(ImageFilter.GaussianBlur(30))
    layer = Image.alpha_composite(layer, halo)
    d = ImageDraw.Draw(layer)
    d.rounded_rectangle(card, radius=24, fill=(19, 27, 45, 236), outline=(46, 64, 98, 220), width=1)

    for r in range(ROWS):
        for c in range(COLS):
            x = GX + c * (CELL + GAP)
            y = GY + r * (CELL + GAP)
            if (r, c) == HIGHLIGHT:
                continue
            hot_neighbor = abs(r - HIGHLIGHT[0]) <= 1 and abs(c - HIGHLIGHT[1]) <= 1
            base_a = 40 if hot_neighbor else 32
            d.rounded_rectangle(
                (x, y, x + CELL, y + CELL),
                radius=11,
                fill=(26, 37, 58, base_a),
                outline=(52, 71, 106, 130),
                width=1,
            )
            idx = r * COLS + c
            pn = CELL_PN[idx % len(CELL_PN)]
            # 料号按格子宽度截断，别挤出格
            while d.textlength(pn, font=F_SLOT) > CELL - 12 and len(pn) > 3:
                pn = pn[:-1]
            d.text(
                (x + 6, y + 6),
                pn,
                font=F_SLOT,
                fill=(146, 172, 212, 190),
            )
            d.text(
                (x + CELL - 9, y + CELL - 18),
                str(idx + 1),
                font=F_SLOT_SUB,
                fill=(88, 112, 152, 155),
                anchor="ra",
            )

    # 亮着的那一格
    x = GX + HIGHLIGHT[1] * (CELL + GAP)
    y = GY + HIGHLIGHT[0] * (CELL + GAP)
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd2 = ImageDraw.Draw(glow)
    gpad = 34
    gd2.rounded_rectangle(
        (x - gpad, y - gpad, x + CELL + gpad, y + CELL + gpad),
        radius=30,
        fill=ACCENT + (int(130 * highlight_alpha),),
    )
    glow = glow.filter(ImageFilter.GaussianBlur(26))
    layer = Image.alpha_composite(layer, glow)
    d = ImageDraw.Draw(layer)
    d.rounded_rectangle(
        (x, y, x + CELL, y + CELL),
        radius=10,
        fill=(32, 78, 164, int(240 * highlight_alpha)),
        outline=ACCENT_2 + (int(230 * highlight_alpha),),
        width=2,
    )
    d.text(
        (x + CELL / 2, y + 22),
        "100nF",
        font=F_SLOT,
        fill=WHITE + (int(255 * highlight_alpha),),
        anchor="mm",
    )
    d.text(
        (x + CELL / 2, y + 40),
        "0603",
        font=F_SLOT_SUB,
        fill=(198, 220, 255, int(245 * highlight_alpha)),
        anchor="mm",
    )
    d.text(
        (x + CELL - 11, y + CELL - 20),
        "19",
        font=F_SLOT_SUB,
        fill=(220, 236, 255, int(230 * highlight_alpha)),
        anchor="ra",
    )

    # 卡片底下的一行小字：别让卡片孤零零地飘着
    d.text(
        (GX + GW / 2, card[3] + 30),
        "8×7 = 56 格 · 单格 2.5×2.2 cm · 已用 56",
        font=F_SLOT_SUB,
        fill=(116, 140, 180, 235),
        anchor="ma",
    )
    return layer


_BASE: Image.Image | None = None
_SLOT_LAYER: Image.Image | None = None


def base() -> Image.Image:
    global _BASE
    if _BASE is None:
        _BASE = _gradient()
    return _BASE


def slots() -> Image.Image:
    global _SLOT_LAYER
    if _SLOT_LAYER is None:
        _SLOT_LAYER = _slots()
    return _SLOT_LAYER


def _text_gradient(text: str, size: int, bold: bool, top: tuple, bot: tuple):
    """把文字做成上亮下淡的渐变，避免大白字显得生硬。"""
    f = font(size, bold)
    box = f.getbbox(text)
    w, h = box[2] - box[0], box[3] - box[1]
    mask = Image.new("L", (w + 8, h + 8), 0)
    ImageDraw.Draw(mask).text((4 - box[0], 4 - box[1]), text, font=f, fill=255)

    grad = Image.new("RGB", mask.size)
    gd = ImageDraw.Draw(grad)
    for i in range(mask.height):
        k = i / max(1, mask.height - 1)
        col = tuple(int(top[j] + (bot[j] - top[j]) * k) for j in range(3))
        gd.line([(0, i), (mask.width, i)], fill=col)
    return mask, grad


def compose(
    *,
    title: str = "库位管家",
    eyebrow: str = "StockLoc · 元件库位管理",
    tagline: str = "料在哪一格，搜一下就知道。",
    chips: list[str] | None = None,
    footer: str = "本地优先 · 断网可用 · 手机端同步",
    p: float = 1.0,
) -> Image.Image:
    """画一张封面。p 控制进场：文字从下往上淡入，格子跟着亮起来。"""
    frame = base().copy()
    frame = Image.alpha_composite(frame.convert("RGBA"), slots()).convert("RGB")
    d = ImageDraw.Draw(frame)

    x = 142
    # 眉标
    ea = ease(p * 1.6)
    d.text(
        (x, 232 + (1 - ea) * 16),
        eyebrow.upper(),
        font=F_EYEBROW,
        fill=(126, 158, 214),
    )

    # 主标题：走渐变
    tp = ease((p - 0.05) * 1.5)
    mask, grad = _text_gradient(title, 150, True, (255, 255, 255), (168, 198, 250))
    ty = int(286 + (1 - tp) * 30)
    grad = grad.copy()
    frame.paste(grad, (x - 4, ty - 4), mask)

    # 标题下的蓝线
    tw = F_TITLE.getlength(title)
    d.rectangle((x, ty + 196, x + int((tw + 6) * tp), ty + 202), fill=ACCENT)

    # 副标
    ta = ease((p - 0.18) * 1.5)
    d.text(
        (x + 2, ty + 232 + (1 - ta) * 12),
        tagline,
        font=F_TAG,
        fill=(214, 226, 246),
    )

    if chips:
        ca = ease((p - 0.30) * 1.6)
        cy = ty + 330
        cx = x
        for chip in chips:
            w = d.textlength(chip, font=F_CHIP) + 38
            d.rounded_rectangle(
                (cx, cy, cx + w, cy + 48),
                24,
                fill=(20, 30, 52) + (int(210 * ca),),
                outline=(58, 80, 118) + (int(200 * ca),),
                width=1,
            )
            d.text(
                (cx + 19, cy + 12),
                chip,
                font=F_CHIP,
                fill=(178, 200, 232) + (int(255 * ca),),
            )
            cx += w + 13

    # 底部一细线 + 一行小字
    fa = ease((p - 0.2) * 1.5)
    d.line([(x, H - 116), (x + 560, H - 116)], fill=(46, 66, 100) + (int(220 * fa),), width=1)
    d.text((x, H - 96), footer, font=F_FOOT, fill=DIM + (int(240 * fa),))

    return frame


def cover() -> Path:
    out = BUILD / "封面.png"
    compose(p=1.0, chips=CHIPS).save(out)
    return out


if __name__ == "__main__":
    path = cover()
    print(f"封面：{path}")
    sys.exit(0)
