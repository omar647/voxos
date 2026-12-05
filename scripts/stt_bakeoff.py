"""Speech-model bake-off for VoxOS commands, in rooms like the real one.

The first live sessions showed the real problem: other people talking near the laptop. So each command is tested
in four conditions:
  clean     the command alone
  chatter   two other voices talking over it (unrelated sentences, about 5 dB quieter than the speaker)
  quiet     the speaker 24 dB quieter (far from the mic), with a little room noise
  noise     no speech at all, only fan-like noise: any text here is invented
Speech comes from macOS voices. That's a repeatable stand-in, not a human mic, so treat the numbers as relative.

    PYTHONPATH=src .venv/bin/python scripts/stt_bakeoff.py          # writes docs/STT_BAKEOFF.md
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from voxos.voice.mictest import wer  # noqa: E402
from voxos.voice.stt import MlxWhisperSTT, ParakeetSTT, auto_gain  # noqa: E402

SR = 16000
COMMANDS = [
    "open safari and search for b200 prices", "text Arsalan hi I'm running late", "turn the volume down to twenty",
    "open a new terminal and start claude in opengrid", "make a note called groceries", "what's on the screen",
    "quit spotify", "take a screenshot", "message mom I'm on my way", "pause the music",
    "open notes and make a note called ideas", "go to youtube dot com", "mute", "find my resume",
    "click the start button", "close this tab", "next song", "open messages", "turn it up a little",
    "remind me to call Nikhil",
]
SPEAKERS = ["Samantha", "Daniel", "Karen", "Moira"]
BABBLE = [("Tessa", "I told her we should leave around six because the traffic gets really bad after that and nobody "
                    "wants to sit there for an hour"),
          ("Rishi", "The game last night was unbelievable, they came back in the last two minutes and the whole place "
                    "went crazy, I still can't believe it"),
          ("Reed", "Did you see what he posted, honestly I think it was a joke but half the comments took it "
                   "seriously and now everyone is arguing about it")]
MODELS = [("whisper-small.en", lambda: MlxWhisperSTT("mlx-community/whisper-small.en-mlx")),
          ("whisper-large-v3-turbo", lambda: MlxWhisperSTT("mlx-community/whisper-large-v3-turbo")),
          ("parakeet-tdt-0.6b-v2", lambda: ParakeetSTT(gain=False))]


def say(text: str, voice: str, tmp: Path) -> np.ndarray:
    path = tmp / "s.wav"
    subprocess.run(["say", "-v", voice, "-o", str(path), "--data-format=LEI16@16000", text], check=True, timeout=60)
    w = wave.open(str(path))
    return np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768


def rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(x ** 2) + 1e-12))


def fan_noise(n: int, rng: np.random.Generator, level: float) -> np.ndarray:
    white = rng.standard_normal(n).astype(np.float32)
    brown = np.cumsum(white)
    brown -= np.convolve(brown, np.ones(400) / 400, mode="same")    # remove drift, keep the low rumble
    return (brown / (rms(brown) + 1e-9) * level).astype(np.float32)


def build(tmp: Path) -> dict[str, list[tuple[str, np.ndarray]]]:
    rng = np.random.default_rng(7)
    babble_src = [say(t, v, tmp) for v, t in BABBLE]
    sets: dict[str, list[tuple[str, np.ndarray]]] = {"clean": [], "chatter": [], "quiet": [], "noise": []}
    for i, cmd in enumerate(COMMANDS):
        voice = SPEAKERS[i % len(SPEAKERS)]
        x = np.concatenate([np.zeros(SR // 4, np.float32), say(cmd, voice, tmp), np.zeros(SR // 4, np.float32)])
        sets["clean"].append((cmd, x))
        bab = np.zeros_like(x)
        for j in range(2):
            src = babble_src[(i + j) % len(babble_src)]
            start = int(rng.integers(0, max(1, src.size - x.size)))
            seg = src[start:start + x.size]
            bab[:seg.size] += seg
        bab *= (rms(x) / (rms(bab) + 1e-9)) * 10 ** (-5 / 20)       # babble 5 dB under the speaker
        sets["chatter"].append((cmd, np.clip(x + bab, -1, 1)))
        q = x * 10 ** (-24 / 20) + fan_noise(x.size, rng, 0.0008)
        sets["quiet"].append((cmd, q.astype(np.float32)))
    for k in range(10):
        sets["noise"].append(("", fan_noise(SR * 3, rng, 0.004 * (k + 1))))
    return sets


def main() -> int:
    with tempfile.TemporaryDirectory() as t:
        sets = build(Path(t))
    rows = []
    for name, make in MODELS:
        stt = make()
        stt.warmup()
        for gain in (False, True):
            row = {"model": name + (" + auto-gain" if gain else ""), "ms": []}
            for cond, clips in sets.items():
                errs, invented = [], 0
                for ref, audio in clips:
                    a = auto_gain(audio) if gain else audio
                    t0 = time.perf_counter()
                    text = stt.transcribe(a, SR).text
                    row["ms"].append((time.perf_counter() - t0) * 1000)
                    if cond == "noise":
                        invented += bool(text.strip(" .!?,"))
                    else:
                        errs.append(min(1.0, wer(ref, text)))
                row[cond] = f"{invented}/{len(clips)} invented" if cond == "noise" else f"{np.mean(errs):.1%}"
            row["median_ms"] = f"{np.median(row['ms']):.0f}"
            rows.append(row)
            print(row["model"], {k: row[k] for k in ("clean", "chatter", "quiet", "noise", "median_ms")}, flush=True)
    lines = ["# Speech-model bake-off (VoxOS commands)", "",
             "Word error rate (lower is better), capped at 100% per clip. 20 commands spoken by 4 macOS voices. "
             "**chatter**: two other voices talking 5 dB under the speaker. **quiet**: the speaker 24 dB quieter, "
             "plus room noise. **noise**: fan-like noise with nobody speaking, so any text is invented. Synthetic "
             "voices, so compare the models with each other, not with real-world numbers. Reproduce: "
             "`scripts/stt_bakeoff.py`.", "",
             "| Model | clean | chatter | quiet | noise only | median latency |", "|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['model']} | {r['clean']} | {r['chatter']} | {r['quiet']} | {r['noise']} | {r['median_ms']} ms |")
    (ROOT / "docs" / "STT_BAKEOFF.md").write_text("\n".join(lines) + "\n")
    print("wrote docs/STT_BAKEOFF.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
