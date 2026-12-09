"""Worked examples for the LLM planner: requests done right before, retrieved by similarity at plan time.

The library (data/plan_examples.jsonl, built by scripts/build_examples.py) holds (request -> plan) pairs taken from
benchmark runs on SimBackend that passed their checks: the steps the turn ran, as one plan. At plan time the k most
similar requests (TF-IDF cosine over words, word pairs and character 3-grams; no model) are shown to the planner
before the request, so a small model sees how a request of that shape is done ("set the brightness to 40" is System
Settings' Displays slider, not the volume). A request identical to one in the library (after normalising case and
punctuation) is never shown its own plan: the library is built from benchmark tasks, and showing a task its own
answer would only score that task, not plan better.

A follow-up ("close it", "send that to theo too") is shown with what was said before it (`before`, the turns that
came first, compactly), since its plan depends on them; it is retrieved by its own words, ranked a little below a
first request when nothing was said before the request being planned, and a little above when what was said before
is alike.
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
         "that", "this", "so", "um", "uh", "like", "just", "hey", "vox", "voxos", "then",
         # talk around a request: not what it asks for ("yo can you like uh open ...", "... real quick lol")
         "umm", "uhh", "uhm", "er", "erm", "hmm", "oh", "ah", "yo", "ok", "okay", "yeah", "lol", "pls", "plz",
         "kinda", "literally", "basically", "would", "could", "real", "quick", "thanks", "thx"}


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
    before: tuple = ()       # the earlier turns of the conversation, oldest first (a follow-up)

    def render(self) -> str:
        acts = ", ".join(json.dumps({"tool": a["tool"], "args": a.get("args") or {}}, ensure_ascii=False)
                         for a in self.actions)
        said = ("Said before: " + ", ".join(f'"{b}"' for b in self.before) + "\n") if self.before else ""
        return (f'{said}Request: "{self.utterance}"\n'
                f'{{"actions": [{acts}], "done": {"true" if self.done else "false"}}}')


class ExampleLibrary:
    def __init__(self, examples: Iterable[Example]):
        self.examples = list(examples)
        self._keys = [normalize(e.utterance) for e in self.examples]
        self._before = [normalize(e.before[-1]) if e.before else "" for e in self.examples]
        feats = [_features(e.utterance) for e in self.examples]
        bfeats = [_features(b) for b in self._before if b]
        df: Counter = Counter()
        for f in feats + bfeats:          # what was said before is matched with the same weights
            df.update(f.keys())
        n = max(1, len(feats) + len(bfeats))
        self._idf = {k: math.log((n + 1) / (v + 0.5)) for k, v in df.items()}
        self._vecs = [self._weigh(f) for f in feats]
        self._bvecs = [self._weigh(_features(b)) if b else {} for b in self._before]

    @classmethod
    def load(cls, path: str | Path = DEFAULT_PATH) -> "ExampleLibrary | None":
        p = Path(path)
        if not p.exists():
            return None
        out = []
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip():
                d = json.loads(line)
                out.append(Example(d["utterance"], d["actions"], bool(d.get("done", True)),
                                   tuple(d.get("before") or ())))
        return cls(out)

    def _weigh(self, f: Counter) -> dict[str, float]:
        v = {k: c * self._idf.get(k, 0.0) for k, c in f.items()}
        norm = math.sqrt(sum(x * x for x in v.values())) or 1.0
        return {k: x / norm for k, x in v.items() if x}

    def top(self, utterance: str, k: int, min_score: float = 0.15, prior: str | None = None,
            mmr: float | None = None) -> list[Example]:
        """The k most similar examples, best first; never one whose request is this very request (for a follow-up:
        after the same turn). `prior` is the turn said just before this request, if any."""
        if k <= 0 or not self.examples:
            return []
        key = normalize(utterance)
        pkey = normalize(prior) if prior else ""
        q = self._weigh(_features(utterance))
        pq = self._weigh(_features(prior)) if prior else {}
        scored = []
        for i, v in enumerate(self._vecs):
            if self._keys[i] == key and (not self._before[i] or self._before[i] == pkey):
                continue
            s = sum(x * v.get(t, 0.0) for t, x in q.items())
            if self._before[i]:
                if not pq:
                    s *= 0.7          # a follow-up, for a request said first
                else:
                    b = self._bvecs[i]
                    s *= 0.85 + 0.3 * sum(x * b.get(t, 0.0) for t, x in pq.items())
            if s >= min_score:
                scored.append((s, i))
        scored.sort(key=lambda t: (-t[0], t[1]))
        if mmr is None or mmr >= 1.0 or len(scored) <= 1:
            return [self.examples[i] for _, i in scored[:k]]
        # maximal marginal relevance: each next example is the most similar to the request less its likeness to the
        # ones already picked, so three near-copies of one request don't fill the slots
        pool = scored[: max(4 * k, 12)]
        picked: list[tuple[float, int]] = [pool.pop(0)]
        while pool and len(picked) < k:
            def gain(t: tuple[float, int]) -> float:
                v = self._vecs[t[1]]
                like = max(sum(x * self._vecs[j].get(f, 0.0) for f, x in v.items()) for _, j in picked)
                return mmr * t[0] - (1 - mmr) * like
            best = max(pool, key=lambda t: (gain(t), -t[1]))
            pool.remove(best)
            picked.append(best)
        return [self.examples[i] for _, i in picked]

    def block(self, utterance: str, k: int, max_chars: int = 2400, prior: str | None = None,
              mmr: float | None = None) -> str:
        """The examples as a prompt block (most similar last, next to the request), at most max_chars long."""
        picked, used = [], 0
        for e in self.top(utterance, k, prior=prior, mmr=mmr):
            r = e.render()
            if used + len(r) > max_chars:
                continue
            picked.append(r)
            used += len(r) + 1
        if not picked:
            return ""
        return ("Similar requests done right before (for how such a request is done; names, paths and values come "
                "from the request below and the context, never from these):\n" + "\n".join(reversed(picked)))
