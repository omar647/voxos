"""Turns that are not planned at all: game mode's voice-to-keys, watch-me demonstrations and learned skills, "undo
that" (D12) and a word fixed in the line just added (D9), and "if X then Y" checked before anything runs (D53)."""

from __future__ import annotations

from voxos.agent.reply import make_reply
from voxos.agent.turn.common import _bare_request, _plain_join_words, _your
from voxos.core.types import Action, Plan, StepResult, TurnResult


class SpecialTurnsMixin:
    """Mixed into Agent (agent/loop.py); see the module docstring."""

    def _conditional(self, tr, text: str, t0: float, timings: dict):
        """'if bluetooth is on, turn it off', 'if spotify is running quit it, otherwise open it' (decision D53): the
        condition checked as things are now, and the branch that applies returned as the request (the other is never
        done). The condition doesn't hold and nothing is said for that case: a TurnResult saying so. None when it isn't
        a condition VoxOS can check (the planners take it as before)."""
        from voxos.agent import conditional as cd
        c = cd.parse(text, self._installed())
        backend = getattr(self.registry, "backend", None)
        if c is None or backend is None:
            return None
        now = cd.holds(c, backend)
        if now is None:
            return None
        branch = c.then if now else c.other
        if branch:
            return cd.branch_text(c, branch)
        state = cd.state_said(c, (not now) if c.negated else now)
        reply = f"{state}, so I didn't {_your(_bare_request(c.then).strip(' .!'))}."
        return self._finish(tr, None, [], [], reply, True, t0, timings)

    def _take_back(self, tr, t0: float, timings: dict) -> TurnResult:
        acts, cant, _ = self._undo_record
        steps: list[StepResult] = []
        for a in acts:
            st = self._execute(Action(a.tool, dict(a.args), why=a.why))
            steps.append(st)
            self._emit("step", st)
        self._undo_record = None
        if not acts:
            what = cant[0] if cant else "that"
            return self._finish(tr, None, [], [], f"Sorry, I can't undo {what}.", False, t0, timings)
        reply = make_reply(steps)
        if cant:
            reply += f" I can't undo {_plain_join_words(cant)}."
        plan = Plan(acts, "rules", tr.text, notes="undo")
        return self._finish(tr, None, [plan], steps, reply, all(s.ok for s in steps), t0, timings)

    def _fix_note_word(self, tr, fix: tuple[str, str], t0: float, timings: dict) -> TurnResult | None:
        """The line just written in a note (add_to_note, or a new note's body) with the word fixed in place."""
        from voxos.agent.undo import fixed_line
        new, old = fix
        _, _, last = self._undo_record
        for s in reversed(last):
            if not s.ok or s.skipped or s.action.tool not in ("add_to_note", "create_note", "replace_in_note"):
                continue
            g = s.action.args or {}
            title = str(g.get("title") or "")
            line = str(g.get("text") if s.action.tool == "add_to_note" else
                       g.get("new") if s.action.tool == "replace_in_note" else g.get("body") or "")
            if not title or not line:
                return None
            changed = fixed_line(line, new, old)
            if changed is None:
                return None
            act = Action("replace_in_note", {"title": title, "old": line, "new": changed},
                         why=f"the user meant {new!r}, not {old!r}")
            st = self._execute(act)
            self._emit("step", st)
            plan = Plan([act], "rules", tr.text, notes="word fix")
            reply = f'Changed it to "{changed}" in {title}.' if st.ok else make_reply([st])
            return self._finish(tr, None, [plan], [st], reply, st.ok, t0, timings)
        return None

    # -- game mode ----------------------------------------------------------------------------------------------
    def _play(self, tr, text, t0, timings) -> TurnResult | None:
        reply, actions = self.game.handle(text)
        if reply is not None:
            self._emit("game", reply)
            return self._finish(tr, None, [Plan([], "game", text, notes="control")], [], reply, True, t0, timings)
        if not actions:
            return None
        plan = Plan(actions, "game", text)
        self._emit("plan", plan)
        t = self.clock()
        steps = []
        for a in actions:
            if self._token is not None and self._token.cancelled:
                break
            s = self._execute(a)
            steps.append(s)
            self._emit("step", s)
            if not s.ok:
                break
        timings["exec_ms"] += self._ms(t)
        ok = bool(steps) and all(s.ok for s in steps)
        return self._finish(tr, None, [plan], steps, "" if ok else make_reply(steps), ok, t0, timings)

    # -- watch-me and learned skills -------------------------------------------------------------------------------
    def _learning(self, tr, text, router, t0, timings) -> TurnResult | None:
        """Watch-me commands, and replay of a learned skill when the utterance matches one."""
        from voxos.learn import watch
        w = self.watcher
        if w is not None and w.active:
            if watch.is_stop_phrase(text):
                skill = w.stop()
                if not skill.steps:
                    return self._finish(tr, router, [], [], "I stopped watching, but I didn't see any steps.", False,
                                        t0, timings)
                if self.skills is not None:
                    self.skills.save(skill)
                n = len(skill.steps)
                return self._finish(tr, router, [Plan([], "watch", text, notes="learned")], [],
                                    f"Got it. I learned how to {skill.name} ({n} step{'s' * (n != 1)}).", True, t0,
                                    timings)
            return self._finish(tr, router, [], [], "I'm still watching. Say done when you're finished.", True, t0,
                                timings)
        task = watch.watch_request(text)
        if task is not None:
            if w is None:
                return self._finish(tr, router, [], [], "Watch-me mode isn't available here.", False, t0, timings)
            try:
                w.start(task)
            except Exception as e:
                return self._finish(tr, router, [], [], f"I can't watch right now: {e}", False, t0, timings)
            return self._finish(tr, router, [Plan([], "watch", text, notes="watching")], [],
                                "Okay, I'm watching. Do it once, then say done.", True, t0, timings)
        forget = watch.forget_request(text)
        if forget is not None and self.skills is not None:
            hit = self.skills.match(forget, threshold=0.6)
            if hit and self.skills.delete(hit[0].name):
                return self._finish(tr, router, [], [], f"Forgot how to {hit[0].name}.", True, t0, timings)
            return self._finish(tr, router, [], [], "I don't know a task like that.", False, t0, timings)
        if watch.list_request(text) and self.skills is not None:
            names = [s.name for s in self.skills.all()]
            reply = ("I've learned: " + "; ".join(names) + ".") if names else "I haven't learned any tasks yet."
            return self._finish(tr, router, [], [], reply, True, t0, timings)
        if self.skills is not None and self.replayer is not None:
            hit = self.skills.match(text)
            if hit is not None:
                skill = hit[0]
                t = self.clock()
                rep = self.replayer.run(skill, watch.fill_params(skill, text))
                timings["exec_ms"] += self._ms(t)
                self.skills.save(skill)
                plan = Plan([s.action for s in rep.steps], "skill", text, notes=skill.name)
                for s in rep.steps:
                    self._emit("step", s)
                reply = (f"Done: {skill.name}." if rep.ok else
                         f"I tried what you showed me for {skill.name}, but {rep.reason}. Show me again?")
                return self._finish(tr, router, [plan], list(rep.steps), reply, rep.ok, t0, timings)
        return None
