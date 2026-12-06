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

import sys
import tempfile
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from voxos.eval.voice import BABBLE, SR, fan_noise, make_conditions, say_to_array  # noqa: E402
from voxos.voice.mictest import wer  # noqa: E402
from voxos.voice.stt import MlxWhisperSTT, ParakeetSTT, auto_gain  # noqa: E402

COMMANDS = [
    "open safari and search for b200 prices", "text Arsalan hi I'm running late", "turn the volume down to twenty",
    "open a new terminal and start claude in opengrid", "make a note called groceries", "what's on the screen",
    "quit spotify", "take a screenshot", "message mom I'm on my way", "pause the music",
    "open notes and make a note called ideas", "go to youtube dot com", "mute", "find my resume",
    "click the start button", "close this tab", "next song", "open messages", "turn it up a little",
    "remind me to call Nikhil",
]
SPEAKERS = ["Samantha", "Daniel", "Karen", "Moira"]
MODELS = [("whisper-small.en", lambda: MlxWhisperSTT("mlx-community/whisper-small.en-mlx")),
          ("whisper-large-v3-turbo", lambda: MlxWhisperSTT("mlx-community/whisper-large-v3-turbo")),
          ("parakeet-tdt-0.6b-v2", lambda: ParakeetSTT(gain=False))]


def build(tmp: Path) -> dict[str, list[tuple[str, np.ndarray]]]:
    rng = np.random.default_rng(7)
    babble_src = [say_to_array(t, v, tmp / "s.wav") for v, t in BABBLE]
    sets: dict[str, list[tuple[str, np.ndarray]]] = {"clean": [], "chatter": [], "quiet": [], "noise": []}
    for i, cmd in enumerate(COMMANDS):
        voice = SPEAKERS[i % len(SPEAKERS)]
        pad = np.zeros(SR // 4, np.float32)
        x = np.concatenate([pad, say_to_array(cmd, voice, tmp / "s.wav"), pad])
        for cond, audio in make_conditions(x, babble_src, rng, offset=i).items():
            sets[cond].append((cmd, audio))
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
