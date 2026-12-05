"""Do what was said, step by step, the way a person would at the keyboard.

  "open chatgpt on chrome and ask it hi how's opengrid doing"
      -> open chatgpt.com in Google Chrome, wait for it to load, type "hi how's opengrid doing", press Return
  "open notes and type groceries"          -> open Notes, wait, type "groceries" (no Return: "type" only types)
  "open claude and tell it good morning"   -> open the Claude app, wait, type, press Return

Nothing here is specific to any app or site: the target is an installed app (or a website when a browser is named
or it isn't an app), and the rest is typed into whatever opened. Live, the router wasn't sure about this shape and the
local LLM turned "ask ChatGPT" into "start a Claude Code session in a folder". So the literal steps are built here,
and every one of them still goes through the safety policy.
"""

from __future__ import annotations

import re
from typing import Iterable

from voxos.core.types import Action

BROWSERS = {"chrome": "Google Chrome", "google chrome": "Google Chrome", "safari": "Safari", "arc": "Arc",
            "firefox": "Firefox", "brave": "Brave Browser", "edge": "Microsoft Edge"}
SUBMIT = {"ask", "tell", "send", "say", "message", "enter", "submit"}   # searches already have their own handling
TYPE_ONLY = {"type", "write", "put", "paste"}

_BR = "|".join(sorted(map(re.escape, BROWSERS), key=len, reverse=True))
_VERBS = "|".join(sorted(map(re.escape, SUBMIT | TYPE_ONLY), key=len, reverse=True))
_PAT = re.compile(
    rf"^(?:please\s+)?(?:can you\s+)?(?:open|go to|pull up|launch|switch to)\s+(?P<target>.+?)"
    rf"(?:\s+(?:on|in|using|with)\s+(?P<browser>{_BR}))?"
    rf"[\s,]+(?:and\s+(?:then\s+)?|then\s+)(?P<verb>{_VERBS})\s+(?:it|them|that|there|in there|in it)?\s*"
    rf"(?P<text>.+?)[.!?]*$", re.I)


def literal_steps(text: str, installed: Iterable[str], sites: dict[str, str]) -> list[Action] | None:
    """The literal steps for 'open <target> [in <browser>] and <ask|tell|type> <words>', or None."""
    m = _PAT.match(text.strip())
    if not m:
        return None
    target = re.sub(r"^(?:the|my)\s+", "", m.group("target").strip(), flags=re.I)
    browser = BROWSERS.get((m.group("browser") or "").lower())
    words = re.sub(r"^to\s+", "", m.group("text").strip().strip('"'), flags=re.I)
    verb = m.group("verb").lower()
    if not words or not target:
        return None
    why = text.strip()
    apps = {a.lower(): a for a in installed}
    low = target.lower()
    if browser or low not in apps:
        url = sites.get(low) or (target if re.search(r"\.[a-z]{2,}$", low) else None)
        if url is None and " " not in low and re.fullmatch(r"[a-z0-9-]+", low):
            url = f"https://{low}.com"           # "open chatgpt" -> chatgpt.com: the obvious address
        if url is None:
            return None                          # not an app, not a site: let the planners work it out
        first = Action("open_url", {"url": url, **({"browser": browser} if browser else {})}, why=why)
        settle = 3.0
    else:
        first = Action("open_app", {"name": apps[low]}, why=why)
        settle = 1.5
    steps = [first, Action("wait", {"seconds": settle}, why="let it load"),
             Action("type_text", {"text": words}, why=why)]
    if verb in SUBMIT:
        steps.append(Action("press_keys", {"keys": "return"}, why="send it"))
    return steps
