"""Small pieces the agent loop and its parts share: the planner modes, the cancel token, yes / no answers,
a step's signature, and the env switches that tune the loop."""

from __future__ import annotations

import json
import os
import re
import threading
from typing import Any
from voxos.core.types import Action


_CANCEL = re.compile(
    r"^(?:(?:no|okay|ok|hey|oh|um|uh|wait|actually|nah|nope|sorry|so)[\s,]+)*"
    r"(?:stop(?: it| that| now)?|cancel(?: it| that)?|never ?mind(?: that)?|abort|forget it|forget about it|forget that|"
    r"scratch that|don'?t bother|hold on|"
    r"quit it|enough|that'?s enough|shut up|be quiet|quiet|don'?t do (?:it|that)|stop stop)"
    r"(?:[\s,]+(?:please|now|thanks|thank you|voxos))*$")


_EMAIL_WORD = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def _your(words: str) -> str:
    """'delete my notes' said back: 'delete your notes'."""
    swap = {"my": "your", "me": "you", "mine": "yours", "i": "you", "myself": "yourself"}
    return re.sub(r"\b(my|me|mine|i|myself)\b", lambda m: swap[m.group(1).lower()], words, flags=re.I)


# names of things said as several words, replaced whole by a correction (worker 35)
_THINGS = ("do not disturb", "dark mode", "light mode", "night shift", "low power mode", "airplane mode", "focus mode",
           "true tone", "wi-fi", "wifi", "wi fi", "bluetooth", "airdrop", "hotspot", "personal hotspot", "the volume",
           "volume", "the brightness", "brightness", "keyboard brightness", "screen saver", "caps lock", "mute",
           "reduce motion", "increase contrast", "voice control", "voiceover", "zoom", "hey siri", "siri",
           "auto brightness", "automatic brightness", "stage manager", "hot corners", "the dock", "dock")


def _is_app(name: str) -> bool:
    from voxos.agent.rules import APP_ALIASES, DEFAULT_APPS
    n = re.sub(r"^(?:the|my)\s+", "", (name or "").strip().lower())
    n = re.sub(r"\s+app$", "", n)
    return n in APP_ALIASES or any(n == a.lower() for a in DEFAULT_APPS)


LLM_ORDER = ("claude", "ollama")


MODES = ("auto", "rules", "ollama", "claude")


_DECLINE = re.compile(r"^\W*(?:no|nope|nah|never ?mind|cancel|stop|forget it|no thanks|nothing|none)\b", re.I)


_DRIVES = {"click", "set_field", "type_text", "press_keys", "hold_keys", "start_claude", "new_terminal", "run_shell",
           "applescript", "quit_app", "click_text", "click_at", "send_message"}


_YESISH = re.compile(r"\b(yes|yeah|yep|sure|ok|okay|do it|go ahead|please)\b", re.I)


def _describe(actions: list) -> str:
    """'open System Settings, click 4 things, then type "echo hi"'"""
    parts: list[str] = []
    clicks = 0
    for a in actions:
        if a.tool in ("click", "click_text", "click_at"):
            clicks += 1
            continue
        if clicks:
            parts.append(f"click {clicks} thing{'s' if clicks > 1 else ''}")
            clicks = 0
        arg = next((str(v) for v in (a.args or {}).values() if isinstance(v, (str, int, float))), "")
        parts.append(f"{a.tool.replace('_', ' ')}" + (f" {arg[:40]!r}" if arg else ""))
    if clicks:
        parts.append(f"click {clicks} thing{'s' if clicks > 1 else ''}")
    return ", ".join(parts[:-1]) + (", then " if len(parts) > 1 else "") + parts[-1] if parts else "do that"


def _declines(answer) -> bool:
    return isinstance(answer, str) and bool(_DECLINE.match(answer.strip()))


def _signature(a: Action) -> str:
    return a.tool + json.dumps(a.args, sort_keys=True, default=str)


def is_cancel_phrase(text: str | None) -> bool:
    if not text:
        return False
    t = re.sub(r"[^\w\s',]", " ", text.lower()).strip()
    t = re.sub(r"\s+", " ", t).strip(" ,")
    return bool(_CANCEL.match(t))


class CancelToken:
    def __init__(self) -> None:
        self._ev = threading.Event()

    def cancel(self) -> None:
        self._ev.set()

    @property
    def cancelled(self) -> bool:
        return self._ev.is_set()


_MAX_TOOL_FAILS = 3


_MAX_PROBES = 4


# rules first for a one-clause request the router isn't sure of (worker 36, measured on val3: 328 vs 329 without, 9 fewer
# model turns, reference -1; off by default, VOXOS_RULES_FIRST=1 turns it on for measuring)
_RULES_FIRST = os.environ.get("VOXOS_RULES_FIRST", "0") == "1"


# rules first for an unsure request only when their plan comes from a case they were taught (RulePlanner.sure; worker
# 37). VOXOS_SURE_FIRST=0 turns it off for measuring
_SURE_FIRST = os.environ.get("VOXOS_SURE_FIRST", "1") != "0"


# the rest of an LLM plan runs after a command / search in its middle instead of a replan (worker 37; measured)
_KEEP_GOING = os.environ.get("VOXOS_KEEP_GOING", "1") != "0"


def _bare_request(request: str) -> str:
    """'then text sam it's up' -> 'text sam it's up': the part as said, without the word that joined it."""
    return re.sub(r"^(?:and\s+|then\s+|also\s+|please\s+)+", "", request, flags=re.I)


_DICTATED = re.compile(r"\b(?:text|texting|message|messaging|tell|ask|e-?mail|reply|respond|answer|write|type|"
                       r"note|jot|remember|say|saying|says|said|dictate|remind|draft|compose|post|tweet|"
                       r"title|called|named|body)\b", re.I)


def _plain_or(items: list[str]) -> str:
    items = [f"'{i}'" for i in items]
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " or " + items[-1]


_BROWSERS = {"Safari", "Google Chrome", "Arc", "Firefox", "Brave Browser", "Microsoft Edge"}


LLM_DOWN_NOTE = ("My language model isn't answering right now, so I'm using my simpler rules: some requests may not "
                 "work until it's back.")


def _plain_join_words(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " or " + parts[-1]


def _available(p: Any) -> bool:
    f = getattr(p, "available", None)
    if f is None:
        return True
    try:
        return bool(f() if callable(f) else f)
    except Exception:
        return False


# A pause after one of these is the middle of a sentence: connectives, articles, prepositions, fillers, and verbs
# that need an object ("open ..."). Words that can end a request ("open it", "turn it on", "play") are left out.
_DANGLING = re.compile(r"\b(?:and|then|to|the|a|an|for|in|at|of|with|my|your|is|but|or|so|um|uh|like|also|plus|"
                       r"after|before|from|into|its|no|wait|open|close|quit|launch|switch|set|turn|go|search|"
                       r"type|text|tell|ask|called|titled|says)\W*$", re.I)
