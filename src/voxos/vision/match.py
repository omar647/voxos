"""Fast fuzzy matching of a spoken target ("play", "the start button", "Sign In") to OCR text boxes.

    res = best_match("the red start button", boxes)
    res.best           -> Match(box, score) or None
    res.ambiguous      -> two or more different boxes match about equally well (or a colour/shape word that OCR
                          can't check), so the caller should ask the vision model instead of guessing

Scoring (0..1) of the target's core words against each box's text, after lower-casing and dropping punctuation:
    1.00 exact               "play" vs "PLAY"
    0.97 same letters        "sign in" vs "SignIn"
    0.93 same after folding OCR look-alikes (l/I/1/|, O/0, S/5, rn/m)   "play" vs "PIay"
    0.70-0.95 whole words contained in the box, higher the more of the box they cover   "play" in "Play now"
    0.60-0.90 the box is part of the target           "START" for "start game"
    fuzzy character similarity (>= 0.8) * 0.9
Ties: higher score, then the box whose text length is closest to the target's, then OCR confidence, then the taller
box (buttons and headings beat body text), then top-most, left-most. Position words ("top", "bottom", "left",
"right") break ties between equal candidates; colour/size words can't be checked by OCR and mark a multi-candidate
result ambiguous.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from typing import Iterable

from voxos.vision.ocr import TextBox

LEAD = re.compile(r"^(?:(?:please|just|go ahead and|can you|could you)\s+)*(?:(?:click|double[- ]click|tap|press|hit|"
                  r"select|push|choose)\s+)?(?:on\s+)?(?:(?:the|a|an)\s+)?(?:(?:button|link|word|text|thing|one)\s+)?"
                  r"(?:(?:that|which)\s+says\s+|where it says\s+|labell?ed\s+|called\s+|named\s+|saying\s+)?")
TRAIL = re.compile(r"(?:\s+(?:button|btn|link|icon|tab|text|option|menu item|menu|item|label|word|words|thing|"
                   r"one|checkbox|toggle|field|box))+$")
COLOURS = {"red", "green", "blue", "yellow", "orange", "purple", "pink", "white", "black", "gray", "grey", "brown",
           "gold", "golden", "silver", "dark", "light", "bright", "big", "small", "large", "tiny", "huge", "round",
           "square", "circular", "highlighted", "glowing"}
POSITIONS = {"top", "upper", "bottom", "lower", "left", "leftmost", "right", "rightmost", "first", "last", "middle",
             "center", "centre"}
_FOLD = [("rn", "m"), ("vv", "w"), ("|", "l"), ("1", "l"), ("i", "l"), ("!", "l"), ("0", "o"), ("5", "s"), ("8", "b")]


def normalize(s: str) -> str:
    s = (s or "").lower().replace("’", "'").replace("‘", "'").replace("&", " and ")
    s = re.sub(r"[^a-z0-9'| ]+", " ", s).replace("'", "")
    return re.sub(r"\s+", " ", s).strip()


def _fold(s: str) -> str:
    s = s.replace(" ", "")
    for a, b in _FOLD:
        s = s.replace(a, b)
    return s


@dataclass(frozen=True)
class Target:
    raw: str
    core: str                       # the words OCR can check ("start")
    descriptors: tuple[str, ...]    # colour/size words ("red")
    positions: tuple[str, ...]      # position words ("top")


def parse_target(target: str) -> Target:
    t = (target or "").strip().strip("\"'“”")
    quoted = re.search(r"[\"“']([^\"”']+)[\"”']", target or "")
    if quoted:                       # 'click the button that says "Sign In"' -> exactly that text
        return Target(target, normalize(quoted.group(1)), (), ())
    n = normalize(t)
    n = LEAD.sub("", n).strip()
    n = TRAIL.sub("", n).strip()
    words = n.split()
    desc = tuple(w for w in words if w in COLOURS)
    pos = tuple(w for w in words if w in POSITIONS)
    core = [w for w in words if w not in COLOURS and w not in POSITIONS and w not in ("the", "a", "an", "of", "on")]
    if not core:                     # "the red one": nothing for OCR to read
        core = []
    return Target(target, " ".join(core), desc, pos)


def score_text(core: str, text: str) -> float:
    """How well box text matches the target's core words (0..1)."""
    bt = normalize(text)
    if not core or not bt:
        return 0.0
    if bt == core:
        return 1.0
    if bt.replace(" ", "") == core.replace(" ", ""):
        return 0.97
    if _fold(bt) == _fold(core):
        return 0.93
    best = 0.0
    if re.search(rf"(?:^| ){re.escape(core)}(?: |$)", bt):
        best = max(best, 0.70 + 0.25 * len(core) / len(bt))
    if re.search(rf"(?:^| ){re.escape(bt)}(?: |$)", core):
        best = max(best, 0.60 + 0.30 * len(bt) / len(core))
    ratio = difflib.SequenceMatcher(None, _fold(core), _fold(bt)).ratio()
    if ratio >= 0.8:
        best = max(best, ratio * 0.9)
    ctoks, btoks = core.split(), bt.split()
    if len(ctoks) > 1:
        hit = sum(1 for c in ctoks if any(difflib.SequenceMatcher(None, _fold(c), _fold(b)).ratio() >= 0.85
                                          for b in btoks))
        frac = hit / len(ctoks)
        if frac == 1.0:
            best = max(best, 0.70 + 0.2 * len(core) / max(len(bt), len(core)))
    return min(best, 0.96)


@dataclass(frozen=True)
class Match:
    box: TextBox
    score: float


@dataclass
class MatchResult:
    target: Target
    best: Match | None
    candidates: list[Match] = field(default_factory=list)   # everything at or above the threshold, ranked
    ambiguous: bool = False
    reason: str = ""


def _rank_key(core: str, m: Match):
    b = m.box
    return (-round(m.score, 3), abs(len(normalize(b.text)) - len(core)), -b.confidence, -b.h, b.y, b.x)


def _apart(a: TextBox, b: TextBox, min_dist: float = 8.0) -> bool:
    (ax, ay), (bx, by) = a.center, b.center
    return abs(ax - bx) > min_dist or abs(ay - by) > min_dist


def _by_position(cands: list[Match], positions: tuple[str, ...]) -> Match | None:
    p = set(positions)
    key = None
    if p & {"top", "upper", "first"}:
        key = lambda m: (m.box.y, m.box.x)            # noqa: E731
    elif p & {"bottom", "lower", "last"}:
        key = lambda m: (-m.box.y, m.box.x)           # noqa: E731
    elif p & {"left", "leftmost"}:
        key = lambda m: (m.box.x, m.box.y)            # noqa: E731
    elif p & {"right", "rightmost"}:
        key = lambda m: (-m.box.x, m.box.y)           # noqa: E731
    return min(cands, key=key) if key else None


def best_match(target: str | Target, boxes: Iterable[TextBox], threshold: float = 0.75, tie: float = 0.03
               ) -> MatchResult:
    t = target if isinstance(target, Target) else parse_target(target)
    if not t.core:
        return MatchResult(t, None, [], False, "no text to look for (only a visual description)")
    scored = [Match(b, score_text(t.core, b.text)) for b in boxes]
    cands = sorted((m for m in scored if m.score >= threshold), key=lambda m: _rank_key(t.core, m))
    if not cands:
        near = max(scored, key=lambda m: m.score, default=None)
        why = f"no text matching {t.core!r}" + (f" (closest: {near.box.text!r})" if near and near.score > 0.4 else "")
        return MatchResult(t, None, [], False, why)
    best = cands[0]
    rivals = [m for m in cands[1:] if best.score - m.score <= tie and _apart(m.box, best.box)]
    if rivals and t.positions:
        pick = _by_position([best] + rivals, t.positions)
        if pick is not None:
            return MatchResult(t, pick, cands, False, f"picked the {t.positions[0]} of {len(rivals) + 1}")
    if rivals:
        return MatchResult(t, best, cands, True, f"{len(rivals) + 1} places say {best.box.text!r}")
    if t.descriptors and len(cands) > 1 and any(_apart(m.box, best.box) for m in cands[1:]):
        return MatchResult(t, best, cands, True, f"OCR can't check {' '.join(t.descriptors)!r}")
    return MatchResult(t, best, cands, False, "")
