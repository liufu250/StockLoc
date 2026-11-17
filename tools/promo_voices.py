"""挑音色用：同一段旁白，换几个音色各念一遍，拼成一条可试听的 mp3。

用法：py tools/promo_voices.py
输出：docs/宣传页/video/voice/_试听_<音色>.mp3
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import promo_script as S  # noqa: E402
import promo_voice as V  # noqa: E402

# 挑几句有代表性的：开头、干货、结尾
LINES = [
    "库位管家，让每一格都能被搜到。",
    "点开入库，把淘宝或其他平台的订单导进去。",
    "料号、数量、封装、链接，AI 自动识别。",
    "双击一条记录，直接跳到库位图。",
    "库位管家，把找料的时间，留给设计。",
]

FEMALE_STYLE = S.MIMO_STYLE
MALE_STYLE = (
    "一段产品宣传片的旁白，男声，普通话标准，吐字清楚。"
    "像在给同事介绍自己天天用的工具，语气沉稳、自信，不端着，"
    "不要播音腔，也不要夸张的抑扬顿挫。语速比日常说话稍快一点，句末自然落下。"
)

CANDIDATES = [
    ("冰糖", FEMALE_STYLE),
    ("茉莉", FEMALE_STYLE),
    ("白桦", MALE_STYLE),
    ("苏打", MALE_STYLE),
]


def main() -> None:
    cfg = V.load_config()
    voice = V.HttpVoice(cfg)
    tmp_dir = V.OUT / "_pick"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    gap = b"\x00\x00" * int(0.28 * V.RATE_HZ)
    for name, style in CANDIDATES:
        chunks: list[bytes] = []
        ok = True
        for i, line in enumerate(LINES):
            payload = {
                "model": S.MIMO_MODEL,
                "messages": [
                    {"role": "user", "content": style},
                    {"role": "assistant", "content": line},
                ],
                "audio": {"format": "wav", "voice": name},
            }
            import urllib.request

            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(
                voice.endpoint, data=data, headers=voice.headers, method="POST"
            )
            try:
                with urllib.request.urlopen(req, timeout=120) as resp:
                    raw = voice._extract(
                        resp.read(), resp.headers.get("Content-Type", "")
                    )
            except Exception as exc:  # noqa: BLE001
                print(f"  {name}: {exc}")
                ok = False
                break
            piece = tmp_dir / f"{name}_{i}.bin"
            piece.write_bytes(raw)
            piece_wav = tmp_dir / f"{name}_{i}.wav"
            subprocess.run(
                [
                    str(V.FFMPEG), "-y", "-loglevel", "error",
                    "-i", str(piece),
                    "-ar", str(V.RATE_HZ), "-ac", "1", str(piece_wav),
                ],
                check=True,
            )
            if i:
                chunks.append(gap)
            chunks.append(V.trim_silence(V.wav_frames(piece_wav)))
            piece.unlink(missing_ok=True)
            piece_wav.unlink(missing_ok=True)
        if not ok:
            continue
        out_wav = tmp_dir / f"{name}.wav"
        V.write_wav(out_wav, b"".join(chunks))
        out = V.OUT / f"_试听_{name}.mp3"
        subprocess.run(
            [
                str(V.FFMPEG), "-y", "-loglevel", "error",
                "-i", str(out_wav), "-codec:a", "libmp3lame", "-q:a", "2", str(out),
            ],
            check=True,
        )
        d = V.decode(out, tmp_dir / "x.wav")
        print(f"  {name:6s} {d:6.2f}s  {out.name}")


if __name__ == "__main__":
    main()
