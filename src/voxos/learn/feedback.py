"""Did that work? Label each turn from what happened next, so training only ever learns from successes.

Signals, strongest first:
  1. execution: a step errored, was refused, or failed its post-check          -> FAIL (certain)
  2. explicit negative right after ("no", "stop", "wrong one", "undo that")      -> FAIL
  3. undo: the next turn reverses this one (quit the app it just opened, ...)    -> FAIL (probable)
  4. rephrase: a near-identical request within seconds                          -> FAIL (probable)
  5. explicit positive ("thanks", "perfect", "nice")                             -> OK (certain)
  6. moved on: an unrelated request after a pause                               -> OK (weak)
  7. nothing followed                                                           -> OK (weak) if every step verified

`weight` is what the trainer uses: failures get 0 (never trained on), weak successes are down-weighted.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher

_W = re.compile(r"[a-z0-9']+")

NEGATIVE = re.compile(r"^(?:no+|nope|stop|wait|wrong|not (?:that|this|it)|undo|never ?mind|cancel|that'?s (?:wrong|not)"
                      r"|the other one|other one|ugh|why did you)\b")
POSITIVE = re.compile(r"^(?:thanks?|thank you|perfect|great|nice|awesome|good job|exactly|cool|sweet|yes that'?s it)\b")
REPEAT_OK = re.compile(r"\b(?:again|another|one more|also|too)\b")

# tool, inverse tool, which arg must match
INVERSES = {("open_app", "quit_app", "name"), ("new_terminal", "close_window", None), ("open_url", "close_window", None),
            ("media", "media", None), ("create_note", "press_keys", None)}

STRONG_FAIL, WEAK_FAIL, WEAK_OK, STRONG_OK = "fail", "probable_fail", "probable_ok", "ok"
WEIGHTS = {STRONG_FAIL: 0.0, WEAK_FAIL: 0.0, WEAK_OK: 0.5, STRONG_OK: 1.0}


@dataclass
class Turn:
    utterance: str
    ts: float
    actions: list[dict] = field(default_factory=list)     # [{"tool", "args"}]
    executed_ok: bool = True                              # every step ok and post-checks passed
    plan_source: str = "rules"


@dataclass(frozen=True)
class Verdict:
    label: str
    reason: str

    @property
    def weight(self) -> float:
        return WEIGHTS[self.label]

    @property
    def ok(self) -> bool:
        return self.label in (WEAK_OK, STRONG_OK)


def _norm(t: str) -> str:
    return " ".join(_W.findall(t.lower()))


def _similar(a: str, b: str) -> float:
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return 0.0
    wa, wb = set(a.split()), set(b.split())
    jac = len(wa & wb) / len(wa | wb)
    return max(jac, SequenceMatcher(None, a, b).ratio())


def _undoes(prev: Turn, nxt: Turn) -> bool:
    for a in prev.actions:
        for b in nxt.actions:
            for fwd, inv, key in INVERSES:
                if a.get("tool") != fwd or b.get("tool") != inv:
                    continue
                if fwd == "media":
                    pa, pb = a.get("args", {}).get("action"), b.get("args", {}).get("action")
                    if {pa, pb} == {"play", "pause"}:
                        return True
                    continue
                if key is None or _norm(str(a.get("args", {}).get(key, ""))) == _norm(str(b.get("args", {}).get(key, ""))):
                    return True
        if a.get("tool") == "set_volume":
            for b in nxt.actions:
                if b.get("tool") == "set_volume" and a.get("args", {}).get("delta") and b.get("args", {}).get("delta") \
                        and (a["args"]["delta"] > 0) != (b["args"]["delta"] > 0):
                    return True
    return False


def judge(turn: Turn, nxt: Turn | None, *, quick_s: float = 20.0, rephrase_s: float = 45.0,
          rephrase_sim: float = 0.6, moved_on_s: float = 4.0) -> Verdict:
    if not turn.executed_ok:
        return Verdict(STRONG_FAIL, "a step failed or was refused")
    if nxt is None:
        return Verdict(WEAK_OK, "nothing followed and every step checked out")
    gap = nxt.ts - turn.ts
    said = _norm(nxt.utterance)
    if gap <= quick_s and NEGATIVE.match(said):
        return Verdict(STRONG_FAIL, f"user said {nxt.utterance!r} right after")
    if gap <= quick_s and _undoes(turn, nxt):
        return Verdict(WEAK_FAIL, "the next request undid this one")
    if gap <= rephrase_s and _similar(turn.utterance, nxt.utterance) >= rephrase_sim and not REPEAT_OK.search(said):
        return Verdict(WEAK_FAIL, "the user asked again in other words")
    if POSITIVE.match(said):
        return Verdict(STRONG_OK, f"user said {nxt.utterance!r}")
    if gap >= moved_on_s:
        return Verdict(WEAK_OK, "the user moved on to something else")
    return Verdict(WEAK_OK, "no sign of a problem")


def label_session(turns: list[Turn], **kw) -> list[Verdict]:
    return [judge(t, turns[i + 1] if i + 1 < len(turns) else None, **kw) for i, t in enumerate(turns)]


def is_feedback_only(utterance: str) -> bool:
    """'thanks' / 'no' on their own are reactions, not new tasks: never turn them into training examples."""
    s = _norm(utterance)
    return bool((POSITIVE.match(s) or NEGATIVE.match(s)) and len(s.split()) <= 3)


# ------------------------------------------------------------------------------------------------ labelled session log
class LabelledSessionLog:
    """Wraps agent/session_log.SessionLog: each turn is written once the NEXT turn shows whether it worked.

    The written line is the normal session record plus
      "feedback": {"label", "weight", "reason"}   and   "success" = executed ok AND the verdict is ok.
    Reactions ("thanks", "no") are used to judge the previous turn but are not logged as tasks themselves.
    Call flush() on exit so the last turn is written (judged on its own execution).
    """

    def __init__(self, inner, clock=None, **judge_kw):
        import time as _t
        self.inner = inner
        self.clock = clock or _t.time
        self.kw = judge_kw
        self._pending: tuple[object, Turn] | None = None

    @staticmethod
    def _turn(tr, ts: float) -> Turn:
        from voxos.agent.session_log import turn_record
        rec = turn_record(tr)
        failed_check = any(getattr(getattr(s, "check", None), "ok", None) is False for s in tr.steps)
        return Turn(tr.transcript.text, ts, rec["actions"], bool(tr.success) and not failed_check, rec["plan_source"])

    def _write(self, tr, verdict: Verdict) -> dict:
        from voxos.agent.session_log import turn_record
        rec = turn_record(tr)
        rec["success"] = bool(rec["success"]) and verdict.ok
        rec["feedback"] = {"label": verdict.label, "weight": verdict.weight, "reason": verdict.reason}
        import json
        line = json.dumps(rec, ensure_ascii=False, default=str)
        with self.inner._lock:
            self.inner.dir.mkdir(parents=True, exist_ok=True)
            with self.inner.path().open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        return rec

    def write(self, tr) -> dict | None:
        now = self.clock()
        turn = self._turn(tr, now)
        out = None
        if self._pending is not None:
            ptr, pturn = self._pending
            out = self._write(ptr, judge(pturn, turn, **self.kw))
            self._pending = None
        if not is_feedback_only(tr.transcript.text):
            self._pending = (tr, turn)
        return out

    __call__ = write

    def flush(self) -> dict | None:
        if self._pending is None:
            return None
        ptr, pturn = self._pending
        self._pending = None
        return self._write(ptr, judge(pturn, None, **self.kw))
