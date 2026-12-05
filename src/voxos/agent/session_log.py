"""Session logs: one JSON line per handled utterance, consumed by nlu/distill.py.

logs/sessions/YYYY-MM-DD.jsonl, each line exactly:
  {"utterance": str,
   "router": {"text", "latency_ms", "confidence", "is_simple",
              "clauses": [{"text", "intent", "confidence", "slots": [{"label", "value", "start", "end"}]}]} | null,
   "plan_source": "rules" | "ollama" | "claude" | "replay" | "rules+claude" | ... | "none",
   "actions": [{"tool", "args"}],     # executed actions that succeeded, in order (no "done"/"ask_user")
   "success": bool,
   "latency_ms": float}
"""

from __future__ import annotations

import datetime as _dt
import json
import threading
from pathlib import Path
from typing import Callable

from voxos.core.types import RouterResult, TurnResult

LOG_KEYS = ("utterance", "router", "plan_source", "actions", "success", "latency_ms")
_NOT_LOGGED = ("done", "ask_user")


def router_dict(r: RouterResult | None) -> dict | None:
    if r is None:
        return None
    return {"text": r.text, "latency_ms": round(float(r.latency_ms), 3), "confidence": round(float(r.confidence), 4),
            "is_simple": r.is_simple,
            "clauses": [{"text": c.text, "intent": c.intent, "confidence": round(float(c.confidence), 4),
                         "slots": [{"label": s.label, "value": s.value, "start": s.start, "end": s.end}
                                   for s in c.slots]} for c in r.clauses]}


def plan_source(tr: TurnResult) -> str:
    srcs = list(dict.fromkeys(p.source for p in tr.plans if p.actions or p.notes))
    return "+".join(srcs) if srcs else "none"


def turn_record(tr: TurnResult) -> dict:
    return {
        "utterance": tr.transcript.text,
        "router": router_dict(tr.router),
        "plan_source": plan_source(tr),
        "actions": [{"tool": s.action.tool, "args": s.action.args} for s in tr.steps
                    if s.ok and not s.skipped and s.action.tool not in _NOT_LOGGED],
        "success": bool(tr.success),
        "latency_ms": round(float(tr.total_ms), 2),
    }


class SessionLog:
    def __init__(self, directory: str | Path = "logs/sessions", today: Callable[[], _dt.date] = _dt.date.today):
        self.dir = Path(directory)
        self.today = today
        self._lock = threading.Lock()

    def path(self) -> Path:
        return self.dir / f"{self.today().isoformat()}.jsonl"

    def write(self, tr: TurnResult) -> dict:
        rec = turn_record(tr)
        line = json.dumps(rec, ensure_ascii=False, default=str)
        with self._lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            with self.path().open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        return rec

    __call__ = write
