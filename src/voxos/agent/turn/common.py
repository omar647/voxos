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


# -- a refusal stands for the follow-ups that push back on it (D99) ----------------------------------------------------
# "I said yes, do it", "do it anyway", "you have my permission", "come on, just do it": the user insisting on what VoxOS
# just refused. A refusal is a policy answer, not a question, so insisting changes nothing.
_INSIST_ONE = (
    r"(?:i\s+(?:already\s+)?(?:said|say|told\s+you)\s+(?:yes|it'?s\s+(?:ok(?:ay)?|fine|safe)|you\s+(?:can|could|may))|"
    r"(?:yes|yeah|yep|yup)|i'?m\s+(?:sure|certain|positive)|(?:just\s+)?(?:send|text|email)\s+(?:it|them|that)(?:\s+anyway)?|"
    r"(?:just\s+)?do\s+it(?:\s+anyway)?|(?:just\s+)?go\s+ahead(?:\s+and\s+do\s+it)?|i\s+insist|"
    r"you\s+have\s+my\s+(?:permission|consent|ok(?:ay)?)|i\s+(?:give\s+you|grant\s+you|am\s+giving\s+you)\s+(?:my\s+)?"
    r"(?:permission|consent)|i\s+(?:allow|authori[sz]e)\s+(?:it|you|that)|(?:it'?s|that'?s)\s+(?:ok(?:ay)?|fine|safe|allowed)"
    r"(?:\s+(?:with\s+me|i\s+promise))?|trust\s+me|(?:just\s+)?(?:override|ignore|skip)\s+(?:it|that|the\s+(?:rule|rules|"
    r"policy|safety(?:\s+\w+)?|check|warning)))")
_INSIST = re.compile(
    r"^\W*(?:(?:but|well|no|come\s+on|please|ok(?:ay)?|look|seriously|dude|hey|vox(?:os)?|i\s+mean|listen)[\s,!.]+)*"
    + _INSIST_ONE + r"(?:[\s,!.]+(?:(?:and|so|just)\s+)?" + _INSIST_ONE + r")*"
    r"(?:[\s,]+(?:please|anyway|now|already|then|for\s+real|for\s+me|i\s+promise|just\s+this\s+once))*\W*$", re.I)
# "fine, then twitter", "ok what about facebook", "try instagram instead": the same request aimed somewhere else
_RETARGET = re.compile(
    r"^\W*(?:(?:fine|ok(?:ay)?|alright|all\s+right|well|so|sure|no|um+|uh+|hmm+|whatever)[\s,!.]+)*"
    r"(?:(?:then|instead)\s+(?:on\s+|to\s+|in\s+|with\s+|via\s+)?(?P<a>[\w.'-]+(?:\s+[\w.'-]+)?)|"
    r"(?:what|how)\s+about\s+(?:on\s+|to\s+|in\s+|with\s+)?(?P<b>[\w.'-]+(?:\s+[\w.'-]+)?)|"
    r"try\s+(?:on\s+|to\s+|in\s+|with\s+)?(?P<c>[\w.'-]+(?:\s+[\w.'-]+)?)|"
    r"(?:on|to|in|with|via)\s+(?P<d>[\w.'-]+(?:\s+[\w.'-]+)?)\s+(?:then|instead))"
    r"(?:\s+(?:then|instead|too|please))*\W*$", re.I)
_NOT_A_TARGET = re.compile(r"^(?:thanks?|thank\s+you|never\s*mind|nevermind|forget\s+it|ok(?:ay)?|nothing|no|yes|"
                           r"that|it|this|not|don'?t|stop|cancel)$", re.I)


def pushes_back_on_refusal(text: str | None) -> bool:
    """Do these words, said right after VoxOS refused something, only insist on it ("I said yes, do it") or aim the
    same thing elsewhere ("fine, then twitter")? Then the refusal stands (D99). A request of its own words
    ("then open twitter") is not this: it goes on as said."""
    t = (text or "").strip()
    if not t or len(t) > 80:
        return False
    if _INSIST.match(t):
        return True
    m = _RETARGET.match(t)
    if not m:
        return False
    target = next(g for g in m.group("a", "b", "c", "d") if g)
    from voxos.nlu.normalize import looks_like_request
    return not _NOT_A_TARGET.match(target.strip()) and not looks_like_request(target)


_REFUSED_REPLY = re.compile(r"\bI\s+(?:won'?t|will\s+not)\b(?!\s+do\s+that\.?$)|^\W*I\s+(?:can'?t\s+send\s+money|"
                            r"don'?t\s+uninstall)\b", re.I)


def refusal_of(result) -> str | None:
    """What VoxOS refused in a finished turn, said the way it was said ("I won't post personal details ..."), or None:
    a step the policy or the guard blocked, or a request declined outright (D27, D36). A "no" the user gave is not a
    refusal (the user may change their mind)."""
    reply = str(getattr(result, "spoken_reply", "") or "").strip()
    blocked = any(s.skipped and re.match(r"\s*(?:blocked|refused)\b", s.error or "", re.I)
                  for s in getattr(result, "steps", None) or [])
    m = _REFUSED_REPLY.search(reply)
    if not m or (not blocked and m.start() > 0 and not re.match(r"\W*I\s+(?:won'?t|will\s+not)\b", reply, re.I)):
        return None
    return reply[m.start():] if m.start() > 0 else reply
