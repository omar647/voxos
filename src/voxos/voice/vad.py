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


def main_speaker(audio: np.ndarray, sample_rate: int = 16000, drop_db: float = 8.0, window_ms: int = 200,
                 pad_start_s: float = 0.2, pad_end_s: float = 0.35, other_db: float = 25.0) -> np.ndarray:
    """The part of an utterance where the main speaker (the loudest voice, closest to the mic) is talking.

    Other people talking further away are quieter than the speaker but loud enough to open the VAD early or hold it
    open, and the recogniser then transcribed them into the command ("Open the terminal in the last few years").
    The level is smoothed over window_ms; the kept region runs from the first to the last window within drop_db of
    the loudest one, padded (more at the end, where speakers trail off). A side is only cut when what is cut holds
    other sound (within other_db of the speaker): leading/trailing silence is left alone, so a quiet room gives the
    recogniser exactly the audio it got before. Only the ends are cut, never the middle.
    Harness (docs/VOICE_E2E.md): chatter 31/67 -> 48/67 tasks, clean and quiet unchanged."""
    x = np.asarray(audio, dtype=np.float32).reshape(-1)
    n = max(1, sample_rate // 50)                            # 20 ms frames
    win = max(1, round(window_ms / 20))
    k = x.size // n
    if k < 2 * win:
        return x
    p = np.mean(x[: k * n].reshape(k, n) ** 2, axis=1)
    e = 10 * np.log10(np.convolve(p, np.ones(win) / win, mode="same") + 1e-12)
    top = float(e.max())
    if top < -80:
        return x
    loud = np.nonzero(e >= top - drop_db)[0]
    a = max(0, loud[0] * n - int(pad_start_s * sample_rate))
    b = min(x.size, (loud[-1] + 1) * n + int(pad_end_s * sample_rate))
    ia, ib = a // n, -(-b // n)
    if ia == 0 or e[:ia].max() < top - other_db:
        a = 0
    if ib >= k or e[ib:].max() < top - other_db:
        b = x.size
    return x[a:b]


class EnergyVAD:
    def __init__(self, sample_rate: int = 16000, frame_ms: int = 20, margin_db: float = 12.0,
                 min_energy_db: float = -45.0, zcr_max: float = 0.30, min_speech_ms: int = 100,
                 hangover_ms: int = 350, preroll_ms: int = 200, max_utterance_s: float = 20.0,
                 floor_rise: float = 0.02, end_drop_db: float | None = 8.0, end_quiet_ms: int = 600,
                 level_decay_db_s: float = 1.5, level_window_ms: int = 200):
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
        # End of speech relative to the speaker: once an utterance is open, end_quiet_ms of frames all more than
        # end_drop_db under the utterance's own (slowly decaying) peak level also end it. Other people talking
        # further from the mic are quieter than the speaker but loud enough to pass the absolute test, so without
        # this the utterance stayed open until the room went quiet (up to max_utterance_s) and the transcript came
        # seconds late (harness: 6-7 s with chatter continuing). Real silence still ends it after hangover_ms, so
        # a quiet room behaves as before. end_drop_db=None turns this off.
        # The level is the mean power over level_window_ms, not single frames: per frame, the room's voices peak
        # within 12 dB of the speaker often enough to keep the utterance open (harness, chatter going on 6 s after
        # the command: end of speech -> VAD closed median 3.7 s, p95 6.0 s with 12 dB per frame and the peak
        # decaying 3 dB/s; 0.6 s / 1.2 s with 8 dB over 200 ms decaying 1.5 dB/s; clean and quiet unchanged).
        self.end_drop_db = end_drop_db
        self.quiet_frames = max(1, round(end_quiet_ms / frame_ms))
        self.level_decay = level_decay_db_s * self.frame_s
        # the level for that test: the frame's own (0) or the mean power over the last level_window_ms
        self.level_frames = max(1, round(level_window_ms / frame_ms))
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
        self._quiet = 0
        self._level_db = -100.0
        self._pow: deque[float] = deque(maxlen=self.level_frames)
        self._hold_until = -1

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
        loud = speech
        db = frame_features(frame)[0]
        if self.end_drop_db is not None and self.level_frames > 1:
            self._pow.append(10 ** (db / 10))
        if self.end_drop_db is not None and speech:
            if self.level_frames > 1:
                db = 10 * np.log10(sum(self._pow) / len(self._pow))
            self._level_db = max(self._level_db - self.level_decay, db)
            loud = db >= self._level_db - self.end_drop_db
        elif not self._in_speech:
            self._level_db = -100.0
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
                self._quiet = 0
                self._cand = 0
            return None
        self._frames.append(frame)
        if speech:
            self._silence = 0
        else:
            self._silence += 1
        if loud:
            self._last_speech_frame = idx
            # a stray loud frame from the room only takes back a little; the speaker's own speech (dense loud
            # frames) brings the count back to zero within a few frames
            self._quiet = max(0, self._quiet - 3)
        else:
            self._quiet += 1
        if (idx - self._start_frame) >= self.max_frames:
            return self._close()
        if (self._silence >= self.hangover_frames or self._quiet >= self.quiet_frames) and idx >= self._hold_until:
            return self._close()
        return None

    @property
    def pause_ms(self) -> float:
        """How long the speaker has been quiet in the open utterance (0 when none is open)."""
        if not self._in_speech:
            return 0.0
        return (self._t - 1 - self._last_speech_frame) * self.frame_s * 1000

    @property
    def speech_frame(self) -> int:
        """Index of the speaker's last loud frame: changes when they talk again after a pause."""
        return self._last_speech_frame

    def pending(self) -> np.ndarray:
        """The audio of the open utterance so far."""
        return np.concatenate(self._frames) if self._frames else np.zeros(0, np.float32)

    def hold(self, pause_ms: float) -> None:
        """Keep the open utterance open until the current pause has lasted pause_ms (the session heard an
        unfinished sentence: "Open..."). Talking again ends the hold; max_utterance_s still applies."""
        if self._in_speech:
            self._hold_until = self._last_speech_frame + round(pause_ms / (self.frame_s * 1000))

    def close(self) -> Utterance | None:
        """End the open utterance now (the session decided it is complete)."""
        return self._close() if self._in_speech else None

    def _close(self) -> Utterance:
        audio = np.concatenate(self._frames) if self._frames else np.zeros(0, np.float32)
        u = Utterance(audio, self._start_frame * self.frame_s, (self._last_speech_frame + 1) * self.frame_s, self.sr)
        self._in_speech = False
        self._frames = []
        self._silence = 0
        self._hold_until = -1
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
