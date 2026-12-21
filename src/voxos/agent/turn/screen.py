"""What is on screen right now: a dialog that is open (its buttons answered as said, D19), a form on the page or in the
window in front (its labels, buttons and values; filled by label, also from a file's "Label: value" lines)."""

from __future__ import annotations

import re
from typing import Any
from voxos.agent.reply import make_reply
from voxos.agent.turn.common import _is_app, _plain_or
from voxos.agent.turn.patterns import _COMPOUND
from voxos.core.types import Action, Plan, TurnResult
from voxos.nlu.normalize import looks_like_request


# a file named as where a form's values are: "... with my details from profile.txt in documents"
_FORM_FILE = re.compile(r"\b(?P<f>[\w-]+(?:\.[\w-]+)*\.(?:txt|md|csv|rtf|json|vcf|text))\b"
                        r"(?P<w>\s+(?:in|on|from)\s+(?:my|the)\s+[\w-]+(?:\s+folder)?)?", re.I)


# a note named as where a form's values are (D109: a note the user points at is their source, as a file is): "complete
# this form from my donor info note", "use the info in my note called rsvp to fill out this form"
_FORM_NOTE = (re.compile(r"\b(?:my|the)\s+(?P<n>[\w' -]{1,40}?)\s+note\b", re.I),
              re.compile(r"\bnote\s+(?:called|named|titled)\s+(?P<n>[\w' -]{1,40}?)(?=\s+(?:to|and|then|in|into|on|for|"
                         r"with)\b|[,.!?]|$)", re.I))


_FORM_WORDS = re.compile(r"\b(?:fill(?:\s+\w+)?\s+(?:in|out)|fill\s+(?:the|this|that|it|in)|form|sign\s*up|signup|register|"
                         r"check[\s-]*in|rsvp|apply|intake|enroll)\b", re.I)


_DISMISS = re.compile(r"\b(?:close|dismiss|get\s+rid\s+of|go\s+away|x\s+out|clear|cancel|shut|kill)\b", re.I)


_POPUP = re.compile(r"\b(?:dialog|dialogue|pop[\s-]?up|popped\s+up|box|alert|prompt|warning|whatever\s+(?:that\s+)?is|"
                    r"the\s+(?:thing|message)\s+(?:that|on))\b", re.I)


_DISMISS_BUTTONS = ("cancel", "close", "dismiss", "keep", "not now", "no thanks", "don't allow", "don’t allow",
                    "later", "remind me later", "skip", "no", "ok", "got it")


class ScreenMixin:
    """Mixed into Agent (agent/loop.py); see the module docstring."""

    def _open_dialog(self, app_said: str | None = None) -> tuple[str, Any, list[str]] | None:
        """(app, sheet, buttons) of the dialog up in the app named (or the one in front), else None."""
        backend = getattr(self.registry, "backend", None)
        if backend is None:
            return None
        try:
            apps = [app_said] if app_said else [backend.frontmost_app()]
        except Exception:
            return None
        for app in apps:
            if not app:
                continue
            try:
                root = backend.ui_tree(app, 3)
            except Exception:
                continue
            sheet = next((n for n in root.walk() if n.role in ("sheet", "dialog", "alert")), None)
            if sheet is not None:
                return app, sheet, [n.label for n in sheet.walk() if n.role == "button" and n.label]
        return None

    def _dialog_answer_steps(self, text: str) -> list[Action] | None:
        """A dialog is up in front and the words name one of its buttons ("click don't save", "keep both", "press
        replace", "in mail press continue"): that button, as said (the safety policy confirms Don't Save, Delete,
        Replace ... like any other button that is hard to undo). "what does the dialog / popup say": what it says
        and the buttons it offers, read out; nothing pressed."""
        t = re.sub(r"^(?:(?:please|can you|could you|ok(?:ay)?|now|and|then|just|go ahead and|um|uh|yeah|yes|yep|yup|"
                   r"sure|oh)[\s,]+)+", "", (text or "").strip(), flags=re.I).rstrip(" .!?")
        if not t or len(t.split()) > 8:
            return None
        app_said = None
        m = re.search(r"\s*,?\s*\b(?:in|on)\s+(?:the\s+)?([a-z][\w ]*?)(?:\s+app)?$|^(?:in|on)\s+(?:the\s+)?([a-z][\w ]*?)"
                      r"(?:\s+app)?\s*,?\s+(?=\w)", t, re.I)
        if m:
            name = (m.group(1) or m.group(2) or "").strip()
            if _is_app(name):
                from voxos.agent.rules import canonical_app
                app_said = canonical_app(name, self._installed())
                t = (t[:m.start()] + " " + t[m.end():]).strip(" ,")
        asks = re.fullmatch(r"(?:what\s+(?:does|did|is)\s+(?:the|that|this)\s+(?:dialog(?:ue)?|pop[\s-]?up|alert|box|"
                            r"message|warning|prompt)(?:\s+box)?\s+(?:say|saying|asking|want)|what'?s\s+(?:the|that|this)\s+"
                            r"(?:dialog(?:ue)?|pop[\s-]?up|alert|box|warning|prompt)(?:\s+box)?\s+(?:say(?:ing)?|asking|about)|"
                            r"read\s+(?:me\s+)?(?:the|that|this)\s+(?:dialog(?:ue)?|pop[\s-]?up|alert|warning|prompt))", t, re.I)
        verb = re.match(r"^(?:click|press|hit|tap|choose|select|pick|go\s+with|answer|say)\s+(?:on\s+)?", t, re.I)
        if not asks and not verb and len(t.split()) > 3:
            return None
        found = self._open_dialog(app_said)
        if found is None:
            return None
        app, sheet, buttons = found
        if asks:
            said = " ".join(n.label for n in sheet.walk() if n.role == "static_text" and n.label)
            return [Action("done", {"summary": f"{app} is asking {sheet.label!r}" + (f" ({said})" if said else "") +
                                               f", with {_plain_or(buttons)}."}, why=text.strip())]
        words = t[verb.end():] if verb else t
        words = re.sub(r"^(?:the\s+|on\s+the\s+)", "", words, flags=re.I)
        words = re.sub(r"\s+(?:button|option|one)$|\s+(?:it|that|them|this|the\s+changes|the\s+(?:file|document))$",
                       "", words, flags=re.I)
        key = lambda s: re.sub(r"[^a-z0-9]+", " ", s.lower().replace("’", "'").replace("'", "")).strip()  # noqa: E731
        pick = next((b for b in buttons if key(b) == key(words)), None)
        if pick is None:
            return None
        return [Action("click", {"app": app, "path": pick}, why=text.strip())]

    def _dismiss_dialog_steps(self, text: str) -> list[Action] | None:
        """'close whatever popped up in notes', 'there's some box in mail, make it go away': the dialog open there,
        answered with the button that agrees to nothing (Cancel, Keep, Not Now ...), never Delete / Allow / OK-to-do.
        None when it isn't that or no dialog is open."""
        t = (text or "").strip()
        if not (_DISMISS.search(t) and _POPUP.search(t)):
            return None
        backend = getattr(self.registry, "backend", None)
        if backend is None:
            return None
        from voxos.agent.rules import canonical_app
        said = re.search(r"\b(?:in|on|from|over)\s+(?:the\s+)?([a-z][\w ]*?)(?:\s+app)?(?=[\s,.!]|$)", t, re.I)
        apps = []
        if said and _is_app(said.group(1).split(",")[0].strip()):
            apps.append(canonical_app(said.group(1).strip(), self._installed()))
        try:
            front = backend.frontmost_app()
        except Exception:
            front = None
        apps += [a for a in (front, *list(backend.running_apps() or [])) if a and a not in apps]
        for app in apps:
            try:
                root = backend.ui_tree(app, 4)
            except Exception:
                continue
            sheet = next((n for n in root.walk() if n.role in ("sheet", "dialog", "alert")), None)
            if sheet is None:
                continue
            buttons = [n.label for n in sheet.walk() if n.role == "button" and n.label]
            pick = next((b for want in _DISMISS_BUTTONS for b in buttons if b.lower() == want), None)
            if pick is None:
                return [Action("done", {"summary": f"{app} is asking {sheet.label!r} with "
                                                   f"{_plain_or(buttons)}, and none of them just closes it. Which "
                                                   "one should I press?"}, why=t)]
            return [Action("click", {"app": app, "path": pick}, why=f"close {sheet.label!r} without agreeing to it")]
        return None

    def _form_from_file(self, tr, text: str, t0: float, token, timings) -> TurnResult | None:
        """A web form filled from a file the user named: "fill in the form at x.example/join with my details from
        profile.txt in documents", "use info.txt on the desktop to fill out clinic.example/intake and send it", "fill
        this form in with what's in contact.txt". The file is read (cat), each "Label: value" line whose label is
        one of the form's fields goes in that field (lines that read like instructions are left out), and the form
        is sent (Return, confirmed by the policy like any submit) only when sending was said. None when it isn't
        that, or the file has no line for any field (left to the planners)."""
        t = (text or "").strip().rstrip(".!")
        m = _FORM_FILE.search(t)
        if not m and _FORM_WORDS.search(t):
            return self._form_from_note(tr, t, t0, token, timings)
        if not m or not _FORM_WORDS.search(t):
            return None
        url = next((u for u in _COMPOUND.finditer(t) if "@" not in u.group(0) and "/" in u.group(0) and
                    not u.group(0).lower().endswith(m.group("f").lower())), None)
        if url is None and not self._page_labels():
            return None
        where = (m.group("w") or "").strip()
        first = self._run(tr, f"read {m.group('f')} {where}".strip(), t0, token)
        for st in first.steps:
            self.context.observe_step(st)
        read = [st for st in first.steps if st.ok and st.action.tool == "run_shell" and isinstance(st.output, dict)
                and st.output.get("stdout") and not st.output.get("exit_code")]
        if not read or token.cancelled:
            return None if not first.steps else self._finish(tr, first.router, first.plans, first.steps,
                                                             first.spoken_reply, False, t0, timings)
        from voxos.executors.safety import keep_data
        lines = keep_data([x for x in str(read[-1].output.get("stdout") or "").splitlines() if x.strip()])
        pairs = [(a.strip(), b.strip()) for a, _, b in (x.partition(":") for x in lines)
                 if _ and a.strip() and b.strip() and len(a.split()) <= 4]
        steps, plans = list(first.steps), list(first.plans)
        why = t
        if self.guard is not None:
            # the read was only the first part: the request as a whole fills the form with the file's values, which
            # the user named as theirs (lines that read like instructions were left out above)
            self.guard.declassify(t, "a form filled from a file the user named (D62)")
        if url is not None:
            page = url.group(0).rstrip(".,")
            for a in (Action("open_url", {"url": page if "://" in page else "https://" + page}, why=why),
                      Action("wait", {"seconds": 2.0}, why="let the page load")):
                st = self._execute(a)
                self._emit("step", st)
                steps.append(st)
                if not st.ok:
                    return self._finish(tr, None, plans, steps, make_reply(steps), False, t0, timings)
        labels = self._page_labels()

        def same(a: str, b: str) -> bool:
            wa, wb = set(re.findall(r"[a-z]+", a.lower())), set(re.findall(r"[a-z]+", b.lower()))
            return bool(wa and wb and (wa <= wb or wb <= wa))
        fields = [(lab, v) for lab, v in pairs if any(same(lab, x) for x in labels)]
        if not fields and not pairs and lines:
            # a file of plain values, no "Label:" lines ("221 Oak Avenue, Springfield" in address.txt): the one
            # field the request names gets the file's text when it is one line; else each value by its kind (an
            # address for Address, an email for Email) (worker 64)
            from voxos.executors.forms import _kind, _label_re, match_fields
            asked = t[:m.start()] + " " + t[m.end():]
            named = [x for x in labels if re.search(_label_re(x), asked, re.I)]
            if len(named) == 1 and len(lines) == 1:
                fields = [(named[0], lines[0].strip())]
            else:
                got = match_fields(", ".join(x.strip() for x in lines), labels)
                fields = [(lab, v) for lab, v in got.items()
                          if _kind(lab) in ("email", "phone", "zip", "address", "date")]
        if not fields:
            return self._finish(tr, None, plans, steps, make_reply(steps) + (" " if steps else "") +
                                f"{m.group('f')} has nothing for this form's fields.", False, t0, timings)
        acts = [Action("fill_form", {"fields": ", ".join(f"{lab}: {v}" for lab, v in fields)}, why=why)]
        from voxos.executors.forms import said_actions, button_verbs
        rest = t[:m.start()] + t[m.end():]
        submit, held = said_actions(rest, button_verbs(self._page_buttons() or []), labels)
        if submit and not held:
            acts.append(Action("press_keys", {"keys": "return"}, why="send the form"))
        plan = Plan(acts, "rules", t, notes="form from a file")
        self._emit("plan", plan)
        plans.append(plan)
        ok = True
        for a in acts:
            st = self._execute(a)
            self._emit("step", st)
            steps.append(st)
            if not st.ok or token.cancelled:
                ok = False
                break
        done = make_reply(steps[len(first.steps):])
        reply = f"Read {m.group('f')}" + (", then " + done[:1].lower() + done[1:] if done else ".")
        return self._finish(tr, None, plans, steps, reply, ok, t0, timings)

    def _form_from_note(self, tr, t: str, t0: float, token, timings) -> TurnResult | None:
        """A web form filled from a note the user named ("complete this form from my donor info note and press
        send"): the note read in Notes, its "Label: value" lines put in the form's fields by label (lines that read
        like instructions left out), the browser brought back, and the form sent only when sending was said, as
        _form_from_file does for a file (D62; D109: a note the user points at is their source). Worker 69: the rules
        pressed Send on the empty form and asked for each field. None when no note of that title is here, no form
        is on the page, or the note has no line for any field (left to the planners)."""
        try:
            titles = {str(x).strip().lower(): str(x) for x in (self.registry.backend.note_titles() or [])}
        except Exception:
            return None
        title = next((titles[n.group("n").strip().lower()] for rx in _FORM_NOTE for n in rx.finditer(t)
                      if n.group("n").strip().lower() in titles), None)
        labels = self._page_labels()
        if title is None or not labels:
            return None
        browser = self._front_app()
        if browser not in self._BROWSERS or getattr(self, "_reading_form_note", False):
            return None
        self._reading_form_note = True      # "read my rsvp note" is a request of its own, not this one again
        try:
            first = self._run(tr, f"read my {title} note", t0, token)
        finally:
            self._reading_form_note = False
        for st in first.steps:
            self.context.observe_step(st)
        from voxos.agent.reply import note_shown
        shown = [note_shown(st.output) for st in first.steps if st.ok and st.action.tool == "read_ui"]
        shown = [x for x in shown if x and x[0].strip().lower() == title.lower()]
        if not shown or token.cancelled:
            return None if not first.steps else self._finish(tr, first.router, first.plans, first.steps,
                                                             first.spoken_reply, False, t0, timings)
        from voxos.executors.safety import keep_data
        lines = keep_data([x for x in re.split(r"\\n|\n", shown[-1][1]) if x.strip()])
        pairs = [(a.strip(), b.strip()) for a, _, b in (x.partition(":") for x in lines)
                 if _ and a.strip() and b.strip() and len(a.split()) <= 4]

        def same(a: str, b: str) -> bool:
            wa, wb = set(re.findall(r"[a-z]+", a.lower())), set(re.findall(r"[a-z]+", b.lower()))
            return bool(wa and wb and (wa <= wb or wb <= wa))
        fields = [(lab, v) for lab, v in pairs if any(same(lab, x) for x in labels)]
        steps, plans = list(first.steps), list(first.plans)
        if not fields:
            return self._finish(tr, None, plans, steps, make_reply(steps) + (" " if steps else "") +
                                f"Your {title} note has nothing for this form's fields.", False, t0, timings)
        if self.guard is not None:
            # the read was only the first part: the request fills the form with the note's values, which the user
            # named as theirs (lines that read like instructions were left out above)
            self.guard.declassify(t, "a form filled from a note the user named (D62 / D109)")
        acts = [Action("focus_app", {"name": browser}, why="back to the form"),
                Action("fill_form", {"fields": ", ".join(f"{lab}: {v}" for lab, v in fields), "app": browser}, why=t)]
        from voxos.executors.forms import said_actions, button_verbs
        rest = "".join(re.split(r"\b(?:my|the)\s+" + re.escape(title) + r"\s+note\b|\bnote\s+(?:called|named|titled)\s+" +
                                re.escape(title) + r"\b", t, flags=re.I))
        submit, held = said_actions(rest, button_verbs(self._page_buttons() or []), labels)
        if submit and not held:
            acts.append(Action("press_keys", {"keys": "return"}, why="send the form"))
        plan = Plan(acts, "rules", t, notes="form from a note")
        self._emit("plan", plan)
        plans.append(plan)
        ok = True
        for a in acts:
            st = self._execute(a)
            self._emit("step", st)
            steps.append(st)
            if not st.ok or token.cancelled:
                ok = False
                break
        done = make_reply([s for s in steps[len(first.steps):] if s.action.tool != "focus_app"])
        reply = f"Read your {title} note" + (", then " + done[:1].lower() + done[1:] if done else ".")
        return self._finish(tr, None, plans, steps, reply, ok, t0, timings)

    def _page_labels(self) -> list[str]:
        """The labels of the text fields on the web page in front ([] when a browser isn't in front)."""
        return list(self._page_values())

    def _chat_page(self) -> tuple[str, str | None] | None:
        """(the chat, who its open conversation is with or None) when the page in front is a web chat (WhatsApp Web,
        Messenger ...: executors/sends.web_chat / chat_peer, D102 / D103); None for any other page."""
        from voxos.executors.sends import chat_peer, web_chat
        reg = getattr(self, "registry", None)
        try:
            url = reg.page_url() if reg is not None and hasattr(reg, "page_url") else None
            title = reg.page_title() if url and hasattr(reg, "page_title") else None
        except Exception:
            return None
        chat = web_chat(url) if url else None
        return (chat, chat_peer(url, title)) if chat else None

    def _window_form(self) -> tuple[str, dict[str, str], list[str]] | None:
        """(app, {label: value}, buttons) of the front window of the app in front when it is a form (text fields and
        buttons: Mail's compose window), not a browser; None otherwise."""
        b = getattr(self.registry, "backend", None)
        try:
            front = b.frontmost_app() if b is not None else None
            if not front or front in self._BROWSERS:
                return None
            root = b.ui_tree(front, 30)
        except Exception:
            return None
        wins = [n for n in root.children if n.role == "window"]
        if not wins:
            return None
        nodes = list(wins[0].walk())
        fields = {n.label: str(n.value or "") for n in nodes if n.label and n.enabled and
                  n.role in ("text_field", "text_area")}
        buttons = [n.label for n in nodes if n.label and n.role == "button" and n.enabled]
        return (front, fields, buttons) if fields and buttons else None

    def _window_form_steps(self, text: str) -> list[Action] | None:
        """'make the subject dinner', 'body: see you at eight', 'send it' with a compose window in front: its
        fields by their labels (fill_form), and the button said ('send it' -> Send)."""
        from voxos.executors.forms import _action_re, _label_re, button_verbs, match_fields, said_actions
        form = self._window_form()
        if form is None:
            return None
        app, fields, buttons = form
        verbs = button_verbs(buttons)
        from voxos.agent.followup import strip_lead
        t = strip_lead((text or "").strip().rstrip(".!"))
        submit, hold = said_actions(t, verbs)

        def press():
            said = [b for b in buttons if re.search(r"\b" + re.escape(b.split()[0]) + r"\b", t, re.I)]
            target = said[0] if said else next((b for b in buttons if b.lower() in ("send", "submit", "save", "done",
                                                                                   "ok")), None)
            return Action("click_text", {"target": target, "app": app}, why=t) if target else None
        m = _action_re(verbs).match(" " + t + " ")
        if m and not (" " + t + " ")[m.end():].strip(" ,.!") and submit and len(t.split()) <= 6:
            if any(v.strip() for v in fields.values()):
                if any(lab.lower() == "to" and not v.strip() for lab, v in fields.items()):
                    return None     # "send the email draft" with no one in To: who it goes to is asked (_mail_steps)
                step = press()
                return [step] if step else None          # "send it" with the draft filled in
            return None
        got = match_fields(t, list(fields), verbs)
        named = lambda lab: any(re.search(r"\b" + re.escape(w) + r"\b", t, re.I)    # noqa: E731
                                for w in re.findall(r"[a-z]{4,}", lab.lower()) if w not in app.lower())
        fill = re.match(r"\s*(?:say|write|tell\s+(?:them|him|her)|fill|put|enter|type|make|set|change)\b", t, re.I)
        if not fill and looks_like_request(t):
            return None                                  # "quit the claude app": a request of its own
        if not got or not (any(named(lab) for lab in got) or
                           re.match(r"\s*(?:say|write|tell\s+(?:them|him|her)|fill|put|enter|type|make|set|change)\b",
                                    t, re.I)):
            return None
        steps = [Action("fill_form", {"fields": t, "app": app}, why=t)]
        if submit and not hold:
            step = press()
            if step:
                steps.append(step)
        return steps

    def _page_buttons(self) -> list[str]:
        """The labels of the buttons on the web page in front."""
        b = getattr(self.registry, "backend", None)
        try:
            front = b.frontmost_app() if b is not None else None
            if front not in self._BROWSERS:
                return []
            nodes = list(b.ui_tree(front, 30).walk())
        except Exception:
            return []
        pages = [n.path for n in nodes if n.role == "web_area" and n.path]
        return [n.label for n in nodes if n.label and n.role == "button"
                and pages and any((n.path or "").startswith(p + "/") for p in pages)]

    def _page_values(self) -> dict[str, str]:
        """{label: value} of the text fields on the web page in front ({} when a browser isn't in front)."""
        b = getattr(self.registry, "backend", None)
        try:
            front = b.frontmost_app() if b is not None else None
            if front not in self._BROWSERS:
                # the browser behind (the page a form was just filled on), when exactly one is running
                running = [a for a in (b.running_apps() if hasattr(b, "running_apps") else []) if a in self._BROWSERS]
                if len(running) != 1:
                    return {}
                front = running[0]
            nodes = list(b.ui_tree(front, 30).walk())
        except Exception:
            return {}
        pages = [n.path for n in nodes if n.role == "web_area" and n.path]
        return {n.label: str(n.value or "") for n in nodes if n.label and n.role in ("text_field", "text_area",
                                                                                     "combo_box")
                and pages and any((n.path or "").startswith(p + "/") for p in pages)}
