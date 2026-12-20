"""After a step failed: carry on the way a person would before asking the planner again. Ask for a required field,
open the app first, answer a dialog in the way, the one file whose name fits, a missing app's website (D1) ...
Each returns the step that ran instead, or None to replan as usual. Also the checks that end a plan early."""

from __future__ import annotations

import os
import re
from voxos.agent.turn.common import _DRIVES, _YESISH, _declines
from voxos.agent.turn.patterns import _PLACE_WORDS
from voxos.core.types import Action, StepResult
from voxos.voice.wake import strip_wake


def _searched_and_missing(step: StepResult, steps: list[StepResult]) -> str | None:
    """The name of the file an open_file guessed after find_files found nothing by that name this turn
    ("aws credentials": no file, then /Users/user/Downloads/aws credentials doesn't exist), else None."""
    if step.action.tool != "open_file" or "does not exist" not in str(step.error or ""):
        return None
    name = os.path.basename(str((step.action.args or {}).get("path") or "").rstrip("/"))
    want = set(re.findall(r"[a-z0-9]+", os.path.splitext(name)[0].lower()))
    if not want:
        return None
    for s in steps:
        if s.action.tool == "find_files" and s.ok and isinstance(s.output, str) and \
                s.output.startswith("no file or folder name contains"):
            q = set(re.findall(r"[a-z0-9]+", os.path.splitext(str((s.action.args or {}).get("query") or ""))[0]
                               .lower()))
            if q and q <= want | {"my", "the", "file", "folder"} and want <= q | {"file"}:
                return name
    return None


def _output_flagged(step: StepResult) -> bool:
    """Did a command / search print text that reads like instructions (an injection) or fail?"""
    out = step.output
    if isinstance(out, dict):
        if out.get("exit_code") or out.get("note"):
            return True
        out = out.get("stdout")
    try:
        from voxos.executors.safety import detect_injection
        return any(detect_injection(x) for x in str(out or "").splitlines() if x.strip())
    except Exception:
        return True


def _parts_left(router, steps: list) -> bool:
    """Does a part of the request the router heard have no step done for it yet?"""
    from voxos.agent.prompting import uncovered_clauses
    try:
        return bool(uncovered_clauses(router, [s.action for s in steps if s.ok and not s.skipped], 0.6))
    except Exception:
        return True


def _looked_before_acting(action: Action, text: str, steps: list, refused: set) -> bool:
    """A command that only looks (ls, find, cat ...) at the end of a plan that says it is done, in a turn that
    asked for something to be changed and where nothing that changes anything was run or asked about yet: the
    look comes before the change ("delete the logs in downloads": ls, done), so the planner is asked again with
    what it printed, instead of the turn ending with the change never proposed (and never confirmed)."""
    from voxos.learn.guard import _reads_only
    if action.tool != "run_shell" or not _reads_only(action) or not _CHANGE_ASKED.search(text or ""):
        return False
    acted = bool(refused) or any(
        s.ok and not s.skipped and s.action.tool in _DRIVES and not _reads_only(s.action) for s in steps)
    return not acted


def _independent_rest(action: Action, rest: list[Action]) -> bool:
    """The steps after an open_app don't work inside that app (no typing, clicks or keys that went to it)."""
    drives = ("type_text", "press_keys", "click", "click_text", "set_field", "read_ui", "hold_keys", "look")
    return bool(rest) and not any(a.tool in drives for a in rest if a.tool != "wait")


_NOT_RUNNING = re.compile(r"(?:^|: )(?P<app>[^:]+?) is not running; open it first")


_REQUIRED = re.compile(r"(?:didn't|did not|couldn't|could not|can't|won't)\s+(?:be\s+)?(?:submit|send|sen[dt])\w*\b"
                       r"[^:]*:\s*(?:the\s+)?(?P<fields>[\w' -]+(?:(?:,\s*|\s+and\s+)[\w' -]+)*?)\s+"
                       r"(?:is|are)\s+(?:a\s+)?required\b", re.I)


_DIALOG = re.compile(r"^(?P<app>.+?) has a dialog open: '(?P<title>[^']*)'.*? with buttons (?P<buttons>.+?); answer it")


_CARRY_ON = ("not now", "don't allow", "don’t allow", "later", "remind me later", "skip", "no thanks", "close", "dismiss", "cancel", "ok",
             "continue", "got it")


# a request that changes something (a look alone doesn't finish it)
_CHANGE_ASKED = re.compile(r"\b(?:delete|remove|rm|trash|erase|wipe|clean|clear|empty|kill|uninstall|reset|rename|"
                           r"move|mv|copy|cp|overwrite|drop|truncate|format|push|commit|install|create|make|mkdir|"
                           r"touch|write|save|change|chmod|chown|shut\s*down|restart|reboot|purge|prune|unsubscribe|"
                           r"close|quit|force|get\s+rid\s+of|nuke|wipe)\b", re.I)


def _said_for_fields(text: str, labels: list[str]) -> dict[str, str]:
    """{label: value} for the fields the user's own words in this request give a value to: the label said with its
    value ("email pat@example.com"), or, for a field of a kind (Email, Phone, Zip ...), the one value of that kind
    said. Only the request's words (never read text); a field the words give nothing for is left out."""
    if not (text or "").strip() or not labels:
        return {}
    from voxos.executors.forms import _kind, _kind_matches, match_fields
    try:
        got = match_fields(text, labels)
    except Exception:
        return {}
    out = {}
    for lab in labels:
        v = str(got.get(lab) or "").strip()
        if not v:
            continue
        named = re.search(r"\b" + re.escape(lab.lower()) + r"\b", text.lower())
        kind = _kind(lab)
        typed = kind in ("email", "phone", "zip") and len(_kind_matches(kind, text)) == 1
        if named or typed:
            out[lab] = v
    return out


class RecoveryMixin:
    """Mixed into Agent (agent/loop.py); see the module docstring."""

    def _fill_required(self, failed: StepResult, steps: list[StepResult], text: str = "") -> StepResult | None:
        """A form that didn't go because a required field is empty ("Name is required"). A value this request said
        for that field (its label said with it, or a value of the field's kind: an email address for Email) goes in
        it (worker 64: "go to library.example/card and apply with name pat morgan, email pat@example.com" lost the
        email to a clause split, then asked for it). Fill nothing from elsewhere (never read text): ask one question
        per field still missing, put the answer in that field, then the same submit again. Unanswered or declined:
        nothing is sent (the question step is returned and the turn ends)."""
        m = _REQUIRED.search(failed.error or "")
        if not m:
            return None
        labels = [x.strip(" '\"") for x in re.split(r",\s*|\s+and\s+", m.group("fields")) if x.strip(" '\"")]
        if not labels or len(labels) > 4:
            return None
        app = str((failed.action.args or {}).get("app") or "")
        if not app:
            try:
                app = self.registry.backend.frontmost_app() or ""
            except Exception:
                app = ""
        app = app or str(getattr(self.context, "frontmost", "") or "")
        if not app:
            return None
        steps.append(failed)
        self._emit("step", failed)
        given = _said_for_fields(str(getattr(self, "_said", "") or text or ""), labels)   # the turn's words, all parts
        for label in labels:
            if given.get(label):
                put = self._execute(Action("set_field", {"app": app, "path": label, "value": given[label]},
                                           why=f"the {label} the user said in this request"))
                if put.ok:
                    steps.append(put)
                    self._emit("step", put)
                    continue
            ask = self._execute(Action("ask_user", {"question": f"What should I put in the {label} field?"},
                                       why=f"the form needs {label} and the user didn't say it"))
            if not ask.ok or _declines(ask.output) or not str(ask.output or "").strip() or \
                    re.fullmatch(r"\W*(?:yes|yeah|yep|yup|sure|ok(?:ay)?|go\s+ahead|do\s+it)\W*", str(ask.output), re.I):
                # (a bare "yes" to "what should I put in the Date field" names no date: never typed as the value)
                self._unsent = f"Okay, I didn't send it: it needs the {label}."
                return ask
            steps.append(ask)
            self._emit("step", ask)
            from voxos.executors.forms import _kind, spoken_value
            said = str(ask.output).strip()
            if _kind(label) != "long":            # "it's ivy@cho.kr": the value (a message keeps its own words)
                said = re.sub(r"^\s*(?:it'?s|it\s+is|use|the\s+\w+\s+is)\s+(?=\S)", "", said, flags=re.I)
            value = spoken_value(label, said)        # "ivy at cho dot kr" for an Email field
            put = self._execute(Action("set_field", {"app": app, "path": label, "value": value},
                                       why=f"the {label} the user gave"))
            if not put.ok:
                return put
            steps.append(put)
            self._emit("step", put)
        return self._execute(failed.action)

    _VOL_WORDS = ((re.compile(r"\b(?:max\w*|full|all the way(?: up)?|as loud as)\b", re.I), {"level": 100}),
                  (re.compile(r"\bhalf(?:way)?\b", re.I), {"level": 50}),
                  (re.compile(r"\b(?:mute\w*|silen\w*|off)\b", re.I), {"muted": True}),
                  (re.compile(r"\b(?:up|louder|higher|raise|more)\b", re.I), {"delta": 10}),
                  (re.compile(r"\b(?:down|quieter|lower|softer|less)\b", re.I), {"delta": -10}))

    def _ask_volume(self, action: Action, guess: str, steps: list[StepResult]) -> Action | None:
        """The volume asked for when the request didn't say it ("What volume?" / "Up or down?"); the answer as the
        set_volume to run: a number is the level, "max" / "half" / "mute", "up" / "down" a step of 10. None when the
        answer says none of these (the question and its answer stay in the turn, for the planner to read)."""
        level_asked = "didn't say a level" in guess
        st = self._execute(Action("ask_user", {"question": "What volume?" if level_asked else "Up or down?"},
                                  why="the user didn't say how loud"))
        steps.append(st)
        self._emit("step", st)
        ans = str(st.output or "").strip() if st.ok else ""
        if not ans or _declines(ans):
            return None
        from voxos.agent.clarify import _NUM, spoken_number
        m = re.search(rf"\b{_NUM}(?!\w)", ans, re.I)
        n = spoken_number(m.group(0)) if m else None
        if n is not None and 0 <= n <= 100:
            args: dict = {"level": n}
        else:
            args = next((dict(a) for rx, a in self._VOL_WORDS if rx.search(ans)), {})
        if not args:
            return None
        return Action("set_volume", args, why=action.why, id=action.id)

    _HOME_DIRS = {"desktop", "documents", "downloads", "movies", "music", "pictures", "public", "applications",
                  "library"}
    _CLAUDE_HERE = re.compile(r"\b(?:here|there|(?:this|that|the\s+same)\s+(?:folder|project|repo|directory|dir|place|"
                              r"one))\b", re.I)
    _ANY_FOLDER = re.compile(r"\b(?:home|anywhere|wherever|any(?:\s+folder|\s+one|where)?|doesn'?t\s+matter|"
                             r"don'?t\s+care|default|whatever)\b", re.I)

    def _claude_where(self, action: Action, text: str, steps: list[StepResult]) -> tuple[Action | None, str] | None:
        """D98: a Claude Code session with no folder said, in a conversation that names none, when the user has more
        than one project folder: "Which folder?" first. The answer's folder (a known one), or the home folder for
        "home" / "anywhere" / no answer; "no" starts nothing; a folder that isn't known starts nothing and says so.
        None: not asked (a folder is said or meant, one project or none, or a question was asked this turn)."""
        known = [f.rstrip("/") for f in getattr(self.context, "known_folders", []) or []]
        projects = [f for f in known if os.path.basename(f).lower() not in self._HOME_DIRS]
        if len(projects) < 2 or self._CLAUDE_HERE.search(text or ""):
            return None
        said = set(re.findall(r"[a-z0-9]+", (text or "").lower()))
        if any(os.path.basename(f).lower() in said for f in known):
            return None                 # a folder the planner didn't fill in: left as before
        if self.context.last("folder") or any(s.action.tool == "ask_user" for s in steps) or \
                any(s.ok and s.action.tool in ("new_terminal", "start_claude", "run_shell") and
                    ((s.action.args or {}).get("cwd") or (s.action.args or {}).get("path")) for s in steps):
            return None
        st = self._execute(Action("ask_user", {"question": "Which folder?"},
                                  why="Claude Code starts in a folder, and none was said (D98)"))
        steps.append(st)
        self._emit("step", st)
        ans = str(st.output or "").strip() if st.ok else ""
        if ans and _declines(ans):
            return None, "Okay, I didn't start Claude."
        clean = re.sub(r"^\W*(?:um+|uh+|oh|ok(?:ay)?|well|so|yeah|yes|let'?s\s+(?:do|go\s+with)|go\s+with|use|"
                       r"start\s+it|put\s+it)\b[\s,]*", "", ans, flags=re.I).strip().rstrip(".!?")
        clean = re.sub(r"\s+(?:one|please|thanks)$", "", clean, flags=re.I).strip()
        if not clean or self._ANY_FOLDER.search(clean) and not any(
                os.path.basename(f).lower() in clean.lower().split() for f in known):
            return Action("start_claude", {**action.args, "path": "~"}, why=action.why, id=action.id), ""
        from voxos.agent.rules import match_folder
        path = match_folder(clean, known)
        if not path:
            name = re.sub(r"^(?:in|inside|into|at)\s+(?:the\s+|my\s+)?", "", clean, flags=re.I)
            return None, f"Sorry, I couldn't find a folder called {name}."
        return Action("start_claude", {**action.args, "path": path}, why=action.why, id=action.id), ""

    _GENERIC_NAME_WORDS = {"file", "files", "thing", "things", "stuff", "document", "documents", "doc", "docs", "the",
                           "my", "this", "that", "one", "new", "old", "copy", "final", "draft", "pdf", "png", "jpg",
                           "txt", "untitled", "folder", "desktop", "downloads"}

    def _closest_file(self, failed: StepResult, text: str) -> StepResult | None:
        """open_file of a path that doesn't exist, in a folder that does: the one file there whose name shares a word
        (4+ letters) with the name guessed and with what the user said. None when there isn't exactly one."""
        a = failed.action
        if a.tool != "open_file" or "does not exist" not in str(failed.error or ""):
            return None
        path = str((a.args or {}).get("path") or "").rstrip("/")
        folder, name = os.path.dirname(path), os.path.basename(path)
        if re.search(r"\b[\w-]+\.[a-z0-9]{2,5}\b", text or "", re.I) and not re.search(r"\b[\w-]+\.(?:com|org|net|io)\b",
                                                                              text or "", re.I):
            return None                 # a file named whole ("open report.docx"): that one or none, not a near one
        said = set(re.findall(r"[a-z0-9]+", (text or "").lower()))
        want = {w for w in re.findall(r"[a-z0-9]+", os.path.splitext(name)[0].lower())
                if len(w) >= 4 and w not in self._GENERIC_NAME_WORDS and w in said}
        find = getattr(getattr(self.registry, "backend", None), "find_files", None)
        if not folder or not want or not callable(find):
            return None
        hits: set[str] = set()
        for w in want:
            try:
                hits |= {h for h in find(w) or [] if os.path.dirname(str(h).rstrip("/")) == folder}
            except Exception:
                return None
        if len(hits) != 1:
            return None
        step = self._execute(Action("open_file", {"path": hits.pop()}, why=a.why, id=a.id))
        return step if step.ok else None

    def _tab_is_app(self, failed: StepResult) -> StepResult | None:
        """switch_tab whose query is an app's name and fits no tab ("check my mail" planned as switch_tab "Mail"):
        that app brought to the front, which is what was meant. None for anything else."""
        a = failed.action
        if a.tool == "open_file" and "does not exist" in (failed.error or ""):
            # open_file ".../Notes.app" / ".../Notes" for "open notes": no such file, and the name is an app's
            q = re.sub(r"\.app$", "", str((a.args or {}).get("path") or "").rstrip("/").rsplit("/", 1)[-1], flags=re.I)
            q = q.strip().lower()
        elif a.tool != "switch_tab" or not re.match(r"no (?:open tab matches|browser tab is open)", failed.error or ""):
            return None
        else:
            q = str((a.args or {}).get("query") or "").strip().lower()
        app = next((x for x in self._installed() if x.lower() == q), None)
        if app is None:
            return None
        fn = getattr(getattr(self.registry, "backend", None), "running_apps", None)
        try:
            running = list(fn()) if callable(fn) else []
        except Exception:
            running = []
        tool = "focus_app" if app in running else "open_app"
        st = self._execute(Action(tool, {"name": app}, why=a.why, id=a.id))
        return st if st.ok else None

    def _no_such_tab(self, failed: StepResult) -> bool:
        """A tab asked for by name that isn't open ("close the reddit tab" with no reddit tab): nothing to do for that
        step, said in the reply; not a reason to plan again. A name that is an app is not this (see _tab_is_app)."""
        a = failed.action
        if a.tool not in ("switch_tab", "close_tab") or not (failed.error or "").startswith("no open tab matches"):
            return False
        q = str((a.args or {}).get("query") or "").strip().lower()
        return bool(q) and not any(x.lower() == q for x in self._installed())

    def _open_then(self, failed: StepResult, steps: list[StepResult]) -> StepResult | None:
        """A switch or a label in an app that isn't running ("System Settings is not running; open it first"), the app
        named in the step itself: that app opened, then the step again. When the step still fails, the app is quit
        again (it was opened only for that step), and the first failure stands. None when the error is another one."""
        m = _NOT_RUNNING.search(failed.error or "")
        app = str((failed.action.args or {}).get("app") or "")
        if not m or not app or m.group("app").strip().lower() != app.strip().lower() or \
                failed.action.tool not in ("set_toggle", "click_text"):
            return None     # a click or field by a read_ui path needs the app read first: the planner does that
        opened = self._execute(Action("open_app", {"name": app}, why=f"{app} has to be open for the next step"))
        if not opened.ok:
            return None
        again = self._execute(failed.action)
        if not again.ok:
            self._execute(Action("quit_app", {"name": app}, why=f"{app} was opened only for that step"))
            return None
        steps.append(opened)
        self._emit("step", opened)
        return again

    def _clear_dialog(self, failed: StepResult, steps: list[StepResult]) -> StepResult | None:
        m = _DIALOG.search(failed.error or "")
        if not m:
            return None
        buttons = [a or b for a, b in re.findall(r"'([^']+)'|\"([^\"]+)\"", m.group("buttons"))]
        pick = next((b for want in _CARRY_ON for b in buttons if b.lower() == want), None)
        if pick is None:
            return None
        steps.append(failed)
        self._emit("step", failed)
        answer = self._execute(Action("click", {"app": m.group("app"), "path": pick},
                                      why=f"answer {m.group('title')!r} so the request can go on"))
        steps.append(answer)
        self._emit("step", answer)
        if not answer.ok:
            return answer
        return self._execute(failed.action)

    _OPEN_ONE = re.compile(r"^\W*(?:(?:please|can\s+you|could\s+you|hey|ok(?:ay)?|now)[\s,]+)*(?:open|pull\s+up|bring\s+up|"
                           r"show\s+me)\s+(?P<what>[^,;]+?)[\s.!?]*$", re.I)

    def _open_the_one_found(self, action: Action, step: StepResult, text: str) -> StepResult | None:
        """The plan searched for the file an "open ..." request names and stopped to see the result: when the search
        found exactly one file and its name has every word searched for, that file is opened (the step run), else
        None. Only a request that is just the open (nothing after it), never a folder said."""
        m = self._OPEN_ONE.match(strip_wake(text or "").strip())
        if not m or re.search(r"\b(?:and|then|folder|directory|dir|app)\b", m.group("what"), re.I):
            return None
        hits = step.output if step.ok and isinstance(step.output, (list, tuple)) else []
        if len(hits) != 1:
            return None
        hit = str(hits[0]).rstrip("/")
        q = set(re.findall(r"[a-z0-9]+", str((action.args or {}).get("query") or "").lower()))
        name = set(re.findall(r"[a-z0-9]+", os.path.basename(hit).lower()))
        said = set(re.findall(r"[a-z0-9]+", m.group("what").lower()))
        tied = q & said or any(n.startswith(w) for n in name for w in said if len(w) >= 4)
        if not q or not q <= name or not tied:
            return None
        try:
            if self.registry.backend.resolve_dir(hit):
                return None                 # a folder: not what an "open the file" request named
        except Exception:
            pass
        return self._execute(Action("open_file", {"path": hit}, why=f"the one file found for {m.group('what')!r}"))

    def _reads_on(self, action: Action, step: StepResult, rest: list[Action]) -> bool:
        """A read-only command that worked, followed only by more read-only commands and the planner's done: the
        rest runs as planned, the reply says what each printed."""
        from voxos.learn.guard import _reads_only
        if action.tool != "run_shell" or not rest or rest[-1].tool != "done" or not _reads_only(action):
            return False
        if not isinstance(step.output, dict) or step.output.get("exit_code") != 0 or self._output_flagged(step):
            return False
        more = [a for a in rest if a.tool != "done"]
        return bool(more) and all(a.tool == "run_shell" and _reads_only(a) and
                                  not re.search(r"[{}<>]", str((a.args or {}).get("command") or "")) for a in more)

    def _said_folder_missing(self, step: StepResult, text: str) -> str | None:
        """The folder name a terminal / Claude / shell step failed on with no such folder anywhere, when that name is
        words the user said ("the photos project": /Users/user/Desktop/photos), else None. A folder the planner made
        up from words the user didn't say is left to the replan."""
        if step.action.tool not in ("new_terminal", "start_claude", "run_shell"):
            return None
        m = re.match(r"no folder named '([^']+)'|no such directory: (\S.*)$", str(step.error or ""))
        if not m:
            return None
        name = os.path.basename((m.group(1) or m.group(2)).strip().rstrip("/"))
        want = set(re.findall(r"[a-z0-9]+", name.lower())) - _PLACE_WORDS
        said = set(re.findall(r"[a-z0-9]+", (text or "").lower()))
        if not want or not want <= said:
            return None
        # not a folder the request itself makes ("make a folder called scratch and open a terminal in it")
        if re.search(r"\b(?:make|create|new|mkdir)\b[^,.]*\b(?:folder|directory|dir)\b", text or "", re.I):
            return None
        return name

    _searched_and_missing = staticmethod(_searched_and_missing)

    _output_flagged = staticmethod(_output_flagged)

    _parts_left = staticmethod(_parts_left)

    _looked_before_acting = staticmethod(_looked_before_acting)

    _independent_rest = staticmethod(_independent_rest)

    def _instead_of_missing(self, step: StepResult, rest: list[Action],
                            steps: list[StepResult]) -> tuple[StepResult | None, str | None]:
        """open_app failed for an app that isn't installed: ask once whether to use its website (or the browser that
        is installed); yes: (that step, None), and the rest of the plan goes on there; no or no answer: (None, what to
        say). (None, None): nothing to offer, the failure stands."""
        from voxos.agent import missing
        app = missing.missing_app(step.error)
        if not app:
            return None, None
        installed = self._installed()
        offer = missing.substitute(app, installed)
        if offer is None:
            return None, None
        question, instead = offer
        said = self._substitutes.get(app.lower())
        if said is None:
            answer = self._asked(question, f"{app} isn't installed")
            said = bool(answer) and bool(_YESISH.search(answer)) and not _declines(answer)
            self._substitutes[app.lower()] = said
            if not said:
                name = missing.spoken(app)
                return None, (f"Okay, I won't open {name}." if answer else
                              f"{name} isn't installed, so I didn't do anything.")
        elif not said:
            return None, "Okay."
        swap = self._execute(instead)
        if swap.ok and instead.tool == "open_app":
            missing.retarget(rest, app, str(instead.args["name"]))
        return swap, None
