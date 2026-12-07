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
# Fillers alone are not a request. Parakeet says "Mm-hmm." / "'Kay." on a short burst of fan noise (harness: once
# utterances are trimmed to the main speaker, 6 of 46 noise-only clips).
FILLERS = {"uh", "um", "umm", "hmm", "hm", "mm", "mmm", "mhm", "mmhmm", "kay", "okay", "ah", "oh"}


def is_junk(text: str) -> bool:
    """True for a transcript with no words ('!', '...') or a stock Whisper hallucination ('Thank you.')."""
    t = re.sub(r"[^\w\s']", "", text).strip().lower()
    if not re.search(r"[a-z0-9]", t) or t in HALLUCINATIONS:
        return True
    return all(w.strip("'") in FILLERS for w in t.split())


def speech_vocabulary(base: Iterable[str], contacts: Iterable[str] = (), apps: Iterable[str] = (),
                      max_extra: int = 40) -> list[str]:
    """The words to prime the speech model with: the base list plus people's first names and the installed apps'
    names that a recognizer is likely to miss (not plain dictionary words). A Whisper prompt holds about 224 tokens,
    so the extras are capped; names are matched afterwards anyway (agent/messaging.py)."""
    out = list(dict.fromkeys(base))
    seen = {w.lower() for w in out}
    extra: list[str] = []
    for n in [*(c.split()[0] for c in contacts if c and c.split()), *apps]:
        n = n.strip()
        if n and n.lower() not in seen and not n.lower().startswith(("the ", "system ")):
            seen.add(n.lower())
            extra.append(n)
    return out + extra[:max_extra]


def split_joined(text: str, vocabulary: Iterable[str]) -> str:
    """'OpenSafari.' -> 'Open Safari.': Whisper sometimes glues a word onto a vocabulary hint it was primed with."""
    names = sorted({v for v in vocabulary if v and v[0].isupper() and " " not in v}, key=len, reverse=True)
    if not names:
        return text
    pat = re.compile(r"\b([A-Z][a-z]+)(" + "|".join(map(re.escape, names)) + r")\b")
    return pat.sub(r"\1 \2", text)


_SPELLED = re.compile(r"\b(?:[A-Za-z][-.]){2,}[A-Za-z]\b\.?")


_SPACED = re.compile(r"\b(?:[A-Z] ){2,}[A-Z]\b")


def join_spelled(text: str) -> str:
    """'text N-I-K-E-L' or 'text N I K E L' -> 'text Nikel': a name spelled letter by letter becomes one word."""
    text = _SPELLED.sub(lambda m: re.sub(r"[-.]", "", m.group(0)).capitalize(), text)
    return _SPACED.sub(lambda m: m.group(0).replace(" ", "").capitalize(), text)


def postprocess(text: str, vocabulary: Iterable[str]) -> str:
    return split_joined(join_spelled(text), vocabulary)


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
        text = postprocess((out.get("text") or "").strip(), self.vocabulary)
        segs = out.get("segments") or []
        if segs:
            lp = float(np.mean([s.get("avg_logprob", 0.0) for s in segs]))
            nsp = float(np.mean([s.get("no_speech_prob", 0.0) for s in segs]))
            conf = max(0.0, min(1.0, math.exp(lp) * (1.0 - nsp)))
        else:
            conf = 0.0 if not text else 0.5
        return Transcript(text=text, confidence=conf, started_at=t0, duration_s=x.size / 16000)


def auto_gain(audio: np.ndarray, target_dbfs: float = -20.0, max_gain_db: float = 26.0) -> np.ndarray:
    """Raise a quiet recording toward a normal level before recognition. Only boosts, capped at +26 dB, measured
    on the loud part (the speech), not the silence around it. Quiet laptop mics otherwise lose words."""
    x = np.asarray(audio, dtype=np.float32).reshape(-1)
    if x.size < 320:
        return x
    frames = x[: x.size // 320 * 320].reshape(-1, 320)
    rms = np.sqrt(np.mean(frames ** 2, axis=1) + 1e-12)
    speech = np.sort(rms)[int(len(rms) * 0.7):]              # loudest 30% of 20 ms frames
    level_db = 20 * np.log10(float(np.mean(speech)) + 1e-12)
    gain_db = min(max_gain_db, target_dbfs - level_db)
    if gain_db <= 0.5 or level_db < -70:                      # loud enough already, or nothing but silence
        return x
    return np.clip(x * (10 ** (gain_db / 20)), -1.0, 1.0).astype(np.float32)


class ParakeetSTT:
    """NVIDIA Parakeet TDT 0.6B (parakeet-mlx, on-device). More accurate than Whisper small on command audio,
    about 0.1 s per utterance, and it returns nothing for silence or noise instead of inventing "Thank you."."""

    def __init__(self, model: str = "mlx-community/parakeet-tdt-0.6b-v2", vocabulary: Iterable[str] = (),
                 gain: bool = True):
        self.model = model
        self.vocabulary = list(vocabulary)
        self.gain = gain
        self._m = None

    def _load(self):
        if self._m is None:
            import mlx.core as mx
            from parakeet_mlx import from_pretrained   # lazy: optional dependency
            m = from_pretrained(self.model)
            # Materialise the weights now. Loaded weights are lazy and tied to the loading thread's stream, so a
            # model loaded (or warmed up) on one thread failed on another with "There is no Stream(cpu, 1) in
            # current thread" (VoiceSession transcribes on whichever thread feeds it audio).
            mx.eval(m.parameters())
            self._m = m
        return self._m

    def warmup(self) -> None:
        self.transcribe(np.zeros(16000, dtype=np.float32))

    def transcribe(self, audio: np.ndarray, sample_rate: int = 16000) -> Transcript:
        import mlx.core as mx
        from parakeet_mlx.audio import get_logmel
        x = np.asarray(audio, dtype=np.float32).reshape(-1)
        if sample_rate != 16000 and x.size:
            n = int(round(x.size * 16000 / sample_rate))
            x = np.interp(np.linspace(0, x.size - 1, n), np.arange(x.size), x).astype(np.float32)
        if self.gain:
            x = auto_gain(x)
        t0 = time.time()
        m = self._load()
        if x.size < 1600:
            return Transcript(text="", confidence=0.0, started_at=t0, duration_s=x.size / 16000)
        res = m.generate(get_logmel(mx.array(x), m.preprocessor_config))[0]
        text = postprocess(res.text.strip(), self.vocabulary)
        toks = [t for sent in res.sentences for t in sent.tokens]
        conf = float(np.mean([t.confidence for t in toks])) if toks else 0.0
        return Transcript(text=text, confidence=conf, started_at=t0, duration_s=x.size / 16000)


class HybridSTT:
    """Parakeet first; Whisper large-v3-turbo re-transcribes only what Parakeet was unsure of.

    Bake-off (docs/STT_BAKEOFF.md, commands over two other voices talking): Parakeet alone 22.3% word error,
    Whisper turbo alone 14.2% (and it invented a sentence on 10/10 noise-only clips), this hybrid 12.3% with the
    second pass on 2 of 20 clips. Typical latency stays at Parakeet's ~80 ms. An empty Parakeet result (noise,
    silence) never goes to Whisper, so Whisper's habit of inventing text on noise doesn't come back."""

    def __init__(self, first=None, second=None, threshold: float = 0.85, vocabulary: Iterable[str] = DEFAULT_VOCAB):
        self.vocabulary = list(vocabulary)
        self.first = first or ParakeetSTT(vocabulary=self.vocabulary)
        self.second = second or MlxWhisperSTT("mlx-community/whisper-large-v3-turbo", vocabulary=self.vocabulary)
        self.threshold = threshold
        self.second_passes = 0

    def warmup(self) -> None:
        for m in (self.first, self.second):
            getattr(m, "warmup", lambda: None)()

    def transcribe(self, audio: np.ndarray, sample_rate: int = 16000) -> Transcript:
        tr = self.first.transcribe(audio, sample_rate)
        if not tr.text.strip() or tr.confidence >= self.threshold:
            return tr
        self.second_passes += 1
        return self.second.transcribe(audio, sample_rate)


def keep_resident(margin: float = 1.1) -> int:
    """Ask macOS to keep the loaded MLX models' memory resident (wired) so it isn't paged out or compressed while
    the mic waits; returns the wired limit in bytes (0 if unsupported). Call after the models are warmed up."""
    try:
        import mlx.core as mx
        n = int(mx.get_active_memory() * margin)
        mx.set_wired_limit(n)
        return n
    except Exception:
        return 0


def make_stt(model: str, vocabulary: Iterable[str] = DEFAULT_VOCAB):
    """A speech recogniser from a model id: 'hybrid' (default), Parakeet ids, or any Whisper id."""
    if model == "hybrid":
        return HybridSTT(vocabulary=vocabulary)
    if "parakeet" in model.lower():
        return ParakeetSTT(model=model, vocabulary=vocabulary)
    return MlxWhisperSTT(model=model, vocabulary=vocabulary)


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
