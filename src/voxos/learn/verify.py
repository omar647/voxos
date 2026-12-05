"""Check that each step actually did what it was meant to, not just that the call returned.

  before(action) -> snapshot of the little bit of state the check needs
  after(action, snap) -> Check(ok=True | False | None, reason)      None = "can't tell" (not a failure)

The agent loop treats ok=False like a failed step (replan / try another way) and records it, so the turn is
labelled a failure and never becomes training data. Checks are read-only and cheap (no full-screen reads unless
the step was a click, where "did the UI change at all?" is the only signal available).
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from typing import Any, Callable

from voxos.core.types import Action
from voxos.executors.apps import resolve_app
from voxos.executors.base import Backend, BackendError, UINode

BROWSERS = ("Safari", "Google Chrome", "Arc", "Firefox", "Brave Browser", "Microsoft Edge", "Chromium")


@dataclass(frozen=True)
class Check:
    ok: bool | None
    reason: str = ""


def _tree_hash(root: UINode) -> str:
    h = hashlib.sha1()
    for n in root.walk():
        h.update(f"{n.path}|{n.role}|{n.label}|{n.value}|{n.enabled}\n".encode())
    return h.hexdigest()


class Verifier:
    def __init__(self, backend: Backend, sleep: Callable[[float], None] = time.sleep, settle_s: float = 0.3,
                 attempts: int = 3):
        self.b, self.sleep, self.settle_s, self.attempts = backend, sleep, settle_s, attempts

    def _name(self, name: str) -> str:
        try:
            return resolve_app(name, self.b.installed_apps()) or name
        except BackendError:
            return name

    def before(self, action: Action) -> dict[str, Any]:
        t, a = action.tool, action.args
        snap: dict[str, Any] = {}
        try:
            if t == "set_volume":
                snap["volume"] = self.b.get_volume()
            elif t == "click":
                snap["tree"] = _tree_hash(self.b.ui_tree(a["app"]))
            elif t == "type_text":
                fe = getattr(self.b, "focused_element", None)
                node = fe() if fe else None
                snap["field"] = None if node is None else (node.role, node.value)
        except (BackendError, KeyError):
            pass
        return snap

    def _poll(self, fn: Callable[[], Check]) -> Check:
        """UI settles asynchronously on a real Mac: retry a failing check a few times before believing it."""
        c = fn()
        for _ in range(self.attempts - 1):
            if c.ok is not False:
                return c
            self.sleep(self.settle_s)
            c = fn()
        return c

    def after(self, action: Action, snap: dict[str, Any]) -> Check:
        try:
            return self._poll(lambda: self._check(action, snap))
        except BackendError as e:
            return Check(None, f"could not check: {e}")

    def _check(self, action: Action, snap: dict[str, Any]) -> Check:
        t, a, b = action.tool, action.args, self.b
        if t in ("open_app", "focus_app"):
            want = self._name(a["name"])
            front = b.frontmost_app()
            return Check(front == want, f"{want} is in front" if front == want else f"{front} is in front, not {want}")
        if t == "quit_app":
            want = self._name(a["name"])
            gone = want not in b.running_apps()
            return Check(gone, f"{want} quit" if gone else f"{want} is still running")
        if t == "set_volume":
            now = b.get_volume()
            if a.get("level") is not None:
                want = max(0, min(100, int(a["level"])))
            elif a.get("delta") is not None and "volume" in snap:
                want = max(0, min(100, snap["volume"] + int(a["delta"])))
            else:
                return Check(None)
            return Check(abs(now - want) <= 2, f"volume is {now}" + ("" if abs(now - want) <= 2 else f", wanted {want}"))
        if t == "set_field":
            node = next((n for n in b.ui_tree(a["app"]).walk() if n.path == a["path"]), None)
            if node is None:
                return Check(None, "field moved after setting it")
            if node.role == "secure_text_field":
                return Check(None, "secure field: not read back")
            return Check(node.value == a["value"], "field holds the value" if node.value == a["value"]
                         else f"field holds {node.value[:40]!r}")
        if t == "type_text":
            fe = getattr(b, "focused_element", None)
            node = fe() if fe else None
            if node is None or snap.get("field") is None or node.role == "secure_text_field":
                return Check(None)
            text = a["text"].split("\n")[-1] or a["text"].strip()
            ok = text.strip()[-20:] in node.value
            return Check(ok, "text landed in the field" if ok else "the typed text is not in the focused field")
        if t == "click":
            if "tree" not in snap:
                return Check(None)
            try:
                changed = _tree_hash(b.ui_tree(a["app"])) != snap["tree"]
            except BackendError:
                return Check(True, "the app changed (window closed or switched)")
            return Check(True if changed else None, "the UI changed" if changed else "no visible change after the click")
        if t in ("open_url", "web_search"):
            front = b.frontmost_app()
            return Check(front in BROWSERS, f"{front} is in front")
        return Check(None)
