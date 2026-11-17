"""把实拍片段拆成逐帧 + 音轨，供 promo_video 合成进宣传片。

用法：py tools/promo_film.py [源文件]
默认读 docs/宣传页/video/ 下唯一一个 `[0-9a-f]{32}.mp4`。
输出：docs/宣传页/shots/film/label/001.jpg…   逐帧（手机竖屏，按 FILM_FPS 播放）
      docs/宣传页/video/voice/film_source.wav 原片音轨（48k 立体声）
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import promo_script as S  # noqa: E402

FFMPEG = Path(r"F:\项目\拯救者的工程\通用上位机\host\vendor\ffmpeg\ffmpeg.exe")
RAW = S.BUILD / "72bdcee4ad03bec8260365397a2e1d24.mp4"


def main() -> None:
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else RAW
    if not src.exists():
        raise SystemExit(f"找不到实拍片段：{src}")

    dst = S.FILM_DIR
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True, exist_ok=True)
    # scale 到 540 宽：1920 的卡片高度只吃得下 540×960，再大是浪费
    subprocess.run(
        [
            str(FFMPEG), "-loglevel", "error", "-y",
            "-i", str(src),
            "-vf", f"fps={S.FILM_FPS},scale=540:-2:flags=lanczos",
            "-q:v", "3",
            str(dst / "%03d.jpg"),
        ],
        check=True,
    )
    frames = sorted(dst.glob("*.jpg"))
    if not frames:
        raise SystemExit("抽帧失败")

    wav = S.FILM_AUDIO
    wav.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            str(FFMPEG), "-loglevel", "error", "-y",
            "-i", str(src), "-vn", "-ar", "48000", "-ac", "2",
            str(wav),
        ],
        check=True,
    )

    with wave.open(str(wav), "rb") as fh:
        dur = fh.getnframes() / fh.getframerate()
        data = np.frombuffer(fh.readframes(fh.getnframes()), dtype=np.int16)
    peak = float(np.abs(data).max()) if data.size else 0.0
    print(f"帧：{len(frames)} 张（{len(frames) / S.FILM_FPS:.2f}s）→ {dst}")
    print(f"音轨：{dur:.2f}s，峰值 {peak:.0f}/32768")
    if peak <= 0:
        print("  ！原片没有音轨采样")


if __name__ == "__main__":
    main()
