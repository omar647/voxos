"""Spoken control of watch-me mode, and filling a learned skill's parameters from a new request.

  "watch me, this is how I send the weekly report"    -> start recording
  "done" / "stop watching"                            -> stop and save
  "forget how to send the weekly report"              -> delete
  "what have you learned"                             -> list
  "send the weekly report to bob@example.com"         -> replay with to=bob@example.com
"""

from __future__ import annotations

import re
from typing import Callable

from voxos.learn.demo import Recorder, Skill, is_stop_phrase

__all__ = ["WatchMe", "watch_request", "forget_request", "list_request", "fill_params", "is_stop_phrase"]

_WATCH = re.compile(r"^(?:(?:ok(?:ay)?|hey|so|alright|voxos)[\s,]+)*(?:watch me|watch this|watch how i|let me show you|"
                    r"i'?ll show you|i'?m going to show you|learn this|learn how (?:i|to))\b[\s,.:-]*(.*)$", re.I)
_FORGET = re.compile(r"^(?:(?:ok(?:ay)?|hey|please)[\s,]+)*(?:forget|unlearn) how (?:to|i) (.+?)[.!?]*$", re.I)
_LIST = re.compile(r"^(?:what (?:have you|did you) learn(?:ed|t)?|what (?:tasks|skills) do you know|list (?:my )?skills)"
                   r"\b", re.I)


def watch_request(text: str) -> str | None:
    """The task being demonstrated ('' if unnamed), or None if this isn't a watch-me request."""
    m = _WATCH.match(text.strip())
    return None if m is None else text.strip()


def forget_request(text: str) -> str | None:
    m = _FORGET.match(text.strip())
    return m.group(1) if m else None


def list_request(text: str) -> bool:
    return bool(_LIST.match(text.strip()))


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
_CALLED = re.compile(r"\b(?:called|named|titled|saying|that says)\s+[\"']?(.+?)[\"']?\s*$", re.I)
_ABOUT = re.compile(r"\b(?:about|subject|re)\s+(.+?)\s*$", re.I)
_TO = re.compile(r"\bto\s+([\w.+@-]+)\s*$", re.I)


def fill_params(skill: Skill, utterance: str) -> dict[str, str]:
    """Pull new values for the skill's parameters out of the request; anything not mentioned keeps its recorded
    value. Deliberately conservative: a wrong fill is worse than replaying the demo as recorded."""
    out: dict[str, str] = {}
    text = utterance.strip().rstrip(".!?")
    params = list(skill.params)
    email = _EMAIL.search(text)
    for p in params:
        if p in ("to", "recipient", "recipients", "email", "address") and email:
            out[p] = email.group(0)
    if not email:
        m = _TO.search(text)
        target = next((p for p in params if p in ("to", "recipient", "recipients")), None)
        if m and target and m.group(1).lower() not in {w for t in skill.triggers for w in t.split()}:
            out[target] = m.group(1)
    m = _CALLED.search(text)
    if m:
        target = next((p for p in params if p in ("title", "name", "file_name", "save_as", "subject")),
                      next((p for p in params if p not in out), None))
        if target:
            out[target] = m.group(1)
    m = _ABOUT.search(text)
    if m:
        target = next((p for p in params if p in ("subject", "body", "message", "message_body") and p not in out), None)
        if target:
            out[target] = m.group(1)
    return out


class WatchMe:
    """Holds the one active demonstration. `factory(task)` returns a recorder with stop() -> Skill, and
    optionally start() (the real-Mac LiveRecorder needs it; a plain Recorder fed by tests doesn't)."""

    def __init__(self, factory: Callable[[str], object] | None = None):
        self.factory = factory or (lambda task: Recorder(task))
        self.current = None

    @property
    def active(self) -> bool:
        return self.current is not None

    def start(self, task: str) -> None:
        if self.current is not None:
            raise RuntimeError("already watching")
        rec = self.factory(task)
        start = getattr(rec, "start", None)
        if callable(start):
            start()
        self.current = rec

    @property
    def recorder(self) -> Recorder | None:
        r = self.current
        return getattr(r, "rec", r)

    def stop(self) -> Skill:
        rec, self.current = self.current, None
        if rec is None:
            raise RuntimeError("not watching")
        return rec.stop()

    @staticmethod
    def for_mac() -> "WatchMe":
        from voxos.learn.mac_recorder import LiveRecorder
        return WatchMe(lambda task: LiveRecorder(Recorder(task)))
