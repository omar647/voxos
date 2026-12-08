"""The user's words for a form, matched to the form's own field labels.

  "the full name Jane Doe, the email jane@example.com and the company Acme"   (labels Full name, Email, Company)
      -> {"Full name": "Jane Doe", "Email": "jane@example.com", "Company": "Acme"}
  "jane@example.com in the email field and hello there in the message field"
      -> {"Email": "jane@example.com", "Message": "hello there"}

Only the labels the page has are looked for, so splitting "full name Jane Doe" into a label and a value needs no
guessing; every value is a stretch of the user's words. A field the user didn't give stays empty.
"""

from __future__ import annotations

import re

_VERB = re.compile(r"^\s*(?:(?:please|and|then|also)\s+)*(?:fill\s+(?:in|out)|put|type|enter|write|add|use|set)\s+",
                   re.I)
_HEAD = re.compile(r"^(?:\s*(?:,|;|\band\b|\bthen\b|\bfield\b|\bbox\b))+\s*", re.I)
_TAIL = re.compile(r"(?:\s*(?:,|;|\band\b|\bthe\b|\bmy\b|\bwith\b|\bin\b|\binto\b))+\s*$", re.I)
_INTO = re.compile(r"\s+(?:in|into)\s+(?:the\s+|my\s+)?$", re.I)
_FIELD = re.compile(r"^\s*(?:field|box)\b", re.I)
# what comes right before a label the user is naming: the start, an article, a comma, "and", a fill verb
_BEFORE = re.compile(r"(?:^\s*|\b(?:the|my|your|and|in|into|with)\s+|[,;:]\s*|^\s*(?:please\s+)?(?:fill\s+(?:in|out)|"
                     r"put|set|enter|type|write|add|use)\s+)$", re.I)
# said without commas ("name lee park email lee@example.com message call me back"): a label right after the last
# word of the value before it. Not for short words that are also ordinary words in a value ("set the subject to
# lunch": that "to" is not the To field).
_LOOSE_BEFORE = re.compile(r"\w\s+$")
_NOT_LOOSE = {"to", "from", "cc", "bcc", "date", "time", "on", "at", "for", "name", "city", "state", "title"}
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"\+?\d[\d ().-]{6,}\d")
_NUMBER_WORDS = {"one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7",
                 "eight": "8", "nine": "9", "ten": "10", "a couple": "2"}


def _label_re(label: str) -> str:
    words = re.findall(r"[a-z0-9]+", label.lower())
    return r"(?<![\w@.])" + r"[\s-]*".join(map(re.escape, words)) + r"(?![\w@])" if words else ""


def _clean(v: str) -> str:
    v = _HEAD.sub("", v)
    v = _VERB.sub("", v)
    v = re.sub(r"^\s*(?:the|my)\s+(?=\S+@)", "", v, flags=re.I)
    v = re.sub(r"^\s*(?:is|=|:|as|of|to|should be)\s+", "", v, flags=re.I)
    v = _TAIL.sub("", v)
    return v.strip(" ,;.\"'“”")


def _is_email_label(label: str) -> bool:
    return bool(re.search(r"\be-?mail\b", label or "", re.I))


def _is_phone_label(label: str) -> bool:
    return bool(re.search(r"\b(?:phone|mobile|cell|telephone)\b", label or "", re.I))


def _is_name_label(label: str) -> bool:
    return bool(re.fullmatch(r"(?:(?:full|your|first and last)\s+)?name", (label or "").strip(), re.I))


def match_fields(text: str, labels: list[str]) -> dict[str, str]:
    """{label: value} for each form label the words give a value to: by the label said before the value, and
    for the fields a form usually has, by what the value is (an email address for Email, "from Dana Kim" for Name,
    "4 guests" for Guests)."""
    t = " " + (text or "").strip().rstrip(".!? ") + " "
    pre: dict[str, str] = {}
    t = _values_before_labels(t, labels, pre)
    found: list[tuple[int, int, str]] = []
    for lab in sorted({x for x in labels if x and x.strip() and x not in pre}, key=len, reverse=True):
        pat = _label_re(lab)
        loose = lab.strip().lower() not in _NOT_LOOSE and len(lab.strip()) >= 4
        for m in re.finditer(pat, t, re.I) if pat else ():
            if any(m.start() < e and s < m.end() for s, e, _ in found):
                continue                       # inside a longer label ("name" in "full name")
            if not _BEFORE.search(t[:m.start()]) and not (
                    loose and _LOOSE_BEFORE.search(t[:m.start()]) and not re.search(r"\b(?:an?)\s+$", t[:m.start()], re.I)):
                continue                       # "set the subject to lunch": that "to" is not the To field; "send a
                                               # message from ...": the thing sent, not the Message field
            if _is_email_label(lab) and not _EMAIL.match(_clean(t[m.end():]) or " "):
                continue                       # "please email me back" is in a message: the Email field takes an address
            found.append((m.start(), m.end(), lab))
            break
    # "the body ..." for a field labelled "Note Body": one word of a label, when no other label has it
    words = {}
    for lab in labels:
        for w in set(re.findall(r"[a-z0-9]+", (lab or "").lower())):
            words.setdefault(w, set()).add(lab)
    for lab in labels:
        if not lab or lab in pre or any(x[2] == lab for x in found):
            continue
        for w in re.findall(r"[a-z0-9]+", lab.lower()):
            if len(w) < 4 or len(words[w]) > 1:
                continue
            m = re.search(r"(?:(?<![\w@.])(?:the|my)\s+|(?:^|[,;:])\s*)" + re.escape(w) + r"(?![\w@])", t, re.I)
            if m and not any(m.start() < e and s < m.end() for s, e, _ in found):
                found.append((m.start(), m.end(), lab))
                break
    found.sort()
    out: dict[str, str] = {}
    prev_end = 0
    for i, (s, e, lab) in enumerate(found):
        nxt = found[i + 1][0] if i + 1 < len(found) else len(t)
        before, after = t[prev_end:s], t[e:nxt]
        if _FIELD.match(after) and _INTO.search(before):
            # "jane@example.com in the email field": the value comes before "in the <label> field"
            v = _clean(_INTO.sub("", before))
            prev_end = e + _FIELD.match(after).end()
        else:
            if i + 1 < len(found) and _FIELD.match(t[found[i + 1][1]:]) and _INTO.search(after):
                after = ""                     # the next value is said before its label: nothing is left here
            v = _clean(after)
            prev_end = nxt
        if v:
            out[lab] = v
    out.update(pre)
    _by_kind(t, labels, out, found)
    return out


def _values_before_labels(t: str, labels: list[str], out: dict[str, str]) -> str:
    """'4 guests', 'Jane Doe as the name': the value said before its label. Those are taken out of the words
    (a comma left in their place ends the value before them)."""
    for lab in sorted({x for x in labels if x and x.strip()}, key=len, reverse=True):
        words = re.findall(r"[a-z0-9]+", lab.lower())
        if not words:
            continue
        w = r"[\s-]*".join(map(re.escape, words))
        m = re.search(rf"(?<![\w@.])(?P<n>\d+|{'|'.join(_NUMBER_WORDS)})\s+{w}s?(?![\w@])", t, re.I) \
            if len(words) == 1 else None
        if m:
            n = m.group("n").lower()
            out[lab] = _NUMBER_WORDS.get(n, n)
            t = t[:m.start()] + " , " + t[m.end():]
            continue
        m = re.search(rf"(?:^|[,;:]|\b(?:put|enter|type|use|fill\s+in|and))\s*(?P<v>[^,;:]+?)\s+as\s+(?:the|my)\s+{w}(?![\w@])",
                      t, re.I)
        if m:
            v = _clean(m.group("v"))
            if v:
                out[lab] = v
                t = t[:m.start("v")] + " , " + t[m.end():]
    return t


def _taken(spans: list[tuple[int, int]], s: int, e: int) -> bool:
    return any(s < b and a < e for a, b in spans)


def _by_kind(t: str, labels: list[str], out: dict[str, str], found: list[tuple[int, int, str]]) -> None:
    """Fields the words fill without saying their label: an email address goes in the Email field, a phone number
    in Phone, "from/as/for/I'm <name>" in Name, "<number> <label>" in a field named by the word after the number
    ("4 guests"), and "saying ..." / "...: <text>" in the one long-text field (Message, Comments, Problem, ...)."""
    empty = [lab for lab in labels if lab and lab not in out]
    if not empty:
        return
    if any(_is_email_label(x) for x in empty):
        for lab, v in list(out.items()):
            m = _EMAIL.search(v)
            if m and not _is_email_label(lab):
                # "my name Sam Lee and sam@example.com": the address is the Email field's, not part of the name
                cut = re.sub(r"\s*(?:,|;|\band\b|\bwith\b)?\s*$", "", v[:m.start()]).strip(" ,")
                if cut:
                    out[lab] = cut
    spans = [(s, e) for s, e, _ in found]
    for lab, v in out.items():                      # the values already given
        i = t.find(v)
        if i >= 0:
            spans.append((i, i + len(v)))
    for lab in list(empty):
        if _is_email_label(lab):
            m = next((m for m in _EMAIL.finditer(t) if not _taken(spans, m.start(), m.end())), None)
            if m:
                out[lab] = m.group(0).rstrip(".")
                spans.append(m.span())
        elif _is_phone_label(lab):
            m = next((m for m in _PHONE.finditer(t) if not _taken(spans, m.start(), m.end())
                      and not re.search(r"@", t[m.start():m.end()])), None)
            if m and not re.match(r"\s*(?:guests?|people|tickets?)\b", t[m.end():], re.I):
                out[lab] = m.group(0).strip()
                spans.append(m.span())
    for lab in [x for x in labels if x and x not in out]:
        words = re.findall(r"[a-z]+", lab.lower())
        if _is_name_label(lab):
            m = re.search(r"\b(?:from|as|for|i'm|i am|im|my name is|name's|this is|it's|under)\s+(?!me\b|my\b|the\b|a\b|an\b)"
                          r"(?P<n>[a-z][\w'-]*(?:\s+(?!and\b|with\b|at\b|on\b|email\b|e-mail\b|saying\b|but\b|to\b|for\b|"
                          r"please\b|then\b|from\b)[a-z][\w'-]*){0,2})(?=\s*(?:,|;|:|$|\s+(?:and|with|at|on|email|e-mail|"
                          r"saying|but|to|please|then|[\w.+-]+@)))", t, re.I)
            if m and not _taken(spans, m.start("n"), m.end("n")) and not _EMAIL.search(m.group("n")) and \
                    not re.search(r"\d", m.group("n")):
                out[lab] = m.group("n").strip()
                spans.append(m.span("n"))
                continue
        if words and len(words) <= 2:
            w = r"\s+".join(map(re.escape, words))
            m = re.search(rf"\b(?P<n>\d+|{'|'.join(_NUMBER_WORDS)})\s+{w}?s?\b", t, re.I) if len(words) == 1 else None
            if m and not _taken(spans, m.start("n"), m.end("n")):
                n = m.group("n").lower()
                out[lab] = _NUMBER_WORDS.get(n, n)
                spans.append(m.span())
                continue
    names = [x for x in labels if x and x not in out and _is_name_label(x)]
    if len(names) == 1:
        # "fill in Max Field, max@field.org": the one stretch of plain words that isn't anything else is the name
        rest = list(t)
        for a, b in spans:
            rest[a:b] = " " * (b - a)
        chunks = [c.strip() for c in re.split(r"[,;:]|\band\b|\bwith\b", "".join(rest), flags=re.I)]
        chunks = [re.sub(r"^(?:(?:please|then|also|just)\s+)*(?:fill\s+(?:it\s+)?(?:in|out)|put\s+in|enter|type|"
                         r"sign\s+(?:me\s+)?up|register\s+me)\s*", "", c, flags=re.I).strip() for c in chunks]
        cand = [c for c in chunks if c and re.fullmatch(r"[A-Za-z][\w'-]*(?:\s+[A-Za-z][\w'-]*){1,2}", c)
                and not re.search(r"\b(?:me|my|it|the|submit|send|sign|up|form|page|please|now|then|don't|"
                                  r"yet|go|goes)\b", c, re.I)]
        if len(cand) == 1:
            out[names[0]] = cand[0]
    long_text = [x for x in labels if x and x not in out and re.search(
        r"\b(?:message|comments?|problem|issue|description|details|question|note|notes|feedback|body|reason)\b", x, re.I)]
    if len(long_text) == 1:
        lab = long_text[0]
        for m in re.finditer(r"\b(?:saying|that says|to say|telling them|asking(?= )|with the message|"
                             r"(?<!\ba )(?<!\ban )message(?: is)?)\s+(?P<x>.+)$|(?<!\d):(?![/\d])\s*(?P<y>.+)$", t, re.I):
            x = m.group("x") if m.group("x") is not None else m.group("y")
            s = m.start("x") if m.group("x") is not None else m.start("y")
            if _taken(spans, s, s + len(x.rstrip())):
                continue
            v = _clean(x)
            if v and not _EMAIL.fullmatch(v):
                out[lab] = ("asking " + v) if m.group(0).lower().startswith("asking") else v
                break
