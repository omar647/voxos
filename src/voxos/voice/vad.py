"""Energy + zero-crossing voice activity detection in numpy.

A frame is speech when its energy is clearly above the tracked noise floor (and an absolute floor) and its
zero-crossing rate is below that of broadband noise. Onset needs `min_speech_ms` of consecutive speech; the
utterance ends after `hangover_ms` without speech. Emitted audio includes `preroll_ms` before the onset so the first
phoneme is not clipped, plus the hangover tail.

Streaming: feed() arbitrary-length float32 mono chunks, get completed Utterances back. Offline: segments(audio).
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

import numpy as np


@dataclass
class Utterance:
    audio: np.ndarray        # float32 mono, includes pre-roll and hangover tail
    start_s: float           # speech onset (stream time, seconds)
    end_s: float             # end of the last speech frame
    sample_rate: int = 16000

    @property
    def duration_s(self) -> float:
        return self.end_s - self.start_s


def frame_features(frame: np.ndarray) -> tuple[float, float]:
    """(energy in dBFS, zero-crossing rate in crossings per sample)."""
    x = np.asarray(frame, dtype=np.float32)
    if x.size == 0:
        return -100.0, 0.0
    rms = float(np.sqrt(np.mean(x * x)))
    db = 20.0 * np.log10(max(rms, 1e-5))
    s = np.signbit(x)
    zcr = float(np.count_nonzero(s[1:] != s[:-1])) / max(1, x.size - 1)
    return db, zcr


class EnergyVAD:
    def __init__(self, sample_rate: int = 16000, frame_ms: int = 20, margin_db: float = 12.0,
                 min_energy_db: float = -45.0, zcr_max: float = 0.30, min_speech_ms: int = 100,
                 hangover_ms: int = 350, preroll_ms: int = 200, max_utterance_s: float = 20.0,
                 floor_rise: float = 0.02):
        self.sr = sample_rate
        self.frame_len = int(sample_rate * frame_ms / 1000)
        self.frame_s = self.frame_len / sample_rate
        self.margin_db = margin_db
        self.min_energy_db = min_energy_db
        self.zcr_max = zcr_max
        self.min_speech_frames = max(1, round(min_speech_ms / frame_ms))
        self.hangover_frames = max(1, round(hangover_ms / frame_ms))
        self.preroll_frames = max(0, round(preroll_ms / frame_ms))
        self.max_frames = int(max_utterance_s / self.frame_s)
        self.floor_rise = floor_rise
        self.reset()

    def reset(self) -> None:
        self._buf = np.zeros(0, dtype=np.float32)
        self._t = 0                                  # frames consumed
        self.noise_floor_db = -100.0
        self._pre: deque[np.ndarray] = deque(maxlen=self.preroll_frames + self.min_speech_frames)
        self._cand = 0                               # consecutive speech frames while idle
        self._in_speech = False
        self._frames: list[np.ndarray] = []
        self._start_frame = 0
        self._last_speech_frame = 0
        self._silence = 0

    def abort(self) -> None:
        """Drop any utterance in progress (and the pre-roll) but keep the learned noise floor."""
        self._pre.clear()
        self._cand = 0
        self._in_speech = False
        self._frames = []
        self._silence = 0

    @property
    def in_speech(self) -> bool:
        """True while an utterance is open (used for barge-in)."""
        return self._in_speech

    def is_speech(self, frame: np.ndarray) -> bool:
        db, zcr = frame_features(frame)
        thresh = max(self.noise_floor_db + self.margin_db, self.min_energy_db)
        return db >= thresh and zcr <= self.zcr_max

    def _track_floor(self, frame: np.ndarray, speech: bool) -> None:
        db, _ = frame_features(frame)
        if db < self.noise_floor_db:
            self.noise_floor_db = db
        elif not speech:
            self.noise_floor_db += self.floor_rise * (db - self.noise_floor_db)

    def feed(self, chunk: np.ndarray) -> list[Utterance]:
        x = np.asarray(chunk, dtype=np.float32).reshape(-1)
        self._buf = np.concatenate([self._buf, x]) if self._buf.size else x.copy()
        out: list[Utterance] = []
        n = self.frame_len
        while self._buf.size >= n:
            frame, self._buf = self._buf[:n], self._buf[n:]
            u = self._step(frame)
            if u is not None:
                out.append(u)
        return out

    def _step(self, frame: np.ndarray) -> Utterance | None:
        speech = self.is_speech(frame)
        self._track_floor(frame, speech)
        idx = self._t
        self._t += 1
        if not self._in_speech:
            self._pre.append(frame)
            self._cand = self._cand + 1 if speech else 0
            if self._cand >= self.min_speech_frames:
                self._in_speech = True
                self._start_frame = idx - self._cand + 1
                self._last_speech_frame = idx
                self._frames = list(self._pre)       # pre-roll + the onset frames
                self._pre.clear()
                self._silence = 0
                self._cand = 0
            return None
        self._frames.append(frame)
        if speech:
            self._last_speech_frame = idx
            self._silence = 0
        else:
            self._silence += 1
        if self._silence >= self.hangover_frames or (idx - self._start_frame) >= self.max_frames:
            return self._close()
        return None

    def _close(self) -> Utterance:
        audio = np.concatenate(self._frames) if self._frames else np.zeros(0, np.float32)
        u = Utterance(audio, self._start_frame * self.frame_s, (self._last_speech_frame + 1) * self.frame_s, self.sr)
        self._in_speech = False
        self._frames = []
        self._silence = 0
        return u

    def flush(self) -> Utterance | None:
        """Close an open utterance (end of stream, or push-to-talk released)."""
        if self._in_speech:
            return self._close()
        return None

    def segments(self, audio: np.ndarray) -> list[tuple[float, float]]:
        self.reset()
        us = self.feed(audio)
        last = self.flush()
        if last is not None:
            us.append(last)
        return [(u.start_s, u.end_s) for u in us]
