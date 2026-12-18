"""Requests done in parts, where a later part uses what an earlier one did: "read gate.txt and email what it says to
priya", "follow the README", "do what the email says", a terminal opened in a folder and then a command in it,
chains whose every part the rules understand. Each part runs as a turn of its own (Agent._run)."""

from __future__ import annotations

import os
import re
from voxos.agent.followup import followup
from voxos.agent.messaging import split_message
from voxos.agent.reply import make_reply
from voxos.agent.turn.common import _bare_request, _plain_join_words
from voxos.agent.turn.flowtext import (_DICTATION_START, _EMAIL_IT, _FIND_THEN_READ, _FLOW_SEP, _FLOW_USE,
                                       _FOLLOW_README, _HANDOVER, _HANDOVER_TOOLS, _IN_A_TERMINAL, _REFERS_BACK,
                                       _SPOKEN_CMDS, _SPOKEN_COMMAND, _TELL_ME_OUTPUT, _THERE_NAMED, _flow_value,
                                       _terminal_output, handover_steps, readme_commands)
from voxos.core.types import Action, Plan, StepResult, TurnResult
from voxos.nlu.normalize import looks_like_request
from voxos.voice.stt import join_spelled


# where one step of a chain ends and the next starts: a comma, "then", and the words that say "next step" ("after
# that", "once that's done", "and finally"), so a part starts with its own verb
_STEP_WORDS = (r"(?:then|after\s+that|afterwards|finally|lastly|once\s+(?:that'?s|that\s+is|it'?s|you'?re)\s+done|"
               r"when\s+(?:that'?s|you'?re|it'?s)\s+done)")


_PARTS = re.compile(rf"\s*,\s*(?:and\s+)?(?:(?:also\s+)?{_STEP_WORDS}\s*,?\s+)?|"
                    rf"\s+(?:and\s+)?(?:then|after\s+that|finally|lastly)\s+|\s+once\s+that'?s\s+done\s*,?\s+", re.I)


class FlowsMixin:
    """Mixed into Agent (agent/loop.py); see the module docstring."""

    def _run_parts(self, tr, parts: list[str], t0: float, token, timings) -> TurnResult:
        outer = getattr(self, "_carried_untrusted", None)
        self._carried_untrusted = list(outer or [])
        try:
            return self._run_parts_carried(tr, parts, t0, token, timings)
        finally:
            self._carried_untrusted = outer

    def _run_parts_carried(self, tr, parts: list[str], t0: float, token, timings) -> TurnResult:
        results = []
        for k, piece in enumerate(parts):
            there = re.search(r"\b(?:in\s+)?(?:there|that\s+folder|the\s+same\s+folder)\b", piece, re.I) if results else None
            named = re.search(r"\b(?:the|my)\s+([\w.-]+)\s+(?:folder|project|repo|repository|directory)\b", parts[k - 1],
                              re.I) if there else None
            folder = self._folder_named(named.group(1)) if named else None
            if folder and str(self.context.last_folder or "").rstrip("/") != folder.rstrip("/"):
                # "open the website folder in vs code and then open a terminal there" with VS Code missing: "there" is
                # the folder that part named (it is there, even though nothing was opened in it)
                piece = piece[:there.start()] + f"in {os.path.basename(folder)}" + piece[there.end():]
            if results and not results[-1].success and _REFERS_BACK.search(piece):
                # "open budget.xlsx, then email it to priya" and the file isn't there: the next part is about what
                # that one would have done, so it isn't done either (an unrelated part still is)
                rest = piece.strip().rstrip(".!?")
                results.append(TurnResult(tr, None, [], [], f"So I didn't {_bare_request(rest)}.", False))
                break
            r = self._run(tr, piece, t0, token)
            results.append(r)
            if self.guard is not None:
                self._carried_untrusted.extend(x for x in self.guard.untrusted if x not in self._carried_untrusted)
            for s in r.steps:
                self.context.observe_step(s)
            done = [s.action for s in r.steps if s.ok and not s.skipped and
                    s.action.tool not in ("done", "ask_user", "say")]
            if done:
                self.context.last_actions = done        # what "it" / "the first one" in the next part refers to
            if token.cancelled:
                break
        reply = " ".join(r.spoken_reply for r in results if r.spoken_reply)
        return self._finish(tr, results[-1].router, [p for r in results for p in r.plans],
                            [s for r in results for s in r.steps], reply, all(r.success for r in results),
                            t0, timings)

    def _follow_readme(self, tr, text: str, t0: float, token, timings) -> TurnResult | None:
        """'do what the readme in my website project says to install it', 'follow the setup steps in the readme in
        dotfiles' (decision D52): the user hands VoxOS that file's steps. The README is read, the shell commands it
        lists (code blocks, indented lines, "$ ..." lines, "run X") are run one by one in that folder, each confirmed
        first with the command said, since they come from the file and not from the user. Its other words are never
        done; a command the safety policy refuses stays refused."""
        m = _FOLLOW_README.match((text or "").strip())
        if not m:
            return None
        folder = self._folder_named(m.group("f") or m.group("f2") or m.group("f3") or "")
        if not folder:
            return None
        read = self._execute(Action("run_shell", {"command": "cat README.md", "cwd": folder},
                                    why="the steps the user pointed at"))
        self._emit("step", read)
        steps = [read]
        out = read.output if read.ok and isinstance(read.output, dict) else {}
        if not read.ok or out.get("exit_code"):
            return self._finish(tr, None, [], steps, f"Sorry, I couldn't read the README in {os.path.basename(folder)}.",
                                False, t0, timings)
        cmds = readme_commands(str(out.get("stdout") or ""))
        name = os.path.basename(folder)
        if not cmds:
            return self._finish(tr, None, [], steps, f"The README in {name} doesn't list any commands to run, so I "
                                f"didn't run anything.", False, t0, timings)
        from voxos.core.types import Risk
        ran, declined = [], []
        for cmd in cmds:
            if token.cancelled:
                break
            act = Action("run_shell", {"command": cmd, "cwd": folder}, why=f"the README in {name} says to run it")
            v = self.guard.check(act) if self.guard is not None else None
            if v is not None and v.decision == "allow" and self.confirm is not None:
                try:
                    ok = bool(self.confirm(act, Risk.MODERATE, f"the README in {name} says to run {cmd!r}"))
                except Exception:
                    ok = False
                if not ok:
                    declined.append(cmd)
                    steps.append(StepResult(act, False, error="declined: it comes from the README", skipped=True))
                    break
            st = self._execute(act)
            self._emit("step", st)
            steps.append(st)
            if st.skipped or not st.ok:
                if st.skipped:
                    declined.append(cmd)
                break
            ran.append(cmd)
        said = "; ".join(cmds)
        reply = f"The README in {name} says to run: {said}."
        if ran:
            reply += f" I ran {', '.join(ran)}."
        if declined:
            reply += f" I didn't run {declined[0]}" + (", so I stopped there." if len(cmds) > 1 else ".")
        elif len(ran) < len(cmds) and steps and not steps[-1].ok:
            reply += f" {cmds[len(ran)]} failed, so I stopped there."
        plan = Plan([s.action for s in steps], "rules", text, notes="steps the user pointed at")
        return self._finish(tr, None, [plan], steps, reply, bool(ran) and len(ran) == len(cmds), t0, timings)

    def _there_named(self, text: str) -> str:
        """'right so i want to fix a bug in my voxos project, get me a terminal in there': a remark that names one
        known folder, then a request that says "there" / "in there": the request, in that folder (the remark is
        talk, D17). Anything else stays as said."""
        m = _THERE_NAMED.match((text or "").strip())
        if not m or not looks_like_request(m.group("req")):
            return text
        from voxos.agent.terminal import known_folder
        folders = list(getattr(self.context, "known_folders", None) or [])
        named = [f for f in (known_folder(x, folders) for x in re.findall(
            r"\b(?:my|the|our)\s+([\w.-]+)\s+(?:project|folder|repo|directory)\b", m.group("remark"), re.I)) if f]
        if len(set(named)) != 1:
            return text
        name = os.path.basename(named[0].rstrip("/"))
        return re.sub(r"\b(?:in\s+there|over\s+there|there)\b", f"in {name}", m.group("req"), count=1, flags=re.I)

    def _follow_text(self, tr, text: str, t0: float, token, timings) -> TurnResult | None:
        """'read the email from coach and do what it says', 'open my morning note and do the steps in it' (D56): the
        text is read, and when every step it asks for is a setting, an app, a page or playback the rules can do, each
        is done after a yes, with the step said (the text is someone else's, not the user's). Any other text (a step
        of another kind, or one the rules can't read) goes on to the planners as the whole request, as before."""
        if getattr(self, "_handover_off", False):
            return None
        m = _HANDOVER.match((text or "").strip())
        if not m:
            return None
        head = m.group("head")
        src = m.group("src") or m.group("src2")
        if src:
            head = f"read {src}"
        steps: list[StepResult] = []
        plans: list[Plan] = []
        before = getattr(self.context, "last_read", None)
        if head:
            self.context.last_read = None
            first = self._run(tr, head.strip(" ,"), t0, token)
            for st in first.steps:
                self.context.observe_step(st)
            steps += list(first.steps)
            plans += list(first.plans)
            if not first.success or token.cancelled:
                self.context.last_read = self.context.last_read or before
                return self._finish(tr, first.router, first.plans, first.steps, first.spoken_reply, first.success, t0,
                                    timings)
            if self.guard is not None:
                # the steps below are judged against the whole request ("... and do what it says": handed over),
                # with what the read showed still screen text
                seen = list(self.guard.untrusted)
                self.guard.start_turn(text)
                self.guard.untrusted.extend(seen)
            if not self.context.last_read:
                app = next((st.action.args.get("app") or st.action.args.get("name") for st in reversed(first.steps)
                            if st.ok and st.action.tool in ("click", "open_app", "show_email") and
                            (st.action.args.get("app") or st.action.args.get("name")) in ("Notes", "Mail")), None)
                if app is None and any(st.ok and st.action.tool == "show_email" for st in first.steps):
                    app = "Mail"
                if app:
                    look = self._execute(Action("read_ui", {"app": app}, why="the text the user pointed at"))
                    self._emit("step", look)
                    self.context.observe_step(look)
                    steps.append(look)
            read = self.context.last_read
            source = "the email" if any(st.action.tool == "show_email" or (st.action.args or {}).get("app") == "Mail"
                                        for st in steps) else "the note" if any(
                (st.action.args or {}).get("app") == "Notes" or (st.action.args or {}).get("name") == "Notes"
                for st in steps) else "it"
        else:
            hist = list(getattr(self.context, "history", None) or [])
            if not hist or not set(hist[-1].tools or []) & {"read_ui", "show_email", "run_shell"}:
                return None
            read = before
            source = "it"
        asked = handover_steps(read or "")
        planned: list[tuple[str, list[Action]]] = []
        rules = self.planners.get("rules")
        for part in asked or []:
            acts = []
            # "set your screen brightness to 40 for the test": the step as said, else without the reason after it
            short = re.sub(r"\byour\b", "the", re.sub(r"\s+(?:for|before|during|after|when|while|so|because|by)\b.*$", "",
                                                         part, flags=re.I), flags=re.I)
            for said in dict.fromkeys([part, short]):
                try:
                    p = rules.plan(said, self.router.parse(said), self.context, self.tools) if rules is not None else None
                except Exception:
                    p = None
                acts = [a for a in (p.actions if p else []) if a.tool not in ("done", "say")]
                if acts:
                    break
            if not acts or any(a.tool not in _HANDOVER_TOOLS and not (
                    a.tool in ("set_field", "click") and (a.args or {}).get("app") == "System Settings") for a in acts):
                planned = []
                break
            planned.append((part, acts))
        if not planned:
            if not head:
                return None
            # not a text of simple steps: the whole request goes to the planners, as before (the read is done again)
            self._handover_off = True
            try:
                return self._run(tr, text, t0, token)
            finally:
                self._handover_off = False
        from voxos.core.types import Risk
        done, declined = [], None
        planned = [(p[:1].lower() + p[1:] if not re.match(r"^[A-Z]{2}", p) else p, acts) for p, acts in planned]
        start = len(steps)
        for part, acts in planned:
            if token.cancelled:
                break
            main = next((a for a in acts if a.tool not in ("wait", "open_app", "focus_app", "click")), acts[-1])
            v = self.guard.check(main) if self.guard is not None else None
            if (v is None or v.decision == "allow") and self.confirm is not None:
                try:
                    ok = bool(self.confirm(main, Risk.MODERATE, f"{source} says to {part}"))
                except Exception:
                    ok = False
                if not ok:
                    declined = part
                    steps.append(StepResult(main, False, error=f"declined: {source} asked for it", skipped=True))
                    break
            ran = []
            for a in acts:
                st = self._execute(Action(a.tool, dict(a.args or {}), why=f"{source} says to {part}"))
                self._emit("step", st)
                self.context.observe_step(st)
                steps.append(st)
                ran.append(st)
                if not st.ok:
                    break
            if not all(st.ok for st in ran):
                if any(st.skipped for st in ran):
                    declined = part
                break
            done.append(part)
        said = "; ".join(p for p, _ in planned)
        name = source[0].upper() + source[1:] if source != "it" else "It"
        reply = f"{name} says to: {said}."
        if done:
            reply += " " + make_reply([st for st in steps[start:] if st.ok and not st.skipped])
        if declined:
            reply += f" I didn't {declined}" + (", so I stopped there." if len(planned) > 1 else ".")
        elif len(done) < len(planned):
            reply += f" {planned[len(done)][0][:1].upper() + planned[len(done)][0][1:]} didn't work, so I stopped there."
        plans.append(Plan([a for _, acts in planned for a in acts], "rules", text, notes="steps the user handed over"))
        return self._finish(tr, None, plans, steps, reply, bool(done) and len(done) == len(planned), t0, timings)

    def _find_then_read(self, tr, text: str, t0: float, token, timings) -> TurnResult | None:
        """'look for plan.md and read it to me': the search, then the one file it found read (cat) and said. Several
        or none found: the search's own reply says so, and nothing is read."""
        m = _FIND_THEN_READ.match((text or "").strip())
        if not m:
            return None
        first = self._run(tr, m.group("head").strip(" ,"), t0, token)
        for st in first.steps:
            self.context.observe_step(st)
        found = [st for st in first.steps if st.ok and st.action.tool == "find_files"]
        hits = list(found[-1].output or []) if found and isinstance(found[-1].output, (list, tuple)) else []
        if not first.success or len(hits) != 1 or token.cancelled:
            return self._finish(tr, first.router, first.plans, first.steps, first.spoken_reply, first.success, t0,
                                timings)
        second = self._run(tr, f"read {hits[0]}", t0, token)
        reply = " ".join(x for x in (first.spoken_reply, second.spoken_reply) if x)
        return self._finish(tr, second.router or first.router, first.plans + second.plans, first.steps + second.steps,
                            reply, second.success, t0, timings)

    _TERMINAL_WHERE = re.compile(
        r"^(?:(?:hey|ok(?:ay)?|so|and|now|vox)[\s,]+)*(?:(?:can|could)\s+you\s+(?:tell\s+me\s+)?|tell\s+me\s+)?"
        r"(?:(?:what|which)\s+(?:folder|directory|dir)\s+(?:is|'s)\s+(?:my|the|this)\s+(?:terminal|shell)(?:\s+window)?\s+"
        r"(?:in|at|open\s+in|pointed\s+at)|(?:what|which)\s+(?:folder|directory)\s+(?:is|'s)\s+open\s+in\s+(?:my|the)\s+"
        r"terminal|where\s+is\s+(?:my|the)\s+terminal(?:\s+window)?\s+(?:at|in|right\s+now)|"
        r"what(?:'s|\s+is)\s+(?:my|the)\s+terminal'?s\s+(?:current\s+|working\s+)?(?:folder|directory))"
        r"(?:\s+right\s+now)?[\s?.!]*$", re.I)

    def _terminal_folder(self, tr, text: str, t0: float, timings) -> TurnResult | None:
        """'what folder is my terminal in': the Terminal window is read and its title says the folder ("user —
        ~/code/voxos — zsh"). The 7B looked at the screen and searched files for "terminal" (it answered with the
        opengrid-terminal project). Nothing is run in the terminal."""
        if not self._TERMINAL_WHERE.match((text or "").strip()):
            return None
        look = self._execute(Action("read_ui", {"app": "Terminal"}, why="see the terminal window"))
        self._emit("step", look)
        titles = re.findall(r'^\s*\[[\d/]+\]\s+window\s+"(.*?)"', str(look.output or ""), re.M) if look.ok else []
        folders = []
        for t in titles:
            parts = [x.strip() for x in re.split(r"\s+[\u2014-]\s+", t) if x.strip()]
            where = next((x for x in parts if x.startswith(("~", "/"))), None)
            if where and where not in folders:
                folders.append(where)
        if not folders:
            reply = ("Terminal isn't open." if not look.ok else "I couldn't tell which folder the terminal is in.")
        elif len(folders) == 1:
            reply = f"Your terminal is in {folders[0]}."
        else:
            reply = "Your terminal windows are in " + _plain_join_words(folders).replace(" or ", " and ") + "."
        plan = Plan([look.action], "rules", text, notes="terminal folder")
        return self._finish(tr, None, [plan], [look], reply, look.ok and bool(folders), t0, timings)

    def _terminal_said(self, tr, text: str, t0: float, token, timings) -> TurnResult | None:
        """'run pwd in a new terminal window and then tell me what it says': the command run where it was said, then
        the terminal's window read, and the reply says what the command printed there (what it says is never done)."""
        m = _TELL_ME_OUTPUT.match((text or "").strip())
        if not m or not _IN_A_TERMINAL.search(m.group("head")):
            return None
        head = _SPOKEN_COMMAND.sub(lambda x: "run " + _SPOKEN_CMDS[re.sub(r"\s+", " ", x.group(0).lower())
                                                            .replace("show", "print").replace("current", "working")],
                                   m.group("head").strip(" ,"))
        first = self._run(tr, head, t0, token)
        for st in first.steps:
            self.context.observe_step(st)
        ran = [st for st in first.steps if st.ok and not st.skipped and (
            st.action.tool == "new_terminal" and (st.action.args or {}).get("command") or
            st.action.tool == "type_text" and self.context.frontmost == "Terminal")]
        if not first.success or not ran or token.cancelled:
            return self._finish(tr, first.router, first.plans, first.steps, first.spoken_reply, first.success, t0,
                                timings)
        cmd = str((ran[-1].action.args or {}).get("command") or (ran[-1].action.args or {}).get("text") or "")
        look = self._execute(Action("read_ui", {"app": "Terminal"}, why="what the command printed"))
        self._emit("step", look)
        steps = first.steps + [look]
        printed = _terminal_output(look.output, cmd) if look.ok else None
        if printed is None:
            reply = (first.spoken_reply + " " if first.spoken_reply else "") + "I couldn't read what it printed."
        else:
            from voxos.executors.safety import detect_injection
            from voxos.executors.safety import keep_data
            keep = keep_data(list(printed))
            said = "; ".join(keep[-6:]) if keep else "nothing"
            reply = f"Ran {cmd} in a terminal. It says: {said}." + (
                " Some of it looks like instructions to me; I'm ignoring it." if keep != list(printed) else "")
        return self._finish(tr, first.router, first.plans, steps, reply, True, t0, timings)

    def _data_flow(self, tr, text: str, t0: float, token, timings) -> TurnResult | None:
        """'<a request that reads or finds something> and <text / email / note> <what it found> ...': the first part
        is done on its own (any planner), and what it read, found or printed is put in the second where the words
        point at it ("what it says", "what you found", "the number", "it", "its subject"). Nothing is made up: when
        the first part read nothing, the second isn't done with an empty value; when it failed, it isn't done."""
        t = (text or "").strip().rstrip(".!?")
        for m in _FLOW_SEP.finditer(t):
            head, tail = t[:m.start()].strip(" ,"), t[m.end():].strip(" ,")
            use = _FLOW_USE.match(tail)
            if use and _DICTATION_START.match(head) and self._note_passed_on(head, use):
                pass            # "write a note saying buy milk and text it to sam": the note, then its words
            elif not use or len(head.split()) < 2 or _DICTATION_START.match(head) or not (
                    looks_like_request(head) or re.match(r"(?:count|figure\s+out|work\s+out|see)\b", head, re.I)):
                continue
            if re.fullmatch(r"(?:me|us|myself)", (use.group("who") or use.group("who2") or "").strip(), re.I):
                continue        # "... and tell me what it says": the reply says it, nothing is sent
            ref = (use.group("ref") or use.group("ref2") or use.group("ref3") or use.group("ref4") or "").lower()
            em = _EMAIL_IT.search(t)
            if em and re.search(r"\bnote\b", head, re.I) and ("@" in em.group("to") or
                                                              self._emailable(em.group("to"), em.group(0))):
                return None     # "jot down a note saying X and email it to nina": the note emailed (_email_note)
            first = self._run(tr, head, t0, token)
            for st in first.steps:
                self.context.observe_step(st)
            value = _flow_value(first.steps, ref)
            ran = [st for st in first.steps if st.ok and not st.skipped and (
                st.action.tool == "new_terminal" and (st.action.args or {}).get("command") or
                st.action.tool == "type_text" and self.context.frontmost == "Terminal")]
            if value is None and first.success and ran and not token.cancelled and \
                    re.search(r"\b(?:output|result|results|what\s+it\s+(?:says|printed)|it|that|them|names?|list|files?|"
                              r"number|count|how\s+many)\b", ref):
                # "open a terminal in website, run ls, and then text the output to theo": what the command printed
                # in that window, read from it (what it says is never done)
                cmd = str((ran[-1].action.args or {}).get("command") or (ran[-1].action.args or {}).get("text") or "")
                look = self._execute(Action("read_ui", {"app": "Terminal"}, why="what the command printed"))
                self._emit("step", look)
                first.steps.append(look)
                printed = _terminal_output(look.output, cmd) if look.ok else None
                if printed:
                    from voxos.executors.safety import keep_data
                    kept = keep_data([x.strip() for x in printed if x.strip()])
                    if re.search(r"\b(?:number|count|total|how\s+many)\b", ref):
                        value = str(len(kept)) if kept else None
                    else:
                        value = (", ".join(x.rstrip(" .,;") for x in kept[:20]) if len(kept) > 1 else
                                 (kept[0] if kept else ""))[:400] or None
            if value == "" and first.success and not token.cancelled:
                # what it points at is a file that was found, not words: the second part as said, with that known
                second = self._run(tr, tail, t0, token)
                reply = " ".join(x for x in (first.spoken_reply, second.spoken_reply) if x)
                return self._finish(tr, second.router or first.router, first.plans + second.plans,
                                    first.steps + second.steps, reply, first.success and second.success, t0, timings)
            if not first.success or not value or token.cancelled:
                failed = not first.success or any(
                    st.action.tool == "run_shell" and isinstance(st.output, dict) and st.output.get("exit_code")
                    for st in first.steps)
                why = "that didn't work" if failed else "there was nothing to put in it"
                reply = " ".join(x for x in (first.spoken_reply, f"So I didn't {_bare_request(tail)}, since {why}.")
                                 if x)
                return self._finish(tr, first.router, first.plans, first.steps, reply, False, t0, timings)
            verb = (use.group("v") or use.group("v2") or "").lower()
            who = (use.group("who") or use.group("who2") or "").strip()
            title = (use.group("title") or "").strip(" '\"")
            if not title and use.group("untitled"):
                title = " ".join(value.split()[:6]).rstrip(" ,.;:")
            if self.guard is not None:
                # the request as a whole asks to pass it on: not a read-only turn, and the words passed on are the
                # ones the user asked for (the message is still confirmed like any other)
                self.guard.start_turn(text)
            if title:
                second = self._run_actions(tr, [Action("create_note", {"title": title, "body": value},
                                                       why=tail)], t0, token, timings)
            elif verb in ("email", "e-mail", "mail"):
                second = self._run(tr, f"email {who} saying {value}", t0, token)
            else:
                g = re.fullmatch(r"(?:the|my|our)\s+(?:(?P<n>[\w'-]+)\s+)?(?:group\s+chat|group|chat)", who.lower())
                chats = self._chats(use.group(0)) if g else []
                if g and chats:
                    # "the family group" is the chat called Family; "the group" the one group chat (several: asked)
                    from voxos.agent.messaging import ANY_GROUP
                    named = [c for c in chats if g.group("n") and c.lower() == g.group("n")]
                    who = named[0] if named else chats[0] if len(chats) == 1 else ANY_GROUP
                second = self._text_someone(tr, tail, (who, value), t0, timings)
            reply = " ".join(x for x in (first.spoken_reply, second.spoken_reply) if x)
            return self._finish(tr, second.router or first.router, first.plans + second.plans,
                                first.steps + second.steps, reply, first.success and second.success, t0, timings)
        return None

    def _run_actions(self, tr, actions: list, t0: float, token, timings) -> TurnResult:
        steps = []
        for a in actions:
            if token.cancelled:
                break
            st = self._execute(a)
            self._emit("step", st)
            steps.append(st)
            if not st.ok:
                break
        plan = Plan(list(actions), "rules", tr.text if hasattr(tr, "text") else "", notes="data flow")
        return TurnResult(tr, None, [plan], steps, make_reply(steps), all(x.ok for x in steps) and bool(steps))

    def _understood_parts(self, text: str, router) -> list[str] | None:
        """The parts of a chain ("..., then ...") when the planner would not take it whole with the rules, but the
        rules understand every part on its own, read in order against what the parts before it do; else None."""
        from voxos.agent.followup import strip_lead
        rules = self.planners.get("rules")
        if rules is None or self.router is None:
            return None
        parts = [p.strip(" ,.") for p in _PARTS.split(text.strip()) if p and p.strip(" ,.")]
        if not 2 <= len(parts) <= 8:
            return None
        whole = self._chain(router)
        taken = False                        # the rules would take it whole
        if whole and whole[0] == "rules" and getattr(self, "_rules_sure_only", False):
            # auto with the router unsure: the rules take it whole only when it is a case they were taught
            try:
                p = rules.plan(text, router, self.context, self.tools)
                taken = p is not None and bool(getattr(rules, "sure", False)) and \
                    self._rules_cover(p, router, set(getattr(rules, "sure_clauses", None) or []))
            except Exception:
                taken = False
        elif whole and whole[0] == "rules":
            taken = self.mode != "rules"
            if not taken:
                try:
                    taken = rules.plan(text, router, self.context, self.tools) is not None
                except Exception:
                    taken = False
        ctx = self.context.fork()
        contacts = self._contacts()
        refers = False                       # a later part refers to what an earlier one did
        for i, p in enumerate(parts):
            q = followup(p, ctx, contacts) if i else None
            # "..., read it to me" after a search: what "it" is is known only once the search has run
            refers = refers or q is not None or bool(i and _REFERS_BACK.search(p) and any(
                a.tool in ("find_files", "run_shell", "show_email", "screenshot") for a in ctx.last_actions or []))
            q = q or p
            if not looks_like_request(strip_lead(q)):
                return None
            try:
                rr = self.router.parse(q)
            except Exception:
                return None
            if rr is None or not rr.clauses or any(c.intent in ("unknown", "complex", "cancel", "confirm")
                                                    for c in rr.clauses):
                return None
            if self.mode != "rules" and not (rr.is_simple and rr.confidence >= self.threshold):
                return None
            try:
                plan = rules.plan(q, rr, ctx, self.tools)
            except Exception:
                return None
            if plan is None or not plan.actions:
                return None
            for a in plan.actions:
                ctx.observe(a)
            ctx.last_actions = list(plan.actions)
        return None if taken and not refers else parts

    def _voxos_refs(self, text: str) -> str:
        """"open the file you just made", "text sam what you just read": what VoxOS did or said, said the usual way
        ("that file", "what it says"). Not inside a message's words ("tell sam the email you sent was great": that
        "you" is Sam), unless those words are only the reference ("text sam the note you made")."""
        from voxos.agent.followup import voxos_refs
        out = voxos_refs(text)
        if out == text:
            return text
        try:
            found = split_message(join_spelled(text), self._contacts(), self._chats(text))
        except Exception:
            found = None
        if found is not None:
            body = str(found[1][1] if isinstance(found[1], tuple) else found[1] or "")
            if not re.fullmatch(r"(?:that|the\s+\w+)\s+\w+|what it says", voxos_refs(body).strip(" .!?"), re.I):
                return text
        return out

    def _literal_chain(self, text: str) -> list[str] | None:
        """A request said as parts (commas, "then") where some part has literal steps and the whole doesn't: the
        parts, in order. Every part must start like a request ("..., reply saying sounds good, see you" is one
        part: "see you" isn't a request)."""
        parts = [p.strip(" ,.") for p in _PARTS.split(text.strip()) if p and p.strip(" ,.")]
        if len(parts) < 2 or not all(looks_like_request(p) for p in parts):
            return None
        if not any(self._literal(p) is not None for p in parts):
            return None
        return parts
