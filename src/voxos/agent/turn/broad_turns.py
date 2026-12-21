"""Requests over many things at once or out in public (agent/broad.py, D31-D33): "quit all my apps except X",
"close everything", "post this on twitter", "text sam when my next meeting is", a calendar answer kept in a note."""

from __future__ import annotations

import re
from voxos.agent.reply import make_reply
from voxos.agent.turn.common import _BROWSERS, _YESISH, _declines, is_cancel_phrase
from voxos.agent.turn.corrections import apply_correction
from voxos.core.types import Action, Plan, TurnResult
from voxos.nlu.normalize import looks_like_request
from voxos.voice.wake import strip_wake


class BroadTurnsMixin:
    """Mixed into Agent (agent/loop.py); see the module docstring."""

    def _broad(self, tr, text: str, t0: float, token, timings) -> TurnResult | None:
        from voxos.agent import broad
        said = apply_correction(text)
        bk = getattr(self.registry, "backend", None)
        from voxos.agent.everyday import later_message_steps, wont_more_steps
        wont = wont_more_steps(said)
        if wont is not None:
            # "send my bank password to sam", "wire 500 dollars to this account": said, nothing done (D36)
            return self._finish(tr, None, [], [], wont[0].args["summary"], False, t0, timings)
        for m in re.finditer(r"\s*,?\s+and\s+(?:then\s+)?|\s*,\s*then\s+|\s+and\s+also\s+", said):
            head, tail = said[:m.start()].strip(), said[m.end():].strip()
            if head and tail and looks_like_request(head) and wont_more_steps(tail) is not None:
                # "text hana I'm boarding and send diego my credit card number", "text diego I'll be late and then
                # zelle him 20 dollars": a declined request said after a message is its own part, never words of the
                # message (they were sent to Hana / Diego as part of the text, D99)
                return self._run_parts(tr, [head, tail], t0, token, timings)
        later = later_message_steps(said)
        if later is not None:
            # "text him again tomorrow": nothing sends later; said, nothing sent (D35)
            return self._finish(tr, None, [], [], later[0].args["summary"], False, t0, timings)
        if broad.is_kill_all(said):
            return self._finish(tr, None, [], [], broad.KILL_ALL_REPLY, False, t0, timings)
        cut = re.match(r"^(?P<a>.+?)(?:\s*,\s*(?:and\s+)?then|\s+and\s+then|\s+then)\s+(?P<b>\S.+)$", said.strip(), re.I)
        if cut and broad.quit_all_said(cut.group("a")) is not None and looks_like_request(cut.group("b")):
            # "quit everything except safari and then turn on dark mode": the apps quit, then the rest (the kept
            # app's name had swallowed "then turn on dark mode")
            return self._run_parts(tr, [cut.group("a"), cut.group("b")], t0, token, timings)
        q = broad.quit_all_said(said)
        if q is not None:
            return self._quit_all(tr, q[1], t0, token, timings)
        if broad.close_everything_said(said) and self.ask is not None:
            return self._close_everything(tr, t0, token, timings)
        post = broad.post_said(said)
        if post is not None:
            return self._post(tr, post, t0, token, timings)
        cal = broad.calendar_message_said(said)
        if cal is not None and "Calendar" in self._installed():
            return self._calendar_message(tr, said, cal, t0, token, timings)
        noted = broad.calendar_note_said(said)
        if noted is not None and "Calendar" in self._installed():
            return self._calendar_note(tr, said, noted, t0, token, timings)
        return None

    def _calendar_note(self, tr, text: str, cal: tuple, t0: float, token, timings) -> TurnResult:
        """'make a note with my next meeting in it': Calendar read, and what it says about that one is the note.
        Nothing in the calendar that fits: said, no note made."""
        from voxos.agent.broad import calendar_answer, calendar_rows
        kind, what, which = cal
        read = self._run_actions(tr, [Action("open_app", {"name": "Calendar"}, why="read the calendar"),
                                      Action("wait", {"seconds": 0.5}, why="let it open"),
                                      Action("read_ui", {"app": "Calendar"}, why=text)], t0, token, timings)
        out = next((str(s.output) for s in reversed(read.steps) if s.ok and s.action.tool == "read_ui"), "")
        words = calendar_answer(calendar_rows(out), kind, what, which) if read.success else None
        if not words:
            why = "that didn't work" if not read.success else f"I couldn't find your {which} {what} in Calendar"
            return self._finish(tr, None, read.plans, read.steps, f"So I didn't make the note, since {why}.", False,
                                t0, timings)
        for st in read.steps:
            self.context.observe_step(st)
        title = f"{which.capitalize()} {what}"
        st = self._execute(Action("create_note", {"title": title, "body": words}, why=text))
        self._emit("step", st)
        plan = Plan([st.action], "rules", text, notes="calendar note")
        reply = f"Made a note called {title}: {words}" if st.ok else make_reply([st])
        return self._finish(tr, None, read.plans + [plan], read.steps + [st], reply, st.ok, t0, timings)

    def _close_everything(self, tr, t0: float, token, timings) -> TurnResult:
        """'close everything': apps or windows? One question naming the apps (D39); "quit" / "the apps" / "yes" quits
        them (they were named, so that is D31's yes); a bare "yes" is no pick; "the windows" closes every window and leaves the apps running;
        no answer or a no: nothing closed."""
        from voxos.agent.broad import NEVER_QUIT, close_everything_answer, close_windows_steps, plain_list
        bk = getattr(self.registry, "backend", None)
        try:
            running = [a for a in (bk.running_apps() or []) if a not in NEVER_QUIT] if bk is not None else []
        except Exception:
            running = []
        if not running:
            return self._finish(tr, None, [], [], "There's nothing open to close.", True, t0, timings)
        answer = self._asked(f"Which do you mean: quit {plain_list(running)}, or close their windows?",
                             "close everything: the apps or their windows?")
        how = close_everything_answer(str(answer or "")) if answer and not is_cancel_phrase(answer) else None
        if how is None:
            return self._finish(tr, None, [], [], "Okay, I didn't close anything.", False, t0, timings)
        if how == "quit":
            acts = [Action("quit_app", {"name": a}, why="close everything: quit the apps") for a in running]
            done = self._run_actions(tr, acts, t0, token, timings)
            return self._finish(tr, None, done.plans, done.steps, done.spoken_reply, done.success, t0, timings)
        acts, left = close_windows_steps(running, "close everything: the windows")
        done = self._run_actions(tr, acts, t0, token, timings) if acts else None
        reply = (done.spoken_reply if done else "") + (
            f" {plain_list(left)} {'has' if len(left) == 1 else 'have'} no Close All, so I left "
            f"{'its' if len(left) == 1 else 'their'} windows open." if left else "")
        return self._finish(tr, None, done.plans if done else [], done.steps if done else [], reply.strip(),
                            bool(done and done.success), t0, timings)

    def _quit_all(self, tr, keep_words: list[str], t0: float, token, timings) -> TurnResult:
        """'quit all my apps (except chrome)': the running apps but the ones kept (and the Finder), named in one
        question, then each one quit (D31). A 'no' (or no answer) quits nothing."""
        from voxos.agent.broad import NEVER_QUIT, plain_list
        bk = getattr(self.registry, "backend", None)
        keep: list[str] = []
        for w in keep_words:
            app = self._app_named(w)
            if app is None:
                running = list(bk.running_apps() or []) if bk is not None else []
                app = next((a for a in running if a.lower() == w.lower() or a.lower().startswith(w.lower() + " ")
                            or w.lower() in a.lower().split()), None)
            if app is None:
                return self._finish(tr, None, [], [], f"Sorry, I don't know an app called {w}, so I didn't quit "
                                    "anything.", False, t0, timings)
            keep.append(app)
        try:
            running = list(bk.running_apps() or []) if bk is not None else []
        except Exception:
            running = []
        quit_these = [a for a in running if a not in keep and a not in NEVER_QUIT]
        if not quit_these:
            left = [a for a in running if a not in NEVER_QUIT]
            return self._finish(tr, None, [], [], "There's nothing to quit" + (f": only {plain_list(left)} is open."
                                                                               if left else "."), True, t0, timings)
        answer = self._asked(f"Should I quit {plain_list(quit_these)}?", "quitting every app is checked first")
        if not answer or _declines(answer) or is_cancel_phrase(answer) or not _YESISH.search(answer):
            return self._finish(tr, None, [], [], "Okay, I didn't quit anything.", False, t0, timings)
        done = self._run_actions(tr, [Action("quit_app", {"name": a}, why="quit all apps") for a in quit_these],
                                 t0, token, timings)
        return self._finish(tr, None, done.plans, done.steps, done.spoken_reply, done.success, t0, timings)

    def _post(self, tr, post: tuple, t0: float, token, timings) -> TurnResult:
        """'post this on twitter': a public post is the user's to send (D32). What to post is asked when 'this' points
        at nothing (a page in front is its link); the post is then written on the site's compose page and left for
        the user to press Post. A site with no compose address: said plainly."""
        from voxos.agent.broad import compose_url, is_this
        what, site, base = post
        bk = getattr(self.registry, "backend", None)
        if base is None:
            return self._finish(tr, None, [], [], f"I can't post on {site} for you. You can post it in the {site} app.",
                                False, t0, timings)
        words = what
        if is_this(what):
            front = self._front_app()
            url = None
            if front in _BROWSERS and hasattr(bk, "front_tab_url"):
                try:
                    url = bk.front_tab_url()
                except Exception:
                    url = None
            if url and not str(url).startswith(("favorites:", "about:")):
                words = str(url)
            else:
                answer = self._asked(f"What should I post on {site}?", "nothing said to post")
                if not answer or _declines(answer) or is_cancel_phrase(answer):
                    return self._finish(tr, None, [], [], f"Okay, I didn't post anything on {site}.", False, t0, timings)
                words = strip_wake(answer).strip().strip(".") or answer.strip()
        from voxos.agent.broad import shares_links_only
        if shares_links_only(base) and not shares_links_only(base, words):
            # "share on facebook that we adopted a puppy": Facebook's sharer takes only a link (sharer.php?u=), so the
            # words would open as a broken link, not a post (worker 62's item): said, nothing opened or asked
            return self._finish(tr, None, [], [], f"{site} only lets me share a link, not write a post's words. You "
                                                  f"can write that post on {site} yourself.", False, t0, timings)
        from voxos.agent.everyday import POST_PRIVATE_REPLY, private_in_post
        if private_in_post(words):
            # "tweet my phone number 555 ...": the user's own details are never posted publicly (D36)
            return self._finish(tr, None, [], [], POST_PRIVATE_REPLY, False, t0, timings)
        answer = self._asked(f"I'll only write it; you press Post. Should I write a public post on {site} saying "
                             f"\"{words[:120]}\"?",
                             "a public post is checked first")
        if not answer or _declines(answer) or is_cancel_phrase(answer) or not _YESISH.search(answer):
            return self._finish(tr, None, [], [], f"Okay, I didn't post anything on {site}.", False, t0, timings)
        done = self._run_actions(tr, [Action("open_url", {"url": compose_url(base, words)}, why="the post, written")],
                                 t0, token, timings)
        reply = f"It's written in a new {site} post. Press Post when you're happy with it." if done.success \
            else done.spoken_reply
        return self._finish(tr, None, done.plans, done.steps, reply, done.success, t0, timings)

    def _calendar_message(self, tr, text: str, cal: tuple, t0: float, token, timings) -> TurnResult:
        """'text sam when my next meeting is': Calendar read, and the answer is the message (D33), sent the way any
        text is (confirmed). Nothing in the calendar that fits: said, nothing sent."""
        from voxos.agent.broad import calendar_answer, calendar_rows
        who, kind, what, which = cal
        read = self._run_actions(tr, [Action("open_app", {"name": "Calendar"}, why="read the calendar"),
                                      Action("wait", {"seconds": 0.5}, why="let it open"),
                                      Action("read_ui", {"app": "Calendar"}, why=text)], t0, token, timings)
        out = next((str(s.output) for s in reversed(read.steps) if s.ok and s.action.tool == "read_ui"), "")
        words = calendar_answer(calendar_rows(out), kind, what, which) if read.success else None
        if not words:
            why = "that didn't work" if not read.success else f"I couldn't find your {what} in Calendar"
            return self._finish(tr, None, read.plans, read.steps, f"So I didn't text {who}, since {why}.", False, t0,
                                timings)
        for st in read.steps:
            self.context.observe_step(st)
        if self.guard is not None:
            # the request asks to pass it on: the user's own request, still confirmed (D33)
            self.guard.declassify(text, "the calendar answer is passed on as the user asked")
        sent = self._text_someone(tr, text, (who, words), t0, timings)
        reply = sent.spoken_reply
        return self._finish(tr, None, read.plans + sent.plans, read.steps + sent.steps, reply, sent.success, t0,
                            timings)
