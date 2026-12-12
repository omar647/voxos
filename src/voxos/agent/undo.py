"""Taking back what VoxOS just did, and fixing a word in what it just wrote.

"undo that" / "oops go back" (decision D12): the last request's reversible steps are put back, newest first: a page
loaded in the tab goes Back, a new tab or a closed one is closed or opened again, a switch, the volume or playback
goes back the way it was, an app opened is quit, a line added to a note is taken out, a deleted note comes back
from Recently Deleted, a renamed note gets its name back. What can't be taken back (a text or an email sent, a
command run) is said plainly, never pretended.

"sorry I meant mark, not mike" right after adding "call mike" to a note (decision D9): that word, in that line, is
replaced in the note (replace_in_note) instead of adding the fixed line as a second one.
"""

from __future__ import annotations

import re

from voxos.core.types import Action, StepResult

_TALK = r"(?:(?:oops|whoops|woops|oh\s+no|oh|sorry|wait|no|nope|ugh|shoot|my\s+bad|actually|um+|uh+)[\s,.!]+)"
_UNDO = re.compile(
    rf"^{_TALK}*(?:(?:please|can\s+you|could\s+you)\s+)?(?:undo(?:\s+(?:that|it|this|the\s+last\s+(?:thing|one|step|"
    r"change)|what\s+you\s+(?:just\s+)?did))?|take\s+(?:that|it)\s+back|revert\s+(?:that|it|this)|reverse\s+(?:that|it)|"
    r"put\s+(?:it|that|everything)\s+back\s+(?:the\s+way\s+it\s+was|how\s+it\s+was))(?:\s+please)?[\s.!]*$", re.I)
# "go back" / "put it back" / "change it back" are the browser's Back or the volume's level as before when said
# plainly; after "oops" / "whoops" / "oh no" they take back what was just done
_OOPS_BACK = re.compile(r"^(?:(?:oops|whoops|woops|oh\s+no|my\s+bad|shoot|ugh|wait[\s,.!]+no|no[\s,.!]+wait|no[\s,.!]+no)[\s,.!]+)+(?:(?:please\s+)?(?:go|put\s+it|"
                        r"change\s+it|turn\s+it|set\s+it)\s+back|undo(?:\s+that|\s+it)?)(?:\s+please)?[\s.!]*$", re.I)

_FIX = [
    # "sorry I meant mark, not mike", "I meant call mark not mike", "it should be 3 pm, not 2"
    re.compile(rf"^{_TALK}*(?:i\s+meant|i\s+mean|i\s+said|it'?s|it\s+should\s+(?:be|say)|that\s+should\s+(?:be|say)|"
               r"make\s+(?:it|that))\s+(?P<new>[^,]+?)[\s,]+(?:and\s+)?not\s+(?P<old>.+?)[\s.!]*$", re.I),
    # "sorry I meant mark instead of mike"
    re.compile(rf"^{_TALK}*(?:i\s+meant|i\s+mean|i\s+said|make\s+it)\s+(?P<new>.+?)\s+instead\s+of\s+(?P<old>.+?)[\s.!]*$",
               re.I),
    # "sorry, not mike, mark" / "not mike, I meant mark"
    re.compile(rf"^{_TALK}+not\s+(?P<old>[^,]+?)\s*,\s*(?:but\s+|i\s+meant\s+|i\s+mean\s+)?(?P<new>.+?)[\s.!]*$", re.I),
]


def is_undo(text: str) -> bool:
    t = (text or "").strip()
    return bool(_UNDO.match(t) or _OOPS_BACK.match(t))


def word_fix(text: str) -> tuple[str, str] | None:
    """(new, old) for 'sorry I meant mark, not mike'; None otherwise."""
    t = (text or "").strip()
    for pat in _FIX:
        m = pat.match(t)
        if m:
            new, old = m.group("new").strip(" ,.'\""), m.group("old").strip(" ,.'\"")
            if new and old and new.lower() != old.lower() and len(old.split()) <= 6 and len(new.split()) <= 8:
                return new, old
    return None


def fixed_line(line: str, new: str, old: str) -> str | None:
    """'call mike' with ('mark', 'mike') -> 'call mark'; ('call mark', 'call mike') -> 'call mark'; None when old
    isn't in the line."""
    m = re.search(rf"(?<!\w){re.escape(old)}(?!\w)", line, re.I)
    if not m:
        return None
    return line[:m.start()] + new + line[m.end():]


def _label(a: Action) -> str:
    g = a.args or {}
    return str(g.get("path") or g.get("target") or "").strip()


# steps that only look, wait or talk: nothing to put back
_NOTHING = {"read_ui", "look", "list_apps", "find_files", "wait", "say", "ask_user", "done", "show_email", "focus_app",
            "list_tabs", "notify", "switch_tab"}


def inverse(step: StepResult, steps: list[StepResult]) -> Action | str | None:
    """The step that takes this one back; a string saying why it can't be; None when there is nothing to take back."""
    a, g, out = step.action, step.action.args or {}, str(step.output or "")
    t = a.tool
    if t in _NOTHING:
        return None
    if t == "open_url":
        if "current tab" in out:
            return Action("browser_nav", {"action": "back"}, why="undo: the page before")
        return Action("close_tab", {"query": str(g.get("url") or "")}, why="undo: close the tab it opened")
    if t == "web_search":
        return Action("close_tab", {}, why="undo: close the search")
    if t == "close_tab":
        m = re.match(r"closed (\S+)", out)
        return Action("open_url", {"url": m.group(1)}, why="undo: the tab closed, opened again") if m else \
            "the tab that was closed"
    if t == "browser_nav":
        back = {"back": "forward", "forward": "back"}.get(str(g.get("action") or "").lower())
        return Action("browser_nav", {"action": back}, why="undo: the page it was on") if back else None
    if t == "set_toggle":
        if "already" in out:
            return None
        if re.search(r"\b(?:dark|light)\b", str(g.get("label") or ""), re.I):
            other = "Light" if re.search(r"dark", str(g.get("label")), re.I) else "Dark"
            return Action("set_toggle", {**g, "label": other, "on": True}, why="undo: the appearance before")
        return Action("set_toggle", {**g, "on": not bool(g.get("on"))}, why="undo: the switch the way it was")
    if t == "set_volume":
        if g.get("muted") is not None and g.get("level") is None and g.get("delta") is None:
            return Action("set_volume", {"muted": not bool(g.get("muted"))}, why="undo: the sound the way it was")
        m = re.search(r"\(was (\d+)\)", out)
        return Action("set_volume", {"level": int(m.group(1))}, why="undo: the volume before") if m else None
    if t == "media":
        back = {"play": "pause", "pause": "play", "next": "previous", "previous": "next"}.get(str(out or g.get("action")))
        return Action("media", {"action": back}, why="undo: playback the way it was") if back else None
    if t == "open_app":
        if getattr(step, "was_running", True):
            return None                  # it was open already: bringing it forward changed nothing to put back
        return Action("quit_app", {"name": str(g.get("name") or "")}, why="undo: it wasn't open before")
    if t == "quit_app":
        return Action("open_app", {"name": str(g.get("name") or "")}, why="undo: it was open before")
    if t == "add_to_note":
        return Action("replace_in_note", {"title": str(g.get("title") or ""), "old": str(g.get("text") or ""), "new": ""},
                      why="undo: take out the line added")
    if t == "replace_in_note":
        if g.get("new"):
            return Action("replace_in_note", {"title": g.get("title"), "old": g.get("new"), "new": g.get("old")},
                          why="undo: the words before")
        return Action("add_to_note", {"title": g.get("title"), "text": g.get("old")}, why="undo: the line back")
    if t == "rename_note":
        return Action("rename_note", {"title": g.get("new_title"), "new_title": g.get("title")},
                      why="undo: the note's name before")
    if t == "restore_note":
        return f"putting back the {g.get('title')} note"
    if t == "click" and str(g.get("app") or "") == "Notes" and _label(a).lower() == "delete note":
        i = next((k for k, s in enumerate(steps) if s is step), len(steps))
        title = next((_label(s.action) for s in reversed(steps[:i]) if s.ok and s.action.tool == "click" and
                      str((s.action.args or {}).get("app") or "") == "Notes" and
                      _label(s.action).lower() not in ("delete note", "new note")), "")
        return Action("restore_note", {"title": title}, why="undo: the note back from Recently Deleted") if title \
            else "deleting the note"
    if t == "click" and (_label(a).lower() in ("new message", "reply", "reply all", "new note") or
                         str(g.get("app") or "") in ("Notes", "Mail") and _label(a).lower() != "send"):
        return None                      # picking a note or an email, opening a new message: nothing changed yet
    if t == "set_field" and str(g.get("app") or "") == "Mail":
        return None                      # a field of an email being written: the email isn't sent by it
    # anything else changed something that can't be taken back from here: said plainly
    if t == "send_message":
        return f"the text to {g.get('to')}: it was already sent"
    if t in ("click", "click_text") and _label(a).lower() == "send":
        return "the email: it was already sent"
    if t == "create_note":
        return f'making the "{g.get("title")}" note (say "delete the {g.get("title")} note" to delete it)'
    if t == "run_shell":
        back = _file_undo(str(g.get("command") or ""), g.get("cwd"))
        if back is not None:
            return back
    if t in ("run_shell", "new_terminal", "applescript", "start_claude"):
        return "a command that already ran"
    if t == "screenshot":
        return None
    return "that"


def _file_undo(command: str, cwd) -> Action | None:
    """A plain move / rename / to-the-Trash / new folder / copy VoxOS made, taken back: moved back, the empty folder
    or the copy removed (rm is confirmed like any delete). None for anything else (it can't be taken back here)."""
    import posixpath
    import shlex
    if re.search(r"[|;&<>$`]", command.replace("&&", "")) or "&&" in command:
        return None
    try:
        argv = shlex.split(command)
    except ValueError:
        return None
    args = [x for x in argv[1:] if not x.startswith("-")]
    if not argv or len(args) not in (1, 2):
        return None
    why = "undo: " + command
    if argv[0] == "mv" and len(args) == 2:
        src, dst = args
        if dst.endswith("/") or re.search(r"(?:^|/)\.Trash$", dst):
            dst = posixpath.join(dst.rstrip("/"), posixpath.basename(src))
        back = f"~/{shlex.quote(dst[2:])}" if dst.startswith("~/") else shlex.quote(dst)     # ~ left to expand
        return Action("run_shell", {"command": f"mv {back} {shlex.quote(src)}", **({"cwd": cwd} if cwd else {})},
                      why=why)
    if argv[0] == "mkdir" and len(args) == 1:
        return Action("run_shell", {"command": f"rmdir {shlex.quote(args[0])}", **({"cwd": cwd} if cwd else {})}, why=why)
    if argv[0] == "cp" and len(args) == 2 and not args[1].endswith("/"):
        return Action("run_shell", {"command": f"rm {shlex.quote(args[1])}", **({"cwd": cwd} if cwd else {})}, why=why)
    return None


def plan_undo(steps: list[StepResult]) -> tuple[list[Action], list[str]]:
    """(the steps that take the last request back, newest first; what can't be)."""
    done = [s for s in steps if s.ok and not s.skipped]
    acts: list[Action] = []
    cant: list[str] = []
    for s in reversed(done):
        inv = inverse(s, done)
        if isinstance(inv, Action):
            acts.append(inv)
        elif isinstance(inv, str) and inv not in cant:
            cant.append(inv)
    if any(a.tool != "quit_app" for a in acts) or cant:
        # the app opened to do it (System Settings for the switch, Notes for the note) stays open: what was asked
        # for is the change, not the app; "open spotify" alone, undone, quits it
        acts = [a for a in acts if a.tool != "quit_app" or a.why != "undo: it wasn't open before"]
    return acts, cant
