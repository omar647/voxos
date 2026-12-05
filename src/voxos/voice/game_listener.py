"""Streaming game-mode speech: fire moves while you are still talking.

Normal mode transcribes a whole utterance with Whisper after you stop (pause + ~0.6 s). That is fine for "open a
terminal and start claude", too slow for "left left jump". In game mode, VoxOS also runs Vosk (a small Kaldi model,
CPU, ~0.005 s per second of audio) restricted to the ~130 words the game parser knows, plus [unk] for anything else.
Restricting the vocabulary makes it accurate on those words, and Vosk streams partial results every frame, so:

  partial "left"            -> nothing yet: "left three times" or "left for two seconds" may follow
  partial "left left"       -> fire the first "left" (a new move started, so the first one is complete)
  ~150 ms with no new word  -> fire the last "left"
  "...for two seconds" after a "left" already fired -> fire a 2 s hold (the modifier arrived late)

What gets fired is text ("left", "jump 3 times", "right for 2 seconds") that goes through agent.handle like any
utterance, so the safety policy, the session log and "again" all behave as before.

A word-list-restricted recogniser snaps other speech onto the nearest allowed word: "click the start button" comes out
as "play the start". So a second, unrestricted Vosk recogniser runs on the same audio as a check. If it hears a word
the game doesn't use ("click", "safari", "volume"), the utterance isn't a game command. Its own mishearings of game
words ("john" for "jump", "cause" for "pause") are allowed. They were learned by scripts/learn_game_aliases.py from
macOS voices kept separate from the test voices.

If either check fails ([unk] from the restricted recogniser, or a non-game word from the check), the listener stops
firing for that utterance. If it fired
nothing, the utterance goes to Whisper and the normal pipeline. Once a move has fired, Whisper is skipped for that
utterance so it can't fire the same move twice. Mixing a move and a command in one breath ("left then open safari")
is therefore not supported in game mode.
"""

from __future__ import annotations

import json
import os
import shutil
import urllib.request
import zipfile
from dataclasses import replace
from pathlib import Path
from typing import Callable, Protocol

import numpy as np

from voxos.game import _AGAIN, GameMode, Move, parser_words, render, vocabulary  # noqa: F401  (re-exported)

VOSK_MODEL_NAME = "vosk-model-small-en-us-0.15"
VOSK_MODEL_URL = f"https://alphacephei.com/vosk/models/{VOSK_MODEL_NAME}.zip"
UNK = "[unk]"
ALIASES_PATH = Path(__file__).with_name("game_aliases.json")


def load_aliases(path: Path = ALIASES_PATH) -> set[str]:
    try:
        return set(json.loads(path.read_text())["aliases"])
    except (OSError, ValueError, KeyError):
        return set()


def game_words() -> set[str]:
    """Words the unrestricted check may hear in a game command: the parser's words plus learned aliases."""
    return set(parser_words()) | load_aliases()


def default_model_path() -> Path:
    return Path(os.environ.get("VOXOS_VOSK_MODEL") or Path.home() / ".voxos" / "models" / VOSK_MODEL_NAME)


def ensure_model(path: Path | None = None, download: bool = True, log: Callable[[str], None] = print) -> Path | None:
    """The Vosk model directory, downloading it (~40 MB) on first use. None if missing and download is off/fails."""
    path = Path(path or default_model_path())
    if (path / "am").exists():
        return path
    if not download:
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / (path.name + ".zip.part")
    try:
        log(f"Downloading the game-mode speech model ({VOSK_MODEL_NAME}, ~40 MB)...")
        with urllib.request.urlopen(VOSK_MODEL_URL, timeout=60) as r, open(tmp, "wb") as f:
            shutil.copyfileobj(r, f)
        with zipfile.ZipFile(tmp) as z:
            z.extractall(path.parent)
        return path if (path / "am").exists() else None
    except Exception as e:
        log(f"Could not download the Vosk model ({e}); game mode will use Whisper.")
        return None
    finally:
        tmp.unlink(missing_ok=True)


class Recognizer(Protocol):
    """A streaming recogniser: accept() 16 kHz int16 PCM; partial()/result()/final() return text."""
    def accept(self, pcm: bytes) -> bool: ...      # True = it detected the end of a segment; read result()
    def partial(self) -> str: ...
    def result(self) -> str: ...
    def final(self) -> str: ...                     # flush the current segment and reset


class VoskRecognizer:
    """Vosk KaldiRecognizer limited to a word list (any order, any count) plus [unk]."""

    _models: dict[str, object] = {}

    def __init__(self, words: list[str] | None, model_path: Path | None = None, sample_rate: int = 16000):
        """words=None: unrestricted (the full model vocabulary), used for the game-speech check."""
        import vosk
        vosk.SetLogLevel(-1)
        key = str(model_path or default_model_path())
        if key not in self._models:
            self._models[key] = vosk.Model(key)
        if words is None:
            self._rec = vosk.KaldiRecognizer(self._models[key], sample_rate)
        else:
            self._rec = vosk.KaldiRecognizer(self._models[key], sample_rate, json.dumps([*words, UNK]))

    def accept(self, pcm: bytes) -> bool:
        return bool(self._rec.AcceptWaveform(pcm))

    def partial(self) -> str:
        return json.loads(self._rec.PartialResult()).get("partial", "")

    def result(self) -> str:
        return json.loads(self._rec.Result()).get("text", "")

    def final(self) -> str:
        return json.loads(self._rec.FinalResult()).get("text", "")


class StreamingGameListener:
    """Feeds every mic frame to a grammar-limited streaming recogniser while game mode is on and returns move texts
    to dispatch as soon as each move is complete. See the module docstring."""

    def __init__(self, game: GameMode, recognizer_factory: Callable[[], Recognizer] | None = None,
                 settle_ms: float = 150.0, sample_rate: int = 16000,
                 check_factory: Callable[[], Recognizer] | None = None, allowed: set[str] | None = None):
        """check_factory: an unrestricted recogniser used to reject non-game speech (None = no check)."""
        self.game = game
        self._factory = recognizer_factory or (lambda: VoskRecognizer(vocabulary()))
        self._check_factory = check_factory
        self._check: Recognizer | None = None
        self.allowed = allowed if allowed is not None else game_words()
        self.settle_ms = settle_ms
        self.sample_rate = sample_rate
        self._rec: Recognizer | None = None
        self._was_active = False
        self.carry_ms = 1000.0              # "left" ... "twice": a modifier alone within this long adds to the last move
        self._carry: Move | None = None
        self._carry_age = 0.0
        self._reset_utterance()

    @property
    def active(self) -> bool:
        return bool(self.game.active)

    def warmup(self) -> None:
        self._rec = self._rec or self._factory()
        if self._check_factory is not None:
            self._check = self._check or self._check_factory()

    # -- per utterance state -----------------------------------------------------------------------------------
    def _reset_utterance(self) -> None:
        self._done: list[str] = []          # words from segments Vosk already finalised in this utterance
        self._partial: list[str] = []
        self._heard_done: list[str] = []    # the unrestricted check's words, same layout
        self._heard_partial: list[str] = []
        self._fired: list[Move] = []
        self._carried = False               # this utterance continues the previous one's last move
        self._poisoned = False              # heard [unk]: not (only) a game command
        self._quiet_ms = 0.0                # audio since the last speech / new word
        self._flushed = False               # recogniser already flushed in this pause
        self.dispatched: list[str] = []

    @property
    def words(self) -> list[str]:
        return self._done + self._partial

    @property
    def heard(self) -> list[str]:
        """What the unrestricted check heard in this utterance."""
        return self._heard_done + self._heard_partial

    def _feed_check(self, pcm: bytes) -> None:
        if self._check_factory is None:
            return
        if self._check is None:
            self._check = self._check_factory()
        if self._check.accept(pcm):
            self._heard_done += self._check.result().split()
            self._heard_partial = []
        else:
            self._heard_partial = self._check.partial().split()

    def _flush_check(self) -> None:
        if self._check is not None:
            self._heard_done += self._check.final().split()
            self._heard_partial = []

    # -- audio -------------------------------------------------------------------------------------------------
    def feed(self, frame: np.ndarray, speaking: bool | None = None) -> list[str]:
        """Texts to dispatch now (usually none).

        speaking: whether the speaker is mid-utterance (the session passes its VAD's in_speech, which already
        bridges the short gaps inside words). The last move is complete once that has been False for settle_ms. At that point the recogniser is flushed, so a word
        it was still decoding counts. Without speaking information, "no new word for settle_ms" is used instead.
        That is less reliable, because Vosk updates its partial results only every ~0.25 s.
        """
        if not self.active:
            if self._was_active:
                self._drop()
            self._was_active = False
            return []
        if not self._was_active:            # game mode just turned on: start clean
            self._drop()
            self._was_active = True
        if self._rec is None:
            self._rec = self._factory()
        x = np.asarray(frame, dtype=np.float32).reshape(-1)
        pcm = (np.clip(x, -1.0, 1.0) * 32767).astype("<i2").tobytes()
        if self._carry is not None and not self.words:
            self._carry_age += 1000.0 * x.size / self.sample_rate
            if self._carry_age > self.carry_ms:
                self._carry = None
        self._feed_check(pcm)
        before = self.words
        if self._rec.accept(pcm):
            self._done += self._rec.result().split()
            self._partial = []
        else:
            self._partial = self._rec.partial().split()
        if speaking or self.words != before:
            self._quiet_ms, self._flushed = 0.0, False
        else:
            self._quiet_ms += 1000.0 * x.size / self.sample_rate
        settled = self._quiet_ms >= self.settle_ms
        if settled and speaking is not None and not self._flushed and self._partial:
            self._done += self._rec.final().split()     # pause in speech: finish decoding what was said
            self._partial = []
            self._flush_check()
            self._flushed = True
        return self._advance(settled=settled)

    def end_utterance(self) -> tuple[list[str], bool]:
        """The VAD closed the utterance: (texts to dispatch, handled). handled=False means use Whisper instead."""
        if self._rec is not None and self.active:
            self._done += self._rec.final().split()
            self._partial = []
            self._flush_check()
        texts = self._advance(settled=True)
        words = [w for w in self.words if w != UNK]
        handled = bool(self._fired)
        if not handled and words and not self._poisoned and _AGAIN.match(" ".join(words)):
            texts.append(" ".join(words))   # "again" / "repeat": game.handle repeats the last move
            handled = True
        carry = replace(self._fired[-1]) if self._fired and not self._poisoned else None
        self._reset_utterance()
        self._carry, self._carry_age = carry, 0.0
        return texts, handled

    def _drop(self) -> None:
        self._carry = None
        if self._rec is not None:
            self._rec.final()
        if self._check is not None:
            self._check.final()
        self._reset_utterance()

    # -- moves -------------------------------------------------------------------------------------------------
    def _advance(self, settled: bool) -> list[str]:
        if self._poisoned:
            return []
        words = self.words
        if UNK in words or any(w not in self.allowed for w in self.heard):
            self._poisoned = True
            return []
        moves = self.game.parse(" ".join(words)) if words else None
        if not moves and words and self._carry is not None and (not self._fired or self._carried):
            # only modifiers ("twice", "for two seconds") after a pause: they belong to the previous move
            joined = self.game.parse(f"{self._carry.action} {' '.join(words)}")
            if joined and len(joined) == 1:
                if not self._carried:
                    self._fired, self._carried = [replace(self._carry)], True
                moves = joined
        if not moves:
            return []
        out: list[str] = []
        for j, mv in enumerate(moves):
            # the last move stays open until speech settles: "left for two" may still become "... seconds"
            if j == len(moves) - 1 and not settled:
                break
            if j < len(self._fired):        # already fired: only a late modifier can add to it
                f = self._fired[j]
                if mv.hold and mv.hold != f.hold:
                    out.append(render(Move(mv.action, 1, mv.hold)))
                elif mv.count > f.count and mv.hold == f.hold:
                    out.append(render(Move(mv.action, mv.count - f.count, mv.hold)))
                self._fired[j] = replace(mv)
            else:
                out.append(render(mv))
                self._fired.append(replace(mv))
        self.dispatched += out
        return out
