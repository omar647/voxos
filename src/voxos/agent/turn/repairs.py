"""Repairs to a step a language-model planner proposed, before it runs: the same step with what was said put back
(the words of a message, a folder said by name, the tab in front, a file the planner mistook for an app ...), or a
question first (an app that isn't installed standing in for another). Each returns the step to run."""

from __future__ import annotations

import os
import re
import shlex
from voxos.agent.turn.common import _YESISH, _declines, is_cancel_phrase
from voxos.agent.turn.options import _pieces
from voxos.agent.turn.patterns import _READ_REF, _SHOW_IN_TERMINAL
from voxos.core.types import Action, StepResult
from voxos.voice.wake import strip_wake


def _shown_in_terminal(action: Action, text: str, steps: list[StepResult]) -> Action:
    """'show that file in a terminal': the command runs where the user can see it. The 7B ran 'cat <file>' with
    run_shell, out of sight, after its bare terminal was refused. Once a terminal has shown a command this turn,
    later commands are the agent's own reads and stay as written."""
    if action.tool not in ("run_shell", "open_file") or not _SHOW_IN_TERMINAL.search(text or ""):
        return action
    if any(s.ok and s.action.tool == "new_terminal" and (s.action.args or {}).get("command") for s in steps):
        return action
    if action.tool == "open_file":
        # "show that file in a terminal": in a terminal, not opened in its app as well (live: TextEdit too)
        path = str((action.args or {}).get("path") or "").strip()
        if not path or path.endswith("/") or not os.path.splitext(path)[1]:
            return action           # a folder: "open X in a terminal" is folder_in_terminal's
        return Action("new_terminal", {"command": f"cat {shlex.quote(path)}", "cwd": os.path.dirname(path)},
                      why=action.why, id=action.id)
    if not str((action.args or {}).get("command") or "").strip():
        return action
    return Action("new_terminal", dict(action.args), why=action.why, id=action.id)


def _options_named(action: Action, steps: list[StepResult]) -> Action:
    """'Which chapter do you want?' after a search found three: the question names them, so the user can pick
    (one question, with the options in it)."""
    if action.tool != "ask_user" or not steps:
        return action
    last = steps[-1]
    hits = next((s.output for s in reversed(steps) if s.action.tool == "find_files" and s.ok), None)
    if not isinstance(hits, list) or not 2 <= len(hits) <= 6 or \
            not any(s.action.tool == "find_files" for s in steps[-3:]) or last.action.tool == "ask_user":
        return action
    q = str((action.args or {}).get("question") or "").strip()
    names = [os.path.basename(str(h).rstrip("/")) for h in hits]
    if not q or any(n.lower() in q.lower() for n in names):
        return action
    listed = ", ".join(names[:-1]) + " or " + names[-1]
    q = re.sub(r"\s*(?:please\b.*)?$", "", q.rstrip("?. "), flags=re.I).rstrip("?. ,")
    return Action("ask_user", {**action.args, "question": f"{q}: {listed}?"}, why=action.why, id=action.id)


_GO_TO = re.compile(r"\b(?:(?:go|head|navigate|hop|jump|take\s+me|bring\s+me)\s+(?:over\s+)?to|visit)\s+"
                    r"(?:the\s+)?(?P<what>[\w.-]+(?:\s+[\w.-]+){0,2})", re.I)


_NEW_TAB = re.compile(r"\bnew\s+(?:browser\s+)?tab\b|\banother\s+tab\b|\bnew\s+window\b", re.I)


class StepRepairsMixin:
    """Mixed into Agent (agent/loop.py); see the module docstring."""

    _NO_WORDS = re.compile(r"(?:an?\s+)?(?:(?:quick|short|little|brief|small|new)\s+)?(?:message|text|msg|dm|note|line|"
                           r"text\s+message|message\s+for\s+you)", re.I)

    def _what_to_say(self, action: Action):
        """'shoot a quick message over to jordan': the 7B sent "quick message", the words that name the message, not
        its words. What to say is asked (as for "text jordan" alone) and the answer sent, the way that answer is read
        there (D60). None: not this; False: no answer, nothing sent."""
        if action.tool != "send_message" or self.ask is None:
            return None
        body = str((action.args or {}).get("text") or "").strip().strip(".!?\"' ")
        to = str((action.args or {}).get("to") or "").strip()
        if not to or not (not body or self._NO_WORDS.fullmatch(body)):
            return None
        answer = self._asked(f"What should I say to {to}?", "the message has no words of its own yet")
        if not answer or _declines(answer) or is_cancel_phrase(answer):
            return False
        from voxos.agent.messaging import answer_body, question_mark, spoken_punctuation
        words = question_mark(spoken_punctuation(answer_body(strip_wake(answer).strip() or answer.strip(), to)))
        return Action("send_message", {**action.args, "text": words}, why=action.why, id=action.id)

    def _email_words(self, action: Action, steps: list[StepResult]) -> Action:
        """'open the email from mom and add what she wants to my shopping note': the 7B wrote "what she wants" itself
        into the note, and show_email's output (sender and subject) never showed what the email says, so a re-ask
        couldn't do better. The email shown this turn is read (read_ui Mail) and what it says goes in, the sentences
        that read like instructions left out. Only right after show_email, with nothing read since."""
        key = {"add_to_note": "text", "create_note": "body", "send_message": "text"}.get(action.tool)
        if key is None:
            return action
        v = str((action.args or {}).get(key) or "").strip().rstrip(".!")
        if not v or not _READ_REF.fullmatch(v):
            return action
        last = next((s for s in reversed(steps) if s.ok and not s.skipped and
                     s.action.tool in ("show_email", "read_ui", "look", "run_shell", "find_files")), None)
        if last is None or last.action.tool != "show_email":
            return action
        from voxos.agent.reply import mail_shown
        from voxos.executors.safety import keep_data
        seen = self._execute(Action("read_ui", {"app": "Mail"}, why="read the email"))
        steps.append(seen)
        self._emit("step", seen)
        shown = mail_shown(seen.output) if seen.ok else None
        if not shown:
            return action
        words = " ".join(keep_data([x for x in re.split(r"(?<=[.!?])\s+", shown[1]) if x.strip()])).strip()
        if not words:
            return action
        return Action(action.tool, {**action.args, key: words}, why=action.why, id=action.id)

    _BARE_TEXT = re.compile(r"^\s*(?:it|that|this|those|these|the\s+same(?:\s+thing)?|same\s+thing|that\s+one|"
                            r"what\s+(?:it|that)\s+(?:says?|said)|what\s+you\s+(?:said|found|read)|the\s+answer|"
                            r"the\s+result|that\s+(?:answer|result|number|list))\s*[.!]?\s*$", re.I)

    def _bare_reference_text(self, action: Action, text: str, steps: list[StepResult]) -> Action:
        """The planner wrote the user's reference itself as the words to send or write ("text that to dad" ->
        send_message text "that"; "email it to nina" -> text "it"). Those words are what the last request read,
        wrote or sent: what VoxOS said it read, the note it made, the text it sent. Put right here from the
        conversation, instead of sending "that" (or asking the model again). Unknown referent: left as it is (the
        guards that follow ask about it)."""
        key = {"send_message": "text", "create_note": "body", "add_to_note": "text", "type_text": "text"}.get(
            action.tool)
        g = action.args or {}
        if action.tool == "set_field" and re.search(r"\b(?:body|message)\b", str(g.get("path") or ""), re.I):
            key = "value"
        if key is None or not self._BARE_TEXT.match(str(g.get(key) or "")):
            return action
        if any(s.ok and not s.skipped and s.action.tool in ("read_ui", "look", "run_shell", "show_email", "find_files")
               for s in steps):
            return action               # something was read this turn: the words come from it (guards below)
        value = self._last_turn_words()
        if not value:
            return action
        return Action(action.tool, {**g, key: value}, why=action.why, id=action.id)

    _SHOT_TO = re.compile(r"\b(?:to|in|into|on|under)\s+(?:my|the)\s+(?P<f>desktop|documents|downloads|pictures)"
                          r"(?:\s+folder)?\b", re.I)

    def _screenshot_where_said(self, action: Action, text: str) -> Action:
        """'take a screenshot and save it in my downloads folder' planned as a screenshot with no path: there."""
        if action.tool != "screenshot" or (action.args or {}).get("path"):
            return action
        m = self._SHOT_TO.search(text or "")
        if not m or not re.search(r"\bscreen\s?shot|\bscreen\s+grab|\bcapture\b", text or "", re.I):
            return action
        return Action("screenshot", {**(action.args or {}), "path": "~/" + m.group("f").capitalize()},
                      why=action.why, id=action.id)

    def _known_folder(self, action: Action) -> Action:
        """A folder the LLM wrote with a made-up parent ('/Users/user/Desktop/opengrid-main/website' for the user's
        answer 'the website one') is the known folder of that name, when exactly one known folder has it."""
        key = {"new_terminal": "cwd", "start_claude": "path", "run_shell": "cwd"}.get(action.tool)
        path = str((action.args or {}).get(key) or "").rstrip("/") if key else ""
        known = [f.rstrip("/") for f in getattr(self.context, "known_folders", []) or []]
        if not path.startswith("/") or not known or path in known:
            return action
        name = os.path.basename(path).lower()
        same = [k for k in known if os.path.basename(k).lower() == name]
        if len(same) != 1:
            return action
        try:
            if self.registry.backend.path_exists(path):
                return action           # a real folder of that name: the one written
        except Exception:
            pass
        return Action(action.tool, {**action.args, key: same[0]}, why=action.why, id=action.id)

    def _cwd_made_by_command(self, action: Action) -> Action:
        """'in the terminal make a folder called scratch in voxos ...' planned as new_terminal(cwd=.../voxos/scratch,
        command='mkdir -p scratch && ...'): the folder the command makes can't be where it runs. It runs in the
        folder above, which exists (the 7B repeated the same plan on each replan)."""
        if action.tool not in ("new_terminal", "run_shell"):
            return action
        g = action.args or {}
        cwd, cmd = str(g.get("cwd") or "").rstrip("/"), str(g.get("command") or "")
        if not cwd.startswith(("/", "~")) or not cmd:
            return action
        name, parent = os.path.basename(cwd), os.path.dirname(cwd)
        made = re.findall(r"\bmkdir\s+(?:-p\s+)?['\"]?([^\s'\";&|]+)", cmd)
        if not name or not parent or not any(os.path.basename(m.rstrip("/")) == name for m in made):
            return action
        try:
            bk = self.registry.backend
            if bk.path_exists(cwd) or not bk.path_exists(parent):
                return action
        except Exception:
            return action
        return Action(action.tool, {**g, "cwd": parent}, why=action.why, id=action.id)

    def _spaced_path_quoted(self, action: Action) -> Action:
        """'rm /Users/user/Desktop/Screenshot 2026-01-15 at 09.30.00.png': a path with spaces the LLM left unquoted
        splits into several arguments (rm would delete files called '2026-01-15' and 'at' if they were there). Words
        that are only a real path together, none of them a path alone, are quoted as one (worker 53)."""
        if action.tool not in ("run_shell", "new_terminal"):
            return action
        g = action.args or {}
        cmd = str(g.get("command") or "")
        if " " not in cmd or re.search(r"['\"\\$`]", cmd):
            return action
        try:
            exists = self.registry.backend.path_exists
        except Exception:
            return action
        cwd = str(g.get("cwd") or "")

        def real(p: str) -> bool:
            q = p if p.startswith("/") or not cwd else cwd.rstrip("/") + "/" + p
            try:
                return bool(exists(os.path.expanduser(q)))
            except Exception:
                return False
        parts = cmd.split(" ")
        out, i, changed = [], 0, False
        while i < len(parts):
            w = parts[i]
            if not w or re.match(r"^(?:[|&;<>]|-)", w) or real(w):
                out.append(w)
                i += 1
                continue
            hit = None
            for j in range(min(len(parts), i + 8), i + 1, -1):
                seg = parts[i:j]
                if any(re.match(r"^[|&;<>]", x) for x in seg[1:]):
                    continue
                if real(" ".join(seg)) and not any(real(x) for x in seg):
                    hit = j
                    break
            if hit:
                out.append("'" + " ".join(parts[i:hit]) + "'")
                i, changed = hit, True
            else:
                out.append(w)
                i += 1
        return Action(action.tool, {**g, "command": " ".join(out)}, why=action.why, id=action.id) if changed else action

    _shown_in_terminal = staticmethod(_shown_in_terminal)

    def _files_not_app(self, action: Action) -> list[str]:
        """'open my thesis chapter' planned as open_app 'Thesis Chapter': no such app, and no app by that name
        anywhere, but the user's files have those words. They are what was meant (one opened, several asked
        about). [] for a real app that isn't installed: that is a missing app, handled as one."""
        if action.tool != "open_app" or self.ask is None:
            return []
        name = str((action.args or {}).get("name") or "").strip()
        installed = {a.lower() for a in self._installed()}
        if not name or name.lower() in installed or not installed:
            return []
        from voxos.agent.rules import APP_ALIASES
        if name.lower() in APP_ALIASES or name.lower() in {v.lower() for v in APP_ALIASES.values()}:
            return []
        stems = [w[:-1] if w.endswith("s") and len(w) > 3 else w for w in _pieces(name) if len(w) >= 3]
        if not stems:
            return []
        try:
            pool = list(self.registry.backend.find_files(max(stems, key=len)))
        except Exception:
            return []
        hits = sorted(p for p in pool if all(s in p.lower() for s in stems) and "." in os.path.basename(p))
        return hits[:6]

    _options_named = staticmethod(_options_named)

    def _in_current_tab(self, action: Action, text: str) -> Action:
        """"go to X" with a browser open loads X in the tab in front, as a person typing it in the address bar does,
        so "go back" returns to the page before (decision D2). "open X", "in a new tab" / "a new tab with X" open a
        new tab as before."""
        said = getattr(self, "_said", "") or ""
        if action.tool != "open_url" or (action.args or {}).get("tab") or _NEW_TAB.search(text or "") or \
                _NEW_TAB.search(said):
            return action
        from urllib.parse import urlparse
        url = str(action.args.get("url") or "")
        host = (urlparse(url if "//" in url else "https://" + url).hostname or "").lower().removeprefix("www.")
        name = host.split(".")[0] if host else ""
        if not name or not any(name in re.sub(r"[\s.]", "", m.group("what").lower()) or
                               m.group("what").lower().split()[0] in host
                               for m in _GO_TO.finditer(text or "")):
            return action                  # this page wasn't the one said with "go to" ("go back to github" isn't)
        try:
            tabs = list(self.registry.backend.list_tabs() or [])
        except Exception:
            return action
        if not tabs:
            return action
        return Action("open_url", {**action.args, "tab": "current"}, why=action.why, id=action.id)

    def _ask_before_standing_in(self, action: Action, text: str) -> str | None:
        """An LLM step that uses something else for an app the user named and that isn't installed (its website, the
        other browser, Music for Spotify): asked first, once (decision D1). None: go on; else what to say instead."""
        if action.tool not in ("open_url", "open_app", "focus_app"):
            return None
        from voxos.agent import missing
        from voxos.agent.rules import APP_ALIASES, SITES
        installed = self._installed()
        if not installed:
            return None
        # apps people name; a site said by its name ("open youtube", "chatgpt") is a website, not a missing app
        catalog = {**{k: v for k, v in APP_ALIASES.items() if k not in SITES},
                   **{k: k.title() if k != "zoom.us" else k for k in missing.WEBSITES
                      if k not in APP_ALIASES and k not in SITES}}
        for app in missing.named_missing(text, installed, catalog):
            if not missing.stands_in_for(action, app, installed):
                continue
            said = self._substitutes.get(app.lower())
            if said is None:
                name = missing.spoken(app)
                what = (f"Open {name}'s website instead?" if action.tool == "open_url" else
                        f"Use {missing.spoken(str(action.args.get('name')))} instead?")
                answer = self._asked(f"{name} isn't installed. {what}", f"{app} isn't installed")
                said = bool(answer) and bool(_YESISH.search(answer)) and not _declines(answer)
                self._substitutes[app.lower()] = said
                if not said:
                    return (f"Okay, I won't open {name}." if answer else
                            f"{name} isn't installed, so I didn't do anything.")
            elif not said:
                return "Okay."
        return None
