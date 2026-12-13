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


_SIDE = r"(?:left|right|top|bottom)"
_TILE = re.compile(_LEAD + r"(?:move|put|snap|tile|drag|send|push)\s+(?:(?:" + _THIS + r")|(?:the\s+)?(?P<app>[\w.]+(?:\s+[\w.]+)??)"
                   r"(?:\s+window)?)\s+(?:to|on|over\s+to|onto)\s+the\s+(?:(?P<side>" + _SIDE + r")(?:\s+(?:half|side))?"
                   r"(?:\s+of\s+the\s+screen)?|(?P<side2>" + _SIDE + r")\s+of\s+the\s+screen)(?:\s+please)?[.!]*$|" + _LEAD +
                   r"(?:tile|snap)\s+(?:(?:" + _THIS + r")|(?:the\s+)?(?P<app_x>[\w.]+))\s+(?P<side_x>" + _SIDE + r")[.!]*$", re.I)
_SIDE_BY_SIDE = re.compile(_LEAD + r"(?:put|place|show|arrange|tile|open)\s+(?:the\s+)?(?P<a>[\w.]+(?:\s+[\w.]+)?)\s+and\s+"
                           r"(?:the\s+)?(?P<b>[\w.]+(?:\s+[\w.]+)?)\s+(?:side\s+by\s+side|next\s+to\s+each\s+other|"
                           r"in\s+split\s+(?:screen|view))(?:\s+please)?[.!]*$", re.I)
_COUNT = {"twice": 2, "two": 2, "2": 2, "three": 3, "3": 3, "thrice": 3, "four": 4, "4": 4, "five": 5, "5": 5}
_TIMES = re.compile(_LEAD + r"(?:hit|press|tap|push)\s+(?:the\s+)?(?P<k>enter|return|tab|space(?:\s*bar)?|escape|esc|delete|"
                    r"backspace|down(?:\s+arrow)?|up(?:\s+arrow)?|left(?:\s+arrow)?|right(?:\s+arrow)?)(?:\s+key)?\s+"
                    r"(?P<n>twice|thrice|(?:two|three|four|five|[2-5])\s+times)(?:\s+please)?[.!]*$", re.I)
_SPOTLIGHT = re.compile(_LEAD + r"(?:open|bring\s+up|pull\s+up|show|launch|start|use)\s+(?:the\s+)?spotlight(?:\s+search)?"
                        r"(?:\s*,?\s+(?:and\s+)?(?:then\s+)?(?:search\s+(?:for\s+)?|look\s+(?:for|up)\s+|type\s+(?:in\s+)?|find\s+)"
                        r"(?P<x>.+?))?[.!]*$", re.I)
_DOCK = re.compile(_LEAD + r"(?:click|tap|press|hit|open|launch|select)\s+(?:on\s+)?(?:the\s+)?(?P<app>[\w.]+(?:\s+[\w.]+)??)"
                   r"(?:\s+(?:icon|app))?\s+(?:in|on|from)\s+(?:the\s+|my\s+)?dock[.!]*$", re.I)
_UI_ASK = re.compile(_LEAD + r"(?:what|which)\s+(?:buttons?|menus?|menu\s+items?|options?|controls?|links?|fields?|"
                     r"items?)\s+(?:are|is|do\s+(?:i|you)\s+(?:have|see)|(?:does|do)\s+(?:this|the|that)\s+(?:form|page|window|"
                     r"dialog|app|site)\s+have)\s*(?:there|showing|available|"
                     r"visible|on\s+(?:the\s+)?screen|open)?\s*(?:(?:in|on)\s+(?:the\s+)?(?P<app>[\w.]+(?:\s+[\w.]+)??)"
                     r"(?:\s+(?:app|window))?)?(?:\s+(?:right\s+)?now)?\s*\??$", re.I)


# Finder's View menu: "view as list", "switch to column view", "sort the files by date modified", "new finder window"
_IN_FINDER = r"(?:\s*(?:in|on)\s+(?:the\s+)?finder(?:\s+window)?)"
_FVIEW = re.compile(_LEAD + r"(?:in\s+(?:the\s+)?finder\s*,?\s*)?(?:(?:view|show|see|display|switch|change|go|put|set)\s+"
                    r"(?:it\s+|them\s+|the\s+files\s+|everything\s+|this\s+(?:folder\s+)?)?(?:to\s+|as\s+(?:an?\s+)?|in\s+|by\s+)?"
                    r"(?:the\s+)?)?(?P<v>icons?|list|columns?|gallery)(?:\s+view)?" + _IN_FINDER + r"?[.!]*$", re.I)
_FSORT = re.compile(_LEAD + r"(?:in\s+(?:the\s+)?finder\s*,?\s*)?(?:sort|order|arrange)\s+(?:the\s+|my\s+)?(?:files\s+|folder\s+|"
                    r"everything\s+|them\s+|it\s+|this\s+(?:folder\s+)?)?by\s+(?:the\s+)?(?P<k>name|kind|type|date\s+last\s+opened|"
                    r"last\s+opened|date\s+added|date\s+modified|last\s+modified|modified|date|size|tags?)" + _IN_FINDER +
                    r"?[.!]*$", re.I)
_FNEW = re.compile(_LEAD + r"(?:open\s+)?(?:a\s+)?new\s+finder\s+window[.!]*$", re.I)
_VIEW_KEY = {"icon": "cmd+1", "list": "cmd+2", "column": "cmd+3", "gallery": "cmd+4"}
_SORT_KEY = {"name": "1", "kind": "2", "type": "2", "date last opened": "3", "last opened": "3", "date added": "4",
             "date modified": "5", "last modified": "5", "modified": "5", "date": "5", "size": "6", "tag": "7"}


def _finder_steps(t: str, front: Callable[[], str | None] | None, why: str) -> list[Action] | None:
    said = bool(re.search(r"\bfinder\b", t, re.I))
    if _FNEW.match(t):
        return [Action("open_app", {"name": "Finder"}, why=why), Action("wait", {"seconds": 0.5}, why="let it come forward"),
                Action("press_keys", {"keys": "cmd+n"}, why=why)]
    m = _FVIEW.match(t)
    k = None
    if m:
        k = _VIEW_KEY[m.group("v").lower().rstrip("s")]
    else:
        m = _FSORT.match(t)
        if m:
            k = "ctrl+option+cmd+" + _SORT_KEY[re.sub(r"\s+", " ", m.group("k").lower()).rstrip("s")]
    if k is None:
        return None
    if not said and (front() if front else None) != "Finder":
        return None                     # "sort by date" in Mail or a spreadsheet is that app's own
    steps = [] if not said else [Action("open_app", {"name": "Finder"}, why=why),
                                 Action("wait", {"seconds": 0.5}, why="let it come forward")]
    return steps + [Action("press_keys", {"keys": k}, why=why)]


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

    if _EXIT_FULL.match(t):
        return [Action("press_keys", {"keys": "ctrl+cmd+f"}, why=why)]     # (before _FULL: "exit" isn't an app)
    m = _FULL.match(t)
    if m:
        return in_app(m.group("app") or m.group("app2"), "ctrl+cmd+f", "open_app")
    m = _TILE.match(t)
    if m:
        # "move this window to the left half", "put safari on the right": macOS's own tiling (Globe+Ctrl+arrow)
        side = (m.group("side") or m.group("side2") or m.group("side_x") or "").lower()
        keys = {"left": "fn+ctrl+left", "right": "fn+ctrl+right", "top": "fn+ctrl+up", "bottom": "fn+ctrl+down"}.get(
            side, "fn+ctrl+f")
        return in_app(m.group("app") or m.group("app_x"), keys, "open_app")
    m = _SIDE_BY_SIDE.match(t)
    if m and app_of(m.group("a")) and app_of(m.group("b")) and app_of(m.group("a")) != app_of(m.group("b")):
        # "put safari and notes side by side": the first on the left half, the second on the right
        out: list[Action] = []
        for name, keys in ((m.group("a"), "fn+ctrl+left"), (m.group("b"), "fn+ctrl+right")):
            out += [Action("open_app", {"name": app_of(name)}, why=why),
                    Action("wait", {"seconds": 0.5}, why="let it come forward"),
                    Action("press_keys", {"keys": keys}, why=why)]
        return out
    m = _TIMES.match(t)
    if m:
        # "hit enter twice", "press tab three times": that key, that many times
        from voxos.nlu.normalize import normalize_keys
        n = _COUNT.get(m.group("n").split()[0].lower())
        key = normalize_keys(re.sub(r"\s*bar$", "", m.group("k").strip(), flags=re.I))
        if n and key:
            return [Action("press_keys", {"keys": key}, why=why) for _ in range(n)]
    fv = _finder_steps(t, front, why)
    if fv is not None:
        return fv
    m = _SPOTLIGHT.match(t)
    if m:
        # "open spotlight and search for budget": Spotlight (Cmd+Space), and the words typed in it
        steps = [Action("press_keys", {"keys": "cmd+space"}, why=why)]
        if m.group("x"):
            steps += [Action("wait", {"seconds": 0.5}, why="let Spotlight open"),
                      Action("type_text", {"text": m.group("x").strip(" \"'")}, why=why)]
        return steps
    m = _DOCK.match(t)
    if m and app_of(m.group("app")):
        # "click calendar in the dock": clicking an app's icon in the Dock opens it (or brings it forward)
        return [Action("open_app", {"name": app_of(m.group("app"))}, why=why)]
    m = _UI_ASK.match(t)
    if m:
        # "what buttons are there in mail": that app's controls, read out (it is opened / brought forward first)
        name = m.group("app")
        app = app_of(name) if name and not re.fullmatch(r"screen|(?:the\s+)?page|here", name, re.I) else None
        if name and not app and not re.fullmatch(r"screen|(?:the\s+)?page|here", name, re.I):
            return None
        app = app or (front() if front else None)
        if not app:
            return [Action("look", {"question": t}, why=why)]
        return [Action("open_app", {"name": app}, why=why), Action("wait", {"seconds": 0.5}, why="let it come forward"),
                Action("read_ui", {"app": app}, why=why)]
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
    if re.match(_LEAD + r"minimi[sz]e\s+(?:everything|all\s+(?:of\s+)?(?:my\s+|the\s+)?(?:open\s+)?windows)(?:\s+please)?[.!]*$", t, re.I):
        return [Action("press_keys", {"keys": "cmd+option+m"}, why=why)]   # every window of the app, not one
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
