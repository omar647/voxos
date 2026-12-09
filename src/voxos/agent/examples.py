"""Worked examples for the LLM planner: requests done right before, retrieved by similarity at plan time.

The library (data/plan_examples.jsonl, built by scripts/build_examples.py) holds (request -> plan) pairs taken from
benchmark runs on SimBackend that passed their checks: the steps the turn ran, as one plan. At plan time the k most
similar requests (TF-IDF cosine over words, word pairs and character 3-grams; no model) are shown to the planner
before the request, so a small model sees how a request of that shape is done ("set the brightness to 40" is System
Settings' Displays slider, not the volume). A request identical to one in the library (after normalising case and
punctuation) is never shown its own plan: the library is built from benchmark tasks, and showing a task its own
answer would only score that task, not plan better.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

DEFAULT_PATH = Path(__file__).resolve().parents[3] / "data" / "plan_examples.jsonl"
_WORD = re.compile(r"[a-z0-9']+")
_STOP = {"the", "a", "an", "to", "and", "of", "my", "me", "i", "it", "is", "please", "can", "you", "for", "on", "in",
         "that", "this", "so", "um", "uh", "like", "just", "hey", "vox", "voxos", "then"}


def normalize(text: str) -> str:
    return " ".join(_WORD.findall(text.lower().replace("’", "'")))


def _features(text: str) -> Counter:
    words = normalize(text).split()
    content = [w for w in words if w not in _STOP]
    f: Counter = Counter()
    for w in content:
        f["w:" + w] += 1
    for a, b in zip(words, words[1:]):
        if a not in _STOP or b not in _STOP:
            f[f"b:{a} {b}"] += 1
    for w in content:
        p = f" {w} "
        for i in range(len(p) - 2):
            f["c:" + p[i:i + 3]] += 0.5
    return f


@dataclass(frozen=True)
class Example:
    utterance: str
    actions: list            # [{"tool": ..., "args": {...}}]
    done: bool = True

    def render(self) -> str:
        acts = ", ".join(json.dumps({"tool": a["tool"], "args": a.get("args") or {}}, ensure_ascii=False)
                         for a in self.actions)
        return f'Request: "{self.utterance}"\n{{"actions": [{acts}], "done": {"true" if self.done else "false"}}}'


class ExampleLibrary:
    def __init__(self, examples: Iterable[Example]):
        self.examples = list(examples)
        self._keys = [normalize(e.utterance) for e in self.examples]
        feats = [_features(e.utterance) for e in self.examples]
        df: Counter = Counter()
        for f in feats:
            df.update(f.keys())
        n = max(1, len(feats))
        self._idf = {k: math.log((n + 1) / (v + 0.5)) for k, v in df.items()}
        self._vecs = [self._weigh(f) for f in feats]

    @classmethod
    def load(cls, path: str | Path = DEFAULT_PATH) -> "ExampleLibrary | None":
        p = Path(path)
        if not p.exists():
            return None
        out = []
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip():
                d = json.loads(line)
                out.append(Example(d["utterance"], d["actions"], bool(d.get("done", True))))
        return cls(out)

    def _weigh(self, f: Counter) -> dict[str, float]:
        v = {k: c * self._idf.get(k, 0.0) for k, c in f.items()}
        norm = math.sqrt(sum(x * x for x in v.values())) or 1.0
        return {k: x / norm for k, x in v.items() if x}

    def top(self, utterance: str, k: int, min_score: float = 0.15) -> list[Example]:
        """The k most similar examples, best first; never one whose request is this very request."""
        if k <= 0 or not self.examples:
            return []
        key = normalize(utterance)
        q = self._weigh(_features(utterance))
        scored = []
        for i, v in enumerate(self._vecs):
            if self._keys[i] == key:
                continue
            s = sum(x * v.get(t, 0.0) for t, x in q.items())
            if s >= min_score:
                scored.append((s, i))
        scored.sort(key=lambda t: (-t[0], t[1]))
        return [self.examples[i] for _, i in scored[:k]]

    def block(self, utterance: str, k: int, max_chars: int = 2400) -> str:
        """The examples as a prompt block (most similar last, next to the request), at most max_chars long."""
        picked, used = [], 0
        for e in self.top(utterance, k):
            r = e.render()
            if used + len(r) > max_chars:
                continue
            picked.append(r)
            used += len(r) + 1
        if not picked:
            return ""
        return ("Similar requests done right before (for how such a request is done; names, paths and values come "
                "from the request below and the context, never from these):\n" + "\n".join(reversed(picked)))
