"""An email, written the way a person writes one: open Mail, click New Message, fill To, Subject and the body, each
in its own field.

  "open mail and write a new message to bob@example.com with the subject tacos and the body see you at noon"
      -> open Mail, click New Message, set To = bob@example.com, Subject = tacos, Message Body = see you at noon

Live in the hard set, the local 7B typed "To: bob@example.com\\nSubject: tacos\\n\\nsee you at noon" into Mail's inbox
instead. Every value is the user's own words; a send ("send an email to ...") ends on Mail's Send button, which the
safety policy confirms like any send.

split_compose finds such a request inside a longer one ("..., then go to maps.google.com and set the volume to 15")
so the parts before and after it run on their own.
"""

from __future__ import annotations

import re

from voxos.core.types import Action

_NOUN = r"(?:e-?mail(?:\s+message)?|mail(?:\s+message)?|message|draft)"
_START = re.compile(
    r"\b(?P<verb>write|start|compose|draft|create|make|send|begin|open|do)\s+(?:me\s+|up\s+)?(?:a\s+|an\s+)?"
    rf"(?:(?:new\s+)?(?P<noun>{_NOUN})\s+)?(?:in\s+mail\s+)?to\s+", re.I)
# where the email ends and the next request starts: ", then ...", " and then ...", a sentence break
_END = re.compile(r"\s*(?:,\s*(?:and\s+)?then\b|\s+and\s+then\b|[.;]\s+(?:then\s+)?|,\s*and\s+(?=(?:go|open|set|turn|"
                  r"play|search|mute|close|quit|make|start)\b))\s*", re.I)
_SUBJECT = re.compile(r"(?:,?\s*(?:and\s+)?(?:with\s+)?(?:the\s+|a\s+)?subject(?:\s+line)?(?:\s+of|\s+is|\s*:)?\s+"
                      r"|,?\s+(?:titled|called|entitled)\s+)", re.I)
_BODY = re.compile(r"(?:,?\s*(?:and\s+)?(?:with\s+)?(?:the\s+|a\s+)?(?:message\s+)?(?:body|text)(?:\s+of|\s+is|\s*:)?\s+"
                   r"|,?\s*(?:and\s+)?(?:saying|that\s+says|which\s+says)\s+)", re.I)
_RECIPIENT = re.compile(r"(?P<to>[\w.+-]+@[\w-]+(?:\.[\w-]+)+|[a-z][\w'-]*(?:\s+[a-z][\w'-]*){0,2}?)"
                        r"(?=\s*,?\s*(?:and\s+)?(?:with|saying|that says|which says|titled|called|entitled|subject|"
                        r"the\s+subject|the\s+body|body)\b|\s*$)", re.I)


def _mail_meant(text: str, noun: str | None) -> bool:
    """An email, not a text message: 'email' was said, or Mail, or a subject."""
    return bool(re.search(r"e-?mail", noun or "", re.I) or re.search(r"\bmail\b", text, re.I)
                or re.search(r"\bsubject\b", text, re.I))


def _clean(v: str | None) -> str:
    return re.sub(r"[.!?]+$", "", (v or "").strip().strip("\"'“”")).strip()


def compose_steps(text: str) -> list[Action] | None:
    """The steps for a whole request that writes (or sends) one email, or None."""
    t = text.strip()
    m = _START.search(t)
    if not m:
        return None
    head = t[:m.start()].strip(" ,")
    if _END.search(t, m.end()):
        return None                      # more requests after the email: split_compose runs them on their own
    if head and not re.fullmatch(r"(?:please\s+|can you\s+|now\s+)*(?:(?:open|launch|go to|switch to|in)\s+"
                                 r"(?:the\s+)?mail(?:\s+app)?(?:\s*,?\s*(?:and|then|and then)?)?)?", head, re.I):
        return None                      # something else comes first: split_compose runs it on its own
    if not _mail_meant(t, m.group("noun")):
        return None
    rest = t[m.end():]
    r = _RECIPIENT.match(rest)
    if not r:
        return None
    to = r.group("to").strip()
    tail = rest[r.end():]
    subject = body = None
    sm, bm = _SUBJECT.search(tail), _BODY.search(tail)
    if sm and (not bm or sm.start() < bm.start()):
        subject = tail[sm.end(): bm.start() if bm else len(tail)]
        body = tail[bm.end():] if bm else None
        if tail[:sm.start()].strip(" ,"):
            return None                  # words between the recipient and the subject: not this shape
    elif bm:
        body = tail[bm.end():]
        if sm:                           # "saying hi with the subject lunch"
            body, subject = tail[bm.end(): sm.start()], tail[sm.end():]
        if tail[:bm.start()].strip(" ,"):
            return None
    elif tail.strip(" ,.!?"):
        return None
    subject, body = _clean(subject), _clean(body)
    why = t
    steps = [Action("open_app", {"name": "Mail"}, why=why),
             Action("wait", {"seconds": 1.0}, why="let Mail come forward"),
             Action("click", {"app": "Mail", "path": "New Message"}, why=why),
             Action("wait", {"seconds": 1.0}, why="let the new message open"),
             Action("set_field", {"app": "Mail", "path": "To", "value": to}, why=why)]
    if subject:
        steps.append(Action("set_field", {"app": "Mail", "path": "Subject", "value": subject}, why=why))
    if body:
        steps.append(Action("set_field", {"app": "Mail", "path": "Message Body", "value": body}, why=why))
    if m.group("verb").lower() == "send":
        steps.append(Action("click", {"app": "Mail", "path": "Send"}, why=why))   # confirmed by the safety policy
    return steps


def split_compose(text: str) -> tuple[str, str, str] | None:
    """(before, the email request, after) when a longer request has an email in it, else None. 'before' that only
    opens Mail stays with the email."""
    t = (text or "").strip()
    m = _START.search(t)
    if not m or not _mail_meant(t, m.group("noun")):
        return None
    start = m.start()
    pre = t[:start]
    lead = re.search(r"(?:^|,\s*|\s+and\s+(?:then\s+)?|\s+then\s+)(?:(?:open|launch|go to|switch to|in)\s+(?:the\s+)?"
                     r"mail(?:\s+app)?\s*(?:,\s*|\s+and\s+(?:then\s+)?|\s+then\s+))$", pre, re.I)
    if lead:                             # "..., open mail and write ...": opening Mail is part of the email
        start = lead.start()
        pre = t[:start]
    end = _END.search(t, m.end())
    body = t[start:end.start() if end else len(t)].strip(" ,")
    body = re.sub(r"^(?:,\s*|and\s+(?:then\s+)?|then\s+)", "", body, flags=re.I)
    after = t[end.end():].strip(" ,") if end else ""
    before = re.sub(r"\s*(?:,|\band\b|\bthen\b|\band then\b)\s*$", "", pre.strip(), flags=re.I).strip(" ,")
    if not before and not after:
        return None
    if compose_steps(body) is None:
        return None
    return before, body, after
