"""`voxos mic-test`: pick the speech model on your own voice, mic and room instead of on synthetic speech.

You read a few short commands aloud. Each one is saved to ~/.voxos/mic_test/. Then every candidate Whisper model
transcribes all of them, and the word error rate (WER) and latency are printed. The most accurate model whose median
latency is acceptable is written to ~/.voxos/config.json, and `voxos listen` uses it from then on.
"""

from __future__ import annotations

import json
import os
import re
import time
import wave
from pathlib import Path
from typing import Callable, Iterable

import numpy as np

CANDIDATES = ("hybrid", "mlx-community/parakeet-tdt-0.6b-v2", "mlx-community/whisper-small.en-mlx",
              "mlx-community/whisper-large-v3-turbo")
CONFIG = Path.home() / ".voxos" / "config.json"
OUT_DIR = Path.home() / ".voxos" / "mic_test"
MAX_LATENCY_S = 1.2       # a slower model has to be clearly better to be worth the wait


def phrases(contact: str | None = None) -> list[str]:
    name = contact or "Arsalan"
    return [
        "open safari and search for b200 prices",
        f"text {name} hi I'm running late",
        "turn the volume down to twenty",
        "open a new terminal and start claude in opengrid",
        "make a note called groceries",
        "what's on the screen",
        "quit spotify",
        "take a screenshot",
    ]


def words(text: str) -> list[str]:
    t = text.lower().replace("’", "'")
    t = re.sub(r"\b20\b", "twenty", t)
    return re.findall(r"[a-z0-9']+", t)


def normalize_for_wer(text: str) -> str:
    """The same words written the same way: spelled letters joined ("S L A C K" -> "SLACK"), number words as digits
    ("thirty five" -> "35"), "see you" for "CU". A transcript that writes them the other way heard them right."""
    from voxos.nlu.normalize import ONES, TENS, words_to_int
    from voxos.voice.stt import join_spelled
    t = join_spelled(text).lower()
    t = re.sub(r"\bcu\b", "see you", t)
    num = "|".join(sorted([*ONES, *TENS, "hundred"], key=len, reverse=True))
    t = re.sub(rf"\b(?:{num})(?:[\s-]+(?:{num}))*\b", lambda m: str(words_to_int(m.group(0)) or m.group(0)), t)
    return t


def normalized_wer(ref: str, hyp: str) -> float:
    return wer(normalize_for_wer(ref), normalize_for_wer(hyp))


def wer(ref: str, hyp: str) -> float:
    """Word error rate: word-level edit distance divided by the reference length."""
    r, h = words(ref), words(hyp)
    d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            cur = min(d[j] + 1, d[j - 1] + 1, prev + (r[i - 1] != h[j - 1]))
            prev, d[j] = d[j], cur
    return d[len(h)] / max(1, len(r))


def save_wav(path: Path, audio: np.ndarray, sr: int = 16000) -> None:
    from voxos.core.privacy import FILE_MODE, private_dir
    private_dir(path.parent)        # recordings of the user's voice: the user's only (0700 / 0600)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, FILE_MODE)
    os.close(fd)
    os.chmod(str(path), FILE_MODE)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())


def load_wav(path: Path) -> np.ndarray:
    with wave.open(str(path)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768


def evaluate(clips: list[tuple[str, np.ndarray]], make_stt: Callable[[str], object],
             models: Iterable[str] = CANDIDATES, log: Callable[[str], None] = print) -> list[dict]:
    """[{model, wer, median_s, heard: [...]}] for each model over the clips (reference text, audio)."""
    out = []
    for m in models:
        log(f"  transcribing with {m.split('/')[-1]}...")
        stt = make_stt(m)
        getattr(stt, "warmup", lambda: None)()
        errs, times, heard = [], [], []
        for ref, audio in clips:
            t = time.perf_counter()
            text = stt.transcribe(audio, 16000).text
            times.append(time.perf_counter() - t)
            errs.append(wer(ref, text))
            heard.append(text)
        out.append({"model": m, "wer": float(np.mean(errs)), "median_s": float(np.median(times)), "heard": heard})
    return out


MATCH_WER = 0.6        # a clip no model gets within this of the prompt probably isn't the prompt
MIN_VALID = 4


def valid_clips(clips: list[tuple[str, np.ndarray]], results: list[dict], match_wer: float = MATCH_WER) -> list[int]:
    """Indices of clips that sound like the line that was asked for. The first live mic test recorded people
    talking nearby ("Alexis, and she's pregnant") instead, and picked a model based on that."""
    return [i for i, (ref, _) in enumerate(clips)
            if min(wer(ref, r["heard"][i]) for r in results) <= match_wer]


def restrict(clips: list[tuple[str, np.ndarray]], results: list[dict], keep: list[int]) -> list[dict]:
    """Results re-scored on the kept clips only."""
    out = []
    for r in results:
        errs = [wer(clips[i][0], r["heard"][i]) for i in keep]
        out.append({**r, "wer": float(np.mean(errs)) if errs else 1.0})
    return out


def choose(results: list[dict], max_latency_s: float = MAX_LATENCY_S) -> str:
    ok = [r for r in results if r["median_s"] <= max_latency_s] or results
    best = min(ok, key=lambda r: (round(r["wer"], 3), r["median_s"]))
    return best["model"]


def write_choice(model: str, path: Path = CONFIG) -> None:
    cfg = json.loads(path.read_text()) if path.exists() else {}
    cfg["stt_model"] = model
    from voxos.core.privacy import write_private
    write_private(path, json.dumps(cfg, indent=1) + "\n")


def configured_model(default: str, path: Path = CONFIG) -> str:
    try:
        return json.loads(path.read_text()).get("stt_model") or default
    except (OSError, ValueError):
        return default


def record_one(prompt_fn: Callable[[], None], timeout_s: float = 12.0) -> np.ndarray | None:
    """Record one utterance from the mic: from speech onset until a pause."""
    from voxos.voice.audio import MicStream
    from voxos.voice.vad import EnergyVAD
    import threading
    vad = EnergyVAD(hangover_ms=700)
    stop = threading.Event()
    deadline = time.time() + timeout_s
    with MicStream() as mic:
        for _ in range(15):                     # ~0.3 s to learn the room's noise floor
            next(mic.frames(stop), None)
        prompt_fn()
        for f in mic.frames(stop):
            for u in vad.feed(f):
                return u.audio
            if time.time() > deadline:
                break
    u = vad.flush()
    return u.audio if u is not None else None
