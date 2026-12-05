"""Microphone input: sounddevice stream -> float32 frames -> VAD utterances. Thin and injectable for tests."""

from __future__ import annotations

import queue
import threading
from typing import Callable, Iterable, Iterator

import numpy as np

from voxos.voice.vad import EnergyVAD, Utterance


class MicStream:
    """Context manager around sounddevice.InputStream yielding mono float32 blocks.

    stream_factory lets tests (or other audio stacks) replace sounddevice: it is called like
    sounddevice.InputStream(samplerate=, channels=, dtype=, blocksize=, device=, callback=).
    """

    def __init__(self, sample_rate: int = 16000, block_ms: int = 20, device=None,
                 stream_factory: Callable | None = None, max_queue: int = 500):
        self.sample_rate = sample_rate
        self.blocksize = int(sample_rate * block_ms / 1000)
        self.device = device
        self._factory = stream_factory
        self._q: queue.Queue[np.ndarray] = queue.Queue(maxsize=max_queue)
        self._stream = None
        self.overflows = 0

    def _callback(self, indata, frames, time_info, status) -> None:
        if status:
            self.overflows += 1
        block = np.asarray(indata, dtype=np.float32)
        if block.ndim > 1:
            block = block.mean(axis=1)
        try:
            self._q.put_nowait(block.copy())
        except queue.Full:
            self.overflows += 1

    def __enter__(self) -> "MicStream":
        factory = self._factory
        if factory is None:
            import sounddevice as sd
            factory = sd.InputStream
        self._stream = factory(samplerate=self.sample_rate, channels=1, dtype="float32",
                               blocksize=self.blocksize, device=self.device, callback=self._callback)
        self._stream.start()
        return self

    def __exit__(self, *exc) -> None:
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            finally:
                self._stream = None

    def frames(self, stop: threading.Event | None = None, timeout: float = 0.1) -> Iterator[np.ndarray]:
        while stop is None or not stop.is_set():
            try:
                yield self._q.get(timeout=timeout)
            except queue.Empty:
                continue


def utterances(frames: Iterable[np.ndarray], vad: EnergyVAD | None = None) -> Iterator[Utterance]:
    """Turn a frame stream into utterances (flushes the open one at end of stream)."""
    vad = vad or EnergyVAD()
    for f in frames:
        yield from vad.feed(f)
    last = vad.flush()
    if last is not None:
        yield last


def chunked(audio: np.ndarray, block: int = 320) -> Iterator[np.ndarray]:
    """Split an array into blocks (simulate a mic in tests)."""
    for i in range(0, len(audio), block):
        yield audio[i: i + block]
