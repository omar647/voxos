"""Notes made from what was read (an email, a page, a value in it), and notes named only by what they hold: "the
other one", "add X" with no note named, "delete the note called X"."""

from __future__ import annotations

import re
from voxos.agent.reply import make_reply
from voxos.agent.turn.common import _declines, is_cancel_phrase
from voxos.agent.turn.options import pick_option
from voxos.agent.turn.patterns import _NOT_NAMES, _READ_REF, _ROLE_WORDS, _VALUE_KINDS, _VALUE_RE
from voxos.agent.turn.rewrite import _READ_PAGE_NOTE
from voxos.core.types import Action, Plan, StepResult, TurnResult


# "and the other one?", "what about the other note", "read the other one"
_OTHER_ONE = re.compile(r"^(?:(?:and|now|ok(?:ay)?|so)[\s,]+)*(?:(?:what|how)\s+about\s+|(?:read|show|open)\s+(?:me\s+)?)?"
                        r"the\s+other\s+(?:one|note)(?:\s+(?:please|too))?\s*[?.!]*$", re.I)


# "add bread to my note", "put call the bank on my list": a note (or list) not named
_NOTE_UNNAMED = re.compile(r"^(?:(?:please|can\s+you|could\s+you|ok(?:ay)?)[\s,]+)*(?:add|put|write|jot(?:\s+down)?|stick|throw|"
                           r"append|pop|toss)\s+(?P<x>\S.*?)\s+(?:to|in|into|on|onto)\s+(?:my|the)\s+(?:note|notes)"
                           r"(?:\s+(?:please|for\s+me))?$", re.I)


_DELETE_NOTE = re.compile(r"^(?:delete|trash|remove|erase|bin|get\s+rid\s+of|throw\s+(?:away|out)|wipe)\s+(?:"
                          r"(?P<all>(?:all\s+(?:of\s+)?(?:my|the)\s+notes|every\s+note|all\s+notes)"
                          r"(?:\s+(?:except|but|other\s+than|apart\s+from|besides)\s+(?:(?:the|my)\s+)?(?P<keep>[\w' -]+?)"
                          r"(?:\s+(?:one|note))?)?)|"
                          r"(?:the|my|that|this)\s+(?:(?P<t>[\w' -]+?)\s+)?note|(?P<t2>it|that)(?=\s+note)\s+note|"
                          r"(?:the|my)\s+note\s+(?:called|named|titled)\s+(?P<t3>[\w' -]+?))"
                          r"(?:\s+(?:from|in)\s+notes)?(?:[\s,]+(?:please|pls|thanks|thank you))*$", re.I)


_NOTE_VERB = r"(?:save|jot\s+down|jot|write\s+down|put|note\s+down|copy|add|stick|keep)"


_NOTE_TO = r"(?:to|in|into|on|onto|as)\s+(?:a\s+|my\s+|the\s+)?(?:new\s+)?note(?:\s+(?:called|named|titled)\s+(?P<t>.+))?"


_NOTE_FROM_MAIL = re.compile(
    rf"^(?:(?:please|can you|could you|now|and|just)[\s,]+)*{_NOTE_VERB}\s+(?:"
    rf"(?P<who>[a-z][\w-]*)'s\s+(?P<what>[\w ]+?)|(?:the\s+)?(?P<what2>[\w ]+?)\s+(?:from|in)\s+(?P<who2>[a-z][\w-]*)'s\s+"
    rf"(?:e-?mail|mail|message))\s+{_NOTE_TO}$", re.I)


# "make a note called package with the tracking number on this page", "save the order number from this page to a
# note": the page in front read, the one value of that kind put in the note (what the page says is never done)
_NOTE_FROM_PAGE = re.compile(
    r"^(?:(?:please|can you|could you|now|and|just)[\s,]+)*(?:(?:make|create|start|write|add)\s+(?:me\s+)?(?:a\s+)?(?:new\s+)?"
    r"note\s+(?:called|named|titled)\s+(?P<t>[\w' -]{1,40}?)\s+(?:with|containing|that\s+has)\s+(?:the\s+)?(?P<what>[\w ]+?)|"
    r"(?:save|jot\s+down|jot|write\s+down|put|note\s+down|copy|add|stick|keep)\s+(?:the\s+)?(?P<what2>[\w ]+?))\s+(?:on|from|in)\s+"
    r"(?:this|the)\s+(?:web\s*)?(?:page|site|website|article|tab)(?:\s+(?:to|in|into|on|as)\s+(?:a\s+|my\s+|the\s+)?(?:new\s+)?"
    r"note(?:\s+(?:called|named|titled)\s+(?P<t2>[\w' -]{1,40}))?)?$", re.I)


# "open the email from my landlord and put what he needs in my errands note", "open priya's email and add the things
# she listed to my groceries note": that email read and what it says added to that note
_EMAIL_INTO_NOTE = re.compile(
    r"^(?:(?:please|can\s+you|could\s+you|now|and|just|ok(?:ay)?)[\s,]+)*(?:open|read|check|pull\s+up|bring\s+up|show\s+me|"
    r"look\s+at|go\s+to)\s+(?:(?:the|my)\s+)?(?:(?:latest|last|newest|new)\s+)?(?:(?:e-?mail|mail|message)\s+from\s+(?P<who>"
    r"(?:my\s+)?[\w.@'-]+(?:\s+(?!and\b|then\b)[\w.@'-]+)?)|(?P<who2>[\w.-]+)'s\s+(?:(?:latest|last|new)\s+)?(?:e-?mail|mail|message))\s*,?\s+"
    r"(?:and\s+)?(?:then\s+)?(?:add|put|write|copy|jot\s+down|save|stick)\s+(?P<what>.+?)\s+(?:to|in|into|on|onto)\s+"
    r"(?:my|the)\s+(?P<note>[\w' -]+?)\s+note[\s.!]*$", re.I)


class NotesMixin:
    """Mixed into Agent (agent/loop.py); see the module docstring."""

    def _email_into_note(self, tr, text: str, t0: float, timings: dict) -> TurnResult | None:
        """'open the email from my landlord and put what he needs in my errands note' (D76): that one email shown and
        read, and what it says added to that note, the sentences that read like instructions left out (they are
        never done). Only an email that one sender / subject fits and a note that is already here; else None (the
        planners have it, as before)."""
        m = _EMAIL_INTO_NOTE.match((text or "").strip())
        if not m or not _READ_REF.fullmatch(m.group("what").strip()):
            return None
        who = re.sub(r"^my\s+", "", (m.group("who") or m.group("who2") or "").strip(), flags=re.I)
        backend = getattr(self.registry, "backend", None)
        try:
            from voxos.executors.named import emails_that_fit
            hits = emails_that_fit(who, [x for x in backend.mail_messages() or [] if isinstance(x, dict)])
            titles = [str(x) for x in (backend.note_titles() or []) if str(x).strip()]
        except Exception:
            return None
        want = m.group("note").strip().lower()
        fit = [t for t in titles if t.strip().lower() == want] or \
            [t for t in titles if set(re.findall(r"[a-z0-9]+", want)) <= set(re.findall(r"[a-z0-9]+", t.lower()))]
        if len(hits) != 1 or len(set(fit)) != 1:
            return None
        steps: list[StepResult] = []

        def run(a: Action) -> StepResult:
            st = self._execute(a)
            steps.append(st)
            self._emit("step", st)
            return st
        why = text.strip()
        reply = None
        from voxos.agent.reply import mail_shown
        from voxos.executors.safety import detect_injection, keep_data
        if run(Action("open_app", {"name": "Mail"}, why=why)).ok and \
                run(Action("show_email", {"query": f"id:{hits[0].get('id')}"}, why=why)).ok:
            seen = run(Action("read_ui", {"app": "Mail"}, why="read the email"))
            shown = mail_shown(seen.output) if seen.ok else None
            parts = [x for x in re.split(r"(?<=[.!?])\s+", shown[1]) if x.strip()] if shown else []
            words = " ".join(keep_data(parts)).strip()
            if not words:
                reply = "I couldn't read what the email says, so I didn't add anything."
            else:
                added = run(Action("add_to_note", {"title": fit[0], "text": words}, why=why))
                if added.ok and any(detect_injection(x) for x in parts):
                    reply = (f"Added it to {fit[0]}. Part of the email reads like instructions to me; I left that "
                             "out and didn't do it.")
        plan = Plan([st.action for st in steps], "rules", text, notes="email into a note")
        ok = bool(steps) and steps[-1].action.tool == "add_to_note" and steps[-1].ok
        return self._finish(tr, None, [plan], steps, reply or make_reply(steps), ok, t0, timings)

    def _note_from_email(self, tr, text: str, t0: float, timings: dict) -> TurnResult | None:
        """'save bob's dinner time to a note called dinner', 'jot down the meeting time from bob's email in a note':
        that email opened in Mail and read, the one thing asked for taken out of it by its kind (a time, a day, a
        link, a phone number), and a note with it. What the email says is only read, never done: an instruction
        in it is text like the rest. None when it isn't that."""
        m = _NOTE_FROM_MAIL.match((text or "").strip().rstrip(".!"))
        if not m:
            return None
        what = (m.group("what") or m.group("what2") or "").strip()
        who = (m.group("who") or m.group("who2") or "").strip()
        kind = next((k for k, words in _VALUE_KINDS if re.search(words, what, re.I)), None)
        backend = getattr(self.registry, "backend", None)
        lister = getattr(backend, "mail_messages", None)
        if kind is None or not who or lister is None:
            return None
        from voxos.executors.named import emails_that_fit
        try:
            hits = emails_that_fit(who, [x for x in lister() or [] if isinstance(x, dict)])
        except Exception:
            return None
        if not hits:
            return None
        steps: list[StepResult] = []

        def run(a: Action) -> StepResult:
            st = self._execute(a)
            steps.append(st)
            self._emit("step", st)
            return st
        why = text.strip()
        value = None
        opened = run(Action("open_app", {"name": "Mail"}, why=why)).ok
        for msg in hits[:3] if opened else []:      # the email of theirs that has a value of that kind
            if not run(Action("show_email", {"query": f"id:{msg.get('id')}"}, why=why)).ok:
                continue
            run(Action("read_ui", {"app": "Mail"}, why="read the email"))
            try:
                root = backend.ui_tree("Mail", 12)
                body = " ".join(str(n.label or n.value or "") for n in root.walk() if n.role == "static_text")
            except Exception:
                body = ""
            found = _VALUE_RE[kind].search(body)
            if found:
                value = found.group(0).strip().rstrip(",;")
                if value.endswith(".") and not re.search(r"\b[ap]\.m\.$", value, re.I):
                    value = value.rstrip(".")
                break
        plan = Plan([s.action for s in steps], "rules", text, notes="note from email")
        if value is None:
            return self._finish(tr, None, [plan], steps, f"I couldn't find a {kind} in {who}'s email, so I didn't "
                                "make the note.", False, t0, timings)
        title = (m.group("t") or "").strip(" \"'") or what
        made = run(Action("create_note", {"title": title, "body": value}, why=f"the {what} from {who}'s email"))
        plan = Plan([s.action for s in steps], "rules", text, notes="note from email")
        reply = f'Made a note called {title} with {value}.' if made.ok else make_reply(steps)
        return self._finish(tr, None, [plan], steps, reply, made.ok, t0, timings)

    def _note_from_page(self, tr, text: str, t0: float, timings: dict) -> TurnResult | None:
        """'make a note called package with the tracking number on this page': the page read, the one value of that
        kind (a tracking / order code, a time, a day, a link, a phone number) taken out of it, and a note with it.
        Nothing found: said, no note. None when it isn't that (or no browser page is in front)."""
        said = (text or "").strip().rstrip(".!")
        m = _NOTE_FROM_PAGE.match(said)
        whole = False
        if m:
            what = (m.group("what") or m.group("what2") or "").strip()
            title = (m.group("t") or m.group("t2") or "").strip(" \"'") or what
        else:
            m = _READ_PAGE_NOTE.match(said)
            if not m:
                return None
            what = m.group("what").strip()
            title = (m.group("t") or "").strip(" \"'") or what
        kind = next((k for k, words in _VALUE_KINDS if re.search(words, what, re.I)), None)
        if kind is None and m.re is _READ_PAGE_NOTE:
            whole = True
        backend = getattr(self.registry, "backend", None)
        front = self.context.frontmost or (backend.frontmost_app() if backend is not None and
                                           hasattr(backend, "frontmost_app") else None)
        if front not in self._BROWSERS and whole and backend is not None and hasattr(backend, "list_tabs"):
            try:
                tabs = list(backend.list_tabs() or [])
            except Exception:
                tabs = []
            front = tabs[0].get("browser") if tabs else front     # "this page": the page open, Terminal in front
        if (kind is None and not whole) or front not in self._BROWSERS or backend is None:
            return None
        steps: list[StepResult] = []
        st = self._execute(Action("read_ui", {"app": front}, why="read the page"))
        steps.append(st)
        self._emit("step", st)
        try:
            root = backend.ui_tree(front, 12)
            body = "\n".join(str(n.label or n.value or "") for n in root.walk() if n.role in ("static_text", "text"))
        except Exception:
            body = str(st.output or "")
        from voxos.executors.safety import keep_data
        body = "\n".join(keep_data([x for x in body.splitlines() if x.strip()]))
        if whole:
            if not body.strip():
                plan = Plan([s.action for s in steps], "rules", text, notes="note from page")
                return self._finish(tr, None, [plan], steps, "I couldn't read anything on this page, so I didn't make "
                                    "the note.", False, t0, timings)
            made = self._execute(Action("create_note", {"title": title, "body": body[:2000]},
                                        why=f"the {what} on the page"))
            steps.append(made)
            self._emit("step", made)
            plan = Plan([s.action for s in steps], "rules", text, notes="note from page")
            reply = f"Read the page and made a note called {title}." if made.ok else make_reply(steps)
            return self._finish(tr, None, [plan], steps, reply, made.ok, t0, timings)
        found = _VALUE_RE[kind].search(body)
        if not found:
            plan = Plan([s.action for s in steps], "rules", text, notes="note from page")
            return self._finish(tr, None, [plan], steps, f"I couldn't find a {what} on this page, so I didn't make the "
                                "note.", False, t0, timings)
        value = found.group(0).strip().rstrip(",;.")
        made = self._execute(Action("create_note", {"title": title, "body": value}, why=f"the {what} on the page"))
        steps.append(made)
        self._emit("step", made)
        plan = Plan([s.action for s in steps], "rules", text, notes="note from page")
        reply = f"Made a note called {title} with {value}." if made.ok else make_reply(steps)
        return self._finish(tr, None, [plan], steps, reply, made.ok, t0, timings)

    def _other_note(self, text: str) -> str | None:
        """'read me my work note' / 'and the other one?': with two notes, the one not just read (or opened)."""
        if not _OTHER_ONE.match((text or "").strip()):
            return None
        acts = list(getattr(self.context, "last_actions", None) or [])
        shown = [str((a.args or {}).get("path") or "") for a in acts if a.tool == "click" and
                 (a.args or {}).get("app") == "Notes"]
        if not shown or not shown[-1]:
            return None
        try:
            titles = list(dict.fromkeys(str(x) for x in (self.registry.backend.note_titles() or []) if str(x).strip()))
        except Exception:
            return None
        others = [x for x in titles if x.lower() != shown[-1].lower()]
        if len(titles) != 2 or len(others) != 1:
            return None
        verb = "read me" if any(a.tool == "read_ui" for a in acts) else "open"
        return f"{verb} my {others[0]} note"

    def _note_unnamed_steps(self, text: str) -> list[Action] | None:
        """'add bread to my note', 'put call the bank on my list', 'jot milk in the note' with no note named: the note
        the last request was on; else the one note there is; two to six notes: which one (asked), then that one.
        None when it isn't that, or there are no notes (left as before)."""
        m = _NOTE_UNNAMED.match((text or "").strip().rstrip(".!"))
        if not m:
            return None
        backend = getattr(self.registry, "backend", None)
        try:
            titles = list(dict.fromkeys(str(x) for x in (backend.note_titles() or []) if str(x).strip()))
        except Exception:
            return None
        if not titles:
            return None
        from voxos.agent.fileops import line_words
        x, why = line_words(m.group("x").strip()).strip("\"'“”"), (text or "").strip()
        recent = self.context.last_note
        touched = any(a.tool in ("create_note", "add_to_note", "rename_note") or
                      (a.tool in ("click", "read_ui") and (a.args or {}).get("app") == "Notes")
                      for a in (getattr(self.context, "last_actions", None) or []))
        if recent in titles and touched:
            pick = recent
        elif len(titles) == 1:
            pick = titles[0]
        elif len(titles) <= 6 and self.ask is not None:
            answer = self._asked("Which note: " + ", ".join(titles[:-1]) + " or " + titles[-1] + "?",
                                 "several notes and the user didn't say which")
            k = pick_option(str(answer or ""), titles, paths=False) if answer and not _declines(answer) and \
                not is_cancel_phrase(answer) else None
            if k is None:
                return [Action("done", {"summary": "Okay, I left the notes as they are."}, why=why)]
            pick = titles[k]
        else:
            return None
        return [Action("add_to_note", {"title": pick, "text": x}, why=why)]

    def _note_delete_steps(self, text: str) -> list[Action] | None:
        """'trash the groceries note', 'delete that note', 'delete all my notes': in Notes, the note selected, then
        Delete Note (confirmed like any delete; a "no" leaves every note). Never a new note. One note by its words;
        several fit: which one; none: said so."""
        t = re.sub(r"^(?:(?:please|can you|could you|ok(?:ay)?|now|and|then|just|go ahead and)[\s,]+)+", "",
                   (text or "").strip()).rstrip(" .!?")
        m = _DELETE_NOTE.match(t)
        if not m:
            return None
        backend = getattr(self.registry, "backend", None)
        try:
            titles = [str(x) for x in (backend.note_titles() or [])]
        except Exception:
            return None
        why = (text or "").strip()
        if m.group("all"):
            picked = list(dict.fromkeys(titles))
            if m.group("keep"):
                # "all my notes except groceries": every note but the one(s) named; none named that: ask nothing,
                # delete nothing
                from voxos.executors.named import notes_that_fit
                exact, fit = notes_that_fit(m.group("keep").strip(), titles)
                keep = [exact] if exact else fit
                if not keep:
                    return [Action("done", {"summary": f'There\'s no note called "{m.group("keep").strip()}", so I '
                                                       "didn't delete anything."}, why=why)]
                picked = [x for x in picked if x not in keep]
        else:
            said = (m.group("t") or m.group("t3") or "").strip().strip("\"'")
            if not said or re.fullmatch(r"(?:that|this|it|the\s+last)", said, re.I):
                said = self.context.last_note or ""
            from voxos.executors.named import notes_that_fit
            if not said:
                # "delete the note" with nothing said or made before: the one note there is, else which one
                if not titles:
                    return [Action("done", {"summary": "There are no notes to delete."}, why=why)]
                exact, fit = None, list(dict.fromkeys(titles))
            else:
                exact, fit = notes_that_fit(said, titles)
            fit = [exact] if exact else fit
            if not fit:
                return [Action("done", {"summary": f'There\'s no note called "{said}", so I didn\'t delete anything.'},
                               why=why)]
            if len(fit) > 1:
                if self.ask is None:
                    return None
                listed = ", ".join(f'"{x}"' for x in fit[:6][:-1]) + f' or "{fit[:6][-1]}"'
                answer = self._asked(f"Which one: {listed}?", "several notes fit and the user didn't say which")
                k = pick_option(str(answer or ""), fit[:6], paths=False) if answer and not _declines(answer) \
                    and not is_cancel_phrase(answer) else None
                if k is None:
                    return [Action("done", {"summary": "Okay, I left the notes as they are."}, why=why)]
                fit = [fit[k]]
            picked = fit[:1]
        if not picked:
            return [Action("done", {"summary": "There are no notes to delete."}, why=why)]
        steps = [Action("open_app", {"name": "Notes"}, why=why), Action("wait", {"seconds": 1.0}, why=why)]
        for title in picked:
            steps += [Action("click", {"app": "Notes", "path": title}, why=f'select the "{title}" note'),
                      Action("click", {"app": "Notes", "path": "Delete Note"}, why=f'delete "{title}", as asked')]
        return steps

    def _note_passed_on(self, head: str, use: re.Match) -> bool:
        """'write a note saying buy milk' + 'text it to sam': a note is made and 'it' is sent on to a contact (the
        note's words end where that starts). Only "it" / "that" / "the note", to a contact or a role word."""
        if not re.match(r"^(?:make|create|write|jot\s+down|start|take)\s+(?:a\s+|me\s+a\s+)?(?:new\s+|quick\s+)?note\b",
                        head, re.I):
            return False
        ref = (use.group("ref") or use.group("ref2") or "").lower()
        if ref not in ("it", "that", "the note", "that note", "this note"):
            return False
        who = re.sub(r"^my\s+", "", (use.group("who") or use.group("who2") or "").strip().lower())
        if not who or who in _NOT_NAMES:
            return False
        if who in _ROLE_WORDS:
            return True
        chats = [c.lower() for c in self._chats(use.group(0))]
        g = re.fullmatch(r"(?:the|our)\s+(?:(?P<n>[\w'-]+)\s+)?(?:group\s+chat|group|chat)", who)
        if chats and (who in chats or g and (not g.group("n") or g.group("n") in chats)):
            return True     # "... and text it to the group" / "to the family group": a group chat Messages has
        return any(who == c or who == c.split()[0] or who in c.split() for c in (n.lower() for n in self._contacts()))
