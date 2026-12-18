"""One question instead of a guess: several files, tabs, notes, emails, buttons or projects fit what was said
("which one?"), or the request misses something it needs ("set the volume to what?"). The answer is used as said."""

from __future__ import annotations

import os
import re
from voxos.agent.turn.common import _declines, is_cancel_phrase
from voxos.agent.turn.options import _NOT_A_NAME, _pieces, option_names, pick_option
from voxos.agent.turn.patterns import _MESSAGE_VERB, _PLACE_WORDS
from voxos.core.types import Action, StepResult
from voxos.executors.tabs import tab_matches, tab_position, tab_words
from voxos.voice.wake import strip_wake


def _tab_labels(tabs: list[dict]) -> list[str]:
    """How the tabs are named in the question: their titles, or their addresses when titles don't tell them
    apart."""
    def short(t: str) -> str:
        t = re.sub(r"\s+", " ", t).strip()
        return t if len(t) <= 60 else t[:60].rsplit(" ", 1)[0] + "..."
    titles = [short(str(t.get("title") or "")) for t in tabs]
    if all(titles) and len({x.lower() for x in titles}) == len(titles):
        return titles
    return [short(re.sub(r"^https?://(?:www\.)?", "", str(t.get("url") or "")).rstrip("/")) for t in tabs]


# buttons that dismiss a dialog without agreeing to anything, most cautious first (never Allow, Delete, Buy ...)
# a step that found several things fitting the words (executors/registry.py words these)
_SEVERAL_LABELS = re.compile(r"several (?:elements|text fields|switches) match .+? in .+?: (?P<opts>.+)$")


_SEVERAL_ON_PAGE = re.compile(r"\d+ things on the page match .+?: (?P<opts>.+?)\. Which one\? I didn't click")


class WhichOneMixin:
    """Mixed into Agent (agent/loop.py); see the module docstring."""

    _FORM_ASK = re.compile(r"^(?:(?:so|and|ok(?:ay)?|wait|sorry|hey)[\s,]+)*(?:what(?:'s|\s+is|\s+was)\s+(?:in|written\s+in|"
                           r"typed\s+in|filled\s+in\s+(?:for|in))\s+|what\s+did\s+(?:you|i|we)\s+(?:put|enter|type|write|fill"
                           r"(?:\s+in)?|use|give)\s+(?:in|into|for|as|under)\s+|what(?:'s|\s+is)\s+(?:the\s+)?(?:value\s+of\s+)?)"
                           r"(?:the\s+|my\s+)?(?P<f>[\w' -]{2,30}?)(?:\s+(?:field|box))?(?:\s+(?:now|again|there|on\s+the\s+(?:page|form)))?$",
                           re.I)

    def _form_question(self, text: str) -> str | None:
        """'what did you put in the email field?', "what's in the name box": answered from the page in front (the
        field's value as it is now). None when it isn't such a question or the page has no field of that name."""
        t = strip_wake(text or "").strip().rstrip("?.!").strip()
        lead = r"^(?:(?:so|and|ok(?:ay)?|wait|sorry|hey|now)[\s,]+)*"
        whole = re.match(lead + r"(?:read\s+(?:me\s+)?(?:back\s+)?(?:the|this|that)\s+form(?:\s+back)?(?:\s+to\s+me)?|"
                         r"what(?:'s|\s+is|\s+have\s+you\s+put)\s+(?:in\s+)?(?:the|this|that)\s+form(?:\s+so\s+far|\s+now)?|"
                         r"what\s+did\s+you\s+(?:fill\s+in|put\s+in|enter|type)(?:\s+(?:on|in)\s+(?:the|this|that)\s+form)?)$",
                         t, re.I)
        empty = re.match(lead + r"(?:what(?:'s|\s+is|\s+are)\s+(?:still\s+)?(?:empty|blank|missing|left(?:\s+to\s+fill(?:\s+in)?)?)|"
                         r"which\s+fields?\s+(?:are|is)\s+(?:still\s+)?(?:empty|blank|missing|left)|"
                         r"what\s+(?:else\s+)?(?:fields?\s+)?(?:is|are|do\s+(?:you|i|we))\s+(?:still\s+)?(?:need|needed|missing))"
                         r"(?:\s+(?:on|in)\s+(?:the|this|that)\s+form)?$", t, re.I)
        if whole or empty:
            values = self._page_values() or {}
            if not values:
                return None
            if empty:
                left = [lab for lab, v in values.items() if not str(v or "").strip()]
                if not left:
                    return "Every field is filled in."
                return ("The " + (left[0] if len(left) == 1 else ", ".join(left[:-1]) + " and " + left[-1]) +
                        (" field is" if len(left) == 1 else " fields are") + " still empty.")
            parts = [f"{lab}: {str(v).strip()}" if str(v or "").strip() else f"{lab}: empty" for lab, v in values.items()]
            return "The form has " + "; ".join(parts) + "."
        m = self._FORM_ASK.match(t)
        if not m:
            return None
        said = [w for w in re.findall(r"[a-z0-9]+", m.group("f").lower()) if w not in ("the", "my", "your")]
        if not said:
            return None
        values = self._page_values() or {}
        if not values:
            return None
        words = lambda lab: re.findall(r"[a-z0-9]+", lab.lower())   # noqa: E731
        hits = [lab for lab in values if words(lab) == said] or \
            [lab for lab in values if all(w in words(lab) for w in said)]
        if len(hits) != 1:
            return None
        lab, val = hits[0], str(values[hits[0]] or "").strip()
        return f"The {lab} field has {val}." if val else f"The {lab} field is empty."

    def _clarify_question(self, text: str):
        """One question for a request that leaves out or doubles the one thing it needs (agent/clarify.py)."""
        from voxos.agent import clarify
        from voxos.executors.apps import ALIASES, resolve_app
        t = text.strip()
        q = clarify.vague_reference(t, self.context)
        if q is not None and q.question.startswith("What should I send") and self._mail_drafts():
            q = None                # a draft open in Mail: "send it" is that draft
        if q is not None:
            return q
        opened = [str((a.args or {}).get("name") or "") for a in (getattr(self.context, "turn_actions", None) or
                                                                   getattr(self.context, "last_actions", None) or [])
                  if a.tool == "open_app" and (a.args or {}).get("name")]
        q = clarify.level_choice(t) or clarify.opposite_modes(t) or clarify.the_usual(t) or clarify.no_recipient(t) or \
            clarify.group_addressee(t, self._contacts(), self._chats(t)) or clarify.rename_bare(t, self.context) or \
            clarify.recipient_or(t, self._contacts()) or clarify.which_just_opened(t, opened)
        if q is not None:
            return q
        if re.match(r"^\W*(?:\w+\W+){0,6}?(?:open|launch|start|pull|bring|switch|use|fire)\b", t, re.I):
            installed = self._installed()
            q = clarify.app_choice(t, installed, resolve_app) or clarify.app_name_choice(t, installed, ALIASES)
            if q is not None:
                return q
        if re.search(r"\b(?:some|few|couple|several|bunch|handful|number\s+of)\b", t, re.I):
            tabs = []
            if re.search(r"\btabs?\b", t, re.I):
                lister = getattr(getattr(self.registry, "backend", None), "list_tabs", None)
                try:
                    tabs = self._tab_labels([x for x in (lister() if lister else []) or [] if isinstance(x, dict)])
                except Exception:
                    tabs = []
            q = clarify.unclear_quantity(t, tabs)
            if q is not None:
                return q
        if re.match(r"^\W*(?:\w+\W+){0,4}?(?:reply|respond|answer|write\s+back)\b", t, re.I) and \
                not any(e.kind == "person" for e in getattr(self.context, "entities", []) or []):
            b = getattr(self.registry, "backend", None)
            try:
                inbox = [m for m in (b.mail_messages() or []) if isinstance(m, dict)]
            except Exception:
                inbox = []
            q = clarify.reply_which(t, inbox, selected=bool(getattr(self.context, "history", None)))
            if q is not None:
                return q
        return None

    def _project_unsaid(self, text: str) -> tuple[str, list[str]] | None:
        """'start claude in my project', 'open my repo in a terminal' with several known projects and none of them
        named: (the words that stand for it, the projects) for one question. A project the conversation is already
        about ('the project' right after one was used) is that one, not a question."""
        m = re.search(r"\b(?P<det>my|the|our|this|that)\s+(?:project|repo|repository|codebase)\b", text or "", re.I)
        known = [f.rstrip("/") for f in getattr(self.context, "known_folders", []) or []]
        if len(known) < 2:
            return None
        tests = re.match(r"^(?:run|do)\s+(?:the|my|all\s+the|our)\s+(?:unit\s+)?(?:tests?|test\s+suite)[.!?]*$",
                         (text or "").strip(), re.I)
        if tests and not self.context.last("folder"):
            # "run the tests" with no project said or being talked about: in which one (then "... in the X project")
            return text.strip().rstrip(".!?"), known
        if not m:
            return None
        # a folder for something to happen in, not words in a message or a note ("text sam I finished my project")
        if not re.search(r"\b(?:claude|cloud|terminal|shell|iterm|finder|vs\s?code|cursor|editor|xcode|cd)\b|"
                         r"^(?:(?:please|can you|could you|now|and|then)[\s,]+)*(?:open|run|launch)\s+" + re.escape(m.group(0)),
                         text, re.I) or _MESSAGE_VERB.search(text[:m.start()]) or \
                re.search(r"\b(?:note|email|e-mail|mail)\b", text, re.I):
            return None
        if m.group("det").lower() != "my" and self.context.last("folder"):
            return None
        said = set(re.findall(r"[a-z0-9]+", text.lower()))
        tok = lambda p: set(re.findall(r"[a-z0-9]+", os.path.basename(p).lower())) - _PLACE_WORDS  # noqa: E731
        if any(tok(k) and tok(k) <= said for k in known) or re.search(r"(?:^|\s)[~/][\w./-]+", text):
            return None
        return m.group(0), known

    def _several_fit(self, action: Action, text: str, steps: list[StepResult]) -> list[str]:
        """The files an open_file the guards held back could mean, when several fit what the user said equally well:
        the hits of this turn's search that nothing said tells apart, or the files in a folder opened for a file
        ('open my thesis chapter' -> thesis/chapter1.md, chapter2.md, chapter3.md). [] when it isn't that."""
        if self._ambiguous_pick(action, text, steps):
            hits = next((s.output for s in reversed(steps) if s.action.tool == "find_files" and s.ok
                         and isinstance(s.output, list)), None) or []
            return [h for h in hits if isinstance(h, str)][:6]
        if not self._folder_for_file(action, text):
            return []
        folder = str((action.args or {}).get("path") or "").rstrip("/")
        try:
            folder = self.registry.backend.resolve_dir(folder) or folder
        except Exception:
            return []
        folder = str(folder).rstrip("/")
        inside = set(_pieces(folder))
        words = [w for w in _pieces(text) if w not in inside and w not in _NOT_A_NAME and len(w) >= 3]
        words = list(dict.fromkeys(w[:-1] if w.endswith("s") and len(w) > 3 else w for w in words))
        if not words:
            return []
        found: dict[str, int] = {}
        for w in words:
            try:
                hits = list(self.registry.backend.find_files(w))
            except Exception:
                continue
            for h in hits:
                if h.startswith(folder + "/") and w in os.path.basename(h).lower():
                    found[h] = found.get(h, 0) + 1
        if not found:
            return []
        best = max(found.values())
        top = sorted(h for h, n in found.items() if n == best)
        if len(top) == 1:
            return top          # one file fits: it is the one meant (asked about only if it's one of several)
        return top[:6]

    def _ask_which(self, action: Action, options: list[str], steps: list[StepResult]) -> StepResult:
        """One question naming the options; the one the user picks is opened. One option: opened without asking.
        No answer or "never mind": nothing is opened and the turn ends there."""
        if len(options) == 1:
            return self._execute(Action("open_file", {"path": options[0]}, why=action.why, id=action.id))
        names = option_names(options)
        listed = ", ".join(names[:-1]) + " or " + names[-1]
        ask = self._execute(Action("ask_user", {"question": f"Which one: {listed}?"},
                                   why="several files fit and the user didn't say which"))
        answer = str(ask.output or "").strip() if ask.ok else ""
        if not answer or _declines(answer) or is_cancel_phrase(answer):
            self._unsent = "Okay, I didn't open any of them."
            if any(s.action.tool == "find_files" for s in steps):
                # "find my receipt and open it": what the search found is said as well
                self._unsent = f"Found {', '.join(names[:-1])} and {names[-1]}. I didn't open any of them."
            if not answer:
                self._ask_later(options, lambda j: Action("open_file", {"path": options[j]}, why="the one picked"))
            return ask
        steps.append(ask)
        self._emit("step", ask)
        k = pick_option(answer, options)
        if k is None:
            return StepResult(action, False, error=f"open_file: the user answered {answer!r} to which of "
                                                   f"{', '.join(names)}; open the one they named")
        return self._execute(Action("open_file", {"path": options[k]}, why=f"the one the user picked: {answer}"))

    def _folder_named(self, name: str) -> str | None:
        """The known folder these words name (agent/terminal.known_folder), or None."""
        from voxos.agent.terminal import known_folder
        rules = self.planners.get("rules") if isinstance(getattr(self, "planners", None), dict) else None
        try:
            folders = list(getattr(rules, "folders", None) or []) or list(getattr(self.context, "known_folders", []) or [])
        except Exception:
            folders = []
        return known_folder(name, folders)

    def _tab_named(self, name: str) -> bool:
        """An open tab the name fits ("github" for github.com/acme/api). False when the tabs can't be listed."""
        lister = getattr(getattr(self.registry, "backend", None), "list_tabs", None)
        if lister is None or not tab_words(name):
            return False
        try:
            tabs = [t for t in lister() or [] if isinstance(t, dict)]
        except Exception:
            return False
        return any(tab_matches(name, str(t.get("url") or ""), str(t.get("title") or "")) for t in tabs)

    def _tabs_that_fit(self, action: Action) -> list[dict]:
        """The open tabs a switch_tab / close_tab by name could mean, when more than one fits ("the github tab" with
        two GitHub pages open), one per address. [] when it names one, a position, or the tabs can't be listed."""
        if action.tool not in ("switch_tab", "close_tab"):
            return []
        query = str((action.args or {}).get("query") or "").strip()
        if not query or tab_position(query) is not None or not tab_words(query):
            return []
        lister = getattr(getattr(self.registry, "backend", None), "list_tabs", None)
        if lister is None:
            return []
        try:
            tabs = [t for t in lister() or [] if isinstance(t, dict)]
        except Exception:
            return []
        if any(str(t.get("url") or "").strip() == query for t in tabs):
            return []                    # the tab's own address: the one picked
        fit: dict[str, dict] = {}
        for t in tabs:
            url = str(t.get("url") or "").strip()
            if url and url not in fit and tab_matches(query, url, str(t.get("title") or "")):
                fit[url] = t
        return list(fit.values())[:6] if len(fit) >= 2 else []

    _tab_labels = staticmethod(_tab_labels)

    def _ask_which_tab(self, action: Action, tabs: list[dict], steps: list[StepResult]) -> StepResult:
        """One question naming the tabs that fit, then the same step on the one picked (by its address). No answer
        or "never mind": no tab is switched to or closed, and the turn ends there."""
        labels = self._tab_labels(tabs)
        listed = ", ".join(labels[:-1]) + " or " + labels[-1]
        ask = self._execute(Action("ask_user", {"question": f"Which one: {listed}?"},
                                   why="several tabs fit and the user didn't say which"))
        answer = str(ask.output or "").strip() if ask.ok else ""
        if not answer or _declines(answer) or is_cancel_phrase(answer):
            self._unsent = ("Okay, I didn't close any of them." if action.tool == "close_tab"
                            else "Okay, I left the tabs as they are.")
            if not answer:
                def tab(j: int) -> Action:
                    g = {**(action.args or {}), "query": str(tabs[j].get("url") or "")}
                    if action.tool == "close_tab" and tabs[j].get("browser"):
                        g["app"] = tabs[j]["browser"]
                    return Action(action.tool, g, why="the tab picked")
                self._ask_later(labels, tab, paths=False)
            return ask
        steps.append(ask)
        self._emit("step", ask)
        k = pick_option(answer, labels, paths=False)
        if k is None:
            return StepResult(action, False, error=f"{action.tool}: the user answered {answer!r} to which of "
                                                   f"{'; '.join(labels)}; use the one they named")
        args = {**(action.args or {}), "query": str(tabs[k].get("url") or "")}
        if action.tool == "close_tab" and tabs[k].get("browser"):
            args["app"] = tabs[k]["browser"]
        return self._execute(Action(action.tool, args, why=f"the tab the user picked: {answer}", id=action.id))

    def _ask_which_label(self, failed: StepResult, steps: list[StepResult]) -> StepResult | None:
        """A click / set_field / set_toggle refused because several things on screen fit the words ("2 things on
        the page match 'h100 index': H100 SXM5 index; H100 PCIe index"): one question naming them, then the same
        step on the label picked. None when the error isn't that, or the labels don't tell them apart."""
        a = failed.action
        if a.tool not in ("click", "click_text", "set_field", "set_toggle"):
            return None
        err = failed.error or ""
        m = _SEVERAL_LABELS.search(err)
        if m:
            labels = [x or y for x, y in re.findall(r"'([^']+)'|\"([^\"]+)\"", m.group("opts"))]
        else:
            m = _SEVERAL_ON_PAGE.search(err)
            labels = [x.strip() for x in m.group("opts").split("; ")] if m else []
        labels = list(dict.fromkeys(x for x in labels if x))[:6]
        if len(labels) < 2 or len({x.lower() for x in labels}) < len(labels):
            return None
        key = {"click": "path", "set_field": "path", "click_text": "target", "set_toggle": "label"}[a.tool]
        if (a.args or {}).get(key) is None or re.fullmatch(r"\d+(?:/\d+)*", str(a.args.get(key))):
            return None
        steps.append(failed)
        self._emit("step", failed)
        listed = ", ".join(labels[:-1]) + " or " + labels[-1]
        ask = self._execute(Action("ask_user", {"question": f"Which one: {listed}?"},
                                   why="several things fit and the user didn't say which"))
        answer = str(ask.output or "").strip() if ask.ok else ""
        if not answer or _declines(answer) or is_cancel_phrase(answer):
            self._unsent = {"set_field": "Okay, I didn't fill in any of them.",
                            "set_toggle": "Okay, I didn't change any of them."}.get(a.tool,
                                                                                    "Okay, I didn't click any of them.")
            return ask
        steps.append(ask)
        self._emit("step", ask)
        k = pick_option(answer, labels, paths=False)
        if k is None:
            return StepResult(a, False, error=f"{a.tool}: the user answered {answer!r} to which of "
                                              f"{'; '.join(labels)}; use the one they named")
        pick = labels[k].removesuffix("...").strip()
        return self._execute(Action(a.tool, {**a.args, key: pick}, why=f"the one the user picked: {answer}",
                                    id=a.id))

    def _named_that_fit(self, action: Action):
        """A note or an email said by its words. One note has them all (no title is the words exactly): the step on
        that note (an Action). Several notes or emails fit: (kind, labels, values, arg) for one question. Else None."""
        from voxos.executors.named import email_labels, emails_that_fit, notes_that_fit
        backend = getattr(self.registry, "backend", None)
        args = action.args or {}
        if action.tool in ("add_to_note", "rename_note"):
            title = str(args.get("title") or "").strip()
            lister = getattr(backend, "note_titles", None)
            if not title or lister is None:
                return None
            try:
                titles = [str(t) for t in lister() or []]
            except Exception:
                return None
            exact, fit = notes_that_fit(title, titles)
            if exact is not None:       # "the packing list": the Packing list note, by its own name
                return None if exact == title else Action(action.tool, {**args, "title": exact}, why=action.why,
                                                          id=action.id)
            if len(fit) == 1:
                return Action(action.tool, {**args, "title": fit[0]}, why=action.why, id=action.id)
            if not fit and action.tool == "add_to_note" and titles:
                # "add eggs to my shopping note" and no note has those words: which note it goes in (or a new one)
                kept = list(dict.fromkeys(t.strip() for t in titles if t.strip()))[-6:]
                return ("note-none", kept, kept, "title") if kept else None
            return ("note", fit[:6], fit[:6], "title") if len(fit) >= 2 else None
        if action.tool == "show_email":
            query = str(args.get("query") or "").strip()
            lister = getattr(backend, "mail_messages", None)
            if not query or query.lower().startswith("id:") or lister is None:
                return None
            try:
                hits = emails_that_fit(query, [m for m in lister() or [] if isinstance(m, dict)])
            except Exception:
                return None
            if len(hits) < 2:
                return None
            hits = hits[:6]
            return ("email", email_labels(hits), [f"id:{m.get('id')}" for m in hits], "query")
        return None

    def _ask_which_named(self, action: Action, kind: str, labels: list[str], values: list[str], arg: str,
                         steps: list[StepResult]) -> StepResult:
        """One question naming the notes / emails that fit, then the same step on the one picked. No answer or
        "never mind": nothing is changed, and the turn ends there."""
        def q(x: str) -> str:
            return f'"{x}"' if kind == "note" else x
        none_fit = kind == "note-none"
        kind = "note" if none_fit else kind
        said = str((action.args or {}).get(arg) or "").strip()
        if none_fit:
            listed = ", ".join(map(q, labels)) + ", or a new note"
            question = f'There\'s no note called "{said}". Which one: {listed}?'
        else:
            listed = ", ".join(map(q, labels[:-1])) + " or " + q(labels[-1])
            question = f"Which one: {listed}?"
        ask = self._execute(Action("ask_user", {"question": question},
                                   why=f"no note has the words said" if none_fit else
                                   f"several {kind}s fit and the user didn't say which"))
        answer = str(ask.output or "").strip() if ask.ok else ""
        if not answer or _declines(answer) or is_cancel_phrase(answer):
            self._unsent = ("Okay, I left the notes as they are." if kind == "note"
                            else "Okay, I didn't pick any of the emails.")
            if not answer:
                self._ask_later(labels, lambda j: Action(action.tool, {**(action.args or {}), arg: values[j]},
                                                         why="the one picked"), paths=False)
            return ask
        steps.append(ask)
        self._emit("step", ask)
        k = pick_option(answer, labels, paths=False)
        if none_fit and re.search(r"\b(?:new|make|create|start)\b", answer, re.I):     # "a new one", "just make it"
            return self._execute(Action("create_note", {"title": said, "body": str((action.args or {}).get("text") or "")},
                                        why=f"a new note, as the user answered: {answer}", id=action.id))
        if k is None:
            return StepResult(action, False, error=f"{action.tool}: the user answered {answer!r} to which of "
                                                   f"{'; '.join(labels)}; use the one they named")
        return self._execute(Action(action.tool, {**(action.args or {}), arg: values[k]},
                                    why=f"the {kind} the user picked: {answer}", id=action.id))
