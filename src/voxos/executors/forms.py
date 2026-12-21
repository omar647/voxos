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
                 "eight": "8", "nine": "9", "ten": "10", "eleven": "11", "twelve": "12", "a couple": "2",
                 "half a dozen": "6", "a dozen": "12", "dozen": "12"}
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
_DO = (r"(?:(?:re-?)?submit|(?:re-?)?send|post|book|reserve|register|join|subscribe|apply|order|place|check\s*out|sign|rsvp|confirm|"
       r"finish|complete|save|request|file|enroll|hit|press|click|tap|push)")
_DO_REST = (r"(?:\s+(?:on|it|that|this|them|off|me|us|up|now|in|out|please|too|already|for\s+(?:me|us)|enter|return|"
            r"an?\s+(?:call|callback|call\s*back|quote|demo|refund)|"
            r"submit|send|go|(?:the\s+)?[\w-]+\s+button|the\s+[\w-]+(?:\s+[\w-]+)?|"
            r"(?:the\s+)?(?:form|order|ticket|request|booking|reservation|application))\b)*")
_HOLD = (r"(?:(?:don'?t|do\s+not|dont|not)\s+(?:\w+\s+){0,2}?(?:submit|send|sign|press|hit|click|post|book|place|"
         r"register|apply|join)\b[^,.;!]*|hold\s+off\b[^,.;!]*|not\s+yet|without\s+(?:submitting|sending)[^,.;!]*|"
         r"i'?ll\s+(?:review|check|look|send|submit|do|post)\b[^,.;!]*|"
         # "i'll hit post myself": the user presses the button (worker 69: "post myself" was put in a Post box)
         r"i'?ll\s+(?:hit|press|click|tap|push)\s+(?:the\s+)?[\w-]+(?:\s+button)?(?:\s+(?:myself|me|on\s+my\s+own))?\b[^,.;!]*|"
         r"leave\s+it\b[^,.;!]*|"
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
_HOUR_WORDS = ("one two three four five six seven eight nine ten eleven twelve").split()
_CLOCK = (r"(?:half|(?:a\s+)?quarter)\s+(?:past|after|to|till|before)\s+(?:\d{1,2}|" + "|".join(_HOUR_WORDS) + r")"
          r"(?:\s*(?:am|pm|a\.m\.|p\.m\.|in\s+the\s+(?:morning|afternoon|evening)|at\s+night|tonight))?")
_TIME = re.compile(r"(?<![\w@:])(?:" + _CLOCK + r"|\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)|\d{1,2}:\d{2}|noon|midnight|"
                   r"(?<=at\s)\d{1,2}(?:\s+o'?clock)?(?!\s*(?:guests?|people|of\b|\w+\s+(?:street|st|ave|lane|road)))|"
                   r"\d{1,2}\s+o'?clock)(?![\w@])", re.I)
_ZIP = re.compile(r"(?<![\w@.-])\d{5}(?:-\d{4})?(?![\w@.-])", re.I)
_STREET = (r"(?:street|st|avenue|ave|road|rd|lane|ln|drive|dr|boulevard|blvd|way|court|ct|place|pl|terrace|parkway|"
           r"pkwy|circle|cir|highway|hwy|square|sq)")
_ADDRESS = re.compile(r"(?<![\w@])\d+[a-z]?\s+(?:[a-z][\w'-]*\s+){0,3}" + _STREET +
                      r"\b\.?(?:,?\s*(?:apt|apartment|unit|suite|#)\.?\s*\w+)?|"
                      # "12 rue cler", "8 via roma", "3 calle mayor": the street's word before its name
                      r"(?<![\w@])\d+[a-z]?,?\s+(?:rue|via|calle|avenida|avinguda|boulevard|bd|chemin|piazza|strada|"
                      r"carrer|rua|plaza|largo)\s+[a-z][\w'-]*(?:\s+(?!and\b|then\b|put\b)[a-z][\w'-]*){0,3}", re.I)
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
    # "then hit subscribe", "click join": the button's own word after a press verb (worker 64: "hit subscribe" was
    # left in the Email value, and the form wasn't sent)
    rest = _DO_REST.replace(r"submit|send|go|", r"submit|send|go|" + "|".join(map(re.escape, extra)) + "|", 1)
    return re.compile(_ACTION.pattern.replace(_DO + _DO_REST, do + rest), re.I)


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
                    not re.match(r"[\s,]*(?:is\s+|should\s+be\s+|:\s*)?(?:the\s+|just\s+)?same\b", t[e:], re.I) and \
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
            if re.search(r"\bsame$", v, re.I):
                continue                # "username same as my email": a copy of that field (_same_as), not a value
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
        if not out:
            # "order 4 mugs", "buy two shirts": how many of the thing bought (the whole phrase went in Quantity); also
            # when the words handed over start with it ("on the shop page order 4 mugs" hands over "4 mugs for ...")
            for m in re.finditer(rf"(?:^\s*|\b(?:order|buy|get|purchase|add)\s+(?:me\s+|us\s+)?)(?P<n>{_NUM})\s+(?!(?:am|pm|o'?clock|"
                                 rf"dollars?|bucks|percent|minutes?|hours?|days?|weeks?|months?|years?|of)\b)[a-z][\w-]*",
                                 t, re.I):
                n = m.group("n").lower()
                out.append((m.start("n"), m.end(), _NUMBER_WORDS.get(n, n)))
    return out


_NAME_LEAD = (r"\b(?:from|as|for|i'm|i am|im|my name is|my name's|name's|this is|it's|under(?:\s+the\s+name)?|"
              r"to|sign\s+up|register|book(?:\s+it)?\s+for)\s+")
_NAME_BODY = (r"(?!(?:me|my|the|a|an|us|it|you|him|her|them|this|that|someone|as|under|for|with|today|tomorrow|tonight|next|"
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
        if _REQUEST_VERB.match(n) or re.match(r"(?:fill|sign|submit|send)\b", n, re.I):
            continue                           # "... my note called rsvp to fill out this form": a verb, not a name

        if re.match(r"(?:to|for|sign|register|book)\b", m.group(0).strip(), re.I) and len(n.split()) < 2:
            continue                           # "to X" / "for X": a name only when it is a first and a last name
        return m.start("n"), m.end("n"), n
    return None


def match_fields(text: str, labels: list[str], verbs=()) -> dict[str, str]:
    """{label: value} for each form label the words give a value to (see the module docstring). verbs: the
    form's button words, said as what to do with it ("renew it")."""
    labels = [x for x in labels if x and x.strip()]
    text = _without_cleared(text or "", labels)            # "leave the company empty": no value (cleared_fields)
    text = _FILLER.sub(" ", text or "")                     # "name, uh, Ana Lim": the "uh" isn't the name's
    # "the note's title": whose field it is, not a label of its own ("note" isn't the Note Body field)
    owners = {w.lower() for x in labels for w in re.findall(r"[a-z]+", x, re.I) if len(w) > 2}
    text = re.sub(r"\b(?:the\s+|this\s+|that\s+)?(?P<o>[a-z]+)'s\s+(?=(?:" + "|".join(re.escape(x) for x in labels) +
                  r")\b)", lambda m: "" if m.group("o").lower() in owners else m.group(0), text,
                  flags=re.I) if labels else text
    if any(_kind(x) == "email" for x in labels) and "@" not in (text or ""):
        text = spoken_email(text or "")
    text = _name_from_parts(text or "", labels)              # "first name Ada, last name Lowe" for one Name field
    text = _same_for(text, labels)                           # "and the same for the emergency phone"
    if any(_kind(x) == "date" for x in labels):
        text = _ordinal_dates(text)                          # "on the third of march": "on the 3rd of march"
    text = said_as_labels(text or "", labels)               # "surname Lowe" for Last name, "my mobile is" for Phone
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
            # "change the name in the form to robin": where the field is, not its value (worker 64)
            after = _WHERE_FIELD.sub("", after, count=1)
            v, at = _clean(_LINK.sub("", after, count=1)), e
            prev_end = nxt
        v = _label_echo(v, lab)
        if _SEARCH_LABEL.search(lab):
            # "search the store for running shoes": what is searched for, not where (worker 64)
            v = _SEARCH_WHERE.sub("", v, count=1) or v
        if _kind(lab) == "email":
            v = re.sub(r"^address\s+(?:is\s+|:\s*)?(?=[\w.+-]+@)", "", v, flags=re.I)   # "my email address is jo@x.io"
        if v:
            out[lab] = v
            i0 = t.find(v, at)
            vspans[lab] = (i0, i0 + len(v)) if i0 >= 0 else (s, nxt)
    out.update(pre)
    spans = [(s, e) for s, e, _ in found] + list(used) + list(vspans.values())
    _by_kind(t, labels, out, vspans, spans)
    before = set(out)
    _split_address(t, labels, out)                          # "12 Elm Street, Chicago, IL 60614" into its fields
    for lab in set(out) - before:
        i0 = t.find(out[lab])
        if i0 >= 0:
            spans.append((i0, i0 + len(out[lab])))
    _leftover(t, labels, out, spans)
    _same_as(out, labels)                                   # "billing address same as above"
    for lab in list(out):
        out[lab] = spoken_value(lab, out[lab])              # "thirty two" for Age, "half past seven" for Time
    return {k: v for k, v in out.items() if v}


_WHERE_FIELD = re.compile(r"^\s*(?:in|on)\s+(?:the|this|that)\s+(?:form|page|site)\b", re.I)
_SEARCH_LABEL = re.compile(r"\b(?:search|query|keywords?)\b", re.I)
_SEARCH_WHERE = re.compile(r"^(?:(?:the|this|that|my|our)\s+)?(?:[\w.'-]+\s+){0,2}?for\s+(?=\S)", re.I)


# "my name is ana and my address is ana@x.io" with no Address field: "and my address is" says what comes next (the
# email), it isn't the end of the name
_SAYS_NEXT = re.compile(r"(?:\s*(?:,|;|\band\b))+\s*(?:(?:my|our|the|his|her|their|your)\s+(?:[a-z-]+\s+){0,2}?[a-z-]+"
                        r"(?:\s+(?:is|are|would\s+be|should\s+be)|\s*:|'s)?|(?:[a-z-]+\s+){0,2}?[a-z-]+(?:\s+(?:is|are)|\s*:)|"
                        r"e-?mail(?:\s+address)?|address|mail|contact)\s*$", re.I)


def _said_before(head: str) -> str:
    """A value cut before the value said after it, without the words that announce that value."""
    return _SAYS_NEXT.sub("", head) or head


def _cut(out: dict, vspans: dict, lab2: str, s: int, e: int, t: str) -> bool:
    """Take t[s:e] out of lab2's value when it is said at the value's end ("Ana Lopez for saturday") or start."""
    a, b = vspans[lab2]
    if s <= a and e >= b:
        return False
    if e >= b - 1 and s > a:
        head = re.sub(r"(?:\s*(?:,|;|\band\b|\bfor\b|\bon\b|\bat\b|\bwith\b|\bby\b|\bin\b|\bto\b|\bfrom\b|\bthe\b|"
                      r"\bnext\b|\bthis\b))+\s*$", "", _said_before(t[a:s]), flags=re.I).strip(" ,;")
        if not head:
            return False
        out[lab2] = head
        vspans[lab2] = (a, a + len(head))
        return True
    if s > a and e < b and re.search(r"(?:,|;|\bon\b|\bfor\b|\bat\b|\bby\b)\s*$", t[a:s], re.I):
        # "party of 4, on friday at 7pm" taken whole by Party size: the value ends before the date said after it
        # (what follows the date is claimed by its own kind, a time here)
        head = re.sub(r"(?:\s*(?:,|;|\band\b|\bfor\b|\bon\b|\bat\b|\bby\b|\bthe\b|\bnext\b|\bthis\b))+\s*$", "",
                      _said_before(t[a:s]), flags=re.I).strip(" ,;")
        if head:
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
            old = vspans[inside[0]] if inside else None
            if kind == "email" and inside and _kind(inside[0]) in ("address", "name") and \
                    _EMAIL.fullmatch(out.get(inside[0], "").strip().rstrip(".")):
                # "my address is ana@x.io" on a form with Name, Email and Address: an email address is the Email's
                # (worker 64; it was left in Address and Email stayed empty)
                del out[inside[0]]
                vspans.pop(inside[0], None)
                if old in spans:
                    spans.remove(old)
                inside, old = [], None
            if inside and (_kind(inside[0]) == kind or not _cut(out, vspans, inside[0], s, e, t)):
                continue                       # "my name Sam Lee and sam@x.co": the address is Email's, not Name's
            if old is not None and old in spans and vspans.get(inside[0]) != old:
                spans.remove(old)              # the value was cut: what it no longer holds is free for other kinds
                spans.append(vspans[inside[0]])
            picked.append((s, e, v))
            spans.append((s, e))
        for lab, (s, e, v) in zip(labs, picked):
            out[lab] = v
            vspans[lab] = (s, e)
    _address_rest(t, labels, out, vspans, spans)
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


def _address_rest(t: str, labels: list[str], out: dict[str, str], vspans: dict, spans: list) -> None:
    """"221 Baker Street, London, NW1 6XE" with Street, City and Postcode fields: the parts said after the street,
    comma by comma, in the fields for them (a city's words, a postcode with a digit, a state, a country), in the
    order said; the first part that fits none ends it."""
    street = next((lab for lab in labels if _kind(lab) == "address" and lab in out), None)
    if street is None or not any(lab not in out and (_kind(lab) == "zip" or re.search(
            r"\b(?:city|town|locality|suburb|state|province|county|region|country)\b", lab, re.I)) for lab in labels):
        return                              # nowhere else for the rest: the address stays whole in its field
    whole = out[street]
    m = _ADDRESS.match(whole)
    if m and re.match(r"\s*,", whole[m.end():]):
        # the street's field took the whole address ("221 Baker Street, London, NW1 6XE"): the street is its own
        out[street] = m.group(0).strip()
        tail = re.match(r"\s*,\s*(?P<rest>.+)", whole[m.end():])
        at = t.find(whole)
        e = (at + m.end()) if at >= 0 else 0
    elif street in vspans:
        e = vspans[street][1]
        tail = re.match(r"\s*,\s*(?P<rest>[^;:!?]+)", t[e:])
    else:
        return
    if not tail:
        return
    rest = re.split(r"\s+(?:and|then|but)\s+|\s*\.\s+", tail.group("rest"))[0]
    free = lambda rx: [lab for lab in labels if lab not in out and re.search(rx, lab, re.I)]
    city, post = free(r"\b(?:city|town|locality|suburb)\b"), [lab for lab in labels if lab not in out and _kind(lab) == "zip"]
    state, country = free(r"\b(?:state|province|county|region)\b"), free(r"\bcountry\b")
    pos = e
    for part in rest.split(","):
        p = part.strip(" .")
        if not p:
            continue
        if post and re.fullmatch(r"(?=[a-z0-9 -]*\d)[a-z0-9]{2,5}(?:[\s-]?[a-z0-9]{3,4})?", p, re.I):
            lab = post.pop(0)
        elif city and re.fullmatch(r"[a-z][a-z .'-]{1,40}", p, re.I):
            lab = city.pop(0)
            city = []                       # one city; a second words-only part is a state or a country
        elif state and re.fullmatch(r"[a-z][a-z .'-]{1,30}", p, re.I):
            lab = state.pop(0)
        elif country and re.fullmatch(r"[a-z][a-z .'-]{1,40}", p, re.I):
            lab = country.pop(0)
        else:
            break
        s = t.find(p, pos)
        out[lab] = p
        if s >= 0:
            vspans[lab] = (s, s + len(p))
            spans.append((s, s + len(p)))
            pos = s + len(p)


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


_WHOLE_FORM = {"form", "whole form", "entire form", "all fields", "all the fields", "fields", "every field",
               "all of the fields", "everything", "all of it", "it all", "page", "whole page"}


def cleared_fields(text: str, labels) -> list[str]:
    """The form's labels the words say to empty ("actually leave the company empty")."""
    out = []
    for m in _CLEAR.finditer(text or ""):
        said = _words(m.group("a") or m.group("b") or "")
        if " ".join(said) in _WHOLE_FORM:
            return [lab for lab in labels or () if lab]      # "clear the form", "erase all the fields"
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


# ---------------------------------------------------------------------- the user's word for a field, not its label
# (what people say, what a label for it looks like): "surname Lowe" for Last name, "organization Fjord AB" for
# Company, "my mobile is ..." for Telephone, "date of birth ..." for Birthday, "note window seat" for Special requests
_SAID_FOR = (
    (r"surname|family\s+name|last\s+name", lambda lab: _kind(lab) == "last"),
    (r"given\s+name|forename|first\s+name", lambda lab: _kind(lab) == "first"),
    (r"organi[sz]ation|employer|company|business|firm|workplace",
     lambda lab: bool(re.search(r"\b(?:company|organi[sz]ation|employer|business|firm|workplace)\b", lab, re.I))),
    (r"mobile(?:\s+number)?|cell(?:\s*phone)?(?:\s+number)?|phone\s+number|phone|telephone(?:\s+number)?",
     lambda lab: _kind(lab) == "phone"),
    (r"date\s+of\s+birth|birth\s*date|birthday|dob|d\.o\.b\.?",
     lambda lab: bool(re.search(r"\b(?:birth|birthday|dob)\b", lab, re.I))),
    (r"notes?|comments?|special\s+requests?|requests?|remarks?",
     lambda lab: _kind(lab) == "long" or bool(re.search(r"\b(?:requests?|instructions|remarks|notes?)\b", lab, re.I))),
    (r"nick\s*name|preferred\s+name|display\s+name|goes\s+by",
     lambda lab: bool(re.search(r"\b(?:nick\s*name|preferred|display|known\s+as)\b", lab, re.I))),
    (r"job\s+title|position|role|occupation",
     lambda lab: bool(re.search(r"\b(?:role|job|position|occupation|title)\b", lab, re.I)) and _kind(lab) is None),
    (r"(?:street\s+)?address|street", lambda lab: _kind(lab) == "address"),
    (r"zip(?:\s*code)?|postal\s+code|post\s*code", lambda lab: _kind(lab) == "zip"),
    (r"town|city", lambda lab: bool(re.search(r"\b(?:city|town|locality)\b", lab, re.I))),
)


def said_as_labels(text: str, labels: list[str]) -> str:
    """The user's word for a field put as the field's own label, when the form has exactly one field of that kind
    and its own label isn't said ("surname Lowe" -> "Last name Lowe" on a form with First name / Last name)."""
    t = text or ""
    for said, fits in _SAID_FOR:
        labs = [lab for lab in labels if fits(lab)]
        addr = [(m.start(), m.end()) for m in _ADDRESS.finditer(t)]
        if len(labs) != 1 or any(not any(a <= m.start() < b for a, b in addr)
                                 for m in re.finditer(_label_re(labs[0]), t, re.I)):
            continue                # the label's own words are said ("Street" inside "12 Elm Street" isn't)
        lab = labs[0]
        # the word as a label: after the start, a comma, "and", "my", "the", "your"; before its value
        rx = re.compile(rf"(?:(?<=^)|(?<=[,;:]\s)|(?<=\band\s)|(?<=\bmy\s)|(?<=\bthe\s)|(?<=\byour\s)|(?<=\bwith\s)|"
                        rf"(?<=\bplus\s)|(?<=\balso\s)|(?<=^\s))(?:{said})\b(?=\s*(?:is\b|:|should\s+be\b|as\b)?\s*\S)",
                        re.I)
        t, n = rx.subn(lab, t, count=1)
    return t


# ------------------------------------------------------------------------------- "same as above", "the same"
_SAME = re.compile(r"^(?:(?:it'?s|is|use|just)\s+)?(?:the\s+)?same(?:\s+(?:one|thing|address|as\s+(?:above|before|(?:the|my)\s+"
                   r"(?P<as>[\w ]+?)|(?:the\s+)?(?:first|other|previous)\s+one)|as\s+(?:above|before|that)))?"
                   r"(?:\s+(?:one|please))?$", re.I)


def _same_as(out: dict[str, str], labels: list[str]) -> None:
    """A value said as "same as above" / "the same" / "same as the shipping address": that field's value."""
    order = [lab for lab in labels]
    for lab in order:
        v = out.get(lab)
        m = _SAME.match((v or "").strip()) if v else None
        if not m:
            continue
        src = None
        if m.group("as"):
            want = set(_words(m.group("as"))) - {"address", "one", "field", "my", "the", "your"}
            src = next((x for x in order if x != lab and x in out and want & set(_words(x))), None)
        if src is None:
            i = order.index(lab)
            mine = set(_words(lab))
            before = [x for x in order[:i] if x in out and not _SAME.match(out[x].strip())]
            # "billing address same as above": the field above of the same kind (the shipping address), else the
            # one just before
            src = next((x for x in reversed(before) if _kind(x) == _kind(lab) and _kind(lab)), None) or \
                next((x for x in reversed(before) if mine & set(_words(x)) - {"name", "the", "your"}), None) or \
                (before[-1] if before else None)
        if src is not None:
            out[lab] = out[src]
        else:
            out.pop(lab, None)          # nothing to copy: left empty, so it is asked for


# ---------------------------------------------------------------- an address said whole, the form in its parts
_STATES = ("alabama al alaska ak arizona az arkansas ar california ca colorado co connecticut ct delaware de florida fl "
           "georgia ga hawaii hi idaho id illinois il indiana in iowa ia kansas ks kentucky ky louisiana la maine me "
           "maryland md massachusetts ma michigan mi minnesota mn mississippi ms missouri mo montana mt nebraska ne "
           "nevada nv ohio oh oklahoma ok oregon or pennsylvania pa tennessee tn texas tx utah ut vermont vt virginia "
           "va washington wa wisconsin wi wyoming wy").split()
_TWO_WORD_STATES = ("new hampshire", "new jersey", "new mexico", "new york", "north carolina", "north dakota",
                    "rhode island", "south carolina", "south dakota", "west virginia")
_STATE_ABBR = {"nh", "nj", "nm", "ny", "nc", "nd", "ri", "sc", "sd", "wv", "dc"}


def _state_at_end(words: list[str]) -> int:
    """How many of the last words are a US state's name or abbreviation (0: none)."""
    if len(words) >= 2 and " ".join(words[-2:]).lower() in _TWO_WORD_STATES:
        return 2
    if words and (words[-1].lower() in _STATES or words[-1].lower() in _STATE_ABBR):
        return 1
    return 0


def _split_address(t: str, labels: list[str], out: dict[str, str]) -> None:
    """'12 Elm Street, Chicago, IL 60614' on a form with Street / City / State / ZIP: each part in its field."""
    city = next((x for x in labels if re.search(r"\b(?:city|town|locality)\b", x, re.I)), None)
    state = next((x for x in labels if re.search(r"\b(?:state|province|region)\b", x, re.I)), None)
    if not city and not state:
        return
    street = next((x for x in labels if _kind(x) == "address"), None)
    m = _ADDRESS.search(t)
    if not m:
        return
    tail = re.match(r"\s*,?\s*(?P<rest>[A-Za-z][A-Za-z .,'-]*?)\s*,?\s*(?P<zip>\d{5}(?:-\d{4})?)(?![\w-])", t[m.end():]) or \
        re.match(r"\s*,\s*(?P<rest>[A-Za-z][A-Za-z .'-]*?(?:,\s*[A-Za-z][A-Za-z .'-]*?)?)(?P<zip>)(?=\s*(?:[;.]|,\s*$|\band\b|"
                 r"\bthen\b|$))", t[m.end():])
    if not tail or not tail.group("rest").strip():
        return
    rest = tail.group("rest").strip(" ,")
    if re.search(r"\b(?:and|then|submit|send|save|sign|please)\b", rest, re.I):
        rest = re.split(r"\s*\b(?:and|then|submit|send|save|sign|please)\b", rest, flags=re.I)[0].strip(" ,")
    parts = [p.strip() for p in rest.split(",") if p.strip()]
    c = s = None
    if len(parts) >= 2:
        c, s = parts[0], parts[1]
    elif parts:
        w = parts[0].split()
        k = _state_at_end(w)
        if k and len(w) > k:
            c, s = " ".join(w[:-k]), " ".join(w[-k:])
        elif k:
            s = parts[0]
        else:
            c = parts[0]
    if street and (street not in out or out[street].startswith(m.group(0).strip(" ,")) and
                   len(out[street]) > len(m.group(0).strip(" ,")) or
                   (not re.search(r"\d", out[street]) and (c or s) and out[street].split(",")[0].strip() == (c or s))):
        # ("12 Elm Street, Chicago, IL": "Street" said inside the address had taken "Chicago, IL" as its value)
        out[street] = m.group(0).strip(" ,")
    for lab, v in ((city, c), (state, s)):
        if lab and v and lab not in out:
            out[lab] = v


# ------------------------------------------------------------------- values said the way they are spoken
_FILLER = re.compile(r"(?:(?<=,)|(?<=\s)|^)\s*\b(?:u+h+|u+m+|uhm|erm|hmm+)\b\s*,?(?=\s|$)", re.I)


def spoken_email(text: str) -> str:
    """'jo underscore ko at mail dot com', 'z e d at ash dot io', 'sam at hill dot com': the address written."""
    from voxos.agent.mail import spoken_addresses
    t = text or ""
    # "z e d at ash dot io": letters spelled one by one are the one word
    t = re.sub(r"\b(?:[a-z]\s+){1,}[a-z](?=\s+at\s)", lambda m: m.group(0).replace(" ", ""), t, flags=re.I)
    # "jo underscore ko at ...", "lu dash pan at ...": the symbol said, in the part before "at"
    sym = {"underscore": "_", "dash": "-", "hyphen": "-", "plus": "+"}
    t = re.sub(r"\b[a-z0-9]+(?:\s+(?:underscore|dash|hyphen|plus)\s+[a-z0-9]+)+(?=\s+at\s+[a-z0-9])",
               lambda m: re.sub(r"\s+(underscore|dash|hyphen|plus)\s+", lambda x: sym[x.group(1).lower()], m.group(0),
                                flags=re.I),
               t, flags=re.I)
    t = spoken_addresses(t, always=True)
    if "@" not in t:
        # a country's domain the mail list doesn't have ("ivy at cho dot kr"): the form has an email field
        t = _SPOKEN_ANY.sub(lambda m: (re.sub(r"\s+dot\s+", ".", m.group("u"), flags=re.I) + "@" +
                                       re.sub(r"\s+dot\s+", ".", m.group("d"), flags=re.I)).lower(), t, count=1)
    return t


_SPOKEN_ANY = re.compile(r"\b(?P<u>[a-z0-9][\w+-]*(?:\s+dot\s+[a-z0-9][\w+-]*)*)\s+at\s+(?P<d>[a-z0-9][\w-]*"
                         r"(?:\s+dot\s+[a-z0-9][\w-]*)*\s+dot\s+[a-z]{2,6})\b(?!\s+dot\b)", re.I)
_SAME_FOR = r"\b(?:and\s+)?(?:use\s+)?(?:the\s+)?same\s+(?:one\s+|thing\s+|number\s+|again\s+|value\s+)?(?:for|in)\s+(?:the\s+|my\s+)?"


def _same_for(text: str, labels: list[str]) -> str:
    """'phone 312 555 0101, and the same for the emergency phone': that label said with "the same" as its value."""
    t = text
    for lab in sorted(labels, key=len, reverse=True):
        rx = _label_re(lab)
        if rx:
            t = re.sub(_SAME_FOR + rx + r"(?:\s+(?:field|box))?", lambda m: f"{lab} the same", t, count=1, flags=re.I)
    return t


_FIRST_SAID = re.compile(r"\b(?:my\s+)?(?:first|given)\s+name\s+(?:is\s+|'s\s+|:\s*)?(?P<v>[a-z][\w'-]*)", re.I)
_LAST_SAID = re.compile(r"\b(?:my\s+)?(?:(?:last|family)\s+name|surname)\s+(?:is\s+|'s\s+|:\s*)?(?P<v>[a-z][\w'-]*)",
                        re.I)


def _name_from_parts(text: str, labels: list[str]) -> str:
    """'my first name is Ada and my last name is Lowe' on a form with one name field (Name, Full name) and no first
    or last name field: that field's label with the two said together ("Name Ada Lowe")."""
    if any(_kind(x) in ("first", "last") for x in labels):
        return text
    names = [x for x in labels if _kind(x) == "name"]
    f, la = _FIRST_SAID.search(text), _LAST_SAID.search(text)
    if len(names) != 1 or not f or not la or f.start() == la.start():
        return text
    first, last = (f, la) if f.start() < la.start() else (la, f)
    joined = f"{names[0]} {f.group('v')} {la.group('v')}"
    t = text[:first.start()] + joined + text[first.end():last.start()] + text[last.end():]
    return t


_UNITS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen "
                                     "fourteen fifteen sixteen seventeen eighteen nineteen".split())}
_TENS_W = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80,
           "ninety": 90}
_SCALES = {"hundred": 100, "thousand": 1000, "million": 1000000}
_DIGIT_W = {"zero": "0", "oh": "0", "o": "0", **{w: str(i) for w, i in _UNITS.items() if i < 10}}
_NUMWORD = r"(?:" + "|".join(sorted([*_UNITS, *_TENS_W, *_SCALES], key=len, reverse=True)) + r")"
_AMOUNT = re.compile(r"(?<![\w-])(?:(?:a|one)\s+(?=(?:hundred|thousand|million)\b))?" + _NUMWORD +
                     r"(?:(?:[\s-]+|\s+and\s+)" + _NUMWORD + r")*(?![\w-])", re.I)
_DIGIT_RUN = re.compile(r"(?<![\w-])(?:zero|oh|o|one|two|three|four|five|six|seven|eight|nine)(?:[\s-]+(?:zero|oh|o|one|"
                        r"two|three|four|five|six|seven|eight|nine)){2,}(?![\w-])", re.I)
_NUMERIC_LABEL = re.compile(r"\b(?:age|amount|budget|price|cost|salary|income|years?|weight|height|total|donation|"
                            r"deposit|number|count|how\s+much|guests?|people|quantity|qty|tickets?|seats?|size)\b", re.I)
_URL_LABEL = re.compile(r"\b(?:website|web\s*site|site|url|homepage|home\s+page|web\s+page|portfolio|link|domain)\b",
                        re.I)


def _amount(words: str) -> int | None:
    total = cur = 0
    seen = False
    for w in re.split(r"[\s-]+", words.lower()):
        if w in ("and", "a"):
            continue
        if w in _UNITS:
            cur += _UNITS[w]
        elif w in _TENS_W:
            cur += _TENS_W[w]
        elif w == "hundred":
            cur = (cur or 1) * 100
        elif w in _SCALES:
            total += (cur or 1) * _SCALES[w]
            cur = 0
        else:
            return None
        seen = True
    return total + cur if seen else None


def _clock(v: str) -> str:
    m = re.fullmatch(r"(?P<q>half|(?:a\s+)?quarter)\s+(?P<r>past|after|to|till|before)\s+(?P<h>\d{1,2}|\w+)(?P<x>.*)",
                     v.strip(), re.I)
    if not m:
        return v
    h = m.group("h").lower()
    hour = int(h) if h.isdigit() else (_HOUR_WORDS.index(h) + 1 if h in _HOUR_WORDS else None)
    if hour is None or not 1 <= hour <= 12:
        return v
    mins = 30 if m.group("q").lower() == "half" else 15
    if m.group("r").lower() in ("to", "till", "before"):
        hour, mins = (hour - 2) % 12 + 1, 60 - mins
    return f"{hour}:{mins:02d}" + m.group("x")


def spoken_value(label: str, value: str) -> str:
    """A value put the way the field takes it, when it was said in words: an email ("jo underscore ko at mail dot
    com"), digits said one by one for a zip or phone ("six oh six one four" -> 60614), a number for a number field
    ("thirty two" -> 32 for Age, "five thousand dollars" -> "5000 dollars" for Budget), a time ("half past seven" ->
    7:30), a web address ("eve moss dot art" -> evemoss.art). Anything else stays as said."""
    v = str(value or "")
    kind = _kind(label)
    if kind == "email":
        if "@" not in v:
            v = spoken_email(v)
        found = _EMAIL.findall(v)
        # "kai@example.com, then hit subscribe": the one address said is the value (worker 64)
        return found[0].rstrip(".") if len(found) == 1 else v
    if kind in ("zip", "phone"):
        v = _DIGIT_RUN.sub(lambda m: "".join(_DIGIT_W[w.lower()] for w in re.split(r"[\s-]+", m.group(0))), v)
        if kind == "phone":
            # "phone number is 312, 555, 0101": the number, its groups as said
            v = re.sub(r"^(?:number\s+)?(?:is\s+)?(?=[+(\d])", "", v.strip(), flags=re.I)
            v = re.sub(r"(?<=\d),\s*(?=\d)", " ", v)
        return v
    if kind == "date":
        return _spoken_date(v)
    if kind == "time":
        return _clock(v)
    if kind in ("count", None) and _NUMERIC_LABEL.search(label or "") and not _URL_LABEL.search(label or ""):
        def num(m: re.Match) -> str:
            n = _amount(m.group(0))
            return str(n) if n is not None else m.group(0)
        return _AMOUNT.sub(num, v)
    if kind is None and _URL_LABEL.search(label or "") and re.search(r"\s+dot\s+", v, re.I):
        return re.sub(r"\s+", "", re.sub(r"\s+dot\s+", ".", v.strip(), flags=re.I)).lower()
    return v


_ORDINALS = {w: i + 1 for i, w in enumerate(
    "first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth thirteenth fourteenth "
    "fifteenth sixteenth seventeenth eighteenth nineteenth twentieth".split())}
_ORDINALS.update({f"twenty {w}": 20 + i for w, i in list(_ORDINALS.items()) if i < 10})
_ORDINALS.update({f"twenty-{w}": 20 + i for w, i in list(_ORDINALS.items()) if i < 10 and " " not in w})
_ORDINALS.update({"thirtieth": 30, "thirty first": 31, "thirty-first": 31})
_ORDINAL_RE = re.compile(r"\b(?:" + "|".join(sorted(map(re.escape, _ORDINALS), key=len, reverse=True)) + r")\b", re.I)
_SUFFIX = lambda n: "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")   # noqa: E731
_YEAR_RE = re.compile(r"\b(?P<c>nineteen|twenty)\s+(?P<y>(?:oh\s+)?[a-z]+(?:[\s-][a-z]+)?)\b|"
                      r"\btwo\s+thousand(?:\s+and)?(?:\s+(?P<z>[a-z]+(?:[\s-][a-z]+)?))?\b", re.I)


def _spoken_date(v: str) -> str:
    """'march third nineteen ninety' -> 'march 3rd 1990', 'the twenty first of may' -> 'the 21st of may'."""
    def year(m: re.Match) -> str:
        if m.group("c"):
            y = m.group("y").lower()
            n = int(_DIGIT_W[y.split()[1]]) if y.startswith("oh ") and y.split()[1] in _DIGIT_W else _amount(y)
            if n is None or not 0 <= n <= 99 or (n < 10 and not y.startswith("oh ")):
                return m.group(0)
            return str((19 if m.group("c").lower() == "nineteen" else 20) * 100 + n)
        n = _amount(m.group("z")) if m.group("z") else 0
        return str(2000 + n) if n is not None and n < 100 else m.group(0)
    if re.search(_MONTH, v, re.I) or re.search(_WEEKDAY, v, re.I):
        v = _ORDINAL_RE.sub(lambda m: f"{_ORDINALS[m.group(0).lower()]}{_SUFFIX(_ORDINALS[m.group(0).lower()])}", v)
        v = _YEAR_RE.sub(year, v)
    return v


def _ordinal_dates(text: str) -> str:
    """An ordinal said in words next to a month ("the third of march", "may twenty first") as digits."""
    ords = "|".join(sorted(map(re.escape, _ORDINALS), key=len, reverse=True))
    def num(m: re.Match) -> str:
        return _ORDINAL_RE.sub(lambda x: f"{_ORDINALS[x.group(0).lower()]}{_SUFFIX(_ORDINALS[x.group(0).lower()])}",
                               m.group(0))
    rx = re.compile(r"\b(?:the\s+)?(?:" + ords + r")\s+of\s+" + _MONTH + r"\b|\b" + _MONTH + r"\s+(?:the\s+)?(?:" + ords +
                    r")\b", re.I)
    return rx.sub(num, text or "")
