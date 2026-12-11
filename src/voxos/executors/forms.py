"""The user's words for a form, matched to the form's own field labels.

  "the full name Jane Doe, the email jane@example.com and the company Acme"   (labels Full name, Email, Company)
      -> {"Full name": "Jane Doe", "Email": "jane@example.com", "Company": "Acme"}
  "jane@example.com in the email field and hello there in the message field"
      -> {"Email": "jane@example.com", "Message": "hello there"}
  "book a table for 4 under the name Ana Lopez for saturday"                (labels Name, Party size, Date)
      -> {"Name": "Ana Lopez", "Party size": "4", "Date": "saturday"}

Only the labels the form has are looked for, so splitting "full name Jane Doe" into a label and a value needs no
guessing; every value is a stretch of the user's words. The matching is general, in four passes:

1. what the user said to *do* with the form ("then submit it", "and sign me up", "but don't send it yet") is not a
   value and is taken out first;
2. labels said by name: the label's words ("full name"), a word form of it ("titled" for Title, "describe it as" for
   Description), or the one word of a longer label no other label has ("the code" for Promo code); the value is
   what follows, up to the next label ("<value> as the name" / "<value> in the email field" / "<value> for email"
   put the value first);
3. fields filled by what a value *is*: an email address, a phone number, a zip code, a street address, a day or
   date, a time, a count ("for 4", "3 guests"), a person's name ("I'm Tom Baker", "under the name ..."); such a
   value said at the end of another field's value ("Ana Lopez for saturday") is taken out of it;
4. what is left: a clause that nothing else used goes into the one field left empty ("Dee Moss, dee@moss.io, can I
   return a used item" -> the Message).

A field the user didn't give stays empty.
"""

from __future__ import annotations

import re

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"\+?\d[\d ().-]{6,}\d")
_NUMBER_WORDS = {"one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7",
                 "eight": "8", "nine": "9", "ten": "10", "eleven": "11", "twelve": "12", "a couple": "2"}
_NUM = r"(?:\d+|" + "|".join(sorted(_NUMBER_WORDS, key=len, reverse=True)) + r")"

_VERB = re.compile(r"^\s*(?:(?:please|and|then|also|now|ok(?:ay)?|so)\s+)*(?:fill\s+(?:it\s+|this\s+|that\s+|the\s+form\s+)?"
                   r"(?:in|out)(?:\s+with)?|put(?:\s+in)?|type|enter|write|add|use|set|change|make)\s+", re.I)
_HEAD = re.compile(r"^(?:\s*(?:,|;|:|\band\b|\bthen\b|\bfield\b|\bbox\b))+\s*", re.I)
_TAIL = re.compile(r"(?:\s*(?:,|;|:)|(?:^|\s+)(?:and|the|my|with|in|into)\b)+\s*$", re.I)    # (not ".in" of an address)
_INTO = re.compile(r"\s+(?:in|into)\s+(?:the\s+|my\s+)?$", re.I)
_FIELD = re.compile(r"^\s*(?:field|box)\b", re.I)
# what comes right before a label the user is naming: the start, an article, a comma, "and", a fill verb
_BEFORE = re.compile(r"(?:^\s*|\b(?:the|my|your|our|and|in|into|with|also|plus)\s+|[,;:.]\s*|"
                     r"^\s*(?:please\s+)?(?:fill\s+(?:in|out)|put|set|enter|type|write|add|use|change|make)\s+)$", re.I)
# said without commas ("name lee park email lee@example.com message call me back"): a label right after the last
# word of the value before it. Not for short words that are also ordinary words in a value ("set the subject to
# lunch": that "to" is not the To field).
_LOOSE_BEFORE = re.compile(r"\w\s+$")
_NOT_LOOSE = {"to", "from", "cc", "bcc", "date", "time", "on", "at", "for", "name", "city", "state", "title", "day",
              "size", "age", "code", "note", "notes", "order", "type", "number"}
# between a label and its value: "the name is ...", "describe it as ...", "the message should say ...", "subject: ..."
_LINK = re.compile(r"^\s*(?:'s\b|s(?=\s))?\s*(?:(?:it|them|this|that)\s+as\b|(?:is|are|was|as|of|to|should\s+be|"
                   r"should\s+say|will\s+be|would\s+be|says?|saying|reads?|reading|being|with)\b|[:=-])?\s*", re.I)
_STOP = {"the", "a", "an", "my", "your", "our", "of", "in", "on", "at", "to", "for", "and", "or", "is", "it", "me",
         "us", "with", "by", "from", "as", "up", "out", "no", "do"}
# what the user wants done with the form, said among its values: not a value ("..., then submit it", "and sign me
# up", ". book it", "but don't send it yet")
_DO = (r"(?:submit|send|post|book|reserve|register|join|subscribe|apply|order|place|check\s*out|sign|rsvp|confirm|"
       r"finish|complete|save|request|file|enroll|hit|press|click|tap|push)")
_DO_REST = (r"(?:\s+(?:on|it|that|this|them|off|me|us|up|now|in|out|please|too|already|for\s+(?:me|us)|enter|return|"
            r"an?\s+(?:call|callback|call\s*back|quote|demo|refund)|"
            r"submit|send|go|(?:the\s+)?[\w-]+\s+button|the\s+[\w-]+(?:\s+[\w-]+)?|"
            r"(?:the\s+)?(?:form|order|ticket|request|booking|reservation|application))\b)*")
_HOLD = (r"(?:(?:don'?t|do\s+not|dont|not)\s+(?:\w+\s+){0,2}?(?:submit|send|sign|press|hit|click|post|book|place|"
         r"register|apply|join)\b[^,.;!]*|hold\s+off\b[^,.;!]*|not\s+yet|without\s+(?:submitting|sending)[^,.;!]*|"
         r"i'?ll\s+(?:review|check|look|send|submit|do)\b[^,.;!]*|leave\s+it\b[^,.;!]*|"
         r"leave\s+[\w\s]{0,40}?\b(?:empty|blank|alone|unsent|as\s+is)\b[^,.;!]*|"
         r"wait\s+(?:before|until|on|to)\b[^,.;!]*)")
_ACTION = re.compile(r"(?:^|[,.;!:]|\s(?:and|then|but|so|ok(?:ay)?)\b)(?:\s*(?:and|then|but|so|ok(?:ay)?|now|please|"
                     r"just|also|go\s+ahead\s+and|wait|no|actually|oh)\b)*\s*(?:" + _DO + _DO_REST + "|" + _HOLD + r")\s*(?=[,.;!]|$)", re.I)
_WEEKDAY = r"(?:mon|tues?|wed(?:nes)?|thu(?:rs?)?|fri|sat(?:ur)?|sun)(?:day)?"
_MONTH = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|"
          r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
_DATE = re.compile(r"(?<![\w@])(?:(?:next|this|coming)\s+)?(?:" + _WEEKDAY + r"(?:\s+(?:the\s+)?\d{1,2}(?:st|nd|rd|th)?)?"
                   r"|today|tomorrow|tonight|" + _MONTH + r"\.?\s+\d{1,2}(?:st|nd|rd|th)?(?:,?\s+\d{4})?|"
                   r"(?:the\s+)?\d{1,2}(?:st|nd|rd|th)?\s+(?:of\s+)?" + _MONTH + r"|\d{1,2}/\d{1,2}(?:/\d{2,4})?|"
                   r"\d{4}-\d{2}-\d{2})(?![\w@])", re.I)
_TIME = re.compile(r"(?<![\w@:])(?:\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)|\d{1,2}:\d{2}|noon|midnight|"
                   r"(?<=at\s)\d{1,2}(?:\s+o'?clock)?(?!\s*(?:guests?|people|of\b|\w+\s+(?:street|st|ave|lane|road)))|"
                   r"\d{1,2}\s+o'?clock)(?![\w@])", re.I)
_ZIP = re.compile(r"(?<![\w@.-])\d{5}(?:-\d{4})?(?![\w@.-])", re.I)
_STREET = (r"(?:street|st|avenue|ave|road|rd|lane|ln|drive|dr|boulevard|blvd|way|court|ct|place|pl|terrace|parkway|"
           r"pkwy|circle|cir|highway|hwy|square|sq)")
_ADDRESS = re.compile(r"(?<![\w@])\d+[a-z]?\s+(?:[a-z][\w'-]*\s+){0,3}" + _STREET +
                      r"\b\.?(?:,?\s*(?:apt|apartment|unit|suite|#)\.?\s*\w+)?", re.I)
_COUNT_NOUNS = r"(?:guests?|people|persons?|adults?|kids|children|tickets?|seats?|of\s+us|attendees|rooms?|nights?)"
_REQUEST_VERB = re.compile(r"^(?:(?:please|can\s+you|could\s+you|i\s+want\s+to|i'd\s+like\s+to|i\s+need\s+to|go\s+ahead\s+and|"
                           r"just|also|now|and|then|ok(?:ay)?|so)\s+)*(?:fill|sign|register|book|file|open|submit|send|go|"
                           r"request|put|enter|type|rsvp|subscribe|join|apply|reserve|make|create|start|complete|"
                           r"contact|report|leave|write|log|set|change|use|add|ship|get|buy|schedule)\b", re.I)


def _words(s: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", (s or "").lower())


def _label_re(label: str) -> str:
    words = _words(label)
    if not words:
        return ""
    last = words[-1]
    tail = re.escape(last[:-1]) + "s?" if len(last) >= 5 and last.endswith("s") else re.escape(last)
    return r"(?<![\w@./])" + r"[\s-]*".join([*map(re.escape, words[:-1]), tail]) + r"(?![\w@]|\.\w)"


def _clean(v: str) -> str:
    v = _HEAD.sub("", v)
    v = _VERB.sub("", v)
    v = re.sub(r"^\s*(?:the|my)\s+(?=\S+@)", "", v, flags=re.I)
    v = re.sub(r"^\s*(?:is|=|:|as|of|to|should\s+be|should\s+say|will\s+be)\s+", "", v, flags=re.I)
    v = _TAIL.sub("", v)
    return v.strip(" ,;.\"'“”")


def _kind(label: str) -> str | None:
    """What a field takes, by its label: email, phone, zip, date, time, count, name / first / last, address, long
    text, or None (anything)."""
    lab = (label or "").lower().strip()
    if re.search(r"\be-?mail\b", lab):
        return "email"
    if re.search(r"\b(?:phone|mobile|cell|telephone|tel)\b", lab):
        return "phone"
    if re.search(r"\b(?:zip|postal|post\s*code|postcode)\b", lab):
        return "zip"
    if re.search(r"\b(?:date|day|check[\s-]?in|check[\s-]?out|arrival|arriving|departure|birthday|dob|when)\b", lab):
        return "date"
    if re.search(r"\b(?:time|hour)\b", lab):
        return "time"
    if re.search(r"\b(?:guests?|people|persons|adults|children|kids|tickets?|seats?|party\s+size|size|quantity|qty|"
                 r"attendees|rooms|nights|how\s+many)\b|\bnumber\s+of\b", lab):
        return "count"
    if re.fullmatch(r"(?:(?:full|your|first\s+and\s+last|contact|owner'?s?|customer|guest|primary|legal|applicant'?s?|"
                    r"cardholder|card\s*holder|account\s+holder|booking|reservation)\s+)?name", lab):
        return "name"
    if re.fullmatch(r"(?:first|given)\s+name", lab):
        return "first"
    if re.fullmatch(r"(?:last|family)\s+name|surname", lab):
        return "last"
    if re.search(r"\b(?:address|street)\b", lab):
        return "address"
    if re.search(r"\b(?:message|comments?|problem|issue|description|details|question|notes?|feedback|body|reason|"
                 r"steps|letter|bio|request|summary|text|content|story|what\s+happened)\b", lab):
        return "long"
    return None


def _is_email_label(label: str) -> bool:
    return _kind(label) == "email"


def _is_name_label(label: str) -> bool:
    return _kind(label) == "name"


def _action_re(verbs=()) -> re.Pattern:
    """_ACTION, with the form's own button words as more ways to say send it ("renew it" for a Renew button)."""
    extra = sorted({v.lower() for v in verbs or () if v and re.fullmatch(r"[a-z]{3,}", v.lower())})
    if not extra:
        return _ACTION
    do = _DO[:-1] + "|" + "|".join(map(re.escape, extra)) + ")"
    return re.compile(_ACTION.pattern.replace(_DO + _DO_REST, do + _DO_REST), re.I)


def button_verbs(buttons) -> list[str]:
    """The first word of each button label ("Renew", "Open ticket" -> open... only verbs a user says)."""
    out = []
    for b in buttons or ():
        w = _words(b)
        if w and w[0] not in _STOP and len(w) <= 3:
            out.append(w[0])
    return out


def _strip_actions(t: str, verbs=()) -> str:
    """The words with what the user wants done with the form ("then submit it", "but don't send it") blanked out
    (same length, so positions stay; a comma ends the value before it)."""
    for m in reversed(list(_action_re(verbs).finditer(t))):
        s, e = m.start(), m.end()
        if e - s >= 2:
            t = t[:s] + " ," + " " * (e - s - 2) + t[e:]
    return t


def _common(a: str, b: str) -> int:
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


def _overlaps(spans, s: int, e: int) -> bool:
    return any(s < sp[1] and sp[0] < e for sp in spans)


def _mentions(t: str, labels: list[str], skip: list) -> list[tuple[int, int, str]]:
    """Where each label is said by name (module docstring, pass 2), in the order they are said."""
    owners: dict[str, set] = {}
    for lab in labels:
        for w in set(_words(lab)):
            owners.setdefault(w, set()).add(lab)
    found: list[tuple[int, int, str]] = []
    for lab in sorted({x for x in labels if x and x.strip()}, key=len, reverse=True):
        words = _words(lab)
        if not words:
            continue
        loose = lab.strip().lower() not in _NOT_LOOSE and len(lab.strip()) >= 4
        cands = [(m.start(), m.end(), "exact") for m in re.finditer(_label_re(lab), t, re.I)]
        if len(words) == 1 and len(words[0]) >= 5:
            w = words[0]                    # "titled" for Title, "describe it as" for Description
            for m in re.finditer(r"(?<![\w@.])[a-z]+(?![\w@])", t, re.I):
                u = m.group(0).lower()
                if u != w and not re.fullmatch(re.escape(w) + "s?", u) and \
                        _common(u, w) >= max(5, -(-3 * min(len(u), len(w)) // 5)):
                    cands.append((m.start(), m.end(), "stem"))
        if len(words) > 1:
            for w in words:                 # "the code" for Promo code: the one label with that word
                if len(w) >= 3 and w not in _STOP and len(owners.get(w, ())) == 1:
                    cands += [(m.start(), m.end(), "part") for m in
                              re.finditer(r"(?<![\w@./])" + re.escape(w) + r"(?![\w@]|\.\w)", t, re.I)]
        cands.sort(key=lambda c: ({"exact": 0, "stem": 1, "part": 2}[c[2]], c[0]))   # the label's own words first
        for s, e, how in cands:
            if _overlaps(found, s, e) or _overlaps(skip, s, e):
                continue
            before = t[:s]
            strict = bool(_BEFORE.search(before))
            after_a = bool(re.search(r"\b(?:an?)\s+$", before, re.I))
            if how == "part":
                ok = bool(re.search(r"\b(?:the|my|your)\s+$|^\s*$|[,;:]\s*$", before, re.I))
            elif how == "stem":
                ok = strict or (bool(_LOOSE_BEFORE.search(before)) and not after_a)
            else:
                ok = strict or (loose and bool(_LOOSE_BEFORE.search(before)) and not after_a)
            if not ok:
                continue                       # "set the subject to lunch": that "to" is not the To field; "send a
                                               # message from ...": the thing sent, not the Message field
            if _kind(lab) == "email" and not re.match(r"[\s,]*(?:(?:field|box)\s*)?(?:'s\s+|is\s+|as\s+|to\s+|:\s*|"
                                                      r"address\s+(?:is\s+)?|should\s+be\s+)?(?:the\s+|my\s+)?"
                                                      r"[\w.+-]+@", t[e:], re.I) and \
                    not (_FIELD.match(t[e:]) and _INTO.search(before) and _EMAIL.search(before)):
                continue                       # "please email me back" is in a message: Email takes an address
            found.append((s, e, lab))
            break
    found.sort()
    return found


def _values_before_labels(t: str, labels: list[str], out: dict[str, str], used: list) -> str:
    """'4 guests', 'Jane Doe as the name', 'jo@x.co for email': the value said before its label. Those are taken
    out of the words (a comma left in their place ends the value before them)."""
    for lab in sorted({x for x in labels if x and x.strip()}, key=len, reverse=True):
        words = _words(lab)
        if not words:
            continue
        w = r"[\s-]*".join(map(re.escape, words))
        m = re.search(rf"(?<![\w@.])(?P<n>{_NUM})\s+{w}s?(?![\w@])", t, re.I) if len(words) == 1 else None
        if m:
            n = m.group("n").lower()
            out[lab] = _NUMBER_WORDS.get(n, n)
            used.append((m.start(), m.end()))
            t = t[:m.start()] + " ," + " " * (m.end() - m.start() - 2) + t[m.end():]
            continue
        m = re.search(rf"(?:^|[,;:]|\b(?:put|enter|type|use|fill\s+in|and|with|also|plus))\s*"
                      rf"(?P<v>(?:(?!\band\b|\bas\s+(?:the|my)\b)[^,;:])+?)\s+(?P<how>as|for)\s+(?:the\s+|my\s+)?{w}s?"
                      rf"(?:\s+(?:field|box))?(?![\w@])", t, re.I)
        if m:
            v = _clean(m.group("v"))
            # "for" only takes a value that can't be read another way: an address, a number
            if v and (m.group("how").lower() == "as" or _EMAIL.fullmatch(v) or re.fullmatch(r"[\d +().-]+", v) or
                      re.search(r"\bfor\s+(?:the|my)\s+", m.group(0), re.I)):
                out[lab] = v
                used.append((m.start("v"), m.end()))
                t = t[:m.start("v")] + " ," + " " * (m.end() - m.start("v") - 2) + t[m.end():]
    return t


def _label_echo(v: str, lab: str) -> str:
    """'the code 4471' for the Promo code field: the label's own word said again before the value."""
    words = [w for w in _words(lab) if w not in _STOP]
    if not words:
        return v
    m = re.match(r"^(?:the|my|a|an)?\s*(?:" + "|".join(map(re.escape, words)) + r")s?\s+(?:(?:is|of|as)\s+)?(?=\S)",
                 v, re.I)
    return v[m.end():] if m and len(v) > m.end() else v


def _kind_matches(kind: str, t: str) -> list[tuple[int, int, str]]:
    out: list[tuple[int, int, str]] = []
    if kind == "email":
        out = [(m.start(), m.end(), m.group(0).rstrip(".")) for m in _EMAIL.finditer(t)]
    elif kind == "phone":
        out = [(m.start(), m.end(), m.group(0).strip()) for m in _PHONE.finditer(t)
               if "@" not in m.group(0) and not re.match(r"\s*" + _COUNT_NOUNS, t[m.end():], re.I)
               and len(re.sub(r"\D", "", m.group(0))) >= 7]
    elif kind == "zip":
        out = [(m.start(), m.end(), m.group(0)) for m in _ZIP.finditer(t)]
    elif kind == "address":
        out = [(m.start(), m.end(), m.group(0).strip(" ,.")) for m in _ADDRESS.finditer(t)]
    elif kind == "date":
        out = [(m.start(), m.end(), m.group(0)) for m in _DATE.finditer(t)]
    elif kind == "time":
        out = [(m.start(), m.end(), m.group(0)) for m in _TIME.finditer(t)]
    elif kind == "count":
        for m in re.finditer(rf"(?<![\w@.$])(?P<n>{_NUM})\s+(?:(?:more|extra|other)\s+)?{_COUNT_NOUNS}(?![\w@])|"
                             rf"\b(?:for|party\s+of|table\s+for|group\s+of)\s+(?P<m>{_NUM})(?![\w@:.]|\s*(?:am|pm|"
                             rf"o'?clock|dollars|bucks|%|percent|\w+\s+{_STREET}\b))", t, re.I):
            n = (m.group("n") or m.group("m") or "").lower()
            out.append((m.start(), m.end(), _NUMBER_WORDS.get(n, n)))
    return out


_NAME_LEAD = (r"\b(?:from|as|for|i'm|i am|im|my name is|my name's|name's|this is|it's|under(?:\s+the\s+name)?|"
              r"to|sign\s+up|register|book(?:\s+it)?\s+for)\s+")
_NAME_BODY = (r"(?!(?:me|my|the|a|an|us|it|you|him|her|them|this|that|someone|today|tomorrow|tonight|next|"
              + _WEEKDAY + "|" + _NUM + r")\b)"
              r"(?P<n>[a-z][\w'-]*(?:\s+(?!(?:and|with|at|on|email|e-mail|saying|but|to|for|please|then|from|in|by|who|"
              r"is|phone|bringing|plus|next|this|coming|today|tomorrow|tonight|" + _WEEKDAY + r")\b)[a-z][\w'-]*){0,2})"
              r"(?=\s*(?:,|;|:|\.|$|\s+(?:and|with|at|on|email|e-mail|saying|but|to|please|then|for|in|by|phone|"
              r"bringing|plus|next|this|coming|today|tomorrow|tonight|" + _WEEKDAY + r"|[\w.+-]+@|\d)))")


def _person(t: str, spans: list) -> tuple[int, int, str] | None:
    """'from Dana Kim', "I'm Tom Baker", 'under the name Ana Lopez', 'for Sam Ortiz': a person's name said."""
    for m in re.finditer(_NAME_LEAD + _NAME_BODY, t, re.I):
        n = m.group("n").strip()
        if _overlaps(spans, m.start("n"), m.end("n")) or _EMAIL.search(n) or re.search(r"\d", n):
            continue
        if re.fullmatch(r"(?:up|in|out|now|here|there|free|real|yes|no|sure|ok|okay|dinner|lunch|breakfast)", n, re.I):
            continue
        if re.match(r"(?:to|for|sign|register|book)\b", m.group(0).strip(), re.I) and len(n.split()) < 2:
            continue                           # "to X" / "for X": a name only when it is a first and a last name
        return m.start("n"), m.end("n"), n
    return None


def match_fields(text: str, labels: list[str], verbs=()) -> dict[str, str]:
    """{label: value} for each form label the words give a value to (see the module docstring). verbs: the
    form's button words, said as what to do with it ("renew it")."""
    labels = [x for x in labels if x and x.strip()]
    text = _without_cleared(text or "", labels)            # "leave the company empty": no value (cleared_fields)
    if any(_kind(x) == "email" for x in labels) and "@" not in (text or ""):
        from voxos.agent.mail import spoken_addresses
        text = spoken_addresses(text or "", always=True)     # "sam at hill dot com" for an Email field
    t = " " + (text or "").strip().rstrip(".!? ") + " "
    t = _strip_actions(t, verbs)
    pre: dict[str, str] = {}
    used: list = []
    t = _values_before_labels(t, labels, pre, used)
    found = _mentions(t, [x for x in labels if x not in pre], used)
    out: dict[str, str] = {}
    vspans: dict[str, tuple[int, int]] = {}
    prev_end = 0
    put_run = False
    for i, (s, e, lab) in enumerate(found):
        nxt = found[i + 1][0] if i + 1 < len(found) else len(t)
        before, after = t[prev_end:s], t[e:nxt]
        put = re.match(r"^[\s,]*(?:(?:and|then|also|please|now)\s+)*(?:put|enter|type|write)\s+\S", before, re.I) or \
            (put_run and re.match(r"^[\s,]*(?:and|then|also)\s+\S", before, re.I))
        put_run = False
        if (_FIELD.match(after) or put) and _INTO.search(before) and _clean(_INTO.sub("", before)) and \
                not re.fullmatch(r"\s*(?:please\s+)?(?:write|type|put|enter|add|fill|say)\s*", _INTO.sub("", before), re.I):
            # "jane@example.com in the email field", "put Sam Patel in the name": the value comes before
            # "in the <label> (field)"
            v, at = _clean(_INTO.sub("", before)), prev_end
            prev_end = e + (_FIELD.match(after).end() if _FIELD.match(after) else 0)
            put_run = bool(put)          # "put X in the name and Y in the message": the next pair goes the same way
        else:
            if i + 1 < len(found) and _FIELD.match(t[found[i + 1][1]:]) and _INTO.search(after):
                after = ""                     # the next value is said before its label: nothing is left here
            after = re.sub(r"^\s*(?:field|box)\b(?:\s+(?:that|saying)\b)?", "", after, flags=re.I)
            v, at = _clean(_LINK.sub("", after, count=1)), e
            prev_end = nxt
        v = _label_echo(v, lab)
        if v:
            out[lab] = v
            i0 = t.find(v, at)
            vspans[lab] = (i0, i0 + len(v)) if i0 >= 0 else (s, nxt)
    out.update(pre)
    spans = [(s, e) for s, e, _ in found] + list(used) + list(vspans.values())
    _by_kind(t, labels, out, vspans, spans)
    _leftover(t, labels, out, spans)
    return {k: v for k, v in out.items() if v}


def _cut(out: dict, vspans: dict, lab2: str, s: int, e: int, t: str) -> bool:
    """Take t[s:e] out of lab2's value when it is said at the value's end ("Ana Lopez for saturday") or start."""
    a, b = vspans[lab2]
    if s <= a and e >= b:
        return False
    if e >= b - 1 and s > a:
        head = re.sub(r"(?:\s*(?:,|;|\band\b|\bfor\b|\bon\b|\bat\b|\bwith\b|\bby\b|\bin\b|\bto\b|\bfrom\b|\bthe\b|"
                      r"\bnext\b|\bthis\b))+\s*$", "", t[a:s], flags=re.I).strip(" ,;")
        if not head:
            return False
        out[lab2] = head
        vspans[lab2] = (a, a + len(head))
        return True
    if s <= a + 1 and e < b:
        tail = _clean(t[e:b])
        if not tail:
            return False
        out[lab2] = tail
        i = t.find(tail, e)
        vspans[lab2] = (i, i + len(tail)) if i >= 0 else (e, b)
        return True
    return False


def _by_kind(t: str, labels: list[str], out: dict[str, str], vspans: dict, spans: list) -> None:
    """Fields the words fill without saying their label (module docstring, pass 3)."""
    for kind in ("email", "phone", "zip", "address", "date", "time", "count"):
        labs = [lab for lab in labels if lab not in out and _kind(lab) == kind]
        if not labs:
            continue
        picked = []
        for s, e, v in _kind_matches(kind, t):
            if len(picked) == len(labs):
                break
            vals = set(vspans.values())
            if any(s < b and a < e for a, b in spans if (a, b) not in vals):
                continue                       # part of a label said, or a value already given before its label
            inside = [k for k, (a, b) in vspans.items() if s < b and a < e]
            if inside and (_kind(inside[0]) == kind or not _cut(out, vspans, inside[0], s, e, t)):
                continue                       # "my name Sam Lee and sam@x.co": the address is Email's, not Name's
            picked.append((s, e, v))
            spans.append((s, e))
        for lab, (s, e, v) in zip(labs, picked):
            out[lab] = v
            vspans[lab] = (s, e)
    for lab in [x for x in labels if _kind(x) in ("name", "first", "last")]:
        if lab in out:
            continue
        got = _person(t, spans)
        if got is None:
            break
        s, e, n = got
        parts = n.split()
        for o in [x for x in labels if x not in out and _kind(x) in ("name", "first", "last")]:
            k = _kind(o)
            if k == "name":
                out[o] = n
            elif len(parts) >= 2:
                out[o] = parts[0] if k == "first" else " ".join(parts[1:])
            elif k == "first":
                out[o] = n
            vspans[o] = (s, e)
        spans.append((s, e))
        break
    # "saying ..." / "...: <text>" for the one long-text field (Message, Comments, Problem, ...)
    long_text = [x for x in labels if x not in out and _kind(x) == "long"]
    if len(long_text) == 1:
        lab = long_text[0]
        for m in re.finditer(r"^\s*(?:say|write|tell\s+(?:them|him|her))\s+(?:that\s+)?(?P<z>.+)$|"
                             r"\b(?:saying|that says|to say|telling them|asking(?= )|with the message|"
                             r"(?<!\ba )(?<!\ban )message(?: is)?)\s+(?P<x>.+)$|(?<!\d):(?![/\d])\s*(?P<y>.+)$", t, re.I):
            g = next(k for k in ("z", "x", "y") if m.group(k) is not None)
            x, s = m.group(g), m.start(g)
            if _overlaps(spans, s, s + len(x.rstrip())):
                continue
            v = _clean(x)
            if v and not _EMAIL.fullmatch(v) and not _REQUEST_VERB.match(v):
                out[lab] = ("asking " + v) if m.group(0).lower().startswith("asking") else v
                spans.append((s, s + len(x)))
                break


def _command(c: str) -> bool:
    """'quit slack', 'take a screenshot': a request of its own said after the form's values, not a value. A
    question ('where is my parcel?') is a message."""
    if re.match(r"\s*(?:who|what|where|when|why|how|which|can|could|is|are|do|does|did|will|would|should)\b", c, re.I):
        return False
    try:
        from voxos.nlu.normalize import looks_like_request
    except Exception:                          # pragma: no cover
        return False
    return bool(looks_like_request(c.strip()))


def _leftover(t: str, labels: list[str], out: dict[str, str], spans: list) -> None:
    """What nothing else used (module docstring, pass 4): a stretch of plain words for the one Name field left,
    then a clause no value came from for the one field left empty."""
    empty = [x for x in labels if x not in out]
    if not empty or not out:
        return                                 # nothing else said is for this form: the words are about something else
    marked = list(t)
    for a, b in spans:
        if 0 <= a < b:
            marked[a:b] = "\x00" * (b - a)
    parts = re.split(r"([,;!?]|[.:](?=\s|$))", "".join(marked))
    clauses, preambles = [], set()
    for i in range(0, len(parts), 2):
        if parts[i].strip():
            clauses.append(parts[i])
            if i + 1 < len(parts) and parts[i + 1] == ":":
                preambles.add(parts[i])      # "plan the trip: ...", "fill that in: ...": what the words are for
    free = []
    for c in clauses:
        if "\x00" in c or c in preambles or _EMAIL.search(c):
            continue                           # the clause a value came from: what's left of it leads into the value
        c2 = re.sub(r"^\s*(?:(?:and|then|also|plus|oh|um|uh|so|well)\s+)*", "", c, flags=re.I).strip()
        c2 = re.sub(r"\s+(?:and|with|to)$", "", c2, flags=re.I).strip()
        if c2 and not all(w in _STOP for w in _words(c2)):
            free.append(c2)
    names = [x for x in empty if _kind(x) == "name"]
    if len(names) == 1:
        # "fill in Max Field, max@field.org": the one stretch of plain words that isn't anything else is the name
        cands = []
        pieces = [x for c in clauses for x in re.split(r"\band\b|\bwith\b", c, flags=re.I) if "\x00" not in x]
        for c in pieces:
            c = re.sub(r"^(?:(?:please|then|also|just|and)\s+)*(?:fill\s+(?:it\s+|this\s+|that\s+)?(?:in|out)|put\s+in|"
                       r"enter|type|sign\s+(?:me\s+)?up|register(?:\s+me)?|it's|i'm|i\s+am)\s*", "", c.strip(),
                       flags=re.I).strip()
            if c and re.fullmatch(r"[A-Za-z][\w'-]*(?:\s+[A-Za-z][\w'-]*){1,2}", c) and \
                    not re.search(r"\b(?:me|my|it|the|submit|send|sign|up|form|page|please|now|then|don't|yet|go|goes|"
                                  r"can|is|are|i|you|a|an|to|for|of|in|on|at|with|this|that|we|our|should|be|would|will|was|oops|"
                                  r"actually|sorry|make|it's)\b", c, re.I) and \
                    not any(re.search(_label_re(lab), c, re.I) for lab in labels):
                cands.append(c)
        if len(cands) == 1:
            out[names[0]] = cands[0]
            free = [c for c in free if c.strip() != cands[0] and not c.strip().endswith(" " + cands[0])]
            empty = [x for x in empty if x != names[0]]
    if len(empty) != 1 or _kind(empty[0]) in ("email", "phone", "zip", "date", "time", "count", "name", "first",
                                             "last"):
        return
    # "tell them my order never came": what they are told
    free = [re.sub(r"^(?:(?:please|just)\s+)?(?:tell|ask|let)\s+(?:them|him|her|us|you|the\s+\w+)\s+(?:know\s+)?(?:that\s+)?", "", c,
                   flags=re.I) for c in free]
    free = [c for c in free if c and not _REQUEST_VERB.match(c) and not _command(c)]
    # a field that takes text of any kind gets it only when the rest of the form was clearly said ("I'm Gil Ross,
    # 3 guests, vegetarian"); a long-text field (Message, Issue, ...) takes the one clause left after any value
    if len(free) == 1 and (_kind(empty[0]) == "long" or len(out) >= 2):
        out[empty[0]] = free[0].strip(" \"'“”")


_COMPLETE = re.compile(r"^\s*(?:(?:please|can\s+you|could\s+you|would\s+you|i\s+want\s+to|i'd\s+like\s+to|i\s+need\s+to|"
                       r"go\s+ahead\s+and|just|also|now|ok(?:ay)?|so|and|then|hey)\s+)*(?:sign\s+(?:me\s+|us\s+|them\s+)?up|"
                       r"sign\s+\w+(?:\s+\w+)?\s+up|register|rsvp|book|reserve|enroll|subscribe|join|apply|order|file|"
                       r"request|submit|send|check\s*out|place|open\s+a\s+(?:support\s+)?ticket|contact|report|log|lodge|"
                       r"(?:tell|ask|let|message|email|write\s+to)\s+(?:them|the\s+(?:team|company|store|shop|support))\b|"
                       r"leave\s+(?:a|them)|make\s+a\s+(?:reservation|booking|request|complaint))\b", re.I)


# "leave the company empty", "clear the message field", "make the phone blank": that field is emptied
_CLEAR = re.compile(r"\b(?:leave|make|keep)\s+(?:the\s+|my\s+)?(?P<a>[\w' -]{2,30}?)\s+(?:field\s+|box\s+)?(?:empty|blank)\b|"
                    r"\b(?:clear|erase|blank)\s+(?:out\s+)?(?:the\s+|my\s+)?(?P<b>[\w' -]{2,30}?)(?:\s+(?:field|box))?"
                    r"(?=\s*(?:[,.;]|$|\band\b|\bthen\b))", re.I)


def cleared_fields(text: str, labels) -> list[str]:
    """The form's labels the words say to empty ("actually leave the company empty")."""
    out = []
    for m in _CLEAR.finditer(text or ""):
        said = _words(m.group("a") or m.group("b") or "")
        for lab in labels or ():
            w = _words(lab)
            if w and (said == w or said == w[-1:] or "".join(said) == "".join(w)) and lab not in out:
                out.append(lab)
    return out


def _without_cleared(text: str, labels) -> str:
    if not labels:
        return text
    def cut(m: re.Match) -> str:
        return " ," if cleared_fields(m.group(0), labels) else m.group(0)
    return _CLEAR.sub(cut, text or "")


def said_actions(text: str, verbs=(), labels=()) -> tuple[bool, bool]:
    """(submit, hold): whether the words say to send the form ("..., then submit it", "sign me up with ...", "book
    a table ...", "file a bug ...") and whether they say not to yet ("but don't send it", "hold off"). labels: the
    form's own, so "leave the company empty" is a field emptied, not a hold."""
    t = " " + _without_cleared((text or "").strip().rstrip(".!? "), labels) + " "
    submit = hold = False
    for m in _action_re(verbs).finditer(t):
        if re.search(_HOLD, m.group(0), re.I) and not re.match(r"[\s,.;!:]*(?:(?:and|then|but|so|ok(?:ay)?|now|please|"
                                                                  r"just|also)\s+)*" + _DO + r"\b", m.group(0), re.I):
            hold = True
        else:
            submit = True
    if not hold and (_COMPLETE.match(t) or verbs and re.match(r"^\s*(?:(?:please|just|now|ok(?:ay)?|and|then)\s+)*(?:"
                                                              + "|".join(map(re.escape, verbs)) + r")\b", t, re.I)):
        submit = True
    return submit and not hold, hold
