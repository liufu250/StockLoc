"""同一句旁白，分别用几个 MiMo 音色念一遍，方便挑声音。

用法：py tools/promo_ab.py
输出：docs/宣传页/video/voice/_ab_<音色>.mp3
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import promo_script as S  # noqa: E402
import promo_voice as V  # noqa: E402

TEXT = "标签自动排版，很长的元件名也不用手动调。"
VOICES = ["冰糖", "茉莉", "白桦", "苏打", "mimo_default"]


def main() -> None:
    cfg = V.load_config()
    cfg["body"] = dict(cfg.get("body") or {})
    voice = V.HttpVoice(cfg)
    for name in VOICES:
        voice.body = {"format": "wav", "voice": name}
        try:
            raw = voice.synth(TEXT)
        except SystemExit as exc:
            print(f"  {name:12s} 失败：{exc}")
            continue
        tmp = V.OUT / f"_ab_{name}.bin"
        tmp.write_bytes(raw)
        out = V.OUT / f"_ab_{name}.mp3"
        subprocess.run(
            [
                str(V.FFMPEG), "-y", "-loglevel", "error",
                "-i", str(tmp), "-codec:a", "libmp3lame", "-q:a", "2", str(out),
            ],
            check=True,
        )
        d = V.decode(out, V.OUT / f"_ab_{name}.wav")
        print(f"  {name:12s} {d:6.2f}s  {out.name}")
        tmp.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
