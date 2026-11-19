"""用小米 MiMo TTS 念一句旁白，先听听像不像人。

用法：py tools/promo_try.py [文字]
没有参数就用第一段的旁白。输出：docs/宣传页/video/voice/_try.mp3
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import promo_script as S  # noqa: E402
import promo_voice as V  # noqa: E402


def main() -> None:
    text = sys.argv[1] if len(sys.argv) > 1 else S.SCENES[0]["lines"][1]
    cfg = V.load_config()
    voice = V.HttpVoice(cfg)
    print(f"model={S.MIMO_MODEL} voice={cfg.get('body', {}).get('voice', S.MIMO_VOICE)}")
    print(f"style={S.MIMO_STYLE}")
    print(f"text={text}")
    raw = voice.synth(text)
    tmp = V.OUT / "_try.bin"
    tmp.write_bytes(raw)
    out = V.OUT / "_try.mp3"
    subprocess.run(
        [
            str(V.FFMPEG), "-y", "-loglevel", "error",
            "-i", str(tmp), "-codec:a", "libmp3lame", "-q:a", "2", str(out),
        ],
        check=True,
    )
    print(f"OK  {out}  ({len(raw) // 1024} KB)")


if __name__ == "__main__":
    main()
