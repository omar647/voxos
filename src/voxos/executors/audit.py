"""AuditLog: an append-only JSONL record of every action the registry saw and what the policy decided.

One file per local day: <directory>/YYYY-MM-DD.jsonl (default directory: $VOXOS_AUDIT_DIR, else logs/audit; the test
suite points VOXOS_AUDIT_DIR at a temp folder so test runs never write the real audit log). Each line:
    {"ts", "action": {"id", "tool", "args", "why"}, "risk", "reason", "decision", "ok", "error", "duration_ms"}
decision is one of: allow, confirmed, declined, blocked, invalid, dry_run.

Secrets are redacted before a line is written (core/privacy.redact: passwords after their label, keys, tokens, card
numbers), and the files are readable by the user only (0600 in a 0700 folder). Optional keys: "capability" (what kind
of thing the tool does, executors/capabilities.py) and "provenance" (where the text it acts on came from, when that
was not the user: core/provenance.py).
"""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime
from typing import Any, Callable, Iterator

from voxos.core.privacy import append_private, redact, redact_obj
from voxos.core.types import Action, Risk

DECISIONS = ("allow", "confirmed", "declined", "blocked", "invalid", "dry_run")


class AuditLog:
    def __init__(self, directory: str | os.PathLike | None = None, clock: Callable[[], float] = time.time):
        self.directory = os.fspath(directory if directory is not None else default_directory())
        self.clock = clock
        self._lock = threading.Lock()

    def path_for(self, ts: float | None = None) -> str:
        day = datetime.fromtimestamp(self.clock() if ts is None else ts).strftime("%Y-%m-%d")
        return os.path.join(self.directory, f"{day}.jsonl")

    def record(self, action: Action, risk: Risk | int | None, reason: str, decision: str, ok: bool | None,
               error: str | None = None, duration_ms: float = 0.0, redact: tuple[str, ...] = (),
               extra: dict | None = None) -> dict:
        ts = self.clock()
        args = {k: ("[redacted]" if k in redact else redact_obj(_jsonable(v))) for k, v in (action.args or {}).items()}
        entry = {
            "ts": ts,
            "action": {"id": action.id, "tool": action.tool, "args": args, "why": _red(action.why)},
            "risk": None if risk is None else Risk(int(risk)).name,
            "reason": _red(reason),
            "decision": decision,
            "ok": ok,
            "error": _red(error),
            "duration_ms": round(float(duration_ms), 3),
        }
        for k, v in (extra or {}).items():
            if v is not None:
                entry[k] = redact_obj(_jsonable(v))
        line = json.dumps(entry, ensure_ascii=False)
        with self._lock:
            append_private(self.path_for(ts), line + "\n")
        return entry

    # -- reader
    def files(self) -> list[str]:
        if not os.path.isdir(self.directory):
            return []
        return sorted(os.path.join(self.directory, f) for f in os.listdir(self.directory) if f.endswith(".jsonl"))

    def iter_entries(self, day: str | None = None) -> Iterator[dict]:
        paths = [os.path.join(self.directory, f"{day}.jsonl")] if day else self.files()
        for p in paths:
            if not os.path.exists(p):
                continue
            with open(p, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        yield json.loads(line)
                    except json.JSONDecodeError:
                        continue     # a torn last line never breaks the reader

    def read(self, day: str | None = None) -> list[dict]:
        return list(self.iter_entries(day))

    def tail(self, n: int = 20) -> list[dict]:
        return self.read()[-n:]


def default_directory() -> str:
    """$VOXOS_AUDIT_DIR when set (tests, a second checkout), else logs/audit (relative to where VoxOS started)."""
    return os.environ.get("VOXOS_AUDIT_DIR") or "logs/audit"


def read_audit(directory: str | os.PathLike | None = None, day: str | None = None) -> list[dict]:
    return AuditLog(directory).read(day)


def _red(s: Any) -> Any:
    return redact(s) if isinstance(s, str) else s


def _jsonable(v: Any) -> Any:
    try:
        json.dumps(v)
        return v
    except (TypeError, ValueError):
        return repr(v)
