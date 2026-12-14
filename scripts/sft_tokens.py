"""Token counts for the SFT data with the Qwen2.5 tokenizer, read from a local Ollama GGUF (no download, no model run).

Qwen2.5 0.5B-72B share one byte-level BPE vocabulary, so the tokenizer inside the qwen2.5:7b GGUF Ollama already has
counts tokens exactly as qwen2.5-1.5B / 3B Instruct would. Only the GGUF header (vocabulary and merges, a few MB) is
read. With no GGUF found, counts fall back to an estimate (characters / 3.3, close for this English + JSON text).

    counter = QwenTokens.load()          # None when no GGUF is found
    counter.chat_tokens(messages)        # with the ChatML wrapper Qwen's chat template adds
"""

from __future__ import annotations

import json
import struct
from functools import lru_cache
from pathlib import Path

import regex

MANIFESTS = Path.home() / ".ollama" / "models" / "manifests" / "registry.ollama.ai" / "library" / "qwen2.5"
BLOBS = Path.home() / ".ollama" / "models" / "blobs"
# Qwen2's pre-tokenizer split
_PRE = regex.compile(r"""(?i:'s|'t|'re|'ve|'m|'ll|'d)|[^\r\n\p{L}\p{N}]?\p{L}+|\p{N}| ?[^\s\p{L}\p{N}]+[\r\n]*|"""
                     r"""\s*[\r\n]+|\s+(?!\S)|\s+""")


def find_gguf() -> Path | None:
    if not MANIFESTS.is_dir():
        return None
    for tag in sorted(MANIFESTS.iterdir()):
        try:
            layers = json.loads(tag.read_text())["layers"]
        except Exception:
            continue
        for layer in layers:
            if layer.get("mediaType", "").endswith(".model"):
                p = BLOBS / layer["digest"].replace(":", "-")
                if p.exists():
                    return p
    return None


def read_vocab(path: Path) -> tuple[list[str], list[str]]:
    """tokenizer.ggml.tokens and tokenizer.ggml.merges from a GGUF header."""
    want = {"tokenizer.ggml.tokens", "tokenizer.ggml.merges"}
    got: dict[str, list] = {}
    with open(path, "rb") as f:
        if f.read(4) != b"GGUF":
            raise ValueError(f"{path}: not a GGUF file")
        _version, _n_tensors, n_kv = struct.unpack("<IQQ", f.read(20))
        sizes = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}

        def rstr() -> str:
            (n,) = struct.unpack("<Q", f.read(8))
            return f.read(n).decode("utf-8", "replace")

        def rval(t: int, keep: bool):
            if t == 8:
                return rstr()
            if t == 9:
                (et, n) = struct.unpack("<IQ", f.read(12))
                if et == 8:
                    out = [rstr() for _ in range(n)]
                    return out if keep else None
                if et in sizes:
                    f.seek(sizes[et] * n, 1)
                    return None
                return [rval(et, keep) for _ in range(n)]
            f.seek(sizes[t], 1)
            return None

        for _ in range(n_kv):
            key = rstr()
            (t,) = struct.unpack("<I", f.read(4))
            v = rval(t, key in want)
            if key in want:
                got[key] = v
                if len(got) == len(want):
                    break
    return got["tokenizer.ggml.tokens"], got["tokenizer.ggml.merges"]


def _bytes_to_unicode() -> dict[int, str]:
    bs = list(range(ord("!"), ord("~") + 1)) + list(range(ord("¡"), ord("¬") + 1)) + list(range(ord("®"), ord("ÿ") + 1))
    cs = bs[:]
    n = 0
    for b in range(256):
        if b not in bs:
            bs.append(b)
            cs.append(256 + n)
            n += 1
    return dict(zip(bs, map(chr, cs)))


class QwenTokens:
    def __init__(self, merges: list[str]):
        self.ranks = {tuple(m.split(" ", 1)): i for i, m in enumerate(merges)}
        self.byte_map = _bytes_to_unicode()
        self.count_word = lru_cache(maxsize=200_000)(self._count_word)
        self.count = lru_cache(maxsize=50_000)(self._count)

    @classmethod
    def load(cls, path: Path | None = None) -> "QwenTokens | None":
        p = path or find_gguf()
        if p is None:
            return None
        try:
            _tokens, merges = read_vocab(p)
        except Exception:
            return None
        return cls(merges)

    def _count_word(self, word: str) -> int:
        parts = [self.byte_map[b] for b in word.encode("utf-8")]
        while len(parts) > 1:
            best, at = None, -1
            for i in range(len(parts) - 1):
                r = self.ranks.get((parts[i], parts[i + 1]))
                if r is not None and (best is None or r < best):
                    best, at = r, i
            if best is None:
                break
            parts[at:at + 2] = [parts[at] + parts[at + 1]]
        return len(parts)

    def _count(self, text: str) -> int:
        return sum(self.count_word(w) for w in _PRE.findall(text))

    def chat_tokens(self, messages: list[dict]) -> int:
        """Tokens of the conversation in Qwen's ChatML: <|im_start|>role\\ncontent<|im_end|>\\n per message."""
        return sum(3 + self.count(m["role"] + "\n" + m["content"]) for m in messages)


def estimate_tokens(messages: list[dict]) -> int:
    return sum(4 + round(len(m["content"]) / 3.3) for m in messages)
