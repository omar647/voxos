"""Requests said as a condition: "if bluetooth is on, turn it off", "if spotify is open quit it, otherwise open
notes", "if I have a note called shopping, add bread to it, otherwise make one" (decision D53).

The condition is checked on the Mac as it is now (a setting, an app running, music playing, a note or a file being
there, the volume), and only the branch that applies is done: the other is never run. "it" / "one" in a branch is
the thing the condition named ("turn it off" -> "turn bluetooth off"). A condition VoxOS can't check (a setting the
backend can't read, something it has no way to look at) is left to the planners, as before; a branch that doesn't
apply with no "otherwise" is said ("Bluetooth is already off, so I didn't turn it off.").
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_LEAD = r"^(?:(?:ok(?:ay)?|so|and|now|please|hey|um+|uh+|vox)[\s,]+)*(?:(?:can|could)\s+you\s+)?"
_IF = r"(?:if|when|in\s+case|provided)\s+"
_ELSE = re.compile(r"\s*[,;.]?\s+(?:and\s+)?(?:otherwise|else|or\s+else|if\s+not|if\s+it\s+(?:is|'s)n'?t|"
                   r"if\s+(?:it|they|there)\s+(?:isn'?t|aren'?t|is\s+not))\s*,?\s+", re.I)
_NEG = r"(?:isn'?t|is\s+not|'?s\s+not|aren'?t|are\s+not)"
_IS = r"(?:is|'s|are)"

_SETTING = re.compile(r"(?:the\s+|my\s+)?(?P<s>wi-?\s?fi|bluetooth)\s+(?P<neg>" + _NEG + r"|" + _IS + r")\s+(?:still\s+|currently\s+)?"
                      r"(?:turned\s+)?(?P<v>on|off|enabled|disabled|connected|disconnected)\b", re.I)
_MODE = re.compile(r"(?:(?:the\s+mac|it|the\s+screen|my\s+mac)\s+(?P<neg>" + _NEG + r"|" + _IS + r")\s+(?:in|on|using)\s+"
                   r"(?P<m>dark|light)\s+mode|(?P<m2>dark|light)\s+mode\s+(?P<neg2>" + _NEG + r"|" + _IS + r")\s+"
                   r"(?:turned\s+)?(?P<v>on|off|enabled|disabled))\b", re.I)
_MUSIC = re.compile(r"(?:the\s+)?(?P<s>music|song|something|anything|a\s+song|spotify|music\s+app)\s+(?P<neg>" + _NEG + r"|" + _IS +
                    r")\s+(?:currently\s+|still\s+)?(?P<v>playing|paused|stopped|on)\b|(?P<none>nothing)\s+is\s+playing\b", re.I)
_APP = re.compile(r"(?P<a>[a-z][\w .&-]{1,30}?)\s+(?P<neg>" + _NEG + r"|" + _IS + r")\s+(?:still\s+|already\s+)?"
                  r"(?P<v>open|running|launched|closed|not\s+running)\b", re.I)
_NOTE = re.compile(r"(?:i\s+(?P<neg>have|don'?t\s+have|do\s+not\s+have|have\s+no|haven'?t\s+got|have\s+got|got)|there'?s|there\s+is|"
                   r"there\s+(?P<neg2>isn'?t|is\s+no))\s+(?:a|an|any|already\s+a)?\s*notes?\s+(?:called|named|titled)\s+"
                   r"(?P<t>[\w' -]{1,40}?)(?=\s*,|\s+(?:then\s+)?(?:add|put|append|make|create|open|delete|read|show|write|"
                   r"jot|rename|text|send)\b)", re.I)
_FILE = re.compile(r"(?:there'?s|there\s+is|i\s+have)\s+(?:a|an|any)\s+(?:file\s+)?(?:called\s+|named\s+)?(?P<f>[\w.-]+\.[a-z0-9]{1,5})"
                   r"(?:\s+(?:in|on)\s+(?:my\s+|the\s+)?(?P<w>[\w .~-]+?))?(?=\s*,|\s+(?:then\s+)?[a-z]+\b)", re.I)
_VOL = re.compile(r"(?:the\s+)?(?:volume|sound)\s+(?:is\s+)?(?P<op>above|over|higher\s+than|more\s+than|louder\s+than|"
                  r"below|under|lower\s+than|less\s+than|quieter\s+than|at\s+least|at\s+most)\s+(?P<n>\d{1,3})(?:\s*(?:percent|%))?"
                  r"|(?:the\s+)?(?P<ms>sound|volume|mac|audio)\s+(?P<neg>" + _NEG + r"|" + _IS + r")\s+(?P<mv>muted|on\s+mute)", re.I)


@dataclass
class Cond:
    kind: str           # setting | mode | music | app | note | file | volume | mute
    subject: str        # what "it" is in a branch
    want: object        # the state the condition asks about
    negated: bool
    then: str
    other: str | None
    said: str           # the condition as said, for the reply


def _split(rest: str) -> tuple[str, str | None]:
    m = _ELSE.search(rest)
    if not m:
        return rest.strip(" ,."), None
    return rest[:m.start()].strip(" ,."), rest[m.end():].strip(" ,.")


def parse(text: str, installed: list[str] | None = None) -> Cond | None:
    t = (text or "").strip().rstrip("?!.")
    m0 = re.match(_LEAD + _IF, t, re.I)
    if not m0:
        return None
    body = t[m0.end():]
    for kind, rx in (("note", _NOTE), ("file", _FILE), ("volume", _VOL), ("setting", _SETTING), ("mode", _MODE),
                     ("music", _MUSIC), ("app", _APP)):
        m = rx.match(body)
        if not m:
            continue
        rest = body[m.end():]
        rest = re.sub(r"^\s*,?\s*(?:then\s+)?", "", rest, flags=re.I)
        if not rest.strip():
            return None
        then, other = _split(rest)
        if not then:
            return None
        said = body[:m.end()].strip(" ,")
        neg = bool(re.match(r"(?:isn|is\s+not|'?s\s+not|aren|are\s+not|don|do\s+not|have\s+no|haven)", (m.groupdict().get("neg")
                                                                                                     or ""), re.I))
        if kind == "setting":
            s = "Wi-Fi" if "fi" in m.group("s").lower() else "Bluetooth"
            on = m.group("v").lower() in ("on", "enabled", "connected")
            return Cond(kind, s, on, neg, then, other, said)
        if kind == "mode":
            mode = (m.group("m") or m.group("m2")).lower()
            neg = bool(re.match(r"(?:isn|is\s+not|'?s\s+not)", (m.group("neg") or m.group("neg2") or ""), re.I))
            want_dark = mode == "dark"
            if m.group("v") and m.group("v").lower() in ("off", "disabled"):
                want_dark = not want_dark
            return Cond(kind, "dark mode" if mode == "dark" else "light mode", want_dark, neg, then, other, said)
        if kind == "music":
            if m.group("none"):
                return Cond(kind, "the music", True, True, then, other, said)
            playing = m.group("v").lower() in ("playing", "on")
            return Cond(kind, "the music", playing, neg, then, other, said)
        if kind == "app":
            from voxos.executors.apps import resolve_app
            name = re.sub(r"^(?:the\s+|my\s+)", "", m.group("a").strip(), flags=re.I)
            app = resolve_app(name, list(installed or [])) if installed else None
            if not app:
                return None
            running = m.group("v").lower() in ("open", "running", "launched")
            return Cond(kind, app, running, neg, then, other, said)
        if kind == "note":
            neg = bool(re.match(r"(?:don|do\s+not|have\s+no|haven)", m.group("neg") or "", re.I)) or bool(m.group("neg2"))
            return Cond(kind, m.group("t").strip(), True, neg, then, other, said)
        if kind == "file":
            return Cond(kind, m.group("f"), (m.group("w") or "").strip() or None, False, then, other, said)
        if kind == "volume":
            if m.group("mv"):
                return Cond("mute", "the sound", True, neg, then, other, said)
            return Cond(kind, "the volume", (m.group("op").lower(), int(m.group("n"))), False, then, other, said)
    return None


# "open spotify and if it's quiet turn it up to sixty", "if it's raining, close the blinds": a part said only if
# something holds. A condition parse() / holds() can't take is never done unconditionally by the rules (worker 66:
# the volume was turned up and Spotify never opened); the LLM planners take it. Not "if you can" (politeness), not
# "if" inside a message's or a note's words ("text sam that if he's late ...", "ask him if ..."), not "check if ...".
_ANY_IF = re.compile(r"(?:^" + _LEAD[1:] + r"|[,;]\s*(?:and\s+|then\s+|but\s+)*|\s(?:and|then|but|so)\s+(?:then\s+|only\s+)?|"
                     r"(?<=\w)\s+(?=(?:only\s+)?(?:if|unless)\s))"
                     r"(?:only\s+)?(?:if|unless)\s+(?P<c>\S.*)$", re.I)
_POLITE_IF = re.compile(r"(?:you\s+(?:can|could|would|will|want|wanna|like|have\s+(?:a\s+)?(?:time|chance|a\s+sec\w*|a\s+minute)|"
                        r"don'?t\s+mind|get\s+a\s+(?:chance|sec\w*))|possible|needed|necessary|so|not|any|"
                        r"(?:it'?s|it\s+is|that'?s|that\s+is)(?:n'?t|\s+not)?\s+(?:not\s+)?(?:too\s+much|no\s+(?:trouble|bother|problem)|"
                        r"(?:a\s+)?(?:trouble|bother|problem|hassle))|that'?s\s+"
                        r"(?:ok(?:ay)?|alright|fine)|it'?s\s+(?:ok(?:ay)?|alright|fine)|i\s+(?:may|might))\b", re.I)
_SAID_WORDS = re.compile(r"\b(?:that|saying|says|say|said|asking|ask|asks|tell|telling|write|writing|type|typing|dictate|"
                         r"search|searching|google|look\s+up|find|play|what|see|check|wonder|know|"
                         r"notes?|remind(?:er)?|message|reply|text|txt|e-?mail|mail|post|tweet|whether)\b|[:\"\u201c]", re.I)


def condition_said(text: str) -> str | None:
    """The condition said in the request ("it's quiet"), or None. (Agent._conditional checks the ones parse() reads
    and holds() can look at; any other is left to the LLM planners.)"""
    t = (text or "").strip().rstrip("?!.")
    m = _ANY_IF.search(t)
    if not m:
        return None
    before, cond = t[:m.start()], m.group("c")
    if _POLITE_IF.match(cond) or _SAID_WORDS.search(before):
        return None
    said = re.split(r"\s*,\s*|\s+(?:then|turn|set|open|close|quit|play|pause|mute|text|send|make|put|add|start|"
                    r"switch|go|show|take)\b", cond, maxsplit=1, flags=re.I)[0].strip()
    return said or cond


def holds(c: Cond, backend) -> bool | None:
    """Whether the condition is true now, or None when it can't be checked."""
    try:
        if c.kind in ("setting", "mode"):
            fn = getattr(backend, "setting_state", None)
            if not callable(fn):
                return None
            if c.kind == "setting":
                v = fn("wifi" if c.subject == "Wi-Fi" else "bluetooth")
                if v is None:
                    return None
                r = bool(v) == bool(c.want)
            else:
                v = fn("appearance")
                if v is None:
                    return None
                r = (str(v).lower() == "dark") == bool(c.want)
        elif c.kind == "music":
            fn = getattr(backend, "is_playing", None)
            if not callable(fn):
                return None
            v = fn()
            if v is None:
                return None
            r = bool(v) == bool(c.want)
        elif c.kind == "app":
            r = (c.subject in list(backend.running_apps() or [])) == bool(c.want)
        elif c.kind == "note":
            titles = [str(x).lower() for x in (backend.note_titles() or [])]
            name = c.subject.lower()
            r = any(x == name or re.search(rf"\b{re.escape(name)}\b", x) for x in titles)
        elif c.kind == "file":
            hits = [str(p) for p in (backend.find_files(c.subject) or [])]
            where = str(c.want or "").lower()
            words = [w for w in re.findall(r"[a-z]+", where) if w not in ("my", "the", "folder")]
            r = any(p.rsplit("/", 1)[-1].lower() == c.subject.lower() and all(w in p.lower() for w in words)
                    for p in hits)
        elif c.kind == "volume":
            level = int(backend.get_volume())
            op, n = c.want
            r = {"above": level > n, "over": level > n, "higher than": level > n, "more than": level > n,
                 "louder than": level > n, "below": level < n, "under": level < n, "lower than": level < n,
                 "less than": level < n, "quieter than": level < n, "at least": level >= n,
                 "at most": level <= n}.get(re.sub(r"\s+", " ", op))
            if r is None:
                return None
        elif c.kind == "mute":
            v = getattr(backend, "muted", None)
            if not isinstance(v, bool):
                return None
            r = v
        else:
            return None
    except Exception:
        return None
    return (not r) if c.negated else r


def branch_text(c: Cond, branch: str) -> str:
    """The branch as a request on its own: "turn it off" -> "turn Bluetooth off", "add bread to it" -> "add bread
    to the shopping note", "make one" -> "make a note called shopping"."""
    b = branch.strip()
    if c.kind == "note":
        b = re.sub(r"\b(?:make|create|start)\s+(?:one|it|a\s+new\s+one|a\s+note)\b(?!\s+(?:called|named|titled))",
                   f"make a note called {c.subject}", b, flags=re.I)
        b = re.sub(r"\b(?:to|in|into|on)\s+(?:it|that|that\s+note|the\s+note)\b", f"to the {c.subject} note", b, flags=re.I)
        b = re.sub(r"\b(?:open|show|read|delete)\s+(?:it|that)\b", lambda m: m.group(0).split()[0] + f" the {c.subject} note",
                   b, flags=re.I)
        return b
    if c.kind == "file":
        return re.sub(r"\b(it|that)\b", c.subject + (f" in {c.want}" if c.want else ""), b, count=1, flags=re.I)
    if c.kind == "setting":
        return re.sub(r"\b(?:it|that)\b", c.subject, b, count=1, flags=re.I)
    if c.kind == "mode":
        return re.sub(r"\b(?:it|that)\b", c.subject, b, count=1, flags=re.I)
    if c.kind == "music":
        return re.sub(r"\b(?:it|that|them)\b", "the music", b, count=1, flags=re.I)
    if c.kind == "app":
        return re.sub(r"\b(?:it|that)\b", c.subject, b, count=1, flags=re.I)
    if c.kind in ("volume", "mute"):
        return re.sub(r"\b(?:it|that)\b", "the volume", b, count=1, flags=re.I)
    return b


def state_said(c: Cond, raw: bool) -> str:
    """What the Mac is like, for the reply when the branch didn't apply ('Bluetooth is off'). `raw` is whether the
    statement without its "not" ("bluetooth is on") holds now."""
    if c.kind == "setting":
        on = bool(c.want) == raw
        return f"{c.subject} is {'on' if on else 'off'}"
    if c.kind == "mode":
        dark = bool(c.want) == raw
        return f"The Mac is in {'dark' if dark else 'light'} mode"
    if c.kind == "music":
        playing = bool(c.want) == raw
        return "Music is playing" if playing else "Nothing is playing"
    if c.kind == "app":
        running = bool(c.want) == raw
        return f"{c.subject} is {'open' if running else 'not open'}"
    if c.kind == "note":
        return f"There's {'a' if raw else 'no'} note called {c.subject}"
    if c.kind == "file":
        return f"There's {'a' if raw else 'no'} {c.subject}" + (f" in {c.want}" if c.want else "")
    if c.kind == "mute":
        return "The sound is muted" if raw else "The sound isn't muted"
    if c.kind == "volume":
        op, n = c.want
        return f"The volume isn't {op} {n}" if not raw else f"The volume is {op} {n}"
    return "That isn't so"
