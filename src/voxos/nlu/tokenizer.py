"""Lowercase word tokenizer with char offsets, plus hashed character n-gram features.

Words come from a vocabulary built on the training data. Every token also carries up to `max_ngrams` hashed char
n-gram ids (n = 2, 3, 4 over "<token>", the whole token, and a digit/letter "shape" feature), so app names, URLs and
commands that never appeared in training still get a sensible embedding.

The hash is crc32 (stable across processes, unlike Python's salted hash()).
"""

from __future__ import annotations

import json
import re
import zlib
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Iterable

import numpy as np

# A token is a run of word-ish characters (keeps urls, paths, "cmd+t", "it's", "50%", "sa-" restarts together), or a
# single punctuation mark. Trailing dots/colons/question marks are split off ("google.com." -> "google.com", ".").
TOKEN_RE = re.compile(r"[\w'’~/@#+.:%&=?\-]*[\w~/@#+%\-]|[^\w\s]")

PAD, UNK = "<pad>", "<unk>"
PUNCT = frozenset(",.?!;:\"'()[]…-")


@dataclass(frozen=True)
class Token:
    text: str    # lowercased, normalized apostrophe
    start: int   # char offsets into the original string
    end: int


def tokenize(text: str) -> list[Token]:
    out = []
    for m in TOKEN_RE.finditer(text):
        out.append(Token(m.group().lower().replace("’", "'"), m.start(), m.end()))
    return out


def is_punct(tok: str) -> bool:
    return all(ch in PUNCT for ch in tok)


def _shape(tok: str) -> str:
    s = re.sub(r"[a-z]+", "a", re.sub(r"[0-9]+", "0", tok))
    return s[:8]


def _h(s: str, buckets: int) -> int:
    return zlib.crc32(s.encode("utf-8")) % (buckets - 1) + 1   # 0 is padding


class Tokenizer:
    def __init__(self, vocab: list[str], n_buckets: int = 4096, max_ngrams: int = 24, ngram_n: tuple[int, ...] = (2, 3, 4)):
        assert vocab[0] == PAD and vocab[1] == UNK
        self.vocab = list(vocab)
        self.index = {w: i for i, w in enumerate(self.vocab)}
        self.n_buckets = n_buckets
        self.max_ngrams = max_ngrams
        self.ngram_n = tuple(ngram_n)
        self._ngrams = lru_cache(maxsize=50_000)(self._ngrams_uncached)

    # ---- construction / persistence -------------------------------------------------------------------------
    @classmethod
    def build(cls, token_lists: Iterable[list[str]], min_freq: int = 2, **kw) -> "Tokenizer":
        c = Counter(t for toks in token_lists for t in toks)
        words = sorted(w for w, n in c.items() if n >= min_freq)
        return cls([PAD, UNK] + words, **kw)

    def to_dict(self) -> dict:
        return {"vocab": self.vocab, "n_buckets": self.n_buckets, "max_ngrams": self.max_ngrams,
                "ngram_n": list(self.ngram_n)}

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.to_dict()))

    @classmethod
    def load(cls, path: str | Path) -> "Tokenizer":
        d = json.loads(Path(path).read_text())
        return cls(d["vocab"], d["n_buckets"], d["max_ngrams"], tuple(d["ngram_n"]))

    @property
    def vocab_size(self) -> int:
        return len(self.vocab)

    # ---- features -------------------------------------------------------------------------------------------
    def _ngrams_uncached(self, tok: str) -> tuple[int, ...]:
        b = self.n_buckets
        w = f"<{tok}>"
        grams = [f"w:{tok}", f"s:{_shape(tok)}"]
        for n in self.ngram_n:
            grams.extend(w[i:i + n] for i in range(max(1, len(w) - n + 1)))
        ids = [_h(g, b) for g in grams]
        if len(ids) > self.max_ngrams:   # keep whole-token + shape, then evenly spaced n-grams
            rest = ids[2:]
            pick = np.linspace(0, len(rest) - 1, self.max_ngrams - 2).round().astype(int)
            ids = ids[:2] + [rest[i] for i in pick]
        return tuple(ids)

    def word_id(self, tok: str) -> int:
        return self.index.get(tok, 1)

    def encode(self, tokens: list[str], pad_to: int | None = None) -> tuple[np.ndarray, np.ndarray]:
        """-> (word ids [T], ngram ids [T, max_ngrams]); zero-padded to pad_to."""
        T = pad_to or len(tokens)
        w = np.zeros(T, dtype=np.int32)
        g = np.zeros((T, self.max_ngrams), dtype=np.int32)
        for i, t in enumerate(tokens[:T]):
            w[i] = self.index.get(t, 1)
            ng = self._ngrams(t)
            g[i, :len(ng)] = ng
        return w, g
