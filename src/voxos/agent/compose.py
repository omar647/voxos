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
                   r"|,?\s*(?:and\s+)?(?:saying|that\s+says|which\s+says)\s+"
                   # "... with the subject slides and say they're attached": what follows "and say" is the body
                   r"|,?\s*(?:and\s+(?:just\s+)?(?:say|tell\s+(?:her|him|them))|to\s+say)\s+(?:that\s+)?)", re.I)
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
    if not subject and not body and (m.group("verb").lower() == "send" or send_it):
        return None     # "send an email to chloe": nothing to send yet (the mail path asks what to say; never empty)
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
    r"(?:\s*,?\s*(?:and\s+)?then\s+(?P<submit>[^,]+?)|\s*,?\s+and\s+(?P<submit2>(?:submit|send)(?:\s+(?:it|that|the\s+form))?|"
    r"(?:press|hit)\s+(?:return|enter)))?[.!]*$", re.I)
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
    sub = (m.group("submit") or m.group("submit2") or "").strip()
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
                        r"form|join|order|feedback|support|trial|claim|redeem|waitlist|demo|quote)", re.I)
_FORM_SUBMIT = re.compile(r"\b(?:submit|send|sign\s+(?:me\s+|us\s+)?up|register|rsvp|book|reserve|enroll|subscribe|join|"
                          r"place\s+the\s+order|order\s+it|check\s*out|open\s+a\s+(?:support\s+)?ticket|claim|redeem|apply|"
                          r"(?:start|get|activate)\s+(?:the|my|a|our)\s+(?:free\s+)?trial)\b", re.I)
_FORM_HOLD = re.compile(r"[\s,]*(?:\bbut\s+|\band\s+|\bjust\s+)*(?:"
                        r"(?:don't|do\s+not|dont)\s+(?:submit|send|hit\s+\w+|click\s+\w+|apply|claim|redeem|sign\s+me\s+up|press\s+\w+)(?:\s+(?:it|that|the\s+form))?(?:\s+yet)?|"
                        r"hold\s+off(?:\s+on\s+(?:sending|submitting)(?:\s+(?:it|that))?)?|"
                        r"(?:not|without)\s+(?:submitting|sending)(?:\s+(?:it|that))?(?:\s+yet)?|"
                        r"i'?ll\s+(?:review|check|look\s+over|send|submit|post)\b[^,.;]*|"
                        r"i'?ll\s+(?:hit|press|click|tap|push)\s+(?:the\s+)?[\w-]+(?:\s+button)?(?:\s+(?:myself|me|on\s+my\s+own))?\b[^,.;]*|"
                        r"leave\s+it\s+(?:unsent|there|for\s+me)|"
                        r"wait\s+before\s+(?:sending|submitting)[^,.;]*)[.!]*", re.I)
_FORM_THEN_SUBMIT = re.compile(r"[\s,]*(?:\band\s+|\bthen\s+|\band\s+then\s+)*(?:submit|send|sign\s+me\s+up|"
                               r"place\s+the\s+order|register\s+me|continue|save|proceed|finish)(?:\s+(?:it|that|the\s+form|me\s+up))?[.!]*$", re.I)


# "donate 20 dollars", "order 3 of them", "buy two": the form's button word and the one number it takes
_AMOUNT_SAID = re.compile(r"^(?:(?:please|just|ok(?:ay)?|and|now|i\s+want\s+to|i'?d\s+like\s+to|let'?s)\s+)*(?P<v>[a-z]+)\s+"
                          r"(?:me\s+)?(?:\$\s?)?(?P<n>\d+(?:\.\d{1,2})?)(?:\s+(?:dollars?|bucks|euros?|pounds?|usd|"
                          r"of\s+(?:them|those|these|it)|items?|pieces?|units?|tickets?|copies))?(?:\s+please)?[.!]*$", re.I)


_MESSAGE_BOX = re.compile(r"message|type|write|chat|reply|compose|send", re.I)


def chat_message(text: str, contacts: list[str] | None = None) -> tuple[str, str] | None:
    """(who, words) of a request to message someone in a chat app ("message selin on whatsapp that the train is
    delayed" -> ("selin", "the train is delayed")), the chat's name taken out; None when it isn't one or says no
    words. The words are what messaging.parse_message makes of the rest, as for a text."""
    from voxos.agent.messaging import CHAT_SERVICE, _A_SERVICE, _ON_SERVICE, _SERVICE_VERB, parse_message
    t = (text or "").strip()
    if not re.search(CHAT_SERVICE, t, re.I):
        return None
    # where it goes, said once before the words ("on whatsapp tell nadia ...", "message selin on whatsapp that ...");
    # a chat app said inside the words stays theirs ("... that i'm on slack")
    t = _SERVICE_VERB.sub("message ", t, count=1)
    t = _A_SERVICE.sub("a message", t, count=1)
    t = _ON_SERVICE.sub(" ", t, count=1)
    t = re.sub(r"\s+", " ", t).strip(" ,")
    found = parse_message(t, contacts)
    return found if found and found[1].strip() else None


def _same_person(said: str, peer: str) -> bool:
    """'selin' / 'the family group' said, 'Selin Kaya' / 'Family' the chat open: the same one."""
    stop = {"the", "my", "our", "group", "chat", "a", "an"}
    s = {w for w in re.findall(r"[a-z0-9]+", said.lower()) if w not in stop}
    p = {w for w in re.findall(r"[a-z0-9]+", peer.lower()) if w not in stop}
    return bool(s and p and (s <= p or p <= s))


def _this_chat_named(rest: str, service: str) -> str:
    """'type joining in 2 in the teams chat and send it' on Microsoft Teams: 'in the teams chat' says where the words
    go (the chat in front), it isn't words for its box (worker 71: they were sent with the message)."""
    from voxos.agent.messaging import _ON_SERVICE
    m = _ON_SERVICE.search(rest)
    if not m or m.start() == 0:
        return rest
    named = re.sub(r"(?i)^\W*(?:on|in|via|over|through|using|with)\s+(?:the\s+)?|\s+(?:app|chat)\b.*$|[\s,]+$", "",
                   m.group(0))
    if re.sub(r"\s+", "", named.lower()) not in re.sub(r"\s+", "", service.lower()):
        return rest                 # another chat app named: not the one in front, left as it was
    return (rest[:m.start()] + " " + rest[m.end():]).strip()


def _chat_steps(t: str, rest: str, held: bool, labels: list[str], chat: tuple, contacts) -> list[Action] | None:
    """A message to someone, said on a web chat's page (D114): its words in the message box and Return (the policy
    confirms a web chat's send, D102), only when the conversation open is with the one named; else said, nothing
    typed. None when the words aren't a message to someone (the form path reads them as before)."""
    found = chat_message(rest, contacts)
    if not found:
        return None
    to, words = found
    box = next((x for x in labels if _MESSAGE_BOX.search(x)), labels[0] if len(labels) == 1 else None)
    if box is None:
        return None
    service, peer = chat
    if not peer:
        return [Action("done", {"summary": f"I can't tell who the chat open in {service} is with, so I didn't write "
                                           f"to {to} there. Open the chat with {to}, then ask me again."}, why=t)]
    if not _same_person(to, peer):
        return [Action("done", {"summary": f"The chat open in {service} is with {peer}, not {to}, so I didn't write "
                                           f"anything. Open the chat with {to}, then ask me again."}, why=t)]
    steps = [Action("fill_form", {"fields": f"{box}: {words}"}, why=t)]
    if not held:
        steps.append(Action("press_keys", {"keys": "return"}, why=f"send it to {peer} on {service}"))
    return steps


def web_form_steps(text: str, page_labels=None, page_buttons=None, chat_page=None, contacts=None) -> list[Action] | None:
    """The steps for a web form request (see above), or None. page_labels() gives the field labels of the page
    in front (a browser), [] if there is none; with no address said, the request is for that page's form.
    chat_page() gives (the chat, who its open conversation is with) when that page is a web chat (Agent._chat_page),
    and contacts() the contact names: a message to someone there is only its words, into that person's chat
    (_chat_steps). Both are passed by the caller (worker 71: they were found through page_labels.__self__)."""
    t = (text or "").strip()
    if not t or "\n" in t:
        return None
    if re.match(r"^(?:(?:so|and|ok(?:ay)?|wait|hey|now)[\s,]+)*(?:what|which|who|how|where|when|is|are|does|do|did)\b", t, re.I) \
            and not _FORM_URL.search(t):
        return None                 # "what's in the name field", "which fields are empty": a question, not values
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
        labels = page_labels() or []
        if not labels:
            return None
        chat = chat_page() if chat_page is not None else None
        if chat:
            # "message selin on whatsapp that the train is delayed" on WhatsApp Web: the message's words, not the
            # whole request, and only into the chat with selin (worker 69: the request filled the box, and
            # "send selin a whatsapp saying ..." pressed Return in whichever chat was open)
            said = _chat_steps(t, rest, bool(hold), labels, chat, contacts() if contacts is not None else None)
            # only where this path already took the words for the page's box (a bug fix, D88: "on whatsapp tell
            # nadia ..." was never taken here and stays with the planners)
            if said is not None and web_form_steps(text, lambda: labels, page_buttons) is not None:
                return said
            rest = _this_chat_named(rest, chat[0])
        from voxos.executors.forms import _label_re, button_verbs, cleared_fields, match_fields, said_actions
        verbs = button_verbs(page_buttons() if page_buttons is not None else [])
        cleared = cleared_fields(t, labels)
        if cleared:
            # "actually leave the company empty and submit it": the hold-like "leave ... empty" names a field
            rest = t
        got = match_fields(rest, labels, verbs)
        amount = _AMOUNT_SAID.match(rest)
        button_words = {w.lower() for b in (page_buttons() if page_buttons is not None else []) or []
                        if len(str(b).split()) <= 3 for w in re.findall(r"[A-Za-z]+", str(b))}
        if not got and not cleared and amount and len(labels) == 1 and \
                amount.group("v").lower() in button_words - {"the", "a", "an", "now", "my", "to", "it"}:
            # "donate 20 dollars" on a page whose one field takes the amount and whose button says Donate, "order 3 of
            # them" with Quantity and Place order: that number in the field, and the form's button (the policy confirms
            # buttons that spend money or send the form, D14)
            return [Action("fill_form", {"fields": f"{labels[0]}: {amount.group('n')}"}, why=why),
                    Action("press_keys", {"keys": "return"}, why="send the form")]
        parts = re.split(r"\s*,\s*", rest, maxsplit=1)
        lead = _AMOUNT_SAID.match(parts[0]) if len(parts) == 2 and len(labels) > 1 else None
        if lead and lead.group("v").lower() in button_words - {"the", "a", "an", "now", "my", "to", "it"}:
            # "donate 50 dollars, name owen price" on a form with Name and Amount: the number in the field that takes it
            # (the one of that kind, else the one field the rest leaves empty), the rest as said, and the form's
            # button (D14 confirms it) (worker 53: the amount was left out and the page refused it)
            rest_got = match_fields(parts[1], labels, verbs)
            left = [lab for lab in labels if lab not in rest_got]
            target = next((lab for lab in left if re.search(r"amount|donation|total|sum|price|quantity|qty|how\s+much|"
                                                             r"number\s+of|count", lab, re.I)), None) or \
                (left[0] if len(left) == 1 else None)
            if target and rest_got:
                return [Action("fill_form", {"fields": f"{target}: {lead.group('n')}, {parts[1]}"}, why=why),
                        Action("press_keys", {"keys": "return"}, why="send the form")]
        if not got and not cleared:
            return None
        # the words are about this form: a fill verb, a value only a form takes, or one of the form's own labels
        if not (re.search(r"\b(?:fill|put|enter|type|change|set|make|use|name|email|sign|submit|send|register|rsvp|"
                          r"guests?|card|message|i'm|i am|my|book|reserve|order|apply|join|subscribe|request|file)\b|"
                          r"@|\d", rest, re.I) or
                any(re.search(_label_re(lab), rest, re.I) for lab in got) or cleared):
            return None
        submit, held = said_actions(t, verbs, labels)
        from voxos.executors.forms import _SEARCH_LABEL
        if not submit and not held and got and all(_SEARCH_LABEL.search(k) for k in got) and \
                re.match(r"^\W*(?:(?:please|now|ok(?:ay)?|and|then|so)\s+)*search\b", t, re.I):
            # "search the store for running shoes" on a page with a search box: the search is run, not only typed
            # (worker 64: the box was filled and nothing searched)
            submit = True
        secret = re.search(r"(?:\s*,?\s*(?:and|with|plus)\s+)?(?:the\s+|my\s+)?\b(?:password|passcode|pin)\b(?:\s+is)?\s*:?\s*\S+",
                           rest, re.I)
        if secret and re.sub(r"\s+", " ", (rest[:secret.start()] + rest[secret.end():])).strip(" ,"):
            # "log me in with hannah@x.com and password hunter2": the rest filled in; a password is never typed by
            # VoxOS (the policy refuses it), so the form isn't sent either: the user types it and logs in
            kept = (rest[:secret.start()] + rest[secret.end():]).strip(" ,")
            return [Action("fill_form", {"fields": kept}, why=why),
                    Action("say", {"text": "I filled in the rest, but I don't type passwords: put yours in "
                                               "yourself, then log in."}, why=why)]
        if submit:
            # "message: when do you open, then send it": the words that send it aren't the message
            rest = re.sub(r"[\s,;]+(?:(?:and|then|now|ok(?:ay)?)[\s,]+)*(?:send|submit|post)\s+(?:it|that|the\s+form)"
                          r"(?:\s+(?:off|now|please))*[\s.!]*$", "", rest, flags=re.I) or rest
        steps = [Action("fill_form", {"fields": rest}, why=why)]
        if submit and not held and (not hold or cleared):
            steps.append(Action("press_keys", {"keys": "return"}, why="send the form"))
        return steps
    else:
        return None
    # what the words say to do, not a word of the address ("... on news.example.com/subscribe" only fills it)
    submit = _FORM_SUBMIT.search(fields) or _FORM_THEN_SUBMIT.search(fields)
    if submit and not hold:
        steps.append(Action("press_keys", {"keys": "return"}, why="send the form"))
    return steps


# "go to clinic.com/appointment and request an appointment for Sam Ortiz on tuesday", "on survey.io/q fill in age
# 34 and city Denver", "subscribe kai@mail.com to the newsletter on news.site.com": the page first, as said, then the
# rest of the words for the page that is then in front (its form, by the form's own labels).
_PAGE_NAV = re.compile(r"(?:\b(?:(?:go|head|navigate|hop|jump)\s+(?:over\s+)?to|open(?:\s+up)?|visit|pull\s+up|load|"
                       r"bring\s+up|on|at|in|from|to|via|using|through)\s+)?(?:the\s+(?:page|site|website|form)\s+)?"
                       r"(?<![@\w.])(?P<url>(?:https?://)?[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}(?:/[^\s,:;]*)?)(?![@\w])"
                       r"(?:\s+(?:page|site|website|form))?", re.I)
_PAGE_REST = re.compile(r"\b(?:fill|put|enter|type|sign|submit|send|register|rsvp|book|reserve|enroll|subscribe|join|"
                        r"apply|order|request|file|check\s*out|ticket|form|contact|my\s+name|i'm|i\s+am|name|email|"
                        r"phone|address|message|subject|comments?|guests?|code|ship|buy|leave|save|city|state|country|zip|postal|"
                        r"street|company|surname|birthday)\b|@|\d", re.I)


def page_and_rest(text: str) -> tuple[str, str] | None:
    """('open <page>', the rest of the words) when a request names one web page and says, besides opening it,
    something to fill in or send there; None otherwise."""
    t = (text or "").strip()
    if not t or "\n" in t:
        return None
    urls = [m for m in _PAGE_NAV.finditer(t) if "@" not in m.group("url") and
            not re.fullmatch(r"[\w-]+\.(?:txt|md|pdf|docx?|csv|py|js|json|png|jpe?g|key|pages|xlsx?)", m.group("url"), re.I)]
    if len(urls) > 1:
        # "apply on careers.co/apply as Tim Ng, linkedin.com/in/timng": the page is the one said as a place to go
        urls = [m for m in urls if m.start("url") != m.start()] or urls
    if len(urls) != 1 or "/" not in urls[0].group("url") and not re.search(r"\.(?:com|org|net|io|co|dev|app|us|fr|de|"
                                                                            r"uk|me|ai|edu|gov)\b", urls[0].group("url")):
        return None
    m = urls[0]
    if m.start() != 0 and m.start("url") == m.start():
        return None                      # "type github.com and press return": the address is typed, not a page opened
    rest = (t[:m.start()] + " " + t[m.end():]).strip()
    rest = re.sub(r"\s+([,.;:!?])", r"\1", re.sub(r"\s{2,}", " ", rest))
    rest = re.sub(r"^(?:(?:and|then|so|,|please|can\s+you|could\s+you)\s*)+", "", rest, flags=re.I).strip(" ,.:;")
    rest = re.sub(r"(?:\s*,?\s*\b(?:and|then|there|on|at|to|in))+$", "", rest, flags=re.I).strip(" ,.:;")
    if len(_words_of(rest)) < 2 or not _PAGE_REST.search(rest):
        return None
    return "open " + m.group("url"), rest


def _words_of(s: str) -> list[str]:
    return re.findall(r"[\w@.'-]+", s or "")


# "ok send", "submit", "send it off", "book it" with a filled-in form in front: Return in the form
def submit_steps(text: str, page_values, page_buttons=None) -> list[Action] | None:
    t = (text or "").strip().rstrip(".!")
    if not t or len(t.split()) > 6:
        return None
    from voxos.executors.forms import _action_re, button_verbs, said_actions
    verbs = button_verbs(page_buttons() if page_buttons is not None else [])
    padded = " " + t + " "
    m = _action_re(verbs).match(padded)
    if not m or padded[m.end():].strip(" ,.!"):
        return None
    submit, hold = said_actions(t, verbs)
    if not submit or hold:
        return None
    values = page_values() or {}
    if not any(str(v or "").strip() for v in values.values()):
        # nothing filled in yet: only "sign me up" / "register" / the form's own button word is for this form (a bare
        # "send it" may be about something else). The form then says what it needs, and that is asked for.
        own = r"sign\s+(?:me\s+|us\s+)?up|register(?:\s+me)?|rsvp|subscribe(?:\s+me)?|join|" \
              r"(?:submit|send)\s+(?:the|this)\s+form"      # (worker 64: "submit the form" is about this form)
        if not values or not re.search(r"\b(?:" + own + "|" + "|".join(map(re.escape, verbs or ["x^"])) + r")\b", t, re.I):
            return None
        buttons = list(page_buttons() if page_buttons is not None else [])
        said = [b for b in buttons if re.search(r"\b" + re.escape(b.split()[0]) + r"\b", t, re.I)] if buttons else []
        target = said[0] if len(said) == 1 else buttons[0] if len(buttons) == 1 else None
        # Return with no field focused does nothing: the form's own button is pressed
        return [Action("click_text", {"target": target}, why=t)] if target else None
    return [Action("press_keys", {"keys": "return"}, why=t)]


# "reply saying sounds good and send it" with Mail in use: Reply, the body, and Send only if it was said
_REPLY = re.compile(
    r"^(?:(?:ok(?:ay)?|now|so|then|please|and)[\s,]+)*(?:reply|respond|write back|answer)"
    r"(?:\s+to\s+(?:it|that|this|the\s+(?:e-?mail|message)|him|her|them|[\w.+-]+@[\w.-]+|[a-z]+))?"
    r"(?:\s+(?:saying|with|that says|and say|to say)\s+|\s*:\s*)(?P<body>.+?)"
    r"(?P<send>\s*,?\s*(?:and|then|and then)\s+send\s+(?:it|that|the\s+reply)?)?[.!]*$", re.I)


# "reply tacos sounds great and send it" with an email open: the words right after "reply" (D41 for a Mail reply)
_REPLY_BARE = re.compile(
    r"^(?:(?:ok(?:ay)?|now|so|then|please|and)[\s,]+)*(?:reply|write\s+back)\s+(?!(?:to|back|all|with|saying|that|it|"
    r"him|her|them|me|later|now|please)\b)(?P<body>\S.+?)"
    r"(?P<send>\s*,?\s*(?:and|then|and then)\s+send\s+(?:it|that|the\s+reply)?)?[.!]*$", re.I)


def reply_steps(text: str, mail_in_use: bool) -> list[Action] | None:
    """Reply to the email that is open in Mail, with the user's words; Send (confirmed) only when they said send."""
    if not mail_in_use:
        return None
    m = _REPLY.match((text or "").strip()) or _REPLY_BARE.match((text or "").strip())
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
