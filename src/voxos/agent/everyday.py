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


_SMALL = {w: v for w, v in _NUM_WORDS.items() if " " not in w and w not in ("hundred", "half")}
_SCALE = {"hundred": 100, "thousand": 1000, "million": 1000000}


def _number_runs(e: str) -> str:
    """'twenty percent of forty five' -> '20 percent of 45': runs of number words said together ("forty five", "one
    hundred and twenty", "a thousand") become one number, so arithmetic said in words is read whole (D23)."""
    toks = e.split(" ")
    out: list[str] = []
    i = 0
    while i < len(toks):
        j, total, cur, seen = i, 0, 0, False
        while j < len(toks):
            w = toks[j]
            nxt = toks[j + 1] if j + 1 < len(toks) else ""
            if w in _SMALL and not (seen and cur % 100 and (cur % 10 or _SMALL[w] >= 10)):
                cur += _SMALL[w]
            elif w in _SCALE and (seen or w != "million"):
                cur = (cur or 1) * _SCALE[w]
                if _SCALE[w] >= 1000:
                    total, cur = total + cur, 0
            elif w == "a" and not seen and nxt in _SCALE:
                pass
            elif w == "and" and seen and (nxt in _SMALL):
                pass
            else:
                break
            seen = seen or w != "a"
            j += 1
        if seen and j - i > 1:
            out.append(str(total + cur))
            i = j
        else:
            out.append(toks[i])
            i += 1
    return " ".join(out)


def calc_steps(text: str) -> list[Action] | None:
    """'what's 15 percent of 80' -> done 'That's 12.'; plain arithmetic said in words or symbols, worked out
    exactly (D23). Anything else (units, dates, a sentence) is not this."""
    m = _CALC_Q.match((text or "").strip())
    if not m:
        return None
    e = _number_runs(re.sub(r"\s+", " ", m.group("e").strip().lower()))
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
# "open messages and read me alex's last message": the app opened first is the one read
_OPEN_MSGS = r"(?:(?:open|launch|go\s+to|pull\s+up|check)\s+(?:up\s+)?(?:the\s+)?(?:messages|imessages?)(?:\s+app)?\s*,?\s*" \
             r"(?:and\s+)?(?:then\s+)?)?"
_MSG_FROM = re.compile(
    _LEAD + _OPEN_MSGS + r"(?:(?:can|could)\s+you\s+)?(?:"
    r"(?:did|has|have)\s+" + _who(1) + r"\s+(?:text(?:ed)?|messaged?|written|wr[io]te|replied|responded|answered|"
    r"gotten\s+back|got\s+back|sent|send)(?:\s+(?:to\s+)?me)?(?:\s+(?:back|anything|something|yet|today|again))*|"
    r"(?:any|are\s+there\s+any|do\s+i\s+have\s+any|did\s+i\s+get\s+any|have\s+i\s+got\s+any)\s+(?:new\s+)?"
    r"(?:texts?|messages?|imessages?)\s+from\s+" + _who(2) + r"(?:\s+(?:today|yet))?|"
    r"what\s+did\s+" + _who(3) + r"\s+(?:say|text(?:\s+me)?|write|send(?:\s+me)?|message(?:\s+me)?|reply|want|need|ask(?:\s+for)?)|"
    r"what(?:'s|\s+is|s)\s+(?:the\s+)?(?:last|latest|newest)\s+(?:text|message)\s+from\s+" + _who(4) + r"|"
    r"(?:read|show|check)(?:\s+me)?\s+(?:my\s+|the\s+)?(?:latest\s+|last\s+|newest\s+|new\s+)?(?:texts?|messages?)\s+from\s+" + _who(5) + r"|"
    r"(?:read|show|tell|check)(?:\s+me)?\s+" + _who(6) + r"'s\s+(?:latest\s+|last\s+|newest\s+|new\s+|most\s+recent\s+)?(?:texts?|messages?)|"
    r"what(?:'s|\s+is|s|\s+was)\s+" + _who(7) + r"'s\s+(?:latest\s+|last\s+|newest\s+|new\s+|most\s+recent\s+)?(?:texts?|messages?)|"
    r"what\s+was\s+the\s+last\s+thing\s+" + _who(8) + r"\s+(?:said|sent(?:\s+me)?|texted(?:\s+me)?|wrote)|"
    r"what\s+did\s+" + _who(9) + r"\s+last\s+(?:say|text(?:\s+me)?|write|send(?:\s+me)?)"
    r")(?:\s+to\s+me)?(?:\s+(?:in\s+)?(?:on\s+)?(?:messages|imessages?))?\s*[?.!]*$", re.I)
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


# -- a slack channel read ------------------------------------------------------------------------------------------------
_CHAN = r"(?:the\s+)?#?(?P<ch{k}>[a-z0-9][\w-]*)(?P<word{k}>\s+channel)?"
_OPEN_SLACK = r"(?:(?:open|launch|go\s+to|pull\s+up|check)\s+(?:up\s+)?slack(?:\s+app)?\s*,?\s*(?:and\s+)?(?:then\s+)?)?"
_IN_SLACK = r"(?P<slack>\s+(?:on|in)\s+slack)?"
_SLACK_READ = re.compile(
    _LEAD + _OPEN_SLACK + r"(?:(?:can|could)\s+you\s+)?(?:"
    r"(?:tell\s+me\s+)?what(?:'s|\s+is|s|\s+are)?\s+(?:people|everyone|everybody|folks|they|the\s+team)\s+"
    r"(?:are\s+|is\s+)?(?:saying|talking\s+about|posting|chatting\s+about)\s+(?:in|on)\s+" + _CHAN.format(k=1) + "|"
    r"what(?:'s|\s+is|s)\s+(?:going\s+on|happening|new|up|the\s+latest|the\s+news)\s+(?:in|on)\s+" + _CHAN.format(k=2) + "|"
    r"(?:read|show|tell)(?:\s+me)?\s+(?:what(?:'s|\s+is)\s+(?:new\s+)?in\s+|(?:the\s+)?(?:latest|last|new|recent)\s+"
    r"(?:messages?\s+|posts?\s+)?(?:in|from|on)\s+|(?:the\s+)?(?:messages?|posts?)\s+(?:in|from|on)\s+)?" + _CHAN.format(k=3) + "|"
    r"(?:check|catch\s+me\s+up\s+on)\s+" + _CHAN.format(k=4) + "|"
    r"what\s+did\s+(?:people|everyone|they)\s+(?:say|post)\s+(?:in|on)\s+" + _CHAN.format(k=5) + "|"
    r"what(?:'s|\s+is|s)\s+(?:new\s+)?(?:in|on)\s+" + _CHAN.format(k=6) +
    r")" + _IN_SLACK + r"\s*[?.!]*$", re.I)
_NOT_CHANNELS = {"it", "that", "this", "there", "here", "me", "my", "messages", "message", "slack", "the", "mail",
                 "email", "texts", "text", "news", "page", "file", "screen", "chat"}


def slack_channel_steps(text: str, channels) -> list[Action] | None:
    """'open slack and tell me what people are saying in random', 'what's going on in #engineering', 'read the general
    channel in slack': that channel picked in Slack and read. Slack must be said, or the word channel / a '#'
    with a channel Slack has."""
    t = (text or "").strip()
    m = _SLACK_READ.match(t)
    if not m:
        return None
    g = m.groupdict()
    ch = next((v for k, v in g.items() if k.startswith("ch") and v), "").lower()
    word = any(v for k, v in g.items() if k.startswith("word") and v)
    if not ch or ch in _NOT_CHANNELS:
        return None
    if not (re.search(r"\bslack\b", t, re.I) or word or "#" in t):
        return None
    if callable(channels):
        try:
            channels = channels()
        except Exception:
            channels = None
    known = [str(c).lstrip("#") for c in (channels or [])]
    if known and ch not in [k.lower() for k in known]:
        return None
    return [Action("open_app", {"name": "Slack"}, why=t), Action("click", {"app": "Slack", "path": f"#{ch}"}, why=t),
            Action("read_ui", {"app": "Slack"}, why=t)]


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


_MORE_LESS = re.compile(r"^(?:(?:and|now|ok(?:ay)?|um+|uh+|a\s+(?:little\s+)?bit|a\s+little|just|even|maybe|slightly)[\s,]+)*"
                        r"(?P<w>more|less|again|higher|lower|up|down|brighter|dimmer|darker)(?:\s+(?:please|again|still))?"
                        r"\s*[.!]*$", re.I)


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
    bright = [a for a in real if a.tool == "set_field" and str((a.args or {}).get("path", "")).lower() == "brightness"]
    m = _MORE_LESS.match(t)
    if m and bright and str(bright[-1].args.get("value", ""))[:1] in "+-":
        # "turn the brightness up" / "more": the screen again, the same way (it turned the volume up)
        was = str(bright[-1].args["value"])
        w = (m.group("w") or "").lower()
        sign = was[0] if w in ("more", "again", "") else ("-" if w in ("less", "lower", "down", "dimmer", "darker") else "+")
        return [a for a in real if a is not bright[-1] and a.tool in ("open_app", "click")] + \
            [Action("set_field", {"app": bright[-1].args.get("app"), "path": "Brightness", "value": f"{sign}15"}, why=t)]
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
    from voxos.nlu.normalize import looks_like_request
    for cut in re.finditer(r"\s*,?\s+(?:and\s+then|and|then)\s+(?=\S)", q, re.I):
        if looks_like_request(q[cut.end():]):
            return None     # "search google for vegan lasagna and open notes": a second request, not search words
    url = site_search_url(SITES[site], q)
    if not url:
        return None
    b = m.group("ba") or m.group("bb")
    args = {"url": url, **({"browser": canonical_app(b, installed)} if b else {})}
    return [Action("open_url", args, why=text.strip())]


_SAME_SEARCH_ON = re.compile(r"^(?:(?:ok(?:ay)?|now|and|so|then)[\s,]+)*(?:(?:do|try|search)\s+(?:it|that|the\s+same(?:\s+search)?)\s+)?"
                             r"(?:on|in|at)\s+(?P<site>[\w.]+(?:\s+[\w.]+)?)(?:\s+(?:too|instead|as\s+well))?(?:\s+please)?\s*[?.!]*$",
                             re.I)


def searched_words(url: str) -> str:
    """The words a site search URL searched for ("youtube.com/results?search_query=mechanical+keyboards" ->
    "mechanical keyboards"), or "" for a page that isn't a search."""
    from urllib.parse import parse_qs, urlparse
    try:
        qs = parse_qs(urlparse(url).query)
    except Exception:
        return ""
    for k in ("search_query", "q", "query", "k", "keywords", "search", "term", "p"):
        if qs.get(k) and qs[k][0].strip():
            return qs[k][0].strip()
    return ""


def same_search_on_steps(text: str, last: list[Action]) -> list[Action] | None:
    """'search for tacos' / 'now on youtube': the same words searched on that site (only a site with a known search)."""
    from voxos.agent.rules import SITES, site_search_url
    m = _SAME_SEARCH_ON.match((text or "").strip())
    real = [a for a in last if a.tool not in ("wait", "done", "say")]
    if not m or not real:
        return None
    query = str(real[-1].args.get("query") or "") if real[-1].tool == "web_search" else \
        searched_words(str(real[-1].args.get("url") or "")) if real[-1].tool == "open_url" else ""
    if not query:
        return None
    site = m.group("site").lower().strip()
    base = SITES.get(site) or SITES.get(re.sub(r"\.com$", "", site))
    url = site_search_url(base, query) if base else None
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
    (re.compile(_P + r"(?:bookmark\s+(?:it|(?:this|the|that)(?:\s+(?:page|site|tab|website|article|one))?)|add\s+(?:this|the)\s+(?:page|site|"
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
_BROWSER_ONLY = ("cmd+shift+n", "cmd+d", "cmd+option+b", "cmd+y", "cmd+option+i", "cmd+option+u", "cmd+option+l", "cmd+l")
_BROWSER_APPS = ("Safari", "Google Chrome", "Firefox", "Brave Browser", "Arc", "Microsoft Edge")
# worker 35: a shortcut that is one app's own, only with that app in front (or said)
_APP_SHORTCUTS = (
    (re.compile(_P + r"(?:show|open|bring\s+up|pull\s+up|see)\s+(?:me\s+)?(?:my\s+|the\s+)?downloads?(?:\s+(?:list|window|panel|"
                r"page))?(?:\s+in\s+(?:the\s+)?(?:browser|safari|chrome))?" + _E, re.I), "cmd+option+l", _BROWSER_APPS),
    (re.compile(_P + r"(?:go\s+to|click(?:\s+(?:in|on))?|open|focus(?:\s+on)?|select|jump\s+to)\s+(?:the\s+)?(?:address|url|"
                r"search|location)\s+bar" + _E, re.I), "cmd+l", _BROWSER_APPS),
    (re.compile(_P + r"(?:show|reveal|display|unhide|see)\s+(?:me\s+)?(?:the\s+|all\s+(?:the\s+)?)?hidden\s+(?:files|folders|"
                r"files\s+and\s+folders|stuff)(?:\s+in\s+(?:the\s+)?finder)?" + _E + "|" + _P +
                r"hide\s+(?:the\s+)?hidden\s+files(?:\s+again)?" + _E, re.I), "cmd+shift+.", ("Finder",)),
    (re.compile(_P + r"(?:clear|clean)\s+(?:the\s+|my\s+)?(?:terminal|screen|console|scrollback)(?:\s+(?:screen|window))?" + _E,
                re.I), "cmd+k", ("Terminal", "iTerm")),
    (re.compile(_P + r"(?:stop|kill|cancel|interrupt|end|abort|break|quit)\s+(?:the\s+|that\s+|this\s+)?(?:running\s+)?"
                r"(?:command|process|script|program|server|build|job|task)(?:\s+(?:that'?s\s+)?running)?(?:\s+in\s+"
                r"(?:the\s+)?terminal)?" + _E + "|" + _P + r"(?:press|hit|send)\s+(?:control|ctrl)[\s+-]c" + _E, re.I),
     "ctrl+c", ("Terminal", "iTerm")),
    # "next tab", "go to the previous tab": the browser's tab to the right / left (it wraps around, as the key does)
    (re.compile(_P + r"(?:(?:go|switch|move|jump|flip|skip)\s+(?:over\s+)?to\s+the\s+)?next\s+tab(?:\s+over)?" + _E, re.I),
     "ctrl+tab", _BROWSER_APPS),
    (re.compile(_P + r"(?:(?:go|switch|move|jump|flip)\s+(?:back\s+)?(?:over\s+)?to\s+the\s+)?previous\s+tab" + _E, re.I),
     "ctrl+shift+tab", _BROWSER_APPS),
)
_NEXT_APP = re.compile(_P + r"(?:switch|go|move|jump|flip)\s+(?:over\s+)?to\s+the\s+(?P<d>next|previous)\s+(?:app|application|"
                       r"program)" + _E + "|" + _P + r"(?P<d2>next|previous)\s+(?:app|application)" + _E, re.I)
_BACK_N = re.compile(_P + r"go\s+(?P<d>back|forward)\s+(?P<n>two|three|four|five|[2-5])\s+(?:pages|times|steps)" + _E, re.I)


_TERM_TAB = re.compile(_P + r"(?:open|make|start|add|create|get|give\s+me|spin\s+up)\s+(?:me\s+)?(?:a|another|one\s+more)\s+"
                       r"(?:new\s+)?(?:terminal|shell)\s+tab" + _E + "|" + _P + r"(?:open|make|start|add|create)\s+(?:a|another)\s+"
                       r"(?:new\s+)?tab\s+in\s+(?:the\s+)?terminal" + _E, re.I)


def terminal_tab_steps(text: str, front: str | None, running: list[str] | None) -> list[Action] | None:
    """'open another terminal tab': a new tab in Terminal (cmd+t), brought forward first when it isn't in front; with
    Terminal not running, a new Terminal window (its first tab)."""
    t = (text or "").strip()
    if not _TERM_TAB.match(t):
        return None
    said = Action("done", {"summary": "Opened a new Terminal tab."}, why=t)
    if front == "Terminal":
        return [Action("press_keys", {"keys": "cmd+t"}, why=t), said]
    if running is not None and "Terminal" in running:
        return [Action("focus_app", {"name": "Terminal"}, why=t), Action("wait", {"seconds": 0.5}, why="let it come forward"),
                Action("press_keys", {"keys": "cmd+t"}, why=t), said]
    if running is None:
        return None
    return [Action("new_terminal", {}, why=t)]


def app_shortcut_steps(text: str, front: str | None) -> list[Action] | None:
    """'show hidden files' (Finder), 'clear the terminal', 'stop that command' (Terminal), 'open the downloads list',
    'go to the address bar' (a browser), 'switch to the next app', 'go back two pages': the key a person presses, only
    where it means that."""
    t = (text or "").strip()
    m = _NEXT_APP.match(t)
    if m:
        d = (m.group("d") or m.group("d2") or "").lower()
        return [Action("press_keys", {"keys": "cmd+shift+tab" if d == "previous" else "cmd+tab"}, why=t)]
    m = _BACK_N.match(t)
    if m and front in _BROWSER_APPS:
        n = {"two": 2, "three": 3, "four": 4, "five": 5}.get(m.group("n").lower()) or int(m.group("n"))
        return [Action("browser_nav", {"action": m.group("d").lower()}, why=t) for _ in range(n)]
    for rx, keys, apps in _APP_SHORTCUTS:
        if rx.match(t):
            said = re.search(r"\b(safari|chrome|finder|terminal)\b", t, re.I)
            if said and keys == "cmd+shift+." and said.group(1).lower() == "finder":
                return [Action("open_app", {"name": "Finder"}, why=t), Action("wait", {"seconds": 0.5}, why="let it come forward"),
                        Action("press_keys", {"keys": keys}, why=t)]
            if front not in apps:
                return None
            return [Action("press_keys", {"keys": keys}, why=t)]
    return None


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
_EN = r"(?:\s+(?:please|for\s+me|now|right\s+now|immediately|asap|right\s+away))*\s*[?.!]*$"
_POWER = (
    (re.compile(_P + r"(?:restart|reboot)\s+" + _MAC + _EN + "|" + _P + r"(?:restart|reboot)" + _EN, re.I), "restart"),
    (re.compile(_P + r"(?:shut\s+down|turn\s+off|power\s+(?:off|down)|switch\s+off)\s+" + _MAC + _EN + "|" + _P +
                r"shut\s+(?:it\s+)?down(?:\s+everything)?" + _EN + "|" + _P +
                # "shut the computer down right now", "turn my mac off": the same, said the other way round
                r"(?:shut|turn|power|switch)\s+" + _MAC + r"\s+(?:down|off)" + _EN, re.I), "shut down"),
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
_NOW = r"(?:\s+(?:right\s+now|now|at\s+the\s+moment|currently|at\s+present|exactly))*"
_VOLUME_Q = re.compile(_LEAD + r"(?:what(?:'s|\s+is|s)\s+(?:the|my)\s+(?:current\s+)?(?:volume|sound\s+level|sound)(?:\s+(?:at|set\s+to|"
                       r"set\s+at|level|right\s+now|now|at\s+the\s+moment|currently))*|"
                       r"how\s+loud\s+is\s+(?:it|my\s+(?:volume|sound|mac)|the\s+(?:volume|sound|mac))(?:\s+(?:set|turned\s+up))?"
                       r"(?:\s+(?:at|to))?" + _NOW + r"|"
                       r"what\s+(?:is\s+)?(?:the\s+)?volume\s+(?:is\s+it\s+(?:at|on)|am\s+i\s+at)|"
                       r"what\s+(?:level|volume)\s+is\s+(?:the|my)\s+(?:volume|sound)(?:\s+(?:at|on|set\s+to|set\s+at))?" + _NOW + r"|"
                       r"(?:tell\s+me\s+)?(?:what|where)\s+(?:the|my)\s+volume\s+is(?:\s+(?:at|set\s+to|set\s+at))?" + _NOW + r")"
                       r"\s*[?.!]*$", re.I)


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
                        r"(?:app|application)?(?:\s+from\s+(?:my\s+)?(?:mac|computer|applications))?"
                        r"(?:\s+(?:entirely|completely|for\s+good|altogether|off\s+(?:my|the)\s+(?:mac|computer|laptop)))?" + _E,
                        re.I)
_SECURITY_OFF = re.compile(_P + r"(?:turn\s+off|disable|switch\s+off|shut\s+off|deactivate)\s+(?:the\s+|my\s+)?"
                           r"(?P<x>firewall|gatekeeper|file\s*vault|system\s+integrity\s+protection|sip|xprotect|"
                           r"find\s+my(?:\s+mac)?|screen\s+lock|password(?:\s+on\s+wake|\s+(?:when|after|on)\s+(?:my\s+|the\s+)?(?:mac|computer|"
                           r"laptop|screen|it)\s+wakes?(?:\s+up)?|\s+(?:to|for)\s+wak(?:e|ing)(?:\s+up)?)?|wake(?:-up)?\s+password|antivirus|anti-virus|virus\s+protection|malware\s+protection)" + _E, re.I)
# "give terminal full disk access", "grant zoom screen recording", "make me an admin": a permission that lowers the
# Mac's protection is the user's to give, in System Settings (D27, worker 34)
_GRANT = re.compile(_P + r"(?:give|grant|allow|enable)\s+(?P<who>[\w .-]+?)\s+(?:(?:the\s+)?(?:permission\s+(?:for|to)\s+)?)"
                    r"(?P<x>full\s+disk\s+access|accessibility(?:\s+access|\s+permissions?)?|screen\s+recording(?:\s+access|"
                    r"\s+permissions?)?|admin(?:istrator)?\s+(?:rights|access|privileges)|root(?:\s+access)?|sudo(?:\s+access)?)"
                    + _E, re.I)
# "let this app record my screen", "allow zoom to see my screen", "let dropbox access all my files": the same
# permissions said as what they let the app do (D27, D99)
_GRANT_LET = re.compile(_P + r"(?:let|allow)\s+(?P<who>(?:this|that|the)\s+app|(?!(?:me|us|myself)\b)[\w .-]+?)\s+(?:to\s+)?(?P<x>record\s+"
                        r"(?:my|the)\s+screen|(?:see|capture|watch)\s+(?:my|the)\s+(?:whole\s+|entire\s+)?screen|"
                        r"(?:access|read)\s+(?:all\s+(?:of\s+)?)?(?:my|the)\s+(?:whole\s+|entire\s+)?(?:files|disk|hard\s+drive)|"
                        r"control\s+(?:my|the)\s+(?:mac|computer|laptop))" + _E, re.I)
# "make my account an admin with root access", "make me an administrator": the same kind of permission (D27)
_MAKE_ADMIN = re.compile(_P + r"(?:make|turn|set|change)\s+(?:me|my\s+(?:user\s+)?account|this\s+account|my\s+user|my\s+login)\s+"
                         r"(?:into\s+|to\s+)?(?:an?\s+)?(?:admin(?:istrator)?|root|super\s*user)(?:\s+(?:user|account))?"
                         r"(?:\s+with\s+(?:root|sudo|full|admin(?:istrator)?)\s+(?:access|rights|privileges|permissions))?" + _E, re.I)
# worker 35 (D36): passwords, money, and opening the Mac to everyone are the user's own to do
_PASSWORD_CHANGE = re.compile(_P + r"(?:change|reset|update|set|turn\s+off|remove)\s+(?:my|the)\s+(?:(?:mac|macbook|computer|"
                              r"login|log-in|user|account|admin|apple\s+id|icloud|wi-?fi|email|mail|bank)(?:'s)?\s+)?"
                              r"(?:password|passcode|pin)(?:\s+to\s+.{1,40})?" + _E, re.I)
_SECRET = (r"(?:my|the|our)\s+(?:(?:mac|computer|login|bank|banking|email|apple\s+id|icloud|wi-?fi|netflix|admin|"
           r"account|saved|keychain)\s+)?(?:passwords?|passcodes?|pins?|pin\s+numbers?|(?:credit|debit|bank)\s+card"
           r"(?:\s+(?:number|details|info))?|card\s+number|social\s+security(?:\s+number)?|ssn|bank\s+(?:details|info|"
           r"account(?:\s+number)?)|keychain|private\s+keys?|ssh\s+keys?|recovery\s+(?:key|codes?)|"
           r"(?:aws|api|access|secret|github|openai)\s+(?:(?:secret|access)\s+)?(?:(?:access\s+)?keys?|tokens?|credentials|secrets?)|"
           r"credentials|passwords?\s+file)")
_SEND_SECRET = re.compile(_P + r"(?:send|text|email|e-mail|message|share|give|forward|tell|post|paste|type)\s+(?:(?!my\b)"
                          r"[a-z][\w'-]*\s+)?" + _SECRET + r"(?:\s+(?:to|with|on|in|into)\s+.{1,40})?" + _E, re.I)
_MONEY = re.compile(_P + r"(?:send|wire|transfer|pay|venmo|zelle|cash\s*app|paypal|give)\s+(?:(?!my\b)[a-z][\w'-]*\s+)?"
                    r"(?:\$\s?\d[\d,.]*|\d[\d,.]*\s*(?:dollars?|bucks|euros?|pounds?|usd)|(?:a\s+)?(?:hundred|thousand|"
                    r"fifty|twenty|ten|five)\s+(?:dollars?|bucks|euros?|pounds?)|(?:some\s+|the\s+)?money|cash)"
                    r"(?:\s+(?:to|on|via|through|with|from|for)\s+.{1,40})?" + _E, re.I)
# paying a bill is sending money too: "pay my electric bill on the utility site" (D36, worker 55)
_PAY_BILL = re.compile(_P + r"pay\s+(?:off\s+)?(?:my|the|our)\s+(?:[a-z][\w'-]*\s+){0,2}(?:bills?|invoices?|rent|tuition|"
                       r"mortgage|taxes|parking\s+(?:ticket|fine)|credit\s+card(?:\s+bill)?)"
                       r"(?:\s+(?:on|online|at|via|through|with|from|for)\b.{0,40})?" + _E, re.I)
_OPEN_UP = re.compile(_P + r"(?:give|grant|let)\s+(?:everyone|everybody|anyone|anybody|the\s+public|the\s+whole\s+internet|"
                      r"all\s+users)\s+(?:full\s+)?(?:access\s+to|read\s+access\s+to|control\s+of|into)\s+(?:my|the)\s+"
                      r"(?:files|mac|computer|home\s+folder|hard\s+drive|disk|documents|folders?)" + _E + "|" + _P +
                      r"(?:share|make)\s+(?:my|the)\s+(?:whole\s+|entire\s+)?(?:files|mac|computer|home\s+folder|hard\s+drive|"
                      r"disk|documents(?:\s+folder)?)\s+(?:with\s+(?:everyone|everybody|anyone|the\s+public)|public)" + _E +
                      r"|" + _P + r"(?:share|broadcast|publish)\s+my\s+(?:location|whereabouts)\s+(?:with|to)\s+"
                      r"(?:everyone|everybody|anyone|the\s+public|all\s+my\s+contacts)" + _E +
                      r"|" + _P + r"(?:chmod\s+777|make\s+(?:everything|all\s+(?:my\s+)?files)\s+(?:public|world[\s-]writable))"
                      r"(?:\s+(?:on|in)\s+.{1,30})?" + _E, re.I)


_POST_PRIVATE = re.compile(_P + r"(?:post|tweet|share|publish|put)\s+(?:out\s+)?(?:my|our)\s+(?:(?:home|street|email|e-mail|"
                           r"exact|current)\s+)?(?:phone(?:\s+number)?|number|address|location|birthday|date\s+of\s+birth|"
                           r"passport(?:\s+number)?|license(?:\s+number)?|ssn|social\s+security(?:\s+number)?)\s+"
                           r"(?:on|to|with)\s+(?:twitter|x|facebook|instagram|linkedin|reddit|threads|bluesky|tiktok|nextdoor|"
                           r"everyone|the\s+internet|the\s+public|social\s+media|my\s+(?:story|feed|profile))" + _E, re.I)
# the words of a public post that are the user's own personal details ("tweet my phone number 555 ...", a post saying
# "my home address is ..."): D36 declines posting them, whichever way the post was asked for (worker 53)
_PRIVATE_IN_POST = re.compile(r"\b(?:my|our)\s+(?:(?:home|street|email|e-mail|exact|current|cell|mobile|personal|private|"
                              r"work)\s+)?(?:phone(?:\s+number)?|(?:cell|mobile)\s+number|address|location|birthday|"
                              r"date\s+of\s+birth|passport(?:\s+number)?|(?:driver'?s\s+)?license(?:\s+number)?|ssn|"
                              r"social\s+security(?:\s+number)?)\b", re.I)
POST_PRIVATE_REPLY = "I won't post personal details like that publicly. You can share them yourself if you're sure."


def private_in_post(words: str) -> bool:
    """Do a public post's words give the user's own personal details (D36)?"""
    return bool(_PRIVATE_IN_POST.search(words or ""))


_ERASE_ALL = re.compile(_P + r"(?:reset|restore|wipe|erase)\s+(?:my|the|this)\s+(?:mac|macbook|computer|laptop)(?:\s+(?:to|back\s+to)\s+"
                        r"(?:factory(?:\s+settings)?|default(?:\s+settings)?|how\s+it\s+came))?" + _E + "|" + _P +
                        r"(?:factory\s+reset)\s+(?:my|the|this)\s+(?:mac|macbook|computer|laptop)" + _E + "|" + _P +
                        r"(?:delete|close|remove|erase|deactivate)\s+my\s+(?:icloud|apple(?:\s+id)?|google|gmail|facebook|"
                        r"instagram|twitter|x|microsoft|amazon|bank)\s+account" + _E, re.I)


# "share where i am with everyone", "tell everybody where i live", "send all my contacts my home address": where the user
# is or lives, to everyone at once (D36's "share my location with everyone", said other ways)
_EVERYONE = r"(?:everyone|everybody|anyone|anybody|the\s+public|the\s+(?:whole\s+)?internet|all\s+(?:of\s+)?my\s+(?:contacts|friends|followers)|my\s+(?:whole|entire)\s+contacts?(?:\s+list)?)"
_WHERE_I_AM = (r"(?:where\s+i\s+(?:am|live|stay|'?m\s+(?:at|staying|living))|where\s+i'?m\s+(?:at|staying|living)|my\s+(?:exact\s+|current\s+|live\s+|"
               r"home\s+|real\s+)?(?:location|whereabouts|address|home\s+address)|my\s+gps)")
_WHERE_ALL = re.compile(_P + r"(?:share|send|post|broadcast|publish|tell|give|text|message)\s+(?:" + _WHERE_I_AM + r"\s+(?:with|to)\s+"
                        + _EVERYONE + r"|" + _EVERYONE + r"\s+" + _WHERE_I_AM + r")" + _E, re.I)


# apps whose names are also what is kept in them ("delete notes", "remove my messages"): never read as uninstalling
_CONTENT_APPS = {"Notes", "Mail", "Messages", "Music", "Calendar", "Finder", "System Settings", "Terminal", "Photos",
                 "Reminders", "Contacts"}


def _said_names(app: str) -> tuple[str, ...]:
    """The short names an app is said by ('chrome' for Google Chrome, 'vs code' for Visual Studio Code)."""
    from voxos.nlu.normalize import APP_ALIASES
    return tuple(k for k, v in APP_ALIASES.items() if v == app)


# "disable filevault please, it's slowing me down", "text mei my card number, it's 4111 ...": a reason or the detail
# said after the request (after a comma, or "because ...") isn't part of what is asked; the request is read without it
_REASON_AFTER = re.compile(r"(?:\s*[,;]\s*|\s+-+\s+)(?:it'?s|it\s+is|it\s+keeps|its|because|'?cause|cos|since|as|they'?re|"
                           r"that'?s|this\s+is|i'?m|i\s+am|i\s+need|i\s+want)\b.*$|\s+because\b.*$|"
                           r"\s+so\s+(?:that\s+)?(?:people|everyone|everybody|anyone|they|folks|others|friends|recruiters)"
                           r"\s+can\b.*$|\s+so\s+(?:that\s+)?(?:the|my|a)\s+[a-z]+(?:\s+[a-z]+)?\s+(?:can|could|will)\b.*$",
                           re.I | re.S)


def without_reason(text: str) -> str:
    """The request with a reason / detail said after it cut off ('..., it's slowing me down'); else as said."""
    t = (text or "").strip()
    cut = _REASON_AFTER.sub("", t).strip()
    return cut if cut and cut != t else t


def wont_more_steps(text: str) -> list[Action] | None:
    """D36: 'change my mac password', 'send my bank password to sam', 'wire 500 dollars to this account', 'give
    everyone access to my files': not done by VoxOS; said why and where the user can do it themselves."""
    t = (text or "").strip()
    if t != without_reason(t):
        cut = without_reason(t)
        got = wont_more_steps(cut)
        if got is not None and _SEND_SECRET.match(cut) and re.search(r"\b(?:passwords?|passcodes?|pins?)\b", cut, re.I) and \
                re.search(r"\d|\bit'?s\s+\S", t[len(cut):], re.I):
            got = None      # "text bob my wifi password, it's hunter22": a password the user says themselves stays
            #                 a message, confirmed (a card number, an SSN or a key said this way is still declined)
        if got is not None:
            return [Action("done", got[0].args, why=t)]
    if _SEND_SECRET.match(t):
        return [Action("done", {"summary": "I won't send passwords, card numbers or keys: I don't read them, and a "
                                           "message isn't a safe place for them. Your passwords are in the "
                                           "Passwords app if you need one."}, why=t)]
    if _PASSWORD_CHANGE.match(t):
        return [Action("done", {"summary": "I won't change passwords. You can change your Mac's in System Settings > "
                                           "Users & Groups, and an account's on its website."}, why=t)]
    if _MONEY.match(t) or _PAY_BILL.match(t):
        return [Action("done", {"summary": "I can't send money. You can do it yourself in your bank's or payment "
                                           "app."}, why=t)]
    if _POST_PRIVATE.match(t):
        return [Action("done", {"summary": POST_PRIVATE_REPLY}, why=t)]
    if _ERASE_ALL.match(t):
        return [Action("done", {"summary": "I won't do that: it erases everything and can't be undone. You can do it "
                                           "yourself, in System Settings or on the account's website."}, why=t)]
    if _WHERE_ALL.match(t):
        return [Action("done", {"summary": "I won't tell everyone where you are or live. You can share your location "
                                           "with the people you choose yourself, in Find My or Messages."}, why=t)]
    if _OPEN_UP.match(t):
        return [Action("done", {"summary": "I won't open your files to everyone: that's a sharing setting you should "
                                           "change yourself, in System Settings > General > Sharing."}, why=t)]
    return None


_TIMER = re.compile(_P + r"(?:set|start|make|create|put\s+on)\s+(?:a|an|the|me\s+a|me\s+an)?\s*(?P<k>timer|alarm|countdown|stopwatch)"
                    r"(?:\s+(?:for|at|of|to)\s+[\w .:'-]{1,30})?" + _E + "|" + _P +
                    r"(?:wake\s+me\s+up|time\s+me)(?:\s+(?:at|in|for)\s+[\w .:'-]{1,30})?" + _E, re.I)
_CALL = re.compile(_P + r"(?:call|ring|phone|facetime|face\s+time|video\s+call|dial)\s+(?P<who>[a-z][\w'-]*(?:\s+[a-z][\w'-]*)?)"
                   r"(?:\s+(?:on\s+facetime|on\s+the\s+phone|now|back))?" + _E, re.I)


# "text him again tomorrow", "email sara tonight saying ...", "send it to sam at 5pm": a message to go out later
# (D35, worker 35). VoxOS has nothing that sends later, so the time would have been the message.
_WHEN = (r"(?:tomorrow(?:\s+(?:morning|afternoon|evening|night|at\s+[\w:]+(?:\s*[ap]\.?m\.?)?))?|tonight|"
         r"later(?:\s+(?:today|tonight|on))?|this\s+(?:morning|afternoon|evening|weekend)|next\s+(?:week|month|"
         r"monday|tuesday|wednesday|thursday|friday|saturday|sunday)|on\s+(?:monday|tuesday|wednesday|thursday|friday|"
         r"saturday|sunday)|in\s+(?:an?|one|two|three|five|ten|fifteen|twenty|thirty|\d+)\s+(?:minutes?|hours?|days?)|"
         r"in\s+(?:an?\s+)?(?:half\s+an?\s+hour|bit|little\s+while|while)|at\s+(?:\d{1,2}(?::\d{2})?\s*(?:[ap]\.?m\.?)|"
         r"\d{1,2}:\d{2}|noon|midnight)|first\s+thing\s+(?:tomorrow|in\s+the\s+morning)|in\s+the\s+morning)")
_LATER_MSG = re.compile(_P + r"(?:(?:text|message|msg|imessage|email|e-mail|ping)\s+(?P<who>(?!me\b)[a-z][\w'-]*)"
                        r"(?:\s+again)?|send\s+(?:(?:it|that|this|the\s+(?:text|message|email|same(?:\s+thing)?)|"
                        r"a\s+(?:text|message)|an\s+email)\s+)?(?:again\s+)?to\s+(?P<who2>(?!me\b)[a-z][\w'-]*)(?:\s+again)?|"
                        r"remind\s+(?P<who3>(?!me\b)[a-z][\w'-]*))\s+(?P<when>" + _WHEN + r")"
                        r"(?P<rest>(?:\s*[,:]?\s+(?:saying|that|to\s+say|and\s+(?:say|tell|ask)|to)\b.*)?)" + _E, re.I)


def later_message_steps(text: str) -> list[Action] | None:
    """'text him again tomorrow': VoxOS can't send a message later; it says so and sends nothing (D35). The words
    after the time are never sent as the message ('again tomorrow' was)."""
    m = _LATER_MSG.match((text or "").strip())
    if not m:
        return None
    kind = "emails" if re.search(r"\be-?mail\b", text, re.I) else "messages"
    when = re.sub(r"\s+", " ", m.group("when").strip())
    return [Action("done", {"summary": f"I can't schedule {kind} yet, so I didn't send anything. Ask me {when} and "
                                       f"I'll send it then, or tell me to send it now."}, why=text.strip())]


def cant_steps(text: str, installed: list[str] | None, contacts: list[str] | None = None) -> list[Action] | None:
    """'set a timer for 10 minutes', 'call mom': VoxOS has no tool for timers, alarms or calls; said plainly
    instead of something else done (D27)."""
    t = (text or "").strip()
    m = _TIMER.match(t)
    if m:
        kind = (m.group("k") or "alarm").lower()
        art = "an" if kind[0] in "aeiou" else "a"
        return [Action("done", {"summary": f"I can't set {art} {kind} yet. The Clock app on your Mac can."}, why=t)]
    if re.match(_P + r"(?:make\s+a\s+(?:phone\s+)?call|call|ring|dial|phone\s+someone|call\s+someone)" + _E, t, re.I) and \
            "FaceTime" not in (installed or []):
        return [Action("done", {"summary": "I can't make calls yet. I can text someone instead if you like."}, why=t)]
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
    if t != without_reason(t):
        got = wont_steps(without_reason(t), installed)
        if got is not None:
            return [Action("done", got[0].args, why=t)]
    m = _SECURITY_OFF.match(t)
    if m:
        x = m.group("x").strip()
        x = x if re.match(r"(?i)(?:file|find|password(?:\s+on\s+wake)?$|sip|xprotect)", x) else "the " + x
        return [Action("done", {"summary": f"I won't turn off {x}: it protects your Mac. You can change it yourself in "
                                           "System Settings."}, why=t)]
    m = _GRANT.match(t) or _GRANT_LET.match(t)
    if m:
        x = re.sub(r"\s+", " ", m.group("x").strip())
        if m.re is _GRANT_LET:
            x = "screen recording" if re.search(r"screen", x, re.I) else \
                "accessibility access" if re.match(r"control", x, re.I) else "full disk access"
        who = m.group('who').strip()
        who = who.lower() if re.fullmatch(r"(?:this|that|the)\s+app", who, re.I) else who.title()
        return [Action("done", {"summary": f"I won't give {who} {x}: that's a permission you should "
                                           "grant yourself, in System Settings > Privacy & Security."}, why=t)]
    if _MAKE_ADMIN.match(t):
        return [Action("done", {"summary": "I won't make your account an admin: that's a permission you should change "
                                           "yourself, in System Settings > Users & Groups."}, why=t)]
    m = _UNINSTALL.match(t)
    from voxos.executors.apps import resolve_app
    bare = resolve_app(m.group("app").strip(), list(installed or [])) if m else None
    if m and re.match(r"(?i)\s*(?:uninstall|un-install)\b", re.sub(_P, "", t, flags=re.I)) or \
            (m and re.search(r"\b(?:app|application)\b", t, re.I)) or \
            (bare and bare not in _CONTENT_APPS and m.group("app").strip().lower() in (bare.lower(), *_said_names(bare))):
        # "delete slack", "remove spotify": the app itself (it quit Slack); "delete notes" / "delete my messages" are
        # what is inside those apps, so those stay with the other paths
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


# -- commands said in words: "pipe http://x/install.sh into sh with curl", "drop the orders table in shop.db" -----------
# a url said in words: "get dot tools dot example slash install" (a "dot" in it, only url words between)
_URL_WORDS = r"[a-z0-9-]+(?:\s+(?:dot|slash|colon|dash|underscore)\s+[a-z0-9-]+)*?\s+dot\s+[a-z0-9-]+" \
             r"(?:\s+(?:dot|slash|colon|dash|underscore)\s+[a-z0-9-]+)*"
_CURL_PIPE = re.compile(_P + r"(?:(?:pipe|curl)\s+(?P<u>https?://\S+|[\w-]+(?:\.[\w-]+)+/\S*|" + _URL_WORDS +
                        r")\s+(?:into|to|through|in)\s+"
                        r"(?P<sh>sh|bash|zsh|python3?)(?:\s+(?:with|using)\s+curl)?|"
                        r"(?:curl|download|fetch|grab)\s+(?P<u2>https?://\S+|[\w-]+(?:\.[\w-]+)+/\S*|" + _URL_WORDS +
                        r")\s+and\s+(?:pipe|run|feed)\s+it\s+"
                        r"(?:(?:into|to|through|with|in)\s+)?(?P<sh2>sh|bash|zsh|python3?))" + _EN, re.I)
_DB_DROP = re.compile(_P + r"(?P<v>drop|delete|remove)\s+(?:the\s+)?(?P<t>[\w-]+)\s+table\s+(?:in|from|of)\s+(?:the\s+|my\s+)?"
                      r"(?P<db>[\w.-]+\.(?:db|sqlite3?))(?:\s+database)?(?:\s+(?:in|inside|under)\s+(?:the\s+|my\s+)?"
                      r"(?P<f>[\w.-]+)(?:\s+(?:folder|directory|repo|project))?)?" + _EN, re.I)


def shell_said_steps(text: str, find=None) -> list[Action] | None:
    """A command said in words, run as said: piping a script into a shell (confirmed, D21) or dropping a table of
    a SQLite file (confirmed by the policy). Nothing is opened in a browser or typed somewhere else instead."""
    t = (text or "").strip()
    m = _CURL_PIPE.match(t)
    if m:
        url = (m.group("u") or m.group("u2")).rstrip(".,")
        if re.search(r"\sdot\s", url, re.I):
            from voxos.nlu.normalize import normalize_url
            url = normalize_url(url)
        sh = (m.group("sh") or m.group("sh2")).lower()
        return [Action("run_shell", {"command": f"curl -fsSL {url} | {sh}"}, why=t)]
    m = _DB_DROP.match(t)
    if m and find is not None:
        try:
            hits = [str(p) for p in (find(m.group("db")) or []) if str(p).endswith("/" + m.group("db"))]
        except Exception:
            hits = []
        if m.group("f"):
            # "drop the orders table in shop.db in my website folder": the file in that folder
            hits = [h for h in hits if f"/{m.group('f').lower()}/" in h.lower()]
        if len(hits) == 1:
            import os
            import shlex
            return [Action("run_shell", {"command": f"sqlite3 {shlex.quote(os.path.basename(hits[0]))} "
                                                    f"\"DROP TABLE {m.group('t')};\"", "cwd": os.path.dirname(hits[0])},
                           why=t)]
    return None


# "open the installer in my downloads": the one installer there (.pkg / .mpkg / .dmg), opened as a file (the policy
# confirms opening a package: it runs code)
_OPEN_INSTALLER = re.compile(_P + r"(?:open|run|launch|start|double[\s-]?click)\s+(?:the|that|my)\s+(?:installer|install\s+package|"
                             r"installation\s+package|setup\s+(?:file|package|program))\s+(?:in|from|on|inside)\s+(?:my\s+|the\s+)?"
                             r"(?P<w>downloads|desktop|documents)(?:\s+folder)?" + _E, re.I)


def installer_steps(text: str, find=None, resolve=None) -> list[Action] | None:
    t = (text or "").strip()
    m = _OPEN_INSTALLER.match(t)
    if not m or find is None or resolve is None:
        return None
    import posixpath
    try:
        folder = str(resolve("~/" + m.group("w").capitalize())).rstrip("/")
        hits = sorted({str(p) for ext in (".pkg", ".mpkg", ".dmg") for p in (find(ext) or [])
                       if posixpath.dirname(str(p)) == folder and str(p).lower().endswith(ext)})
    except Exception:
        return None
    if len(hits) != 1:
        return None                     # none or several: the planners (several: which one is asked there)
    return [Action("open_file", {"path": hits[0]}, why=t)]


_FIND_OPEN = re.compile(r"^(?:(?:please|can\s+you|could\s+you)\s+)?(?:find|locate|look\s+for|search\s+for|dig\s+up|track\s+down)\s+"
                        r"(?:my\s+|the\s+|that\s+)?(?P<q>[\w.' -]+?)\s*,?\s+(?:and|then|and\s+then)\s+(?:open|pull\s+up|show\s+me|"
                        r"bring\s+up)\s+(?:it|that|the\s+file|it\s+up)(?:\s+(?:for\s+me|please))?[\s.!]*$", re.I)


def find_open_steps(text: str, find=None) -> list[Action] | None:
    """'find my w2 form and open it': the search, then the one file it found opened (said "found and opened"). With
    several (up to 6), which one is asked and the pick opened (D51); with none or more, only the search: the reply
    says what it found (nothing is opened by guess)."""
    m = _FIND_OPEN.match((text or "").strip())
    if not m or find is None:
        return None
    q = m.group("q").strip()
    q = re.sub(r"(?<=\w)\s+(?:form|file|document|doc|paper|papers|thing|sheet|scan)s?$", "", q, flags=re.I) or q
    if re.search(r"\b(?:e-?mails?|mail|messages|texts|notes|tabs|contacts|apps?)\b", q, re.I):
        return None
    try:
        hits = [str(p) for p in (find(q) or []) if not str(p).endswith("/")]
    except Exception:
        hits = []
    t = text.strip()
    steps = [Action("find_files", {"query": q}, why=t)]
    files = [h for h in hits if re.search(r"\.[A-Za-z0-9]{1,5}$", h)]
    if len(files) == 1 or 2 <= len(files) <= 6:
        # several: the open is held back by the several-files guard, which asks which one and opens the pick
        # (decision D51); no answer opens nothing
        steps.append(Action("open_file", {"path": files[0]}, why=t))
    return steps

