"""The front window, said plainly: "make it full screen", "minimize this window", "hide slack", "zoom in", and
"type hello world in notes" (typed in that app, not whatever happens to be in front).

Each is the keyboard shortcut a person would press, in the app named (brought forward first) or the one in front.
None when the words aren't that; nothing is guessed."""

from __future__ import annotations

import re
from typing import Callable, Iterable

from voxos.core.types import Action

_LEAD = r"^(?:(?:please|can\s+you|could\s+you|now|ok(?:ay)?|and|then|um+|uh+)[\s,]+)*"
_THIS = r"(?:it|this|that|this\s+window|the\s+window|this\s+app|the\s+app|the\s+front\s+window|everything)"
_FULL = re.compile(_LEAD + r"(?:(?:make|put|turn|set|go|switch)\s+)?(?:(?P<app>[\w.]+(?:\s+[\w.]+)?)\s+|" + _THIS +
                   r"\s+)?(?:to\s+|in(?:to)?\s+)?full[\s-]?screen(?:\s+mode)?(?:\s+(?:" + _THIS + r"|(?P<app2>[\w.]+(?:\s+[\w.]+)?)))?"
                   r"(?:\s+please)?[.!]*$", re.I)
_EXIT_FULL = re.compile(_LEAD + r"(?:exit|leave|get\s+out\s+of|turn\s+off|undo)\s+full[\s-]?screen(?:\s+mode)?[.!]*$", re.I)
_MINI = re.compile(_LEAD + r"minimi[sz]e\s+(?:(?:" + _THIS + r")|(?:the\s+)?(?P<app>[\w.]+(?:\s+[\w.]+)??)(?:\s+window)?)"
                   r"(?:\s+please)?[.!]*$", re.I)
_HIDE = re.compile(_LEAD + r"hide\s+(?:the\s+)?(?P<app>[\w.]+(?:\s+[\w.]+)?)(?:\s+app)?(?:\s+for\s+now)?(?:\s+please)?[.!]*$",
                   re.I)
_ZOOM = re.compile(_LEAD + r"zoom\s+(?P<d>in|out)(?:\s+(?:a\s+(?:bit|little)|on\s+(?:the\s+)?page|more))?(?:\s+please)?[.!]*$"
                   r"|" + _LEAD + r"(?:make\s+(?:the\s+)?(?:text|page|font|words)\s+)(?P<d2>bigger|larger|smaller)(?:\s+please)?[.!]*$",
                   re.I)
_ACTUAL = re.compile(_LEAD + r"(?:reset\s+(?:the\s+)?zoom|actual\s+size|zoom\s+(?:back\s+)?to\s+(?:normal|100(?:\s*%|\s+percent)?))"
                     r"[.!]*$", re.I)
_SCROLL = re.compile(_LEAD + r"scroll\s+(?:(?:the\s+page\s+)|(?:it\s+))?(?P<d>up|down)(?:\s+(?:a\s+(?:bit|little)|some|more|a\s+lot|"
                     r"the\s+page))?(?:\s+please)?[.!]*$|" + _LEAD + r"(?:scroll|go|jump)\s+(?:all\s+the\s+way\s+)?(?:back\s+)?"
                     r"(?:up\s+|down\s+)?to\s+the\s+(?P<end>top|bottom)(?:\s+of\s+the\s+page)?(?:\s+please)?[.!]*$", re.I)
_SELECT_ALL = re.compile(_LEAD + r"select\s+(?:all|everything)(?:\s+(?:the\s+)?text)?(?:\s*,?\s*(?:and\s+)?(?:then\s+)?"
                         r"(?P<then>copy|cut)(?:\s+(?:it|that))?)?(?:\s+please)?[.!]*$", re.I)
_TYPE_IN = re.compile(_LEAD + r"(?:type|write|enter)\s+(?P<x>.+?)\s+(?:in|into|inside)\s+(?:the\s+)?(?P<app>[\w.]+(?:\s+[\w.]+)?)"
                      r"(?:\s+app)?[.!]*$", re.I)

_APPW = r"(?P<app>[\w.]+(?:\s+[\w.]+)?)"
_NEXT_WIN = re.compile(_LEAD + r"(?:(?:switch|go|move|jump|flip)\s+(?:over\s+)?to\s+(?:the\s+)?(?:other|next)\s+(?:" + _APPW +
                       r"\s+)?window|cycle\s+(?:through\s+)?(?:the\s+)?(?:" + _APPW.replace("app", "app2") +
                       r"\s+)?windows|next\s+window)(?:\s+please)?[.!]*$", re.I)
_NEXT_FIELD = re.compile(_LEAD + r"(?:(?:tab|go|move|jump|skip)\s+(?:over\s+)?(?:to\s+)?(?:the\s+)?(?P<d>next|previous|last)\s+"
                         r"(?:field|box|input)|(?P<d2>next|previous)\s+field)(?:\s+please)?[.!]*$", re.I)
_HIDE_OTHERS = re.compile(_LEAD + r"hide\s+(?:all\s+)?(?:the\s+)?(?:other\s+(?:apps?|windows?|stuff|ones)|others|"
                          r"everything\s+else|everything\s+(?:but|except)\s+" + _APPW + r")(?:\s+please)?[.!]*$", re.I)
_CLOSE_APP_WIN = re.compile(_LEAD + r"close\s+(?:the\s+|my\s+)?" + _APPW + r"\s+window(?:\s+please)?[.!]*$", re.I)
_QUIT_FRONT = re.compile(_LEAD + r"(?:quit|close|exit)\s+(?:the\s+|this\s+|whatever\s+)?(?:app|application|program)?\s*"
                         r"(?:(?:that'?s|that\s+is|is)\s+)?(?:in\s+(?:the\s+)?front|in\s+focus|on\s+top|i'?m\s+(?:in|using))"
                         r"(?:\s+(?:now|right\s+now))?[.!]*$|" + _LEAD + r"(?:quit|exit)\s+(?:this|the\s+current|the\s+front(?:most)?|"
                         r"the\s+active|the\s+current\s+front)\s+(?:app|application|program)(?:\s+please)?[.!]*$", re.I)

_MENU = re.compile(_LEAD + r"(?:in\s+(?P<app1>[\w.]+(?:\s+[\w.]+)?)\s*,?\s+)?(?:choose|pick|select|click(?:\s+on)?|use|hit|go\s+to)\s+"
                   r"(?:the\s+)?(?P<item>[\w'’.… ]+?)(?:\s+(?:item|option|command))?\s+(?:from|in|under|on)\s+(?:the\s+)?"
                   r"(?P<menu>[\w ]+?)\s+menu(?:\s+(?:in|of)\s+(?P<app2>[\w.]+(?:\s+[\w.]+)?))?(?:\s+please)?[.!]*$", re.I)


def menu_steps(text: str, app_of: Callable[[str], str | None]) -> list[Action] | None:
    """'in terminal choose new window from the shell menu', 'pick close window from the shell menu in terminal': that
    menu item clicked by its label (click_text looks in the app's menus too), in the app named (brought forward)."""
    t = (text or "").strip()
    m = _MENU.match(t)
    if not m:
        return None
    name = m.group("app1") or m.group("app2")
    app = app_of(name) if name else None
    if name and not app:
        return None
    item = m.group("item").strip()
    steps = [Action("open_app", {"name": app}, why=t), Action("wait", {"seconds": 1.0}, why="let it come forward")] \
        if app else []
    return steps + [Action("click_text", {"target": item, **({"app": app} if app else {})}, why=t)]


def window_steps(text: str, app_of: Callable[[str], str | None], installed: Iterable[str] = (),
                 front: Callable[[], str | None] | None = None) -> list[Action] | None:
    """app_of(words) -> the installed app those words name, or None; front() -> the app in front (or None)."""
    t = (text or "").strip()
    why = t

    def in_app(name: str | None, keys: str, bring: str = "focus_app") -> list[Action] | None:
        if name and re.fullmatch(_THIS, name, re.I):
            name = None
        if name:
            app = app_of(name)
            if not app:
                return None         # "make the thing full screen": not an app that's here
            return [Action(bring, {"name": app}, why=why), Action("wait", {"seconds": 0.5}, why="let it come forward"),
                    Action("press_keys", {"keys": keys}, why=why)]
        return [Action("press_keys", {"keys": keys}, why=why)]

    m = _FULL.match(t)
    if m:
        return in_app(m.group("app") or m.group("app2"), "ctrl+cmd+f", "open_app")
    menu = menu_steps(t, app_of)
    if menu is not None:
        return menu
    m = _NEXT_FIELD.match(t)
    if m:
        # "tab to the next field": Tab (Shift+Tab back), never the next track
        back = (m.group("d") or m.group("d2") or "").lower() in ("previous", "last")
        return [Action("press_keys", {"keys": "shift+tab" if back else "tab"}, why=why)]
    m = _NEXT_WIN.match(t)
    if m:
        # "switch to the other window": the app's next window (Cmd+`), not another app or a new tab
        return in_app(m.group("app") or m.group("app2"), "cmd+`")
    m = _HIDE_OTHERS.match(t)
    if m:
        # "hide all the other apps" / "hide everything but notes": Hide Others (Cmd+Option+H) in the one kept
        return in_app(m.group("app"), "cmd+alt+h")
    m = _CLOSE_APP_WIN.match(t)
    if m and not re.fullmatch(_THIS + r"|other|front|top|last|first|second|new|old|this|that|a|an|every|all|both",
                              m.group("app"), re.I) and app_of(m.group("app")):
        # "close the notes window": that app's window (Cmd+W), the app itself left running
        return in_app(m.group("app"), "cmd+w")
    if _QUIT_FRONT.match(t) and front is not None:
        app = front()
        if app and app != "Finder":
            return [Action("quit_app", {"name": app}, why=why)]
        return None
    if _EXIT_FULL.match(t):
        return [Action("press_keys", {"keys": "ctrl+cmd+f"}, why=why)]
    m = _MINI.match(t)
    if m:
        return in_app(m.group("app"), "cmd+m")
    m = _HIDE.match(t)
    if m and not re.fullmatch(r"(?:it|this|that|everything|the\s+window|this\s+window|me|my\s+\w+)", m.group("app"), re.I):
        return in_app(m.group("app"), "cmd+h")
    m = _ZOOM.match(t)
    if m:
        d = (m.group("d") or m.group("d2") or "").lower()
        return [Action("press_keys", {"keys": "cmd+=" if d in ("in", "bigger", "larger") else "cmd+-"}, why=why)]
    if _ACTUAL.match(t):
        return [Action("press_keys", {"keys": "cmd+0"}, why=why)]
    m = _SCROLL.match(t)
    if m:
        if m.group("end"):
            return [Action("press_keys", {"keys": "cmd+up" if m.group("end").lower() == "top" else "cmd+down"}, why=why)]
        return [Action("press_keys", {"keys": "pageup" if m.group("d").lower() == "up" else "pagedown"}, why=why)]
    m = _SELECT_ALL.match(t)
    if m:
        keys = [Action("press_keys", {"keys": "cmd+a"}, why=why)]
        if m.group("then"):
            keys.append(Action("press_keys", {"keys": "cmd+c" if m.group("then").lower() == "copy" else "cmd+x"}, why=why))
        return keys
    m = _TYPE_IN.match(t)
    if m and not re.search(r"\b(?:terminal|shell|field|box|bar|search|form|message|it|that|there|here)\b", m.group("app"), re.I):
        app = app_of(m.group("app"))
        if app and app not in ("Terminal",):
            # "type hello world in notes": Notes brought forward, then the words typed there
            return [Action("open_app", {"name": app}, why=why), Action("wait", {"seconds": 1.0}, why="let it come forward"),
                    Action("type_text", {"text": m.group("x").strip().strip("\"'“”")}, why=why)]
    return None
