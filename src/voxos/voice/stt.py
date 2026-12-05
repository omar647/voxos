"""Speech to text. STT protocol, MlxWhisperSTT (local Whisper on Apple silicon), FakeSTT for tests."""

from __future__ import annotations

import math
import re
import time
from typing import Callable, Iterable, Protocol

import numpy as np

from voxos.core.types import Transcript

DEFAULT_VOCAB = ("Vox", "VoxOS", "Terminal", "Safari", "Chrome", "Notes", "Finder", "Spotify", "Slack", "VS Code", "Claude",
                 "Claude Code", "opengrid", "H100", "Messages", "Mail", "System Settings")


# Whisper's stock output on noise, breath or a click when there are no words
HALLUCINATIONS = {"you", "thank you", "thanks for watching", "thank you for watching", "bye", "uh", "um", "hmm", "so",
                  "okay", "the end", "subtitles by the amara.org community"}


def is_junk(text: str) -> bool:
    """True for a transcript with no words ('!', '...') or a stock Whisper hallucination ('Thank you.')."""
    t = re.sub(r"[^\w\s']", "", text).strip().lower()
    return not re.search(r"[a-z0-9]", t) or t in HALLUCINATIONS


def split_joined(text: str, vocabulary: Iterable[str]) -> str:
    """'OpenSafari.' -> 'Open Safari.': Whisper sometimes glues a word onto a vocabulary hint it was primed with."""
    names = sorted({v for v in vocabulary if v and v[0].isupper() and " " not in v}, key=len, reverse=True)
    if not names:
        return text
    pat = re.compile(r"\b([A-Z][a-z]+)(" + "|".join(map(re.escape, names)) + r")\b")
    return pat.sub(r"\1 \2", text)


class STT(Protocol):
    def transcribe(self, audio: np.ndarray, sample_rate: int = 16000) -> Transcript: ...


class MlxWhisperSTT:
    """mlx-whisper with an initial prompt that biases decoding toward app and project names.

    The model downloads from Hugging Face on first use (~480 MB for small.en); call warmup() at startup.
    """

    def __init__(self, model: str = "mlx-community/whisper-small.en-mlx", vocabulary: Iterable[str] = DEFAULT_VOCAB,
                 language: str = "en", transcribe_fn: Callable | None = None):
        self.model = model
        self.vocabulary = list(vocabulary)
        self.language = language
        self._fn = transcribe_fn

    @property
    def initial_prompt(self) -> str:
        return "Voice commands for a Mac: " + ", ".join(self.vocabulary) + "."

    def _transcribe_fn(self) -> Callable:
        if self._fn is None:
            import mlx_whisper   # lazy: heavy import, optional dependency
            self._fn = mlx_whisper.transcribe
        return self._fn

    def warmup(self) -> None:
        self.transcribe(np.zeros(16000, dtype=np.float32))

    def transcribe(self, audio: np.ndarray, sample_rate: int = 16000) -> Transcript:
        x = np.asarray(audio, dtype=np.float32).reshape(-1)
        if sample_rate != 16000 and x.size:
            n = int(round(x.size * 16000 / sample_rate))
            x = np.interp(np.linspace(0, x.size - 1, n), np.arange(x.size), x).astype(np.float32)
        t0 = time.time()
        out = self._transcribe_fn()(x, path_or_hf_repo=self.model, language=self.language,
                                    initial_prompt=self.initial_prompt, temperature=0.0,
                                    condition_on_previous_text=False, verbose=None)
        text = split_joined((out.get("text") or "").strip(), self.vocabulary)
        segs = out.get("segments") or []
        if segs:
            lp = float(np.mean([s.get("avg_logprob", 0.0) for s in segs]))
            nsp = float(np.mean([s.get("no_speech_prob", 0.0) for s in segs]))
            conf = max(0.0, min(1.0, math.exp(lp) * (1.0 - nsp)))
        else:
            conf = 0.0 if not text else 0.5
        return Transcript(text=text, confidence=conf, started_at=t0, duration_s=x.size / 16000)


class FakeSTT:
    """Returns queued texts in order (or text_for(audio) if given a callable). Records the calls."""

    def __init__(self, texts: Iterable[str] | Callable[[np.ndarray], str] = ()):
        self._fn = texts if callable(texts) else None
        self._texts = [] if callable(texts) else list(texts)
        self.calls: list[int] = []

    def transcribe(self, audio: np.ndarray, sample_rate: int = 16000) -> Transcript:
        self.calls.append(int(np.asarray(audio).size))
        text = self._fn(audio) if self._fn else (self._texts.pop(0) if self._texts else "")
        return Transcript(text=text, confidence=1.0, duration_s=np.asarray(audio).size / sample_rate)
