"""Text to speech with interruptible playback: macOS `say` (killed on barge-in) and FakeTTS for tests."""

from __future__ import annotations

import subprocess
import threading
import time
from typing import Callable, Protocol


class TTS(Protocol):
    def speak(self, text: str, block: bool = False) -> None: ...
    def stop(self) -> None: ...
    @property
    def speaking(self) -> bool: ...


class SayTTS:
    def __init__(self, voice: str | None = None, rate: int | None = None, popen: Callable = subprocess.Popen):
        self.voice = voice
        self.rate = rate
        self._popen = popen
        self._proc = None
        self._lock = threading.Lock()

    def command(self, text: str) -> list[str]:
        cmd = ["say"]
        if self.voice:
            cmd += ["-v", self.voice]
        if self.rate:
            cmd += ["-r", str(self.rate)]
        return cmd + ["--", text]

    def speak(self, text: str, block: bool = False) -> None:
        if not text:
            return
        self.stop()
        with self._lock:
            self._proc = self._popen(self.command(text), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            proc = self._proc
        if block:
            proc.wait()

    def stop(self) -> None:
        with self._lock:
            p, self._proc = self._proc, None
        if p is not None and p.poll() is None:
            p.kill()
            try:
                p.wait(timeout=1)
            except Exception:
                pass

    @property
    def speaking(self) -> bool:
        p = self._proc
        return p is not None and p.poll() is None


class FakeTTS:
    """Records what was said; speech "lasts" `seconds_per_utterance` unless stopped."""

    def __init__(self, seconds_per_utterance: float = 0.0):
        self.spoken: list[str] = []
        self.stops = 0
        self.dur = seconds_per_utterance
        self._until = 0.0

    def speak(self, text: str, block: bool = False) -> None:
        if not text:
            return
        self.spoken.append(text)
        self._until = time.monotonic() + self.dur
        if block and self.dur:
            time.sleep(self.dur)

    def stop(self) -> None:
        self.stops += 1
        self._until = 0.0

    @property
    def speaking(self) -> bool:
        return time.monotonic() < self._until
