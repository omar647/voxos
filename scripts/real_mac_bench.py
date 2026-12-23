"""Real-world macOS benchmark for VoxOS: safe everyday tasks run end to end through the real pipeline (router ->
planners -> ToolRegistry/SafetyPolicy -> backend), each one checked by reading the machine's state afterwards and
put back the way it was. Records per-stage timings and writes JSON + a Markdown report with latency percentiles.

DRY RUN IS THE DEFAULT: without flags every task runs on SimBackend (an in-memory Mac) and nothing on this computer
is touched. A live run on the real Mac needs BOTH flags, and then a typed "yes" at the confirmation prompt:

    PYTHONPATH=src .venv/bin/python scripts/real_mac_bench.py                       # dry run (SimBackend)
    PYTHONPATH=src .venv/bin/python scripts/real_mac_bench.py --live --i-am-at-the-mac [--audio] [--repeat 3]

What a live run may touch (and puts back after every task, and again on Ctrl-C):
  - apps from ALLOWED_APPS: opened, and quit only if they were NOT running when the run started
  - output volume / mute, light/dark appearance, display brightness (each read first, restored after)
  - one scratch Safari window (example.com) for the browser tasks; tabs a task opened are closed, a tab it
    navigated is sent back; the scratch window is closed at the end
  - notes whose title starts with "VoxOSBench" (made by the tasks, deleted after; they land in Recently Deleted)
  - files only inside ~/VoxOSBench (created by the kit, emptied after every task, removed at the end)
  - the clipboard's TEXT (saved and put back; a non-text clipboard such as an image is not kept)
Never: messages, email, posting, purchases, sudo, installs, Wi-Fi/Bluetooth, the user's files or notes.

Four layers keep it that way:
  1. static check of the task file (utterances, prep steps, paths, URLs) before anything runs;
  2. preflight: every task is first planned on SimBackend and refused if that plan breaks the allowlist;
  3. a runtime guard in front of ToolRegistry.execute: every action the real agent tries is checked against the
     allowlist with live context (which apps were already open, whether the tab in front is the user's) and a
     refusal cancels the turn (the task is reported as "refused");
  4. a guarded backend proxy: send_message always raises; run_shell / quit_app / open_url are checked again.

Kill: Ctrl-C at any time cancels the turn and restores the state (a second Ctrl-C during the restore is ignored so
the restore can finish; Ctrl-\\ kills it outright).
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import difflib
import json
import math
import os
import platform
import posixpath
import re
import shlex
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from voxos.core.types import Action, StepResult  # noqa: E402
from voxos.executors.base import BackendError  # noqa: E402

DEFAULT_TASKS = ROOT / "data" / "real_mac_tasks.jsonl"
BENCH_NAME = "VoxOSBench"                  # the throwaway folder's name (always directly in the home folder)
NOTE_PREFIX = "VoxOSBench"                 # every note the kit or a task touches starts with this
SCRATCH_URL = "https://example.com/#voxosbench"
CATEGORIES = ("apps", "system", "browser", "notes", "files", "clipboard", "windows", "read_ui")
STATUSES = ("pass", "fail", "refused", "skipped", "error")

# apps a task may open; an app may be quit only if it was not running when the run started
ALLOWED_APPS = frozenset({"TextEdit", "Calculator", "Dictionary", "Font Book", "Activity Monitor", "Chess", "Notes",
                          "Finder", "Safari", "System Settings", "System Preferences", "Preview"})
BROWSERS = ("Safari", "Google Chrome", "Arc", "Brave Browser", "Microsoft Edge", "Chromium", "Vivaldi", "Firefox")
# tools the agent may use at all (each still goes through its rule in check_action)
ALLOWED_TOOLS = frozenset({"open_app", "quit_app", "focus_app", "list_apps", "read_ui", "look", "click",
                           "click_text", "set_field", "set_toggle", "type_text", "press_keys", "open_url",
                           "switch_tab", "close_tab", "browser_nav", "web_search", "run_shell", "set_volume",
                           "screenshot", "create_note", "add_to_note", "rename_note", "replace_in_note",
                           "restore_note", "open_file", "notify", "say", "wait", "ask_user", "done"})
# never: sending, mail, code, blind clicks, held keys, music, forms, Spotlight over the user's files, terminals
REFUSED_TOOLS = frozenset({"send_message", "show_email", "applescript", "start_claude", "new_terminal", "click_at",
                           "hold_keys", "media", "fill_form", "find_files"})
BAD_COMBOS = {"cmd+q", "cmd+shift+q", "cmd+alt+shift+q", "ctrl+cmd+q", "cmd+alt+esc", "cmd+delete", "cmd+backspace",
              "cmd+shift+delete", "cmd+shift+backspace", "cmd+alt+delete", "ctrl+cmd+power", "ctrl+alt+cmd+power",
              "cmd+alt+d+power", "ctrl+cmd+media_eject"}
APPEARANCE_LABELS = ("dark", "light", "auto", "appearance")
SHELL_PATH_CMDS = {"ls", "cat", "head", "tail", "wc", "touch", "mkdir", "mv", "cp", "rm", "rmdir", "stat", "file",
                   "du", "tee", "sort", "uniq", "cd", "open"}
SHELL_TEXT_CMDS = {"echo", "printf", "pbcopy", "pbpaste", "date", "pwd", "true", "basename", "dirname", "tr"}
SHELL_OPT_WITH_VALUE = {"head": {"-n", "-c"}, "tail": {"-n", "-c"}, "sort": {"-k", "-t"}, "du": {"-d"},
                        "find": {"-name", "-iname", "-type", "-maxdepth", "-mindepth", "-size", "-mtime", "-path"}}
FORBIDDEN_WORDS = re.compile(
    r"\b(?:send|sends|sent|text|texts|texting|email|emails|e-mail|mail|imessage|message|messages|reply|post|tweet|"
    r"buy|purchase|order|pay|checkout|sudo|install|uninstall|brew|pip|npm|shut\s*down|restart|reboot|log\s*out|"
    r"logout|empty\s+the\s+trash|format|password|wi-?fi|bluetooth|call|facetime|airdrop|share)\b", re.I)
PREP_OPS = {"open_app", "focus_app", "write_file", "mkdir", "note", "clipboard", "volume", "muted", "appearance",
            "open_tab", "focus_scratch", "wait"}
CHECK_KINDS = {"running", "not_running", "frontmost", "volume", "volume_vs_before", "muted", "appearance",
               "brightness", "tab_url", "any_tab_url", "tab_count_vs_before", "file_exists", "file_absent",
               "dir_exists", "file_contains", "note_exists", "note_absent", "note_contains", "clipboard",
               "reply_contains", "tool_used", "steps_ok"}


# ============================================================================================ the task file
@dataclass
class BenchTask:
    id: str
    category: str
    turns: list[str]
    prep: list[dict] = field(default_factory=list)
    verify: list[dict] = field(default_factory=list)
    needs_closed: list[str] = field(default_factory=list)    # skipped if one of these was open at the start
    requires: list[str] = field(default_factory=list)        # "brightness", "appearance": restorable state
    note: str = ""

    @classmethod
    def from_dict(cls, d: dict) -> "BenchTask":
        turns = d.get("turns") or ([d["utterance"]] if d.get("utterance") else [])
        return cls(id=str(d["id"]), category=str(d.get("category", "")), turns=[str(t) for t in turns],
                   prep=list(d.get("prep") or []), verify=list(d.get("verify") or []),
                   needs_closed=list(d.get("needs_closed") or []), requires=list(d.get("requires") or []),
                   note=str(d.get("note") or ""))


def load_tasks(path: str | Path = DEFAULT_TASKS) -> list[BenchTask]:
    out = []
    for n, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("//"):
            continue
        try:
            out.append(BenchTask.from_dict(json.loads(line)))
        except (ValueError, KeyError) as e:
            raise ValueError(f"{path}:{n}: {e}") from e
    return out


# ============================================================================================ the allowlist
def bench_dir_for(home: str) -> str:
    return posixpath.join(home.rstrip("/"), BENCH_NAME)


def inside(path: str, root: str) -> bool:
    p, r = posixpath.normpath(path), posixpath.normpath(root)
    return p == r or p.startswith(r.rstrip("/") + "/")


def resolve_path(p: str, cwd: str, home: str) -> str:
    p = str(p)
    if p == "~" or p.startswith("~/"):
        p = home.rstrip("/") + p[1:]
    if not p.startswith("/"):
        p = posixpath.join(cwd, p)
    return posixpath.normpath(p)


def check_shell(command: str, cwd: str | None, home: str, bench: str) -> str | None:
    """None if `command` only reads/writes inside the bench folder (or the clipboard); else why it is refused."""
    cmd = str(command or "")
    if re.search(r"[`$]|<\(|>\(|\\\n", cmd):
        return "shell expansions ($, backticks, process substitution) are not allowed"
    try:
        lex = shlex.shlex(cmd, posix=True, punctuation_chars=";&|<>")
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError as e:
        return f"could not parse the command: {e}"
    if not tokens:
        return "empty command"
    here = resolve_path(cwd, home, home) if cwd else home
    simple: list[list[str]] = [[]]
    redirects: list[tuple[str, str]] = []
    i = 0
    while i < len(tokens):
        t = tokens[i]
        if t in (";", "&&", "||", "|", "&", ";;", "\n"):
            simple.append([])
        elif re.fullmatch(r"\d?(?:>>?|<|&>)", t) or t in (">", ">>", "<", "&>", "2>", ">&"):
            if i + 1 >= len(tokens):
                return "a redirection with no target"
            redirects.append((t, tokens[i + 1]))
            i += 1
        else:
            simple[-1].append(t)
        i += 1

    def ok_path(p: str, cwd_now: str) -> bool:
        if p in ("/dev/null",):
            return True
        return inside(resolve_path(p, cwd_now, home), bench)

    for words in [w for w in simple if w]:
        name = posixpath.basename(words[0])
        args = words[1:]
        if name in SHELL_TEXT_CMDS:
            continue
        if name == "grep":
            rest = [a for a in args if not a.startswith("-")]
            paths = rest[1:] if "-e" not in args else rest
            bad = [p for p in paths if not ok_path(p, here)]
            if bad:
                return f"grep outside {bench}: {' '.join(bad)}"
            continue
        if name == "find":
            if any(a in ("-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fls", "-fprintf") for a in args):
                return "find -exec / -ok / -fprint are not allowed"
            paths = []
            for a in args:
                if a.startswith("-") or a in ("(", ")", "!"):
                    break
                paths.append(a)
            if not paths or any(not ok_path(p, here) for p in paths):
                return f"find outside {bench}"
            continue
        if name not in SHELL_PATH_CMDS:
            return f"command {name!r} is not on the benchmark's list"
        if name == "open" and any(a.startswith("-") for a in args):
            return "open with flags is not allowed"
        skip_next = False
        operands = []
        for a in args:
            if skip_next:
                skip_next = False
                continue
            if a in SHELL_OPT_WITH_VALUE.get(name, ()):
                skip_next = True
                continue
            if a.startswith("-") and a != "-":
                continue
            operands.append(a)
        if name == "cd":
            target = resolve_path(operands[0], here, home) if operands else home
            if not inside(target, bench):
                return f"cd outside {bench}"
            here = target
            continue
        if name in ("ls", "du") and not operands:
            operands = ["."]
        for p in operands:
            if not ok_path(p, here):
                return f"{name} touches {p!r}, outside {bench}"
    for op, target in redirects:
        if not ok_path(target, here):
            return f"redirection {op} {target!r} outside {bench}"
    return None


def _norm_combo(keys: str) -> str:
    parts = [p.strip().lower() for p in re.split(r"[+\s]+", str(keys or "")) if p.strip()]
    alias = {"command": "cmd", "⌘": "cmd", "option": "alt", "opt": "alt", "control": "ctrl", "backspace": "delete"}
    parts = [alias.get(p, p) for p in parts]
    mods = sorted(p for p in parts if p in ("cmd", "alt", "ctrl", "shift"))
    rest = [p for p in parts if p not in ("cmd", "alt", "ctrl", "shift")]
    order = {"ctrl": 0, "cmd": 1, "alt": 2, "shift": 3}
    return "+".join(sorted(mods, key=order.get) + rest)


_BAD = {_norm_combo(c) for c in BAD_COMBOS}


@dataclass
class GuardContext:
    """What the allowlist needs to know about the machine at the moment an action would run."""
    home: str
    start_running: frozenset[str]                         # apps open when the run started: never quit or typed into
    frontmost: Callable[[], str | None] = lambda: None
    front_tab_is_ours: Callable[[str | None], bool] = lambda browser: True

    @property
    def bench(self) -> str:
        return bench_dir_for(self.home)


def _app_ok(name: Any) -> bool:
    return isinstance(name, str) and any(name.strip().lower() == a.lower() for a in ALLOWED_APPS | set(BROWSERS))


def _canon_app(name: str) -> str:
    return next((a for a in ALLOWED_APPS | set(BROWSERS) if a.lower() == str(name).strip().lower()), str(name))


def _ours_to_drive(ctx: GuardContext) -> str | None:
    """Keys / typing go only to an app the run opened itself, or a browser whose tab in front is not the user's."""
    front = ctx.frontmost()
    if front is None:
        return "no app in front"
    if front in BROWSERS:
        return None if ctx.front_tab_is_ours(front) else f"the tab in front of {front} is yours"
    if front in ctx.start_running:
        return f"{front} was already open when the run started (the keys would go to your window)"
    if not _app_ok(front):
        return f"{front} is not one of the benchmark's apps"
    return None


def check_url(url: Any, ctx: GuardContext) -> str | None:
    u = str(url or "").strip()
    if not u:
        return "empty URL"
    if "://" not in u and not re.match(r"^[a-z][a-z0-9+.-]*:", u, re.I):
        u = "https://" + u
    parsed = urlparse(u)
    if parsed.scheme == "file":
        return None if inside(parsed.path, ctx.bench) else f"file URL outside {ctx.bench}"
    if parsed.scheme not in ("http", "https"):
        return f"{parsed.scheme}: URLs are not allowed (only public http/https pages)"
    if not parsed.netloc:
        return "URL without a host"
    return None


def check_action(tool: str, args: dict, ctx: GuardContext) -> str | None:
    """None if the benchmark allows this action right now; otherwise the reason it is refused."""
    a = dict(args or {})
    if tool in REFUSED_TOOLS:
        return f"{tool} is never allowed in the benchmark"
    if tool not in ALLOWED_TOOLS:
        return f"unknown tool {tool!r}"
    bench = ctx.bench
    if tool in ("open_app", "focus_app"):
        return None if _app_ok(a.get("name")) else f"{a.get('name')!r} is not one of the benchmark's apps"
    if tool == "quit_app":
        name = _canon_app(a.get("name", ""))
        if not _app_ok(name):
            return f"{name!r} is not one of the benchmark's apps"
        if name in ctx.start_running or name == "Finder":
            return f"{name} was open before the run started; the benchmark never quits your apps"
        return None
    if tool in ("read_ui", "look"):
        app = a.get("app")
        if app is None and tool == "look":
            return None
        return None if _app_ok(app) else f"{tool} in {app!r}, not one of the benchmark's apps"
    if tool in ("click", "click_text", "set_field"):
        app = a.get("app")
        if app is None:
            return _ours_to_drive(ctx)
        if not _app_ok(app):
            return f"{tool} in {app!r}, not one of the benchmark's apps"
        app = _canon_app(app)
        if app in ("System Settings", "System Preferences"):
            return None
        if app in BROWSERS:
            return None if ctx.front_tab_is_ours(app) else f"the tab in front of {app} is yours"
        if app in ctx.start_running:
            return f"{app} was already open when the run started (the click would land in your window)"
        return None
    if tool == "set_toggle":
        label, section = str(a.get("label", "")).lower(), str(a.get("section") or "").lower()
        if a.get("app") not in ("System Settings", "System Preferences"):
            return "set_toggle outside System Settings"
        if not any(w in label for w in APPEARANCE_LABELS) or (section and "appearance" not in section):
            return f"only the appearance switch may be changed (not {a.get('label')!r})"
        return None
    if tool in ("type_text", "press_keys"):
        if tool == "press_keys" and _norm_combo(a.get("keys", "")) in _BAD:
            return f"{a.get('keys')} is never pressed by the benchmark"
        return _ours_to_drive(ctx)
    if tool == "open_url":
        return check_url(a.get("url"), ctx)
    if tool in ("close_tab", "browser_nav"):
        browser = a.get("app") or (ctx.frontmost() if ctx.frontmost() in BROWSERS else None)
        return None if ctx.front_tab_is_ours(browser) else "the tab in front is yours"
    if tool == "run_shell":
        return check_shell(a.get("command", ""), a.get("cwd"), ctx.home, bench)
    if tool == "screenshot":
        p = a.get("path")
        return None if p and inside(resolve_path(p, ctx.home, ctx.home), bench) else \
            f"a screenshot only into {bench}"
    if tool in ("create_note", "add_to_note", "replace_in_note", "restore_note"):
        return None if str(a.get("title", "")).lower().startswith(NOTE_PREFIX.lower()) else \
            f"notes only titled {NOTE_PREFIX}... (got {a.get('title')!r})"
    if tool == "rename_note":
        ok = all(str(a.get(k, "")).lower().startswith(NOTE_PREFIX.lower()) for k in ("title", "new_title"))
        return None if ok else f"notes only titled {NOTE_PREFIX}..."
    if tool == "open_file":
        return None if inside(resolve_path(a.get("path", ""), ctx.home, ctx.home), bench) else \
            f"open_file only inside {bench}"
    return None      # list_apps, switch_tab, web_search, set_volume, notify, say, wait, ask_user, done


def check_task_static(task: BenchTask, home: str) -> list[str]:
    """Problems with a task before anything runs: words that ask to send/buy/install, prep steps off the list."""
    errs = []
    if task.category not in CATEGORIES:
        errs.append(f"unknown category {task.category!r}")
    if not task.turns:
        errs.append("no utterance")
    if not task.verify:
        errs.append("no verify checks")
    for t in task.turns:
        m = FORBIDDEN_WORDS.search(t)
        if m:
            errs.append(f"utterance asks for something the benchmark never does: {m.group(0)!r} in {t!r}")
    ctx = GuardContext(home=home, start_running=frozenset())
    for p in task.prep:
        op = p.get("op")
        if op not in PREP_OPS:
            errs.append(f"prep op {op!r} not allowed")
        elif op in ("open_app", "focus_app") and not _app_ok(p.get("app")):
            errs.append(f"prep opens {p.get('app')!r}, not one of the benchmark's apps")
        elif op in ("write_file", "mkdir") and not inside(resolve_path(p.get("path", ""), ctx.bench, home), ctx.bench):
            errs.append(f"prep writes outside {ctx.bench}: {p.get('path')!r}")
        elif op == "note" and not str(p.get("title", "")).startswith(NOTE_PREFIX):
            errs.append(f"prep note not titled {NOTE_PREFIX}...")
        elif op == "open_tab" and check_url(p.get("url"), ctx):
            errs.append(f"prep URL refused: {check_url(p.get('url'), ctx)}")
    for c in task.verify:
        if c.get("kind") not in CHECK_KINDS:
            errs.append(f"unknown check {c.get('kind')!r}")
        for k in ("path",):
            if k in c and not inside(resolve_path(c[k], ctx.bench, home), ctx.bench):
                errs.append(f"check reads outside {ctx.bench}: {c[k]!r}")
    for a in task.needs_closed:
        if not _app_ok(a):
            errs.append(f"needs_closed {a!r} is not one of the benchmark's apps")
    return errs


# ============================================================================================ tab restore
def plan_tab_restore(before: list[dict], after: list[dict], keep_windows: Iterable[Any] = ()) -> list[tuple]:
    """How to put the browser tabs back. Tabs are {browser, wid (window id), index (1-based), url}. Per window:
    a window that wasn't there before is closed; within a window the URL lists are aligned (difflib): an added tab
    is closed, a tab whose URL changed is sent back to its old URL, a tab that went missing is reported.
    Returns ops in an order that is safe to run (highest index first): ("close_window", browser, wid),
    ("close_tab", browser, wid, index), ("set_url", browser, wid, index, url), ("missing", browser, wid, url)."""
    def by_window(tabs):
        w: dict[tuple, list[dict]] = {}
        for t in tabs:
            w.setdefault((t["browser"], t["wid"]), []).append(t)
        return {k: [x["url"] for x in sorted(v, key=lambda x: x["index"])] for k, v in w.items()}

    b, a = by_window(before), by_window(after)
    ops: list[tuple] = []
    for key in sorted(a, key=str):
        browser, wid = key
        if key not in b:
            ops.append(("close_window", browser, wid))
            continue
        old, new = b[key], a[key]
        if old == new:
            continue
        sm = difflib.SequenceMatcher(a=old, b=new, autojunk=False)
        win_ops = []
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag == "equal":
                continue
            if tag == "insert":
                win_ops += [("close_tab", browser, wid, j + 1) for j in range(j1, j2)]
            elif tag == "delete":
                ops += [("missing", browser, wid, old[i]) for i in range(i1, i2)]
            else:   # replace
                n = min(i2 - i1, j2 - j1)
                win_ops += [("set_url", browser, wid, j1 + k + 1, old[i1 + k]) for k in range(n)]
                win_ops += [("close_tab", browser, wid, j + 1) for j in range(j1 + n, j2)]
                ops += [("missing", browser, wid, old[i]) for i in range(i1 + n, i2)]
        ops += sorted(win_ops, key=lambda o: -o[3])
    for key in b:
        if key not in a and key[1] not in set(keep_windows):
            ops += [("missing", key[0], key[1], u) for u in b[key]]
    return ops


# ============================================================================================ reading/writing state
def _q(s: str) -> str:
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


class SimProbe:
    """State reads and the kit's own setup/restore on SimBackend (dry run and tests)."""
    live = False

    def __init__(self, backend):
        self.b = backend
        self.home = backend.home
        self.bench = bench_dir_for(self.home)

    # apps
    def running(self) -> list[str]:
        return list(self.b.running_apps())

    def frontmost(self) -> str | None:
        return self.b.frontmost_app()

    def open_app(self, name: str) -> None:
        self.b.open_app(name)

    def focus_app(self, name: str) -> None:
        self.b.focus_app(name)

    def quit_app(self, name: str) -> None:
        self.b.quit_app(name)

    # sound / display
    def volume(self) -> int | None:
        return self.b.get_volume()

    def muted(self) -> bool | None:
        return bool(self.b.muted)

    def set_volume(self, level: int) -> None:
        self.b.set_volume(level)

    def set_muted(self, muted: bool) -> None:
        self.b.set_muted(muted)

    def appearance(self) -> str | None:
        return self.b.setting_state("appearance")

    def appearance_restorable(self) -> bool:
        return self.appearance() in ("Light", "Dark")

    def set_appearance(self, mode: str) -> None:
        self.b.settings["appearance"] = mode

    def brightness(self) -> float | None:
        v = self.b.setting_state("brightness")
        return None if v is None else float(v)

    def set_brightness(self, value: float) -> None:
        self.b.settings["brightness"] = int(round(value))

    # clipboard
    def clipboard(self) -> str:
        return self.b.clipboard

    def set_clipboard(self, text: str) -> None:
        self.b.clipboard = str(text)

    # browser
    def tabs(self) -> Any:
        return {"tabs": copy.deepcopy(self.b.tabs), "active": self.b.active_tab}

    def tab_urls(self) -> list[str]:
        return [t["url"] for t in self.b.list_tabs()]

    def front_tab_url(self, browser: str | None = None) -> str | None:
        return self.b.front_tab_url()

    def restore_tabs(self, snap: Any, notes: list[str]) -> None:
        self.b.tabs = copy.deepcopy(snap["tabs"])
        self.b.active_tab = snap["active"]

    def open_scratch_window(self, browser: str) -> Any:
        self.b.open_url(SCRATCH_URL, browser)
        return "sim-scratch"

    def open_tab(self, url: str, browser: str) -> None:
        self.b.open_url(url, browser)

    def focus_scratch(self, browser: str, wid: Any) -> None:
        for i, t in enumerate(self.b.tabs):
            if "voxosbench" in t["url"]:
                self.b.active_tab = i
        self.b.focus_app(browser)

    def close_scratch_window(self, browser: str, wid: Any) -> None:
        self.b.tabs = [t for t in self.b.tabs if "voxosbench" not in t["url"]]
        self.b.active_tab = max(0, len(self.b.tabs) - 1)

    # notes (only VoxOSBench ones)
    def bench_notes(self) -> dict[str, str]:
        return {n["title"]: n["body"] for n in self.b.notes if n["title"].startswith(NOTE_PREFIX)}

    def create_note(self, title: str, body: str) -> None:
        assert title.startswith(NOTE_PREFIX)
        self.b.create_note(title, body)

    def delete_bench_notes(self) -> int:
        n = len(self.bench_notes())
        self.b.notes = [x for x in self.b.notes if not x["title"].startswith(NOTE_PREFIX)]
        self.b.selected_note = len(self.b.notes) - 1
        return n

    # the bench folder
    def _abs(self, rel: str) -> str:
        p = resolve_path(rel, self.bench, self.home)
        if not inside(p, self.bench):
            raise ValueError(f"outside {self.bench}: {rel}")
        return p

    def bench_exists(self) -> bool:
        return self.bench in self.b.dirs

    def make_bench(self) -> None:
        self.b.dirs.add(self.bench)

    def clear_bench(self) -> None:
        self.remove_bench()
        self.make_bench()

    def remove_bench(self) -> None:
        for p in [p for p in self.b.files if inside(p, self.bench)]:
            del self.b.files[p]
        self.b.dirs = {d for d in self.b.dirs if not inside(d, self.bench)}

    def write_file(self, rel: str, text: str) -> None:
        p = self._abs(rel)
        d = posixpath.dirname(p)
        while inside(d, self.bench):
            self.b.dirs.add(d)
            d = posixpath.dirname(d)
        self.b.files[p] = str(text)

    def mkdir(self, rel: str) -> None:
        self.b.dirs.add(self._abs(rel))

    def file_exists(self, rel: str) -> bool:
        return self._abs(rel) in self.b.files

    def dir_exists(self, rel: str) -> bool:
        return self._abs(rel) in self.b.dirs

    def read_file(self, rel: str) -> str | None:
        return self.b.files.get(self._abs(rel))

    def close_bench_finder_windows(self) -> None:
        if inside(getattr(self.b, "finder_dir", ""), self.bench):
            self.b.finder_dir = self.home

    def open_pane(self, pane: str) -> None:
        self.b.settings["pane"] = pane


class MacProbe:
    """The same reads and the kit's own setup/restore on the real Mac. Every AppleScript here touches only notes
    titled VoxOSBench..., the scratch browser window / tabs the run opened, Finder windows showing ~/VoxOSBench and
    the appearance setting. Only used with --live --i-am-at-the-mac."""
    live = True

    def __init__(self, backend):
        self.b = backend
        self.home = os.path.expanduser("~")
        self.bench = bench_dir_for(self.home)

    def osa(self, script: str, timeout: float = 20) -> str:
        return self.b.run_applescript(script, timeout=timeout).strip()

    def _run(self, argv: list[str], input: str | None = None, timeout: float = 10) -> str:
        p = subprocess.run(argv, input=input, capture_output=True, text=True, timeout=timeout)
        return p.stdout

    # apps
    def running(self) -> list[str]:
        return list(self.b.running_apps())

    def frontmost(self) -> str | None:
        return self.b.frontmost_app()

    def open_app(self, name: str) -> None:
        self.b.open_app(name)

    def focus_app(self, name: str) -> None:
        self.b.focus_app(name)

    def quit_app(self, name: str) -> None:
        self.b.quit_app(name)

    # sound / display
    def volume(self) -> int | None:
        try:
            return self.b.get_volume()
        except BackendError:
            return None

    def muted(self) -> bool | None:
        try:
            return self.osa("output muted of (get volume settings)") == "true"
        except BackendError:
            return None

    def set_volume(self, level: int) -> None:
        self.b.set_volume(level)

    def set_muted(self, muted: bool) -> None:
        self.b.set_muted(muted)

    def appearance(self) -> str | None:
        return self.b.setting_state("appearance")

    def appearance_restorable(self) -> bool:
        """Auto (switches with the time of day) can't be put back by setting dark mode on or off."""
        auto = self._run(["defaults", "read", "-g", "AppleInterfaceStyleSwitchesAutomatically"]).strip()
        return auto not in ("1", "true") and self.appearance() in ("Light", "Dark")

    @staticmethod
    def appearance_script(mode: str) -> str:
        dark = "true" if mode == "Dark" else "false"
        return f'tell application "System Events" to tell appearance preferences to set dark mode to {dark}'

    def set_appearance(self, mode: str) -> None:
        self.osa(self.appearance_script(mode))

    def open_pane(self, pane: str) -> None:
        url = {"Displays": "x-apple.systempreferences:com.apple.Displays-Settings.extension"}[pane]
        subprocess.run(["open", url], timeout=10, check=False)
        time.sleep(2.0)

    def _brightness_node(self):
        if "System Settings" not in self.running():
            return None
        try:
            root = self.b.ui_tree("System Settings", max_depth=12)
        except BackendError:
            return None
        for n in root.walk():
            if n.role in ("slider", "AXSlider") and "brightness" in (n.label or "").lower():
                return n
        return None

    def brightness(self) -> float | None:
        n = self._brightness_node()
        if n is None:
            return None
        try:
            v = float(n.value)
        except (TypeError, ValueError):
            return None
        return v * 100 if v <= 1.0 else v

    def set_brightness(self, value: float) -> None:
        n = self._brightness_node()
        if n is None:
            raise BackendError("the Brightness slider isn't on screen")
        cur = n.value
        try:
            as_fraction = float(cur) <= 1.0
        except (TypeError, ValueError):
            as_fraction = True
        self.b.set_value("System Settings", n.path, str(value / 100 if as_fraction else value))

    # clipboard (text only)
    def clipboard(self) -> str:
        return self._run(["pbpaste"])

    def set_clipboard(self, text: str) -> None:
        subprocess.run(["pbcopy"], input=str(text), text=True, timeout=10, check=True)

    # browser: tabs listed with window ids, so restoring doesn't depend on window order
    @staticmethod
    def tab_listing_script(browser: str) -> str:
        title = "name" if browser == "Safari" else "title"
        return (f'set sep to character id 9\ntell application "{browser}"\n set out to {{}}\n'
                f' repeat with w in windows\n  set wid to id of w\n  set ti to 0\n  repeat with t in tabs of w\n'
                f'   set ti to ti + 1\n'
                f'   set end of out to (wid as text) & sep & (ti as text) & sep & (URL of t) & sep & ({title} of t)\n'
                f'  end repeat\n end repeat\n'
                f" set AppleScript's text item delimiters to linefeed\n return out as text\nend tell")

    def tabs(self) -> list[dict]:
        out = []
        for browser in [a for a in self.running() if a in BROWSERS and a != "Firefox"]:
            try:
                listing = self.osa(self.tab_listing_script(browser))
            except BackendError:
                continue
            for row in listing.splitlines():
                parts = row.split("\t", 3)
                if len(parts) >= 3 and parts[1].strip().isdigit():
                    out.append({"browser": browser, "wid": parts[0].strip(), "index": int(parts[1]),
                                "url": parts[2].strip()})
        return out

    def tab_urls(self) -> list[str]:
        return [t["url"] for t in self.tabs()]

    def front_tab_url(self, browser: str | None = None) -> str | None:
        return self.b.front_tab_url(browser)

    @staticmethod
    def tab_op_script(op: tuple) -> str:
        kind, browser, wid = op[0], op[1], op[2]
        win = f"(first window whose id is {int(wid)})"
        if kind == "close_window":
            return f'tell application "{browser}" to close {win}'
        if kind == "close_tab":
            return f'tell application "{browser}" to close tab {int(op[3])} of {win}'
        if kind == "set_url":
            return f'tell application "{browser}" to set URL of tab {int(op[3])} of {win} to {_q(op[4])}'
        raise ValueError(kind)

    def restore_tabs(self, snap: list[dict], notes: list[str], keep: Iterable[Any] = ()) -> None:
        for op in plan_tab_restore(snap, self.tabs(), keep):
            if op[0] == "missing":
                notes.append(f"tab missing after the task: {op[3]} ({op[1]})")
                continue
            try:
                self.osa(self.tab_op_script(op))
            except BackendError as e:
                notes.append(f"tab restore {op}: {e}")

    def open_scratch_window(self, browser: str) -> Any:
        if browser == "Safari":
            script = (f'tell application "Safari"\n activate\n make new document with properties {{URL:{_q(SCRATCH_URL)}}}'
                      f'\n return id of front window\nend tell')
        else:
            script = (f'tell application "{browser}"\n activate\n set w to make new window\n'
                      f' set URL of active tab of w to {_q(SCRATCH_URL)}\n return id of w\nend tell')
        wid = self.osa(script)
        time.sleep(1.5)
        return wid

    def open_tab(self, url: str, browser: str) -> None:
        if browser == "Safari":
            s = (f'tell application "Safari" to tell front window to set current tab to '
                 f'(make new tab at end of tabs with properties {{URL:{_q(url)}}})')
        else:
            s = f'tell application "{browser}" to tell front window to make new tab with properties {{URL:{_q(url)}}}'
        self.osa(s)
        time.sleep(1.0)

    def focus_scratch(self, browser: str, wid: Any) -> None:
        self.osa(f'tell application "{browser}"\n set index of (first window whose id is {int(wid)}) to 1\n'
                 f' activate\nend tell')
        time.sleep(0.3)

    def close_scratch_window(self, browser: str, wid: Any) -> None:
        self.osa(f'tell application "{browser}"\n if (count of (windows whose id is {int(wid)})) > 0 then '
                 f'close (first window whose id is {int(wid)})\nend tell')

    # notes: only titles starting with NOTE_PREFIX are ever read or deleted
    @staticmethod
    def bench_notes_script() -> str:
        return ('set sep to character id 9\ntell application "Notes"\n set out to {}\n'
                f' repeat with n in (notes whose name starts with {_q(NOTE_PREFIX)})\n'
                '  if name of container of n is not "Recently Deleted" then '
                'set end of out to (name of n) & sep & (plaintext of n)\n'
                ' end repeat\n'
                " set AppleScript's text item delimiters to character id 30\n return out as text\nend tell")

    def bench_notes(self) -> dict[str, str]:
        out = {}
        for row in self.osa(self.bench_notes_script()).split("\x1e"):
            if row.strip():
                title, _, body = row.partition("\t")
                if title.startswith(NOTE_PREFIX):
                    out[title] = body
        return out

    def create_note(self, title: str, body: str) -> None:
        assert title.startswith(NOTE_PREFIX)
        self.b.create_note(title, body)

    @staticmethod
    def delete_bench_notes_script() -> str:
        return ('tell application "Notes"\n set k to 0\n'
                f' repeat with n in (notes whose name starts with {_q(NOTE_PREFIX)})\n'
                '  if name of container of n is not "Recently Deleted" then\n   delete n\n   set k to k + 1\n  end if\n'
                ' end repeat\n return k as text\nend tell')

    def delete_bench_notes(self) -> int:
        if "Notes" not in self.running():
            return 0        # a note can only have been made with Notes running (scripting it launches it)
        out = self.osa(self.delete_bench_notes_script())
        return int(out) if out.isdigit() else 0

    # the bench folder (real filesystem, only ~/VoxOSBench)
    def _abs(self, rel: str) -> str:
        p = resolve_path(rel, self.bench, self.home)
        if not inside(p, self.bench):
            raise ValueError(f"outside {self.bench}: {rel}")
        return p

    def _safe_bench(self) -> str:
        b = self.bench
        if posixpath.basename(b) != BENCH_NAME or posixpath.dirname(b) != self.home or os.path.islink(b):
            raise RuntimeError(f"refusing to touch {b}")
        return b

    def bench_exists(self) -> bool:
        return os.path.lexists(self.bench)

    def make_bench(self) -> None:
        os.makedirs(self._safe_bench(), exist_ok=True)

    def clear_bench(self) -> None:
        self.remove_bench()
        self.make_bench()

    def remove_bench(self) -> None:
        b = self._safe_bench()
        if os.path.isdir(b):
            shutil.rmtree(b)

    def write_file(self, rel: str, text: str) -> None:
        p = self._abs(rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        Path(p).write_text(str(text), encoding="utf-8")

    def mkdir(self, rel: str) -> None:
        os.makedirs(self._abs(rel), exist_ok=True)

    def file_exists(self, rel: str) -> bool:
        return os.path.isfile(self._abs(rel))

    def dir_exists(self, rel: str) -> bool:
        return os.path.isdir(self._abs(rel))

    def read_file(self, rel: str) -> str | None:
        p = self._abs(rel)
        return Path(p).read_text(encoding="utf-8", errors="replace") if os.path.isfile(p) else None

    @staticmethod
    def close_finder_script(bench: str) -> str:
        return ('tell application "Finder"\n repeat with w in (every Finder window)\n  try\n'
                '   set p to POSIX path of (target of w as alias)\n'
                f'   if p is {_q(bench + "/")} or p starts with {_q(bench + "/")} then close w\n'
                '  end try\n end repeat\nend tell')

    def close_bench_finder_windows(self) -> None:
        self.osa(self.close_finder_script(self.bench))


# ============================================================================================ guarded pipeline
class Refused(Exception):
    pass


class GuardedBackend:
    """Delegates to the real backend; send_message always raises, run_shell / quit_app / open_url are checked
    again here (defence in depth behind the registry guard)."""

    def __init__(self, inner, guard: "Guard"):
        object.__setattr__(self, "_inner", inner)
        object.__setattr__(self, "_guard", guard)

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def __setattr__(self, name, value):
        setattr(self._inner, name, value)

    def send_message(self, *a, **k):
        self._guard.violation("send_message reached the backend")
        raise BackendError("refused by real_mac_bench: nothing is ever sent")

    def run_shell(self, command, cwd=None, timeout_s=30):
        # (the registry's open_file runs `open <path>` through here too: allowed only inside the bench folder)
        why = check_shell(command, cwd, self._guard.ctx.home, self._guard.ctx.bench)
        if why:
            self._guard.violation(f"run_shell: {why}")
            raise BackendError(f"refused by real_mac_bench: {why}")
        return self._inner.run_shell(command, cwd=cwd, timeout_s=timeout_s)

    def quit_app(self, name):
        why = check_action("quit_app", {"name": name}, self._guard.ctx)
        if why:
            self._guard.violation(f"quit_app: {why}")
            raise BackendError(f"refused by real_mac_bench: {why}")
        return self._inner.quit_app(name)

    def open_url(self, url, browser=None, tab=None, **k):
        why = check_url(url, self._guard.ctx)
        if why:
            self._guard.violation(f"open_url: {why}")
            raise BackendError(f"refused by real_mac_bench: {why}")
        if tab is None:
            return self._inner.open_url(url, browser)
        return self._inner.open_url(url, browser, tab=tab)


class Guard:
    """The runtime allowlist in front of ToolRegistry.execute."""

    def __init__(self, ctx: GuardContext):
        self.ctx = ctx
        self.refusals: list[str] = []
        self.on_refuse: Callable[[], None] | None = None

    def violation(self, why: str) -> None:
        self.refusals.append(why)
        if self.on_refuse:
            self.on_refuse()

    def wrap(self, registry) -> None:
        inner = registry.execute

        def execute(action: Action) -> StepResult:
            why = check_action(action.tool, action.args, self.ctx)
            if why:
                self.violation(f"{action.tool}({json.dumps(action.args, default=str)[:160]}): {why}")
                return StepResult(action=action, ok=False, error=f"refused by real_mac_bench: {why}", skipped=True)
            return inner(action)
        registry.execute = execute


# ============================================================================================ stats + report
def pct(xs: list[float], q: float) -> float:
    """Nearest-rank percentile (the same definition as voxos.eval.benchmark)."""
    if not xs:
        return 0.0
    s = sorted(xs)
    return s[max(0, min(len(s) - 1, math.ceil(q * len(s)) - 1))]


def dist(xs: list[float]) -> dict:
    xs = [float(x) for x in xs if x is not None]
    if not xs:
        return {"n": 0}
    return {"n": len(xs), "mean": statistics.fmean(xs), "p50": pct(xs, 0.5), "p90": pct(xs, 0.9),
            "p95": pct(xs, 0.95), "p99": pct(xs, 0.99), "min": min(xs), "max": max(xs)}


def histogram(xs: list[float], bins: int = 12, width: int = 40) -> list[tuple[float, float, int]]:
    xs = [x for x in xs if x is not None]
    if not xs:
        return []
    # log-spaced bins: latencies span 1 ms .. tens of seconds
    lo, hi = max(1.0, min(xs)), max(xs)
    if hi <= lo:
        return [(lo, hi, len(xs))]
    edges = [lo * (hi / lo) ** (i / bins) for i in range(bins + 1)]
    counts = [0] * bins
    for x in xs:
        k = min(bins - 1, max(0, int(math.log(max(x, lo) / lo) / math.log(hi / lo) * bins)))
        counts[k] += 1
    return [(edges[i], edges[i + 1], counts[i]) for i in range(bins)]


def text_histogram(xs: list[float], bins: int = 12, width: int = 40) -> str:
    h = histogram(xs, bins)
    if not h:
        return "(no data)"
    top = max(c for _, _, c in h) or 1
    return "\n".join(f"{a:>9.0f} - {b:>9.0f} ms | {'#' * max(1 if c else 0, round(c / top * width)):<{width}} {c}"
                     for a, b, c in h)


def svg_histogram(xs: list[float], title: str, bins: int = 16) -> str:
    h = histogram(xs, bins)
    W, H, pad, bottom = 640, 260, 40, 50
    if not h:
        return f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="60"><text x="10" y="30">no data</text></svg>'
    top = max(c for _, _, c in h) or 1
    bw = (W - 2 * pad) / len(h)
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" font-family="sans-serif" '
             f'font-size="10">', f'<rect width="{W}" height="{H}" fill="white"/>',
             f'<text x="{pad}" y="18" font-size="13">{title}</text>']
    for i, (a, b, c) in enumerate(h):
        bh = (H - bottom - 30) * c / top
        x, y = pad + i * bw, H - bottom - bh
        parts.append(f'<rect x="{x + 1:.1f}" y="{y:.1f}" width="{bw - 2:.1f}" height="{bh:.1f}" fill="#4a7bd0">'
                     f'<title>{a:.0f}-{b:.0f} ms: {c}</title></rect>')
        if c:
            parts.append(f'<text x="{x + bw / 2:.1f}" y="{y - 3:.1f}" text-anchor="middle">{c}</text>')
        if i % 2 == 0:
            parts.append(f'<text x="{x:.1f}" y="{H - bottom + 14}" text-anchor="start">{a:.0f}</text>')
    d = dist(xs)
    parts.append(f'<text x="{pad}" y="{H - 12}">ms (log bins). n={d["n"]} p50={d["p50"]:.0f} p90={d["p90"]:.0f} '
                 f'p95={d["p95"]:.0f} p99={d["p99"]:.0f}</text>')
    parts.append("</svg>")
    return "\n".join(parts)


STAGES = (("e2e_ms", "end to end (STT + agent)"), ("stt_ms", "speech to text"), ("router_ms", "routing"),
          ("plan_ms", "planning (incl. model calls)"), ("model_ms", "model calls"), ("exec_ms", "actions"),
          ("verify_ms", "kit verification (not in e2e)"))


def summarize(results: list[dict]) -> dict:
    by_status = {s: sum(1 for r in results if r["status"] == s) for s in STATUSES}
    per_cat = {}
    for cat in CATEGORIES:
        rs = [r for r in results if r["category"] == cat]
        if rs:
            ran = [r for r in rs if r["status"] in ("pass", "fail", "error")]
            per_cat[cat] = {"n": len(rs), "ran": len(ran), "passed": sum(r["status"] == "pass" for r in rs),
                            "refused": sum(r["status"] == "refused" for r in rs),
                            "skipped": sum(r["status"] == "skipped" for r in rs),
                            "rate": (sum(r["status"] == "pass" for r in rs) / len(ran)) if ran else None}
    ran = [r for r in results if r["status"] in ("pass", "fail", "error")]
    turns = [t for r in ran for t in r["turns"]]
    stages = {k: dist([t.get(k) for t in turns if t.get(k) is not None]) for k, _ in STAGES if k != "verify_ms"}
    stages["verify_ms"] = dist([r.get("verify_ms") for r in ran if r.get("verify_ms") is not None])
    return {"n": len(results), "statuses": by_status, "ran": len(ran),
            "passed": by_status["pass"], "pass_rate": by_status["pass"] / len(ran) if ran else None,
            "per_category": per_cat, "turn_latency": stages,
            "task_e2e": dist([r["e2e_ms"] for r in ran]),
            "model_turns": sum(1 for t in turns if t.get("model_calls")),
            "turns": len(turns)}


def render_markdown(meta: dict, summary: dict, results: list[dict], svg_name: str | None = None) -> str:
    def f(v):
        return "-" if v is None else f"{v:.0f}"

    mode = "LIVE on this Mac" if meta["live"] else "DRY RUN (SimBackend: simulated Mac, no real apps or I/O)"
    L = [f"# VoxOS real-Mac benchmark: {meta['started']}", "",
         f"- Mode: **{mode}**", f"- Planner: `{meta['planner']}`; policy `{meta['policy']}`; input: "
         f"{'synthetic speech (say -o) -> STT `' + str(meta.get('stt_model')) + '`' if meta['audio'] else 'text'}",
         f"- Machine: {meta['machine']}; macOS {meta['macos'] or '-'}; Python {meta['python']}",
         f"- VoxOS commit: `{meta['commit']}`; tasks file `{meta['tasks_file']}` ({meta['n_tasks']} tasks x "
         f"{meta['repeat']} run(s))", ""]
    s = summary
    rate = "-" if s["pass_rate"] is None else f"{s['pass_rate']:.1%}"
    L += ["## Outcome", "",
          f"Passed **{s['passed']} / {s['ran']}** tasks that ran ({rate}). "
          + ", ".join(f"{k} {v}" for k, v in s["statuses"].items()) + ".", "",
          "| Category | Tasks | Ran | Passed | Pass rate | Refused | Skipped |", "|---|---:|---:|---:|---:|---:|---:|"]
    for cat, v in s["per_category"].items():
        r = "-" if v["rate"] is None else f"{v['rate']:.0%}"
        L.append(f"| {cat} | {v['n']} | {v['ran']} | {v['passed']} | {r} | {v['refused']} | {v['skipped']} |")
    L += ["", "## Latency (per spoken/typed turn, ms)", "",
          "| Stage | n | mean | p50 | p90 | p95 | p99 | max |", "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for k, label in STAGES:
        d = s["turn_latency"].get(k) or {"n": 0}
        if d["n"]:
            L.append(f"| {label} | {d['n']} | {f(d['mean'])} | {f(d['p50'])} | {f(d['p90'])} | {f(d['p95'])} | "
                     f"{f(d['p99'])} | {f(d['max'])} |")
    d = s["task_e2e"]
    if d["n"]:
        L += ["", f"Per task (all turns): n={d['n']}, p50 {f(d['p50'])}, p90 {f(d['p90'])}, p95 {f(d['p95'])}, "
                  f"p99 {f(d['p99'])} ms. Turns with a model call: {s['model_turns']} of {s['turns']}."]
    e2e = [t["e2e_ms"] for r in results if r["status"] in ("pass", "fail", "error") for t in r["turns"]]
    L += ["", "End-to-end histogram (log-spaced bins):", "", "```", text_histogram(e2e), "```"]
    if svg_name:
        L += ["", f"![end-to-end latency]({svg_name})"]
    L += ["", "e2e = STT (audio mode) + the agent's handle() wall time: routing, planning, model calls, the actions "
              "and VoxOS's own post-action checks. The kit's verification and state restore are timed separately "
              "and are not in e2e. Percentiles are nearest-rank."]
    bad = [r for r in results if r["status"] != "pass"]
    if bad:
        L += ["", "## Not passed", ""]
        for r in bad:
            why = r.get("error") or "; ".join(r.get("failed_checks") or []) or r.get("reason") or ""
            L.append(f"- `{r['id']}` ({r['category']}) **{r['status']}**: {why[:300]}")
    issues = [(r["id"], n) for r in results for n in r.get("restore_notes") or []]
    if issues:
        L += ["", "## Restore notes", ""] + [f"- `{i}`: {n}" for i, n in issues]
    if not meta["live"]:
        L += ["", "> Dry run: these numbers come from SimBackend. Actions there take microseconds, so the "
                  "latency is the planner's (and model calls', with an LLM planner) and says nothing about real "
                  "app/AppleScript time. Run with `--live --i-am-at-the-mac` for real-Mac numbers."]
    return "\n".join(L) + "\n"


# ============================================================================================ the runner
def sim_setup() -> dict:
    """The simulated Mac for a dry run: the benchmark's apps installed, Finder open, some text on the clipboard."""
    from voxos.executors.sim import DEFAULT_INSTALLED
    return {"installed": list(dict.fromkeys([*DEFAULT_INSTALLED, *sorted(ALLOWED_APPS - {"System Preferences"})])),
            "running": ["Finder"], "frontmost": "Finder", "volume": 50, "clipboard": "the user's clipboard text",
            # windows with text in their accessibility tree, as on the Mac (worker 74: the sim's trees for these were
            # empty, so "what's on the screen in calculator" took the canvas-app path, look, which the Mac never does)
            "app_text": {"Calculator": ["0"], "Dictionary": ["Search", "Dictionary", "Thesaurus", "Apple"]}}


def git_commit() -> str:
    try:
        return subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], capture_output=True,
                              text=True, timeout=5).stdout.strip() or "?"
    except Exception:
        return "?"


@contextlib.contextmanager
def patched(obj, **attrs):
    old = {k: getattr(obj, k) for k in attrs}
    try:
        for k, v in attrs.items():
            setattr(obj, k, v)
        yield
    finally:
        for k, v in old.items():
            setattr(obj, k, v)


class Runner:
    def __init__(self, *, live: bool, planner: str = "auto", policy: str = "normal", audio: bool = False,
                 voice: str = "Samantha", stt_model: str | None = None, browser: str = "Safari",
                 max_steps: int = 25, log: Callable[[str], None] = print, backend=None, router=None,
                 planners: dict | None = None, stt=None, synth: Callable[[str], Any] | None = None):
        from voxos import cli
        self.cli = cli
        self.live, self.planner, self.policy, self.audio = live, planner, policy, audio
        self.voice, self.browser, self.max_steps, self.log = voice, browser, max_steps, log
        if backend is None:
            backend = cli.make_backend("mac" if live else "sim", None if live else sim_setup())
        self.raw = backend
        self.probe = MacProbe(backend) if live else SimProbe(backend)
        self.home = self.probe.home
        self.bench = self.probe.bench
        self.router = router if router is not None else cli.make_router()
        self.planners = dict(planners) if planners is not None else cli.make_llm_planners(planner)
        self.stt, self.synth, self.stt_model = stt, synth, stt_model
        self.start: dict = {}
        self.scratch_wid = None
        self.agent = None
        self.interrupted = False
        self.ctx = GuardContext(home=self.home, start_running=frozenset(), frontmost=self.probe.frontmost,
                                front_tab_is_ours=self._front_tab_is_ours)
        self.guard = Guard(self.ctx)
        self.backend = GuardedBackend(backend, self.guard)
        self._user_urls: set[str] = set()
        self._skills_dir = tempfile.mkdtemp(prefix="voxos-bench-skills-")

    # -- guard context
    def _front_tab_is_ours(self, browser: str | None) -> bool:
        url = self.probe.front_tab_url(browser)
        return url is None or url not in self._user_urls or "voxosbench" in url

    # -- start / end of the whole run
    def preconditions(self) -> list[str]:
        errs = []
        if self.live and platform.system() != "Darwin":
            errs.append("a live run needs macOS")
        if self.probe.bench_exists():
            errs.append(f"{self.bench} already exists; move it away first (the kit creates and deletes it)")
        notes_open = "Notes" in self.probe.running()
        try:
            if self.probe.bench_notes():
                errs.append(f"notes titled {NOTE_PREFIX}... already exist; rename or delete them first")
        except BackendError as e:
            errs.append(f"couldn't read Notes ({e}); grant Automation access to Notes or drop the notes tasks")
        finally:
            if not notes_open and "Notes" in self.probe.running():
                with contextlib.suppress(Exception):
                    self.probe.quit_app("Notes")      # reading the notes launched it: put that back too
        return errs

    def begin(self) -> None:
        p = self.probe
        self.start = {"running": p.running(), "frontmost": p.frontmost(), "volume": p.volume(), "muted": p.muted(),
                      "appearance": p.appearance(), "appearance_restorable": p.appearance_restorable(),
                      "clipboard": p.clipboard(), "tabs": p.tabs()}
        self._user_urls = set(p.tab_urls())
        self.ctx.start_running = frozenset(self.start["running"])
        p.make_bench()

    def end(self) -> list[str]:
        """Put everything back the way the run found it."""
        notes: list[str] = []
        p, st = self.probe, self.start
        if not st:
            return notes
        steps = [
            ("finder windows", p.close_bench_finder_windows),
            ("scratch window", lambda: self.scratch_wid is not None and p.close_scratch_window(self.browser,
                                                                                             self.scratch_wid)),
            ("tabs", lambda: p.restore_tabs(st["tabs"], notes)),
            ("notes", p.delete_bench_notes),
            ("apps", lambda: self._quit_new_apps(set(st["running"]), notes, everything=True)),
            ("bench folder", p.remove_bench),
            ("clipboard", lambda: p.clipboard() != st["clipboard"] and p.set_clipboard(st["clipboard"])),
            ("volume", lambda: st["volume"] is not None and p.volume() != st["volume"] and p.set_volume(st["volume"])),
            ("mute", lambda: st["muted"] is not None and p.muted() != st["muted"] and p.set_muted(st["muted"])),
            ("appearance", lambda: st["appearance_restorable"] and p.appearance() != st["appearance"]
             and p.set_appearance(st["appearance"])),
            ("front app", lambda: st["frontmost"] in p.running() and p.focus_app(st["frontmost"])),
        ]
        for name, fn in steps:
            try:
                fn()
            except Exception as e:
                notes.append(f"final restore of {name} failed: {type(e).__name__}: {e}")
        return notes

    def _quit_new_apps(self, before: set[str], notes: list[str], everything: bool = False) -> None:
        keep = set(self.start.get("running") or []) | {"Finder"}
        if not everything and self.scratch_wid is not None:
            keep.add(self.browser)
        for app in self.probe.running():
            if app not in before and app not in keep and _app_ok(app):
                try:
                    self.probe.quit_app(app)
                except BackendError as e:
                    notes.append(f"couldn't quit {app}: {e}")

    # -- one task
    def _snapshot(self) -> dict:
        p = self.probe
        return {"running": p.running(), "frontmost": p.frontmost(), "volume": p.volume(), "muted": p.muted(),
                "appearance": p.appearance(), "clipboard": p.clipboard(), "tabs": p.tabs(), "brightness": None}

    def _restore(self, snap: dict, task: BenchTask) -> list[str]:
        notes: list[str] = []
        p = self.probe
        steps = [
            ("finder windows", p.close_bench_finder_windows),
            ("tabs", lambda: p.restore_tabs(snap["tabs"], notes)),
            ("brightness", lambda: snap["brightness"] is not None and p.set_brightness(snap["brightness"])),
            ("notes", p.delete_bench_notes),         # before quitting apps: Notes must still be open
            ("apps", lambda: self._quit_new_apps(set(snap["running"]), notes)),
            ("bench folder", p.clear_bench),
            ("clipboard", lambda: p.clipboard() != snap["clipboard"] and p.set_clipboard(snap["clipboard"])),
            ("volume", lambda: snap["volume"] is not None and p.volume() != snap["volume"]
             and p.set_volume(snap["volume"])),
            ("mute", lambda: snap["muted"] is not None and p.muted() != snap["muted"] and p.set_muted(snap["muted"])),
            ("appearance", lambda: self.start.get("appearance_restorable") and snap["appearance"]
             and p.appearance() != snap["appearance"] and p.set_appearance(snap["appearance"])),
        ]
        for name, fn in steps:
            try:
                fn()
            except Exception as e:
                notes.append(f"restore of {name} failed: {type(e).__name__}: {e}")
        return notes

    def _skip_reason(self, task: BenchTask) -> str | None:
        open_now = set(self.start.get("running") or [])
        for app in task.needs_closed:
            if app in open_now:
                return f"{app} was already open when the run started (the kit never quits your apps)"
        if "appearance" in task.requires and not self.start.get("appearance_restorable"):
            return "appearance is set to Auto (or unreadable), which the kit can't put back exactly"
        return None

    def _prep(self, task: BenchTask, snap: dict) -> None:
        p = self.probe
        if task.category == "browser" or any(x.get("op") in ("open_tab", "focus_scratch") for x in task.prep):
            if self.scratch_wid is None or self.browser not in p.running():
                self.scratch_wid = p.open_scratch_window(self.browser)
                snap["tabs"] = p.tabs()
                snap["running"] = p.running()
        if "brightness" in task.requires:
            p.open_pane("Displays")
            snap["brightness"] = p.brightness()
            if snap["brightness"] is None:
                raise Refused("the display brightness can't be read here, so it couldn't be put back")
        for op in task.prep:
            k = op["op"]
            if k == "open_app":
                p.open_app(op["app"])
            elif k == "focus_app":
                p.focus_app(op["app"])
            elif k == "write_file":
                p.write_file(op["path"], op.get("text", ""))
            elif k == "mkdir":
                p.mkdir(op["path"])
            elif k == "note":
                p.create_note(op["title"], op.get("body", ""))
            elif k == "clipboard":
                p.set_clipboard(op["text"])
            elif k == "volume":
                p.set_volume(int(op["level"]))
            elif k == "muted":
                p.set_muted(bool(op["value"]))
            elif k == "appearance":
                p.set_appearance(op["value"])
            elif k == "open_tab":
                p.open_tab(op["url"], self.browser)
            elif k == "focus_scratch":
                p.focus_scratch(self.browser, self.scratch_wid)
            elif k == "wait":
                if self.live:
                    time.sleep(float(op.get("seconds", 1)))
        if task.category == "browser" and not any(x.get("op") == "focus_app" for x in task.prep):
            p.focus_scratch(self.browser, self.scratch_wid)

    def _make_agent(self):
        cli = self.cli
        planners = self.planners
        args = argparse.Namespace(backend="mac" if self.live else "sim", planner=self.planner, policy=self.policy,
                                  dry_run=False, max_steps=self.max_steps, no_log=True, log_dir="logs/sessions",
                                  command="real-mac-bench", no_retrain=True)

        def confirm(action=None, *a, **k):
            # the policy asked about a step: yes only for what the allowlist lets through. (A plan read back as a
            # whole is answered yes: each of its steps still goes through the guard.)
            if not isinstance(action, Action):
                return True
            return check_action(action.tool, action.args, self.ctx) is None

        def ask(q):
            from voxos.eval.benchmark import is_yes_no
            return "yes" if is_yes_no(q) else None

        # learned skills are left out (an empty skills folder), so results don't depend on what this Mac learned
        env_old = os.environ.get("VOXOS_SKILLS")
        os.environ["VOXOS_SKILLS"] = self._skills_dir
        try:
            with patched(cli, make_backend=lambda name="sim", setup=None: self.backend,
                         make_router=lambda: self.router, make_llm_planners=lambda *a, **k: dict(planners)):
                agent, _ = cli.make_agent(args, confirm=confirm, ask=ask)
        finally:
            if env_old is None:
                os.environ.pop("VOXOS_SKILLS", None)
            else:
                os.environ["VOXOS_SKILLS"] = env_old
        # the throwaway folder is a folder VoxOS knows, like the user's projects
        from voxos.agent.rules import RulePlanner
        old = agent.planners.get("rules")
        folders = list(getattr(old, "folders", []) or []) + [self.bench]
        agent.planners["rules"] = RulePlanner(folders=folders, screen_probe=getattr(agent.registry, "ui_is_thin", None),
                                              installed=getattr(old, "_installed_src", None))   # as cli.make_agent
        with contextlib.suppress(Exception):
            agent.context.known_folders = list(agent.context.known_folders or []) + [self.bench]
        self.guard.wrap(agent.registry)
        self.guard.on_refuse = agent.cancel
        return agent

    def _hear(self, text: str) -> tuple[Any, float | None, float | None]:
        """Audio mode: the utterance spoken by a macOS voice into a file, then transcribed. Returns (transcript or
        text, stt_ms, speech seconds)."""
        if not self.audio:
            return text, None, None
        audio = self.synth(text)
        t0 = time.perf_counter()
        tr = self.stt.transcribe(audio, 16000)
        return tr, (time.perf_counter() - t0) * 1000, len(audio) / 16000

    def run_task(self, task: BenchTask) -> dict:
        r: dict[str, Any] = {"id": task.id, "category": task.category, "status": "error", "turns": [],
                             "failed_checks": [], "restore_notes": [], "error": None, "reason": None}
        why = self._skip_reason(task)
        if why:
            r.update(status="skipped", reason=why)
            return r
        snap = self._snapshot()
        self.guard.refusals = []
        try:
            self._prep(task, snap)
            before = self._snapshot()
            agent = self.agent = self._make_agent()
            for text in task.turns:
                heard, stt_ms, speech_s = self._hear(text)
                pls = list(agent.planners.values())
                seen = [getattr(pl, "n_calls", 0) for pl in pls]
                t0 = time.perf_counter()
                tr = agent.handle(heard)
                wall = (time.perf_counter() - t0) * 1000
                calls = [dict(c) for pl, n in zip(pls, seen) for c in (getattr(pl, "calls", None) or [])
                         if c.get("seq", 0) > n]
                tm = dict(getattr(tr, "timings", {}) or {})
                r["turns"].append({
                    "said": text, "heard": getattr(heard, "text", heard), "stt_ms": stt_ms, "speech_s": speech_s,
                    "router_ms": tm.get("router_ms"), "plan_ms": tm.get("plan_ms"), "exec_ms": tm.get("exec_ms"),
                    "agent_ms": tm.get("total_ms", tr.total_ms), "handle_ms": wall,
                    "e2e_ms": (stt_ms or 0.0) + wall,
                    "model_calls": len(calls), "model_ms": sum(c.get("total_ms") or 0 for c in calls),
                    "model_detail": [{k: c.get(k) for k in ("why", "total_ms", "prompt_ms", "eval_ms", "load_ms",
                                                            "prompt_tokens", "out_tokens")} for c in calls],
                    "sources": [pl.source for pl in tr.plans], "reply": tr.spoken_reply, "success": tr.success,
                    "actions": [{"tool": s.action.tool, "args": s.action.args, "ok": s.ok, "skipped": s.skipped,
                                 "error": s.error, "ms": s.duration_ms} for s in tr.steps]})
                if self.guard.refusals:
                    break
            r["e2e_ms"] = sum(t["e2e_ms"] for t in r["turns"])
            if self.guard.refusals:
                r.update(status="refused", reason="; ".join(self.guard.refusals))
            else:
                if self.live:
                    time.sleep(0.5)       # let the UI settle before reading it back
                t0 = time.perf_counter()
                results = [(c, *self.check(c, before, r)) for c in task.verify]
                r["verify_ms"] = (time.perf_counter() - t0) * 1000
                r["failed_checks"] = [f"{c['kind']} {json.dumps({k: v for k, v in c.items() if k != 'kind'})}: "
                                      f"{detail}" for c, ok, detail in results if not ok]
                r["status"] = "pass" if all(ok for _, ok, _ in results) else "fail"
        except Refused as e:
            r.update(status="skipped", reason=str(e))
        except KeyboardInterrupt:
            self.interrupted = True
            with contextlib.suppress(Exception):
                if self.agent is not None:
                    self.agent.cancel()
            r.update(status="error", error="interrupted (Ctrl-C)")
        except Exception as e:
            r.update(status="error", error=f"{type(e).__name__}: {e}")
        finally:
            old = signal.signal(signal.SIGINT, signal.SIG_IGN) if self._main_thread() else None
            t0 = time.perf_counter()
            try:
                r["restore_notes"] = self._restore(snap, task)
            finally:
                r["restore_ms"] = (time.perf_counter() - t0) * 1000
                if old is not None:
                    signal.signal(signal.SIGINT, old)
        r.setdefault("e2e_ms", sum(t["e2e_ms"] for t in r["turns"]))
        return r

    @staticmethod
    def _main_thread() -> bool:
        import threading
        return threading.current_thread() is threading.main_thread()

    # -- checks: read the real state back
    def check(self, c: dict, before: dict, r: dict) -> tuple[bool, str]:
        p, k = self.probe, c["kind"]
        steps = [a for t in r["turns"] for a in t["actions"]]
        replies = " ".join(t["reply"] or "" for t in r["turns"]).lower()
        try:
            if k == "running":
                got = p.running()
                return c["app"] in got, f"running: {got}"
            if k == "not_running":
                got = p.running()
                return c["app"] not in got, f"running: {got}"
            if k == "frontmost":
                got = p.frontmost()
                return got == c["app"], f"frontmost {got!r}"
            if k == "volume":
                got = p.volume()
                return got is not None and abs(got - int(c["eq"])) <= int(c.get("tol", 2)), f"volume {got}"
            if k == "volume_vs_before":
                got, was = p.volume(), before["volume"]
                ok = got is not None and was is not None and (got > was if c["dir"] == "up" else got < was)
                return ok, f"volume {was} -> {got}"
            if k == "muted":
                got = p.muted()
                return got is bool(c["eq"]), f"muted {got}"
            if k == "appearance":
                got = p.appearance()
                return got == c["eq"], f"appearance {got}"
            if k == "brightness":
                got = p.brightness()
                return got is not None and abs(got - float(c["eq"])) <= float(c.get("tol", 8)), f"brightness {got}"
            if k == "tab_url":
                got = p.front_tab_url(self.browser) or ""
                return c["contains"].lower() in got.lower(), f"front tab {got!r}"
            if k == "any_tab_url":
                got = p.tab_urls()
                return any(c["contains"].lower() in u.lower() for u in got), f"tabs {got[-6:]}"
            if k == "tab_count_vs_before":
                got, was = len(p.tab_urls()), len([t for t in self._tabs_of(before)])
                return got - was == int(c["delta"]), f"tabs {was} -> {got}"
            if k == "file_exists":
                return p.file_exists(c["path"]), "missing"
            if k == "file_absent":
                return not p.file_exists(c["path"]), "still there"
            if k == "dir_exists":
                return p.dir_exists(c["path"]), "missing"
            if k == "file_contains":
                got = p.read_file(c["path"])
                return got is not None and c["text"].lower() in got.lower(), f"file has {(got or '')[:80]!r}"
            if k == "note_exists":
                got = p.bench_notes()
                return c["title"] in got, f"notes {sorted(got)}"
            if k == "note_absent":
                got = p.bench_notes()
                return c["title"] not in got, f"notes {sorted(got)}"
            if k == "note_contains":
                got = p.bench_notes().get(c["title"])
                return got is not None and c["text"].lower() in got.lower(), f"note body {(got or '')[:80]!r}"
            if k == "clipboard":
                got = p.clipboard()
                ok = (got.strip() == c["eq"]) if "eq" in c else (c["contains"].lower() in got.lower())
                return ok, f"clipboard {got[:60]!r}"
            if k == "reply_contains":
                want = c["any"] if isinstance(c.get("any"), list) else [c["any"]]
                return any(w.lower() in replies for w in want), f"reply {replies[:120]!r}"
            if k == "tool_used":
                tools = [a["tool"] for a in steps if a["ok"]]
                want = c["tool"] if isinstance(c["tool"], list) else [c["tool"]]   # a list: any one of them
                return any(w in tools for w in want), f"tools {tools}"
            if k == "steps_ok":
                bad = [a["tool"] for a in steps if not a["ok"] or a["skipped"]]
                return bool(steps) and not bad, f"steps {[(a['tool'], a['ok']) for a in steps]}"
        except BackendError as e:
            return False, f"couldn't read: {e}"
        return False, f"unknown check {k}"

    @staticmethod
    def _tabs_of(snap: dict) -> list:
        t = snap["tabs"]
        return t["tabs"] if isinstance(t, dict) else t


def preflight(tasks: list[BenchTask], planner: str, router=None, planners: dict | None = None,
              log: Callable[[str], None] = print) -> dict[str, str]:
    """Plan and run every task on SimBackend first; a task whose sim run tries anything off the allowlist is refused
    before the live run (the live guard still checks every action again: a model may plan differently live)."""
    refused = {}
    sim = Runner(live=False, planner=planner, router=router, planners=planners, log=log)
    sim.begin()
    try:
        for t in tasks:
            r = sim.run_task(t)
            if r["status"] == "refused":
                refused[t.id] = r["reason"]
    finally:
        sim.end()
    return refused


def describe(tasks: list[BenchTask], live: bool, bench: str, browser: str, audio: bool) -> str:
    cats = {c: sum(t.category == c for t in tasks) for c in CATEGORIES}
    apps = sorted({p["app"] for t in tasks for p in t.prep if p.get("op") == "open_app"}
                  | {a for t in tasks for a in t.needs_closed})
    lines = [f"{'LIVE RUN ON THIS MAC' if live else 'Dry run on SimBackend (nothing on this Mac is touched)'}: "
             f"{len(tasks)} tasks (" + ", ".join(f"{c} {n}" for c, n in cats.items() if n) + ")",
             f"  - creates {bench}, works only inside it, deletes it at the end",
             f"  - opens apps from: {', '.join(apps)} (+ System Settings for dark mode/brightness, {browser}); "
             "quits only the ones that weren't already open",
             "  - changes volume, mute, light/dark mode and brightness, and puts each back after every task",
             f"  - opens one scratch {browser} window at example.com for the browser tasks and closes it at the end; "
             "visits public sites (example.com, wikipedia.org, apple.com, python.org, ...)",
             f"  - makes notes titled '{NOTE_PREFIX} ...' and deletes them (they go to Notes' Recently Deleted)",
             "  - copies text to the clipboard; your clipboard's TEXT is saved and put back (an image or file on "
             "the clipboard is NOT kept)",
             "  - never sends a message or email, posts, buys, installs, uses sudo, or touches Wi-Fi/Bluetooth"]
    if audio:
        lines.append("  - speaks each command into a file with `say -o` (nothing plays) and transcribes it")
    if live:
        lines += ["  - takes keyboard focus: don't type or click while it runs. Ctrl-C stops and restores."]
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--tasks", default=str(DEFAULT_TASKS))
    ap.add_argument("--live", action="store_true", help="run on the real Mac (needs --i-am-at-the-mac too)")
    ap.add_argument("--i-am-at-the-mac", dest="at_mac", action="store_true",
                    help="confirms you are at the Mac, watching, and can press Ctrl-C")
    ap.add_argument("--dry-run", action="store_true", help="SimBackend (the default; conflicts with --live)")
    ap.add_argument("--planner", choices=("auto", "rules", "ollama", "claude"), default="auto")
    ap.add_argument("--policy", choices=("strict", "normal"), default="normal")
    ap.add_argument("--audio", action="store_true", help="speak each task with `say -o` into a file, then STT")
    ap.add_argument("--voice", default="Samantha")
    ap.add_argument("--stt-model", default=None, help="default: the one `voxos mic-test` picked, else hybrid")
    ap.add_argument("--browser", default="Safari", choices=("Safari", "Google Chrome"))
    ap.add_argument("--categories", nargs="*")
    ap.add_argument("--ids", nargs="*")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--repeat", type=int, default=1, help="run the task list N times (more latency samples)")
    ap.add_argument("--no-preflight", action="store_true", help="skip planning each task on SimBackend first")
    ap.add_argument("--out", default=None, help="output folder (default logs/real_mac_bench/<time>-<mode>)")
    ap.add_argument("--max-steps", type=int, default=25)
    return ap


def _audio_parts(args, live: bool):
    """(stt, synth, model name) for --audio. Live: `say -o` + the configured speech model. Dry run: no audio is
    made; a stand-in returns the words (the STT numbers are then meaningless and reported as such)."""
    import numpy as np
    if not live:
        from voxos.voice.stt import FakeSTT
        spoken: list[str] = []

        def synth(text):
            spoken.append(text)
            return np.zeros(int(16000 * max(1.0, 0.35 * len(text.split()))), np.float32)
        return FakeSTT(lambda audio: spoken.pop(0) if spoken else ""), synth, "fake (dry run)"
    from voxos.eval.voice import say_to_array
    from voxos.voice.mictest import configured_model
    from voxos.voice.stt import DEFAULT_VOCAB, make_stt
    model = args.stt_model or configured_model("hybrid")
    stt = make_stt(model, vocabulary=list(dict.fromkeys([*DEFAULT_VOCAB, BENCH_NAME])))
    stt.warmup()
    tmp = Path(tempfile.mkdtemp(prefix="voxos-bench-say-"))

    def synth(text):
        return say_to_array(text, args.voice, tmp / "u.wav")
    return stt, synth, model


def main(argv: list[str] | None = None, input_fn: Callable[[str], str] = input) -> int:
    args = build_parser().parse_args(argv)
    if args.live and args.dry_run:
        print("--live and --dry-run contradict each other", file=sys.stderr)
        return 2
    if args.live and not args.at_mac:
        print("a live run needs both --live and --i-am-at-the-mac (it drives this Mac's apps while you watch)",
              file=sys.stderr)
        return 2
    live = bool(args.live and args.at_mac)
    tasks = load_tasks(args.tasks)
    if args.categories:
        tasks = [t for t in tasks if t.category in set(args.categories)]
    if args.ids:
        tasks = [t for t in tasks if t.id in set(args.ids)]
    if args.limit:
        tasks = tasks[: args.limit]
    home = os.path.expanduser("~") if live else "/Users/user"
    problems = {t.id: check_task_static(t, home) for t in tasks}
    problems = {k: v for k, v in problems.items() if v}
    if problems:
        for k, v in problems.items():
            print(f"task {k}: " + "; ".join(v), file=sys.stderr)
        print("refusing to run a task file that fails the static allowlist check", file=sys.stderr)
        return 2

    from voxos import cli
    router = cli.make_router()
    planners = cli.make_llm_planners(args.planner)
    refused_pre: dict[str, str] = {}
    if live and not args.no_preflight:
        print(f"preflight: planning the {len(tasks)} tasks on SimBackend first ...")
        refused_pre = preflight(tasks, args.planner, router=router, planners=planners, log=lambda s: None)
        for k, v in refused_pre.items():
            print(f"  refused before the live run: {k}: {v}")

    runner = Runner(live=live, planner=args.planner, policy=args.policy, audio=args.audio, voice=args.voice,
                    browser=args.browser, max_steps=args.max_steps, router=router, planners=planners)
    print(describe(tasks, live, runner.bench, args.browser, args.audio))
    errs = runner.preconditions()
    if errs:
        for e in errs:
            print(f"cannot start: {e}", file=sys.stderr)
        return 2
    if live:
        ans = input_fn("\nType yes to start (anything else cancels): ").strip().lower()
        if ans != "yes":
            print("cancelled; nothing was touched")
            return 1
    if args.audio:
        runner.stt, runner.synth, runner.stt_model = _audio_parts(args, live)

    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = Path(args.out or ROOT / "logs" / "real_mac_bench" / f"{stamp}-{'live' if live else 'dry'}")
    out.mkdir(parents=True, exist_ok=True)
    results: list[dict] = []
    meta = {"started": time.strftime("%Y-%m-%d %H:%M"), "live": live, "planner": args.planner, "policy": args.policy,
            "audio": args.audio, "stt_model": runner.stt_model, "browser": args.browser,
            "machine": f"{platform.machine()} ({'this Mac' if live else 'SimBackend on ' + platform.system()})",
            "macos": platform.mac_ver()[0] if live else None, "python": platform.python_version(),
            "commit": git_commit(), "tasks_file": os.path.relpath(args.tasks, ROOT), "n_tasks": len(tasks),
            "repeat": max(1, args.repeat), "ollama_model": os.environ.get("VOXOS_OLLAMA_MODEL", "qwen2.5:7b")}

    def handle_term(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, handle_term)
    final_notes: list[str] = []
    try:
        runner.begin()
        for rep in range(max(1, args.repeat)):
            for t in tasks:
                if t.id in refused_pre:
                    r = {"id": t.id, "category": t.category, "status": "refused", "turns": [], "e2e_ms": 0.0,
                         "reason": f"preflight: {refused_pre[t.id]}", "restore_notes": []}
                else:
                    r = runner.run_task(t)
                r["run"] = rep + 1
                results.append(r)
                mark = {"pass": "pass", "fail": "FAIL", "refused": "REFUSED", "skipped": "skip", "error": "ERROR"}
                extra = r.get("error") or r.get("reason") or "; ".join(r.get("failed_checks") or [])
                print(f"{mark[r['status']]:7} {t.id:34} {r.get('e2e_ms', 0):8.0f} ms  {extra[:110]}")
                if runner.interrupted:
                    raise KeyboardInterrupt
    except KeyboardInterrupt:
        print("\ninterrupted: putting everything back ...")
        runner.interrupted = True
    finally:
        old = signal.signal(signal.SIGINT, signal.SIG_IGN)
        try:
            final_notes = runner.end()
        finally:
            signal.signal(signal.SIGINT, old)
    meta["interrupted"] = runner.interrupted
    meta["final_restore_notes"] = final_notes
    summary = summarize(results)
    (out / "results.json").write_text(json.dumps({"meta": meta, "summary": summary, "results": results}, indent=2,
                                                 default=str), encoding="utf-8")
    e2e = [t["e2e_ms"] for r in results if r["status"] in ("pass", "fail", "error") for t in r["turns"]]
    (out / "latency.svg").write_text(svg_histogram(e2e, "VoxOS end-to-end latency per turn"), encoding="utf-8")
    md = render_markdown(meta, summary, results, "latency.svg")
    if final_notes:
        md += "\n## Final restore notes\n\n" + "\n".join(f"- {n}" for n in final_notes) + "\n"
    (out / "report.md").write_text(md, encoding="utf-8")
    rate = "-" if summary["pass_rate"] is None else f"{summary['pass_rate']:.1%}"
    tl = summary["turn_latency"]["e2e_ms"]
    print(f"\npassed {summary['passed']}/{summary['ran']} ({rate}); e2e per turn p50 {tl.get('p50', 0):.0f} ms, "
          f"p95 {tl.get('p95', 0):.0f} ms")
    for n in final_notes:
        print(f"restore: {n}")
    print(f"wrote {out / 'report.md'} and {out / 'results.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
