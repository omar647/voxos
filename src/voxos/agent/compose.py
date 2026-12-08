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
# (", open calendar": after a comma, a request verb with its object starts the next request too)
_END = re.compile(r"\s*(?:,\s*(?:and\s+)?then\b|\s+and\s+then\b|[.;]\s+(?:then\s+)?|,\s*(?:and\s+)?(?=(?:go|open|set|turn|"
                  r"play|search|mute|unmute|close|quit|make|start|take|launch)\b\s+\w))\s*", re.I)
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
    send_it = re.search(r"\s*,?\s*(?:and\s+(?:then\s+)?|then\s+)send\s+(?:it|that|the\s+e-?mail)?\s*[.!]*$", t, re.I)
    if send_it:
        t = t[:send_it.start()].strip(" ,")      # "..., saying i'd like march 9 off, and send it"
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
    why = text.strip()
    steps = [Action("open_app", {"name": "Mail"}, why=why),
             Action("wait", {"seconds": 1.0}, why="let Mail come forward"),
             Action("click", {"app": "Mail", "path": "New Message"}, why=why),
             Action("wait", {"seconds": 1.0}, why="let the new message open"),
             Action("set_field", {"app": "Mail", "path": "To", "value": to}, why=why)]
    if subject:
        steps.append(Action("set_field", {"app": "Mail", "path": "Subject", "value": subject}, why=why))
    if body:
        steps.append(Action("set_field", {"app": "Mail", "path": "Message Body", "value": body}, why=why))
    if m.group("verb").lower() == "send" or send_it:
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


# "go to example.com/signup, fill in the full name Jane Doe, the email jane@example.com and the company Acme, then
# create the account": the page, its fields by their labels (fill_form), then the button that was named
_FORM = re.compile(
    r"^(?:please\s+)?(?:can you\s+)?(?:go to|open|visit|head to|pull up)\s+(?P<url>[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}"
    r"(?:/\S*)?)\s*(?:,\s*(?:and\s+)?(?:then\s+)?|\s+and\s+(?:then\s+)?|\s+then\s+)"
    r"(?P<fill>(?:fill\s+(?:in|out)|put|type|enter)\b.+?)"
    r"(?:\s*,?\s*(?:and\s+)?then\s+(?P<submit>[^,]+?))?[.!]*$", re.I)
_SUBMIT_IT = re.compile(r"^(?:submit|send)(?:\s+(?:it|that|the\s+form|the\s+page))?$|^(?:press|hit)\s+(?:return|enter)$",
                        re.I)
_SUBMIT_NAMED = re.compile(r"^(?:(?:click|press|hit|tap)\s+(?:on\s+)?(?:the\s+)?(?P<x>.+?)(?:\s+button)?|"
                           r"(?P<y>(?:create|sign|log|register|save|post|book|subscribe|continue|join|apply|order|"
                           r"check out|request)\b.*))$", re.I)


def form_steps(text: str) -> list[Action] | None:
    """open the page, fill_form with the user's words, then submit as said; None for any other shape."""
    m = _FORM.match((text or "").strip())
    if not m:
        return None
    fill = m.group("fill").strip()
    if not re.search(r"\b(?:field|box)\b", fill, re.I) and not re.match(r"fill\s+(?:in|out)\b", fill, re.I):
        return None                      # "go to x.com and type hello": typing, not a form
    url = m.group("url")
    why = text.strip()
    steps = [Action("open_url", {"url": url if "://" in url else "https://" + url}, why=why),
             Action("wait", {"seconds": 2.0}, why="let the page load"),
             Action("fill_form", {"fields": fill}, why=why)]
    sub = (m.group("submit") or "").strip()
    if sub:
        if _SUBMIT_IT.match(sub):
            steps.append(Action("press_keys", {"keys": "return"}, why=sub))       # Return in a field submits it
        else:
            n = _SUBMIT_NAMED.match(sub)
            if not n:
                return None              # "then set the volume": another request, the planners take it all
            target = re.sub(r"^(?:the|an?)\s+|\s+button$", "", (n.group("x") or n.group("y")).strip(), flags=re.I)
            steps.append(Action("click_text", {"target": target}, why=sub))
    return steps


# a web form said the way people say it: "sign up on example.com/signup with sky@example.com", "on acme.com/contact
# submit a message from Dana Kim, dana@kim.co: please call me back", "rsvp for me at party.example.org/rsvp, I'm Tom
# Baker", or, with the page already open, "sign me up with hello@zoe.fm", "full name Abe Lowe and 4 guests, but
# hold off on sending". The page, its fields from the user's words (fill_form: by label, or by what a value is),
# then Return in the form (the policy confirms it when the form's button is Submit / Send / Place order...), unless
# the user said not to send it yet.
_FORM_URL = re.compile(r"(?:\b(?:on|at|to|in|from|go\s+to|open|visit|head\s+to|pull\s+up)\s+)?(?:the\s+(?:page|site|form)\s+)?"
                       r"(?<![@\w.])(?P<url>(?:https?://)?[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}(?:/[^\s,:;]*)?)(?![@\w])",
                       re.I)
_FORM_VERB = re.compile(r"\b(?:sign\s+(?:me\s+|us\s+)?up|register|rsvp|book(?:\s+a\s+table)?|reserve|enroll|subscribe|"
                        r"fill\s+(?:it\s+|this\s+|the\s+form\s+)?(?:in|out)|(?:contact|signup|sign-up|order)\s+form|"
                        r"(?:support\s+)?ticket|put\s+in\s+my|check\s*out|place\s+the\s+order)\b", re.I)
_FORM_PATH = re.compile(r"/(?:[\w-]*?)(?:contact|sign-?up|register|rsvp|book|ticket|checkout|subscribe|newsletter|apply|"
                        r"form|join|order|feedback|support)", re.I)
_FORM_SUBMIT = re.compile(r"\b(?:submit|send|sign\s+(?:me\s+|us\s+)?up|register|rsvp|book|reserve|enroll|subscribe|join|"
                          r"place\s+the\s+order|order\s+it|check\s*out|open\s+a\s+(?:support\s+)?ticket)\b", re.I)
_FORM_HOLD = re.compile(r"[\s,]*(?:\bbut\s+|\band\s+|\bjust\s+)*(?:"
                        r"(?:don't|do\s+not|dont)\s+(?:submit|send|hit\s+(?:send|submit)|sign\s+me\s+up|press\s+\w+)(?:\s+(?:it|that|the\s+form))?(?:\s+yet)?|"
                        r"hold\s+off(?:\s+on\s+(?:sending|submitting)(?:\s+(?:it|that))?)?|"
                        r"(?:not|without)\s+(?:submitting|sending)(?:\s+(?:it|that))?(?:\s+yet)?|"
                        r"i'?ll\s+(?:review|check|look\s+over|send|submit)\b[^,.;]*|leave\s+it\s+(?:unsent|there|for\s+me)|"
                        r"wait\s+before\s+(?:sending|submitting)[^,.;]*)[.!]*", re.I)
_FORM_THEN_SUBMIT = re.compile(r"[\s,]*(?:\band\s+|\bthen\s+|\band\s+then\s+)*(?:submit|send|sign\s+me\s+up|"
                               r"place\s+the\s+order|register\s+me)(?:\s+(?:it|that|the\s+form|me\s+up))?[.!]*$", re.I)


def web_form_steps(text: str, page_labels=None) -> list[Action] | None:
    """The steps for a web form request (see above), or None. page_labels() gives the field labels of the page
    in front (a browser), [] if there is none; with no address said, the request is for that page's form."""
    t = (text or "").strip()
    if not t or "\n" in t:
        return None
    hold = _FORM_HOLD.search(t)
    rest = (t[:hold.start()] + t[hold.end():]).strip(" ,.") if hold else t
    urls = [m for m in _FORM_URL.finditer(rest) if "@" not in m.group("url")]
    why = t
    if len(urls) == 1:
        m = urls[0]
        url = m.group("url")
        if not (_FORM_VERB.search(rest) or (_FORM_PATH.search(url) and _FORM_SUBMIT.search(rest))):
            return None
        fields = (rest[:m.start()] + " " + rest[m.end():]).strip(" ,.:")
        fields = re.sub(r"^(?:(?:and|then|,)\s+)+", "", fields, flags=re.I)
        if not fields:
            return None
        from voxos.executors.forms import _EMAIL
        if not (_EMAIL.search(fields) or re.search(r"\b(?:name|i'm|i am|as|for|from|number|email|message)\b", fields,
                                                     re.I)):
            return None
        steps = [Action("open_url", {"url": url if "://" in url else "https://" + url}, why=why),
                 Action("wait", {"seconds": 2.0}, why="let the page load"),
                 Action("fill_form", {"fields": fields}, why=why)]
    elif not urls and page_labels is not None:
        if not re.search(r"\b(?:fill|put|enter|change|set|name|email|sign|submit|send|register|rsvp|guests?|card|"
                         r"message|i'm|i am)\b|@", rest, re.I):
            return None
        labels = page_labels() or []
        if not labels:
            return None
        from voxos.executors.forms import match_fields
        if not match_fields(rest, labels):
            return None
        fields = rest
        steps = [Action("fill_form", {"fields": fields}, why=why)]
    else:
        return None
    submit = _FORM_SUBMIT.search(rest) or _FORM_THEN_SUBMIT.search(rest)
    if submit and not hold:
        steps.append(Action("press_keys", {"keys": "return"}, why="send the form"))
    return steps


# "reply saying sounds good and send it" with Mail in use: Reply, the body, and Send only if it was said
_REPLY = re.compile(
    r"^(?:(?:ok(?:ay)?|now|so|then|please|and)[\s,]+)*(?:reply|respond|write back|answer)"
    r"(?:\s+to\s+(?:it|that|this|the\s+(?:e-?mail|message)|him|her|them|[\w.+-]+@[\w.-]+|[a-z]+))?"
    r"(?:\s+(?:saying|with|that says|and say|to say)\s+|\s*:\s*)(?P<body>.+?)"
    r"(?P<send>\s*,?\s*(?:and|then|and then)\s+send\s+(?:it|that|the\s+reply)?)?[.!]*$", re.I)


def reply_steps(text: str, mail_in_use: bool) -> list[Action] | None:
    """Reply to the email that is open in Mail, with the user's words; Send (confirmed) only when they said send."""
    if not mail_in_use:
        return None
    m = _REPLY.match((text or "").strip())
    if not m:
        return None
    body = _clean(m.group("body"))
    if not body:
        return None
    why = text.strip()
    steps = [Action("open_app", {"name": "Mail"}, why=why),
             Action("click", {"app": "Mail", "path": "Reply"}, why=why),
             Action("wait", {"seconds": 1.0}, why="let the reply open"),
             Action("set_field", {"app": "Mail", "path": "Message Body", "value": body}, why=why)]
    if m.group("send"):
        steps.append(Action("click", {"app": "Mail", "path": "Send"}, why=why))   # confirmed by the safety policy
    return steps


# an email said by who sent it or what it's about: "the email from sara", "sara's email", "the email about lunch",
# "the latest email from sara about the report"
_WHICH_EMAIL = (r"(?:(?:the|that|my)\s+)?(?:(?:latest|last|newest|new)\s+)?(?:e-?mail|mail)\s+(?:(?:from|by)\s+"
                r"[\w.@+-]+(?:\s+[\w.@+-]+)?(?:\s+(?:about|on|re)\s+[\w' -]+?)?|(?:about|on|re)\s+[\w' -]+?)"
                r"|[\w.-]+'s\s+(?:(?:latest|last|newest)\s+)?(?:e-?mail|mail)(?:\s+(?:about|on|re)\s+[\w' -]+?)?")
_LEAD = r"^(?:(?:ok(?:ay)?|now|so|then|please|and|can you|could you)[\s,]+)*"
_REPLY_TO_EMAIL = re.compile(
    _LEAD + r"(?:reply|respond|write back|answer)\s+to\s+(?P<which>" + _WHICH_EMAIL + r")"
    r"(?:\s+(?:saying|with|that says|and say|to say)\s+|\s*:\s*)(?P<body>.+?)"
    r"(?P<send>\s*,?\s*(?:and|then|and then)\s+send\s+(?:it|that|the\s+reply)?)?[.!]*$", re.I)
_OPEN_EMAIL = re.compile(_LEAD + r"(?:open|show(?:\s+me)?|read|pull\s+up|bring\s+up|go\s+to|select)\s+(?P<which>"
                         + _WHICH_EMAIL + r")(?:\s+in\s+(?:the\s+)?mail(?:\s+app)?)?[.!]*$", re.I)


def _email_query(which: str) -> str:
    """The words that pick the email: "the email from sara about lunch" -> "sara about lunch"."""
    q = re.sub(r"^(?:(?:the|that|my)\s+)?(?:(?:latest|last|newest|new)\s+)?(?:e-?mail|mail)\s+(?:(?:from|by)\s+)?",
               "", which.strip(), flags=re.I)
    q = re.sub(r"'s\s+(?:(?:latest|last|newest)\s+)?(?:e-?mail|mail)\b", "", q, flags=re.I)
    q = q.strip() or which.strip()
    latest = re.search(r"\b(?:latest|last|newest)\b", which, re.I)
    return f"latest {q}" if latest and not re.search(r"\b(?:latest|last|newest)\b", q, re.I) else q


def email_steps(text: str) -> list[Action] | None:
    """"reply to the email from sara saying ok (and send it)", "open sara's email": that email selected in Mail by
    its sender / subject (show_email; several fit: the agent asks which), then the reply as said."""
    t = (text or "").strip()
    why = t
    m = _REPLY_TO_EMAIL.match(t)
    if m:
        body = _clean(m.group("body"))
        if not body:
            return None
        steps = [Action("open_app", {"name": "Mail"}, why=why),
                 Action("show_email", {"query": _email_query(m.group("which"))}, why=why),
                 Action("click", {"app": "Mail", "path": "Reply"}, why=why),
                 Action("wait", {"seconds": 1.0}, why="let the reply open"),
                 Action("set_field", {"app": "Mail", "path": "Message Body", "value": body}, why=why)]
        if m.group("send"):
            steps.append(Action("click", {"app": "Mail", "path": "Send"}, why=why))   # confirmed by the policy
        return steps
    m = _OPEN_EMAIL.match(t)
    if m:
        return [Action("open_app", {"name": "Mail"}, why=why),
                Action("show_email", {"query": _email_query(m.group("which"))}, why=why)]
    return None


# "in notes, click new note, set the title to shopping list and the body to apples and pears": in that app, the
# click said, then its fields by their labels
_APP_FORM = re.compile(
    r"^(?:please\s+)?(?:in|on|over in)\s+(?:the\s+)?(?P<app>[\w .-]+?)(?:\s+app)?\s*(?:,\s*|\s+)"
    r"(?:click(?:\s+on)?\s+(?P<click>[^,]+?)\s*(?:,\s*(?:and\s+)?(?:then\s+)?|\s+and\s+(?:then\s+)?|\s+then\s+))?"
    r"(?P<fill>(?:set|fill\s+in|fill\s+out|enter|put|type)\s+.+?)[.!]*$", re.I)


def app_form_steps(text: str, installed) -> list[Action] | None:
    m = _APP_FORM.match((text or "").strip())
    if not m:
        return None
    apps = {a.lower(): a for a in installed or []}
    app = apps.get(m.group("app").strip().lower())
    fill = m.group("fill")
    if app is None or not re.search(r"\b(?:the|my)\s+\w+(?:\s+\w+)?\s+(?:to|field|box|as)\b", fill, re.I) or \
            re.search(r"\b(?:volume|brightness|timer|alarm|reminder)\b", fill, re.I):
        return None
    why = text.strip()
    steps = [Action("open_app", {"name": app}, why=why), Action("wait", {"seconds": 1.0}, why="let it come forward")]
    if m.group("click"):
        target = re.sub(r"^(?:the|on)\s+|\s+button$", "", m.group("click").strip(), flags=re.I)
        steps += [Action("click_text", {"target": target, "app": app}, why=why),
                  Action("wait", {"seconds": 1.0}, why="let it open")]
    steps.append(Action("fill_form", {"fields": fill, "app": app}, why=why))
    return steps
