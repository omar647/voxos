"""Email requests the agent writes out itself: Mail's steps as said, an address asked for when none is known (D28),
the body asked for (D6), drafts in Mail, a note emailed."""

from __future__ import annotations

import re
from voxos.agent.turn.common import _declines, is_cancel_phrase
from voxos.agent.turn.flowtext import _EMAIL_IT
from voxos.agent.turn.options import pick_option
from voxos.core.types import Action, Plan, StepResult, TurnResult
from voxos.nlu.normalize import looks_like_request
from voxos.voice.wake import strip_wake


_TWO_EMAILS = re.compile(r"^(?P<a>.*?\be-?mail\b.*?\b(?:saying|that\s+says|telling\s+(?:him|her|them))\b.+?)\s*,?\s+(?:and\s+)?(?:then\s+)?"
                         r"(?:send|e-?mail|shoot|fire\s+off|drop)\s+(?P<who>[\w.' -]+?)\s+(?:one|another(?:\s+one)?|an?\s+(?:quick\s+)?"
                         r"e-?mail|the\s+same)\s+(?P<how>saying|that\s+says)\s+(?P<x>\S.*)$", re.I)


_EMAIL_BARE = re.compile(r"^(?:(?:please|can\s+you|could\s+you)\s+)?(?:e-?mail\s+[\w.@' -]+|(?:send|shoot|fire\s+off|drop)\s+"
                         r"(?:(?:an?\s+)?(?:quick\s+)?e-?mail\s+to\s+[\w.@' -]+|[\w.@' -]+?\s+an?\s+(?:quick\s+)?e-?mail))"
                         r"(?:\s+(?:please|for\s+me|now))?[\s.!?]*$", re.I)


_REFERABLE_KINDS = ("app", "url", "file", "folder", "terminal", "note")


class MailMixin:
    """Mixed into Agent (agent/loop.py); see the module docstring."""

    def _reply_email_for(self, text: str, to: str, body: str) -> list[Action] | None:
        """'reply to tobias saying the invoice is fine', 'write back to ken that sunday works then hit send' when every
        handle the person has is an email address and one inbox email came from it: a reply to that email (Reply,
        the words, Send only when "send" was said, D5), not an iMessage to the address. A contact with a phone
        number is still texted (D106). None when it isn't that."""
        if not body or not re.match(r"^\W*(?:(?:please|can\s+you|could\s+you|ok(?:ay)?|so|hey|just)[\s,]+)*"
                                    r"(?:reply|respond|answer|write\s+back)\b", text or "", re.I):
            return None
        b = getattr(self.registry, "backend", None)
        try:
            handles = [str(h).strip().lower() for h in (b.contact_handles(str(to)) or [])]
            box = [m for m in (b.mail_messages() or []) if isinstance(m, dict)]
        except Exception:
            return None
        if not handles or any("@" not in h for h in handles):
            return None
        if sum(1 for m in box if any(h in str(m.get("from") or "").lower() for h in handles)) != 1:
            return None
        from voxos.agent.mail import _HOLD, reply_email_steps
        from voxos.agent.messaging import without_send_it
        from voxos.executors.named import emails_that_fit
        said = text.strip().rstrip(" .!")
        send = " and send it" if without_send_it(said) != said and not _HOLD.search(said) else ""
        return reply_email_steps(f"reply to {to} saying {body}{send}", lambda q: len(emails_that_fit(q, box)))

    def _email_address_known(self, steps: list[Action]) -> list[Action]:
        """'email dad saying happy birthday' with only a phone number for Dad: Mail can't send it to him, so his
        email address is asked for (and used), never a mail sent to a name with no address."""
        to = next((a for a in steps if a.tool == "set_field" and str(a.args.get("path")) == "To"), None)
        b = getattr(self.registry, "backend", None)
        if to is None or "@" in str(to.args.get("value") or "") or not hasattr(b, "contact_handles"):
            return steps
        names = [n.strip() for n in str(to.args.get("value") or "").split(", ")]   # "Lena Fischer, Yuki Tanaka"
        name = None
        for n in names:
            try:
                handles = list(b.contact_handles(n) or [])
            except Exception:
                return steps
            if handles and not any("@" in h for h in handles):
                name = n        # the first one said with only a phone number
                break
        if name is None:
            return steps
        if self.ask is None:
            return [Action("done", {"summary": f"I don't have an email address for {name}."}, why="no email address")]
        from voxos.agent.messaging import spoken_punctuation
        answer = self._asked(f"I don't have an email address for {name}. What is it?", "the contact has no email")
        said = spoken_punctuation(str(answer or "")) or str(answer or "")
        got = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", said.replace(" ", "")) if answer else None
        if not got or _declines(str(answer)) or is_cancel_phrase(str(answer)):
            return [Action("done", {"summary": f"Okay, I didn't email {name}."}, why="no email address given")]
        value = ", ".join(got.group(0).lower() if n == name else n for n in names)
        return [Action(a.tool, {**a.args, "value": value}, why=a.why, id=a.id) if a is to else a
                for a in steps]

    def _compose_steps(self, text: str) -> list[Action] | None:
        """agent/compose.py's email, field by field, with its To checked as the mail path checks it (worker 71, D88):
        "send an email to lena and yuki saying hi" put "lena and yuki" in To as one name. Several names are the mail
        path's (one email, every name a recipient, worker 66); a name with only a phone number gets its address
        asked (D28), as on the mail path."""
        from voxos.agent.compose import compose_steps
        steps = compose_steps(text)
        to = next((a for a in steps or [] if a.tool == "set_field" and str(a.args.get("path")) == "To"), None)
        if to is None or "@" in str(to.args.get("value") or ""):
            return steps
        if re.search(r",|\s(?:and|&)\s", str(to.args.get("value") or ""), re.I):
            return self._mail_steps(text)     # never one name "lena and yuki": the mail path, or nothing here
        return self._email_address_known(steps)

    def _mail_steps(self, text: str) -> list[Action] | None:
        """New emails, replies to an inbox email, and sending a draft, said the way people say them (agent/mail.py)."""
        if not re.search(r"\b(?:e-?mail|mail|draft|reply|respond|answer|write\s+back|forward)\b", text or "", re.I):
            return None
        from voxos.agent.mail import _LEAD as _MAIL_LEAD, forward_email_steps, is_draft_request, new_email_steps, \
            reply_email_steps, send_draft_steps
        from voxos.executors.named import emails_that_fit
        contacts = self._contacts()
        picked: dict[str, str | None] = {}

        def address_of(name: str) -> str | None:
            n = name.strip().lower()
            hits = [c for c in contacts if c.lower() == n] or \
                [c for c in contacts if any(w == n for w in c.lower().split())] or \
                [c for c in contacts if c.lower().startswith(n + " ")]
            if len(hits) > 1 and self.ask is not None and not any(c.lower() == n for c in hits):
                # "email jo ..." with Jo Park and Jo Diaz: one question naming them, then the one picked
                if n not in picked:
                    listed = ", ".join(hits[:5][:-1]) + " or " + hits[:5][-1]
                    answer = self._asked(f"Which {name.strip()}: {listed}?", "several contacts fit the name")
                    k = pick_option(str(answer or ""), hits[:5], paths=False) \
                        if answer and not _declines(answer) and not is_cancel_phrase(answer) else None
                    picked[n] = hits[k] if k is not None else None
                return picked[n]
            return hits[0] if len(hits) == 1 else None
        b = getattr(self.registry, "backend", None)

        def fits(q: str) -> int:
            try:
                return len(emails_that_fit(q, [m for m in (b.mail_messages() or []) if isinstance(m, dict)]))
            except Exception:
                return 0
        steps = None
        two = _TWO_EMAILS.match(text.strip())
        if two:
            # "send ingrid an email saying the draft is ready and send coach miller one saying practice is canceled":
            # two emails, each with its own words (the first one's body had taken the second request)
            first = new_email_steps(two.group("a"), address_of)
            second = new_email_steps(f"send {two.group('who')} an email {two.group('how')} {two.group('x')}", address_of) \
                if first else None
            if first and second:
                steps = first + second
        if steps is None:
            steps = new_email_steps(text, address_of)
        if steps:
            steps = self._email_address_known(steps)
        unpicked = [n for n, v in picked.items() if v is None]
        if unpicked and not steps:
            return [Action("done", {"summary": f"Okay, I didn't email {unpicked[0].title()}."}, why="no one picked")]
        if steps and self.ask is not None:
            steps = self._ask_email_body(steps)
        if steps and self.ask is not None and _EMAIL_BARE.match(text.strip()) and \
                not any(a.tool == "set_field" and str(a.args.get("path")) in ("Subject", "Message Body") for a in steps) \
                and not any(a.tool == "click" and str(a.args.get("path")) == "Send" for a in steps) \
                and not any(a.tool == "done" for a in steps):     # "Okay, I didn't email Theo": nothing to ask after
            # "email chloe", "send an email to chloe": an email to send with nothing in it yet. What to say is asked
            # (the answer is the body, then it is sent, confirmed); no answer leaves the new message open as before
            to = next((str(a.args.get("value")) for a in steps if a.tool == "set_field" and a.args.get("path") == "To"),
                      "them")
            answer = self._asked(f"What should I say to {to}?", "the email has nothing in it to send yet")
            if answer and not _declines(answer) and not is_cancel_phrase(answer):
                from voxos.agent.mail import _body_of
                from voxos.agent.messaging import answer_body
                body = _body_of(answer_body(strip_wake(answer).strip() or answer, to), to)
                steps = steps + [Action("set_field", {"app": "Mail", "path": "Message Body", "value": body}, why=text),
                                 Action("click", {"app": "Mail", "path": "Send"}, why=text)]
        steps = steps or reply_email_steps(text, fits)
        if steps is None and re.match(r"^\W*(?:forward|fwd|pass\s+(?:along|on))\b", _MAIL_LEAD.sub("", text.strip()), re.I):
            def newest() -> str | None:
                try:
                    box = [m for m in (b.mail_messages() or []) if isinstance(m, dict)]
                except Exception:
                    return None
                return str(box[0].get("id")) if box else None
            steps = forward_email_steps(text, fits, address_of, newest)     # "forward the email from coach to sam"
            if steps:
                steps = self._email_address_known(steps)
        if steps is None and is_draft_request(text):
            def ask_to(d: dict) -> str | None:
                if self.ask is None:
                    return None
                subj = (d.get("subject") or "").strip()
                answer = self._asked(f'Who should I send the "{subj}" draft to?' if subj else
                                     "Who should I send the draft to?", "the draft has no recipient")
                if not answer or _declines(answer) or is_cancel_phrase(answer):
                    return None
                return strip_wake(str(answer)).strip() or None
            def ask_which(pool: list[dict]) -> int | None:
                if self.ask is None:
                    return None
                names = [" to ".join(x for x in (f'"{(d.get("subject") or "").strip() or "no subject"}"',
                                                 (d.get("to") or "").strip()) if x) for d in pool]
                listed = ", ".join(names[:-1]) + " or " + names[-1]
                answer = self._asked(f"Which draft: {listed}?", "several drafts fit and the user didn't say which")
                if not answer or _declines(answer) or is_cancel_phrase(answer):
                    return None
                return pick_option(str(answer), [n.replace('"', "") for n in names], paths=False)
            steps = send_draft_steps(text, self._mail_drafts(), address_of, ask_to, ask_which)
            if steps == []:
                steps = [Action("done", {"summary": "Okay, I didn't send the draft."}, why="no recipient given")]
        return steps

    def _ask_email_body(self, steps: list[Action]) -> list[Action]:
        """'email zoe about the trip': an email to send with no words for it. What to say is asked, like "tell zoe
        about the trip"; the answer is the body (what it is about stays the subject), then it is sent, confirmed as
        any send. No answer: nothing is written (decision D6)."""
        fields = {str(a.args.get("path", "")).lower(): a for a in steps if a.tool == "set_field"}
        send = next((i for i, a in enumerate(steps) if a.tool == "click" and str(a.args.get("path", "")) == "Send"), None)
        if send is None or "message body" in fields or "to" not in fields:
            return steps
        to = str(fields["to"].args.get("value") or "them")
        answer = self._asked(f"What should I say to {to}?", "the email has nothing in it to send yet")
        if not answer or _declines(answer) or is_cancel_phrase(answer):
            return [Action("done", {"summary": f"Okay, I didn't email {to}."}, why="nothing to say was given")]
        from voxos.agent.mail import _body_of
        from voxos.agent.messaging import answer_body
        body = _body_of(answer_body(strip_wake(answer).strip() or answer, to), to)
        why = steps[send].why
        return steps[:send] + [Action("set_field", {"app": "Mail", "path": "Message Body", "value": body}, why=why)] + \
            steps[send:]

    def _draft_in_closed_mail(self, text: str) -> bool:
        from voxos.agent.mail import is_draft_request
        if not is_draft_request(text):
            return False
        try:
            return "Mail" not in (self.registry.backend.running_apps() or [])
        except Exception:
            return False

    def _mail_drafts(self) -> list[dict]:
        """The compose windows open in Mail: [{"to", "subject", "send"}] (send: the path of its Send button)."""
        b = getattr(self.registry, "backend", None)
        try:
            root = b.ui_tree("Mail", 30)
        except Exception:
            return []
        out = []
        for w in getattr(root, "children", []) or []:
            if w.role != "window":
                continue
            nodes = list(w.walk())
            send = next((n for n in nodes if n.role == "button" and (n.label or "").lower() == "send"), None)
            if send is None:
                continue
            to = next((n for n in nodes if n.role == "text_field" and (n.label or "").lower() == "to"), None)
            subj = next((n for n in nodes if n.role == "text_field" and (n.label or "").lower() == "subject"), None)
            out.append({"to": str(getattr(to, "value", "") or ""), "subject": str(getattr(subj, "value", "") or ""),
                        "send": send.path, "to_path": getattr(to, "path", None)})
        return out

    def _email_note(self, tr, text: str, t0: float, token) -> TurnResult | None:
        """'make a note called q3 with the body ..., then email it to alice@example.com': the note, then an email of
        it (its title as the subject, its words as the body) sent through Mail, field by field; the send is
        confirmed like any send. 'it' must be a note VoxOS wrote, this request or before; otherwise None."""
        m = _EMAIL_IT.search(text)
        if not m:
            return None
        if "@" not in m.group("to") and not self._emailable(m.group("to"), m.group(0)):
            return None
        more = re.sub(r"^(?:and then|then|and)\s+", "", (m.group("more") or "").strip(" ,.!"), flags=re.I)
        if more:
            # "..., email it to alice@example.com, then mute the sound": the email, then the rest as said
            if not looks_like_request(more):
                return None
            head = self._email_note(tr, text[:m.end("to")], t0, token)
            if head is None:
                return None
            rest = self._run(tr, more, t0, token)
            reply = " ".join(r for r in (head.spoken_reply, rest.spoken_reply) if r)
            return self._finish(tr, rest.router, head.plans + rest.plans, head.steps + rest.steps, reply,
                                head.success and rest.success, t0, {"router_ms": 0.0, "plan_ms": 0.0, "exec_ms": 0.0})
        pre = re.sub(r"\s*(?:,|\band\b|\bthen\b)\s*$", "", text[:m.start()].strip(), flags=re.I).strip(" ,")
        if pre and not re.search(r"\bnote\b", pre, re.I):
            return None
        if not pre:
            top = next((e for e in reversed(self.context.entities) if e.kind in _REFERABLE_KINDS), None)
            if top is None or top.kind != "note" or top.value not in self.context.note_text:
                return None
        first = self._run(tr, pre, t0, token) if pre else None
        if first is not None:
            made = [s.action.args for s in first.steps if s.ok and s.action.tool in ("create_note", "add_to_note")]
            if not made:
                return first
            title = str(made[-1].get("title") or "")
            body = str(made[-1].get("body") or made[-1].get("text") or "")
        else:
            title = top.value
            body = self.context.note_text.get(title, "")
        to = m.group("to")
        if "@" not in to:
            # "email it to dad" with only a phone number for Dad: his address asked for (decision D28)
            got = self._email_address_known([Action("set_field", {"app": "Mail", "path": "To", "value": to})])
            if got and got[0].tool == "done":
                said = Plan(got, "rules", text, notes="no email address")
                st = StepResult(got[0], True, output=got[0].args.get("summary"))
                head_steps = (first.steps if first is not None else [])
                return self._finish(tr, first.router if first else None, (first.plans if first else []) + [said],
                                    head_steps, " ".join(r for r in ((first.spoken_reply if first else ""),
                                                                     str(got[0].args.get("summary") or "")) if r),
                                    False, t0, {"router_ms": 0.0, "plan_ms": 0.0, "exec_ms": 0.0})
            if got:
                to = str(got[0].args.get("value") or to)
        words = f"send an email to {to} with the subject {title}" + (f" and the body {body}" if body else "")
        sent = self._run(tr, words, t0, token)
        if first is None:
            return sent
        reply = " ".join(r for r in (first.spoken_reply, sent.spoken_reply) if r)
        return self._finish(tr, first.router, first.plans + sent.plans, first.steps + sent.steps, reply,
                            first.success and sent.success, t0, {"router_ms": 0.0, "plan_ms": 0.0, "exec_ms": 0.0})
