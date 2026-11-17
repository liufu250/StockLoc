"""合成旁白，并记下每句字幕的时间。

两种后端：
  edge   —— 微软 edge-tts（默认，免密钥，靠 SentenceBoundary 拿时间）
  http   —— 任意 HTTP 语音合成接口（小米/火山/阿里/讯飞/OpenAI 兼容都行）
            逐句合成再拼接，所以时间点是自己算出来的，不用等边界事件

用法：
  py tools/promo_voice.py                       # 用 edge
  py tools/promo_voice.py --provider http       # 用 .promo_tts.json 里的接口
  py tools/promo_voice.py --force               # 强制重合成

密钥写在 .promo_tts.json（仓库根目录，已在 .gitignore 里，不会提交）。
输出：docs/宣传页/video/voice/<id>.mp3 + .wav + meta.json
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import subprocess
import sys
import wave
from pathlib import Path

import edge_tts

sys.path.insert(0, str(Path(__file__).resolve().parent))
import promo_script as S  # noqa: E402

FFMPEG = Path(
    r"F:\项目\拯救者的工程\通用上位机\host\vendor\ffmpeg\ffmpeg.exe"
)
OUT = S.BUILD / "voice"
CONFIG = S.ROOT / ".promo_tts.json"
TICKS = 10_000_000.0
RATE_HZ = 48000
LINE_GAP = 0.26  # http 后端逐句拼接时，句与句之间留的停顿

# 统一语速：每句的吐字速度（字/有声秒）都拧到这个值，全片听起来一个节奏。
# 小米 MiMo 每句快慢差得挺明显（实测 4.2~6.5 字/秒），所以合成后逐句校准。
TARGET_CPS = 5.85
SPEED_TOL = 0.035  # 差 3.5% 以内就不动
SPEED_MIN = 0.80  # atempo 参数：最多放慢到 0.8 倍速
SPEED_MAX = 1.40  # 最多加快到 1.4 倍速


def load_config() -> dict:
    if not CONFIG.exists():
        return {}
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SystemExit(f"{CONFIG.name} 不是合法 JSON：{exc}") from exc


def decode(mp3: Path, wav: Path) -> float:
    subprocess.run(
        [
            str(FFMPEG), "-y", "-loglevel", "error",
            "-i", str(mp3),
            "-ar", str(RATE_HZ), "-ac", "1", str(wav),
        ],
        check=True,
    )
    with wave.open(str(wav), "rb") as fh:
        return fh.getnframes() / float(fh.getframerate())


def wav_frames(path: Path) -> bytes:
    with wave.open(str(path), "rb") as fh:
        assert fh.getframerate() == RATE_HZ and fh.getnchannels() == 1
        return fh.readframes(fh.getnframes())


def write_wav(path: Path, frames: bytes) -> None:
    with wave.open(str(path), "wb") as fh:
        fh.setnchannels(1)
        fh.setsampwidth(2)
        fh.setframerate(RATE_HZ)
        fh.writeframes(frames)


# ---------------------------------------------------------------- edge 后端


async def edge_call(text: str) -> tuple[bytes, list[dict]]:
    audio = bytearray()
    sentences: list[dict] = []
    for attempt in range(3):
        audio = bytearray()
        sentences = []
        try:
            comm = edge_tts.Communicate(text, S.VOICE, rate=S.RATE, pitch=S.PITCH)
            async for chunk in comm.stream():
                if chunk["type"] == "audio":
                    audio += chunk["data"]
                elif chunk["type"] == "SentenceBoundary":
                    sentences.append(
                        {
                            "text": chunk["text"],
                            "t": chunk["offset"] / TICKS,
                            "d": chunk["duration"] / TICKS,
                        }
                    )
            if audio:
                return bytes(audio), sentences
        except Exception as exc:  # 网络抖动
            print(f"    retry: {exc}")
            await asyncio.sleep(1.5)
    raise SystemExit("edge-tts 合成失败（重试 3 次）")


async def edge_scene(scene: dict, force: bool) -> dict:
    mp3 = OUT / f"{scene['id']}.mp3"
    wav = OUT / f"{scene['id']}.wav"
    text = S.scene_text(scene)
    sentences: list[dict] = []
    if force or not mp3.exists():
        audio, sentences = await edge_call(text)
        mp3.write_bytes(audio)
    dur = decode(mp3, wav)
    if not sentences:
        # 没拿到边界时按字数均分，兜底
        total = sum(len(line) for line in scene["lines"]) or 1
        acc = 0.0
        for line in scene["lines"]:
            share = dur * len(line) / total
            sentences.append({"text": line, "t": acc, "d": share})
            acc += share
    # 字幕按脚本句子对齐：条数对不上时用边界文字自行匹配
    if len(sentences) != len(scene["lines"]):
        merged = []
        for line in scene["lines"]:
            hit = [s for s in sentences if s["text"].strip() == line]
            merged.append(hit[0] if hit else None)
        if all(merged):
            sentences = merged  # type: ignore[assignment]
    print(f"  {scene['id']:10s} {dur:6.2f}s  {len(sentences)} 句")
    return {
        "id": scene["id"],
        "text": text,
        "audio": str(mp3),
        "duration": dur,
        "sentences": sentences,
    }


# ---------------------------------------------------------------- http 后端


class HttpVoice:
    """通用 HTTP 语音合成：endpoint + 鉴权 + 请求体模板。

    也管小米 MiMo：它本质是 OpenAI 兼容的 chat/completions，
    旁白文本放在 assistant 消息里，风格提示放在 user 消息里。
    """

    def __init__(self, cfg: dict) -> None:
        self.endpoint = (cfg.get("endpoint") or "").strip()
        self.kind = (cfg.get("kind") or "generic").strip()
        if not self.endpoint and self.kind != "mimo":
            raise SystemExit(
                ".promo_tts.json 里没有 endpoint。把接口地址填进去再跑。"
            )
        self.headers = {"Content-Type": "application/json"}
        self.headers.update(cfg.get("headers") or {})
        self.key = (cfg.get("api_key") or "").strip() or os.environ.get(
            "MIMO_API_KEY", ""
        ).strip()
        if self.key and "Authorization" not in self.headers:
            self.headers["Authorization"] = f"Bearer {self.key}"
        if self.key and "api-key" not in self.headers:
            self.headers["api-key"] = self.key
        self.body = cfg.get("body") or {"text": "{text}"}
        self.audio_field = (cfg.get("audio_field") or "").strip()
        self.audio_is_base64 = bool(cfg.get("audio_base64", False))
        self.method = (cfg.get("method") or "POST").upper()

    def payload(self, text: str) -> dict:
        if self.kind == "mimo":
            body = {
                "model": S.MIMO_MODEL,
                "messages": [
                    {"role": "user", "content": S.MIMO_STYLE},
                    {"role": "assistant", "content": text},
                ],
                "audio": {
                    "format": self.body.get("format", "wav"),
                    "voice": self.body.get("voice", S.MIMO_VOICE),
                },
            }
            return body
        raw = json.dumps(self.body, ensure_ascii=False).replace("{text}", text)
        return json.loads(raw)

    def _extract(self, raw: bytes, ctype: str) -> bytes:
        if ctype.startswith("audio/") or ctype.startswith("application/octet-stream"):
            return raw
        doc = json.loads(raw.decode("utf-8"))
        field = self.audio_field
        if self.kind == "mimo" and not field:
            field = "choices.0.message.audio.data"
        node = doc
        for part in [p for p in field.split(".") if p]:
            node = node[int(part)] if isinstance(node, list) else node[part]
        if not isinstance(node, str) or not node:
            raise SystemExit(f"响应里取不到音频（audio_field={field}）")
        if node.startswith("http"):
            import urllib.request

            with urllib.request.urlopen(node, timeout=60) as resp:
                return resp.read()
        # MiMo 的 audio.data 固定是 base64；其余接口看配置
        if self.kind == "mimo" or self.audio_is_base64:
            return base64.b64decode(node)
        return node.encode()

    def synth(self, text: str) -> bytes:
        import urllib.error
        import urllib.request

        data = json.dumps(self.payload(text), ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self.endpoint, data=data, headers=self.headers, method=self.method
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                return self._extract(resp.read(), resp.headers.get("Content-Type", ""))
        except urllib.error.HTTPError as exc:
            detail = exc.read()[:500].decode("utf-8", "replace")
            raise SystemExit(f"接口返回 {exc.code}：{detail}") from exc
        except urllib.error.URLError as exc:
            raise SystemExit(f"连不上接口：{exc}") from exc


def trim_silence(frames: bytes, keep: float = 0.06) -> bytes:
    """掐掉首尾的静音，让句与句的停顿由我们自己控制。"""
    import numpy as np

    pcm = np.frombuffer(frames, dtype=np.int16)
    if not len(pcm):
        return frames
    win = int(0.01 * RATE_HZ)
    n = len(pcm) // win
    if not n:
        return frames
    energy = np.sqrt((pcm[: n * win].astype(np.float32).reshape(n, win) ** 2).mean(1))
    thr = max(float(energy.max()) * 0.03, 60.0)
    voiced = np.nonzero(energy > thr)[0]
    if not len(voiced):
        return frames
    lo = max(0, int(voiced[0] * win - keep * RATE_HZ))
    hi = min(len(pcm), int((voiced[-1] + 1) * win + keep * RATE_HZ))
    return frames[lo * 2: hi * 2]


def spoken_chars(text: str) -> int:
    """这句大概几个音：汉字一字一个，字母数字一个字符一个。"""

    return sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff" or ch.isalnum())


def voiced_seconds(frames: bytes) -> float:
    """这句话真正在出声的时长——不含停顿，用来量吐字速度。"""
    import numpy as np

    pcm = np.frombuffer(frames, dtype=np.int16)
    win = int(0.02 * RATE_HZ)
    n = len(pcm) // win
    if not n:
        return 0.0
    energy = np.sqrt((pcm[: n * win].astype(np.float32).reshape(n, win) ** 2).mean(1))
    thr = max(float(energy.max()) * 0.03, 60.0)
    return float((energy > thr).sum()) * 0.02


def stretch(frames: bytes, factor: float, tag: str) -> bytes:
    """变速不变调：factor > 1 是加快。"""
    src = OUT / f".{tag}_src.wav"
    dst = OUT / f".{tag}_spd.wav"
    write_wav(src, frames)
    subprocess.run(
        [
            str(FFMPEG), "-y", "-loglevel", "error",
            "-i", str(src), "-filter:a", f"atempo={factor:.4f}",
            "-ar", str(RATE_HZ), "-ac", "1", str(dst),
        ],
        check=True,
    )
    out = wav_frames(dst)
    src.unlink(missing_ok=True)
    dst.unlink(missing_ok=True)
    return out


def level_speed(frames: bytes, line: str, tag: str) -> bytes:
    """把这一句的吐字速度拧到 TARGET_CPS，全片听起来就是一个语速。

    按有声时长算，句中的停顿原样保留；差得不多就不动，免得白重采样一遍。
    """
    chars = spoken_chars(line)
    voiced = voiced_seconds(frames)
    if chars < 4 or voiced < 0.4:
        return frames
    cps = chars / voiced
    # atempo 的倍数就是「加快多少倍」：说得慢（cps 小）就要加大倍数。
    factor = TARGET_CPS / cps
    if abs(factor - 1.0) <= SPEED_TOL:
        return frames
    return stretch(frames, max(SPEED_MIN, min(SPEED_MAX, factor)), tag)


def http_scene(scene: dict, force: bool, voice: HttpVoice) -> dict:
    """逐句合成再拼接：时间点由实际时长累加得到，字幕天然对齐。"""
    mp3 = OUT / f"{scene['id']}.mp3"
    wav = OUT / f"{scene['id']}.wav"
    side = OUT / f"{scene['id']}.times.json"
    text = S.scene_text(scene)
    if force or not mp3.exists() or not wav.exists() or not side.exists():
        print(f"    合成 {scene['id']}（{len(scene['lines'])} 句）")
        chunks: list[bytes] = []
        gap = b"\x00\x00" * int(LINE_GAP * RATE_HZ)
        sentences: list[dict] = []
        acc = 0.0
        for i, line in enumerate(scene["lines"]):
            tmp = OUT / f".{scene['id']}_{i}.bin"
            tmp.write_bytes(voice.synth(line))
            tmp_wav = OUT / f".{scene['id']}_{i}.wav"
            subprocess.run(
                [
                    str(FFMPEG), "-y", "-loglevel", "error",
                    "-i", str(tmp),
                    "-ar", str(RATE_HZ), "-ac", "1", str(tmp_wav),
                ],
                check=True,
            )
            frames = trim_silence(wav_frames(tmp_wav))
            frames = level_speed(frames, line, f"{scene['id']}_{i}")
            dur = len(frames) / 2 / RATE_HZ
            if i:
                chunks.append(gap)
                acc += LINE_GAP
            sentences.append({"text": line, "t": round(acc, 3), "d": round(dur, 3)})
            chunks.append(frames)
            acc += dur
            tmp.unlink(missing_ok=True)
            tmp_wav.unlink(missing_ok=True)
        write_wav(wav, b"".join(chunks))
        subprocess.run(
            [
                str(FFMPEG), "-y", "-loglevel", "error",
                "-i", str(wav), "-codec:a", "libmp3lame", "-q:a", "2", str(mp3),
            ],
            check=True,
        )
        side.write_text(
            json.dumps(sentences, ensure_ascii=False, indent=1), encoding="utf-8"
        )
    dur = decode(mp3, wav)
    if side.exists():
        sentences = json.loads(side.read_text(encoding="utf-8"))
    else:
        sentences = _split_times(scene, wav)
    print(f"  {scene['id']:10s} {dur:6.2f}s  {len(sentences)} 句")
    return {
        "id": scene["id"],
        "text": text,
        "audio": str(mp3),
        "duration": dur,
        "sentences": sentences,
    }


def _split_times(scene: dict, wav: Path) -> list[dict]:
    """按静音切分拼好的 wav，回到每句的起止时间。"""
    import numpy as np

    frames = wav_frames(wav)
    pcm = np.frombuffer(frames, dtype=np.int16).astype(np.float32)
    win = int(0.02 * RATE_HZ)
    n = len(pcm) // win
    if n == 0:
        return []
    energy = np.sqrt((pcm[: n * win].reshape(n, win) ** 2).mean(1))
    thr = max(energy.max() * 0.02, 30.0)
    voiced = energy > thr
    # 找连续有声段，太短的合并掉
    spans: list[list[int]] = []
    start = None
    for i, v in enumerate(voiced):
        if v and start is None:
            start = i
        elif not v and start is not None:
            spans.append([start, i])
            start = None
    if start is not None:
        spans.append([start, n])
    merged: list[list[int]] = []
    for s in spans:
        if merged and s[0] - merged[-1][1] < int(0.18 / 0.02):
            merged[-1][1] = s[1]
        else:
            merged.append(s)
    lines = scene["lines"]
    if len(merged) == len(lines):
        return [
            {
                "text": line,
                "t": s[0] * 0.02,
                "d": (s[1] - s[0]) * 0.02,
            }
            for line, s in zip(lines, merged)
        ]
    # 切不准就按字数均分
    dur = len(pcm) / RATE_HZ
    total = sum(len(x) for x in lines) or 1
    out, acc = [], 0.0
    for line in lines:
        share = dur * len(line) / total
        out.append({"text": line, "t": acc, "d": share})
        acc += share
    return out


# ---------------------------------------------------------------- main


async def probe(cfg: dict, provider: str) -> None:
    """先用一句话试接口：能出声再跑全片，不用等 11 段合成完才报错。"""
    line = "库位管家，料在哪一格，搜一下就知道。"
    print(f"probe: {line}")
    if provider == "edge":
        audio, _ = await edge_call(line)
        out = OUT / "_probe.mp3"
        out.write_bytes(audio)
    else:
        out = OUT / "_probe.bin"
        out.write_bytes(HttpVoice(cfg).synth(line))
    subprocess.run(
        [
            str(FFMPEG), "-y", "-loglevel", "error",
            "-i", str(out), "-ar", str(RATE_HZ), "-ac", "1", str(OUT / "_probe.wav"),
        ],
        check=True,
    )
    d = decode(out, OUT / "_probe.wav")
    print(f"OK  {d:.2f}s  → {OUT / '_probe.wav'}")


async def main() -> None:
    force = "--force" in sys.argv
    cfg = load_config()
    cli = None
    if "--provider" in sys.argv:
        cli = sys.argv[sys.argv.index("--provider") + 1]
    # 命令行优先；没给就听配置里的 provider
    provider = cli or cfg.get("provider") or "edge"
    OUT.mkdir(parents=True, exist_ok=True)
    if "--probe" in sys.argv:
        await probe(cfg, provider)
        return
    if provider == "edge":
        print(f"voice={S.VOICE} rate={S.RATE}")
        meta = [await edge_scene(scene, force) for scene in S.SCENES]
    else:
        voice = HttpVoice(cfg)
        print(f"http={voice.endpoint} kind={voice.kind} voice={cfg.get('body', {}).get('voice', '')}")
        meta = [http_scene(scene, force, voice) for scene in S.SCENES]
    (OUT / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    total = sum(m["duration"] for m in meta) + len(meta) * (S.LEAD + S.TAIL)
    print(f"语音合计 {total:.1f}s（含留白 {len(meta)}×{S.LEAD + S.TAIL:.2f}s）")


if __name__ == "__main__":
    asyncio.run(main())
