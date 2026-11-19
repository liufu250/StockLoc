"""渲染宣传片：PIL 逐帧合成 → ffmpeg 编码。

用法：
  py tools/promo_video.py --preview     # 只出预览图，检查构图
  py tools/promo_video.py               # 完整渲染
"""

from __future__ import annotations

import json
import math
import subprocess
import sys
import time
import wave
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parent))
import promo_cover as COVER  # noqa: E402
import promo_script as S  # noqa: E402

FFMPEG = Path(r"F:\项目\拯救者的工程\通用上位机\host\vendor\ffmpeg\ffmpeg.exe")

W, H = 1920, 1080
FPS = 30
CARD = (180, 112, 1740, 989)  # 截图卡片
CW, CH = CARD[2] - CARD[0], CARD[3] - CARD[1]
RADIUS = 16
SUB_TOP = 1002
SUB_H = 64
ACCENT = (74, 138, 255)
ACCENT_2 = (120, 200, 255)
WHITE = (240, 246, 255)
MUTED = (138, 160, 194)

# 旁白响度对齐：每段拉到 -21 dBFS 左右，增益最多 ±4 dB
SPEAK_RMS = 0.089
SPEAK_GAIN_MIN = 0.63
SPEAK_GAIN_MAX = 1.58

FONT_DIR = Path(r"C:\Windows\Fonts")
FONT_REG = FONT_DIR / "msyh.ttc"
FONT_BOLD = FONT_DIR / "msyhbd.ttc"

BUILD = S.BUILD
VOICE = BUILD / "voice"


def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONT_BOLD if bold else FONT_REG), size)


F_SUB = font(38)
F_CH = font(40, True)
F_NUM = font(26, True)
F_BRAND = font(24)
F_TITLE = font(112, True)
F_TAG = font(44)
F_CHIP = font(24)


def ease(p: float) -> float:
    p = max(0.0, min(1.0, p))
    return p * p * (3 - 2 * p)


def rounded_mask(size: tuple[int, int], radius: int, ss: int = 4) -> Image.Image:
    w, h = size
    big = Image.new("L", (w * ss, h * ss), 0)
    ImageDraw.Draw(big).rounded_rectangle(
        (0, 0, w * ss - 1, h * ss - 1), radius * ss, fill=255
    )
    return big.resize((w, h), Image.LANCZOS)


def make_background(shadow: bool, glow: bool = True) -> Image.Image:
    """深色渐变 + 暗角（+ 卡片外发光），整片只算一次。"""
    y = np.linspace(0, 1, H, dtype=np.float32)[:, None, None]
    top = np.array([7, 11, 20], dtype=np.float32)
    bot = np.array([13, 18, 32], dtype=np.float32)
    arr = np.repeat(top + (bot - top) * y, W, axis=1)
    img = Image.fromarray(arr.astype(np.uint8), "RGB")

    if glow:
        layer = Image.new("RGB", (W, H), (0, 0, 0))
        gd = ImageDraw.Draw(layer)
        gd.rounded_rectangle(
            (CARD[0] - 60, CARD[1] - 40, CARD[2] + 60, CARD[3] + 70),
            90,
            fill=(30, 66, 136),
        )
        layer = layer.filter(ImageFilter.GaussianBlur(110))
        arr = np.asarray(img, dtype=np.float32) + np.asarray(layer, np.float32) * 0.30
        img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), "RGB")

    # 暗角
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    dx = (xx - W / 2) / (W / 2)
    dy = (yy - H / 2) / (H / 2)
    vig = 1.0 - 0.30 * np.clip(dx * dx + dy * dy, 0, 1.6)
    arr = np.asarray(img, dtype=np.float32) * vig[:, :, None]
    img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), "RGB")

    if shadow:
        sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        sd = ImageDraw.Draw(sh)
        sd.rounded_rectangle(
            (CARD[0] + 6, CARD[1] + 16, CARD[2] + 6, CARD[3] + 22),
            RADIUS + 6,
            fill=(0, 0, 0, 225),
        )
        sh = sh.filter(ImageFilter.GaussianBlur(26))
        img = Image.alpha_composite(img.convert("RGBA"), sh).convert("RGB")
    return img


BASE = make_background(True)
BASE_TITLE = make_background(False, glow=False)
BASE_NEUTRAL = make_background(False, glow=False)  # 实拍片段：背景不带卡片光晕


def fit_shot(size: tuple[int, int], max_h: int = CH, max_w: int = CW) -> tuple[int, int]:
    """整窗等比缩放：先贴高度，宽了再退让到卡片宽度，绝不裁边也绝不拉伸。"""
    w, h = size
    k = min(max_h / h, max_w / w)
    return max(1, round(w * k)), max(1, round(h * k))


def window_rect(size: tuple[int, int]) -> tuple[int, int, int, int]:
    """窗口在画面里的位置：底部对齐卡片底边，水平居中。"""
    tw, th = size
    x = (W - tw) // 2
    y = CARD[3] - th
    return x, y, tw, th


# ---------------------------------------------------------------- 手机端

PHONE_GAP = 34
PHONE_H_RATIO = 0.865  # 相对卡片高度
PHONE_DIM = 0.62  # 非当前页的压暗程度（0 = 原样，1 = 全黑）
PHONE_BEZEL = 9  # 屏幕外面那圈机身厚度（像素）

_PHONE_CACHE: dict[tuple[str, int], Image.Image] = {}


def phone_layout(sizes: list[tuple[int, int]]) -> list[tuple[int, int, int, int]]:
    """三台手机并排：等高缩放，整体水平居中，底边对齐。"""
    h = round(CH * PHONE_H_RATIO)
    widths = [max(1, round(h * w / s[1])) for w, s in [(x[0], x) for x in sizes]]
    total = sum(widths) + PHONE_GAP * (len(widths) - 1)
    x = (W - total) // 2
    y = CARD[3] - h
    out = []
    for w in widths:
        out.append((x, y, w, h))
        x += w + PHONE_GAP
    return out


def _phone_state(scene: "Scene", active: int) -> Image.Image:
    """某台手机是「当前页」时的整帧，按状态缓存——一段里只算三次。"""
    key = (scene.id, active)
    if key in _PHONE_CACHE:
        return _PHONE_CACHE[key]

    frame = BASE_NEUTRAL.copy()
    rects = phone_layout(scene.flat_sizes())
    for i, (rect, img) in enumerate(zip(rects, scene.imgs)):
        x, y, w, h = rect
        on = i == active
        lift = 16 if on else 0
        shot = img.convert("RGB").resize((w, h), Image.LANCZOS)
        if not on:
            # 非当前那台：压暗，但仍然看得出是个界面
            shot = Image.blend(shot, Image.new("RGB", (w, h), (10, 16, 30)), PHONE_DIM)

        # 机身：屏幕外面套一圈窄边框，四角圆得像真机
        bw, bh = w + 2 * PHONE_BEZEL, h + 2 * PHONE_BEZEL
        body = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
        bd = ImageDraw.Draw(body)
        bd.rounded_rectangle(
            (0, 0, bw - 1, bh - 1),
            round(w * 0.12) + PHONE_BEZEL,
            fill=(14, 18, 26, 255),
            outline=(86, 98, 118, 170),
            width=2,
        )
        screen_mask = Image.new("L", (w, h), 0)
        ImageDraw.Draw(screen_mask).rounded_rectangle(
            (0, 0, w - 1, h - 1), round(w * 0.12), fill=255
        )
        body.paste(shot, (PHONE_BEZEL, PHONE_BEZEL), screen_mask)
        bx, by = x - PHONE_BEZEL, y - lift - PHONE_BEZEL

        # 投影 + 当前那台的外发光
        shadow, _ = plate((bw, bh))
        frame.paste(shadow, (bx - 48, by - 48), shadow)
        if on:
            glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            ImageDraw.Draw(glow).rounded_rectangle(
                (bx - 8, by - 8, bx + bw + 8, by + bh + 8),
                30,
                fill=ACCENT + (86,),
            )
            glow = glow.filter(ImageFilter.GaussianBlur(30))
            frame = Image.alpha_composite(frame.convert("RGBA"), glow).convert("RGB")

        frame.paste(body, (bx, by), body)

    _PHONE_CACHE[key] = frame
    return frame


def draw_phones(frame_hook, scene: "Scene", t: float) -> Image.Image:
    """三台手机并排；当前那一台亮着、往外抬一点，切换时淡入淡出。"""
    active = scene.index_at(t)
    nxt = min(active, len(scene.imgs) - 1)
    prev = max(0, nxt - 1) if nxt else 0
    # 换页的半秒里，把两张状态叠化，避免硬切
    cut = scene.cuts[nxt - 1] if nxt else 0.0
    fade = ease((t - (cut - 0.35)) / 0.55) if nxt else 0.0
    if nxt and 0 < fade < 1.0:
        cur = _phone_state(scene, nxt)
        old = _phone_state(scene, prev)
        frame = Image.blend(old, cur, fade)
    else:
        # 缓存里那张是共享的：后面还要往上画指针，必须先复制一份，
        # 否则每帧往上叠一个光标，最后拖出一串残影。
        frame = _phone_state(scene, nxt).copy()

    # 当前那一页的名字，压在卡片标题上方
    if 0 <= nxt < len(scene.phone_labels):
        label = scene.phone_labels[nxt]
        d = ImageDraw.Draw(frame)
        tw = d.textlength(label, font=F_CHIP)
        cx = W // 2
        box = (cx - tw / 2 - 24, CARD[1] + 16, cx + tw / 2 + 24, CARD[1] + 62)
        d.rounded_rectangle(
            box, 23, fill=(10, 16, 28, 215), outline=(72, 100, 148, 200), width=1
        )
        d.text((cx - tw / 2, CARD[1] + 24), label, font=F_CHIP, fill=(208, 226, 252))
    return frame


def fit_film(size: tuple[int, int]) -> tuple[int, int]:
    """实拍竖屏：缩到卡片里，底部留出字幕的空隙。"""
    img_w, img_h = size
    avail = CARD[3] - CARD[1] - 26
    k = avail / img_h
    return max(1, round(img_w * k)), avail


def film_backdrop(shot: Image.Image) -> Image.Image:
    """竖屏两侧留白用同一帧的模糊暗化版填满，画面不空。"""
    k = max(CW / shot.width, CH / shot.height)
    big = shot.resize(
        (round(shot.width * k) + 2, round(shot.height * k) + 2), Image.LANCZOS
    )
    x = (big.width - CW) // 2
    y = (big.height - CH) // 2
    big = big.crop((x, y, x + CW, y + CH)).filter(ImageFilter.GaussianBlur(64))
    arr = np.asarray(big, dtype=np.float32) * 0.30 + np.array([6, 9, 16], np.float32)
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), "RGB")


_PLATES: dict[tuple[int, int], tuple[Image.Image, Image.Image]] = {}


def plate(size: tuple[int, int]) -> tuple[Image.Image, Image.Image]:
    """给某个尺寸的窗口准备好投影和圆角遮罩，按尺寸缓存。"""
    if size not in _PLATES:
        w, h = size
        sh = Image.new("RGBA", (w + 96, h + 96), (0, 0, 0, 0))
        ImageDraw.Draw(sh).rounded_rectangle(
            (48 + 4, 48 + 10, 48 + w + 4, 48 + h + 18),
            RADIUS + 4,
            fill=(0, 0, 0, 220),
        )
        _PLATES[size] = (
            sh.filter(ImageFilter.GaussianBlur(24)),
            rounded_mask(size, RADIUS),
        )
    return _PLATES[size]


CURSOR_SCALE = 1.45
_CURSOR_PTS = [
    (0, 0), (0, 17.2), (4.1, 13.2), (6.8, 19.4), (9.7, 18.0), (7.0, 11.9), (12.4, 11.9),
]


def _cursor_bitmap() -> Image.Image:
    """白色箭头指针 + 深色描边 + 柔和投影。"""
    k = CURSOR_SCALE
    pts = [(x * k, y * k) for x, y in _CURSOR_PTS]
    w = int(max(p[0] for p in pts)) + 16
    h = int(max(p[1] for p in pts)) + 16
    tile = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(tile)
    shadow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).polygon(
        [(x + 3, y + 4) for x, y in pts], fill=(0, 0, 0, 150)
    )
    tile = Image.alpha_composite(tile, shadow.filter(ImageFilter.GaussianBlur(4)))
    d = ImageDraw.Draw(tile)
    d.polygon(pts, fill=(255, 255, 255, 255), outline=(24, 30, 44, 255), width=3)
    return tile


CURSOR = _cursor_bitmap()


def _ripple(frame: Image.Image, cx: float, cy: float, age: float) -> None:
    """点击时的水波 + 按下高亮。"""
    if age < 0 or age > 0.75:
        return
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    k = age / 0.75
    r = int(10 + 46 * ease(k))
    alpha = int(210 * (1 - k) ** 1.6)
    d.ellipse(
        (cx - r, cy - r, cx + r, cy + r),
        outline=ACCENT + (alpha,),
        width=max(2, int(5 * (1 - k)) + 1),
    )
    r2 = int(6 + 22 * ease(k))
    a2 = int(120 * (1 - k) ** 2)
    d.ellipse((cx - r2, cy - r2, cx + r2, cy + r2), fill=ACCENT + (a2,))
    rgba = Image.alpha_composite(frame.convert("RGBA"), layer)
    frame.paste(rgba.convert("RGB"), (0, 0))


def pointer_xy(scene: "Scene", e: dict) -> tuple[float, float]:
    """把 0~1 的相对坐标换算成画面坐标。

    关键是按「这次点击发生的那一刻显示的是哪张图」来换算：
    一段里会换图，图的大小不一样，用错图指针就会偏。
    """
    if scene.kind == "phone":
        rects = phone_layout(scene.flat_sizes())
        active = scene.index_at(e["at"])
        x, y, w, h = rects[active]
        return x + e["to"][0] * w, y + e["to"][1] * h
    size = scene.sizes[scene.index_at(e["at"])]
    x, y, w, h = window_rect(size)
    return x + e["to"][0] * w, y + e["to"][1] * h


def draw_pointer(frame: Image.Image, scene: "Scene", t: float) -> None:
    """按脚本给的轨迹画鼠标指针，到点画一次点击水波。"""
    entries = scene.pointer
    if not entries:
        return
    pos = None
    prev = None
    for e in entries:
        target = pointer_xy(scene, e)
        start = e["at"] - 0.85
        if t < start:
            break
        if prev is None:
            prev = (
                target[0] + e.get("dx", 64),
                target[1] + e.get("dy", 54),
            )
        k = ease(min(1.0, (t - start) / 0.85))
        pos = (prev[0] + (target[0] - prev[0]) * k, prev[1] + (target[1] - prev[1]) * k)
        prev = target

    if pos is None:
        return
    for e in entries:
        if t >= e["at"]:
            cx, cy = pointer_xy(scene, e)
            _ripple(frame, cx, cy, t - e["at"])

    rgba = frame.convert("RGBA")
    appear = entries[0]["at"] - 0.85
    fade = min(1.0, max(0.0, (t - appear) / 0.35))
    cur = CURSOR
    if fade < 0.999:
        cur = CURSOR.copy()
        cur.putalpha(CURSOR.getchannel("A").point(lambda v: int(v * fade)))
    rgba.alpha_composite(cur, (int(pos[0]), int(pos[1])))
    frame.paste(rgba.convert("RGB"), (0, 0))


def draw_header(frame: Image.Image, scene: dict, index: int, alpha: float = 1.0) -> None:
    if alpha <= 0:
        return
    d = ImageDraw.Draw(frame)
    chapter = scene.get("chapter", "")
    if not chapter:
        return
    num = f"{index:02d}"
    x = CARD[0]
    y = 32
    num_w = d.textlength(num, font=F_NUM)
    d.text((x, y + 14), num, font=F_NUM, fill=ACCENT_2)
    d.line(
        [(x + num_w + 14, y + 12), (x + num_w + 14, y + 44)],
        fill=(60, 78, 110),
        width=2,
    )
    d.text((x + num_w + 30, y), chapter, font=F_CH, fill=WHITE)
    brand = "库位管家 StockLoc"
    bw = d.textlength(brand, font=F_BRAND)
    d.text((CARD[2] - bw, y + 10), brand, font=F_BRAND, fill=MUTED)


def draw_subtitle(frame: Image.Image, text: str) -> None:
    if not text:
        return
    d = ImageDraw.Draw(frame)
    tw = d.textlength(text, font=F_SUB)
    pad_x = 30
    tile_w = int(tw) + pad_x * 2
    tile = Image.new("RGBA", (tile_w, SUB_H), (0, 0, 0, 0))
    td = ImageDraw.Draw(tile)
    td.rounded_rectangle(
        (0, 0, tile_w - 1, SUB_H - 1), SUB_H // 2, fill=(8, 12, 22, 205)
    )
    td.rounded_rectangle(
        (0, 0, tile_w - 1, SUB_H - 1),
        SUB_H // 2,
        outline=(96, 122, 168, 80),
        width=1,
    )
    tx = (W - tile_w) // 2
    frame.paste(tile, (tx, SUB_TOP), tile)
    d.text(
        (W // 2 - tw / 2, SUB_TOP + 9),
        text,
        font=F_SUB,
        fill=(240, 246, 255),
    )


def draw_progress(frame: Image.Image, done: float) -> None:
    d = ImageDraw.Draw(frame)
    d.rectangle((0, H - 4, W, H), fill=(22, 30, 48))
    d.rectangle((0, H - 4, int(W * done), H), fill=ACCENT)


def draw_inset(frame: Image.Image, scene: "Scene", t: float) -> None:
    inset = scene.spec.get("inset")
    if not inset or t < inset["at"]:
        return
    p = ease((t - inset["at"]) / 0.55)
    src = scene.inset
    iw = inset["size"][0]
    ih = round(iw * src.height / src.width)  # 只按宽度缩放，比例不动
    im = src.resize((iw, ih), Image.LANCZOS)
    x = CARD[2] - iw - 92
    y_base = max(CARD[1] + 40, min(CARD[3] - ih - 56, CARD[1] + 150))
    y = int(y_base + (1 - p) * 26)
    pad = 40
    tile = Image.new("RGBA", (iw + pad * 2, ih + pad * 2), (0, 0, 0, 0))
    td = ImageDraw.Draw(tile)
    td.rounded_rectangle(
        (pad - 4, pad + 6, pad + iw + 12, pad + ih + 18), 22, fill=(0, 0, 0, 205)
    )
    tile = tile.filter(ImageFilter.GaussianBlur(14))
    frame.paste(tile, (x - pad, y - pad), tile)
    mask = rounded_mask((iw, ih), 14).point(lambda v: int(v * p))
    frame.paste(im, (x, y), mask)


def title_scene(sc: "Scene", t: float) -> Image.Image:
    """片头就是封面：同一套版面渐进出现，宣传图也用这张。"""
    return COVER.compose(p=ease(t / 1.6), chips=None)


def shot_path(name: str) -> Path:
    """截图目录：桌面端在 shots/，手机端在 mobile_app/test/promo/。"""
    for folder in (S.SHOTS, S.PHONE):
        path = folder / name
        if path.exists():
            return path
    raise SystemExit(f"找不到截图：{name}")


class Scene:
    def __init__(self, spec: dict, meta: dict, index: int):
        self.spec = spec
        self.id = spec["id"]
        self.kind = spec["kind"]
        self.index = index
        self.meta = meta
        self.dur = S.LEAD + meta["duration"] + S.TAIL
        self.inset: Image.Image | None = None
        self.frames: list[Image.Image] = []
        self._film_speed = 1.0
        # 一段里会换图：imgs[0] 是开头那张，后面按 shots[].sent 依次换
        self.imgs: list[Image.Image] = []
        self.sizes: list[tuple[int, int]] = []
        self.cuts: list[float] = []  # 换图的绝对时间（相对本段开头）

        if spec.get("film"):
            self.frames = [
                Image.open(p).convert("RGB")
                for p in sorted(S.FILM_DIR.glob("*.jpg"))
            ]
            if self.frames:
                self.sizes = [self.frames[0].size]
                clip = len(self.frames) / S.FILM_FPS
                span = max(0.1, self.dur - S.LEAD - 0.15)
                if clip < span:
                    speed = clip / span
                    self._film_speed = speed if speed >= 0.5 else 0.0
        else:
            if spec.get("image"):
                for item in [{"image": spec["image"]}] + list(spec.get("shots") or []):
                    img = Image.open(shot_path(item["image"])).convert("RGB")
                    self.imgs.append(img)
                    self.sizes.append(img.size)
                for item in spec.get("shots") or []:
                    self.cuts.append(self._sentence_at(int(item.get("sent", 0))))
                self.sizes = [fit_shot(s) for s in self.sizes]

        if spec.get("inset"):
            self.inset = Image.open(shot_path(spec["inset"]["image"])).convert("RGB")
        self.pointer = list(spec.get("pointer") or [])
        self._resolve_pointer(self.pointer, meta)
        self.pointer = sorted(self.pointer, key=lambda e: e["at"])
        self.subs = self._subs()
        self.phone_labels = spec.get("phone_labels") or ["库存查询", "待入库", "焊接"]

    def _sentence_at(self, idx: int) -> float:
        sents = self.meta.get("sentences") or []
        if not sents:
            return 0.0
        return S.LEAD + sents[min(idx, len(sents) - 1)]["t"]

    def index_at(self, t: float) -> int:
        """此刻该显示第几张图。"""
        n = 0
        for cut in self.cuts:
            if t >= cut - 0.35:  # 稍微提前一点开始淡入
                n += 1
        return min(n, len(self.sizes) - 1)

    def flat_sizes(self) -> list[tuple[int, int]]:
        return list(self.sizes)

    def _resolve_pointer(self, entries: list[dict], meta: dict) -> None:
        """把「第几句」换算成绝对时间：句首 + 0.45 秒再点。"""
        sentences = meta.get("sentences") or []
        for e in entries:
            if "at" in e:
                continue
            idx = min(int(e.get("sent", 0)), max(0, len(sentences) - 1))
            base = sentences[idx]["t"] if sentences else 0.0
            e["at"] = S.LEAD + base + 0.45

    def _deco(self) -> Image.Image:
        """背景里淡淡的 8×7 格阵，暗示库位。"""
        layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        cols, rows, cell, gap = 8, 7, 92, 14
        gw = cols * cell + (cols - 1) * gap
        x0 = W - gw - 170
        y0 = (H - (rows * cell + (rows - 1) * gap)) // 2
        rng = np.random.default_rng(7)
        for r in range(rows):
            for c in range(cols):
                x = x0 + c * (cell + gap)
                y = y0 + r * (cell + gap)
                a = int(rng.integers(6, 24))
                col = (52, 96, 170, a) if rng.random() < 0.35 else (60, 74, 100, a)
                d.rounded_rectangle((x, y, x + cell, y + cell), 14, fill=col)
        return layer.filter(ImageFilter.GaussianBlur(1.2))

    def _subs(self) -> list[tuple[str, float, float]]:
        out = []
        for i, sent in enumerate(self.meta["sentences"]):
            text = sent["text"].strip().rstrip("。，、")
            start = S.LEAD + sent["t"] - 0.10
            end = S.LEAD + sent["t"] + sent["d"] + 0.18
            if i + 1 < len(self.meta["sentences"]):
                nxt = S.LEAD + self.meta["sentences"][i + 1]["t"] - 0.12
                end = min(max(end, start + 0.9), nxt)
            else:
                end = min(end + 0.35, self.dur - 0.35)
            out.append((text, max(0.0, start), end))
        return out

    def subtitle_at(self, t: float) -> str:
        for text, start, end in self.subs:
            if start <= t <= end:
                return text
        return ""

    def _film_frame(self) -> Image.Image | None:
        """实拍片段的当前帧；慢放时按倍速取帧，实在放不下才停在最后一帧。"""
        if not self.frames:
            return None
        speed = self._film_speed or 1.0
        idx = min(len(self.frames) - 1, int(self._film_t * S.FILM_FPS * speed))
        return self.frames[max(0, idx)]

    def frame(self, t: float, progress: float) -> Image.Image:
        p = t / self.dur
        if self.kind == "title":
            frame = title_scene(self, t)
        elif self.kind == "film":
            self._film_t = max(0.0, t - S.LEAD)
            shot = self._film_frame()
            if shot is None:
                frame = BASE_NEUTRAL.copy()
            else:
                frame = BASE_NEUTRAL.copy()
                # 两侧用同一帧的模糊暗化版铺满，竖屏也就不空了
                back = film_backdrop(shot)
                frame.paste(back, (CARD[0], CARD[1]), plate((CW, CH))[1])
                tw, th = fit_film(self.frames[0].size)
                rect = window_rect((tw, th))
                shadow, mask = plate((tw, th))
                frame.paste(shadow, (rect[0] - 48, rect[1] - 48), shadow)
                frame.paste(
                    shot.resize((tw, th), Image.LANCZOS), (rect[0], rect[1]), mask
                )
            draw_header(frame, self.spec, self.index)
        elif self.kind == "phone":
            frame = draw_phones(None, self, t)
            draw_header(frame, self.spec, self.index)
            draw_pointer(frame, self, t)
        else:
            frame = BASE.copy()
            self._compose_card(frame, t)
            draw_header(frame, self.spec, self.index)
            draw_pointer(frame, self, t)
        draw_subtitle(frame, self.subtitle_at(t))
        draw_progress(frame, progress)
        return frame

    def _compose_card(self, frame: Image.Image, t: float) -> None:
        """窗口图整窗贴上：不裁边、不拉伸，原比例缩放；换图时横向滑入 + 淡入。"""
        n = self.index_at(t)
        cur = self.imgs[n].resize(self.sizes[n], Image.LANCZOS)
        if n:
            prev = self.imgs[n - 1].resize(self.sizes[n - 1], Image.LANCZOS)
            a = ease((t - (self.cuts[n - 1] - 0.35)) / 0.55)
            if prev.size != cur.size:
                # 尺寸不同就不做叠化，直接切，免得出现拉伸的中间帧
                shot = cur if a >= 0.5 else prev
            else:
                shot = Image.blend(prev, cur, a)
                # 轻微推近，让静止画面有一点呼吸感
                k = 1.0 + 0.006 * ease(t / self.dur)
                shot = shot.resize(
                    (round(shot.width * k), round(shot.height * k)), Image.LANCZOS
                )
        else:
            k = 1.0 + 0.006 * ease(t / self.dur)
            shot = cur.resize((round(cur.width * k), round(cur.height * k)), Image.LANCZOS)
        size = shot.size
        rect = window_rect(size)
        shadow, mask = plate(size)
        frame.paste(shadow, (rect[0] - 48, rect[1] - 48), shadow)
        frame.paste(shot, (rect[0], rect[1]), mask)
        draw_inset(frame, self, t)


def build_audio(scenes: list[Scene], starts: list[float], total: float) -> Path:
    rate = 48000
    track = np.zeros(int(total * rate) + rate, dtype=np.float32)
    for scene, start in zip(scenes, starts):
        wav = VOICE / f"{scene.id}.wav"
        with wave.open(str(wav), "rb") as fh:
            assert fh.getframerate() == rate and fh.getnchannels() == 1
            data = np.frombuffer(fh.readframes(fh.getnframes()), dtype=np.int16)
        clip = data.astype(np.float32) / 32768.0
        # 每段旁白的响度拉到同一档，免得某一段听起来偏小
        voiced = clip[np.abs(clip) > 0.004]
        if voiced.size > 1000:
            rms = float(np.sqrt((voiced ** 2).mean())) or 1e-6
            gain = min(SPEAK_GAIN_MAX, max(SPEAK_GAIN_MIN, SPEAK_RMS / rms))
            clip = clip * gain
        fade = int(0.012 * rate)
        if len(clip) > 2 * fade:
            ramp = np.linspace(0, 1, fade, dtype=np.float32)
            clip[:fade] *= ramp
            clip[-fade:] *= ramp[::-1]
        off = int(round((start + S.LEAD) * rate))
        track[off: off + len(clip)] += clip
        if scene.frames:
            mix_film_audio(track, start, rate, scene._film_speed or 1.0)
    peak = float(np.max(np.abs(track))) or 1.0
    track *= min(0.92 / peak, 1.0)
    pcm = (track * 32767).astype(np.int16)
    stereo = np.repeat(pcm[:, None], 2, axis=1)
    out = BUILD / "narration.wav"
    with wave.open(str(out), "wb") as fh:
        fh.setnchannels(2)
        fh.setsampwidth(2)
        fh.setframerate(rate)
        fh.writeframes(stereo.tobytes())
    return out


def mix_film_audio(track: np.ndarray, start: float, rate: int, speed: float = 1.0) -> None:
    """把实拍片段的原声垫在旁白下面。

    原片录得太轻（峰值约 -38 dBFS），先把它抬到 -22 dBFS 左右才听得见；
    抬升最多 6 倍，再多就是放大底噪了。画面慢放时声音也一起拉长。
    """
    wav = S.FILM_AUDIO
    if not wav.exists():
        print("  实拍片段没有音轨文件，跳过原声")
        return
    with wave.open(str(wav), "rb") as fh:
        assert fh.getframerate() == rate and fh.getnchannels() == 2
        data = np.frombuffer(fh.readframes(fh.getnframes()), dtype=np.int16)
    clip = data.reshape(-1, 2).mean(1).astype(np.float32) / 32768.0
    if speed != 1.0 and clip.size:
        n = max(1, int(round(clip.size / speed)))
        clip = np.interp(
            np.linspace(0, clip.size - 1, n), np.arange(clip.size), clip
        ).astype(np.float32)
    peak = float(np.max(np.abs(clip))) if clip.size else 0.0
    db = 20 * math.log10(peak) if peak > 0 else -999.0
    if db < S.FILM_GATE_DB:
        print(f"  实拍原声峰值 {db:.1f} dBFS < {S.FILM_GATE_DB:.0f} dBFS，按静音处理")
        return
    gain = min(6.0, 0.079 / peak)
    clip = clip * gain
    fade = int(0.25 * rate)
    if len(clip) > 2 * fade:
        ramp = np.linspace(0, 1, fade, dtype=np.float32)
        clip[:fade] *= ramp
        clip[-fade:] *= ramp[::-1]
    off = int(round((start + S.LEAD) * rate))
    end = min(len(track), off + len(clip))
    track[off:end] += clip[: end - off]
    print(f"  实拍原声已混入：原峰值 {db:.1f} dBFS，增益 {20 * math.log10(gain):.1f} dB")


def schedule(scenes: list[Scene]) -> tuple[list[float], float]:
    starts, cur = [], 0.0
    for scene in scenes:
        starts.append(cur)
        cur += scene.dur - S.OVERLAP
    return starts, starts[-1] + scenes[-1].dur


def load() -> tuple[list[Scene], list[float], float]:
    meta = {m["id"]: m for m in json.loads((VOICE / "meta.json").read_text(encoding="utf-8"))}
    scenes = [Scene(spec, meta[spec["id"]], i + 1) for i, spec in enumerate(S.SCENES)]
    starts, total = schedule(scenes)
    return scenes, starts, total


def scene_frame(scenes: list[Scene], starts: list[float], total: float, t: float) -> Image.Image:
    idx = 0
    for i, scene in enumerate(scenes):
        if starts[i] <= t:
            idx = i
    cur = scenes[idx]
    local = t - starts[idx]
    progress = min(1.0, t / total)
    frame = cur.frame(local, progress)
    if idx + 1 < len(scenes):
        nxt = scenes[idx + 1]
        overlap_start = starts[idx + 1]
        if t >= overlap_start:
            a = (t - overlap_start) / S.OVERLAP
            if a < 1:
                other = nxt.frame(t - starts[idx + 1], progress)
                frame = Image.blend(frame, other, ease(a))
    # 首尾淡入淡出
    fade = 1.0
    if t < 0.7:
        fade = t / 0.7
    if total - t < 0.9:
        fade = max(0.0, (total - t) / 0.9)
    if fade < 1.0:
        frame = Image.fromarray(
            (np.asarray(frame, dtype=np.float32) * fade).astype(np.uint8), "RGB"
        )
    return frame


def preview(scenes: list[Scene], starts: list[float], total: float) -> None:
    out = BUILD / "preview"
    out.mkdir(parents=True, exist_ok=True)
    thumbs = []
    for i, scene in enumerate(scenes):
        marks = [("a", 0.12), ("b", 0.86)]
        ptrs = scene.spec.get("pointer") or []
        if ptrs:
            f = min(0.97, (max(e["at"] for e in ptrs) + 0.25) / scene.dur)
            marks.append(("c", max(0.03, f)))
        for tag, f in marks:
            t = starts[i] + scene.dur * f
            img = scene_frame(scenes, starts, total, t)
            img.save(out / f"{i + 1:02d}_{scene.id}_{tag}.png")
            thumbs.append(img)
    cols = 2
    tw, th = 760, 428
    rows = math.ceil(len(thumbs) / cols)
    sheet = Image.new("RGB", (cols * tw + 3 * 12, rows * th + (rows + 1) * 12), (18, 22, 30))
    for i, im in enumerate(thumbs):
        r, c = divmod(i, cols)
        sheet.paste(
            im.resize((tw, th), Image.LANCZOS),
            (12 + c * (tw + 12), 12 + r * (th + 12)),
        )
    sheet.save(out / "sheet.png")
    print(f"预览：{out}")


def render(scenes: list[Scene], starts: list[float], total: float) -> None:
    audio = build_audio(scenes, starts, total)
    out = BUILD / "库位管家-功能演示.mp4"
    frames = int(round(total * FPS))
    cmd = [
        str(FFMPEG), "-y", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS),
        "-i", "-",
        "-i", str(audio),
        "-c:v", "libx264", "-preset", "medium", "-crf", "17",
        "-pix_fmt", "yuv420p", "-profile:v", "high",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
        "-movflags", "+faststart", "-shortest", str(out),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    assert proc.stdin is not None
    t0 = time.time()
    for n in range(frames):
        t = n / FPS
        frame = scene_frame(scenes, starts, total, t)
        proc.stdin.write(frame.tobytes())
        if n % 150 == 0:
            el = time.time() - t0
            eta = el / (n + 1) * (frames - n - 1)
            print(
                f"  {n / frames * 100:5.1f}%  {n}/{frames}  "
                f"{el:5.1f}s  剩余 {eta:4.1f}s",
                flush=True,
            )
    proc.stdin.close()
    proc.wait()
    print(f"完成：{out}  ({total:.1f}s, {frames} 帧)")


def main() -> None:
    scenes, starts, total = load()
    print(f"总时长 {total:.1f}s / {int(total * FPS)} 帧")
    for scene, start in zip(scenes, starts):
        print(f"  {start:6.2f}s  {scene.id:10s} {scene.dur:5.2f}s  {len(scene.subs)} 条字幕")
    if "--preview" in sys.argv:
        preview(scenes, starts, total)
    else:
        render(scenes, starts, total)


if __name__ == "__main__":
    main()
