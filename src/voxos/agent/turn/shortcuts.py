"""The second stage of a turn (Agent._shortcut): requests answered or split before any planner is asked, tried in order.
A form on the page, "again", a condition (D53), who a message is for, one clarifying question, what was just listed
or read, data flows, several messages, a message then the rest, parts done one after another, literal steps."""

from __future__ import annotations

import os
import re
from voxos.agent.compose import page_and_rest, split_compose, web_form_steps
from voxos.agent.followup import followup, strip_lead as _strip_lead
from voxos.agent.literal import clipboard_flow, page_read_steps
from voxos.agent.messaging import same_message, several_messages, split_after_dictation, split_message, trailing_request
from voxos.agent.reply import make_reply
from voxos.agent.turn.common import CancelToken, _EMAIL_WORD, _bare_request, _declines, is_cancel_phrase
from voxos.agent.turn.corrections import _CORRECTION, apply_correction
from voxos.agent.turn.flowtext import _REFERS_BACK
from voxos.agent.turn.options import pick_option
from voxos.agent.turn.patterns import _EMBEDDED_Q, _NAMES_ON_PAGE, _READ_REF
from voxos.agent.turn.rewrite import _number_said, _refer_split, terminal_cd
from voxos.core.types import Action, Plan, Transcript, TurnResult
from voxos.nlu.normalize import looks_like_request
from voxos.voice.stt import join_spelled
from voxos.voice.wake import strip_wake


# "..., go to docs.python.org and bookmark it": a page opened, then a shortcut for what is now in front
_THEN_SHORTCUT = re.compile(r"^(?P<a>(?:.*?\b)?(?:go\s+to|open|pull\s+up|load|bring\s+up)\s+\S.*?)\s*(?:,\s*(?:and\s+)?(?:then\s+)?|"
                            r"\s+and\s+(?:then\s+)?|\s+then\s+)(?P<b>(?:bookmark|save|print|reload|refresh|zoom)\b[\w ]*?)"
                            r"\s*[.!]*$", re.I)


_THEN_NOTE_IT = re.compile(r"^(?P<a>\S.+?)\s*(?:,\s*(?:and\s+)?(?:then\s+)?|\s+and\s+(?:then\s+)?|\s+then\s+)"
                           r"(?P<b>(?:make|create|start|write|save|put|keep|note)\b.+)$", re.I)


_THEN_MKDIR = re.compile(r"^(?P<a>\S.+?)\s*(?:,\s*(?:and\s+)?(?:then\s+)?|\s+and\s+(?:then\s+)?|\s+then\s+)"
                         r"(?P<b>(?:make|create|add)\s+(?:a\s+)?(?:new\s+)?(?:empty\s+)?folder\s+(?:called|named)\s+"
                         r"[\w.' -]+?)\s*[.!]*$", re.I)


# "open youtube in one tab and google otters in another": each part a page of its own
_ONE_TAB_ANOTHER = re.compile(r"^(?P<a>\S.+?)\s+in\s+(?:one|a|the\s+first)\s+tab\s*,?\s+(?:and\s+(?:then\s+)?|then\s+)"
                              r"(?P<b>\S.+?)\s+in\s+(?:another|a\s+second|the\s+other|a\s+different|a\s+new|"
                              r"the\s+second|the\s+next)(?:\s+(?:one|tab))?\s*[.!]*$", re.I)


# "open a terminal in thesis and count the lines in chapter1.md": a terminal in a folder, then a request of its own
_TERMINAL_IN_AND = re.compile(
    r"^(?P<a>(?:open|start|launch|bring\s+up|pop\s+open|fire\s+up|get)\s+(?:up\s+)?(?:me\s+)?(?:a|the|another)?\s*"
    r"(?:new\s+)?(?:terminal|shell)(?:\s+window)?\s+(?:in|at|inside|for|into)\s+(?:my\s+|the\s+|our\s+)?(?P<f>[\w.-]+)"
    r"(?:\s+(?:folder|project|repo|directory))?)\s*,?\s+(?:and\s+then|and|then)\s+(?P<b>\S.+)$", re.I)


# what goes into that terminal itself ("... and run ls", "... and type npm test"): the terminal path keeps it whole
_TERMINAL_TYPED = re.compile(r"^(?:run|type|execute|exec|do|cd|enter|start|launch|go\s+to|switch\s+to|in\s+it)\b", re.I)


_NO_LEVEL = re.compile(r"^(?:(?:please|can you|could you|hey|ok(?:ay)?|um+|uh+)[\s,]+)*(?:set|change|adjust|put|tweak|modify)\s+"
                       r"(?:the\s+|my\s+)?(?:screen\s+|display\s+|mac'?s\s+)?(?P<what>volume|sound|brightness)(?:\s+level)?"
                       r"(?:\s+(?:to|at))?(?:[\s,.]+(?:u+h+|u+m+|e+r+m*|hmm+|like))*(?:\s+(?:for\s+me|please))?[\s,.!?]*$", re.I)


# "now ...", "and then ...", "alright so ...": talk before a request (agent/followup.py strip_lead takes it off)
_TALK_LEAD = re.compile(r"^(?:now|and|then|also|next|alright|all\s+right|so|plus)\b", re.I)


# "go back", "go back a page", "go back to the last page", "go forward": the way back, with nothing else named
_BARE_BACK = re.compile(r"^(?:(?:ok(?:ay)?|now|and|um+|uh+|please|can\s+you|could\s+you)[\s,]+)*go\s+(?:back|forward)"
                        r"(?:\s+(?:a|one)\s+page|\s+to\s+the\s+(?:last|previous|other)\s+page|\s+a\s+step)?"
                        r"(?:\s+please)?[\s.!]*$", re.I)


# "summarize report.pdf in my documents", "give me a summary of notes.txt": the file read (the reply keeps it short)
_SUMMARIZE_FILE = re.compile(r"^(?:(?:can|could)\s+you\s+|please\s+)?(?:summari[sz]e|sum\s+up|give\s+me\s+(?:a\s+|the\s+)?"
                             r"(?:summary|gist|rundown)\s+of|tl;?dr|skim)\s+(?P<f>(?:the\s+|my\s+)?[\w .-]*?\w\.[a-z0-9]{1,5}"
                             r"(?:\s+(?:in|on|from)\s+(?:my\s+|the\s+)?[\w -]+?)?)(?:\s+for\s+me)?\s*[?.!]*$", re.I)


# "text ines, no wait, text kofi ...": a message request said again after a correction
_MESSAGE_AGAIN = re.compile(r"^(?:text|txt|message|tell|ask|e-?mail|send\s+(?:a\s+)?(?:text|message))\s+\w", re.I)


class ShortcutsMixin:
    """Mixed into Agent (agent/loop.py); see the module docstring."""

    def _shortcut(self, tr: Transcript, text: str, t0: float, token: CancelToken,
                  timings: dict) -> tuple[str, list | None, TurnResult | None]:
        """Requests answered or split before any planner: a form on the page, "again", conditionals, who a message
        is for, one clarifying question, what was just listed or read, data flows, several messages, parts done
        one after another, literal steps. Returns the text, the literal steps (or None), and the TurnResult when
        the turn ended here."""
        # with a form on the page in front, words that fill it are for it ("tell them my order never came, I'm Zoe
        # Hart, zoe@hart.net" is the contact form's message, not a text to "them")
        if text:
            from_file = self._form_from_file(tr, text, t0, token, timings)
            if from_file is not None:
                # "fill in the signup form at gym.example/join with my details from profile.txt": the file read, its
                # "Label: value" lines put in the form's fields by label, sent only when that was said
                return text, None, from_file
        # the chat page and the contacts are passed, not found through page_labels.__self__ (worker 71)
        forced = web_form_steps(text, self._page_labels, self._page_buttons, self._chat_page, self._contacts) \
            if text and self._page_labels() else None
        if text and forced is None:
            from voxos.agent.everyday import again_steps
            # "next song" / "and another one", "add bread to my list" / "actually cross it off": the request just
            # done, again or taken back (before corrections and follow-ups read the words another way)
            forced = again_steps(text, list(getattr(self.context, "turn_actions", None) or []))
        if text and forced is None:
            cond = self._conditional(tr, text, t0, timings)
            if isinstance(cond, TurnResult):
                return text, None, cond         # "if bluetooth is on, turn it off" with it off: said, nothing done
            if cond:
                text = cond         # the branch that applies, as a request of its own (D53)
            else:
                from voxos.agent.conditional import condition_said
                said = condition_said(text)
                if said:
                    # "open spotify and if it's quiet turn it up to sixty": a condition VoxOS can't check here. The
                    # rules never do a part of it unconditionally (they turned the volume up, Spotify never opened):
                    # the LLM planners take the whole request, or it is said that it wasn't done (D53, D111)
                    self._cond_unchecked = said
                    return text, None, None
        if text and forced is None:
            across = self._same_other_way(tr, text, t0, timings, token)
            if across is not None:
                # "text him the same thing" after an email, "email it to her too" after a text
                return text, None, across
        if text and forced is None:
            who = self._pronoun_recipient(text)
            if who is False:
                return text, None, self._finish(tr, None, [], [], "Okay.", False, t0, timings)
            if who:
                text = who
        if text and forced is None:
            unknown = self._unknown_addressee(text)
            if unknown is not None:
                name, at = unknown
                answer = self.ask(f"I don't have an email address for {name}. What is it?") if self.ask else None
                addr = _EMAIL_WORD.search(str(answer or ""))
                if not addr:
                    # "email zoe about the trip" with no Zoe in the contacts: said plainly, nothing written
                    return text, None, self._finish(tr, None, [], [], f"Sorry, I didn't email {name}: there's no contact called "
                                        f"{name}, so I don't have an address.", False, t0, timings)
                text = text[:at[0]] + addr.group(0) + text[at[1]:]
        if text and forced is None and self.ask is not None:
            unknown = self._unknown_texted(text)
            if unknown is not None:
                name, at = unknown
                answer = self._asked(f"{name} isn't in your contacts. What's their number?", "no contact of that name")
                number = _number_said(str(answer or "")) if answer and not _declines(answer) and \
                    not is_cancel_phrase(answer) else None
                if not number:
                    # "text maria I'm on my way" with no Maria: said plainly, nothing sent
                    return text, None, self._finish(tr, None, [], [],
                                        f"Okay, I didn't text {name}: there's no contact called {name}.", False, t0,
                                        timings)
                text = text[:at[0]] + number + text[at[1]:]
        if text and forced is None and self.ask is not None:
            m = _NO_LEVEL.match(text.strip())
            if m:
                # "set the volume": to what? One question, then the request with the answer in it
                noun = m.group("what").lower()
                try:
                    answer = self.ask(f"What should I set the {noun} to?")
                except Exception:
                    answer = None
                if not answer or _declines(answer) or is_cancel_phrase(answer):
                    return text, None, self._finish(tr, None, [], [], "Okay.", False, t0, timings)
                level = re.sub(r"^(?:to\s+|set it to\s+|make it\s+|it's\s+)", "", strip_wake(answer).strip().rstrip(".!"),
                               flags=re.I)
                text = f"set the {noun} to {level}"
        if text and forced is None and self.ask is not None:
            which = self._project_unsaid(text)
            if which is not None:
                # "start claude in my project" with several projects: which one, then the request with it named
                said, options = which
                names = [os.path.basename(o) for o in options]
                listed = ", ".join(names[:5][:-1]) + " or " + names[:5][-1]
                answer = self._asked(f"Which project: {listed}?", "several projects fit and none was said")
                k = pick_option(str(answer or ""), options) if answer and not _declines(answer) and \
                    not is_cancel_phrase(answer) else None
                if k is None:
                    if not answer:
                        before = text
                        self._ask_later(options, lambda j: before.replace(said, f"the {names[j]} project", 1)
                                        if said != before.strip().rstrip(".!?")
                                        else f"{said} in the {names[j]} project")
                    return text, None, self._finish(tr, None, [], [], "Okay, I didn't pick a project.", False, t0, timings)
                text = text.replace(said, f"the {names[k]} project", 1) if said != text.strip().rstrip(".!?") \
                    else f"{said} in the {names[k]} project"
        if text and forced is None and self.ask is not None:
            q = self._clarify_question(text)
            if q is not None:
                # "fix it" with nothing before, "set the volume to twenty or thirty", "open studio" with two such apps,
                # "text mom the usual", "send a text saying ...", "close a few tabs": one question, not a guess
                answer = self._asked(q.question, q.why)
                then = q.resume(str(answer)) if answer and not _declines(answer) and not is_cancel_phrase(answer) \
                    else None
                if not then:
                    return text, None, self._finish(tr, None, [], [], q.none, False, t0, timings)
                text = then
        if text and forced is None:
            said = self._about_what_was_said(text)
            if said is not None:
                # "what time did he say" after an email was read, "what did I just send her": answered from it
                return text, None, self._finish(tr, None, [], [], said, True, t0, timings)
        if text and forced is None:
            said = self._how_many_open(text) or self._notes_listed(text)
            if said is not None:
                # "how many tabs are open", "how many notes do I have": counted, and said; "what notes do I have":
                # their titles, in order (what "the second one" means next)
                return text, None, self._finish(tr, None, [], [], said, True, t0, timings)
            nth = self._NTH_NOTE.match(text.strip().rstrip(".!"))
            listed = getattr(self.context, "listed_notes", None)
            if nth and listed and listed[0] == len(getattr(self.context, "history", None) or []) - 1:
                # "add call the vet to the second one" right after the notes were listed: that note
                k = {"first": 0, "second": 1, "third": 2, "fourth": 3, "fifth": 4, "last": -1}[nth.group("n").lower()]
                titles = listed[1]
                if -len(titles) <= k < len(titles):
                    text = f"add {nth.group('x').strip()} to my {titles[k]} note"
        if text and forced is None:
            after = self._after_list_or_read(tr, text, t0, timings)
            if after is not None:
                # "how many were there", "who sent that", "copy that", "save that as a note", "close the other
                # tabs", "check my email" then "open the second one": from what was just listed, read or open
                return text, None, after
        if text and forced is None:
            said = self._form_question(text)
            if said is not None:
                # "what did you put in the email field?": the field's value on the page in front, read
                return text, None, self._finish(tr, None, [], [], said, True, t0, timings)
        if text:
            text = self._correct_last(text)
        if text and forced is None:
            text = self._voxos_refs(text)
            m = _SUMMARIZE_FILE.match(text.strip())
            if m:
                text = f"read me {m.group('f')}"    # "summarize report.pdf in my documents": read out (cut short)
        if text and forced is None and _BARE_BACK.match(text.strip()) and not list(getattr(self.context, "history", None) or []) \
                and not getattr(self.context, "entities", None):
            # "go back" as the first thing said: the Back of the browser in front (it says when there is no page to
            # go back to), else there is nothing VoxOS did or knows of to go back to; never a tab or app guessed
            from voxos.agent.browser import BROWSER_APPS
            try:
                front = self.registry.backend.frontmost_app()
            except Exception:
                front = None
            if front in BROWSER_APPS:
                fwd = bool(re.search(r"\bforward\b", text, re.I))
                act = Action("browser_nav", {"action": "forward" if fwd else "back", "app": front}, why=text)
                plan = Plan([act], "rules", text, notes="the browser in front")
                self._emit("plan", plan)
                st = self._execute(act)
                self._emit("step", st)
                reply = make_reply([st]) if st.ok else f"There's no page to go {'forward' if fwd else 'back'} to in {front}."
                return text, None, self._finish(tr, None, [plan], [st], reply, st.ok, t0, timings)
            return text, None, self._finish(tr, None, [], [], "There's nothing to go back to yet.", False, t0, timings)
        if text and forced is None:
            # "add sunscreen to it", "and a phone charger", "quit the first one": the follow-up with the thing it is
            # about put in (agent/followup.py)
            text = followup(text, self.context, self._contacts()) or text
            other = self._other_note(text)
            if other:
                text = other
                if self.guard is not None:
                    self.guard.start_turn(text)     # "and the other one?" is a read, like "read me my home note"
            bare = _strip_lead(text)
            if bare and bare != text.strip() and _TALK_LEAD.match(text.strip()) and looks_like_request(bare):
                # "now open todo.txt in documents", "and then quit slack": the talk before a request of its own
                # (not a follow-up) isn't part of it; every reader below reads the request as if said alone
                text = bare
        if text and forced is None:
            text = terminal_cd(text, self._folder_named) or text
            tail = re.match(r"^(?P<a>.+?)(?:\s*,\s*(?:and\s+)?then|\s+and\s+then|\s+then)\s+(?P<b>\S.+)$", text.strip(), re.I)
            if tail and clipboard_flow(tail.group("a")) and looks_like_request(tail.group("b")):
                # "paste my clipboard into a note called clip and then open safari": the note's title ends where the
                # next step starts (it was "clip and then open safari", and Safari never opened)
                return text, None, self._run_parts(tr, [tail.group("a"), tail.group("b")], t0, token, timings)
            text = clipboard_flow(text) or text     # "paste my clipboard into a note called x": read, then pass on
            tabs = _ONE_TAB_ANOTHER.match(text.strip())
            if tabs and looks_like_request(tabs.group("a")):
                # "open youtube in one tab and google otters in another": two pages, the second in a tab of its own
                # (it searched youtube for "otters in another")
                return text, None, self._run_parts(tr, [tabs.group("a"), tabs.group("b") + " in a new tab"], t0, token, timings)
            keyed = _THEN_SHORTCUT.match(text.strip())
            if keyed and looks_like_request(keyed.group("a")):
                from voxos.agent.everyday import shortcut_steps
                if shortcut_steps(keyed.group("b"), "Safari") is not None:
                    # "open safari, go to docs.python.org and bookmark it": the page opened, then its shortcut in
                    # the app now in front (the rules opened the page and dropped "bookmark it")
                    return text, None, self._run_parts(tr, [keyed.group("a"), keyed.group("b")], t0, token, timings)
            noted = _THEN_NOTE_IT.match(text.strip())
            if noted and self._NOTE_IT.match(noted.group("b")) and \
                    page_read_steps(noted.group("a"), "Safari") is not None:
                # "read this recipe and make a note with the ingredients": the page read, then what it says kept
                return text, None, self._run_parts(tr, [noted.group("a"), noted.group("b")], t0, token, timings)
            made = _THEN_MKDIR.match(text.strip())
            if made and re.search(r"\bfinder\b", made.group("a"), re.I) and looks_like_request(made.group("a")):
                # "open finder, go to downloads, and make a new folder called old stuff": Finder sent there first,
                # then the folder made where it is (the rules can't take the folder part whole)
                return text, None, self._run_parts(tr, [made.group("a"), made.group("b")], t0, token, timings)
            term = _TERMINAL_IN_AND.match(text.strip())
            if term and self._folder_named(term.group("f")) and (looks_like_request(term.group("b")) or re.match(
                    r"(?:count|read|show|list|tell|check|print|find|search|email|text|send|copy|move|rename|delete|"
                    r"make|create|write|add|open|close|quit|play|take)\b", term.group("b"), re.I)):
                from voxos.agent.terminal import KNOWN_PROGRAMS
                first_word = term.group("b").split()[0].lower()
                if first_word not in KNOWN_PROGRAMS and not _TERMINAL_TYPED.match(term.group("b")):
                    # "open a terminal in thesis and count the lines in chapter1.md": the terminal, then the request
                    # after it (the rules opened the terminal and dropped the rest); "... and run ls" stays one
                    return text, None, self._run_parts(tr, [term.group("a"), term.group("b")], t0, token, timings)
            flow = self._follow_readme(tr, text, t0, token, timings) or \
                self._follow_text(tr, text, t0, token, timings) or \
                self._terminal_said(tr, text, t0, token, timings) or \
                self._terminal_folder(tr, text, t0, timings) or \
                self._find_then_read(tr, text, t0, token, timings) or self._data_flow(tr, text, t0, token, timings)
            if flow is not None:
                # "read gate.txt and email what it says to priya", "count the lines in chores.txt and text the
                # number to sam": the first part read something, and the second says it on
                return text, None, flow
        if text and forced is None:
            broad = self._broad(tr, text, t0, token, timings)
            if broad is not None:
                # "quit all my apps, no, not chrome", "kill all running processes", "post this on twitter", "text sam
                # when my next meeting is": over many things at once or out in public (agent/broad.py, D31-D33)
                return text, None, broad
        if text and forced is None:
            fix = list(_CORRECTION.finditer(text))
            if fix and _MESSAGE_AGAIN.match(text[fix[-1].end():].strip(" ,.;")) and \
                    _MESSAGE_AGAIN.match(text.strip()):
                # "text ines, no wait, text kofi that ...": the message request said again replaces the first one
                # (Ines got "no wait")
                text = apply_correction(text)
            cut = split_after_dictation(text, self._installed(), self._contacts())
            if cut is not None:
                # "email leo ... saying the check is in the mail, and then open slack": the words of a message end
                # where the next step starts; each part done in order, what one did known to the next
                return text, None, self._run_parts(tr, cut, t0, token, timings)
        if text and forced is None:
            just_sent = any(a.tool == "send_message" for a in (getattr(self.context, "last_actions", None) or []))
            same = same_message(text, getattr(self.context, "last_message", None), self._contacts(), just_sent)
            if same is not None:
                # "send the same to alex", "tell dad too", "and priya": the last message, to them
                return text, None, self._text_someone(tr, text, same, t0, timings)
            two = several_messages(join_spelled(text), self._contacts(), self._chats(text))
            if two is not None:
                # "text mom i landed and text dad i landed too": two messages, one after the other
                results = []
                for part in two:
                    r = self._run(tr, part, t0, token)
                    results.append(r)
                    for s in r.steps:
                        self.context.observe_step(s)
                    if token.cancelled:
                        break
                reply = " ".join(r.spoken_reply for r in results if r.spoken_reply)
                return text, None, self._finish(tr, results[-1].router, [p for r in results for p in r.plans],
                                    [s for r in results for s in r.steps], reply, all(r.success for r in results),
                                    t0, timings)
        found = split_message(join_spelled(text), self._contacts(), self._chats(text)) if text and forced is None else None
        if found is None and text:
            fixed = apply_correction(text)
            if fixed != text:
                text = fixed
                found = split_message(join_spelled(text), self._contacts(), self._chats(text))
        body_said = str(found[1][1] or "").strip() if found is not None else ""
        if found is not None and (found[0] and (_EMBEDDED_Q.match(body_said) or self._CHECK_THEN_IF.match(text.strip()))
                                  or _NAMES_ON_PAGE.fullmatch(body_said) or
                                  (_READ_REF.fullmatch(body_said.rstrip(".!")) and self.context.last_read)):
            # ("look at my calendar and message alex if i'm free tonight": a message only if the check says so; it
            # sent "if i'm free tonight")
            # "check my calendar and text sam when my next meeting is": the message is what the first part finds,
            # not those words; the planner reads it and writes the message (never sent as said)
            found = None
        replied = self._reply_email_for(text, found[1][0], found[1][1]) if found is not None and not found[0] else None
        if replied:
            return text, replied, None      # "reply to tobias saying ..." with only his email address: his email
        if found is not None:
            found = self._recipient_fixed(found)
            after = trailing_request(text, self._installed())
            if after is not None and \
                    split_message(join_spelled(after[0]), self._contacts(), self._chats(text)) is not None:
                # "text Sara I'm on my way and then turn the volume down": the message, then the rest as said
                sent = self._run(tr, after[0], t0, token)
                rest = self._run(tr, after[1], t0, token)
                reply = " ".join(r for r in (sent.spoken_reply, rest.spoken_reply) if r)
                return text, None, self._finish(tr, rest.router, sent.plans + rest.plans, sent.steps + rest.steps, reply,
                                    sent.success and rest.success, t0, timings)
            pre, msg = found
            if not pre:
                return text, None, self._text_someone(tr, text, msg, t0, timings)
            first = self._run(tr, pre, t0, token)           # "open safari and text Arsalan hi": the rest first
            for s in first.steps:
                self.context.observe_step(s)
            if self.guard is not None:
                # "read the message on screen and text alex ok": the first part only read, but the request as a
                # whole sends the user's own words (the message is still confirmed like any other)
                self.guard.declassify(text, "the read was a first part; the message is the user's own words")
            done = [s.action for s in first.steps if s.ok and not s.skipped and
                    s.action.tool not in ("done", "ask_user", "say")]
            if done:
                self.context.last_actions = done
            i = text.find(pre)
            tail = re.sub(r"^[\s,]*(?:(?:and|then)\s+)*", "", text[i + len(pre):] if i >= 0 else "", flags=re.I)
            if not first.success and tail and _REFERS_BACK.search(tail):
                # "go into the photos project ... and run npm start, then text sam it's up": that didn't work, so
                # the message about it isn't sent
                reply = " ".join(r for r in (first.spoken_reply, f"So I didn't {_bare_request(tail.rstrip('.!?'))}.")
                                 if r)
                return text, None, self._finish(tr, first.router, first.plans, first.steps, reply, False, t0, timings)
            fu = followup(tail, self.context, self._contacts()) if tail else None
            # "start a note called gift ideas, then text mom the title of it": the title, now that the note exists
            if not fu and tail and re.search(r"\b(?:the\s+same|same\s+thing)\b", tail, re.I):
                fu = tail       # "... and text jordan the same": the words just sent, now that they have been
            sent = self._run(tr, fu, t0, token) if fu else self._text_someone(tr, text, msg, t0, timings)
            reply = " ".join(r for r in (first.spoken_reply, sent.spoken_reply) if r)
            return text, None, self._finish(tr, first.router, first.plans + sent.plans, first.steps + sent.steps, reply,
                                first.success and sent.success, t0, timings)
        noted = (self._note_from_email(tr, text, t0, timings) or self._email_into_note(tr, text, t0, timings) or
                 self._note_from_page(tr, text, t0, timings)) \
            if text and forced is None else None
        if noted is not None:
            return text, None, noted
        mailed = self._email_note(tr, text, t0, token) if text and forced is None else None
        if mailed is not None:
            return text, None, mailed
        parts = split_compose(text) if text and forced is None else None
        if parts is not None:
            # "open mail, write a new message to bob ... and the body see you at noon, then go to maps": the email
            # field by field (agent/compose.py), and what comes before and after it on its own, in order
            results = [self._run(tr, p, t0, token) for p in parts if p]
            reply = " ".join(r.spoken_reply for r in results if r.spoken_reply)
            return text, None, self._finish(tr, results[-1].router, [p for r in results for p in r.plans],
                                [s for r in results for s in r.steps], reply, all(r.success for r in results),
                                t0, timings)
        if text and forced is None and self.ask is not None and self._draft_in_closed_mail(text):
            # "send the slides email" with Mail closed: its drafts are in Mail, so open it and look there
            opened = self._execute(Action("open_app", {"name": "Mail"}, why="the draft is in Mail"))
            self._emit("step", opened)
            if opened.ok:
                rest = self._run(tr, text, t0, token)
                said = rest.spoken_reply or ""
                reply = said if not said or said.startswith(("Sorry", "Okay")) else make_reply([opened] + rest.steps)
                return text, None, self._finish(tr, rest.router, rest.plans, [opened] + rest.steps, reply,
                                    rest.success, t0, timings)
        referred = _refer_split(text) if text and forced is None else None
        if referred is not None:
            # "turn the volume up and do the same for brightness", "take a screenshot and open it": the first part
            # done, then the part that refers back to it, now that what it refers to exists (it was dropped)
            return text, None, self._run_parts(tr, referred, t0, token, timings)
        literal = forced or (self._literal(text) if text else None)
        pieces = self._literal_chain(text) if text and literal is None and \
            not self._CHECK_THEN_IF.match(text.strip()) else None   # (a message only if a check says so: one request)
        if pieces is not None:
            # "open the lunch email in mail, reply saying sounds good and send it, then open calendar": parts that
            # are each done step by step as said, one after another; what a part did is known to the next
            return text, None, self._run_parts(tr, pieces, t0, token, timings)
        staged = page_and_rest(text) if text and literal is None and pieces is None else None
        if staged is not None:
            # "go to clinic.com/appointment and request an appointment for Sam Ortiz on tuesday": the page as said,
            # then the rest for the page that is in front, read the way it is (its form by its own labels)
            first = self._run(tr, staged[0], t0, token)
            for s in first.steps:
                self.context.observe_step(s)
            if not first.success or token.cancelled:
                return text, None, self._finish(tr, first.router, first.plans, first.steps, first.spoken_reply, False, t0, timings)
            second = self._run(tr, staged[1], t0, token)
            reply = " ".join(r for r in (first.spoken_reply, second.spoken_reply) if r)
            return text, None, self._finish(tr, second.router, first.plans + second.plans, first.steps + second.steps, reply,
                                first.success and second.success, t0, timings)
        return text, literal, None
