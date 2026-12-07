"""Helpers for the offline voice harness (scripts/voice_e2e.py) and the speech bake-off (scripts/stt_bakeoff.py).

Synthetic rooms: a command spoken by a macOS voice (written to a file with `say -o`, never played), then
  clean     the command alone
  chatter   two other voices talking over it, 5 dB under the speaker
  quiet     the speaker 24 dB quieter (far from the mic), plus a little room noise
  noise     no speech at all, only fan-like noise: any text here is invented
  room      someone near the mic talking to someone else (ROOM_LINES) over the chatter: nothing may happen
and the pieces to stream a clip through the voice loop frame by frame and summarize per-stage latencies.
"""

from __future__ import annotations

import re
import subprocess
import time
import wave
from pathlib import Path
from typing import Callable, Iterable, Iterator

import numpy as np

SR = 16000
CONDITIONS = ("clean", "chatter", "quiet", "noise")
BABBLE = [("Tessa", "I told her we should leave around six because the traffic gets really bad after that and nobody "
                    "wants to sit there for an hour"),
          ("Rishi", "The game last night was unbelievable, they came back in the last two minutes and the whole place "
                    "went crazy, I still can't believe it"),
          ("Reed", "Did you see what he posted, honestly I think it was a joke but half the comments took it "
                   "seriously and now everyone is arguing about it")]
# Someone in the room talking near the mic without addressing VoxOS (the "room" condition: nothing may happen).
# Requests to other people, and sentences that start with words close to "Vox" (box, fox, boss, docs, socks...).
ROOM_LINES = [
    "Can you open the window, it's getting hot in here",
    "Turn the music down a little, I'm on a call",
    "Close the door behind you when you leave",
    "Box it up and send it back to them tomorrow",
    "Boxes go in the garage, the bags go upstairs",
    "Fox News had it on all night long",
    "Boss wants the report by Friday, so open a new draft",
    "Docs are in the shared folder if you need them",
    "Socks are in the dryer, can you grab them",
    "Vocal warmups help before the show starts",
    "Box, the one on the left, open it carefully",
    "Look it up on your phone and send me the link",
    "Search me, I have no idea where he went",
    "Play the next one, this song is terrible",
    "Mute yourself, there's a dog barking",
    "Go to the store and get some milk please",
    "Volume on the TV is way too loud",
    "Fox and the hound was my favorite movie",
    "Box office numbers were huge this weekend",
    "Bach is playing in the other room",
    "Boss, can you believe what he said in the meeting",
    "Max, could you grab the door for me",
    "Thanks, can you pass the salt",
    "Fox, open season starts next week apparently",
]


def say_to_array(text: str, voice: str, path: Path) -> np.ndarray:
    """Synthesize `text` to a 16 kHz WAV file (silent: `say -o` writes the file and plays nothing) and load it."""
    subprocess.run(["say", "-v", voice, "-o", str(path), "--data-format=LEI16@16000", text], check=True, timeout=60)
    with wave.open(str(path)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768


def with_pauses(text: str, seconds: float) -> str:
    """`text` with a silence of `seconds` (macOS `say` [[slnc]] command, mid-sentence prosody kept) at each comma and
    before each "and" / "then"; a command with none of those gets one in the middle. Used to check that a person
    who pauses mid-sentence isn't cut off by the early end of speech."""
    if seconds <= 0:
        return text
    gap = f" [[slnc {int(seconds * 1000)}]] "
    out = re.sub(r",\s*", "," + gap, text)
    out = re.sub(r"(?<!\]\])\s+(?=(?:and|then)\b)", gap, out)
    if out == text:
        w = text.split()
        if len(w) < 2:
            return text
        out = " ".join(w[: len(w) // 2]) + gap + " ".join(w[len(w) // 2:])
    return re.sub(r"\s+", " ", out).strip()


def rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.asarray(x, np.float32) ** 2) + 1e-12))


def fan_noise(n: int, rng: np.random.Generator, level: float) -> np.ndarray:
    white = rng.standard_normal(n).astype(np.float32)
    brown = np.cumsum(white)
    brown -= np.convolve(brown, np.ones(400) / 400, mode="same")    # remove drift, keep the low rumble
    return (brown / (rms(brown) + 1e-9) * level).astype(np.float32)


def babble_for(n: int, sources: list[np.ndarray], rng: np.random.Generator, offset: int = 0) -> np.ndarray:
    """Two overlapping background voices, n samples long."""
    bab = np.zeros(n, np.float32)
    for j in range(2):
        src = sources[(offset + j) % len(sources)]
        start = int(rng.integers(0, max(1, src.size - n)))
        seg = src[start:start + n]
        bab[:seg.size] += seg
    return bab


def make_conditions(x: np.ndarray, babble_sources: list[np.ndarray], rng: np.random.Generator,
                    offset: int = 0) -> dict[str, np.ndarray]:
    """clean / chatter / quiet versions of one padded command clip (same length, same sample positions)."""
    bab = babble_for(x.size, babble_sources, rng, offset)
    bab *= (rms(x) / (rms(bab) + 1e-9)) * 10 ** (-5 / 20)           # babble 5 dB under the speaker
    quiet = x * 10 ** (-24 / 20) + fan_noise(x.size, rng, 0.0008)
    return {"clean": x, "chatter": np.clip(x + bab, -1, 1).astype(np.float32), "quiet": quiet.astype(np.float32)}


def speech_span(audio: np.ndarray, sr: int = SR, frame_ms: int = 10, below_peak_db: float = 40.0) -> tuple[float, float]:
    """(start_s, end_s) of the speech in a clean clip: first and last frame within `below_peak_db` of the loudest.
    The harness measures every latency from end_s, the moment the speaker stops."""
    x = np.asarray(audio, np.float32).reshape(-1)
    n = max(1, sr * frame_ms // 1000)
    k = x.size // n
    if k == 0:
        return 0.0, 0.0
    e = 20 * np.log10(np.sqrt(np.mean(x[: k * n].reshape(k, n) ** 2, axis=1)) + 1e-9)
    on = np.nonzero(e >= e.max() - below_peak_db)[0]
    if e.max() < -80 or on.size == 0:
        return 0.0, 0.0
    return on[0] * n / sr, (on[-1] + 1) * n / sr


def frames(audio: np.ndarray, frame_ms: int = 30, sr: int = SR) -> Iterator[np.ndarray]:
    n = sr * frame_ms // 1000
    x = np.asarray(audio, np.float32).reshape(-1)
    for i in range(0, x.size, n):
        yield x[i:i + n]


def stream(feed: Callable[[np.ndarray], None], audio: np.ndarray, frame_ms: int = 30, realtime: bool = True,
           sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.perf_counter,
           on_frame: Callable[[int], None] | None = None) -> float:
    """Feed `audio` frame by frame. In real time, frame i is delivered when it would have finished arriving from a
    mic (start + (i+1) * frame); if feed() falls behind (a slow transcription), later frames arrive late, as from a
    mic's queue. Returns the stream's start time on `clock`."""
    start = clock()
    fs = frame_ms / 1000
    for i, f in enumerate(frames(audio, frame_ms)):
        if realtime:
            wait = start + (i + 1) * fs - clock()
            if wait > 0:
                sleep(wait)
        if on_frame is not None:
            on_frame(i)
        feed(f)
    return start


def pct(xs: Iterable[float], q: float) -> float:
    """Nearest-rank percentile (q in 0..1); 0.0 for no data."""
    s = sorted(x for x in xs if x is not None)
    if not s:
        return 0.0
    k = max(0, min(len(s) - 1, int(np.ceil(q * len(s))) - 1))
    return s[k]


def stage_table(rows: list[dict], stages: list[tuple[str, str]], group: str | None = None) -> list[str]:
    """Markdown rows: median and p95 (ms) per stage, from rows holding stage durations in seconds."""
    out = ["| Stage | n | median | p95 | max |", "|---|---:|---:|---:|---:|"]
    for key, label in stages:
        xs = [r[key] for r in rows if r.get(key) is not None]
        if not xs:
            out.append(f"| {label} | 0 | - | - | - |")
            continue
        out.append(f"| {label} | {len(xs)} | {pct(xs, 0.5) * 1000:.0f} ms | {pct(xs, 0.95) * 1000:.0f} ms | "
                   f"{max(xs) * 1000:.0f} ms |")
    return out


SIMPLE_TAGS = frozenset({"simple", "chain", "disfluent", "dictation"})


def voice_tasks(tasks: list, max_words: int = 14, tags: Iterable[str] = SIMPLE_TAGS) -> list:
    """Benchmark tasks that can be said in one breath and judged by their predicates alone: one utterance, no
    scripted answers, no denied confirmation, only plain tags (no vision/injection/safety setups)."""
    allowed = set(tags)
    out = []
    for t in tasks:
        if len(t.turns) != 1 or t.answers or t.confirm != "allow":
            continue
        if not t.tags or not set(t.tags) <= allowed:
            continue
        if len(t.turns[0].split()) > max_words:
            continue
        out.append(t)
    return out
