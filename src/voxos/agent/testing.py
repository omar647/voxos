"""Small fakes for testing the agent without the real router/executors: FakeRouter, ScriptedPlanner, FakeBackend,
FakeRegistry. FakeBackend.snapshot() has the SimBackend snapshot shape (ARCHITECTURE.md), so benchmark plumbing can be
tested too. These are deliberately simple; the real SimBackend lives in executors/sim.py.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Iterable

from voxos.core.types import Action, Clause, Plan, RouterResult, Span, StepResult


def clause(text: str, intent: str, conf: float = 0.95, /, **slots: str) -> Clause:
    return Clause(text, intent, conf, tuple(Span(k, v) for k, v in slots.items()))


def rr(text: str, /, *clauses: Clause) -> RouterResult:
    return RouterResult(text, tuple(clauses), latency_ms=1.0)


class FakeRouter:
    """Looks utterances up in a table; unknown text -> one "complex" clause."""

    def __init__(self, table: dict[str, RouterResult] | None = None, default_conf: float = 0.9):
        self.table = dict(table or {})
        self.default_conf = default_conf
        self.calls: list[str] = []

    def add(self, text: str, *clauses: Clause) -> "FakeRouter":
        self.table[text] = rr(text, *clauses)
        return self

    def parse(self, text: str) -> RouterResult:
        self.calls.append(text)
        if text in self.table:
            return self.table[text]
        return rr(text, clause(text, "complex", self.default_conf))


class ScriptedPlanner:
    """Returns canned plans in order: plan() pops from plans, replan() pops from replans (None when exhausted)."""

    def __init__(self, name: str, plans: Iterable[list[Action] | Exception] = (),
                 replans: Iterable[list[Action] | Exception | None] = (), available: bool = True):
        self.name = name
        self.plans = list(plans)
        self.replans = list(replans)
        self._available = available
        self.plan_calls: list[str] = []
        self.replan_calls: list[list[StepResult]] = []

    def available(self) -> bool:
        return self._available

    def plan(self, utterance, router, context, tools) -> Plan:
        self.plan_calls.append(utterance)
        item = self.plans.pop(0) if self.plans else []
        if isinstance(item, Exception):
            raise item
        return Plan(list(item), self.name, utterance)

    def replan(self, utterance, history, context, tools) -> Plan | None:
        self.replan_calls.append(list(history))
        if not self.replans:
            return None
        item = self.replans.pop(0)
        if isinstance(item, Exception):
            raise item
        if item is None:
            return None
        return Plan(list(item), self.name, utterance)


DEFAULT_INSTALLED = ["Terminal", "Safari", "Google Chrome", "Notes", "Finder", "Music", "Spotify", "Mail", "Messages",
                     "Visual Studio Code", "Slack", "Calendar", "System Settings", "Claude"]


class FakeBackend:
    """A tiny in-memory desktop with the SimBackend setup/snapshot shape."""

    name = "fake"

    def __init__(self, setup: dict | None = None):
        s = dict(setup or {})
        self.installed = list(s.get("installed", DEFAULT_INSTALLED))
        self.running = list(s.get("running", ["Finder"]))
        self.frontmost = s.get("frontmost", self.running[-1] if self.running else None)
        self.volume = int(s.get("volume", 50))
        self.muted = False
        self.media = {"playing": False, "track_index": 0}
        self.tabs: list[dict] = []
        self.terminal: list[dict] = []
        self.claude_sessions: list[dict] = []
        self.notes = [dict(n) for n in s.get("notes", [])]
        self.drafts = [dict(d) for d in s.get("mail_drafts", [])]
        self.sent: list[dict] = []
        self.files = dict(s.get("files", {}))
        self.shell_history: list[str] = []
        self.typed: list[dict] = []
        self.keys: list[dict] = []
        self.screenshots: list[str] = []
        self.notifications: list[dict] = []
        self.spoken: list[str] = []
        self.app_text = dict(s.get("app_text", {}))

    def open_app(self, name: str) -> None:
        if name not in self.installed:
            raise RuntimeError(f"no app named {name}")
        if name not in self.running:
            self.running.append(name)
        self.frontmost = name

    def snapshot(self) -> dict:
        return {"running": list(self.running), "frontmost": self.frontmost, "volume": self.volume,
                "muted": self.muted, "media": dict(self.media),
                "browser": {"tabs": [dict(t) for t in self.tabs], "active": len(self.tabs) - 1},
                "terminal": {"windows": [dict(w) for w in self.terminal]},
                "claude_sessions": [dict(c) for c in self.claude_sessions], "notes": [dict(n) for n in self.notes],
                "mail": {"drafts": list(self.drafts), "sent": list(self.sent)}, "files": dict(self.files),
                "shell_history": list(self.shell_history), "typed": list(self.typed), "keys": list(self.keys),
                "screenshots": list(self.screenshots), "notifications": list(self.notifications),
                "spoken": list(self.spoken)}


class FakeRegistry:
    """Executes Actions on a FakeBackend. Tools in `dangerous` (or rm/push shell commands) ask confirm(action);
    declined -> skipped StepResult. Tools in `fail` always fail. Every call is recorded in .calls."""

    def __init__(self, backend: FakeBackend | None = None, confirm: Callable[..., bool] | None = None,
                 fail: Iterable[str] = (), dangerous: Iterable[str] = ("applescript",),
                 hook: Callable[[Action], None] | None = None, delay_s: float = 0.0):
        self.backend = backend or FakeBackend()
        self.confirm = confirm
        self.fail = set(fail)
        self.dangerous = set(dangerous)
        self.hook = hook
        self.delay_s = delay_s
        self.calls: list[Action] = []

    def _risky(self, a: Action) -> bool:
        if a.tool in self.dangerous:
            return True
        cmd = str(a.args.get("command", ""))
        return a.tool == "run_shell" and any(w in cmd for w in ("rm ", "push", "sudo"))

    def execute(self, action: Action) -> StepResult:
        self.calls.append(action)
        if self.hook:
            self.hook(action)
        if self.delay_s:
            time.sleep(self.delay_s)
        if self._risky(action):
            if not (self.confirm and self.confirm(action, "dangerous")):
                return StepResult(action, False, skipped=True, error="declined by user")
        if action.tool in self.fail:
            return StepResult(action, False, error=f"{action.tool} failed")
        try:
            out = self._do(action)
        except Exception as e:
            return StepResult(action, False, error=str(e))
        return StepResult(action, True, output=out)

    def _do(self, a: Action) -> Any:
        b, g = self.backend, a.args
        t = a.tool
        if t in ("open_app", "focus_app"):
            b.open_app(g["name"])
        elif t == "quit_app":
            if g["name"] not in b.running:
                raise RuntimeError(f"{g['name']} is not running")
            b.running.remove(g["name"])
            if b.frontmost == g["name"]:
                b.frontmost = b.running[-1] if b.running else None
        elif t == "open_url":
            b.tabs.append({"url": g["url"], "title": ""})
        elif t == "web_search":
            b.tabs.append({"url": "https://www.google.com/search?q=" + g["query"].replace(" ", "+"), "title": ""})
        elif t == "set_volume":
            b.volume = max(0, min(100, int(g["level"]) if "level" in g else b.volume + int(g.get("delta", 0))))
        elif t == "media":
            if g["action"] == "play":
                b.media["playing"] = True
            elif g["action"] == "pause":
                b.media["playing"] = False
            elif g["action"] == "next":
                b.media["track_index"] += 1
        elif t == "new_terminal":
            b.terminal.append({"cwd": g.get("cwd", "~"), "commands": [g["command"]] if g.get("command") else []})
        elif t == "start_claude":
            b.claude_sessions.append({"path": g.get("path", "~"), "prompt": g.get("prompt", "")})
            b.terminal.append({"cwd": g.get("path", "~"), "commands": ["claude"]})
        elif t == "create_note":
            b.notes.append({"title": g["title"], "body": g.get("body", "")})
        elif t == "run_shell":
            b.shell_history.append(g["command"])
            return {"exit_code": 0, "stdout": "", "stderr": ""}
        elif t == "type_text":
            b.typed.append({"app": b.frontmost, "text": g["text"]})
        elif t == "press_keys":
            b.keys.append({"app": b.frontmost, "combo": g["keys"]})
        elif t == "screenshot":
            p = g.get("path", f"/tmp/shot{len(b.screenshots)}.png")
            b.screenshots.append(p)
            return p
        elif t == "read_ui":
            return {"app": g["app"], "text": b.app_text.get(g["app"], ""), "nodes": []}
        elif t == "say":
            b.spoken.append(g["text"])
        elif t == "notify":
            b.notifications.append({"title": g["title"], "body": g.get("body", "")})
        elif t == "find_files":
            return [p for p in b.files if g["query"].lower() in p.lower()]
        return None
