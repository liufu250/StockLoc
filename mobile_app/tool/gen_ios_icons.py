"""iOS 桌面图标：和 lib/splash.dart 的 SlotGridMark、Android 的 ic_launcher 同一份几何。

iOS 由系统自己裁圆角，所以这里画满幅底色（#F4F8FE）+ 中间的 3x3 格子，
不再画 Android 那层圆角底板。全部输出不透明 RGB（App Store 校验会拒 alpha）。

    py mobile_app/tool/gen_ios_icons.py

改图形时和 Android 的 gen_icons 一起改（见 README「启动页与图标」）。
"""
import os

from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, 'ios', 'Runner', 'Assets.xcassets', 'AppIcon.appiconset')
S = 4  # 超采样
ACCENT = (10, 132, 255, 255)
BG = (244, 248, 254, 255)
C = dict(
    filled=(231, 238, 249, 255), filled_border=(211, 223, 240, 255),
    empty=(255, 255, 255, 255), empty_border=(230, 236, 244, 255),
)
GRID = [
    [1, 0, 2],
    [0, 1, 1],
    [1, 0, 1],
]

SIZES = {
    'Icon-App-20x20@1x.png': 20,
    'Icon-App-20x20@2x.png': 40,
    'Icon-App-20x20@3x.png': 60,
    'Icon-App-29x29@1x.png': 29,
    'Icon-App-29x29@2x.png': 58,
    'Icon-App-29x29@3x.png': 87,
    'Icon-App-40x40@1x.png': 40,
    'Icon-App-40x40@2x.png': 80,
    'Icon-App-40x40@3x.png': 120,
    'Icon-App-60x60@2x.png': 120,
    'Icon-App-60x60@3x.png': 180,
    'Icon-App-76x76@1x.png': 76,
    'Icon-App-76x76@2x.png': 152,
    'Icon-App-83.5x83.5@2x.png': 167,
    'Icon-App-1024x1024@1x.png': 1024,
}


def draw(w):
    im = Image.new('RGBA', (w, w), BG)
    d = ImageDraw.Draw(im)
    side = w * 0.62
    ox = (w - side) / 2
    oy = (w - side) / 2
    gap = side * 0.055
    cell = (side - gap * 2) / 3
    rad = cell * 0.16

    for r in range(3):
        for k in range(3):
            v = GRID[r][k]
            x0 = ox + k * (cell + gap)
            y0 = oy + r * (cell + gap)
            box = [x0, y0, x0 + cell, y0 + cell]
            if v == 2:
                d.rounded_rectangle(box, radius=rad, fill=C['empty'],
                                    outline=ACCENT, width=max(2, int(w * 0.024)))
            elif v == 1:
                d.rounded_rectangle(box, radius=rad, fill=C['filled'],
                                    outline=C['filled_border'],
                                    width=max(1, int(w * 0.009)))
            else:
                d.rounded_rectangle(box, radius=rad, fill=C['empty'],
                                    outline=C['empty_border'],
                                    width=max(1, int(w * 0.009)))
    return im


def main():
    master = draw(1024 * S)
    for name, px in SIZES.items():
        master.resize((px, px), Image.LANCZOS).convert('RGB').save(
            os.path.join(OUT, name), optimize=True)
    print('ios icons written:', len(SIZES))


if __name__ == '__main__':
    main()
