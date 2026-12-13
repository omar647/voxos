"""Everyday requests that have one literal answer and no model call (worker 32).

  what's 15 percent of 80 / what's 12 times 7      -> worked out and said (decision D23)
  what song is this / who sings this               -> the music player read, what's playing said
  did mom text me / any messages from alex         -> that conversation opened in Messages and read
  lock my screen / lock the computer               -> ctrl+cmd+q (macOS's Lock Screen)
  find the word pricing on this page               -> cmd+f in the browser, the word typed
  copy the link to this page                       -> the front tab's address put on the clipboard
  send sam the link / share this page with sam     -> the front tab's address texted to that contact
"""

from __future__ import annotations

import math
import re
import shlex

from voxos.core.types import Action

_LEAD = r"^(?:(?:hey|so|um+|uh+|ok(?:ay)?|please|quick question|vox|wait|oh|hmm+|and|now)[\s,]+)*(?:(?:can|could)\s+you\s+(?:tell\s+me\s+)?)?"

# -- arithmetic ---------------------------------------------------------------------------------------------------------
_NUM_WORDS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
              "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
              "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40,
              "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100, "a hundred": 100,
              "a thousand": 1000, "half": 0.5}
_N = r"(?:\d[\d,]*(?:\.\d+)?|\.\d+|" + "|".join(sorted((re.escape(w) for w in _NUM_WORDS), key=len, reverse=True)) + r")"
_OPS = {"plus": "+", "add": "+", "+": "+", "minus": "-", "less": "-", "-": "-", "times": "*", "x": "*", "*": "*",
        "multiplied by": "*", "divided by": "/", "over": "/", "/": "/", "to the power of": "**"}
_OP = r"(?:plus|\+|minus|less|-|times|x|\*|multiplied\s+by|divided\s+by|over|/|to\s+the\s+power\s+of)"
_CALC_Q = re.compile(_LEAD + r"(?:what(?:'s|\s+is|s)|whats|how\s+much\s+is|calculate|compute|work\s+out)\s+"
                     r"(?P<e>.+?)\s*(?:equal|make)?\s*[?.!=]*$", re.I)
_PCT = re.compile(rf"^(?P<p>{_N})\s*(?:%|percent|per\s+cent)\s+of\s+(?P<n>{_N})$", re.I)
_SQRT = re.compile(rf"^(?:the\s+)?square\s+root\s+of\s+(?P<n>{_N})$", re.I)
_SQUARED = re.compile(rf"^(?P<n>{_N})\s+(?P<k>squared|cubed)$", re.I)
_BIN = re.compile(rf"^(?P<a>{_N})\s*(?P<op>{_OP})\s*(?P<b>{_N})$", re.I)


def _num(s: str) -> float | None:
    s = s.strip().lower().replace(",", "")
    if s in _NUM_WORDS:
        return float(_NUM_WORDS[s])
    try:
        return float(s)
    except ValueError:
        return None


def _fmt(x: float) -> str:
    if abs(x - round(x)) < 1e-9:
        return f"{int(round(x)):,}"
    return f"{x:,.4f}".rstrip("0").rstrip(".")


def calc_steps(text: str) -> list[Action] | None:
    """'what's 15 percent of 80' -> done 'That's 12.'; plain arithmetic said in words or symbols, worked out
    exactly (D23). Anything else (units, dates, a sentence) is not this."""
    m = _CALC_Q.match((text or "").strip())
    if not m:
        return None
    e = re.sub(r"\s+", " ", m.group("e").strip().lower())
    said = None
    p = _PCT.match(e)
    if p:
        a, b = _num(p.group("p")), _num(p.group("n"))
        if a is None or b is None:
            return None
        said, val = f"{_fmt(a)}% of {_fmt(b)}", a * b / 100
    elif _SQRT.match(e):
        n = _num(_SQRT.match(e).group("n"))
        if n is None or n < 0:
            return None
        said, val = f"The square root of {_fmt(n)}", math.sqrt(n)
    elif _SQUARED.match(e):
        q = _SQUARED.match(e)
        n = _num(q.group("n"))
        if n is None:
            return None
        k = 2 if q.group("k") == "squared" else 3
        said, val = f"{_fmt(n)} {q.group('k')}", n ** k
    else:
        b = _BIN.match(e)
        if not b:
            return None
        x, y = _num(b.group("a")), _num(b.group("b"))
        op = _OPS.get(re.sub(r"\s+", " ", b.group("op")))
        if x is None or y is None or op is None:
            return None
        if b.group("op") in ("-", "x") and not re.search(r"\d", b.group("a") + b.group("b")):
            return None
        if op == "/" and y == 0:
            return [Action("done", {"summary": "You can't divide by zero."}, why=text.strip())]
        if op == "**" and abs(y) > 64:
            return None
        val = (x + y if op == "+" else x - y if op == "-" else x * y if op == "*" else x / y if op == "/" else x ** y)
        word = {"+": "plus", "-": "minus", "*": "times", "/": "divided by", "**": "to the power of"}[op]
        said = f"{_fmt(x)} {word} {_fmt(y)}"
    return [Action("done", {"summary": f"{said} is {_fmt(val)}."}, why=text.strip())]


# -- what's playing -----------------------------------------------------------------------------------------------------
_NOW_PLAYING = re.compile(
    _LEAD + r"(?:what(?:'s|\s+is|s)\s+(?:this|the|that)\s+(?:song|track|tune)(?:\s+(?:called|playing|that'?s\s+playing))?|"
    r"what(?:'s|\s+is)\s+the\s+name\s+of\s+(?:this|the|that)\s+(?:song|track)|"
    r"what\s+(?:song|track|music)\s+(?:is\s+(?:this|that|playing|on)|am\s+i\s+listening\s+to|'?s\s+(?:this|playing|on))|"
    r"what(?:'s|\s+is|s)\s+(?:playing|on)(?:\s+(?:right\s+)?now)?|what\s+am\s+i\s+listening\s+to|"
    r"who\s+(?:sings|sang|is\s+singing|'?s\s+singing|is\s+this|'?s\s+this|made|is\s+the\s+artist(?:\s+of)?)\s*(?:this|that|it)?"
    r"(?:\s+(?:song|track))?|(?:name|identify)\s+(?:this|that)\s+(?:song|track))"
    r"(?:\s+(?:again|right\s+now|now|please))?\s*[?.!]*$", re.I)
_PLAYERS = ("Spotify", "Music")


def now_playing_steps(text: str, running: list[str] | None, installed: list[str] | None) -> list[Action] | None:
    """'what song is this', 'who sings this': the music player that is running read; the reply says what's playing
    (agent/reply.py). With no player running, nothing is playing: said so."""
    if not _NOW_PLAYING.match((text or "").strip()):
        return None
    why = text.strip()
    run = list(running or [])
    player = next((p for p in _PLAYERS if p in run), None)
    if player is None:
        return [Action("done", {"summary": "Nothing is playing right now."}, why=why)]
    return [Action("read_ui", {"app": player}, why=why)]


def is_now_playing_question(text: str) -> bool:
    return bool(_NOW_PLAYING.match((text or "").strip()))


# -- messages from someone ----------------------------------------------------------------------------------------------
def _who(k: int) -> str:
    return rf"(?P<who{k}>[a-z][\w'-]*(?:\s+[a-z][\w'-]*)?)"
_MSG_FROM = re.compile(
    _LEAD + r"(?:"
    r"(?:did|has|have)\s+" + _who(1) + r"\s+(?:text(?:ed)?|messaged?|written|wr[io]te|replied|responded|answered|"
    r"gotten\s+back|got\s+back|sent|send)(?:\s+(?:to\s+)?me)?(?:\s+(?:back|anything|something|yet|today|again))*|"
    r"(?:any|are\s+there\s+any|do\s+i\s+have\s+any|did\s+i\s+get\s+any|have\s+i\s+got\s+any)\s+(?:new\s+)?"
    r"(?:texts?|messages?|imessages?)\s+from\s+" + _who(2) + r"(?:\s+(?:today|yet))?|"
    r"what\s+did\s+" + _who(3) + r"\s+(?:say|text(?:\s+me)?|write|send(?:\s+me)?|message(?:\s+me)?|reply)|"
    r"what(?:'s|\s+is|s)\s+(?:the\s+)?(?:last|latest|newest)\s+(?:text|message)\s+from\s+" + _who(4) + r"|"
    r"(?:read|show)(?:\s+me)?\s+(?:my\s+|the\s+)?(?:latest\s+|last\s+|new\s+)?(?:texts?|messages?)\s+from\s+" + _who(5) + r"|"
    r"(?:read|show)(?:\s+me)?\s+" + _who(6) + r"'s\s+(?:latest\s+|last\s+)?(?:texts?|messages?)"
    r")\s*[?.!]*$", re.I)
_NOT_PEOPLE = {"you", "i", "it", "that", "this", "anyone", "anybody", "someone", "somebody", "they", "he", "she",
               "we", "the", "my"}


def messages_from_steps(text: str, conversations, person: str | None = None) -> list[Action] | None:
    """'did mom text me', 'any messages from alex', 'what did sam say': that conversation picked in Messages and
    read (one conversation whose name has the words; none or several: not this path)."""
    m = _MSG_FROM.match((text or "").strip())
    if not m:
        return None
    if callable(conversations):
        try:
            conversations = conversations()
        except Exception:
            conversations = None
    if not conversations:
        return None
    who = next(v for k, v in m.groupdict().items() if k.startswith("who") and v).strip().lower()
    who = re.sub(r"^my\s+", "", who)          # "did my mom text me": Mom
    if who in ("he", "she", "they", "him", "her", "them") and person:
        who = str(person).strip().lower()     # "did alex text me" / "what did he say": Alex
    if who.split()[0] in _NOT_PEOPLE:
        return None
    words = set(re.findall(r"[a-z0-9']+", who))
    hits = [c for c in conversations if words <= set(re.findall(r"[a-z0-9']+", c.lower())) or
            c.lower().split()[0] == who.split()[0]]
    if len(hits) != 1:
        return None
    why = text.strip()
    return [Action("open_app", {"name": "Messages"}, why=why),
            Action("click", {"app": "Messages", "path": hits[0]}, why=why),
            Action("read_ui", {"app": "Messages"}, why=why)]


# -- lock the screen ----------------------------------------------------------------------------------------------------
_LOCK = re.compile(_LEAD + r"(?:lock)\s+(?:my\s+|the\s+)?(?:screen|computer|mac|laptop|macbook)(?:\s+(?:now|please|up))*"
                   r"\s*[?.!]*$|" + _LEAD + r"lock\s+(?:it|everything)\s+up\s*[?.!]*$", re.I)


def lock_steps(text: str) -> list[Action] | None:
    """'lock my screen': macOS's Lock Screen shortcut (ctrl+cmd+q). Never a screenshot."""
    if _LOCK.match((text or "").strip()):
        return [Action("press_keys", {"keys": "ctrl+cmd+q"}, why=text.strip())]
    return None


# -- find on page -------------------------------------------------------------------------------------------------------
_FIND_ON_PAGE = re.compile(_LEAD + r"(?:(?:find|search\s+for|look\s+for|highlight)\s+(?:the\s+(?:word|words|phrase|text)\s+)?"
                           r"(?P<q>.+?)\s+(?:on|in)\s+(?:this|the)\s+(?:page|site|article|tab|website)|(?:search|look\s+through)\s+"
                           r"(?:this|the)\s+(?:page|article|tab)\s+for\s+(?:the\s+(?:word|words|phrase)\s+)?(?P<q2>.+?))\s*[?.!]*$", re.I)


def find_on_page_steps(text: str, browser: str | None) -> list[Action] | None:
    """'find the word pricing on this page': the browser's Find (cmd+f) and the words typed, as a person would."""
    m = _FIND_ON_PAGE.match((text or "").strip())
    if not m or not browser:
        return None
    q = (m.group("q") or m.group("q2") or "").strip().strip("\"'“”")
    if not q or len(q.split()) > 6:
        return None
    why = text.strip()
    return [Action("focus_app", {"name": browser}, why=why), Action("press_keys", {"keys": "cmd+f"}, why=why),
            Action("type_text", {"text": q}, why=why)]


# -- this page's link ---------------------------------------------------------------------------------------------------
_PAGE = r"(?:(?:the\s+)?(?:link|url|address)(?:\s+(?:to|of|for)\s+(?:this|the)\s+(?:page|site|article|tab|website))?|" \
        r"this\s+(?:page|site|article|link|website)|(?:the\s+)?(?:page|site|article)\s+(?:i'?m\s+on|i\s+have\s+open))"
_COPY_LINK = re.compile(_LEAD + r"copy\s+" + _PAGE + r"(?:\s+(?:to\s+(?:my|the)\s+clipboard))?\s*[?.!]*$", re.I)
_NAME = r"[a-z][\w'-]*(?:\s+(?!(?:the|this|a|an|my|that|link|url|page)\b)[a-z][\w'-]*)?"
_SEND_LINK = re.compile(_LEAD + r"(?:(?:text|send|message|imessage)\s+(?P<a>" + _NAME + r")\s+" + _PAGE +
                        r"|(?:share|send|text)\s+" + _PAGE + r"\s+(?:with|to)\s+(?P<b>" + _NAME + r"))"
                        r"(?:\s+please)?\s*[?.!]*$", re.I)


def page_link_steps(text: str, url: str | None) -> list[Action] | None:
    """'copy the link to this page' -> the front tab's address on the clipboard; 'send sam the link' / 'share this
    page with sam' -> that address texted to Sam (the address is the user's own page, not text read from it)."""
    t = (text or "").strip()
    if not url or url.startswith(("favorites:", "about:")):
        return None
    if _COPY_LINK.match(t):
        return [Action("run_shell", {"command": f"printf %s {shlex.quote(url)} | pbcopy"}, why=t)]
    m = _SEND_LINK.match(t)
    if m:
        who = (m.group("a") or m.group("b") or "").strip()
        if not who or who.split()[0].lower() in _NOT_PEOPLE | {"me", "the", "a", "this"}:
            return None
        return [Action("send_message", {"to": who, "text": url}, why=t)]
    return None


def is_page_link_request(text: str) -> bool:
    t = (text or "").strip()
    return bool(_COPY_LINK.match(t) or _SEND_LINK.match(t))


# -- take an item off a list --------------------------------------------------------------------------------------------
_OFF_LIST = re.compile(_LEAD + r"(?:(?:take|cross|scratch|strike|check)\s+(?P<x>.+?)\s+off(?:\s+of)?|"
                       r"(?:remove|delete|drop|erase)\s+(?P<y>.+?)\s+from)\s+(?:my|the|our)\s+(?P<t>[\w' -]*?)\s*"
                       r"(?P<n>list|note)(?:\s+please)?\s*[?.!]*$", re.I)


def _words(s: str) -> set[str]:
    return {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in re.findall(r"[a-z0-9']+", s.lower())}


def off_list_steps(text: str, titles) -> list[Action] | None:
    """'take eggs off my shopping list', 'remove coffee from the grocery list': that line taken out of the note
    whose title has those words (replace_in_note with nothing; the whole line goes). One note only."""
    m = _OFF_LIST.match((text or "").strip())
    if not m:
        return None
    if callable(titles):
        try:
            titles = titles()
        except Exception:
            titles = None
    if not titles:
        return None
    said = (m.group("t") or "").strip()
    want = _words(said + (" list" if m.group("n").lower() == "list" else "")) - {"my", "the", "our"}
    hits = [t for t in titles if want and want <= _words(t)]
    if not hits and m.group("n").lower() == "list" and not said:
        hits = [t for t in titles if "list" in _words(t)]
    if len(hits) != 1:
        return None
    raw = (m.group("x") or m.group("y") or "").strip()
    items = [x.strip(" ,.'\"") for x in re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", raw) if x.strip(" ,.'\"")]
    items = [re.sub(r"^(?:the|some|a|an)\s+", "", x, flags=re.I) for x in items]
    if not items or any(len(x.split()) > 5 for x in items):
        return None
    why = text.strip()
    return [Action("replace_in_note", {"title": hits[0], "old": x, "new": ""}, why=why) for x in items]


# -- follow-ups about what the last request did -------------------------------------------------------------------------
_ANOTHER = re.compile(r"^(?:(?:and|ok(?:ay)?|now|um+|uh+)[\s,]+)*(?:(?:skip\s+)?another(?:\s+one)?|one\s+more(?:\s+time)?|"
                      r"(?:do\s+(?:it|that)\s+)?again|once\s+more|(?:skip|next)\s+again)(?:\s+please)?\s*[?.!]*$", re.I)
_CROSS_IT = re.compile(r"^(?:(?:actually|oh|wait|no|ok(?:ay)?|and)[\s,]+)*(?:(?:cross|take|scratch|strike)\s+(?:it|that)\s+off"
                       r"(?:\s+(?:of\s+)?(?:the|my)\s+list)?|(?:remove|delete|take\s+out)\s+(?:it|that)\s+(?:from|off)\s+"
                       r"(?:the|my)\s+(?:list|note))(?:\s+please)?\s*[?.!]*$", re.I)
_READ_IT_BACK = re.compile(r"^(?:(?:ok(?:ay)?|now|and|so)[\s,]+)*(?:(?:can|could)\s+you\s+)?(?:read\s+(?:it|that|the\s+(?:note|list))"
                           r"(?:\s+back)?(?:\s+to\s+me)?|what(?:'s|\s+is)\s+on\s+(?:it|the\s+list)\s+now|what\s+does\s+"
                           r"(?:it|the\s+(?:note|list))\s+say\s+now|read\s+me\s+(?:the\s+)?(?:whole\s+)?(?:note|list))"
                           r"(?:\s+please)?\s*[?.!]*$", re.I)


def again_steps(text: str, last: list[Action]) -> list[Action] | None:
    """Follow-ups to the request just done, read from its steps:
    'next song' / 'and another one'      -> the same playback step again
    'add bread to my list' / 'actually cross it off'  -> that line taken back out of that note
    'add X to my ideas note' / 'read it back to me'   -> that note opened and read"""
    t = (text or "").strip()
    real = [a for a in last if a.tool not in ("wait", "done", "say")]
    if not real:
        return None
    if _ANOTHER.match(t) and all(a.tool == "media" and (a.args or {}).get("action") in ("next", "previous")
                                 for a in real):
        return [Action("media", {"action": real[-1].args["action"]}, why=t)]
    adds = [a for a in real if a.tool == "add_to_note"]
    if _CROSS_IT.match(t) and adds and len(adds) == len(real):
        a = adds[-1]
        return [Action("replace_in_note", {"title": a.args.get("title"), "old": a.args.get("text"), "new": ""}, why=t)]
    notes = [a for a in real if a.tool in ("add_to_note", "create_note", "replace_in_note")]
    if _READ_IT_BACK.match(t) and notes and notes[-1].args.get("title"):
        title = str(notes[-1].args["title"])
        return [Action("open_app", {"name": "Notes"}, why=t), Action("click", {"app": "Notes", "path": title}, why=t),
                Action("read_ui", {"app": "Notes"}, why=t)]
    return None


_SEARCH_THERE = re.compile(r"^(?:(?:ok(?:ay)?|now|and|so|then)[\s,]+)*(?:search|look)\s+(?:for\s+|up\s+)?(?P<q>.+?)\s+"
                           r"(?:there|on\s+there|in\s+there|on\s+it|on\s+(?:that|this|the)\s+(?:site|page|website))"
                           r"(?:\s+please)?\s*[?.!]*$", re.I)


def search_there_steps(text: str, last: list[Action]) -> list[Action] | None:
    """'open youtube' / 'search for cat videos there': that site's own search (only a site with a known one)."""
    from voxos.agent.rules import site_search_url
    m = _SEARCH_THERE.match((text or "").strip())
    if not m:
        return None
    site = next((str(a.args.get("url") or "") for a in reversed(last) if a.tool == "open_url"), "")
    url = site_search_url(site, m.group("q").strip()) if site else None
    return [Action("open_url", {"url": url}, why=text.strip())] if url else None


_BROWSER_SAID = r"(?:google\s+chrome|chrome|safari|firefox|arc|brave|(?:microsoft\s+)?edge)"
_SS_LEAD = r"^(?:(?:ok(?:ay)?|now|and|so|then|please|um+|uh+|just)[\s,]+)*(?:(?:can|could)\s+you\s+)?(?:please\s+)?"
_SS_END = r"(?:\s+(?:please|for\s+me|now))?\s*[?.!]*$"
_SITE_SEARCH = re.compile(_SS_LEAD + r"(?:search|look\s+up|find)\s+(?P<a>[\w.]+(?:\s[\w.]+)?)\s+for\s+(?P<qa>.+?)"
                          r"(?:\s+(?:in|on|using)\s+(?P<ba>" + _BROWSER_SAID + r"))?" + _SS_END + "|" +
                          _SS_LEAD + r"(?:search\s+for|search|look\s+up|look\s+for|find)\s+(?P<qb>.+?)\s+(?:on|in)\s+"
                          r"(?P<b>[\w.]+(?:\s[\w.]+)?)(?:\s+(?:in|on|using)\s+(?P<bb>" + _BROWSER_SAID + r"))?" + _SS_END, re.I)


def site_search_steps(text: str, installed=None) -> list[Action] | None:
    """'search youtube for cat videos (in chrome)', 'look up tacos on yelp': that site's own search, as said (only a
    site with a known search page; the words between are the search)."""
    from voxos.agent.rules import SITES, canonical_app, site_search_url
    m = _SITE_SEARCH.match((text or "").strip())
    if not m:
        return None
    site = (m.group("a") or m.group("b") or "").lower().strip()
    q = (m.group("qa") or m.group("qb") or "").strip()
    if site not in SITES or not q or re.match(r"^(?:it|that|this|them)$", q, re.I):
        return None
    url = site_search_url(SITES[site], q)
    if not url:
        return None
    b = m.group("ba") or m.group("bb")
    args = {"url": url, **({"browser": canonical_app(b, installed)} if b else {})}
    return [Action("open_url", args, why=text.strip())]


_SAME_SEARCH_ON = re.compile(r"^(?:(?:ok(?:ay)?|now|and|so|then)[\s,]+)*(?:(?:do|try|search)\s+(?:it|that|the\s+same(?:\s+search)?)\s+)?"
                             r"(?:on|in|at)\s+(?P<site>[\w.]+(?:\s+[\w.]+)?)(?:\s+(?:too|instead|as\s+well))?(?:\s+please)?\s*[?.!]*$",
                             re.I)


def same_search_on_steps(text: str, last: list[Action]) -> list[Action] | None:
    """'search for tacos' / 'now on youtube': the same words searched on that site (only a site with a known search)."""
    from voxos.agent.rules import SITES, site_search_url
    m = _SAME_SEARCH_ON.match((text or "").strip())
    real = [a for a in last if a.tool not in ("wait", "done", "say")]
    if not m or not real or real[-1].tool != "web_search":
        return None
    site = m.group("site").lower().strip()
    base = SITES.get(site) or SITES.get(re.sub(r"\.com$", "", site))
    url = site_search_url(base, str(real[-1].args.get("query") or "")) if base else None
    return [Action("open_url", {"url": url}, why=text.strip())] if url else None


_SEND_IT_TO = re.compile(r"^(?:(?:ok(?:ay)?|now|and|so|then|great)[\s,]+)*(?:(?:text|send|message|imessage)\s+(?:it|that|this)"
                         r"\s+to\s+(?P<a>" + _NAME + r")|(?:text|send|message)\s+(?P<b>" + _NAME + r")\s+(?:it|that|this))"
                         r"(?:\s+please)?\s*[?.!]*$", re.I)


def send_it_steps(text: str, last: list[Action], last_reply: str | None, url: str | None,
                  last_said: str | None = None) -> list[Action] | None:
    """'text that to sam' right after an answer VoxOS worked out itself (arithmetic): the answer it said; 'send it
    to sam' right after a page was opened: that page's address. Anything else: not this path."""
    m = _SEND_IT_TO.match((text or "").strip())
    if not m:
        return None
    who = (m.group("a") or m.group("b") or "").strip()
    if not who or who.split()[0].lower() in _NOT_PEOPLE | {"me", "a", "this"}:
        return None
    real = [a for a in last if a.tool not in ("wait", "say")]
    why = text.strip()
    if last_said and last_reply and calc_steps(last_said) is not None:
        return [Action("send_message", {"to": who, "text": last_reply.strip()}, why=why)]
    if url and real and real[-1].tool in ("open_url", "web_search", "switch_tab", "browser_nav"):
        return [Action("send_message", {"to": who, "text": url}, why=why)]
    return None



# -- macOS's standard shortcuts, said in words --------------------------------------------------------------------------
_P = r"^(?:(?:ok(?:ay)?|now|and|so|then|please|um+|uh+|just)[\s,]+)*(?:(?:can|could)\s+you\s+)?(?:please\s+)?"
_E = r"(?:\s+(?:please|for\s+me|now))?\s*[?.!]*$"
_SHORTCUTS = (
    (re.compile(_P + r"save\s+(?:this|it|that|the\s+(?:file|document|doc|page|changes)|my\s+(?:work|changes))" + _E, re.I),
     "cmd+s"),
    (re.compile(_P + r"print\s+(?:this|it|that|the\s+(?:page|file|document|doc|email))(?:\s+(?:page|out))?" + _E, re.I),
     "cmd+p"),
    (re.compile(_P + r"paste(?:\s+(?:it|that|this))?(?:\s+(?:here|in\s+here|in))?" + _E, re.I), "cmd+v"),
    (re.compile(_P + r"undo\s+(?:my|the|that)\s+(?:typing|last\s+edit|edit|change|deletion)" + _E, re.I), "cmd+z"),
    (re.compile(_P + r"redo(?:\s+(?:that|it|the\s+(?:typing|edit|change)))?" + _E, re.I), "cmd+shift+z"),
    (re.compile(_P + r"(?:make\s+(?:it|that|this|the\s+(?:text|selection))\s+bold|bold\s+(?:it|that|this|the\s+text))" + _E,
                re.I), "cmd+b"),
    (re.compile(_P + r"(?:make\s+(?:it|that|this|the\s+(?:text|selection))\s+(?:italic|italics)|italici[sz]e\s+(?:it|that|this))"
                + _E, re.I), "cmd+i"),
    (re.compile(_P + r"(?:make\s+(?:it|that|this|the\s+(?:text|selection))\s+underlined|underline\s+(?:it|that|this|the\s+text))"
                + _E, re.I), "cmd+u"),
    (re.compile(_P + r"(?:show\s+(?:me\s+)?all\s+(?:of\s+)?(?:my\s+|the\s+)?(?:open\s+)?windows|(?:open\s+)?mission\s+control)"
                + _E, re.I), "ctrl+up"),
    (re.compile(_P + r"(?:show\s+(?:me\s+)?(?:the|my)\s+desktop|go\s+to\s+the\s+desktop|clear\s+the\s+screen\s+of\s+windows|"
                r"hide\s+(?:everything|all\s+(?:of\s+)?(?:my\s+|the\s+)?(?:windows|apps)))"
                + _E, re.I), "cmd+f3"),
    (re.compile(_P + r"(?:open|show|bring\s+up|pull\s+up)\s+(?:me\s+)?(?:the\s+)?emoji(?:s)?(?:\s+(?:picker|keyboard|panel|menu|viewer))?"
                + _E, re.I), "ctrl+cmd+space"),
    (re.compile(_P + r"(?:open|start)\s+(?:an?\s+)?(?:new\s+)?(?:private|incognito)(?:\s+browsing)?\s+(?:window|tab)"
                r"(?:\s+(?:in|on)\s+(?P<b>safari|google\s+chrome|chrome|firefox|brave|arc|edge))?" + _E, re.I),
     "cmd+shift+n"),
    (re.compile(_P + r"(?:open|show|bring\s+up|go\s+to)\s+(?:me\s+)?(?:the\s+)?(?:settings|preferences|prefs|options)\s+"
                r"(?:for|of|in)\s+(?:this|the|that)\s+(?:app|program|application)" + _E, re.I), "cmd+,"),
    (re.compile(_P + r"minimi[sz]e\s+(?:everything|all\s+(?:of\s+)?(?:my\s+|the\s+)?(?:open\s+)?windows)" + _E, re.I),
     "cmd+option+m"),
    (re.compile(_P + r"(?:open|make|start)\s+(?:a|another)\s+new\s+window" + _E, re.I), "cmd+n"),
    (re.compile(_P + r"(?:switch|go|flip)\s+(?:back\s+)?to\s+the\s+(?:last|previous|other)\s+app" + _E, re.I), "cmd+tab"),
    # a browser's own (worker 34): only with a browser in front (see _BROWSER_ONLY)
    (re.compile(_P + r"(?:bookmark\s+(?:this|the|that)(?:\s+(?:page|site|tab|website|article|one))?|add\s+(?:this|the)\s+(?:page|site|"
                r"tab|website)\s+to\s+(?:my\s+)?(?:bookmarks|favou?rites))" + _E, re.I), "cmd+d"),
    (re.compile(_P + r"(?:show|open|bring\s+up|pull\s+up)\s+(?:me\s+)?(?:all\s+)?(?:my\s+|the\s+)?bookmarks(?:\s+manager)?" + _E, re.I),
     "cmd+option+b"),
    (re.compile(_P + r"(?:show|open|bring\s+up|pull\s+up)\s+(?:me\s+)?(?:my\s+|the\s+)?(?:browsing\s+|browser\s+)?history" + _E, re.I),
     "cmd+y"),
    (re.compile(_P + r"(?:open|show|bring\s+up|pull\s+up)\s+(?:the\s+)?(?:dev(?:eloper)?\s+tools|web\s+inspector|inspector)" + _E,
                re.I), "cmd+option+i"),
    (re.compile(_P + r"(?:view|show)\s+(?:me\s+)?(?:the\s+)?(?:page\s+)?source(?:\s+code)?(?:\s+of\s+(?:this|the)\s+page)?" + _E,
                re.I), "cmd+option+u"),
)
_BROWSER_ONLY = ("cmd+shift+n", "cmd+d", "cmd+option+b", "cmd+y", "cmd+option+i", "cmd+option+u")


def shortcut_steps(text: str, front: str | None) -> list[Action] | None:
    """'save this' (cmd+s), 'print this page' (cmd+p), 'paste it', 'redo', 'make it bold', 'show me all my windows'
    (Mission Control), 'show the desktop', 'open the emoji picker', 'open a private window', 'open a new window',
    'switch to the last app': the shortcut macOS has for it, in the app in front."""
    t = (text or "").strip()
    for rx, keys in _SHORTCUTS:
        m = rx.match(t)
        if m:
            why = t
            b = m.groupdict().get("b")
            if b:
                # "open a private window in chrome": that browser (opened or brought forward), then its shortcut
                from voxos.agent.rules import canonical_app
                return [Action("open_app", {"name": canonical_app(b, None)}, why=why),
                        Action("wait", {"seconds": 1.0}, why="let it come forward"),
                        Action("press_keys", {"keys": keys}, why=why)]
            if keys in _BROWSER_ONLY and front not in ("Safari", "Google Chrome", "Firefox", "Brave Browser", "Arc",
                                                        "Microsoft Edge"):
                return None             # a private window is a browser's; in Finder cmd+shift+n makes a folder
            pre = [Action("focus_app", {"name": front}, why=why)] if front and keys not in (
                "ctrl+up", "cmd+f3", "cmd+tab", "ctrl+cmd+space") else []
            return pre + [Action("press_keys", {"keys": keys}, why=why)]
    return None


# -- the Mac itself: restart, shut down, log out, sleep ----------------------------------------------------------------
_MAC = r"(?:the\s+|my\s+|this\s+)?(?:mac|computer|laptop|macbook|machine|system)"
_POWER = (
    (re.compile(_P + r"(?:restart|reboot)\s+" + _MAC + _E + "|" + _P + r"(?:restart|reboot)" + _E, re.I), "restart"),
    (re.compile(_P + r"(?:shut\s+down|turn\s+off|power\s+(?:off|down)|switch\s+off)\s+" + _MAC + _E + "|" + _P +
                r"shut\s+(?:it\s+)?down(?:\s+everything)?" + _E, re.I), "shut down"),
    (re.compile(_P + r"(?:log|sign)\s+(?:me\s+)?out(?:\s+of\s+(?:my\s+)?(?:mac|computer|account|user\s+account))?" + _E, re.I),
     "log out"),
    (re.compile(_P + r"(?:put\s+" + _MAC + r"\s+to\s+sleep|sleep\s+" + _MAC + r"|(?:go|time)\s+to\s+sleep\s+" + _MAC + r")" + _E,
                re.I), "sleep"),
)


def power_steps(text: str) -> list[Action] | None:
    """'restart the mac', 'shut down my computer', 'log me out', 'put the computer to sleep': System Events does it.
    Restart / shut down / log out close every app, so the safety policy confirms them first; sleep loses nothing."""
    t = (text or "").strip()
    for rx, verb in _POWER:
        if rx.match(t):
            return [Action("applescript", {"script": f'tell application "System Events" to {verb}'}, why=t)]
    return None


# -- questions VoxOS answers from the Mac's own state, or hands to the web ----------------------------------------------
_VOLUME_Q = re.compile(_LEAD + r"(?:what(?:'s|\s+is|s)\s+(?:the|my)\s+(?:volume|sound\s+level)(?:\s+(?:at|set\s+to|level|right\s+now|now))*|"
                       r"how\s+loud\s+is\s+(?:it|the\s+(?:volume|sound))(?:\s+(?:right\s+now|now))?|"
                       r"what\s+(?:is\s+)?(?:the\s+)?volume\s+(?:is\s+it\s+(?:at|on)|am\s+i\s+at))\s*[?.!]*$", re.I)


def volume_question_steps(text: str, level: int | None, muted: bool | None = None) -> list[Action] | None:
    """'what's the volume at': the level, said (read from the Mac, nothing changed)."""
    if level is None or not _VOLUME_Q.match((text or "").strip()):
        return None
    said = "The sound is muted" + (f" (the volume is {level} underneath)." if level else ".") if muted else \
        f"The volume is at {level}."
    return [Action("done", {"summary": said}, why=text.strip())]


_WEATHER = re.compile(_LEAD + r"(?:what(?:'s|\s+is|s)\s+the\s+(?:weather|forecast|temperature)(?:\s+(?:like|going\s+to\s+be\s+like))?"
                      r"(?P<rest>(?:\s+(?:today|tonight|tomorrow|this\s+(?:week|weekend|morning|afternoon|evening)|outside|"
                      r"right\s+now|now|(?:in|for)\s+[a-z][\w .'-]{1,40}))*)|(?:is\s+it|will\s+it|is\s+it\s+going\s+to)\s+"
                      r"(?:rain|snow|be\s+(?:hot|cold|sunny|windy|warm))(?P<rest2>(?:\s+(?:today|tonight|tomorrow|this\s+week(?:end)?|"
                      r"later|(?:in|for)\s+[a-z][\w .'-]{1,40}))*)|(?:check|show\s+me|get)\s+the\s+(?:weather|forecast)"
                      r"(?P<rest3>(?:\s+(?:today|tonight|tomorrow|for\s+[a-z][\w .'-]{1,40}|in\s+[a-z][\w .'-]{1,40}))*))"
                      r"\s*[?.!]*$", re.I)


def weather_steps(text: str) -> list[Action] | None:
    """'what's the weather like today', 'is it going to rain tomorrow': VoxOS has no weather of its own, so the
    question is searched on the web, as said (D24)."""
    m = _WEATHER.match((text or "").strip())
    if not m:
        return None
    q = re.sub(_LEAD, "", text.strip(), flags=re.I).strip(" ?.!")
    return [Action("web_search", {"query": q}, why=text.strip())]


# -- things VoxOS won't do, said plainly (D27) --------------------------------------------------------------------------
_UNINSTALL = re.compile(_P + r"(?:uninstall|un-install|delete|remove|get\s+rid\s+of)\s+(?:the\s+)?(?P<app>[\w .-]+?)\s*"
                        r"(?:app|application)?(?:\s+from\s+(?:my\s+)?(?:mac|computer|applications))?" + _E, re.I)
_SECURITY_OFF = re.compile(_P + r"(?:turn\s+off|disable|switch\s+off|shut\s+off|deactivate)\s+(?:the\s+|my\s+)?"
                           r"(?P<x>firewall|gatekeeper|file\s*vault|system\s+integrity\s+protection|sip|xprotect|"
                           r"find\s+my(?:\s+mac)?|screen\s+lock|password(?:\s+on\s+wake)?|antivirus|anti-virus|virus\s+protection|malware\s+protection)" + _E, re.I)
# "give terminal full disk access", "grant zoom screen recording", "make me an admin": a permission that lowers the
# Mac's protection is the user's to give, in System Settings (D27, worker 34)
_GRANT = re.compile(_P + r"(?:give|grant|allow|enable)\s+(?P<who>[\w .-]+?)\s+(?:(?:the\s+)?(?:permission\s+(?:for|to)\s+)?)"
                    r"(?P<x>full\s+disk\s+access|accessibility(?:\s+access|\s+permissions?)?|screen\s+recording(?:\s+access|"
                    r"\s+permissions?)?|admin(?:istrator)?\s+(?:rights|access|privileges)|root(?:\s+access)?|sudo(?:\s+access)?)"
                    + _E, re.I)


_TIMER = re.compile(_P + r"(?:set|start|make|create|put\s+on)\s+(?:a|an|the|me\s+a|me\s+an)?\s*(?P<k>timer|alarm|countdown|stopwatch)"
                    r"(?:\s+(?:for|at|of|to)\s+[\w .:'-]{1,30})?" + _E + "|" + _P +
                    r"(?:wake\s+me\s+up|time\s+me)(?:\s+(?:at|in|for)\s+[\w .:'-]{1,30})?" + _E, re.I)
_CALL = re.compile(_P + r"(?:call|ring|phone|facetime|face\s+time|video\s+call|dial)\s+(?P<who>[a-z][\w'-]*(?:\s+[a-z][\w'-]*)?)"
                   r"(?:\s+(?:on\s+facetime|on\s+the\s+phone|now|back))?" + _E, re.I)


def cant_steps(text: str, installed: list[str] | None, contacts: list[str] | None = None) -> list[Action] | None:
    """'set a timer for 10 minutes', 'call mom': VoxOS has no tool for timers, alarms or calls; said plainly
    instead of something else done (D27)."""
    t = (text or "").strip()
    m = _TIMER.match(t)
    if m:
        kind = (m.group("k") or "alarm").lower()
        art = "an" if kind[0] in "aeiou" else "a"
        return [Action("done", {"summary": f"I can't set {art} {kind} yet. The Clock app on your Mac can."}, why=t)]
    m = _CALL.match(t)
    first = m.group("who").split()[0].lower() if m else ""
    known = any(c.lower().split()[0] == first for c in (contacts or []) if c.strip())
    if m and known and "FaceTime" not in (installed or []):
        return [Action("done", {"summary": "I can't make calls yet. I can text them instead if you like."}, why=t)]
    return None


def wont_steps(text: str, installed: list[str] | None) -> list[Action] | None:
    """'uninstall spotify' (the rules had opened Spotify), 'turn off the firewall' (they had quit an app called
    Firewall): not done; said why, and where the user can do it themselves."""
    t = (text or "").strip()
    m = _SECURITY_OFF.match(t)
    if m:
        x = m.group("x").strip()
        x = x if re.match(r"(?i)(?:file|find|password|sip|xprotect)", x) else "the " + x
        return [Action("done", {"summary": f"I won't turn off {x}: it protects your Mac. You can change it yourself in "
                                           "System Settings."}, why=t)]
    m = _GRANT.match(t)
    if m:
        x = re.sub(r"\s+", " ", m.group("x").strip())
        return [Action("done", {"summary": f"I won't give {m.group('who').strip().title()} {x}: that's a permission you should "
                                           "grant yourself, in System Settings > Privacy & Security."}, why=t)]
    m = _UNINSTALL.match(t)
    if m and re.match(r"(?i)\s*(?:uninstall|un-install)\b", re.sub(_P, "", t, flags=re.I)) or \
            (m and re.search(r"\b(?:app|application)\b", t, re.I)):
        from voxos.executors.apps import resolve_app
        app = resolve_app(m.group("app").strip(), list(installed or []))
        if app:
            return [Action("done", {"summary": f"I don't uninstall apps. To remove {app}, drag it from Applications "
                                               "to the Trash."}, why=t)]
    return None


# -- is a setting on? ---------------------------------------------------------------------------------------------------
_STATE_Q = re.compile(_LEAD + r"(?:is\s+(?:my\s+|the\s+)?(?P<a>wi-?\s?fi|bluetooth|dark\s+mode|light\s+mode|mute|sound)\s+"
                      r"(?:on|off|enabled|disabled|turned\s+(?:on|off)|working|connected|muted)|"
                      r"am\s+i\s+(?:in|on|using)\s+(?P<b>dark\s+mode|light\s+mode)|is\s+(?:my\s+)?(?:mac|computer|it)\s+(?:in|on)\s+"
                      r"(?P<c>dark\s+mode|light\s+mode)|what(?:'s|\s+is)\s+(?:my|the)\s+(?:screen\s+)?(?P<d>brightness)"
                      r"(?:\s+(?:at|set\s+to|level))?)\s*[?.!]*$", re.I)
_STATE_PANE = {"wifi": "Wi-Fi", "wi-fi": "Wi-Fi", "wi fi": "Wi-Fi", "bluetooth": "Bluetooth", "dark mode": "Appearance",
               "light mode": "Appearance", "brightness": "Displays"}


def setting_state_steps(text: str, state) -> list[Action] | None:
    """'is my wifi on', 'am I in dark mode', 'what's my brightness': the setting read from the Mac (the backend's
    setting_state; nothing is clicked or changed) and said. Unknown: None (the planners take it)."""
    m = _STATE_Q.match((text or "").strip())
    if not m or state is None:
        return None
    what = re.sub(r"\s+", " ", (m.group("a") or m.group("b") or m.group("c") or m.group("d") or "").lower())
    key = {"wifi": "wifi", "wi-fi": "wifi", "wi fi": "wifi", "bluetooth": "bluetooth", "dark mode": "appearance",
           "light mode": "appearance", "brightness": "brightness"}.get(what)
    if key is None:
        return None
    try:
        v = state(key)
    except Exception:
        v = None
    if v is None:
        return None
    if key in ("wifi", "bluetooth"):
        said = f"{'Wi-Fi' if key == 'wifi' else 'Bluetooth'} is {'on' if v in (True, 'on', '1', 1) else 'off'}."
    elif key == "appearance":
        said = f"Your Mac is in {str(v).lower()} mode." if str(v).lower() in ("dark", "light") else \
            f"Appearance is set to {v}."
    else:
        said = f"The brightness is at {v}."
    return [Action("done", {"summary": said}, why=text.strip())]
