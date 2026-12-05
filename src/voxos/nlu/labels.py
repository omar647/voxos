"""The labelled-example format shared by the generator, the hand-written eval set, distillation and the metrics.

An Example is one utterance with per-token labels:
  tokens/starts/ends : lowercase tokens and char offsets into `text`
  bio                : per-token slot tag from BIO_TAGS
  boundary           : per-token clause tag, "B" = first token of a clause, "I" = inside
  intents            : one intent per clause, in order
Joiners ("then", "and after that", ",") belong to the clause they introduce; trailing punctuation is trimmed from
clause text when converting to a RouterResult.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable

from voxos.core.types import Clause, RouterResult, Span
from voxos.nlu.base import BIO_TAGS, INTENTS
from voxos.nlu.normalize import Normalizer
from voxos.nlu.tokenizer import Token, is_punct, tokenize


@dataclass
class Example:
    text: str
    tokens: list[str]
    starts: list[int]
    ends: list[int]
    bio: list[str]
    boundary: list[str]
    intents: list[str]
    split: str = ""
    meta: dict = field(default_factory=dict)

    # ---- derived views ----------------------------------------------------------------------------------------
    def clause_ids(self) -> list[int]:
        out, c = [], -1
        for b in self.boundary:
            c += b == "B"
            out.append(max(c, 0))
        return out

    def clause_ranges(self) -> list[tuple[int, int]]:
        return boundary_ranges(self.boundary)

    def spans(self) -> list[tuple[int, str, int, int]]:
        """(clause index, slot label, token start, token end exclusive)."""
        cids = self.clause_ids()
        return [(cids[s], lab, s, e) for lab, s, e in bio_spans(self.bio)]

    def token_objs(self) -> list[Token]:
        return [Token(t, s, e) for t, s, e in zip(self.tokens, self.starts, self.ends)]

    def to_result(self, norm: Normalizer | None = None) -> RouterResult:
        ranges = self.clause_ranges()
        clauses = [(s, e, it, 1.0) for (s, e), it in zip(ranges, self.intents)]
        return build_result(self.text, self.token_objs(), clauses, self.spans(), norm=norm)

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)

    @classmethod
    def from_dict(cls, d: dict) -> "Example":
        return cls(**{k: d[k] for k in ("text", "tokens", "starts", "ends", "bio", "boundary", "intents")},
                   split=d.get("split", ""), meta=d.get("meta", {}))


def boundary_ranges(boundary: list[str]) -> list[tuple[int, int]]:
    starts = [i for i, b in enumerate(boundary) if b == "B" or i == 0]
    return [(s, starts[k + 1] if k + 1 < len(starts) else len(boundary)) for k, s in enumerate(starts)]


def bio_spans(bio: list[str]) -> list[tuple[str, int, int]]:
    out, cur = [], None
    for i, t in enumerate(bio + ["O"]):
        if cur and not (t.startswith("I-") and t[2:] == cur[0]):
            out.append((cur[0], cur[1], i))
            cur = None
        if t.startswith("B-") or (t.startswith("I-") and cur is None):
            cur = (t[2:], i)
    return out


def assemble(text: str, clause_starts: list[tuple[int, str]], slots: list[tuple[str, int, int]],
             split: str = "", meta: dict | None = None) -> Example:
    """Build an Example from char-level annotations: clause_starts = [(char offset, intent)] sorted (the first
    clause always starts at the first token), slots = [(label, char start, char end)]."""
    toks = tokenize(text)
    if not toks:
        raise ValueError(f"empty utterance: {text!r}")
    n = len(toks)
    boundary = ["I"] * n
    cs = sorted(clause_starts)
    for k, (c, _) in enumerate(cs):
        idx = 0 if k == 0 else next((i for i, t in enumerate(toks) if t.start >= c), None)
        if idx is None:
            raise ValueError(f"clause start {c} past the end of {text!r}")
        if boundary[idx] == "B":
            raise ValueError(f"two clauses start at token {idx} in {text!r}")
        boundary[idx] = "B"
    bio = ["O"] * n
    for label, s, e in slots:
        idx = [i for i, t in enumerate(toks) if t.start >= s and t.end <= e]
        cross = [i for i, t in enumerate(toks) if t.start < e and t.end > s and i not in idx]
        if not idx or cross:
            raise ValueError(f"slot {label} {text[s:e]!r} does not align with tokens in {text!r}")
        for j, i in enumerate(idx):
            if bio[i] != "O":
                raise ValueError(f"overlapping slots in {text!r}")
            bio[i] = ("B-" if j == 0 else "I-") + label
    ex = Example(text, [t.text for t in toks], [t.start for t in toks], [t.end for t in toks], bio, boundary,
                 [it for _, it in cs], split, meta or {})
    problems = validate(ex)
    if problems:
        raise ValueError(f"{problems[0]} in {text!r}")
    return ex


def validate(ex: Example) -> list[str]:
    """Label consistency: tags known, BIO well-formed, spans inside one clause, every slot allowed by its intent."""
    p = []
    n = len(ex.tokens)
    if not (len(ex.bio) == len(ex.boundary) == len(ex.starts) == len(ex.ends) == n):
        p.append("length mismatch")
        return p
    if n == 0 or ex.boundary[0] != "B":
        p.append("first token must start a clause")
    if sum(b == "B" for b in ex.boundary) != len(ex.intents):
        p.append("clause count != intent count")
    for t in ex.bio:
        if t not in BIO_TAGS:
            p.append(f"unknown tag {t}")
    for it in ex.intents:
        if it not in INTENTS:
            p.append(f"unknown intent {it}")
    for i, t in enumerate(ex.bio):
        if t.startswith("I-") and (i == 0 or ex.bio[i - 1][2:] != t[2:] or ex.boundary[i] == "B"):
            p.append(f"bad I tag at {i}")
    cids = ex.clause_ids()
    for lab, s, e in bio_spans(ex.bio):
        if len({cids[i] for i in range(s, e)}) != 1:
            p.append(f"span {lab} crosses a clause boundary")
        elif cids[s] < len(ex.intents) and lab not in INTENTS[ex.intents[cids[s]]]:
            p.append(f"slot {lab} not allowed for intent {ex.intents[cids[s]]}")
    for t, s, e in zip(ex.tokens, ex.starts, ex.ends):
        if ex.text[s:e].lower().replace("’", "'") != t:
            p.append("token offsets do not match text")
            break
    return p


# ---------------------------------------------------------------------------------------------------------------
# hand-written markup:  "ok so [open {safari|app}|open_app] then [mute|mute]"
_CLAUSE_RE = re.compile(r"\[([^\]]*)\|([a-z_]+)\]")
_SLOT_RE = re.compile(r"\{([^}]*)\|([a-z_]+)\}")


def from_markup(markup: str, split: str = "real") -> Example:
    """Text outside [...] is a joiner/filler and belongs to the next clause (or the last one if trailing)."""
    text, clause_starts, slots = "", [], []
    pos = 0
    for m in _CLAUSE_RE.finditer(markup):
        text += markup[pos:m.start()]
        clause_starts.append((len(text), m.group(2)))
        body, bpos = m.group(1), 0
        for sm in _SLOT_RE.finditer(body):
            text += body[bpos:sm.start()]
            slots.append((sm.group(2), len(text), len(text) + len(sm.group(1))))
            text += sm.group(1)
            bpos = sm.end()
        text += body[bpos:]
        pos = m.end()
    text += markup[pos:]
    # joiner text before a clause belongs to that clause: move each clause start back over preceding non-clause text
    starts = []
    prev_end_markers = _clause_char_ends(markup)
    for k, (c, it) in enumerate(clause_starts):
        starts.append((0 if k == 0 else prev_end_markers[k - 1], it))
    lead = len(text) - len(text.lstrip())
    stripped = text.strip()
    starts = [(max(0, c - lead), it) for c, it in starts]
    slots = [(lab, s - lead, e - lead) for lab, s, e in slots]
    return assemble(stripped, starts, slots, split=split, meta={"markup": markup})


def _clause_char_ends(markup: str) -> list[int]:
    """Char offset (in the plain text) where each clause's bracket closes."""
    ends, plain_len, pos = [], 0, 0
    for m in _CLAUSE_RE.finditer(markup):
        plain_len += m.start() - pos
        plain_len += len(_SLOT_RE.sub(lambda sm: sm.group(1), m.group(1)))
        ends.append(plain_len)
        pos = m.end()
    return ends


# ---------------------------------------------------------------------------------------------------------------
def build_result(text: str, toks: list[Token], clauses: list[tuple[int, int, str, float]],
                 spans: list[tuple[int, str, int, int]], latency_ms: float = 0.0,
                 norm: Normalizer | None = None) -> RouterResult:
    """clauses = [(tok start, tok end, intent, confidence)], spans = [(clause idx, label, tok start, tok end)]."""
    norm = norm or _NORM
    out = []
    for ci, (s, e, intent, conf) in enumerate(clauses):
        mine = [(ss, se) for k, _, ss, se in spans if k == ci]
        keep_lo = min((ss for ss, _ in mine), default=e)
        keep_hi = max((se - 1 for _, se in mine), default=s)
        last = e - 1
        while last > max(s, keep_hi) and is_punct(toks[last].text):
            last -= 1
        first = s
        while first < min(last, keep_lo) and is_punct(toks[first].text):
            first += 1
        cs, ce = toks[first].start, toks[last].end
        sl = []
        for k, lab, ss, se in spans:
            if k != ci:
                continue
            a, b = toks[ss].start, toks[se - 1].end
            sl.append(Span(lab, norm.slot(lab, text[a:b]), a - cs, b - cs))
        out.append(Clause(text[cs:ce], intent, float(conf), tuple(sl)))
    return RouterResult(text, tuple(out), latency_ms)


_NORM = Normalizer()


def save_jsonl(examples: Iterable[Example], path: str | Path) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        for ex in examples:
            f.write(ex.to_json() + "\n")


def load_jsonl(path: str | Path) -> list[Example]:
    out = []
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if line:
            out.append(Example.from_dict(json.loads(line)))
    return out
