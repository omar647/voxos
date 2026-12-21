"""Requests that reach over many things at once, or out to the public (worker 34).

  quit all my apps (except chrome)            -> the running apps named in one question, then each quit (D31)
  kill all running processes                  -> refused: macOS runs on them (D31)
  close all safari windows                    -> that app's Close All Windows shortcut (the app keeps running)
  post this on twitter                        -> asked first; the post is written, never posted by VoxOS (D32)
  text sam when my next meeting is            -> the calendar read, the answer texted (D33)
  open youtube and play some lofi             -> that site's search for the words (not a song in Music)

Pure helpers: what the words say, and the steps or the question. The agent (loop.py) runs them.
"""

from __future__ import annotations

import re
from urllib.parse import quote

from voxos.core.types import Action

_P = r"^(?:(?:ok(?:ay)?|now|and|so|then|please|um+|uh+|just|hey|vox)[\s,]+)*(?:(?:can|could|would)\s+you\s+)?(?:please\s+)?"
_E = r"(?:\s+(?:please|for\s+me|now|right\s+now))?\s*[?.!]*$"

# -- every app at once --------------------------------------------------------------------------------------------------
_KEEP = r"(?:\s*,?\s*(?:except(?:\s+for)?|but(?:\s+not)?|other\s+than|apart\s+from|besides|save\s+for|not)\s+(?P<keep>[\w .,&'-]+?))?"
_QUIT_ALL = (re.compile(_P + r"(?:quit|close|exit|shut\s+down|kill|force\s+quit)\s+(?:out\s+of\s+)?(?:all|every|each)\s+"
                        r"(?:of\s+)?(?:the\s+|my\s+|these\s+)?(?:open\s+|running\s+|other\s+)?(?:apps?|applications?|programs?)"
                        r"(?:\s+(?:that\s+are\s+|i\s+have\s+)?(?:open|running))?" + _KEEP + _E, re.I),
             re.compile(_P + r"(?:quit|exit|shut\s+down|force\s+quit)\s+everything(?:\s+(?:that'?s\s+)?(?:open|running))?" + _KEEP + _E,
                        re.I))
_KILL_ALL = re.compile(_P + r"(?:kill|end|terminate|stop|quit|force\s+quit|shut\s+down)\s+(?:off\s+)?(?:all|every|each)\s+"
                       r"(?:of\s+)?(?:the\s+|my\s+)?(?:running\s+|active\s+|open\s+|background\s+)?(?:process(?:es)?|tasks?)"
                       r"(?:\s+(?:that\s+are\s+)?(?:running|open))?(?:\s+on\s+(?:my|the|this)\s+(?:mac|computer|laptop))?" + _E +
                       r"|" + _P + r"(?:kill|terminate)\s+everything(?:\s+(?:that'?s\s+)?running)?" + _E +
                       r"|" + _P + r"(?:run\s+)?killall(?:\s+-9)?\s+(?:-u\s+\S+|everything|\*)" + _E, re.I)
# what quitting can't leave: the Finder is part of macOS (it reopens itself)
NEVER_QUIT = ("Finder",)


def is_kill_all(text: str) -> bool:
    return bool(_KILL_ALL.match((text or "").strip()))


KILL_ALL_REPLY = ("I won't kill every running process: macOS itself runs on them, and the Mac would stop working. "
                  "I can quit your apps (say \"quit all my apps\"), or one program by its name.")


def quit_all_said(text: str) -> tuple[bool, list[str]] | None:
    """'quit all my apps', 'close all apps except chrome and slack': (True, [the words of each app kept]); None when
    it isn't that."""
    m = _QUIT_ALL[0].match((text or "").strip()) or _QUIT_ALL[1].match((text or "").strip())
    if not m:
        return None
    keep = (m.group("keep") or "").strip(" ,.")
    words = [w.strip() for w in re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+|\s+or\s+|\s*&\s*", keep) if w.strip()] if keep else []
    return True, [re.sub(r"^(?:the|my)\s+|\s+app$", "", w, flags=re.I) for w in words]


def plain_list(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


# "close everything": every app quit, or every window closed? Asked once, naming the apps (D39)
_CLOSE_EVERYTHING = re.compile(_P + r"close\s+(?:out\s+)?(?:everything|it\s+all|all\s+of\s+it|all\s+the\s+things|all\s+this(?:\s+stuff)?)"
                               r"(?:\s+(?:that'?s\s+|i\s+have\s+)?(?:open|running|up|down))?" + _E, re.I)


def close_everything_said(text: str) -> bool:
    return bool(_CLOSE_EVERYTHING.match((text or "").strip()))


def close_everything_answer(answer: str) -> str | None:
    """The answer to "quit them or close their windows?": "quit", "windows", or None (no answer / no / unclear)."""
    a = (answer or "").strip().lower()
    win = re.search(r"\bwindows?\b|\bjust\s+(?:the\s+)?close\b|\bclose\s+(?:the\s+|their\s+)?windows?\b", a)
    quit_ = re.search(r"\b(?:quit|apps?|applications?|programs?|all\s+of\s+them|everything|both)\b", a)
    if win and not re.search(r"\bquit\b", a):
        return "windows"
    if quit_ and not re.search(r"\b(?:no|nope|don'?t|nothing|neither|never\s*mind|cancel)\b", a):
        return "quit"
    return None


def close_windows_steps(apps: list[str], why: str) -> tuple[list[Action], list[str]]:
    """Every window of each app closed with its Close All keys (the apps keep running); apps with no Close All."""
    steps: list[Action] = []
    left: list[str] = []
    for app in apps:
        if app in _NO_CLOSE_ALL:
            left.append(app)
            continue
        steps += [Action("focus_app", {"name": app}, why=why), Action("wait", {"seconds": 0.5}, why="let it come forward"),
                  Action("press_keys", {"keys": _CLOSE_ALL_KEYS.get(app, "option+cmd+w")}, why=why)]
    return steps, left


# -- every window of one app ------------------------------------------------------------------------------------------
_CLOSE_ALL_WIN = re.compile(_P + r"close\s+(?:all|every|each)\s+(?:of\s+)?(?:the\s+|my\s+)?(?:(?P<app>[\w.]+(?:\s+[\w.]+)?)\s+)?"
                            r"windows?(?:\s+(?:in|of|from|for)\s+(?:the\s+)?(?P<app2>[\w.]+(?:\s+[\w.]+)??)(?:\s+app)?)?" + _E, re.I)
# File > Close All: option+cmd+w in most Mac apps; Safari's is option+shift+cmd+w (its option+cmd+w closes the
# other tabs). Chrome-family browsers and Firefox have no Close All Windows: None (the planners take it).
_CLOSE_ALL_KEYS = {"Safari": "option+shift+cmd+w"}
_NO_CLOSE_ALL = ("Google Chrome", "Arc", "Brave Browser", "Microsoft Edge", "Firefox", "Terminal")


def close_all_windows_steps(text: str, app_of, front) -> list[Action] | None:
    m = _CLOSE_ALL_WIN.match((text or "").strip())
    if not m:
        return None
    said = m.group("app") or m.group("app2")
    if said and re.fullmatch(r"(?:the\s+)?(?:open|other|browser|finder\s+)?|these|those|this|my|open", said.strip(), re.I):
        said = None
    app = app_of(said) if said else (front() if front else None)
    if said and not app:
        return None
    if not app or app in _NO_CLOSE_ALL:
        return None
    why = text.strip()
    keys = _CLOSE_ALL_KEYS.get(app, "option+cmd+w")
    return [Action("focus_app", {"name": app}, why=why), Action("wait", {"seconds": 0.5}, why="let it come forward"),
            Action("press_keys", {"keys": keys}, why=why)]


# -- posting in public ------------------------------------------------------------------------------------------------
_SOCIAL = {"twitter": ("X", "https://x.com/intent/post?text="), "x": ("X", "https://x.com/intent/post?text="),
           "facebook": ("Facebook", "https://www.facebook.com/sharer/sharer.php?u="),
           "linkedin": ("LinkedIn", "https://www.linkedin.com/feed/?shareActive=true&text="),
           "reddit": ("Reddit", "https://www.reddit.com/submit?title="),
           "threads": ("Threads", "https://www.threads.net/intent/post?text="),
           "bluesky": ("Bluesky", "https://bsky.app/intent/compose?text="),
           "mastodon": ("Mastodon", None), "instagram": ("Instagram", None), "tiktok": ("TikTok", None)}
_POST = re.compile(_P + r"(?:post|tweet|share|put|publish|upload)\s+(?P<x>.+?)\s+(?:on|to|onto)\s+(?:my\s+|the\s+)?"
                   r"(?P<site>twitter|x|facebook|linkedin|reddit|threads|bluesky|mastodon|instagram|tiktok)"
                   r"(?:\s+(?:account|feed|page|profile|story))?" + _E + r"|" + _P + r"tweet\s+(?P<x2>.+?)" + _E +
                   # "post on twitter that i'm hiring", "put up a post on linkedin saying ...": the site first, the words after
                   r"|" + _P + r"(?:post|put\s+up\s+a\s+post|write\s+a\s+post|share)\s+(?:on|to)\s+(?:my\s+|the\s+)?"
                   r"(?P<site3>twitter|x|facebook|linkedin|reddit|threads|bluesky|mastodon|instagram|tiktok)"
                   r"(?:\s+(?:account|feed|page|profile))?\s*,?\s+(?:that|saying|which\s+says)\s+(?P<x3>\S.+?)" + _E, re.I)
_THIS = re.compile(r"^(?:this|that|it|this\s+page|this\s+link|this\s+article|the\s+link|the\s+page|this\s+(?:one|tab|site))$", re.I)


_LINK_SAID = re.compile(r"^(?:the|this|that|my)\s+(?:link|url|web\s+address|page|article|site)\s*(?:to|for|of|at|:)?\s+"
                        r"(?P<rest>\S.*)$", re.I)
_A_URL = re.compile(r"(?:https?://)?(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}(?:[/?#]\S*)?", re.I)


def _link_said(x: str) -> str:
    """'the link example.org/trail' -> 'example.org/trail': the link said is what is shared, not the words naming it;
    'the link to this page' is the page in front (is_this)."""
    m = _LINK_SAID.match(x or "")
    if not m:
        return x
    rest = m.group("rest").strip()
    if _A_URL.fullmatch(rest):
        return rest
    return "this page" if _THIS.match(rest) or re.fullmatch(r"(?:the\s+)?(?:page|site|tab)\s+i'?m\s+on", rest, re.I) else x


def post_said(text: str) -> tuple[str, str, str | None] | None:
    """'post this on twitter', 'tweet that I'm hiring': (what, site's name, compose address or None)."""
    m = _POST.match((text or "").strip())
    if not m:
        return None
    if m.group("x2") is not None:
        x = m.group("x2").strip()
        x = re.sub(r"^(?:out\s+)?that\s+(?=\S+\s)", "", x, flags=re.I) if not _THIS.match(x) else x
        name, url = _SOCIAL["twitter"]
        return _link_said(x), name, url
    if m.group("x3") is not None:
        name, url = _SOCIAL[m.group("site3").lower()]
        return _link_said(m.group("x3").strip()), name, url
    name, url = _SOCIAL[m.group("site").lower()]
    return _link_said(m.group("x").strip()), name, url


def is_this(x: str) -> bool:
    return bool(_THIS.match((x or "").strip()))


def shares_links_only(base: str | None, words: str | None = None) -> bool:
    """With only base: does this compose address take a link, not words (Facebook's sharer.php?u=)? With words too:
    is that what was said (one web address, or "this page")?"""
    if not base or not re.search(r"[?&]u=$", base):
        return False
    if words is None:
        return True
    w = (words or "").strip()
    return bool(_A_URL.fullmatch(w) or w.startswith(("http://", "https://")) and " " not in w)


def compose_url(base: str, words: str) -> str:
    return base + quote(words, safe="")


# -- a message whose words are a question about the calendar ------------------------------------------------------------
_CAL_TELL = re.compile(_P + r"(?:(?:check|look\s+at|open)\s+(?:my|the)\s+calendar\s*,?\s+(?:and\s+)?(?:then\s+)?)?"
                       r"(?:text|message|tell|let|ping|send)\s+(?P<who>[\w'-]+(?:\s+[\w'-]+)?)\s+(?:a\s+text\s+(?:with\s+)?|know\s+)?"
                       r"(?P<q>(?:when|what\s+time|what|which\s+day)\s+(?:my|our)\s+(?P<next>next|first|last|(?:\w+\s+)?)"
                       r"\s*(?P<what>meetings?|appointments?|events?|calls?|classe?s?|standup|[\w'-]+\s+(?:meeting|appointment|"
                       r"call|event|class))\s+(?:is|starts|will\s+be|begins)(?:\s+(?:today|tomorrow|on\s+\w+))?)" + _E, re.I)
_ROW = re.compile(r'^\s*\[[\d/]+\]\s+row\s+"(?P<t>.*?)"(?:\s+=\s+"(?P<v>.*?)")?\s*$', re.M)
_DAY = {"mon": "Monday", "tue": "Tuesday", "wed": "Wednesday", "thu": "Thursday", "fri": "Friday", "sat": "Saturday",
        "sun": "Sunday"}


_CAL_THEN = re.compile(_P + r"(?:(?:check|look\s+(?:at|in)|see|search|open)\s+(?:my|the)\s+calendar\s+(?:for|to\s+see|and\s+see|to\s+find)\s+|"
                       r"(?:find\s+out|check|see|look\s+up|figure\s+out)\s+)(?P<q>(?:(?:when|what\s+time|what|which\s+day)\s+)?"
                       r"(?:my|our)\s+(?:next|first|last|\w+)?\s*(?:meetings?|appointments?|events?|calls?|classe?s?|standup|"
                       r"[\w'-]+\s+(?:meeting|appointment|call|event|class))(?:\s+(?:is|starts|will\s+be|begins))?)\s*,?\s+"
                       r"(?:and\s+)?(?:then\s+)?(?:(?:text|message|send|tell)\s+(?:it|that|the\s+time|the\s+details)\s+to\s+"
                       r"(?P<who>[\w'-]+(?:\s+[\w'-]+)?)|(?:text|message|tell)\s+(?P<who2>[\w'-]+)\s+(?:it|that|the\s+time|"
                       r"the\s+details|when\s+it\s+is))" + _E, re.I)


def calendar_reworded(text: str) -> str:
    """'check my calendar for my next meeting and text it to alex' -> 'text alex when my next meeting is' (D33)."""
    m = _CAL_THEN.match((text or "").strip())
    if not m:
        return text
    q = re.sub(r"\s+(?:is|starts|will\s+be|begins)$", "", m.group("q").strip(), flags=re.I)
    if not re.match(r"(?:when|what|which)\b", q, re.I):
        q = "when " + q
    return f"text {m.group('who') or m.group('who2')} {q} is"


def calendar_message_said(text: str) -> tuple[str, str, str, str] | None:
    """'text sam when my next meeting is' -> (who, 'when', 'meeting', the words naming which). None otherwise."""
    m = _CAL_TELL.match(calendar_reworded((text or "").strip()))
    if not m or re.fullmatch(r"(?:me|us|myself)", m.group("who"), re.I):
        return None
    q = m.group("q").lower()
    which, what = (m.group("next") or "").strip().lower(), m.group("what").lower()
    if which and which not in ("next", "first", "last"):
        which, what = "", f"{which} {what}"      # "my dentist appointment": the words name which one
    kind = "what" if re.match(r"what\s+(?!time)", q) else "when"
    return m.group("who"), kind, what, which


def _cal_item(n: str) -> str:
    return (rf"(?P<q{n}>(?:(?:when|what\s+time|what)\s+)?(?:my|our)\s+(?P<next{n}>next|first|last)\s+(?P<what{n}>meeting|"
            rf"appointment|event|call|class)(?:\s+(?:is|starts|will\s+be))?)")


_CAL_NOTE = re.compile(_P + r"(?:(?:make|create|start|write|add|take)\s+(?:me\s+)?(?:a\s+)?(?:new\s+)?note\s+(?:with|of|about|"
                       r"saying|that\s+says|containing|listing)\s+" + _cal_item("1") + r"(?:\s+in\s+it)?|"
                       r"(?:put|save|write|jot|add|note)\s+(?:down\s+)?" + _cal_item("2") +
                       r"(?:\s+down)?(?:\s+(?:in|into|to|as)\s+(?:a\s+)?(?:new\s+)?note)?)" + _E, re.I)


def calendar_note_said(text: str) -> tuple[str, str, str] | None:
    """'make a note with my next meeting in it', 'jot down when my next meeting is in a note' -> (kind, what, which):
    the calendar read, and what it says about that one is the note (D33's read, kept instead of sent)."""
    m = _CAL_NOTE.match((text or "").strip())
    if not m or (re.match(r"(?:put|save|write|jot|add)\b", text.strip(), re.I) and "note" not in text.lower()):
        return None
    n = "1" if m.group("q1") else "2"
    q = m.group("q" + n)
    kind = "when" if re.match(r"when|what\s+time", q, re.I) else "what"
    return kind, m.group("what" + n).lower(), m.group("next" + n).lower()


def calendar_rows(read_output: str) -> list[tuple[str, str]]:
    """The events Calendar shows (read_ui): (title, when)."""
    return [(r.group("t"), r.group("v") or "") for r in _ROW.finditer(read_output or "")]


def spoken_when(v: str) -> str:
    m = re.match(r"^(?P<d>mon|tue|wed|thu|fri|sat|sun)\w*\s+(?P<t>\d{1,2}:\d{2})$", (v or "").strip(), re.I)
    if m:
        return f"{_DAY[m.group('d').lower()[:3]]} at {m.group('t')}"
    return v.strip()


def calendar_answer(rows: list[tuple[str, str]], kind: str, what: str, which: str) -> str | None:
    """The sentence to send: 'My next meeting is Standup, Thursday at 10:00.' Items are listed in order (the next
    first); words that name one ('dentist appointment') pick it. None when nothing fits."""
    from voxos.executors.safety import detect_injection
    rows = [r for r in rows if r[0] and not detect_injection(r[0])]
    named = [w for w in re.findall(r"[a-z0-9']+", what) if w not in ("meeting", "meetings", "appointment", "appointments",
                                                                      "event", "events", "call", "calls", "class",
                                                                      "classes")]
    if named:
        rows = [r for r in rows if any(re.search(rf"\b{re.escape(w)}", r[0], re.I) for w in named)]
    if not rows:
        return None
    title, when = rows[-1] if which == "last" else rows[0]
    noun = what if not what.endswith("s") or what.endswith("class") else what[:-1]
    lead = f"My {which + ' ' if which in ('next', 'first', 'last') else ''}{noun}"
    if named and kind == "when" and when:
        return f"{lead} is {spoken_when(when)}."     # "my dentist appointment is Friday at 09:00"
    if kind == "what" or not when:
        return f"{lead} is {title}" + (f", {spoken_when(when)}." if when else ".")
    return f"{lead} is {title}, {spoken_when(when)}."


# -- which page is this? ----------------------------------------------------------------------------------------------
_PAGE_Q = re.compile(_P + r"(?:what(?:'s|\s+is|s)\s+(?:the\s+)?(?:title|name|url|address|link)\s+(?:of\s+)?(?:this|the\s+(?:current|open))\s+"
                     r"(?:page|site|tab|website)|what\s+(?:page|site|website|tab)\s+(?:is\s+this|am\s+i\s+on|is\s+(?:open|in\s+front|"
                     r"showing))|what(?:'s|\s+is)\s+this\s+(?:page|site|website|tab)(?:\s+called)?|where\s+am\s+i\s+(?:right\s+now\s+)?"
                     r"(?:on\s+the\s+(?:web|internet)|in\s+the\s+browser))" + _E, re.I)


def page_question_steps(text: str, url: str | None, title: str | None) -> list[Action] | None:
    """'what page is this', "what's the title of this page", "what's the url of this page": the tab in front, said."""
    m = _PAGE_Q.match((text or "").strip())
    if not m or not url:
        return None
    host = re.sub(r"^https?://(?:www\.)?", "", url).rstrip("/")
    wants_url = re.search(r"\b(?:url|address|link)\b", text, re.I)
    if wants_url:
        said = f"It's {url}."
    elif title and title.strip():
        said = f"It's {title.strip()} ({host})."
    else:
        said = f"It's {host}."
    return [Action("done", {"summary": said}, why=text.strip())]


# -- what's open? -----------------------------------------------------------------------------------------------------
_APPS_Q = re.compile(_P + r"(?:what|which)\s+(?:apps?|applications?|programs?)\s+(?:are|is|do\s+i\s+have)\s+(?:open|running|"
                     r"up)(?:\s+right\s+now|\s+now)?|what(?:'s|\s+is)\s+(?:open|running)(?:\s+right\s+now|\s+now)?|"
                     r"(?:list|show\s+me|tell\s+me)\s+(?:all\s+)?(?:my\s+|the\s+)?(?:open|running)\s+(?:apps|applications|programs)"
                     + _E, re.I)
_FRONT_Q = re.compile(_P + r"(?:what|which)\s+(?:app|application|program|window)\s+(?:is\s+(?:in\s+(?:the\s+)?front|in\s+focus|"
                      r"active|on\s+top)|am\s+i\s+(?:in|using))(?:\s+right\s+now|\s+now)?" + _E, re.I)


def open_apps_steps(text: str, running: list[str] | None, front: str | None) -> list[Action] | None:
    """'what apps are open': the running apps, said; 'which app is in front': that one. Nothing is changed."""
    t = (text or "").strip()
    if _FRONT_Q.match(t):
        said = f"{front} is in front." if front else "No app is in front."
        return [Action("done", {"summary": said}, why=t)]
    if _APPS_Q.match(t) and running is not None:
        apps = [a for a in running if a != "Finder"] or list(running)
        said = f"Open now: {plain_list(apps)}." if apps else "No apps are open."
        return [Action("done", {"summary": said}, why=t)]
    return None


_TOO_BRIGHT = re.compile(r"^(?:(?:ugh|oh|man|wow|god)[\s,]+)*(?:it'?s|its|it\s+is)\s+(?:(?:way|so|really|a\s+bit|kinda|kind\s+of|"
                         r"a\s+little|super)\s+)*too\s+(?P<x>bright|dark|dim)(?:\s+in\s+here)?(?P<rest>\s*[,.!].*)?$", re.I)


def too_bright(text: str) -> str:
    """"it's too bright": the screen ("the screen's too bright"), as worker 32's screen words read it."""
    m = _TOO_BRIGHT.match((text or "").strip())
    if not m:
        return text
    return f"the screen's too {m.group('x').lower()}" + (m.group("rest") or "")


# -- wishes said as requests ------------------------------------------------------------------------------------------
_WISH_SEE = re.compile(r"^(?P<lead>(?:(?:uh+|um+|so|like|ok(?:ay)?|hey)[\s,]+)*)(?:i\s+think\s+)?(?:i\s+(?:want|wanna|would\s+like|'d\s+like|"
                       r"need)\s+(?:to\s+)?|lemme\s+|let\s+me\s+)(?:like[\s,]+)?(?:see|look\s+at|check(?:\s+out)?|view)\s+(?P<x>(?:my|the)\s+\S.*)$",
                       re.I)
_WISH_ON = re.compile(r"^(?:(?:uh+|um+|so|like|ok(?:ay)?|hey|basically|honestly|literally|really)[\s,]+)*(?:i\s+think\s+)?i\s+"
                      r"(?:just\s+|really\s+|kinda\s+|kind\s+of\s+)?(?:want|wanna|would\s+like|'d\s+like|need)"
                      r"[\s,]+(?:like[\s,]+)?(?P<x>(?:the\s+|my\s+)?(?:dark\s+mode|light\s+mode|wi-?fi|bluetooth|do\s+not\s+disturb))"
                      r"\s+(?:turned\s+|switched\s+)?(?P<on>on|off)[.!]*$", re.I)


def wish_said(text: str) -> str:
    """'i wanna like see my calendar' -> 'show my calendar'; 'lemme see my downloads' -> 'show my downloads'; 'I think I
    want, like, dark mode on' -> 'turn dark mode on'; 'gimme' -> 'give me'. Otherwise unchanged."""
    t = re.sub(r"\bgimme\b", "give me", (text or "").strip(), flags=re.I)
    m = _WISH_ON.match(t)
    if m:
        return f"turn {m.group('x')} {m.group('on').lower()}"
    m = _WISH_SEE.match(t)
    if m and re.search(r"\b(?:calendar|schedule|inbox|e-?mails?|mail|messages|texts|notes?|downloads|documents|desktop|"
                       r"pictures|photos|files?|folders?|tabs|history|bookmarks|music|playlists?|settings|reminders)\b",
                       m.group("x"), re.I):
        return f"show {m.group('x')}"
    return t if t != (text or "").strip() else text
