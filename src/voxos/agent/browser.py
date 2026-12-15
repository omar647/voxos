"""The browser, said the way people say it: "go back", "go forward", "reload the page", "the previous page",
"switch to the second tab", "close the first one", "close the other tab", "close that tab", "open the wikipedia
result".

A tab is one of several things in the browser: closing it never quits the browser. A position ("first", "last",
"other", "next") goes to switch_tab / close_tab as the query and the backend picks the tab in the front window
(executors/tabs.py). "the first one" / "the other one" without the word "tab" means a tab only when what the
conversation touched last is a web page or the browser is in front; otherwise the other planners handle it.
"""

from __future__ import annotations

import re

from voxos.core.context import Context
from voxos.core.types import Action

BROWSER_APPS = ("Safari", "Google Chrome", "Arc", "Firefox", "Brave Browser", "Microsoft Edge", "Chromium", "Vivaldi")
_BROWSER_WORDS = {"safari": "Safari", "chrome": "Google Chrome", "google chrome": "Google Chrome", "arc": "Arc",
                  "firefox": "Firefox", "brave": "Brave Browser", "edge": "Microsoft Edge"}

_LEAD = re.compile(r"^(?:(?:ok(?:ay)?|now|so|and|then|please|can you|could you|just|alright|vox)[\s,]+)+", re.I)
_IN_BROWSER = re.compile(r"\s+(?:in|on)\s+(?:the\s+)?(?P<b>browser|safari|google chrome|chrome|arc|firefox|brave|edge)$",
                         re.I)
_POS = (r"(?P<pos>first|1st|second|2nd|third|3rd|fourth|4th|fifth|5th|sixth|seventh|eighth|ninth|tenth|last|final|"
        r"second to last|second last|other|next|previous|prior|this|that|current|same|leftmost|rightmost|newest|"
        r"latest)")

_BACK = re.compile(
    r"^(?:(?:go|navigate|head|take me|step)\s+back(?:\s+(?:a|one)\s+page)?|back(?:\s+(?:a|one)\s+page)?|"
    r"(?:go|take me|navigate)\s+(?:back\s+)?to\s+the\s+(?:previous|last|prior)\s+page|(?:the\s+)?previous\s+page|"
    r"(?:hit|press|click|tap)\s+(?:the\s+)?back(?:\s+button)?)" + r"$", re.I)
_FORWARD = re.compile(
    r"^(?:(?:go|navigate|head|step)\s+forwards?(?:\s+(?:a|one)\s+page)?|forwards?(?:\s+(?:a|one)\s+page)?|"
    r"(?:hit|press|click|tap)\s+(?:the\s+)?forward(?:\s+button)?)" + r"$", re.I)
_RELOAD = re.compile(
    r"^(?:reload|refresh)(?:\s+(?:the|this|that)\s+(?:page|tab|site|website|web\s?page))?(?:\s+(?:it|again))?$|"
    # "give this page a refresh", "do a quick reload", "hit refresh"
    r"^(?:give|do)\s+(?:(?:the|this|that)\s+(?:page|tab|site|website|web\s?page)\s+|it\s+)?an?\s+(?:quick\s+)?(?:refresh|reload)$|"
    r"^(?:hit|press|click|tap)\s+(?:the\s+)?(?:refresh|reload)(?:\s+button)?$", re.I)
_SWITCH = re.compile(
    r"^(?:switch|go|change|move|jump|flip|get|take me)\s+(?:back\s+)?(?:over\s+)?to\s+(?:the\s+)?"
    rf"(?:{_POS}|(?P<name>[\w .'-]+?))\s+tab" + r"$|"
    rf"^(?:show|open|pick|select)\s+(?:me\s+)?(?:the\s+)?{_POS.replace('pos', 'pos2')}\s+tab" + "$|"
    r"^(?:tab|go to tab|switch to tab)\s+(?P<num>\d|one|two|three|four|five|six|seven|eight|nine)$", re.I)
_CLOSE = re.compile(
    r"^(?:close|shut|get rid of|kill|close out|x out)\s+(?:out\s+)?(?:of\s+)?(?:the\s+)?"
    rf"{_POS}\s+(?P<noun>tab|one)$|"
    r"^(?:close|shut|close out)\s+tab\s+(?P<num>\d|one|two|three|four|five|six|seven|eight|nine)$", re.I)
_CLOSE_NAMED = re.compile(r"^(?:close|shut|get rid of|close out)\s+(?:the\s+|my\s+)?(?P<name>[\w .'-]+?)\s+tab$", re.I)
_REL = re.compile(r"^(?:(?:switch|go|move|jump|flip|get|take\s+me)\s+(?:back\s+)?(?:over\s+)?to\s+|show\s+me\s+|"
                  r"(?P<close>close|shut|kill|get\s+rid\s+of)\s+)(?:the\s+)?(?:tab|one)\s+(?P<rel>before|after|to\s+the\s+"
                  r"(?:left|right)\s+of)\s+(?:this|that|the\s+current)(?:\s+(?:one|tab))?$", re.I)
# "now the one on the far right", "and the last one" right after a tab was switched to: the next tab said
_BARE_POS = re.compile(r"^(?:(?:and|now|then)\s+)*(?:the\s+)?(?:(?:one|tab)\s+(?P<a>on\s+the\s+(?:far\s+)?(?:left|right)|"
                       r"in\s+the\s+middle)|(?P<b>first|second|third|fourth|fifth|last|middle|leftmost|rightmost)\s+"
                       r"(?:one|tab))$", re.I)
_WIN_WITH = re.compile(r"^(?:bring\s+up|show(?:\s+me)?|switch\s+to|go\s+to|pull\s+up|focus|get)\s+(?:the\s+)?(?:safari|chrome|"
                       r"google\s+chrome|firefox|arc|brave|edge|browser)\s+(?:window|tab)\s+(?:with|that\s+has|showing|"
                       r"that'?s\s+on|on)\s+(?:the\s+)?(?P<name>[\w.' -]+?)(?:\s+(?:on\s+it|in\s+it|open))?$", re.I)
_CLOSE_WIN_WITH = re.compile(r"^(?:close|shut|kill|get\s+rid\s+of)\s+(?:the\s+)?(?:safari|chrome|google\s+chrome|firefox|arc|brave|"
                             r"edge|browser)\s+(?:window|tab)\s+(?:with|that\s+has|showing|called|named|titled|that'?s\s+on|on|"
                             r"for)\s+(?:the\s+)?(?P<name>[\w.' -]+?)(?:\s+(?:on\s+it|in\s+it|open))?$", re.I)
_GO_NAMED_ONE = re.compile(r"^(?:go|switch|jump|flip|take\s+me)\s+(?:back\s+)?(?:over\s+)?to\s+(?:the\s+)?"
                           r"(?P<name>[\w.'-]+)\s+one$", re.I)
_NOT_NAMES = {"first", "second", "third", "fourth", "fifth", "last", "middle", "left", "right", "next", "previous",
              "other", "new", "same", "this", "that", "old", "next", "final", "top", "bottom", "original", "latest"}
_POS_ONE = re.compile(r"^(?:take\s+me|go|switch|jump|flip|get\s+me)\s+(?:back\s+)?(?:over\s+)?to\s+(?:the\s+)?"
                      r"(?P<pos>first|second|third|fourth|fifth|last|middle|left|right)\s+one$", re.I)
# "close the one on the left", "the right one", "the middle tab": a tab by where it is in the tab bar
_SIDE = re.compile(r"^(?P<v>close|shut|get rid of|kill|switch\s+to|go\s+to|go\s+back\s+to|take\s+me\s+to|show\s+me|"
                   r"pick|select)\s+(?:the\s+)?(?:(?:one|tab)\s+(?P<a>on\s+the\s+(?:far\s+)?(?:left|right)|in\s+the\s+"
                   r"middle)|(?P<b>left|right|middle|leftmost|rightmost|left-?hand|right-?hand)(?:\s*most)?\s+(?:one|tab))$",
                   re.I)
_CLOSE_ONE = re.compile(r"^(?:(?:close|shut|get rid of|kill)\s+(?:the\s+)?(?P<n1>[\w.'-]+)\s+one(?:\s+too)?|"
                        r"(?P<cont>(?:the\s+)?(?P<n2>[\w.'-]+)\s+one\s+too))$", re.I)
_RESULT = re.compile(
    r"^(?:open|click(?:\s+on)?|tap(?:\s+on)?|go\s+to|pick|choose|select)\s+(?:the\s+)?(?P<name>[\w .'-]+?)\s+"
    r"(?:search\s+)?(?:result|link)$", re.I)


def _clean(text: str) -> str:
    t = re.sub(r"[.!?]+$", "", text.strip())
    t = _LEAD.sub("", t).strip(" ,")
    return re.sub(r"\s+", " ", t)


def browser_in_use(ctx: Context | None) -> bool:
    """The conversation is on a web page: the newest thing it touched is a URL or search, or a browser is in front."""
    if ctx is None:
        return False
    if getattr(ctx, "on_tabs", False) or ctx.frontmost in BROWSER_APPS:
        return True
    top = next((e for e in reversed(ctx.entities) if e.kind in ("app", "url", "file", "folder", "terminal", "note",
                                                                 "query")), None)
    return top is not None and (top.kind in ("url", "query") or (top.kind == "app" and top.value in BROWSER_APPS))


_JOIN = re.compile(r"\s*,?\s*\b(?:and then|and|then)\b\s*|\s*,\s*", re.I)


def browser_steps(text: str, ctx: Context | None = None) -> list[Action] | None:
    """The browser steps for one clause, or None when it isn't about the browser's pages or tabs. Joined parts that
    are all browser steps ("switch to the second tab and reload it") are each done, in order."""
    one = _browser_step(text, ctx)
    if one is not None:
        return one
    parts = [p for p in _JOIN.split(text.strip()) if p and p.strip()]
    if len(parts) < 2:
        return None
    out: list[Action] = []
    for p in parts:
        acts = _browser_step(p, ctx)
        if acts is None:
            return None
        out += acts
    return out


def _browser_step(text: str, ctx: Context | None) -> list[Action] | None:
    t = _clean(text)
    named = _IN_BROWSER.search(t)
    b = named.group("b").lower() if named else ""
    if named:
        t = t[: named.start()].strip()
    if not t:
        return None
    why = text.strip()
    in_use = browser_in_use(ctx) or bool(named)

    def app_of(_m=None) -> dict:
        return {"app": _BROWSER_WORDS[b]} if b in _BROWSER_WORDS else {}

    m = _BACK.match(t)
    if m:
        bare = not re.search(r"\b(?:page|button)\b", t, re.I)
        if bare and not in_use:
            return None                    # "go back" after opening an app: back to where they were, not a page
        return [Action("browser_nav", {"action": "back", **app_of(m)}, why=why)]
    m = _FORWARD.match(t)
    if m:
        bare = not re.search(r"\b(?:page|button)\b", t, re.I)
        if bare and not in_use:
            return None
        return [Action("browser_nav", {"action": "forward", **app_of(m)}, why=why)]
    m = _RELOAD.match(t)
    if m:
        bare = not re.search(r"\b(?:page|tab|site|website|webpage|web page)\b", t, re.I)
        if bare and not in_use:
            return None                    # "refresh" in Finder or an editor isn't the browser's
        return [Action("browser_nav", {"action": "reload", **app_of(m)}, why=why)]
    m = _SWITCH.match(t)
    if m:
        pos = m.group("pos") or m.group("pos2")
        if m.group("num"):
            return [Action("switch_tab", {"query": f"tab {m.group('num')}"}, why=why)]
        if pos:
            return [Action("switch_tab", {"query": pos.lower()}, why=why)]
        name = re.sub(r"^(?:the|my)\s+", "", (m.group("name") or "").strip(), flags=re.I)
        if re.search(r"\b(?:and|then)\s+\w", name, re.I):
            return None                    # "go back to the browser and open youtube.com in a new tab": two requests
        if name and name.lower() not in ("new", "a new", "another", "a"):
            return [Action("switch_tab", {"query": name}, why=why)]
        return None
    m = _CLOSE_NAMED.match(t)
    if m and not _CLOSE.match(t):
        name = m.group("name").strip()
        if name.lower() not in ("new", "current", "open", "active", "same", "whole", "this", "that", "the", "a", "my"):
            return [Action("close_tab", {"query": name, **app_of(m)}, why=why)]   # "close the youtube tab"
    m = _CLOSE.match(t)
    if m:
        if m.group("num"):
            return [Action("close_tab", {"query": f"tab {m.group('num')}"}, why=why)]
        pos, noun = m.group("pos").lower(), m.group("noun").lower()
        if noun == "one" and not in_use:
            return None                    # "close the other one" after two apps: an app, not a tab
        if pos in ("this", "that", "current", "same"):
            return [Action("close_tab", {**app_of(m)}, why=why)]
        return [Action("close_tab", {"query": pos, **app_of(m)}, why=why)]
    m = _SIDE.match(t)
    if m and (in_use or re.search(r"\btab\b", t, re.I)):
        side = (m.group("a") or m.group("b")).lower()
        q = "middle" if "middle" in side else "left" if "left" in side else "right"
        tool = "close_tab" if m.group("v").lower() in ("close", "shut", "get rid of", "kill") else "switch_tab"
        return [Action(tool, {"query": q, **(app_of(m) if tool == "close_tab" else {})}, why=why)]
    m = _REL.match(t)
    if m:
        rel = m.group("rel").lower()
        q = "previous" if rel == "before" or "left" in rel else "next"
        if m.group("close"):
            return None                     # closing the one next to it: the planner reads the tabs
        return [Action("switch_tab", {"query": q}, why=why)]
    m = _BARE_POS.match(t)
    last = list(getattr(ctx, "last_actions", None) or [])
    if m and last and last[-1].tool == "switch_tab":
        side = (m.group("a") or m.group("b")).lower()
        q = "middle" if "middle" in side else "left" if "left" in side else "right" if "right" in side else side
        return [Action("switch_tab", {"query": q}, why=why)]
    m = _CLOSE_WIN_WITH.match(t)
    if m:
        # "close the safari window called github": that page's tab, not the browser
        return [Action("close_tab", {"query": m.group("name").strip()}, why=why)]
    m = _WIN_WITH.match(t)
    if m:
        # "bring up the safari window with youtube": the tab showing it, in that browser
        return [Action("switch_tab", {"query": m.group("name").strip()}, why=why)]
    m = _GO_NAMED_ONE.match(t)
    if m and in_use and m.group("name").lower() not in _NOT_NAMES:
        return [Action("switch_tab", {"query": m.group("name").strip()}, why=why)]   # "go to the reddit one"
    m = _POS_ONE.match(t)
    if m and in_use:
        return [Action("switch_tab", {"query": m.group("pos").lower()}, why=why)]   # "take me to the third one"
    m = _CLOSE_ONE.match(t)
    if m and in_use:
        name = (m.group("n1") or m.group("n2")).strip()
        last = list(getattr(ctx, "last_actions", None) or [])
        if m.group("cont") and not (last and last[-1].tool == "close_tab"):
            return None                    # "and the python one too" goes on from closing a tab only
        if name.lower() not in ("new", "current", "open", "active", "same", "whole", "this", "that", "other",
                                "first", "second", "third", "last", "next", "previous"):
            return [Action("close_tab", {"query": name, **app_of(m)}, why=why)]   # "close the youtube one"
    m = _RESULT.match(t)
    if m and in_use:
        name = m.group("name").strip()
        if name.lower() in ("first", "top", "second", "third", "last", "next"):
            return None                    # "the first result": a position on the page, the LLM reads it
        return [Action("click_text", {"target": name}, why=why)]
    return None
