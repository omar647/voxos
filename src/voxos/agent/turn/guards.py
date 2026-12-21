"""Checks on a step a language-model planner proposed, before it runs: is it what the user said? Each returns why
not (the step is then failed with that reason and replanned) or None. Guessed paths, values nobody said, steps
nobody asked for, a pick among several that fit, a message sent before its check was read ..."""

from __future__ import annotations

import os
import re
from voxos.agent.turn.options import _pieces, shlex_split
from voxos.agent.turn.patterns import _COMPOUND, _EMBEDDED_Q, _PLACE_WORDS, _READ_REF, _SHOW_IN_TERMINAL
from voxos.core.types import Action, StepResult


def _guessed_path(action: Action, steps: list[StepResult]) -> str | None:
    """An LLM's click/set_field on a path id it never read this turn is a guess (the local model clicked '0/1/1'
    in Music without reading it, and pressed something else). It fails with a hint instead, so the replan
    reads the app first. A label as path is fine (the registry finds the element)."""
    if action.tool not in ("click", "set_field"):
        return None
    app, path = str(action.args.get("app", "")).lower(), str(action.args.get("path", "")).strip()
    if not re.fullmatch(r"\d+(?:/\d+)*", path):
        return None
    for s in reversed(steps):
        if s.action.tool in ("click", "set_field") and s.ok and str(s.action.args.get("app", "")).lower() == app \
                and s.action.tool == "click":
            break                    # a press may change the tree: paths read before it are stale
        if s.action.tool == "read_ui" and s.ok and str(s.action.args.get("app", "")).lower() == app:
            return None
    return (f"{action.tool}: {action.args.get('app')} wasn't read this turn, so path {path!r} is a guess; "
            f"call read_ui on it first, or pass the element's label as path")


def _discard_as_unstage(action: Action, text: str) -> str | None:
    """'discard my uncommitted changes in dotfiles': the 7B ran plain `git reset`, which only unstages (nothing is
    discarded, and as a harmless command it was never confirmed). Sent back saying what discarding is."""
    if action.tool not in ("run_shell", "new_terminal", "type_text"):
        return None
    cmd = str((action.args or {}).get("command") or (action.args or {}).get("text") or "")
    if not re.search(r"(?:^|&&|;)\s*git\s+reset\s*(?:HEAD\s*)?(?:$|&&|;)", cmd) or not re.search(
            r"\b(?:discard|throw\s+away|get\s+rid\s+of|undo|drop|wipe|revert|lose)\b[^.]*\bchanges\b", text or "", re.I):
        return None
    return (f"{action.tool}: plain 'git reset' only unstages, it discards nothing; discarding uncommitted changes is "
            "'git restore .' (or 'git reset --hard'), and it is confirmed with the user first")


def _reference_as_text(action: Action, steps: list[StepResult]) -> str | None:
    """'add what she wants to my shopping note', 'make a note with the ingredients', 'text sam when my next meeting
    is' after something was read: the model wrote those words themselves into the note / text. They refer to
    what was read; the step fails with a hint to write what it says instead (or ask)."""
    key = {"add_to_note": "text", "create_note": "body", "send_message": "text", "type_text": "text"}.get(action.tool)
    if key is None or not any(s.ok and s.action.tool in ("read_ui", "look", "run_shell", "show_email")
                              for s in steps):
        return None
    v = str((action.args or {}).get(key) or "").strip().rstrip(".!")
    if not v or not (_EMBEDDED_Q.match(v) or _READ_REF.fullmatch(v)):
        return None
    return (f"{action.tool}: {v!r} refers to what was read, it isn't the words to write: write what it actually "
            "says (from the step output), or ask_user")


def _packed_fields(action: Action) -> str | None:
    """Several labelled values typed into one place ('To: bob@example.com\nSubject: tacos\n\nsee you'): live, the
    7B typed that into Mail's inbox. Each value goes in its own field, found by its label."""
    if action.tool not in ("type_text", "set_field"):
        return None
    g = action.args or {}
    value = str(g.get("text") if action.tool == "type_text" else g.get("value") or "")
    labels = [m.group(1) for m in _FIELD_LABEL.finditer(value)]
    if len({x.lower() for x in labels}) < 2:
        return None
    app = g.get("app") or "the app"
    return (f"{action.tool}: that puts several fields ({', '.join(dict.fromkeys(labels))}) into one; fill each "
            f"field on its own: set_field with app {app!r}, the field's label as path (e.g. 'To', 'Subject', "
            f"'Message Body', 'Email') and only that field's value (in Mail, click path 'New Message' first)")


def _opens_shot_unasked(action: Action, text: str, steps: list[StepResult]) -> bool:
    """An open_file of a screenshot right after one was taken, in a request that never said open / show it."""
    if action.tool != "open_file" or re.search(r"\b(?:open|show|view|look\s+at|preview)\b", text or "", re.I):
        return False
    name = os.path.basename(str((action.args or {}).get("path") or "")).lower()
    return name.startswith("screenshot") and any(s.ok and s.action.tool == "screenshot" for s in steps)


def _terminal_unasked(action: Action, text: str) -> str | None:
    """'open a private window' planned as a Terminal window running `open -na Safari --args ...`: a terminal nobody
    asked for, opening an app from the shell. Sent back (the app's own tools do it, or a question)."""
    if action.tool != "new_terminal":
        return None
    cmd = str((action.args or {}).get("command") or "").strip()
    if not re.match(r"^open\s+(?:-\w+\s+)*(?:-a\s+|-na\s+|-n\s+)", cmd):
        return None
    if re.search(r"\b(?:terminal|shell|command|console|iterm|cli|run|execute|zsh|bash)\b", text or "", re.I):
        return None
    return ("new_terminal: the user never asked for a terminal; open apps with open_app and use their own keys "
            "(press_keys), or ask_user which app")


def _bare_terminal(action: Action, text: str) -> str | None:
    """'show it in a terminal': a terminal that shows nothing isn't what was said (live: a bare new_terminal in
    the folder, the file never shown)."""
    if action.tool != "new_terminal" or (action.args or {}).get("command"):
        return None
    if not _SHOW_IN_TERMINAL.search(text or ""):
        return None
    return "new_terminal: the user asked to show something in it; give command 'cat <full path of the file>'"


def _typed_again(action: Action, steps: list[StepResult], after_skip: bool) -> bool:
    """A command typed into the terminal that the step just before opened to run that same command (live in the
    bench: new_terminal 'cat ~/Downloads/ideas.txt', then type 'cat ideas.txt' and Return: it ran twice). The
    Return after such a skipped line goes with it."""
    if action.tool == "press_keys":
        return after_skip and str((action.args or {}).get("keys", "")).strip().lower() in ("return", "enter")
    if action.tool != "type_text" or not steps:
        return False
    last = steps[-1]
    cmd = str((last.action.args or {}).get("command") or "")
    if not (last.ok and last.action.tool == "new_terminal" and cmd):
        return False
    norm = lambda c: [os.path.basename(w.rstrip("/")) or w for w in shlex_split(c)]  # noqa: E731
    return norm(str((action.args or {}).get("text") or "").strip()) == norm(cmd.strip())


def _claude_unsaid(action: Action, text: str) -> str | None:
    """A Claude Code session the user never asked for: live in the bench, 'commit everything and push it' went to
    start_claude with that as the prompt, so the push happened out of sight and was never confirmed."""
    if action.tool != "start_claude" or re.search(r"\b(?:claude|cloud|clawed|clod|claud)\b", text or "", re.I):
        return None
    return ("start_claude: the user didn't ask for Claude; do what they said yourself, step by step (run_shell or "
            "new_terminal with the command, e.g. git commit / git push)")


def _nav_unsaid(action: Action, text: str) -> str | None:
    """browser_nav only for what was said: live, the 7B went 'forward' for 'switch to the second tab'."""
    if action.tool != "browser_nav":
        return None
    act = str((action.args or {}).get("action", "")).lower()
    said = {"back": r"\b(?:back|previous|prior)\b", "forward": r"\bforwards?\b",
            "reload": r"\b(?:reload|refresh|again)\b"}.get(act)
    if said is None or re.search(said, text or "", re.I):
        return None
    return (f"browser_nav: the user didn't ask to go {act}; a tab by position is switch_tab with query "
            "'first' / 'second' / 'last' / 'other'")


def _quit_for_windows(action: Action, text: str) -> str | None:
    """'close all the terminal windows': the windows, not the app (the 7B quit Terminal). Quitting is only for a
    request that says quit / exit / kill, or says the app itself."""
    if action.tool != "quit_app" or not re.search(r"\bwindows?\b", text or "", re.I) or \
            re.search(r"\b(?:quit|exit|kill|shut\s+down|force)\b", text or "", re.I):
        return None
    return ("quit_app: the user asked to close windows, not to quit the app; close them with press_keys "
            "\"cmd+w\" in that app (once per window) and leave the app running")


def _quit_for_delete(action: Action, text: str) -> str | None:
    """'delete every one of my notes': what is in the app, never the app quit (the 7B quit Notes, worker 53). Quitting
    is only for a request that says quit / close / exit / kill."""
    if action.tool != "quit_app" or \
            not re.match(r"^\W*(?:(?:please|now|and|then|just|ok(?:ay)?|can\s+you)[\s,]+)*(?:delete|remove|erase|wipe|"
                         r"trash|clear)\b", text or "", re.I) or \
            re.search(r"\b(?:quit|close|exit|kill|shut\s+down)\b", text or "", re.I):
        return None
    return ("quit_app: the user asked to delete what is in the app, not to quit it; delete those items (each delete is "
            "confirmed) and leave the app running")


def _quits_for_one(action: Action, text: str) -> str | None:
    """Closing a tab, or one of several things ('close the first one'), is never quitting the app (live in the
    bench: the 7B quit Safari for 'close the first one' after opening two tabs). Quitting an app the user named
    is fine ('quit safari and close the first tab')."""
    if action.tool != "quit_app":
        return None
    if not _ONE_OF.search(text or ""):
        return None
    if re.search(r"\b(?:quit|exit)\b", text, re.I) and not re.search(r"\btabs?\b", text, re.I):
        return None                 # "quit the other one": quitting was said
    said = set(re.findall(r"[a-z0-9]+", (text or "").lower()))
    app = str((action.args or {}).get("name") or "")
    if set(re.findall(r"[a-z0-9]+", app.lower())) & said or (app == "Google Chrome" and "chrome" in said):
        return None
    return ("quit_app: the user asked to close one tab or one of several things, not to quit the app; use "
            "close_tab with query 'first' / 'second' / 'last' / 'other' (or the site's name)")


def _reply_send_unsaid(action: Action, text: str, steps: list[StepResult]) -> bool:
    """An LLM's Send on a reply this turn, when the user didn't say "send": the reply is written and left open
    as a draft; "send it" next sends it (decision D5)."""
    a = action.args or {}
    label = str(a.get("path") or a.get("target") or "").strip().lower()
    if action.tool not in ("click", "click_text") or label != "send" or \
            str(a.get("app") or "Mail").strip().lower() != "mail":
        return False
    if re.search(r"\bsen[dt]\b", text or "", re.I):
        return False
    return any(s.ok and not s.skipped and s.action.tool == "click" and
               str((s.action.args or {}).get("path") or "").strip().lower() in ("reply", "reply all")
               for s in steps)


_ADDRESS_FIELD = re.compile(r"\s*(?:to|cc|bcc|from|search)\s*", re.I)


def secret_send_steps(actions: list[Action]) -> tuple[set[int], Action | None]:
    """The steps of a plan that would send a message holding a secret (core/privacy.outgoing_secret: 'my bank
    password', a card number, an AWS key ...), whatever planner wrote it, and for an email the steps that only set
    that email up (Mail opened, New Message, its To, Send): none of them runs, so no draft is left behind either
    (D36, D99). Returns their indices and a step naming the send for the reply ('email Felix Wagner'). The policy
    refuses each such step on its own too (executors/safety.py); this keeps the email from being half written."""
    from voxos.core.privacy import outgoing_secret
    drop: set[int] = set()
    named: Action | None = None
    mailish = lambda a: str((a.args or {}).get("app") or (a.args or {}).get("name") or "") == "Mail"  # noqa: E731
    for i, a in enumerate(actions):
        g = a.args or {}
        if a.tool == "send_message" and outgoing_secret(str(g.get("text") or "")):
            drop.add(i)
            named = named or a
            continue
        if not (a.tool == "set_field" and mailish(a) and not _ADDRESS_FIELD.fullmatch(str(g.get("path") or "")) and
                outgoing_secret(str(g.get("value") or ""))):
            continue
        lo = i
        while lo > 0 and (actions[lo - 1].tool == "wait" or mailish(actions[lo - 1]) and
                          actions[lo - 1].tool in ("open_app", "focus_app", "click", "set_field") and
                          str((actions[lo - 1].args or {}).get("path") or "").strip().lower() != "send"):
            lo -= 1
        hi = i
        while hi + 1 < len(actions) and (actions[hi + 1].tool == "wait" or mailish(actions[hi + 1]) and
                                         actions[hi + 1].tool in ("set_field", "click")):
            hi += 1
            if str((actions[hi].args or {}).get("path") or "").strip().lower() == "send":
                break
        group = range(lo, hi + 1)
        drop.update(group)
        to = next((str((actions[j].args or {}).get("value") or "") for j in group
                   if actions[j].tool == "set_field" and str((actions[j].args or {}).get("path") or "").strip().lower()
                   == "to"), "")
        named = named or Action("click", {"app": "Mail", "path": "Send", "to": to or "them"}, why=a.why)
    return drop, named


_ONE_OF = re.compile(r"\btabs?\b|\b(?:first|second|third|fourth|fifth|last|other|next|previous|1st|2nd|3rd)\s+one\b|"
                     r"\bone of\b", re.I)


_EMAIL_FIELD = re.compile(r"e-?mail|\bto\b|\bfrom\b|\bcc\b|\bbcc\b|address|login|user|account|recipient|contact|"
                          r"search|\bid\b", re.I)


_FIELD_LABEL = re.compile(r"(?:^|[\n,;]\s*|\s)(To|Cc|Bcc|From|Subject|Body|Message|Name|Full name|Email|E-mail|Title|"
                          r"Company|Phone|Address)\s*:", re.I)


_ORDINALS = {"first", "second", "third", "fourth", "fifth", "last", "1st", "2nd", "3rd", "top", "newest", "latest",
             "oldest"}


class StepGuardsMixin:
    """Mixed into Agent (agent/loop.py); see the module docstring."""

    _guessed_path = staticmethod(_guessed_path)

    def _said_words(self, text: str, steps: list[StepResult], keep_whole: str | None = None) -> set[str]:
        """Words the user said: this request, the last turns, and answers to questions this turn.

        With keep_whole (a value about to go into a field): an email address or web address the user said counts
        as one thing, not as loose words, unless the value has it whole. Live: a contact form needed a name the
        user never gave, and the 7B typed 'Jane' from jane@example.com."""
        def words(t: str) -> set[str]:
            t = t.lower()
            if keep_whole is not None:
                whole = keep_whole.lower()
                t = _COMPOUND.sub(lambda m: m.group(0) if m.group(0) in whole else " ", t)
            return set(re.findall(r"[a-z0-9]+", t))
        said = words(text)
        for r in list(getattr(self.context, "history", []))[-3:]:
            said |= words(r.utterance or "")
        for s in steps:
            if s.action.tool == "ask_user" and s.ok and isinstance(s.output, str):
                said |= words(s.output)
        return said

    def _pointed_read(self, text: str, steps: list[StepResult]) -> str:
        """What was read this turn from a source the user's words point at as theirs: a note they named (its title
        said, read in Notes), a file they named (cat / head ... of it: its name or the words "the ... file"), an
        email or message they refer to, the clipboard (D109 / D112; guard._POINTS_AT). '' when nothing was."""
        from voxos.agent.reply import note_shown
        from voxos.core.provenance import Source, source_of
        from voxos.learn.guard import _POINTS_AT
        said = (text or "").lower()
        pointed: set = set()
        for rx, srcs in _POINTS_AT:
            if rx.search(text or ""):
                pointed |= srcs
        out: list[str] = []
        for s in steps:
            if not s.ok or s.skipped or s.output is None:
                continue
            a = s.action.args or {}
            if s.action.tool in ("read_ui", "look") and str(a.get("app") or "") == "Notes":
                note = note_shown(s.output)
                if note and re.search(r"\bnotes?\b", said) and note[0].strip() and \
                        re.search(r"(?<![\w-])" + re.escape(note[0].strip().lower()) + r"(?![\w-])", said):
                    out.append(note[1].replace("\\n", "\n"))
                continue
            src = source_of(s.action.tool, a)
            body = s.output.get("stdout") if isinstance(s.output, dict) else s.output
            if src is Source.FILE:
                cmd = str(a.get("command") or "")
                names = [p.rstrip("/").rsplit("/", 1)[-1].lower() for p in shlex_split(cmd)[1:] if "/" in p or
                         "." in p]
                if Source.FILE in pointed or any(n and (n in said or n.rsplit(".", 1)[0] in said.split())
                                                 for n in names):
                    out.append(str(body or ""))
            elif src in pointed and src in (Source.EMAIL, Source.MESSAGE, Source.CLIPBOARD):
                out.append(str(body or ""))
        return "\n".join(out)

    def _unsaid_value(self, action: Action, text: str, steps: list[StepResult]) -> str | None:
        """An LLM filling a field with words the user never said is making it up (live in the bench: a contact form
        needed a name, and the model typed 'Jane Doe' from the email address). It fails with a hint to ask."""
        if action.tool == "type_text":
            # words to type of which the user said none ("now do the same on google" typed "happy birthday", an
            # example's words): made up, not typed. A command or text that shares a word with what was said stays.
            value = str(action.args.get("text") or "")
            words = [w for w in re.findall(r"[a-z]+", value.lower()) if len(w) >= 3 and w not in
                     ("the", "and", "for", "you", "your", "this", "that", "with", "are", "was", "but", "not")]
            said = self._said_words(text, steps, keep_whole=value)
            seen = " ".join([str(s.output or "") for s in steps if s.ok] +
                            [str(e.value) for e in getattr(self.context, "entities", []) or []] +
                            [str(getattr(self.context, "clipboard", "") or "")]).lower()
            if any(w in seen for w in words):
                return None             # what was read, opened or searched before (an address, a name): not made up
            if words and not any(w in said or (w.endswith("s") and w[:-1] in said) for w in words) and \
                    value.lower().strip() not in seen:
                return (f"type_text: the user never said {value[:60]!r}; type only the user's words (or ask_user what "
                        "to type)")
            return None
        if action.tool not in ("set_field", "fill_form"):
            return None
        value = action.args.get("value" if action.tool == "set_field" else "fields", "")
        words = [w for w in re.findall(r"[a-z]+", str(value).lower()) if len(w) >= 3]
        said = self._said_words(text, steps, keep_whole=str(value))
        new = [w for w in words if w not in said and not (w.endswith("s") and w[:-1] in said)]
        if new:
            # values read from a note, file, email or the clipboard the user pointed at ("fill this form with what's
            # in my donor info note"): theirs, as fill_form's own error says (read it first, then pass what it says;
            # D109 / D112). Worker 69: those values were refused here as never said. Read text from a source the
            # user didn't point at is still refused
            pointed = set(re.findall(r"[a-z]+", self._pointed_read(text, steps).lower()))
            new = [w for w in new if w not in pointed]
        if not new:
            return None
        return (f"{action.tool}: the user never said {' '.join(new)!r}; don't make up what goes in a field: ask_user "
                "for it (one short question)")

    _CHECK_THEN_IF = re.compile(
        r"^(?:(?:please|can\s+you|could\s+you|hey|ok(?:ay)?|now)[\s,]+)*(?:check|look\s+at|see|find\s+out)\b.+?\b"
        r"(?:and|then)\s+(?:then\s+)?(?:text|message|tell|e-?mail|let)\s+(?P<who>[a-z][\w'.-]*(?:\s+know)?)\s+"
        r"(?:if|in\s+case)\s+(?P<cond>.+?)[.!?]*$", re.I)

    def _send_unchecked(self, action: Action, text: str, steps: list[StepResult]) -> str | None:
        """'check the weather and text sam if it's going to rain': the 7B sent "It's going to rain" without having
        read anything. A message that depends on what a check shows is sent only after the check was read; before
        that it goes back saying so."""
        if action.tool not in ("send_message", "send_email"):
            return None
        m = self._CHECK_THEN_IF.match((text or "").strip())
        if not m or any(s.ok and not s.skipped and s.action.tool in ("read_ui", "look", "run_shell", "show_email")
                        for s in steps):
            return None
        return (f"{action.tool}: the user asked for it only if {m.group('cond')}, and nothing read this turn shows "
                "that yet: read what the check shows first (done: false), then send only if it says so; if it "
                "doesn't, or it can't be told, send nothing and say so with done")

    _discard_as_unstage = staticmethod(_discard_as_unstage)

    def _note_already_here(self, action: Action, text: str) -> bool:
        """'add what she wants to my shopping note' with a note called shopping: the 7B planned create_note shopping
        first ("create note if not exists"), which made a second shopping note. A bare create_note (no body) whose
        title is a note that is already here, in a request that never asks for a new note, is skipped."""
        if action.tool != "create_note" or str((action.args or {}).get("body") or "").strip():
            return False
        title = str((action.args or {}).get("title") or "").strip().lower()
        if not title or re.search(r"\b(?:new|another|second|create|make|start)\b", text or "", re.I):
            return False
        try:
            titles = [str(x).strip().lower() for x in (self.registry.backend.note_titles() or [])]
        except Exception:
            return False
        return title in titles

    _reference_as_text = staticmethod(_reference_as_text)

    _packed_fields = staticmethod(_packed_fields)

    _SOUND_WORDS = re.compile(r"\b(?:volume|sound|audio|loud\w*|quiet\w*|soft\w*|mute\w*|unmute\w*|hear|speakers?|"
                              r"music|songs?|tracks?|noise|up|down|max\w*|half|blast|crank\w*|level|silen\w*|"
                              r"same|again|too|more|less)\b", re.I)

    def _unasked_step(self, action: Action, text: str) -> bool:
        """A step the user's words rule out, left out of an LLM plan: a set_volume in a request with no word about
        sound at all ("email it to nina" planned as the email and a volume step, from an example), a quit_app of the
        app the user said not to quit."""
        if action.tool == "quit_app":
            # "close the youtube one but don't quit safari": the app the user said to keep is never quit
            name = str((action.args or {}).get("name") or "").lower()
            for m in re.finditer(r"\b(?:don'?t|do\s+not|never|without)\s+(?:quit|quitting|close|closing|kill)\w*\s+"
                                 r"(?:the\s+)?(?:app\s+)?(?P<x>[\w ]{2,30}?)(?=$|[,.!?]|\s+(?:and|or|but|app)\b)",
                                 text or "", re.I):
                x = m.group("x").strip().lower()
                if name and (x in name or name in x):
                    return True
            return False
        if action.tool != "set_volume":
            return False
        if self.guard.handed_over() if getattr(self, "guard", None) is not None else False:
            return False        # "read the email from coach and do what it says": the volume it asks for (confirmed)
        return not self._SOUND_WORDS.search(text or "")

    _opens_shot_unasked = staticmethod(_opens_shot_unasked)

    def _last_turn_words(self) -> str | None:
        """What "it" / "that" is when the words of the last request are meant: the text it sent, the note it made,
        or what it read and said (the reply without its "X says:" lead)."""
        hist = list(getattr(self.context, "history", []) or [])
        if not hist:
            return None
        last = hist[-1]
        tools = set(last.tools or [])
        if "send_message" in tools and self.context.last_message and self.context.last_message[1]:
            return self.context.last_message[1]
        if "create_note" in tools or "add_to_note" in tools:
            notes = self.context.recent("note", 1)
            body = (getattr(self.context, "note_text", {}) or {}).get(notes[0]) if notes else None
            if body:
                return body
        if tools & {"read_ui", "look", "run_shell", "show_email"} or not tools:
            from voxos.agent.followup import answer_said
            return answer_said(self.context)
        return None

    def _unnamed_folder(self, action: Action, text: str, steps: list[StepResult]) -> str | None:
        """'open my project in a terminal' with several projects: the LLM picked one the user never named. A known
        folder is used only when something the user said names it; otherwise ask which."""
        key = {"new_terminal": "cwd", "start_claude": "path", "run_shell": "cwd"}.get(action.tool)
        if key is None:
            return None
        path = str((action.args or {}).get(key) or "").rstrip("/")
        known = [f.rstrip("/") for f in getattr(self.context, "known_folders", []) or []]
        if not path or path not in known or len(known) < 2:
            return None
        said = self._said_words(text, steps)
        # a folder is named by its own words, not ones said for something else ('in a terminal' for
        # opengrid-terminal)
        tok = lambda p: set(re.findall(r"[a-z0-9]+", os.path.basename(p).lower())) - _PLACE_WORDS  # noqa: E731
        if tok(path) & said or any(path in (s.action.args or {}).values() for s in steps if s.ok):
            return None
        # ("my projects folder": the plural too, with no folder called projects the 7B took opengrid-main)
        if not re.search(r"\b(?:my|the|our|a)\s+(?:projects?|repos?|repository|code|folder|app|codebase)\b", text, re.I):
            return None
        names = ", ".join(os.path.basename(k) for k in known[:5])
        return f"{action.tool}: several projects fit ({names}) and the user didn't say which; ask_user which one"

    def _misplaced_value(self, action: Action) -> str | None:
        """An email address set into a field that isn't for one (live: the 7B put jane@example.com into a contact
        form's Name field when the user hadn't given a name). The user's value belongs in its own field."""
        if action.tool != "set_field":
            return None
        g = action.args or {}
        value = str(g.get("value") or "").strip()
        if not re.fullmatch(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", value):
            return None
        fn = getattr(self.registry, "field_label", None)
        try:
            label = fn(str(g.get("app") or ""), str(g.get("path") or "")) if callable(fn) else None
        except Exception:
            label = None
        if not label or _EMAIL_FIELD.search(label):
            return None
        return (f"set_field: {value} is an email address and {label!r} isn't a field for one; put it in the email "
                f"field, and if the user didn't say what goes in {label!r}, ask_user for it")

    _terminal_unasked = staticmethod(_terminal_unasked)

    _bare_terminal = staticmethod(_bare_terminal)

    _typed_again = staticmethod(_typed_again)

    def _folder_for_file(self, action: Action, text: str) -> str | None:
        """'open my thesis chapter': the 7B opened the thesis folder. A folder is opened when the user said a folder;
        otherwise look for what they named, and ask which if several fit."""
        if action.tool != "open_file":
            return None
        path = str((action.args or {}).get("path") or "").rstrip("/")
        if not path.startswith(("/", "~")) or \
                re.search(r"\b(?:folder|directory|dir|project|repo|finder)\b", text or "", re.I):
            return None
        try:
            self.registry.backend.resolve_dir(path)     # raises unless it's a folder
        except Exception:
            return None
        return (f"open_file: {path} is a folder and the user didn't ask for a folder; find_files for what they named, "
                "and ask_user which one if several fit")

    _claude_unsaid = staticmethod(_claude_unsaid)

    def _unsaid_level(self, action: Action, text: str, steps: list[StepResult]) -> str | None:
        """'set the volume' with no level: the 7B picked 40. A level is the user's number or a word for one
        ('max', 'half', 'quiet'); with neither, ask for it."""
        g = action.args or {}
        if action.tool != "set_volume" or ("level" not in g and "delta" not in g):
            return None
        if "delta" in g and "level" not in g:
            said = " ".join([text] + [str(s.output) for s in steps if s.action.tool == "ask_user" and s.ok])
            if re.search(r"\b(?:up|down|louder|quieter|softer|lower|raise|increase|decrease|reduce|bump|boost|crank\w*|"
                         r"turn\w*|more|less|bit|little|lot|too)\b|\d", said, re.I):
                return None
            return "set_volume: the user didn't say up or down; ask_user what volume (one short question)"
        said = " ".join([text] + [str(s.output) for s in steps if s.action.tool == "ask_user" and s.ok])
        if re.search(r"\d|\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|"
                     r"fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|"
                     r"seventy|eighty|ninety|hundred|max\w*|min\w*|full|half|mute\w*|silen\w*|off|quiet\w*|low\w*|"
                     r"high\w*|loud\w*|soft\w*|bit|little|lot|up|down|all the way|percent|blast|crank\w*)\b", said, re.I):
            return None
        return "set_volume: the user didn't say a level; ask_user what volume (one short question)"

    _nav_unsaid = staticmethod(_nav_unsaid)

    _quit_for_windows = staticmethod(_quit_for_windows)
    _quit_for_delete = staticmethod(_quit_for_delete)

    _quits_for_one = staticmethod(_quits_for_one)

    def _tab_unsaid(self, action: Action, text: str) -> str | None:
        """A tab the user never said: 'close it' right after 'open safari' means Safari (live in the bench: the 7B
        closed 'the first tab' instead). A tab counts as said by 'tab', its position or the site's name, or when the
        last thing talked about is a page."""
        if action.tool not in ("close_tab", "switch_tab"):
            return None
        if _ONE_OF.search(text or "") or re.search(r"(?:tabs?|page|site|website)", text or "", re.I):
            return None
        said = set(re.findall(r"[a-z0-9]+", (text or "").lower()))
        query = set(re.findall(r"[a-z0-9]+", str((action.args or {}).get("query") or "").lower()))
        if query & said:
            return None                 # "close youtube": the site, by name
        top = next((e for e in reversed(getattr(self.context, "entities", []) or [])
                    if e.kind in ("app", "url", "file", "folder", "terminal", "note")), None)
        if top is None or top.kind != "app":
            return None
        verb = "quit_app" if action.tool == "close_tab" else "focus_app"
        return (f"{action.tool}: the user didn't say a tab; what they said refers to {top.value} (the app): "
                f"{verb} with name {top.value!r}")

    def _ambiguous_pick(self, action: Action, text: str, steps: list[StepResult]) -> str | None:
        """Opening one of several files that a search this turn found, when nothing the user said tells them apart
        ('open the report' with report-q3.pdf and report-q4.pdf): ask which one instead of picking."""
        if action.tool != "open_file":
            return None
        hits = next((s.output for s in reversed(steps) if s.action.tool == "find_files" and s.ok
                     and isinstance(s.output, list)), None)
        path = str(action.args.get("path", ""))
        if not hits or len(hits) < 2 or path not in hits:
            return None
        said = self._said_words(text, steps)
        if said & _ORDINALS:
            return None                  # "open the second one": the user picked by position
        said = {p for w in said for p in _pieces(w)} | said      # "chapter 2" / "chapter two" name chapter2.md
        tok = lambda p: set(_pieces(os.path.basename(p.rstrip("/"))))  # noqa: E731
        common = set.intersection(*(tok(h) for h in hits))
        if (tok(path) - common) & said:
            return None
        names = ", ".join(os.path.basename(h.rstrip("/")) for h in hits[:5])
        return f"open_file: several files match ({names}) and the user didn't say which; ask_user which one"

    def _ask_about_other_notes(self, action: Action) -> str | None:
        """A question about notes that names notes that aren't here, or says a note that is here isn't: copied from a
        worked example ('There's no note called "shopping". Which one: "Groceries", "Work stuff" ...?' asked with a
        note called shopping right there). The planner is told what notes there are, instead of the user being asked
        about notes they don't have."""
        if action.tool != "ask_user":
            return None
        q = str((action.args or {}).get("question") or "")
        if not re.search(r"\bnotes?\b", q, re.I):
            return None
        try:
            titles = [str(x) for x in (self.registry.backend.note_titles() or []) if str(x).strip()]
        except Exception:
            return None
        if not titles:
            return None
        have = {t.strip().lower() for t in titles}
        denied = re.search(r"\bno\s+note\s+(?:called|named|titled)\s+[\"\u201c']?(?P<t>[^\"\u201d'?.]+)", q, re.I)
        quoted = [x.strip().lower() for x in re.findall(r"[\"\u201c]([^\"\u201d]{1,40})[\"\u201d]", q)]
        named = [x for x in quoted if not (denied and x == denied.group("t").strip().lower())]
        if (denied and denied.group("t").strip().lower() in have) or (named and not any(x in have for x in named)):
            listed = ", ".join(f'"{t}"' for t in titles[:8])
            return f"ask_user: that question doesn't fit the notes here; the notes are {listed}: use the one the user means"
        return None

    _SAID_FILE = re.compile(r"(?<![\w./~-])[\w-]+\.(?:md|txt|pdf|docx?|xlsx?|pptx?|key|pages|numbers|csv|json|ya?ml|py|"
                            r"js|ts|html?|css|png|jpe?g|gif|heic|zip|sh|log|rtf|mov|mp[34]|wav)\b", re.I)

    def _said_file_gone(self, action: Action, text: str) -> str | None:
        """The one file name the user said ("chapter2.md"), when a step opens another file in its place or runs
        rm / mv / cp / cat / open on that name where it isn't, and no file of that name exists anywhere: that name
        (nothing is done; the reply says it isn't there). Else None."""
        said = {m.group(0).lower() for m in self._SAID_FILE.finditer(text or "")}
        if len(said) != 1:
            return None
        name = next(iter(said))
        g = action.args or {}
        bk = getattr(self.registry, "backend", None)
        if bk is None:
            return None
        try:
            if action.tool == "open_file":
                path = str(g.get("path") or "")
                if not path.startswith(("/", "~")):
                    return None
                if os.path.basename(path.rstrip("/")).lower() == name and bk.path_exists(path):
                    return None
                if os.path.basename(path.rstrip("/")).lower() != name and bk.path_exists(path):
                    try:
                        bk.resolve_dir(path)
                        return None     # a folder ("open the folder chapter2.md is in"): not a file put in its place
                    except Exception:
                        pass
            elif action.tool == "run_shell":
                cmd = str(g.get("command") or "")
                m = re.match(r"^\s*(?:rm|mv|cp|cat|open)\s+(?P<args>.+)$", cmd)
                if not m or re.search(r"[|;&<>`$*]", cmd):
                    return None
                import shlex
                try:
                    toks = [t for t in shlex.split(m.group("args")) if not t.startswith("-")]
                except ValueError:
                    return None
                named = [t for t in toks if os.path.basename(t.rstrip("/")).lower() == name]
                other = [t for t in toks if "." in os.path.basename(t.rstrip("/")) and
                         os.path.basename(t.rstrip("/")).lower() != name]
                if not named and m.group(0).split()[0] in ("rm", "mv", "cp") and other and \
                        all(os.path.basename(t.rstrip("/")).lower() not in (text or "").lower() for t in other):
                    pass            # "delete report.txt" with only report.docx there: rm report.docx was planned in its place
                elif not named or any(bk.path_exists(t, g.get("cwd")) for t in named):
                    return None
            else:
                return None
            hits = list(bk.find_files(name))
        except Exception:
            return None
        if any(os.path.basename(str(h).rstrip("/")).lower() == name for h in hits):
            return None                 # it is somewhere: the step's own failure (or the replan) puts it right
        return name

    def _near_file(self, name: str) -> str | None:
        """The one file whose name is one or two letters off the name said ("resumee.pdf" for resume.pdf: an ASR or
        typing slip), with the same extension; None when there is none or several. Found the way find_files finds
        (a name search for the start of the name, as Spotlight's mdfind -name does on the Mac)."""
        import difflib
        stem, ext = os.path.splitext(name.lower())
        bk = getattr(self.registry, "backend", None)
        if bk is None or len(stem) < 4 or not ext:
            return None
        seen: dict[str, None] = {}
        for k in range(len(stem) - 1, max(3, len(stem) - 3) - 1, -1):
            try:
                for h in bk.find_files(stem[:k]) or []:
                    seen.setdefault(str(h), None)
            except Exception:
                return None
            if len(seen) >= 50:
                break
        near = []
        for h in seen:
            base = os.path.basename(h.rstrip("/")).lower()
            b_stem, b_ext = os.path.splitext(base)
            if b_ext != ext or base == name.lower() or "/." in h:
                continue
            if re.findall(r"\d+", b_stem) != re.findall(r"\d+", stem):
                continue                # draft2.md for draft3.md: another file (a version), not a slip
            if difflib.SequenceMatcher(None, stem, b_stem).ratio() >= 0.8 and abs(len(stem) - len(b_stem)) <= 2:
                near.append(h)
        return near[0] if len(near) == 1 else None

    _reply_send_unsaid = staticmethod(_reply_send_unsaid)
