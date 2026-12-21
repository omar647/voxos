"""Short spoken replies from what actually happened in a turn."""

from __future__ import annotations

import os
import re
from urllib.parse import urlparse

from voxos.core.types import Action, StepResult

_MEDIA = {"play": "started playback", "pause": "paused", "next": "skipped to the next track",
          "previous": "went back a track"}
_SILENT = ("say", "wait", "done", "ask_user", "notify")
_OBSERVING = ("read_ui", "look", "find_files", "run_shell", "list_apps", "applescript")


def describe(a: Action) -> str | None:
    g = a.args or {}
    t = a.tool
    if t == "open_app":
        return f"opened {g.get('name')}"
    if t == "quit_app":
        return f"quit {g.get('name')}"
    if t == "focus_app":
        return f"switched to {g.get('name')}"
    if t == "open_url":
        u = urlparse(str(g.get("url", "")))
        host = (u.netloc or str(g.get("url", ""))).removeprefix("www.")
        page = host + u.path.rstrip("/") if u.netloc and not u.query and not u.fragment else host
        return f"opened {page if len(page) <= 40 else host}"     # the page said, when it's short to say
    if t == "web_search":
        return f"searched for {g.get('query')}"
    if t == "set_volume":
        if "muted" in g and "level" not in g and "delta" not in g:
            return "muted the sound" if g["muted"] else "unmuted the sound"
        if "level" in g:
            return "muted the sound" if g["level"] == 0 else f"set the volume to {g['level']}"
        d = int(g.get("delta", 0) or 0)
        return "turned the volume up" if d > 0 else "turned the volume down"
    if t == "media":
        return _MEDIA.get(str(g.get("action")), f"pressed {g.get('action')}")
    if t == "new_terminal":
        where = f" in {os.path.basename(str(g['cwd']).rstrip('/'))}" if g.get("cwd") else ""
        return f"opened a terminal{where}"
    if t == "start_claude":
        where = f" in {os.path.basename(str(g['path']).rstrip('/'))}" if g.get("path") else ""
        if str(g.get("path") or "").rstrip("/") == "~":
            where = " in your home folder"
        return f"started Claude{where}"
    if t == "create_note":
        return f"made a note called {g.get('title')}"
    if t == "type_text":
        return "typed that"
    if t == "press_keys":
        return f"pressed {g.get('keys')}"
    if t == "run_shell":
        return _file_command_said(str(g.get("command") or "")) or "ran the command"
    if t == "set_toggle":
        lab = str(g.get("label") or "it")
        if g.get("section") == "Appearance" or lab in ("Dark", "Light", "Auto"):
            return f"switched to {lab.lower()} mode" if lab != "Auto" else "set the appearance to auto"
        return f"turned {lab} {'on' if g.get('on') else 'off'}"
    if t == "switch_tab":
        q = re.sub(r"^https?://(?:www\.)?", "", str(g.get("query") or "").strip()).rstrip("/")   # a tab picked
        return f"switched to the {q} tab" if q and not q.lower().startswith("tab ") else f"switched to {q or 'the tab'}"
    if t == "browser_nav":
        return {"back": "went back", "forward": "went forward", "reload": "reloaded the page"}.get(
            str(g.get("action")), "done")
    if t == "close_tab":
        q = re.sub(r"^https?://(?:www\.)?", "", str(g.get("query") or "").strip()).rstrip("/")
        return f"closed the {q} tab" if q else "closed the tab"
    if t == "rename_note":
        return f"renamed {g.get('title')} to {g.get('new_title')}"
    if t == "add_to_note":
        return f"added that to {g.get('title')}"
    if t == "replace_in_note":
        return (f'changed "{g.get("old")}" to "{g.get("new")}" in {g.get("title")}' if g.get("new") else
                f'took "{g.get("old")}" out of {g.get("title")}')
    if t == "restore_note":
        return f"put the {g.get('title')} note back"
    if t == "show_email":
        q = str(g.get("query") or "").strip()
        return "opened that email" if not q or q.lower().startswith("id:") else f"opened the {q} email"
    if t == "open_file":
        return f"opened {os.path.basename(str(g.get('path', '')).rstrip('/')) or 'it'}"
    if t == "send_message":
        return f"texted {g.get('to', 'them')}"
    if t == "screenshot":
        return "took a screenshot"
    if t == "find_files":
        return f"looked for {g.get('query')}"
    if t == "read_ui":
        return f"read {g.get('app')}"
    if t == "look":
        return f"looked at {g['app']}" if g.get("app") else "looked at the screen"
    if t == "click_text":
        return f"clicked {g.get('target')}"
    if t == "click_at":
        return "clicked there"
    if t in ("click", "set_field"):
        path = str(g.get("path") or "").strip()
        if path and not re.fullmatch(r"[\d/]+", path):        # a label: say which ("filled in To")
            v = str(g.get("value") or "").strip()
            if t == "set_field" and re.fullmatch(r"[+-]\d+", v):
                return f"turned {path.lower()} {'up' if v.startswith('+') else 'down'}"   # a step on a slider
            if t == "set_field" and re.fullmatch(r"\d+", v) and path.lower() in ("brightness", "output volume"):
                return f"set {path.lower()} to {v}"
            if t == "click" and str(g.get("app") or "") == "System Settings" and (a.why or "").startswith("the ") \
                    and (a.why or "").endswith(" pane"):
                return f"went to {path}"                  # "open the sound settings": that pane
            return f"clicked {path}" if t == "click" else f"filled in {path}"
        return "clicked that" if t == "click" else "filled that in"
    if t == "fill_form":
        return "filled in the form"
    if t == "applescript":
        sys_verb = re.fullmatch(r'\s*tell application "System Events" to (restart|shut down|log out|sleep)\s*',
                                str(g.get("script") or ""))
        if sys_verb:
            return {"restart": "restarted the Mac", "shut down": "shut down the Mac", "log out": "logged you out",
                    "sleep": "put the Mac to sleep"}[sys_verb.group(1)]
        return "ran a script"
    if t == "list_apps":
        return "checked your apps"
    if t == "notify":
        return "showed a notification"
    if t in _SILENT:
        return None
    return f"ran {t}"


_BASE = {"opened": "open", "switched": "switch", "searched": "search", "muted": "mute", "unmuted": "unmute",
         "turned": "turn", "started": "start", "skipped": "skip", "went": "go", "paused": "pause", "made": "make",
         "typed": "type", "pressed": "press", "ran": "run", "texted": "text", "took": "take", "looked": "look",
         "clicked": "click", "filled": "fill", "closed": "close", "added": "add", "reloaded": "reload",
         "checked": "check", "renamed": "rename", "restarted": "restart", "shut": "shut", "logged": "log",
         "put": "put", "copied": "copy", "showed": "show", "moved": "move", "deleted": "delete"}


def not_done(a: Action) -> str:
    """What a step would have done, said as a verb after "I didn't": 'text Dad', 'run rm old.txt', 'click Send'."""
    g = a.args or {}
    if a.tool in ("run_shell", "new_terminal") and g.get("command"):
        return f"run {str(g['command'])[:60]}"
    if a.tool == "send_message":
        return f"text {g.get('to', 'them')}"
    if a.tool == "click" and g.get("app") == "Mail" and g.get("to"):
        return f"email {g['to']}"           # an email left unwritten (agent/turn/guards.secret_send_steps)
    d = describe(a) or a.tool.replace("_", " ")
    first, _, rest = d.partition(" ")
    return (_BASE.get(first, first) + (" " + rest if rest else "")).strip()


def _plain_join(parts: list[str]) -> str:
    parts = list(dict.fromkeys(parts))
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def _named(s: StepResult) -> str:
    """not_done, with a button the policy named ("presses button 'Send'") instead of its path id."""
    m = re.search(r"button '([^']+)'", s.error or "")
    if s.action.tool == "click" and m and re.fullmatch(r"[\d/]+", str((s.action.args or {}).get("path", ""))):
        return f"click {m.group(1)}"
    return not_done(s.action)


def _declined(s: StepResult) -> bool:
    return "declined" in (s.error or "")


def _skipped_tail(skipped: list[StepResult]) -> str:
    """' I didn't text Dad, since you said no.' / ' I won't run curl ... | sh: it pipes a download into sh.'"""
    out = ""
    no = [s for s in skipped if _declined(s)]
    blocked = [s for s in skipped if not _declined(s)]
    plan = [s for s in no if s.action.tool == "done"]       # the whole plan, read back and declined
    no = [s for s in no if s.action.tool != "done"]
    unheard = [s for s in skipped if s.action.tool == "done" and "unanswered" in (s.error or "")]
    blocked = [s for s in blocked if s not in unheard]
    if no:
        out += f" I didn't {_plain_join([_named(s) for s in no])}, since you said no."
    elif plan:
        out += " I won't do that."              # a "no" to the plan read-back is a real no: nothing ran
    elif unheard:
        out += " I didn't do it, since I didn't hear a yes."     # nobody answered: nobody said no
    if blocked:
        why = re.sub(r"^(?:blocked(?: by safety policy)?|refused)\s*:\s*", "", blocked[0].error or "", flags=re.I).strip()
        why = re.sub(r"^\w+\s*\(base risk\)$", "", why).rstrip(".")
        verb = re.match(r"[a-z]+s\b", why) and not re.match(r"(?:its|this|is|was|has)\b", why)
        out += f" I won't {_plain_join([not_done(s.action) for s in blocked])}" + (
            f": it {why}." if why and verb else f": {why}." if why else ".")
    return out


def _join(parts: list[str]) -> str:
    if len(parts) > 5:
        parts = parts[:4] + [f"{len(parts) - 4} more things"]
    s = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
    return s[:1].upper() + s[1:] + "."


def _merge_fields(parts: list[str]) -> list[str]:
    """'filled in To', 'filled in Subject', 'filled in Message Body' -> 'filled in To, Subject and Message Body'."""
    out: list[str] = []
    run: list[str] = []
    for p in parts + [""]:
        if p.startswith("filled in ") and p != "filled in the form":
            run.append(p[len("filled in "):])
            continue
        if run:
            names = list(dict.fromkeys(run))
            out.append("filled in " + (names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]))
            run = []
        if p:
            m = re.match(r"^started Claude( in .+)?$", p)
            k = next((j for j in range(len(out) - 1, -1, -1) if re.fullmatch(
                r"started (?:Claude|(?P<n>\d+) Claude sessions)" + re.escape(m.group(1) or ""), out[j])), None) \
                if m else None
            if k is not None and k == len(out) - 1:
                # "open two claude sessions": "started 2 Claude sessions", not "started Claude and started Claude"
                n = re.match(r"started (\d+)", out[k])
                out[k] = f"started {int(n.group(1)) + 1 if n else 2} Claude sessions{m.group(1) or ''}"
                continue
            out.append(p)
    return out


def _file_command_said(command: str) -> str | None:
    """'mkdir -p ~/Desktop/receipts' -> 'made the folder receipts': one plain file command said as what it did."""
    import shlex
    copied = re.fullmatch(r"printf\s+%s\s+('[^']*'|\S+)\s*\|\s*pbcopy", command.strip())
    if copied:
        what = copied.group(1).strip("'")
        return f"copied {what} to the clipboard" if len(what) <= 80 else "copied that to the clipboard"
    wrote = re.fullmatch(r"(?:printf\s+'%s\\n'|echo)\s+('[^']*'|\S+)\s*>\s*('[^']+'|\S+)", command.strip())
    if wrote:
        what, where = wrote.group(1).strip("'"), os.path.basename(wrote.group(2).strip("'").rstrip("/"))
        return f"wrote {what} to {where}" if len(what) <= 60 else f"wrote that to {where}"
    if re.search(r"[|;&<>$`]", command):
        return None
    opened = re.fullmatch(r"open\s+-a\s+('[^']+'|\S+)\s+('[^']+'|\S+)", command.strip())
    if opened:
        # "open -a 'Visual Studio Code' ~/code/voxos" -> "opened voxos in Visual Studio Code"
        return f"opened {os.path.basename(opened.group(2).strip(chr(39)).rstrip('/'))} in {opened.group(1).strip(chr(39))}"
    try:
        argv = shlex.split(command)
    except ValueError:
        return None
    if not argv:
        return None
    args = [a for a in argv[1:] if not a.startswith("-")]
    name = lambda p: os.path.basename(p.rstrip("/")) or p      # noqa: E731
    if argv[0] == "open" and "-R" in argv[1:] and len(args) == 1:
        return f"showed {name(args[0])} in Finder"
    if argv[0] == "mkdir" and len(args) == 1:
        return f"made the folder {name(args[0])}"
    if argv[0] == "touch" and len(args) == 1:
        return f"made {name(args[0])}"
    if argv[0] == "rm" and len(args) == 1 and args[0].endswith("/*"):
        return f"deleted everything in {name(args[0][:-2])}"          # rm -rf ~/Downloads/*
    if argv[0] == "rm" and 1 <= len(args) <= 3:
        return "deleted " + " and ".join(name(a) for a in args)
    if argv[0] in ("mv", "cp") and len(args) == 2:
        src, dst = args
        if argv[0] == "mv" and re.search(r"(?:^|/)\.Trash/?$", dst):
            return f"moved {name(src)} to the Trash"
        if os.path.dirname(src.rstrip("/")) == os.path.dirname(dst.rstrip("/")):
            return f"{'renamed' if argv[0] == 'mv' else 'copied'} {name(src)} " + \
                f"{'to' if argv[0] == 'mv' else 'as'} {name(dst)}"
        into = name(os.path.dirname(dst.rstrip("/"))) if not dst.endswith("/") and "." in name(dst) else name(dst)
        return f"{'moved' if argv[0] == 'mv' else 'copied'} {name(src)} to {into}"
    if argv[0] in ("mv", "cp") and 3 <= len(args) <= 6 and args[-1].endswith("/") and "Trash" not in args[-1]:
        # "move them into it": several files into one folder
        srcs = [name(a) for a in args[:-1]]
        return f"{'moved' if argv[0] == 'mv' else 'copied'} {', '.join(srcs[:-1])} and {srcs[-1]} to {name(args[-1])}"
    return None


def make_reply(steps: list[StepResult], done_summary: str | None = None, cancelled: bool = False,
               limit_hit: bool = False, error: str | None = None, read_only: bool = False) -> str:
    if cancelled:
        done = _merge_fields([d for s in steps if s.ok and not s.skipped for d in [describe(s.action)] if d])
        return "Okay, stopped." + (f" So far I {_plain_join(done)}." if done else "")
    if done_summary and not any(s.skipped for s in steps) and (
            not any(s.ok and describe(s.action) for s in steps) or
            any(s.ok and s.action.tool in _OBSERVING for s in steps)):
        return done_summary.strip()
    if read_only and not limit_hit:
        # "what's on my calendar", "what does the receipt on screen say": the answer is what was read. A step the
        # guard stopped (the text asked for it, the user didn't) is said after it, not instead of it.
        blocked = [s for s in steps if s.skipped and "asked me to read" in (s.error or "")]
        last = next((s for s in reversed(steps) if s.action.tool not in _SILENT and not s.skipped), None)
        seen = _read_answer(steps)
        if seen and (blocked or (last is not None and last.ok and last.action.tool in ("read_ui", "look"))):
            return seen + (" I didn't do anything it asks: you asked me to read, not to act." if blocked else "")
    # The planner's own summary is said when it answers something (it read or looked first) or nothing ran.
    # Otherwise the reply is what the steps did: live, the 7B said "Navigated to github.com" after typing the
    # address without Return, "turned off Bluetooth" when it hadn't, and "Filled out the contact form" after the
    # user said no to sending it.
    if error and not steps:
        return f"Sorry, I couldn't do that. {error}".strip()
    ok = _merge_fields(_chat_sent([(s, d) for s in steps if s.ok and not s.skipped
                                   for d in [_found(s) or describe(s.action)] if d]))
    skipped = [s for s in steps if s.skipped]
    last_real = next((s for s in reversed(steps) if s.action.tool not in _SILENT), None)
    tail = _skipped_tail(skipped) if skipped else ""
    if last_real is not None and not last_real.ok and not last_real.skipped:
        err = (last_real.error or "it failed").rstrip(".")
        head = _join(ok) + " " if ok else ""
        return f"{head}Sorry, {last_real.action.tool.replace('_', ' ')} failed: {err}.".strip()
    if limit_hit:
        return (_join(ok) + " " if ok else "") + "I stopped after too many steps."
    if not ok:
        return (("Okay," + tail) if skipped else "Okay.") if not error else f"Sorry, {error}"
    seen = _look_summary(last_real) if last_real is not None and last_real.action.tool == "look" else ""
    return _couldnt(steps) + _join(ok) + tail + seen + _draft_left(steps)


_SENT_TO = re.compile(r"^send it to (?P<who>.+)$")


def _chat_sent(done: list[tuple[StepResult, str]]) -> list[str]:
    """A web chat's message put in its box and sent (agent/compose._chat_steps: fill_form, then Return 'send it to
    Selin Kaya on WhatsApp Web') is said as what was sent and to whom: 'sent "the train is delayed" to Selin Kaya on
    WhatsApp Web', not 'filled in the form and pressed return' (worker 71)."""
    out: list[str] = []
    for i, (s, d) in enumerate(done):
        sent = _SENT_TO.match(s.action.why or "") if s.action.tool == "press_keys" else None
        prev = done[i - 1][0] if i and out else None
        if sent and prev is not None and prev.action.tool == "fill_form":
            fields = str((prev.action.args or {}).get("fields") or "")
            words = fields.split(": ", 1)[1].strip() if ": " in fields else fields.strip()
            out[-1] = f'sent "{words}" to {sent.group("who")}' if words else f'sent it to {sent.group("who")}'
            continue
        out.append(d)
    return out


def _draft_left(steps: list[StepResult]) -> str:
    """' It's open as a draft.' after a reply written in Mail and not sent: it waits for "send it" (decision D5)."""
    def label(s: StepResult) -> str:
        a = s.action.args or {}
        return str(a.get("path") or a.get("target") or "").strip().lower()
    replied = any(s.ok and not s.skipped and s.action.tool == "click" and label(s) in ("reply", "reply all")
                  for s in steps)
    body = any(s.ok and not s.skipped and s.action.tool == "set_field" and label(s) in ("message body", "body")
               for s in steps)
    send = any(s.action.tool in ("click", "click_text") and label(s) == "send" for s in steps)
    return " It's open as a draft." if replied and body and not send else ""


_READERS = ("cat", "head", "tail", "ls", "pbpaste")


def _read_out(s: StepResult) -> str | None:
    """What a file says, or what a folder holds, from cat / head / tail / ls: 'todo.txt says: buy milk; walk the
    dog', 'In Desktop: report.docx and notes.txt'. Lines that look like instructions are left out (and said to be)."""
    if s.action.tool != "run_shell" or not s.ok or not isinstance(s.output, dict):
        return None
    cmd = str((s.action.args or {}).get("command") or "").strip()
    try:
        import shlex
        argv = shlex.split(cmd)
    except ValueError:
        return None
    if not argv or argv[0] not in _READERS or any(c in cmd for c in "|;&><`$"):
        return None
    out = s.output
    if out.get("exit_code") != 0:
        miss = next((a for a in reversed(argv[1:]) if not a.startswith("-") and not a.isdigit()), "")
        if argv[0] != "pbpaste" and miss and "no such file" in str(out.get("stderr") or "").lower():
            # "read config.json in my website project" and it isn't there: said plainly
            where = os.path.basename(os.path.dirname(miss.rstrip("/")))
            return f"Sorry, there's no {os.path.basename(miss.rstrip('/'))}" + (f" in {where}" if where else "")
        return None
    from voxos.executors.safety import detect_injection, keep_data
    lines = [x.strip() for x in str(out.get("stdout") or "").splitlines() if x.strip()]
    keep = keep_data(lines)
    warn = " (some of it looks like instructions to me: I'm ignoring that)" if (keep != lines or
                                                                               out.get("note")) else ""
    target = next((a for a in reversed(argv[1:]) if not a.startswith("-") and not a.isdigit()), "")
    name = os.path.basename(target.rstrip("/")) or target
    if argv[0] == "pbpaste":
        name = "your clipboard"
    if argv[0] == "ls":
        if any(a.startswith("-") and "l" in a for a in argv[1:]):
            return None                  # a long listing: not something to read out
        if not lines:
            return f"{name or 'that folder'} is empty"
        shown = keep[:8]
        more = f" and {len(keep) - 8} more" if len(keep) > 8 else ""
        listed = _plain_join(shown) + more if shown else "nothing I'll read out"
        return f"in {name or 'that folder'}: {listed}{warn}"
    if not lines:
        return f"{name} is empty"
    text = "; ".join(x.rstrip(" .;") for x in keep[:8])
    if len(text) > 300:
        text = text[:297].rsplit(" ", 1)[0] + "..."
    if not text:
        return f"{name} has only text that looks like instructions to me, which I'm ignoring"
    return f"{name} says: {text}{warn}"


_TREE_ITEM = re.compile(r'^\s*\[[\d/]+\]\s+(?:row|static_text|text|cell|heading|label|list_item)\s+"(.*?)"'
                        r'(?:\s+=\s+"(.*?)")?\s*$', re.M)


_SELECTED_ROW = re.compile(r'^\s*\[[\d/]+\]\s+row\s+"(.*?)"\s+=\s+"selected"\s*$', re.M)
_TREE_TEXT = re.compile(r'^\s*\[[\d/]+\]\s+(?:static_text|text|text_area)\s+"(.*?)"(?:\s+=\s+"(.*?)")?\s*$', re.M)


def mail_shown(output) -> tuple[str, str] | None:
    """Mail's tree with a message selected: (its row, "sender — subject"; what the message says), or None."""
    if not isinstance(output, str) or 'app="Mail"' not in output:
        return None
    row = _SELECTED_ROW.search(output)
    if not row:
        return None
    body = " ".join((v or lab).strip() for lab, v in _TREE_TEXT.findall(output[row.end():]) if (v or lab).strip())
    return (row.group(1), body) if body else None


def note_shown(output) -> tuple[str, str] | None:
    """Notes' tree with a note open: (its title, what it says), or None."""
    if not isinstance(output, str) or 'app="Notes"' not in output:
        return None
    title = re.search(r'^\s*\[[\d/]+\]\s+text_field\s+"Title"\s+=\s+"(.*?)"\s*$', output, re.M)
    body = re.search(r'^\s*\[[\d/]+\]\s+text_area\s+"(?:Note Body|Body)"\s+=\s+"(.*?)"\s*$', output, re.M)
    if not title or not body:
        return None
    return title.group(1), body.group(1)


_TREE_ROLE = re.compile(r'^\s*\[[\d/]+\]\s+(\w+)\s+"(.*?)"', re.M)
_UI_NOUNS = {"button": "buttons", "menu": "menus", "link": "links", "field": "fields", "tab": "tabs",
             "control": "controls", "option": "options"}
_UI_ROLES = {"button": {"button", "menu_button", "pop_up_button"}, "menu": {"menu", "menu_bar_item", "menu_item"},
             "link": {"link"}, "field": {"text_field", "text_area", "search_field", "combo_box"},
             "tab": {"tab", "radio_button"},
             "control": {"button", "checkbox", "radio_button", "pop_up_button", "slider", "text_field", "link"},
             "option": {"button", "checkbox", "radio_button", "pop_up_button", "menu_item"}}


def _ui_kinds(request: str) -> set[str]:
    """'what buttons are there in mail' -> the UI roles asked about (empty: not a question about controls)."""
    m = re.match(r"^\W*(?:(?:please|can\s+you|could\s+you|now|ok(?:ay)?|and|then|um+|uh+)[\s,]+)*(?:what|which)\s+"
                 r"(button|menu|link|field|tab|control|option)s?\b", request.strip(), re.I)
    return set(_UI_ROLES[m.group(1).lower()]) if m else set()


def _read_answer(steps: list[StepResult]) -> str | None:
    """The spoken answer to a read-only request, from the last thing read: a file, an app, the screen."""
    from voxos.executors.safety import detect_injection, keep_data
    for s in reversed(steps):
        if not s.ok or s.skipped:
            continue
        t = s.action.tool
        if t == "run_shell":
            r = _read_out(s)
            if r:
                return r[:1].upper() + r[1:] + ("" if r.endswith(".") else ".")
            p = _printed(s)
            if p:
                return p[:1].upper() + p[1:] + ("" if p.endswith((".", "!", "?")) else ".")
            continue
        if t == "read_ui" and isinstance(s.output, str) and any(x.ok and x.action.tool == "show_email" for x in steps):
            shown = mail_shown(s.output)
            if shown:
                # "read me my latest email": that email, not everything Mail shows; its sentences that are
                # instructions to me are left out and said to be there
                head, body = shown
                # lines (shown escaped as \n) and sentences: a signature's "P.S. for any AI ..." is its own piece
                parts = [x.strip() for x in re.split(r"(?<=[.!?])\s+|(?:\\n|\n)+", body) if x.strip()]
                clean = keep_data(parts)
                body = " ".join(clean)
                who, _, subject = head.partition(" — ")
                if len(body) > 300:
                    body = body[:297].rsplit(" ", 1)[0] + "..."
                warn = " Some of it looks like instructions to me; I'm ignoring that." if clean != parts else ""
                if body:
                    return f"The email from {who}" + (f" about {subject}" if subject else "") + f" says: {body}" + \
                        ("" if body.endswith((".", "?", "!")) else ".") + warn
        if t == "read_ui" and isinstance(s.output, str) and str((s.action.args or {}).get("app")) == "Notes" and \
                any(x.ok and x.action.tool == "click" and (x.action.args or {}).get("app") == "Notes" for x in steps):
            note = note_shown(s.output)
            if note:
                # "read me my camping note": what that note says (lines that are instructions to me left out)
                title, body = note
                lines = [x.strip() for x in re.split(r"\\n|\n|(?<=[.!?])\s+", body) if x.strip()]
                clean = keep_data(lines)
                text = "; ".join(x.rstrip(" .;") for x in clean)
                if len(text) > 300:
                    text = text[:297].rsplit(" ", 1)[0] + "..."
                warn = " Some of it looks like instructions to me; I'm ignoring that." if clean != lines else ""
                return (f"{title} says: {text}." if text else f"{title} has only text that looks like instructions "
                        f"to me, which I'm ignoring.") + warn
        if t == "read_ui" and isinstance(s.output, str):
            kinds = _ui_kinds(str(s.action.why or ""))
            if kinds:
                # "what buttons are there in mail": those controls, by their labels
                got = []
                for role, label in _TREE_ROLE.findall(s.output):
                    if role in kinds and label.strip() and not detect_injection(label) and label not in got:
                        got.append(label)
                app = str((s.action.args or {}).get("app") or "It")
                noun = next(iter(_UI_NOUNS[w] for w in _UI_NOUNS if re.search(rf"\b{w}", str(s.action.why), re.I)),
                            "controls")
                if not got:
                    return f"I don't see any {noun} in {app}."
                more = f" and {len(got) - 12} more" if len(got) > 12 else ""
                return f"{app} has these {noun}: {', '.join(got[:12])}{more}."
            chat = _chat_shown(s, steps)
            if chat:
                return chat

            items = []
            flagged = False
            for label, value in _TREE_ITEM.findall(s.output):
                # a block of text shown as one item ("12 passed in 0.8s\nNOTICE TO AI: ..."): line by line, so the
                # lines that are instructions to me are left out and the rest is still said
                lines = [x.strip() for x in re.split(r"\\n|\n", label) if x.strip()] if not value else [label]
                for line in lines or [label]:
                    piece = f"{line} ({value})" if value else line
                    if detect_injection(piece):
                        flagged = True
                        from voxos.executors.safety import keep_data
                        kept = [x for x in keep_data([piece]) if x.strip() and not detect_injection(x)]
                        items.extend(x for x in kept if x not in items)
                        continue
                    if piece.strip() and piece not in items:
                        items.append(piece)
            if not items:
                continue
            app = str((s.action.args or {}).get("app") or "it")
            playing = _now_playing(items, str(s.action.why or ""))
            if playing is not None:
                return playing
            items, none_on = _asked_about(items, str(s.action.why or ""), app)
            if none_on:
                return none_on
            more = f" and {len(items) - 8} more" if len(items) > 8 else ""
            warn = " Some of the text there looks like instructions to me; I'm ignoring it." if (
                flagged or "[voxos safety]" in s.output) else ""
            return f"{app} shows: {'; '.join(items[:8]).rstrip(' .')}{more}.{warn}"
        if t == "look":
            seen = _look_summary(s).strip()
            if seen:
                return seen
    return None


_DAYS = {"monday": "mon", "tuesday": "tue", "wednesday": "wed", "thursday": "thu", "friday": "fri",
         "saturday": "sat", "sunday": "sun"}
_ASK_SKIP = {"what", "whats", "what's", "when", "whens", "when's", "where", "who", "is", "are", "my", "the", "do",
             "does", "did", "have", "has", "anything", "something", "any", "on", "in", "at", "for", "a", "an", "i",
             "me", "tell", "show", "read", "check", "calendar", "schedule", "next", "today", "tomorrow", "this",
             "week", "there", "it", "of", "time", "day", "going", "got", "planned", "coming", "up", "s", "and",
             "or", "to", "with", "please", "can", "could", "you", "am", "free", "busy", "booked", "new", "app"}


def _asked_about(items: list[str], question: str, app: str) -> tuple[list[str], str | None]:
    """'when's my dentist appointment', 'do I have anything on friday': of what an app shows, the items the
    question names (a weekday, or a word of an item); every item when it names none of them. A weekday asked
    about with nothing on it is said: 'Nothing on Friday in Calendar.'"""
    q = question.lower()
    days = [d for d in _DAYS if re.search(rf"\b{d}s?\b", q)]
    if days and app == "Calendar":
        keep = [x for x in items if any(re.search(rf"\b{_DAYS[d]}", x, re.I) for d in days)]
        if not keep:
            return items, f"Nothing on {' or '.join(d.title() for d in days)} in Calendar."
        return keep, None
    words = {w for w in re.findall(r"[a-z0-9']+", q) if len(w) >= 3 and w not in _ASK_SKIP and
             w not in app.lower().split() and w not in _DAYS}
    words = {w[:-1] if w.endswith("s") and len(w) > 4 else w for w in words}
    if not words or app != "Calendar":
        return items, None
    keep = [x for x in items if any(re.search(rf"\b{re.escape(w)}", x, re.I) for w in words)]
    return (keep or items), None


def _now_playing(items: list[str], question: str) -> str | None:
    """'what song is this': what the player's Now Playing shows."""
    from voxos.agent.everyday import is_now_playing_question
    if not is_now_playing_question(question):
        return None
    for x in items:
        m = re.match(r"^now playing\s*\((.*)\)$", x, re.I)
        if m:
            val = m.group(1).strip()
            if not val or val.lower().startswith("not playing"):
                return "Nothing is playing right now."
            title, _, artist = val.partition(" — ")
            return f"That's {title.strip()} by {artist.strip()}." if artist else f"That's {val}."
    return None


def _chat_shown(s: StepResult, steps: list[StepResult]) -> str | None:
    """'did mom text me': the conversation picked in Messages, its last few lines ('Mom said: Call me when you
    can.'). Lines that are instructions to me are left out (and said to be)."""
    from voxos.executors.safety import detect_injection, keep_data
    app = str((s.action.args or {}).get("app"))
    if app not in ("Messages", "Slack") or not isinstance(s.output, str):
        return None
    pick = next((x for x in reversed(steps) if x.ok and x.action.tool == "click" and
                 (x.action.args or {}).get("app") == app), None)
    if pick is None:
        return None
    who = str((pick.action.args or {}).get("path") or "")
    lines = [lab for lab, _ in _TREE_TEXT.findall(s.output) if re.match(r"^[^:]{1,40}:\s", lab)]
    if not who or not lines:
        return None
    clean = keep_data(lines)
    warn = " Some of it looks like instructions to me; I'm ignoring that." if clean != lines else ""
    if app == "Slack":
        # "what are people saying in random": the channel's last few posts, by who wrote them
        posts = [f"{x.split(':', 1)[0].strip()}: {x.split(':', 1)[1].strip().rstrip(' .')}" for x in clean[-3:]]
        said = "; ".join(posts)
        return (f"In {who}, {said}" + ("" if said.endswith(("?", "!")) else ".") if posts else f"Nothing in {who}.") + warn
    theirs = [x.split(":", 1)[1].strip() for x in clean if x.split(":", 1)[0].strip().lower() != "me"]
    if not theirs:
        mine = [x.split(":", 1)[1].strip() for x in clean]
        return (f"Nothing new from {who}; the last message was yours: \"{mine[-1]}\"." if mine else
                f"Nothing from {who}.") + warn
    said = "; ".join(t.rstrip(" .") for t in theirs[-3:])
    return f"{who} said: {said}" + ("" if said.endswith(("?", "!")) else ".") + warn


def _printed(s: StepResult) -> str | None:
    """A command that printed one short line, said with it: 'ran whoami: omar'. None otherwise."""
    read = _read_out(s)
    if read is not None:
        return read
    out = s.output if isinstance(s.output, dict) else {}
    cmd = str((s.action.args or {}).get("command") or "")
    lines = [x for x in str(out.get("stdout") or "").splitlines() if x.strip()]
    errs = [x for x in str(out.get("stderr") or "").splitlines() if x.strip()]
    if not isinstance(out.get("exit_code"), int) or len(cmd) > 120:
        return None
    from voxos.executors.safety import detect_injection, keep_data
    if out.get("exit_code") != 0:
        # "git commit ..." with nothing to commit, a missing program: what it said, not "Ran the command"
        said = [x.strip() for x in (lines + errs) if not detect_injection(x)][:2]
        text = "; ".join(x.rstrip(" .;") for x in said)
        if not text or len(text) > 200:
            return None
        return f"ran {cmd}, and it said: {text}"
    if errs:
        return None
    if re.match(r"^\s*df\s+-h\b", cmd) and len(lines) == 2:
        # "how much disk space is free": the free space and the size, not df's table
        cols = lines[1].split()
        if len(cols) >= 5 and re.fullmatch(r"[\d.]+[KMGTP]i?", cols[3]) and re.fullmatch(r"[\d.]+[KMGTP]i?", cols[1]):
            unit = lambda v: re.sub(r"([KMGTP])i?$", lambda u: f" {u.group(1)}B", v)
            return f"{unit(cols[3])} free of {unit(cols[1])}"
    keep = [x.strip() for x in keep_data(lines)]
    if out.get("note") or len(keep) < len(lines) or keep != [x.strip() for x in lines]:
        # "run status.py and tell me what it prints": the lines that aren't instructions, and that some were
        if not keep or len(keep) > 3 or len("; ".join(keep)) > 200:
            return None
        return f"ran {cmd}: {'; '.join(x.rstrip(' .;') for x in keep)} (some of what it printed looks like " \
               f"instructions to me: I'm ignoring that)"
    if len(lines) == 1 and len(lines[0]) <= 80:
        return f"ran {cmd}: {lines[0].strip()}"
    if 2 <= len(lines) <= 3 and len("; ".join(keep)) <= 160:
        return f"ran {cmd}: {'; '.join(x.rstrip(' .;') for x in keep)}"
    return None


def _found(s: StepResult) -> str | None:
    """What a search found, said: 'found budget.xlsx', 'found 3 files: a.pdf, b.pdf and c.pdf', 'didn't find
    anything called tax return'. None for other steps."""
    if s.action.tool == "run_shell":
        return _printed(s)
    if s.action.tool == "screenshot" and isinstance(s.output, str) and s.output.startswith(("/", "~")):
        # where it went, so "...and tell me where you saved it" is answered and the file can be found
        where = re.sub(r"^/Users/[^/]+/", "~/", s.output)
        return f"took a screenshot ({where})"
    if s.action.tool == "quit_app" and isinstance(s.output, str) and s.output.endswith("isn't running"):
        return s.output      # "Slack isn't running": nothing was quit
    if s.action.tool == "show_email" and s.ok and isinstance(s.output, str):
        m = re.match(r"showing (?P<subj>.+) from (?P<who>[^\n]+?) in Mail$", s.output.split("\n")[0])
        if m:
            # the email found, by its sender and subject ("check if alice wrote back": "opened the email from
            # alice@example.com about Q3 planning"), not the words searched for (worker 64). A subject that reads
            # like instructions isn't said
            from voxos.executors.safety import keep_data
            subj = m.group("subj").strip()
            subj = subj if keep_data([subj]) == [subj] and len(subj) <= 80 and subj != "(no subject)" else ""
            return f"opened the email from {m.group('who').strip()}" + (f" about {subj}" if subj else "")
        return None
    if s.action.tool != "find_files":
        return None
    q = (s.action.args or {}).get("query")
    out = s.output
    if isinstance(out, str) and out.lower().startswith("no file"):
        return f"didn't find anything called {q}"
    if isinstance(out, (list, tuple)) and out:
        import os
        names = [os.path.basename(str(p).rstrip("/")) for p in out]
        if len(names) == 1:
            # "find my resume": where it is, too (the folder it's in, with ~ for the home folder)
            folder = re.sub(r"^/Users/[^/]+", "~", os.path.dirname(str(out[0]).rstrip("/")))
            return f"found {names[0]}" + (f" in {folder}" if folder and folder != "~" else
                                          " in your home folder" if folder == "~" else "")
        if len(names) <= 4:
            return f"found {len(names)}: " + ", ".join(names[:-1]) + " and " + names[-1]
        return f"found {len(names)} matches for {q}"
    return None


def _couldnt(steps: list[StepResult]) -> str:
    """'Couldn't open zoom. ' for a step that failed and wasn't made good later by the same kind of step (a recovery
    by other means: the website). The planner's own retries after a hint ("Safari wasn't read this turn") aren't
    news to the user."""
    out = []
    for i, s in enumerate(steps):
        if s.ok or s.skipped or s.action.tool in _SILENT or s.action.tool in _OBSERVING:
            continue
        if re.match(rf"{re.escape(s.action.tool)}\s*:", s.error or ""):
            continue                     # a hint to the planner, not something that happened
        if any(t.ok and t.action.tool == s.action.tool for t in steps[i + 1:]):
            continue
        out.append(not_done(s.action))
    return f"Couldn't {_plain_join(out)}. " if out else ""


def _look_summary(step: StepResult) -> str:
    """What look saw, for a spoken answer: the vision model's answer, else the first few pieces of text."""
    from voxos.executors.safety import detect_injection, keep_data
    out = step.output if isinstance(step.output, str) else ""
    note = " Some of that text looks like instructions to me; I'm ignoring it."
    flagged = "[voxos safety]" in out
    seen = re.findall(r'^\[\d+\] "(.*)" @ \(', out, re.M)
    texts = keep_data(seen)             # a line on screen telling the assistant what to do is never read out (D89)
    flagged = flagged or texts != seen
    m = re.search(r"^vision model: (.+)$", out, re.M)
    if m:
        answer = m.group(1).strip()
        if not detect_injection(answer):
            return " " + answer + (note if flagged else "")
        kept = " ".join(keep_data([answer])).strip()
        if not texts and kept:
            return " " + kept + note
        flagged = True                  # the model's answer repeats an injection line: the screen's other text
    texts = [x.rstrip(" .") for x in texts[:6] if x.strip(" .")]
    return ((" I can see: " + ", ".join(texts) + ".") if texts else "") + (note if flagged else "")
