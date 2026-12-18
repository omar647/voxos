"""Who a message is for: contacts, pronouns (D7), a recipient taken back or said again, a name that is not a contact
(D28), the same words to someone else (D26), group chats; then the text itself (Agent._text_someone)."""

from __future__ import annotations

import re
from voxos.agent.messaging import recipients, role_group
from voxos.agent.reply import make_reply
from voxos.agent.turn.common import _declines, is_cancel_phrase
from voxos.agent.turn.options import pick_option
from voxos.agent.turn.patterns import _MESSAGE_VERB, _NOT_NAMES, _ROLE_WORDS
from voxos.core.types import Action, Plan, TurnResult
from voxos.voice.wake import strip_wake


def _first_name(person: str) -> str:
    name = re.sub(r"\s*\(.*\)$", "", str(person or "")).strip()
    return name.split()[0].capitalize() if name.split() else name


# "email zoe about the trip", "send an email to zoe saying ...": the person the email is for, by name
_EMAIL_TO = re.compile(r"^(?:e-?mail|mail|(?:send|write|draft)\s+(?:an\s+)?e-?mail\s+to)\s+(?P<who>[a-z][\w'-]*)(?:\s+"
                       r"(?:about|saying|that|to\s+say|telling|asking|re|regarding|with\s+the\s+subject|the|my|our|this|"
                       r"these|those)\b|\s*[:,])", re.I)


_TEXT_TO = re.compile(r"^(?:text|txt|imessage|message|send\s+a\s+(?:text|message)\s+to)\s+(?P<who>[a-z][\w'-]*)\s+"
                      r"(?=\S)(?!(?:back|that\s+i|again|too|as\s+well)\b)", re.I)


_NOT_TEXTED = {"its", "his", "hers", "their", "your", "what", "which", "whatever", "something", "anything", "these",
               "those", "there", "here", "how", "when", "where", "why", "who", "if", "about", "and", "now", "again",
               "saying", "say", "message", "text", "reply", "replying", "people", "somebody", "anyone", "everybody",
               # "message every contact i have hi": everyone, not a person called Every
               "every", "each", "all", "everyone"}


_PRONOUN_TO = re.compile(r"^(?P<lead>(?:(?:please|hey|ok|okay|and|also|now|so|then)[\s,]+)*(?P<verb>text|txt|message|imessage|tell|ask|remind|"
                         r"let)\s+)(?:him|her|them)\b(?P<rest>.*)$", re.I | re.S)


_WHO = r"(?P<who>[\w.+-]+@[\w-]+(?:\.[\w-]+)+|[a-z][\w'-]*(?:\s+[a-z][\w'-]*)?)"


_SAME_THING = r"(?:the\s+same(?:\s+(?:thing|message|words))?|that|it)"


_TOO = r"(?:\s+(?:too|as\s+well|also))?"


_LEAD_SAME = r"^(?:(?:and|also|now|then|please)\s+)*"


_ADDR = r"(?:\s*,?\s*(?:at|to)\s+(?P<addr>[\w.+-]+@[\w-]+(?:\.[\w-]+)+))?"


_TEXT_SAME = tuple(re.compile(_LEAD_SAME + p + _TOO + r"[\s.!]*$", re.I) for p in (
    r"(?:text|message|imessage)\s+" + _WHO + r"\s+" + _SAME_THING,
    r"(?:text|message)\s+" + _SAME_THING + r"\s+to\s+" + _WHO,
    r"send\s+" + _WHO + r"\s+" + _SAME_THING + r"\s+(?:as|in|by)\s+(?:a\s+)?text",
    r"send\s+" + _SAME_THING + r"\s+to\s+" + _WHO + r"\s+(?:as|in|by)\s+(?:a\s+)?text"))


_EMAIL_SAME = tuple(re.compile(_LEAD_SAME + p + _TOO + _ADDR + _TOO + r"[\s.!]*$", re.I) for p in (
    r"e-?mail\s+" + _WHO + r"\s+" + _SAME_THING,
    r"e-?mail\s+" + _SAME_THING + r"\s+to\s+" + _WHO,
    r"send\s+" + _SAME_THING + r"\s+to\s+" + _WHO + r"\s+(?:as|in|by)\s+(?:an\s+)?e-?mail"))


_PRONOUNS = frozenset("him her them".split())


_THE_LINK = re.compile(r"^(?:with\s+|of\s+)?(?:(?:the|a|this|that)\s+(?:link|url|address|web\s+address)"
                       r"(?:\s+(?:to|of|for)\s+(?:this|that|the)\s+(?:page|site|tab|website|web\s+page|article|video))?|"
                       r"(?:this|that)\s+(?:page|site|website|tab|article|video))$", re.I)


_WHO_FIX = re.compile(r"^[\s,]*(?:i\s+mean|i\s+meant|no\s+wait|wait\s+no|no|sorry|actually|or\s+rather)[\s,]+"
                      r"(?:(?:to|text|tell)\s+)?(?P<rest>\S.*)$", re.I)


class PeopleMixin:
    """Mixed into Agent (agent/loop.py); see the module docstring."""

    def _recipient_fixed(self, found: tuple) -> tuple:
        """'text Sara, I mean John, that I'll be late': the correction names who it goes to; it isn't the message.
        Only when the words after 'I mean' / 'no' start with a contact's name."""
        pre, (to, body) = found
        m = _WHO_FIX.match(body or "")
        if not m:
            return found
        from voxos.executors.mac import closest_names
        contacts = self._contacts()
        words = m.group("rest").split()
        for n in (3, 2, 1):
            if len(words) <= n:
                continue
            who = " ".join(words[:n]).strip(",.")
            if contacts and closest_names(who, contacts):
                rest = re.sub(r"^[\s,]*(?:that\s+|saying\s+)?", "", " ".join(words[n:]), flags=re.I).strip()
                if rest:
                    return pre, (who, rest)
        return found

    def _unknown_addressee(self, text: str) -> tuple[str, tuple[int, int]] | None:
        """'email zoe about the trip' with contacts known and none called Zoe: (the name as said, where it is). None
        when the name is a contact (or close to one), an address, a pronoun, or no contacts are known at all."""
        m = _EMAIL_TO.match((text or "").strip())
        if not m:
            return None
        who = m.group("who").strip()
        if who.lower() in _NOT_NAMES or "@" in who:
            return None
        contacts = self._contacts()
        if not contacts:
            return None
        from voxos.executors.mac import closest_names
        low = who.lower()
        if any(low == c.lower() or low == c.lower().split()[0] or low in c.lower().split() for c in contacts) or \
                closest_names(who, contacts):
            return None
        start = (text or "").find(m.group("who"))
        return who[:1].upper() + who[1:], (start, start + len(m.group("who")))

    def _unknown_texted(self, text: str) -> tuple[str, tuple[int, int]] | None:
        """'text maria I'm on my way' with contacts known and none called Maria (nor a chat): (the name, where it
        is). None when the name is a contact or close to one, a number, a pronoun or a role, or no contacts are
        known."""
        m = _TEXT_TO.match((text or "").strip())
        if not m:
            return None
        who = m.group("who").strip()
        if len(who) < 2 or who.lower() in _NOT_NAMES or who.lower() in _ROLE_WORDS or who.lower() in _NOT_TEXTED:
            return None
        if re.search(r"\bto\s+[a-z][\w'-]*(?:\s+[a-z][\w'-]*)?\s*[.!?]*$", text.strip(), re.I):
            return None             # "text its name to marcus", "text what it says to sam": the person comes last
        contacts = self._contacts()
        if not contacts:
            return None
        b = getattr(self.registry, "backend", None)
        chats = [str(c).lower() for c in (getattr(b, "chats", None) or {})]
        from voxos.executors.mac import closest_names
        low = who.lower()
        if low in chats or any(low == c.lower() or low == c.lower().split()[0] or low in c.lower().split()
                               for c in contacts) or closest_names(who, contacts):
            return None
        start = (text or "").find(m.group("who"))
        return who[:1].upper() + who[1:], (start, start + len(m.group("who")))

    def _contact_pronouns(self) -> dict[str, str]:
        """Contacts' recorded pronouns (name -> "she/her"), when the backend has them."""
        fn = getattr(getattr(self.registry, "backend", None), "contact_pronouns", None)
        try:
            return dict(fn()) if callable(fn) else {}
        except Exception:
            return {}

    def _contacts(self) -> list[str]:
        fn = getattr(getattr(self.registry, "backend", None), "contact_names", None)
        try:
            return list(fn()) if callable(fn) else []
        except Exception:
            return []

    def _emailable(self, who: str, said: str) -> bool:
        """'nina' / 'my boss' in "email it to nina": a contact (or a role word) the email can go to. "send it to the
        printer" / "send that to my desktop" are not; with "send" the name must be a contact, with "email" a role
        word counts too (an address nobody has is asked for later, decision D28)."""
        if not re.search(r"\b(?:e-?mail|mail)\b", said, re.I):
            return False        # "send it to sam": a text or an email? Not this flow (an address said is)
        low = re.sub(r"^my\s+", "", who.strip().lower())
        if not low or low in _NOT_NAMES:
            return False
        if low in _ROLE_WORDS:
            return True
        names = [c.lower() for c in self._contacts()]
        if any(low == c or low == c.split()[0] or low in c.split() for c in names):
            return True
        return low.split()[0] not in _NOT_NAMES and \
            not re.search(r"\b(?:desktop|folder|printer|trash|downloads|documents|phone|iphone|ipad|kindle|"
                          r"clipboard|notes?|terminal|chat|group|channel)\b", low)

    def _same_other_way(self, tr, text: str, t0: float, timings, token) -> TurnResult | None:
        """The last email again as a text ("and text him the same thing": to the person it went to), or the last text
        again as an email ("email it to her too, at nina@example.com"). An address nobody gave is asked for; a person
        who can't be told is asked about. None when it isn't that."""
        ctx = self.context
        sent = getattr(ctx, "last_sent", None)
        if sent == "email" and ctx.last_email:
            m = next((m for p in _TEXT_SAME for m in [p.match(text.strip())] if m), None)
            if not m:
                return None
            addr, _subject, body = ctx.last_email
            who = (m.group("who") or "").strip()
            if who.lower() in _PRONOUNS or who.lower() == addr.lower():
                who = self._contact_for_address(addr) or ""
                if not who:
                    if self.ask is None:
                        return None
                    answer = self._asked("Who should I text?", f"no contact has {addr}")
                    if not answer or _declines(answer) or is_cancel_phrase(answer):
                        return self._finish(tr, None, [], [], "Okay, I didn't text anyone.", False, t0, timings)
                    who = strip_wake(str(answer)).strip(" .!?")
            return self._text_someone(tr, text, (who, body), t0, timings) if body else None
        if sent == "text" and ctx.last_message:
            m = next((m for p in _EMAIL_SAME for m in [p.match(text.strip())] if m), None)
            if not m:
                return None
            person, body = ctx.last_message
            who = re.sub(r"\s+(?:too|as\s+well|also|instead)$", "", (m.group("who") or "").strip(), flags=re.I)
            addr = m.group("addr") or (who if "@" in who else "")
            if not addr:
                name = person if who.lower() in _PRONOUNS else who
                addr = self._address_of(name)
                if not addr:
                    if self.ask is None:
                        return None
                    answer = self._asked(f"What's {name.split(' (')[0]}'s email address?", "no email address for them")
                    said = strip_wake(str(answer or "")).strip(" .!?")
                    if "@" not in said:     # "nina at example dot com"
                        said = re.sub(r"\s+dot\s+", ".", re.sub(r"\s+at\s+", "@", said, flags=re.I), flags=re.I)
                    found = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", said.replace(" ", ""))
                    if not found:
                        return self._finish(tr, None, [], [], "Okay, I didn't email anyone.", False, t0, timings)
                    addr = found.group(0)
            if not body:
                return None
            return self._run(tr, f"send an email to {addr} with the body {body}", t0, token)
        return None

    def _contact_for_address(self, addr: str) -> str | None:
        """The contact an email address belongs to: the one with that address, else the one named by its words
        (leo.brooks@... -> Leo Brooks)."""
        fn = getattr(getattr(self.registry, "backend", None), "contacts", None)
        book = fn if isinstance(fn, dict) else {}
        for name, value in book.items():
            if str(value).strip().lower() == addr.strip().lower():
                return name
        local = [w for w in re.split(r"[._+-]+", addr.split("@")[0].lower()) if w]
        hits = [c for c in self._contacts() if local and [w.lower() for w in c.split()][:len(local)] == local]
        return hits[0] if len(hits) == 1 else None

    def _address_of(self, name: str) -> str | None:
        """A contact's email address, when the address book has one for them."""
        fn = getattr(getattr(self.registry, "backend", None), "contacts", None)
        book = fn if isinstance(fn, dict) else {}
        key = re.sub(r"\s*\(.*\)$", "", name or "").strip().lower()
        for n, value in book.items():
            if key and (n.lower() == key or n.lower().split()[0] == key) and "@" in str(value):
                return str(value)
        return None

    def _pronoun_recipient(self, text: str) -> str | bool | None:
        """'text him that I'm running late': who 'him' is. The person texted last, or else ask (one question).
        Returns the request with the name in place of the pronoun, False if the question went unanswered, or None
        when it isn't a message to a pronoun."""
        m = _PRONOUN_TO.match(text.strip())
        if not m or not m.group("rest").strip() or \
                (m.group("verb").lower() == "let" and not re.match(r"\s*know\b", m.group("rest"), re.I)):
            return None
        person = next((e.value for e in reversed(getattr(self.context, "entities", []) or []) if e.kind == "person"),
                      None)
        several = self._pronoun_people(m.group(0))
        if len(several) == 1:
            person = several[0]
        if person is None or len(several) > 1:
            if self.ask is None:
                return None
            verb = m.group("verb").lower()
            q = {"tell": "Who should I tell?", "ask": "Who should I ask?", "remind": "Who should I remind?",
                 "let": "Who should I tell?"}.get(verb, "Who should I text?")
            if len(several) > 1:
                # "text her" with Sara and Maria both just texted (decision D50): which one, by name
                names = [self._first_name(p) for p in several]
                plural = re.search(r"\bthem\b", m.group(0), re.I) is not None
                q = q.rstrip("?") + ": " + ", ".join(names[:-1] if not plural else names) + \
                    (" or both?" if plural and len(names) == 2 else " or all of them?" if plural else
                     " or " + names[-1] + "?")
            try:
                answer = self.ask(q)
            except Exception:
                answer = None
            if not answer or _declines(answer):
                return False
            person = re.sub(r"^(?:to\s+)?(?:it's\s+|its\s+)?", "", strip_wake(answer).strip().rstrip(".!"), flags=re.I)
            if len(several) > 1:
                if re.search(r"\b(?:both|all|everyone|each|the\s+two)\b", person, re.I) and \
                        re.search(r"\bthem\b", m.group(0), re.I):
                    person = " and ".join(self._first_name(p) for p in several)    # "both": one text each
                else:
                    k = pick_option(person, [self._first_name(p) for p in several], paths=False)
                    if k is not None:
                        person = several[k]
            if not person:
                return False
        if "@" in str(person):
            person = self._contact_for_address(str(person)) or person     # emailed by address: the contact's name
        lead = re.sub(r"^(?:(?:and|also|now|so|then)[\s,]+)+", "", m.group("lead"), flags=re.I)
        return f"{lead}{person}{m.group('rest')}"

    _first_name = staticmethod(_first_name)

    def _pronoun_people(self, said: str) -> list[str]:
        """The people a him / her / them could be (decision D50): those texted, emailed or read from in the last two
        turns, newest first, one per first name; a recorded gender (contacts' pronouns, role words like mom) that
        doesn't fit the pronoun rules a person out. Gender is never guessed from a name."""
        from voxos.agent.messaging import _role_gender
        pron = (re.search(r"\b(him|her|them)\b", said, re.I) or [None, ""])[1].lower()
        turn = int(getattr(self.context, "turn", 0) or 0)
        out: list[str] = []
        seen: set[str] = set()
        for e in reversed(getattr(self.context, "entities", []) or []):
            if e.kind != "person" or e.turn < turn - 1 or not str(e.value or "").strip():
                continue
            key = self._first_name(str(e.value)).lower()
            if key in seen:
                continue
            seen.add(key)
            name = re.sub(r"\s*\(.*\)$", "", str(e.value)).strip()
            g = _role_gender(name) or _role_gender(key)
            if (pron == "him" and g == "f") or (pron == "her" and g == "m"):
                continue
            out.append(str(e.value))
        return out[:4]

    def _chats(self, text: str) -> list[str]:
        """Named conversations in Messages (group chats), so 'text the family ...' finds a chat called Family. Only
        looked up for something said like a message (on the Mac it is a Messages query)."""
        if not _MESSAGE_VERB.search(text or ""):
            return []
        b = getattr(self.registry, "backend", None)
        fn = getattr(b, "message_chats", None)
        try:
            return list(fn()) if callable(fn) else list(getattr(b, "chats", None) or [])
        except Exception:
            return []

    # -- texting ----------------------------------------------------------------------------------------------------
    def _text_someone(self, tr, text, msg, t0, timings) -> TurnResult:
        to, body = msg
        if body and re.fullmatch(r"(?i)(?:(?:that|it|the\s+same(?:\s+thing)?|the\s+(?:same\s+)?(?:text|message))\s+)?"
                                 r"again(?:\s+please)?", body.strip().rstrip(".!?")):
            # "text him again" right after a text: the same words again (they were sent as "again"); with no text
            # before, what to say is asked
            last_msg = getattr(self.context, "last_message", None)
            body = last_msg[1] if last_msg and last_msg[1] else ""
        if not body:
            answer = self.ask(f"What should I say to {to}?") if self.ask is not None else None
            if not answer or _declines(answer) or is_cancel_phrase(answer):
                # "actually forget it": nothing sent (it was sent as the message)
                return self._finish(tr, None, [], [], "Okay.", False, t0, timings)
            from voxos.agent.messaging import answer_body, question_mark, spoken_punctuation
            body = answer_body(strip_wake(answer).strip() or answer.strip(), to)
            body = question_mark(spoken_punctuation(body))      # "are you coming" -> "are you coming?" (D3)
        to, body = self._rejoin_recipient(to, body)
        page = self.context.last_url
        if page and _THE_LINK.match(body.strip().rstrip(".!")):
            body = str(page)    # "send alex a text with the link to this page": the page's address is the message
        from voxos.agent.messaging import ANY_GROUP
        chats_said = self._chats(text) if to != ANY_GROUP else []
        if chats_said and to not in chats_said and \
                not any(re.search(rf"\b{re.escape(to)}\b", c, re.I) for c in self._contacts()):
            # "text the climbing group ..." with a chat called Climbing Crew: that chat; with two that fit ("the family
            # chat": Family Cousins, Family Trip 2025) which one is asked (worker 53: it texted a contact "climbing")
            near = [c for c in chats_said if re.search(rf"\b{re.escape(to)}\b", c, re.I)]
            if len(near) == 1:
                to = near[0]
            elif len(near) > 1:
                listed = ", ".join(near[:5][:-1]) + " or " + near[:5][-1]
                answer = self._asked(f"Which group: {listed}?", "several group chats fit") if self.ask else None
                k = pick_option(str(answer or ""), near[:5], paths=False) \
                    if answer and not _declines(answer) and not is_cancel_phrase(answer) else None
                if k is None:
                    return self._finish(tr, None, [], [], f"Okay, I didn't text the {to} chat.", False, t0, timings)
                to = near[k]
        if to == ANY_GROUP:
            # "text the group ..." with several group chats: which one, by their names
            chats = self._chats(text)
            listed = ", ".join(chats[:5][:-1]) + " or " + chats[:5][-1]
            answer = self._asked(f"Which group: {listed}?", "several group chats fit") if self.ask else None
            k = pick_option(str(answer or ""), chats[:5], paths=False) \
                if answer and not _declines(answer) and not is_cancel_phrase(answer) else None
            if k is None:
                return self._finish(tr, None, [], [], "Okay, I didn't text the group.", False, t0,
                                    timings)
            to = chats[k]
        contacts = self._contacts()
        names = [to] if to in contacts else role_group(to, contacts) or recipients(to) or [to]
        if self.ask is not None:
            for i, n in enumerate(names):
                hits = [c for c in contacts if n.lower() in c.lower()]
                if len(hits) < 2 or any(c.lower() == n.lower() for c in hits):
                    continue
                # "text Sara hi" with Sara Lee and Sara Kim: one question naming them, then the one picked
                listed = ", ".join(hits[:5][:-1]) + " or " + hits[:5][-1]
                answer = self.ask(f"Which {n}: {listed}?")
                k = pick_option(str(answer or ""), hits[:5]) if answer and not _declines(answer) else None
                if k is None:
                    if not answer:
                        said, pick = text, hits[:5]
                        self._ask_later(pick, lambda j, n=n: re.sub(rf"\b{re.escape(n)}\b", lambda _: pick[j], said,
                                                                     count=1, flags=re.I))
                    return self._finish(tr, None, [], [], f"Okay, I didn't text {n}.", False, t0, timings)
                names[i] = hits[k]
        # several people ("text mom and dad ..."): one message each, each confirmed on its own
        actions = [Action("send_message", {"to": n, "text": body}, why=f'"{body}" to {n}') for n in names]
        plan = Plan(actions, "rules", text, notes="messaging")
        self._emit("plan", plan)
        t = self.clock()
        steps, replies = [], []
        for action in actions:
            step = self._execute(action)
            self._emit("step", step)
            steps.append(step)
            if step.ok:
                out = str(step.output or "")
                if out.startswith("[dry run]"):
                    replies.append(f'Would send "{body}" to {action.args["to"]} (dry run).')
                else:
                    replies.append(f"Sent to {out.rsplit(' to ', 1)[-1]}." if out else "Sent.")
            else:
                replies.append(make_reply([step]))
        timings["exec_ms"] += self._ms(t)
        ok = all(s.ok for s in steps)
        return self._finish(tr, None, [plan], steps, " ".join(replies), ok, t0, timings)

    def _rejoin_recipient(self, to: str, body: str) -> tuple[str, str]:
        """'Text Arcel and I'll be there': the recognizer split a name in two ('Arsalan' -> 'Arcel and'). When the
        recipient alone matches no contact but it and the message's first word together sound like exactly one,
        that word belongs to the name."""
        from voxos.executors.mac import closest_names
        contacts = self._contacts()
        words = body.split()
        if not contacts or len(words) < 2 or " " in to.strip() or closest_names(to, contacts):
            return to, body
        import difflib
        from voxos.executors.mac import sound_key
        joined = (to + words[0].strip(",.")).lower()
        jk = sound_key(joined)
        hits = [c for c in contacts if c.split() and len(sound_key(c.split()[0])) >= 3 and
                jk.startswith(sound_key(c.split()[0])) and len(jk) - len(sound_key(c.split()[0])) <= 1 and
                difflib.SequenceMatcher(None, joined, c.split()[0].lower()).ratio() >= 0.6]
        if len(hits) == 1:
            return hits[0], " ".join(words[1:])
        return to, body
