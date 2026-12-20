"""Emails said the way people say them (any planner), done field by field in Mail like agent/compose.py:

  "email priya that the report is ready"                       -> To (her address), the body, Send (confirmed)
  "send professor.gray@uni.edu an email asking if office hours are still on friday"
  "shoot an email to bob at example dot com saying lunch is on me"   (a spoken address: bob@example.com)
  "email team at startup dot io running ten minutes late"
  "draft an email to priya about the offsite but don't send it yet"  -> the draft only (subject "the offsite")
  "write leo an email titled slides saying here are the slides from today"   -> written, not sent ("write" never
                                                                                 sends unless "and send it" is said)
  "reply to bob's lunch email saying sounds good", "answer alice's q3 email: thursday works for me",
  "reply to the landlord saying thanks for the heads up" (an inbox sender)  -> that email, Reply, the body (Send only
                                                                                when "and send it" is said)
  "send the draft I have open", "send the draft to leo that's sitting in mail"  -> that draft's Send (confirmed)

A name is the contact's email address when the contact has one (else the name as said, which Mail completes).
"""

from __future__ import annotations

import re
from typing import Callable

from voxos.core.types import Action

_SPOKEN_ADDR = re.compile(r"\b(?P<user>[a-z0-9][\w+-]*(?:\s+dot\s+[a-z0-9][\w+-]*)*)\s+at\s+(?P<dom>[a-z0-9][\w-]*"
                          r"(?:\s+dot\s+[a-z0-9][\w-]*)*\s+dot\s+(?:com|org|net|io|edu|co|me|fm|uk|us|ai|dev|example|gov))\b",
                          re.I)
_ADDR = r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
_HOLD = re.compile(r"[\s,]*(?:\b(?:but|and|just)\s+)*(?:(?:don't|do\s+not|dont)\s+(?:hit\s+)?send(?:\s+it)?(?:\s+yet)?|"
                   r"leave\s+it\s+(?:as\s+a\s+draft|unsent|in\s+drafts)|(?:just\s+)?(?:as|save\s+it\s+as)\s+a\s+draft|"
                   r"i'?ll\s+send\s+it(?:\s+myself)?(?:\s+later)?|not\s+(?:sending|send)\s+it(?:\s+yet)?|"
                   r"hold\s+off\s+on\s+sending(?:\s+it)?)[.!]*", re.I)
_SEND_IT = re.compile(r"\s*,?\s*(?:and\s+(?:then\s+)?|then\s+)(?:(?:hit|press|click|tap)\s+send(?:\s+(?:it|that|the\s+email))?|"
                      r"send\s+(?:it|that|the\s+email)?)\s*[.!]*$", re.I)
_LEAD = re.compile(r"^(?:(?:please|can you|could you|would you|uh|um|so|ok(?:ay)?|hey|just|go ahead and)[\s,]+)+", re.I)
_NAME = r"[a-z][\w'-]*(?:\s+[a-z][\w'-]*)?"
_NEW = [
    # "send priya an email ...", "write leo an email ...", "shoot bob a quick email ..."
    (re.compile(rf"^(?P<verb>send|shoot|fire\s+off|drop|write|draft)\s+(?P<to>{_ADDR}|{_NAME})\s+an?\s+(?:quick\s+|short\s+)?"
                r"e-?mail\b(?P<rest>.*)$", re.I)),
    # "send an email to X ...", "draft an email to X ...", "put together an email to X", "start an email to X"
    (re.compile(rf"^(?P<verb>send|shoot|fire\s+off|drop|write(?:\s+up)?|draft|compose|start|put\s+together|make|create)"
                rf"\s+(?:me\s+)?(?:an?\s+)?(?:quick\s+|short\s+|new\s+)?(?:e-?mail|email\s+message)\s+(?:to|for)\s+"
                rf"(?P<to>{_ADDR}|{_NAME})(?P<rest>(?:\s|,|:|$).*)$", re.I)),
    # "new email to X", "a new message to X": the verb left out
    (re.compile(rf"^(?P<verb>new|a\s+new|another|fresh)\s+(?:e-?mail|mail|email\s+message)\s+(?:to|for)\s+"
                rf"(?P<to>{_ADDR}|{_NAME})(?P<rest>(?:\s|,|:|$).*)$", re.I)),
    # "email priya that ...", "email team@startup.io running late"
    (re.compile(rf"^(?P<verb>e-?mail)\s+(?P<to>{_ADDR}|{_NAME})(?P<rest>(?:\s|,|:|$).*)$", re.I)),
]
_SUBJ = re.compile(r"^\s*,?\s*(?:(?:with\s+)?(?:the\s+|a\s+)?subject(?:\s+line)?(?:\s+of|\s+is|\s*:)?|titled|called|entitled)\s+"
                   r"(?P<s>.+?)(?=\s*,?\s*(?:and\s+)?(?:saying|that\s+says|which\s+says|with\s+the\s+body|body|that|asking)\b|"
                   r"\s*,?\s+and\s+(?:just\s+)?(?:say|tell\s+(?:her|him|them))\b|"
                   r"\s*,\s*|$)", re.I)
_ABOUT = re.compile(r"^\s*,?\s*(?:about|regarding|re|on)\s+(?P<s>.+?)(?=\s*,?\s*(?:and\s+)?(?:saying|that\s+says|asking|"
                    r"telling)\b|\s*,\s*|$)", re.I)
_BODY = re.compile(r"^\s*,?\s*(?:and\s+)?(?:(?:with\s+)?(?:the\s+)?(?:message\s+)?body(?:\s+is|\s*:)?\s+|saying\s+|that\s+says\s+|"
                   r"which\s+says\s+|to\s+say\s+|(?:just\s+)?say\s+(?:that\s+)?|tell\s+(?:them|him|her)\s+(?:that\s+)?|telling\s+(?:them|him|her)\s+(?:that\s+)?|that\s+|:\s*|(?=asking\s))(?P<b>.+)$",
                   re.I)


def spoken_addresses(text: str, always: bool = False) -> str:
    """'bob at example dot com' -> 'bob@example.com' (only where an email is meant; always: it is)."""
    if not always and not re.search(r"\be-?mail\b|\bmail\b", text or "", re.I):
        return text or ""

    def addr(m: re.Match) -> str:
        user = re.sub(r"\s+dot\s+", ".", m.group("user").strip(), flags=re.I)
        dom = re.sub(r"\s+dot\s+", ".", m.group("dom").strip(), flags=re.I)
        return f"{user}@{dom}".lower()
    return _SPOKEN_ADDR.sub(addr, text)


def _body_of(b: str, to: str) -> str:
    # a period at the end is one the user said ("... checking in period": D18); the request's own was cut before
    b = b.strip().strip(" ,").lstrip(".").strip("\"'“”‘’")
    m = re.match(r"^asking\s+(?P<q>(?:if|whether|when|what|where|why|how|who)\b.+)$", b, re.I)
    if m:
        from voxos.agent.messaging import _question
        return _question(m.group("q"), to)
    m = re.match(r"^asking\s+(?:about|for)\s+(?P<x>.+)$", b, re.I)
    if m:
        return f"I'm writing to ask about {m.group('x')}."
    return b[:1].upper() + b[1:] if b else b


def new_email_steps(text: str, address_of: Callable[[str], str | None] | None = None) -> list[Action] | None:
    t = _LEAD.sub("", spoken_addresses((text or "").strip()).strip())
    t = t.rstrip(" .!")
    hold = _HOLD.search(t)
    if hold:
        t = (t[:hold.start()] + t[hold.end():]).strip(" ,.")
    send_it = _SEND_IT.search(t)
    if send_it:
        t = t[:send_it.start()].strip(" ,")
    for pat in _NEW:
        m = pat.match(t)
        if m and m.group("to").strip().lower() not in ("up", "out", "off", "me", "us", "together"):
            break
    else:
        return None
    verb = re.sub(r"\s+", " ", m.group("verb").lower())
    to = m.group("to").strip()
    rest = m.group("rest") or ""
    if "@" not in to:
        to = re.sub(r"\s+(?:one|another(?:\s+one)?)$", "", to, flags=re.I) or to   # "email ingrid one saying ...", after one
        words = to.split()
        if words and words[-1].lower() in ("saying", "that", "about", "titled", "asking", "with", "and", "to"):
            rest = " " + words[-1] + rest
            to = " ".join(words[:-1])
        if len(to.split()) == 2:
            two = to
            one = to.split()[0]
            addr2 = address_of(two) if address_of else None
            if addr2 is None:
                rest = " " + to.split()[1] + rest
                to = one
        if not to or to.lower() in ("me", "it", "them", "him", "her", "the", "a", "an", "my", "an email", "email"):
            return None
        addr = address_of(to) if address_of else None
        if not addr:
            return None              # not someone with an email address: the planners take it
        to = addr
        if address_of:
            # "email lena and yuki that ...", "email lena, yuki and ruth ...": every name said is a recipient of the
            # one email (worker 66: "and yuki that ..." was the body)
            more: list[str] = []
            while True:
                nm = re.match(r"^\s*(?:,\s*(?:and\s+)?|\s+and\s+)(?P<n>[a-z][\w'-]*)(?:\s+(?P<n2>[a-z][\w'-]*))?"
                              r"(?=[\s,:]|$)", rest, re.I)
                if not nm or nm.group("n").lower() in ("then", "say", "saying", "tell", "ask", "send", "also", "that"):
                    break
                got = address_of(f"{nm.group('n')} {nm.group('n2')}") if nm.group("n2") else None
                end = nm.end()
                if not got:
                    got, end = address_of(nm.group("n")), nm.end("n")
                if not got or got == to or got in more:
                    break
                more.append(got)
                rest = rest[end:]
            if more:
                to = ", ".join([to] + more)
    subject = body = None
    r = rest
    sm = _SUBJ.match(r)
    if sm:
        subject = sm.group("s")
        r = r[sm.end():]
    else:
        am = _ABOUT.match(r)
        if am:
            subject = am.group("s")
            r = r[am.end():]
    bm = _BODY.match(r)
    if bm:
        body = bm.group("b")
    elif r.strip(" ,.:"):
        if verb in ("email", "e-mail") or verb in ("send", "shoot", "drop", "fire off", "write", "draft"):
            body = r.strip(" ,.:")    # "email team@startup.io running ten minutes late"
        else:
            return None
    if not subject and not body and not hold and not re.fullmatch(r"[\s,.:]*", r or ""):
        return None
    from voxos.agent.messaging import fixed_in_message, spoken_punctuation
    subject = spoken_punctuation((subject or "").strip(" ,.").strip("\"'“”")) or None
    body = _body_of(spoken_punctuation(fixed_in_message(body)), to) if body else None     # "lunch question mark"
    sends = (verb in ("send", "shoot", "fire off", "drop", "email", "e-mail") or bool(send_it)) and not hold and \
        bool(subject or body)            # "email nina@x.com" alone: the new message to her, nothing in it to send yet
    why = (text or "").strip()
    steps = [Action("open_app", {"name": "Mail"}, why=why),
             Action("wait", {"seconds": 1.0}, why="let Mail come forward"),
             Action("click", {"app": "Mail", "path": "New Message"}, why=why),
             Action("wait", {"seconds": 1.0}, why="let the new message open"),
             Action("set_field", {"app": "Mail", "path": "To", "value": to}, why=why)]
    if subject:
        steps.append(Action("set_field", {"app": "Mail", "path": "Subject", "value": subject}, why=why))
    if body:
        steps.append(Action("set_field", {"app": "Mail", "path": "Message Body", "value": body}, why=why))
    if sends:
        steps.append(Action("click", {"app": "Mail", "path": "Send"}, why=why))     # confirmed by the safety policy
    return steps


_REPLY = re.compile(r"^(?:reply|respond|write\s+back|answer)\s+(?:to\s+)?(?P<which>.+?)(?:'s|s')?\s*(?:(?P<email>e-?mail|message)"
                    r"(?:\s+(?:about|on|re)\s+(?P<about>[\w' -]+?))?)?\s*(?P<sep>\s*:\s*|\s+(?:saying|with|that\s+says|and\s+say|to\s+say|"
                    r"and\s+(?:tell|let)\s+(?:him|her|them)(?:\s+know)?(?:\s+that)?)\s+)(?P<body>.+)$", re.I)


def reply_email_steps(text: str, fits: Callable[[str], int]) -> list[Action] | None:
    """'reply to bob's lunch email saying sounds good', 'answer alice's q3 email: thursday works', 'reply to the
    landlord saying thanks', 'reply to the lunch email cant make it friday': the inbox email the words pick (fits
    gives how many inbox emails fit a query), then Reply and the body; Send (confirmed) only when "and send it" was said."""
    t = _LEAD.sub("", (text or "").strip()).rstrip(" .!")
    hold = _HOLD.search(t)
    if hold:
        t = (t[:hold.start()] + t[hold.end():]).strip(" ,.")
    send_it = _SEND_IT.search(t)
    if send_it:
        t = t[:send_it.start()].strip(" ,")
    said_send = re.match(r"^(?:send|shoot|fire\s+off)\s+(?:a\s+|an\s+)?(?:quick\s+|short\s+)?(?:reply|response)\s+(?:back\s+)?"
                         r"(?:to\s+)?(?P<rest>\S.+)$", t, re.I) or \
        re.match(r"^(?:send|shoot)\s+(?P<who>[\w.' -]+?)\s+(?:a\s+|an\s+)?(?:quick\s+|short\s+)?(?:reply|response)\s+"
                 r"(?P<sep>saying|that\s+says|with|:)\s*(?P<b>\S.+)$", t, re.I)
    if said_send and not hold:
        # "send a reply to hannah's venue email that says ...": "send" was said, so it is sent (confirmed, D5)
        t = f"reply to {said_send.group('rest')}" if "rest" in said_send.groupdict() and said_send.group("rest") \
            else f"reply to {said_send.group('who')} {said_send.group('sep')} {said_send.group('b')}"
        send_it = said_send
    m = _REPLY.match(t)
    which = body = None
    if m:
        which = m.group("which")
        if m.group("about"):
            which = f"{which} {m.group('about')}"
        body = m.group("body")
    else:
        # "reply to the lunch email cant make it friday sorry": the email named, then the words
        m2 = re.match(r"^(?:reply|respond|answer)\s+to\s+(?P<which>(?:the|that)\s+[\w' -]+?\s+e-?mail|[\w.-]+'?s\s+"
                      r"(?:[\w-]+\s+){0,2}e-?mail)\s+(?P<body>\S.+)$", t, re.I)
        if not m2:
            return None
        which, body = m2.group("which"), m2.group("body")
    q = re.sub(r"\b(?:the|that|my|e-?mail|message|from|about)\b", " ", which, flags=re.I)
    q = re.sub(r"'s\b|s'\b", "", q)
    q = re.sub(r"\bq\s+(three|3)\b", "q3", q, flags=re.I)
    q = re.sub(r"\b(\w+?)s\b(?=\s|$)", lambda w: w.group(1) if fits(w.group(1)) and not fits(w.group(0)) else w.group(0), q)
    q = " ".join(q.split())
    if not q or fits(q) != 1:
        return None                  # no email, or several: the planners / the agent's question take it
    body = body.strip().strip("\"'“”")
    body = re.sub(r"^(?:that\s+)", "", body, flags=re.I)
    if not body:
        return None
    from voxos.agent.messaging import fixed_in_message, spoken_punctuation, to_second_person
    body = to_second_person(spoken_punctuation(fixed_in_message(body)), q.split()[0])
    body = body[:1].upper() + body[1:]
    why = (text or "").strip()
    steps = [Action("open_app", {"name": "Mail"}, why=why),
             Action("show_email", {"query": q}, why=why),
             Action("click", {"app": "Mail", "path": "Reply"}, why=why),
             Action("wait", {"seconds": 1.0}, why="let the reply open"),
             Action("set_field", {"app": "Mail", "path": "Message Body", "value": body}, why=why)]
    if send_it and not hold:
        steps.append(Action("click", {"app": "Mail", "path": "Send"}, why=why))     # confirmed by the safety policy
    return steps


_FWD_WHICH = (r"(?:(?:the|that|this|my)(?:\s+[\w.@' -]+?)?|[\w.-]+'?s(?:\s+[\w-]+){0,3}?)\s+(?:e-?mail|message|mail)"
              r"(?:\s+(?:from|about|on|re)\s+[\w.@' -]+?)?")
_FORWARD = re.compile(
    rf"^(?:forward|fwd|pass\s+(?:along|on))\s+(?P<which>{_FWD_WHICH})\s+(?:on\s+|along\s+)?to\s+(?P<to>{_ADDR}|{_NAME})$|"
    rf"^(?:forward|fwd)\s+(?P<to2>{_ADDR}|{_NAME})\s+(?P<which2>{_FWD_WHICH})$", re.I)


def forward_email_steps(text: str, fits: Callable[[str], int],
                        address_of: Callable[[str], str | None] | None = None,
                        newest: Callable[[], str | None] | None = None) -> list[Action] | None:
    """'forward the email from coach to sam', 'forward bob's invoice email to priya', 'forward nadia the lunch email':
    the one inbox email the words pick, Mail's Forward, the recipient, Send (confirmed by the policy; "but don't send
    it" leaves the draft). Words to add to it, several emails that fit, or no one with that name: the planners."""
    t = _LEAD.sub("", spoken_addresses((text or "").strip(), always=True)).rstrip(" .!")
    hold = _HOLD.search(t)
    if hold:
        t = (t[:hold.start()] + t[hold.end():]).strip(" ,.")
    send_it = _SEND_IT.search(t)
    if send_it:
        t = t[:send_it.start()].strip(" ,")
    m = _FORWARD.match(t)
    if not m:
        return None
    which = m.group("which") or m.group("which2") or ""
    to = (m.group("to") or m.group("to2") or "").strip()
    q = re.sub(r"\b(?:the|that|this|my|e-?mail|message|from|about|latest|last|newest|most\s+recent)\b", " ", which, flags=re.I)
    q = re.sub(r"'s\b|s'\b", "", q)
    q = " ".join(q.split())
    if re.search(r"\b(?:latest|last|newest|most\s+recent)\b", which, re.I):
        if not q:
            got = newest() if newest else None      # "the latest email": the newest in the inbox
            q = f"id:{got}" if got else ""
        else:
            q = f"latest {q}"
    if not q or not q.startswith("id:") and fits(q) != 1:
        return None
    if to.lower() in ("me", "myself", "it", "them", "him", "her", "us"):
        return None
    if "@" not in to:
        addr = address_of(to) if address_of else None
        if not addr:
            return None
        to = addr
    why = (text or "").strip()
    steps = [Action("open_app", {"name": "Mail"}, why=why),
             Action("show_email", {"query": q}, why=why),
             Action("click", {"app": "Mail", "path": "Forward"}, why=why),
             Action("wait", {"seconds": 1.0}, why="let the forward open"),
             Action("set_field", {"app": "Mail", "path": "To", "value": to}, why=why)]
    if not hold:
        steps.append(Action("click", {"app": "Mail", "path": "Send"}, why=why))     # confirmed by the safety policy
    return steps


_SEND_DRAFT = re.compile(r"^(?:send|send\s+off|send\s+out)\s+(?:the|that|my|this)\s+(?:(?P<subj>[\w' -]+?)\s+)?"
                         r"(?:(?:e-?mail\s+)?draft(?:\s+e-?mail)?|(?<=\s)e-?mail)"
                         r"(?:\s+i\s+(?:was\s+writing|was\s+working\s+on|wrote|started|drafted|began))?(?:\s+(?:to|for)\s+(?P<to>[\w.@+-]+(?:\s+[\w.@+-]+)?))?"
                         r"(?:\s+(?:about|on|re)\s+(?P<about>[\w' -]+?))?"
                         r"(?P<tail>\s*,?\s*(?:that'?s\s+(?:sitting\s+)?in\s+mail|that'?s\s+open|i\s+have\s+open|"
                         r"i'?ve\s+got\s+open|(?:that'?s\s+)?in\s+(?:my\s+)?drafts|(?:that'?s\s+)?(?:sitting\s+)?in\s+mail|"
                         r"not\s+the\s+other\s+one|open\s+(?:right\s+)?now|in\s+front))*$", re.I)


def is_draft_request(text: str) -> bool:
    """'send the draft I have open', 'send the slides email': sending an email already written (a draft)."""
    return bool(_SEND_DRAFT.match(_LEAD.sub("", (text or "").strip()).rstrip(" .!")))


def send_draft_steps(text: str, drafts: list[dict], address_of: Callable[[str], str | None] | None = None,
                     ask_to: Callable[[dict], str | None] | None = None,
                     ask_which: Callable[[list[dict]], int | None] | None = None) -> list[Action] | None:
    """'send the draft I have open', 'send the draft to leo that's sitting in mail', 'send the draft to alice, not the
    other one', 'send the numbers draft': the Send button of the one draft (a compose window) those words pick.
    drafts: [{"to", "subject", "send"}] where send is the path of that window's Send button. A draft with no
    recipient, no draft, or several that fit: None (the planners / the agent's question take it), or with ask_which
    (ask_which(drafts) -> the index of the one meant, None: no answer, nothing sent) that question. A draft with no
    recipient and ask_to: who it goes to is asked (ask_to(draft) -> an address or name, None: no answer), put in its
    To field, then Send."""
    t = _LEAD.sub("", (text or "").strip()).rstrip(" .!")
    m = _SEND_DRAFT.match(t)
    if not m or not drafts:
        return None
    pool = list(drafts)
    who = (m.group("to") or "").strip()
    if who:
        addr = (address_of(who) if address_of else None) or who
        pool = [d for d in pool if addr.lower() in d.get("to", "").lower() or
                who.lower().split()[0] in d.get("to", "").lower()]
    words = " ".join(x for x in (m.group("subj"), m.group("about")) if x)
    words = re.sub(r"\b(?:the|a|an|new|last|latest|e-?mail|draft)\b", " ", words, flags=re.I).split()   # "the email draft"
    if words:
        pool = [d for d in pool if all(w.lower() in (d.get("subject", "") + " " + d.get("to", "")).lower()
                                       for w in words)]
    if 2 <= len(pool) <= 5 and ask_which is not None and all(d.get("send") for d in pool):
        k = ask_which(pool)      # "send my draft" with two drafts: which one, by subject and recipient
        if k is None:
            return []            # no answer: nothing is sent
        pool = [pool[k]]
    if len(pool) != 1 or not pool[0].get("send"):
        return None
    why = (text or "").strip()
    first: list[Action] = []
    if not pool[0].get("to", "").strip():
        if ask_to is None or not pool[0].get("to_path"):
            return None
        said = ask_to(pool[0])
        if not said:
            return []           # no answer: nothing is sent
        said = spoken_addresses(re.sub(r"^(?:(?:send\s+it\s+|it'?s\s+|it\s+goes\s+)?to|for)\s+", "",
                                       said.strip().rstrip(" .!"), flags=re.I), always=True)
        addr = re.search(_ADDR, said)
        to = addr.group(0) if addr else ((address_of(said) if address_of else None) or said)
        # one draft open: its fields by their labels (the reply says "filled in To and clicked Send")
        first = [Action("set_field", {"app": "Mail", "path": "To" if len(drafts) == 1 else pool[0]["to_path"],
                                      "value": to}, why=f"the draft goes to {to}, as the user answered")]
    send = "Send" if first and len(drafts) == 1 else pool[0]["send"]
    return first + [Action("click", {"app": "Mail", "path": send}, why=why)]   # confirmed by the safety policy
