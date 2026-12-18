"""`voxos selfcheck --live`: the user walks through every Mac path that can only be verified live, one at a time.

Each check works on things it makes itself and removes afterwards:
  - Notes: a note titled "VoxOS self-check <stamp>" is created, added to, renamed and deleted; a second one with no
    title heading checks the rename fallback. Only notes whose title starts with "VoxOS self-check" are ever read
    or deleted, so the user's own notes are never touched.
  - Browser: a scratch window with two example.com tabs (addresses tagged "voxos-selfcheck") for list_tabs, switch,
    close, Back / Forward / Reload; at the end every tab tagged "voxos-selfcheck" is closed, and only those.
  - fill_form: a local HTML form (with a script that shows what the page itself saw) in that window; then Back
    from inside a focused text field.
  - System Settings: the Wi-Fi and Bluetooth panes are opened and their switches read, never pressed. The
    Appearance pane is read; it is switched to the other mode and back only if the user types y, and restored.
  - Mail: the 5 newest inbox messages are listed (read only; only the count is reported).
  - Finder: a scratch folder under ~/.voxos is opened with open_file; a scratch program in it must be asked about
    (the self-check answers no, so it never runs). The folder's window is closed and the folder deleted.

Nothing sends a message or an email: the steps go through the ToolRegistry (so the safety policy sees them) and
only the tools in ALLOWED_TOOLS may run. Each check is asked about first (y / n / q), prints PASS / FAIL / SKIP with
the error, and the report goes to ~/.voxos/selfcheck.txt.

Without --live the same checks run on SimBackend with every question answered yes (what the unit tests use).
"""

from __future__ import annotations

import os
import platform
import posixpath
import re
import shlex
import shutil
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from voxos.core.types import Action
from voxos.executors.base import BackendError
from voxos.executors.mac import applescript_quote

MARK = "voxos-selfcheck"                 # in every scratch address and file name
NOTE_PREFIX = "VoxOS self-check"         # every scratch note's title starts with this
SETTINGS = "System Settings"
REPORT = "~/.voxos/selfcheck.txt"
# the only tools the self-check runs: nothing that sends, deletes the user's things or runs code
ALLOWED_TOOLS = frozenset({"create_note", "add_to_note", "rename_note", "switch_tab", "close_tab", "browser_nav",
                           "fill_form", "click", "read_ui", "open_app", "quit_app", "set_toggle", "open_file",
                           "wait"})

FORM_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>VoxOS self-check form</title></head>
<body>
<h1>VoxOS self-check form</h1>
<p>Made by voxos selfcheck. Nothing here is sent anywhere.</p>
<form onsubmit="return false">
<p><label for="name">Full name</label> <input id="name" type="text"></p>
<p><label for="email">Email</label> <input id="email" type="text"></p>
<p><label for="company">Company</label> <input id="company" type="text"></p>
</form>
<p id="seen">Page saw: nothing yet</p>
<script>
// like a React page: the page only knows a value it was told about through an input event
const seen = {};
for (const el of document.querySelectorAll("input")) {
  el.addEventListener("input", () => {
    seen[el.id] = el.value;
    document.getElementById("seen").textContent = "Page saw: " + Object.values(seen).join(" | ");
  });
}
</script>
</body></html>
"""

RELOAD_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>VoxOS self-check page</title></head>
<body><p>Made by voxos selfcheck.</p>
<script>document.title = "VoxOS self-check page " + Date.now();</script>
</body></html>
"""


class CheckFailed(Exception):
    pass


@dataclass
class Item:
    key: str
    title: str
    what: str                                   # what it will do, shown before asking
    run: Callable[["SelfCheck"], str]           # returns a detail line; raises on failure
    cleanup: Callable[["SelfCheck"], None] | None = None


@dataclass
class Result:
    key: str
    title: str
    status: str                                 # PASS / FAIL / SKIP
    detail: str = ""
    error: str = ""
    cleanup_error: str = ""

    def line(self) -> str:
        out = f"{self.status:4}  {self.title}"
        if self.detail:
            out += f": {self.detail}"
        if self.error:
            out += f"\n      error: {self.error}"
        if self.cleanup_error:
            out += f"\n      cleanup: {self.cleanup_error}"
        return out


# ---------------------------------------------------------------------------------------------- fixtures
class SimFixtures:
    """The scratch things on SimBackend (tests and `voxos selfcheck` without --live)."""

    def __init__(self, backend):
        self.b = backend
        self.home = backend.home

    def write_file(self, path: str, text: str, executable: bool = False) -> None:
        self.b._mkdirs(posixpath.dirname(path))
        self.b.files[path] = text
        if executable:
            self.b.executables.add(path)

    def remove_dir(self, path: str) -> None:
        self.b._remove_tree(path)

    def exists(self, path: str) -> bool:
        return self.b._exists(path)

    # notes: only titles starting with NOTE_PREFIX
    def note_titles(self) -> list[str]:
        return [n["title"] for n in self.b.notes if n["title"].startswith(NOTE_PREFIX)]

    def note_body(self, title: str) -> str:
        return next((n["body"] for n in self.b.notes if n["title"] == title), "")

    def make_plain_note(self, title: str) -> None:
        self.b.create_note(title, "made by voxos selfcheck, no title heading")

    def delete_note(self, title: str) -> int:
        _own_note(title)
        before = len(self.b.notes)
        self.b.notes = [n for n in self.b.notes if n["title"] != title]
        self.b.selected_note = len(self.b.notes) - 1
        self.b._cache.pop("Notes", None)
        return before - len(self.b.notes)

    # browser: the Sim has one shared set of tabs
    def open_window(self, browser: str, urls: list[str]) -> None:
        for u in urls:
            self.b.tabs.append(self.b._tab(u))
        self.b.active_tab = len(self.b.tabs) - 1
        self.b._set_front(browser)

    def _scratch(self) -> dict | None:
        return self.b._active() if self.b.tabs and MARK in self.b._active()["url"] else None

    def active_url(self, browser: str) -> str:
        t = self._scratch()
        return t["url"] if t else ""

    def navigate(self, browser: str, url: str) -> None:
        if self._scratch() is None:
            raise BackendError("the scratch window isn't in front")
        self.b._navigate(url)
        if url.startswith("file://") and url.endswith("form.html"):
            key = url[len("file://"):].lower().lstrip("/")
            self.b.web_forms[key] = {"fields": ["Full name", "Email", "Company"], "submit": "Submit",
                                     "optional": ["Full name", "Email", "Company"]}

    def page_stamp(self, browser: str) -> str:
        return str(self.b.reloads)

    def page_saw(self, browser: str) -> str:
        return " | ".join(v for k, v in self.b.page_forms.items() if k.startswith("page:") and v)

    def close_scratch_tabs(self, browser: str) -> int:
        keep = [t for t in self.b.tabs if MARK not in t["url"]]
        n = len(self.b.tabs) - len(keep)
        self.b.tabs = keep
        self.b.active_tab = max(0, len(keep) - 1)
        return n

    # finder
    def finder_folder(self) -> str:
        return self.b.finder_dir if self.b.frontmost == "Finder" else ""

    def close_finder_window(self, path: str) -> None:
        if self.b.finder_dir == path:
            self.b.finder_dir = self.home

    # system settings ground truth
    def appearance(self) -> str:
        return self.b.settings["appearance"]

    def wifi_on(self) -> bool | None:
        return bool(self.b.settings["wifi"])


def _own_note(title: str) -> None:
    if not str(title).startswith(NOTE_PREFIX):
        raise ValueError(f"the self-check only deletes its own notes, not {title!r}")


def _q(s: str) -> str:
    return applescript_quote(s)


class MacFixtures:
    """The scratch things on the real Mac. Every script reads or changes only notes titled NOTE_PREFIX... and tabs
    whose address has MARK in it."""

    def __init__(self, backend):
        self.b = backend
        self.home = backend.home

    def osa(self, script: str) -> str:
        return self.b.run_applescript(script).strip()

    def write_file(self, path: str, text: str, executable: bool = False) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        if executable:
            os.chmod(path, 0o755)

    def remove_dir(self, path: str) -> None:
        if MARK not in path:
            raise ValueError(f"not a self-check folder: {path}")
        shutil.rmtree(path, ignore_errors=True)

    def exists(self, path: str) -> bool:
        return os.path.exists(path)

    # notes
    @staticmethod
    def note_titles_script() -> str:
        return ('tell application "Notes"\n set out to {}\n'
                f' repeat with n in (notes whose name starts with {_q(NOTE_PREFIX)})\n'
                '  if name of container of n is not "Recently Deleted" then set end of out to (name of n)\n'
                ' end repeat\n'
                " set AppleScript's text item delimiters to linefeed\n return out as text\nend tell")

    def note_titles(self) -> list[str]:
        return [x for x in self.osa(self.note_titles_script()).splitlines() if x.strip()]

    @staticmethod
    def note_body_script(title: str) -> str:
        _own_note(title)
        return ('tell application "Notes"\n'
                f' repeat with n in (notes whose name is {_q(title)})\n'
                '  if name of container of n is not "Recently Deleted" then return body of n\n'
                ' end repeat\n return ""\nend tell')

    def note_body(self, title: str) -> str:
        return self.osa(self.note_body_script(title))

    @staticmethod
    def plain_note_script(title: str) -> str:
        _own_note(title)
        body = f"<div>{title}</div><div>made by voxos selfcheck, no title heading</div>"
        return f'tell application "Notes" to make new note with properties {{body:{_q(body)}}}'

    def make_plain_note(self, title: str) -> None:
        self.osa(self.plain_note_script(title))

    @staticmethod
    def delete_note_script(title: str) -> str:
        _own_note(title)
        return ('tell application "Notes"\n set k to 0\n'
                f' repeat with n in (notes whose name is {_q(title)})\n'
                '  if name of container of n is not "Recently Deleted" then\n   delete n\n   set k to k + 1\n  end if\n'
                ' end repeat\n return k as text\nend tell')

    def delete_note(self, title: str) -> int:
        out = self.osa(self.delete_note_script(title))
        return int(out) if out.isdigit() else 0

    # browser
    @staticmethod
    def _chromium(browser: str) -> bool:
        return browser != "Safari"

    @classmethod
    def open_window_script(cls, browser: str, urls: list[str]) -> str:
        first, rest = urls[0], urls[1:]
        if cls._chromium(browser):
            lines = [f'tell application "{browser}"', " activate", " set w to make new window",
                     f" set URL of active tab of w to {_q(first)}"]
            lines += [f" make new tab at end of tabs of w with properties {{URL:{_q(u)}}}" for u in rest]
        else:
            lines = [f'tell application "{browser}"', " activate",
                     f" make new document with properties {{URL:{_q(first)}}}"]
            lines += [f" tell front window to set current tab to (make new tab at end of tabs with properties "
                      f"{{URL:{_q(u)}}})" for u in rest]
        return "\n".join(lines + ["end tell"])

    def open_window(self, browser: str, urls: list[str]) -> None:
        self.osa(self.open_window_script(browser, urls))
        for _ in range(40):                       # until every tab has its address
            got = {t["url"] for t in self.b.list_tabs() if t["browser"] == browser}
            if all(any(u.rstrip("/") in g for g in got) for u in urls):
                return
            time.sleep(0.25)
        raise BackendError(f"{browser} didn't open the scratch tabs")

    @classmethod
    def _in_scratch_window(cls, browser: str, body: str) -> str:
        """Run body with w = the first window that has a self-check tab and a = its active tab."""
        active = "active tab of w" if cls._chromium(browser) else "current tab of w"
        return (f'tell application "{browser}"\n repeat with w in windows\n  repeat with t in tabs of w\n'
                '   set u to URL of t\n'
                f'   if u is not missing value and u contains {_q(MARK)} then\n'
                f'    set a to {active}\n{body}\n'
                '   end if\n  end repeat\n end repeat\n return ""\nend tell')

    @classmethod
    def active_url_script(cls, browser: str) -> str:
        return cls._in_scratch_window(browser, "    return URL of a")

    def active_url(self, browser: str) -> str:
        return self.osa(self.active_url_script(browser))

    @classmethod
    def navigate_script(cls, browser: str, url: str) -> str:
        return cls._in_scratch_window(browser, f"    set URL of a to {_q(url)}\n    return \"ok\"")

    def navigate(self, browser: str, url: str) -> None:
        if self.osa(self.navigate_script(browser, url)) != "ok":
            raise BackendError("the scratch window is gone")
        self._settle(browser, lambda u: u.rstrip("/") == url.rstrip("/"))

    def _settle(self, browser: str, ok: Callable[[str], bool], tries: int = 40) -> str:
        u = ""
        for _ in range(tries):
            u = self.active_url(browser)
            if ok(u):
                return u
            time.sleep(0.25)
        return u

    @classmethod
    def page_stamp_script(cls, browser: str) -> str:
        return cls._in_scratch_window(browser, "    return " + ("title of a" if cls._chromium(browser) else "name of a"))

    def page_stamp(self, browser: str) -> str:
        return self.osa(self.page_stamp_script(browser))

    def page_saw(self, browser: str) -> str:
        root = self.b.ui_tree(browser, 30)
        for n in root.walk():
            for text in (n.label, n.value):
                if str(text or "").startswith("Page saw:"):
                    return str(text)[len("Page saw:"):].strip()
        return ""

    @classmethod
    def close_scratch_script(cls, browser: str) -> str:
        return (f'tell application "{browser}"\n set k to 0\n repeat with w in (reverse of (windows as list))\n'
                '  set ts to tabs of w\n  repeat with i from (count of ts) to 1 by -1\n'
                '   set u to URL of (item i of ts)\n'
                f'   if u is not missing value and u contains {_q(MARK)} then\n'
                '    close (item i of ts)\n    set k to k + 1\n   end if\n  end repeat\n end repeat\n'
                ' return k as text\nend tell')

    def close_scratch_tabs(self, browser: str) -> int:
        if browser not in self.b.running_apps():
            return 0
        out = self.osa(self.close_scratch_script(browser))
        return int(out) if out.isdigit() else 0

    # finder
    FINDER_FOLDER = ('tell application "Finder"\n if (count of Finder windows) is 0 then return ""\n'
                     ' return POSIX path of (target of front Finder window as alias)\nend tell')

    def finder_folder(self) -> str:
        return self.osa(self.FINDER_FOLDER).rstrip("/")

    @staticmethod
    def close_finder_script(path: str) -> str:
        return ('tell application "Finder"\n repeat with w in (every Finder window)\n  try\n'
                f'   if POSIX path of (target of w as alias) is {_q(path.rstrip("/") + "/")} then close w\n'
                '  end try\n end repeat\nend tell')

    def close_finder_window(self, path: str) -> None:
        self.osa(self.close_finder_script(path))

    # system settings ground truth, read with `defaults` / `networksetup` (read-only)
    def appearance(self) -> str:
        r = self.b.run_shell("defaults read -g AppleInterfaceStyleSwitchesAutomatically 2>/dev/null; echo; "
                             "defaults read -g AppleInterfaceStyle 2>/dev/null")
        auto, _, style = r.stdout.partition("\n")
        if auto.strip() == "1":
            return "Auto"
        return "Dark" if "dark" in style.lower() else "Light"

    def wifi_on(self) -> bool | None:
        r = self.b.run_shell("networksetup -listallhardwareports | awk '/Wi-Fi/{getline; print $2; exit}'")
        dev = r.stdout.strip()
        if not dev:
            return None
        r = self.b.run_shell(f"networksetup -getairportpower {shlex.quote(dev)}")
        out = r.stdout.lower()
        return True if out.rstrip().endswith("on") else False if out.rstrip().endswith("off") else None


# ---------------------------------------------------------------------------------------------- the run
class SelfCheck:
    def __init__(self, registry, fixtures, *, browser: str = "Safari", ask: Callable[[str], str] = input,
                 out: Callable[[str], None] = print, report: str | None = None, live: bool = False,
                 each_step: bool = False, clock: Callable[[], float] = time.time):
        self.reg = registry
        self.fx = fixtures
        self.browser = browser
        self._ask = ask
        self.out = out
        self.report = report
        self.live = live
        self.each_step = each_step
        self.stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(clock()))
        self.scratch = posixpath.join(fixtures.home, ".voxos", f"{MARK}-{self.stamp}")
        self.note = f"{NOTE_PREFIX} {self.stamp}"
        self.urls = {k: f"https://example.com/?{MARK}={k}" for k in ("alpha", "bravo")}
        self.ran: list[Action] = []
        self.results: list[Result] = []
        self.state: dict[str, Any] = {}
        self.decline_confirms = False
        self._quit = False

    # -- asking
    def ask(self, question: str) -> str:
        try:
            return (self._ask(question) or "").strip().lower()
        except EOFError:
            return "q"

    def yes(self, question: str) -> bool:
        return self.ask(question + " [y/N] ").startswith("y")

    def confirm(self, action: Action, risk, reason: str) -> bool:
        """The registry's confirm callback: what VoxOS would ask the user, asked here too."""
        if self.decline_confirms:
            self.out(f"      VoxOS asked to confirm {action.tool} ({reason}); the self-check answers no")
            self.state["asked"] = reason
            return False
        return self.yes(f"      VoxOS asks to confirm {action.tool} {action.args} ({reason}). Allow?")

    # -- one tool call, through the registry
    def step(self, tool: str, **args) -> Any:
        if tool not in ALLOWED_TOOLS:
            raise CheckFailed(f"the self-check never runs {tool}")
        act = Action(tool, args, why=f"voxos selfcheck: {tool}")
        if self.each_step and not self.yes(f"    next: {tool} {args}. Run it?"):
            raise CheckFailed(f"stopped before {tool}")
        self.ran.append(act)
        r = self.reg.execute(act)
        self.out(f"    {tool} {args} -> " + ("ok" if r.ok else f"FAILED: {r.error}"))
        if not r.ok:
            raise CheckFailed(f"{tool}: {r.error}")
        return r.output

    # -- items
    def items(self) -> list[Item]:
        b = self.browser
        return [
            Item("notes", "Notes: create, add to, rename, delete a test note",
                 f"creates a note titled {self.note!r}, adds a line, renames it, then deletes it",
                 _notes, _notes_cleanup),
            Item("notes-fallback", "Notes: rename a note with no title heading (the 'set name of' fallback)",
                 f"creates {self.note + ' plain'!r} as plain text, renames it, then deletes it",
                 _notes_fallback, _notes_cleanup),
            Item("tabs", f"{b}: list, switch and close tabs",
                 f"opens a new {b} window with two example.com tabs, lists them, switches between them (by "
                 "address and 'the other tab') and closes one", _tabs, _tabs_cleanup),
            Item("nav", f"{b}: Back, Forward, Reload",
                 "in that window goes to a local page, then Back, Forward and Reload", _nav, _tabs_cleanup),
            Item("form", f"{b}: fill_form on a local form, then Back from inside a text field",
                 "loads a local HTML form (nothing is sent anywhere), fills Full name and Email by their labels, "
                 "checks what the page's own script saw, clicks into a field and says Back", _form, _tabs_cleanup),
            Item("settings-read", "System Settings: open the Wi-Fi and Bluetooth panes and read their switches",
                 "opens System Settings, selects the Wi-Fi and the Bluetooth rows in the sidebar and reads the "
                 "switches there. No switch is pressed", _settings_read, _settings_cleanup),
            Item("settings-appearance", "System Settings: Appearance (switched only if you say so)",
                 "opens the Appearance pane and reads Light / Dark / Auto; asks before switching to the other "
                 "mode, and switches back right after", _appearance, _settings_cleanup),
            Item("mail-read", "Mail: list the inbox (read only)",
                 "reads the sender and subject of the 5 newest inbox messages (what \"the email from Sara\" looks "
                 "through). Nothing is selected, opened, marked or sent; only the count goes in the report",
                 _mail_read),
            Item("finder", "Finder: open_file on a scratch folder",
                 f"makes {self.scratch} with a text file, opens the folder in Finder, then closes that window",
                 _finder, _finder_cleanup),
            Item("program", "open_file asks before opening a program",
                 "makes a scratch program (a shell script with no extension) and asks VoxOS to open it; VoxOS must ask first, and the self-check "
                 "answers no, so it never runs", _program, _finder_cleanup),
        ]

    def run(self, only: list[str] | None = None) -> list[Result]:
        items = [i for i in self.items() if not only or i.key in only]
        self.out(f"VoxOS self-check ({'live, on this Mac' if self.live else 'SimBackend'}), {len(items)} checks. "
                 "Each one is asked about first: y runs it, n skips it, q stops.")
        for it in items:
            if self._quit:
                self.results.append(Result(it.key, it.title, "SKIP", "stopped"))
                continue
            self.out(f"\n{it.title}\n  {it.what}")
            a = self.ask(f"  Run \"{it.title}\"? [y/N/q] ")
            if a.startswith("q"):
                self._quit = True
            if not a.startswith("y"):
                self.results.append(Result(it.key, it.title, "SKIP", "skipped" if not self._quit else "stopped"))
                self.out("SKIP")
                continue
            self.reg.new_turn()
            res = Result(it.key, it.title, "PASS")
            try:
                res.detail = it.run(self) or ""
            except Exception as e:      # a check that breaks is a FAIL, never a crash
                res.status, res.error = "FAIL", (str(e) if isinstance(e, (CheckFailed, BackendError))
                                                 else f"{type(e).__name__}: {e}")
            finally:
                if it.cleanup is not None:
                    try:
                        it.cleanup(self)
                    except Exception as e:
                        res.cleanup_error = f"{type(e).__name__}: {e}"
            self.results.append(res)
            self.out(res.line())
        try:
            self.fx.close_scratch_tabs(self.browser)
            if self.fx.exists(self.scratch):
                self.fx.remove_dir(self.scratch)
        except Exception as e:
            self.out(f"final cleanup: {e}")
        self.write_report()
        return self.results

    def summary(self) -> str:
        n = {s: sum(r.status == s for r in self.results) for s in ("PASS", "FAIL", "SKIP")}
        return f"{n['PASS']} passed, {n['FAIL']} failed, {n['SKIP']} skipped"

    def report_text(self) -> str:
        head = [f"VoxOS self-check {time.strftime('%Y-%m-%d %H:%M:%S')}",
                f"mode: {'live' if self.live else 'sim'}; browser: {self.browser}; macOS "
                f"{platform.mac_ver()[0] or '?'}", self.summary(), ""]
        return "\n".join(head + [r.line() for r in self.results]) + "\n"

    def write_report(self) -> None:
        self.out("\n" + self.summary())
        if not self.report:
            return
        path = os.path.expanduser(self.report)
        from voxos.core.privacy import write_private      # 0600 in a 0700 folder, like every VoxOS store
        write_private(path, self.report_text(), private_folder=False)
        self.out(f"report: {path}")


# ---------------------------------------------------------------------------------------------- the checks
def _expect(cond: bool, msg: str) -> None:
    if not cond:
        raise CheckFailed(msg)


def _notes(sc: SelfCheck) -> str:
    t, new = sc.note, sc.note + " renamed"
    sc.state["notes"] = [t, new]
    _expect(t not in sc.fx.note_titles(), f"a note called {t!r} is already there")
    sc.step("create_note", title=t, body="Made by voxos selfcheck; it deletes this note.")
    titles = sc.fx.note_titles()
    _expect(titles.count(t) == 1, f"create_note: expected one note {t!r}, Notes has {titles.count(t)}")
    listed = sc.reg.backend.note_titles()            # what "which note?" reads: every title
    _expect(t in listed, f"note_titles doesn't list {t!r} ({len(listed)} titles)")
    sc.step("add_to_note", title=t, text="second line from the self-check")
    _expect("second line from the self-check" in sc.fx.note_body(t), "add_to_note: the line isn't in the note")
    sc.step("rename_note", title=t, new_title=new)
    titles = sc.fx.note_titles()
    _expect(new in titles and t not in titles, f"rename_note: titles now {titles}")
    _expect("second line" in sc.fx.note_body(new), "rename_note: the renamed note lost its text")
    gone = sc.fx.delete_note(new)
    _expect(gone == 1 and new not in sc.fx.note_titles(), f"delete: {gone} deleted, still listed")
    return "created, added to, renamed and deleted"


def _notes_fallback(sc: SelfCheck) -> str:
    t, new = sc.note + " plain", sc.note + " plain renamed"
    sc.state["notes"] = [t, new]
    sc.fx.make_plain_note(t)
    _expect(t in sc.fx.note_titles(), f"couldn't make the plain note {t!r}")
    sc.step("rename_note", title=t, new_title=new)
    titles = sc.fx.note_titles()
    _expect(new in titles and t not in titles, f"rename_note (no heading): titles now {titles}")
    return "renamed through 'set name of'"


def _notes_cleanup(sc: SelfCheck) -> None:
    for t in sc.state.pop("notes", []):
        sc.fx.delete_note(t)
    left = [t for t in sc.fx.note_titles() if sc.stamp in t]
    if left:
        raise CheckFailed(f"test notes left behind: {left}")


def _open_scratch(sc: SelfCheck) -> None:
    sc.fx.close_scratch_tabs(sc.browser)
    sc.fx.open_window(sc.browser, list(sc.urls.values()))


def _tabs(sc: SelfCheck) -> str:
    _open_scratch(sc)
    tabs = [t for t in sc.reg.backend.list_tabs() if MARK in t["url"]]
    _expect(len(tabs) == 2, f"list_tabs: found {len(tabs)} self-check tabs, not 2 ({tabs})")
    _expect(all(t.get("title") for t in tabs), f"list_tabs: a tab has no title ({tabs})")
    sc.step("switch_tab", query="voxos selfcheck alpha")
    _expect("alpha" in sc.fx.active_url(sc.browser), f"switch_tab: in front is {sc.fx.active_url(sc.browser)!r}")
    sc.step("switch_tab", query="the next tab")
    _expect("bravo" in sc.fx.active_url(sc.browser),
            f"switch_tab 'the next tab': in front is {sc.fx.active_url(sc.browser)!r}")
    sc.step("close_tab", query="voxos selfcheck bravo")
    left = [t["url"] for t in sc.reg.backend.list_tabs() if MARK in t["url"]]
    _expect(len(left) == 1 and "alpha" in left[0], f"close_tab: self-check tabs left {left}")
    _expect(sc.browser in sc.reg.backend.running_apps(), "close_tab quit the browser")
    return f"listed 2 tabs ({tabs[0]['title']!r}), switched by address and position, closed one"


def _local_url(sc: SelfCheck, name: str, html: str) -> str:
    path = posixpath.join(sc.scratch, f"{MARK}-{name}.html")
    sc.fx.write_file(path, html)
    return "file://" + path


def _nav(sc: SelfCheck) -> str:
    _open_scratch(sc)
    a = sc.urls["alpha"]
    sc.step("switch_tab", query="voxos selfcheck alpha")
    page = _local_url(sc, "page", RELOAD_HTML)
    sc.fx.navigate(sc.browser, page)
    sc.step("browser_nav", action="back", app=sc.browser)
    u = sc.fx._settle(sc.browser, lambda u: "alpha" in u) if sc.live else sc.fx.active_url(sc.browser)
    _expect("alpha" in u, f"back: the page is {u!r}, not {a}")
    sc.step("browser_nav", action="forward", app=sc.browser)
    u = sc.fx._settle(sc.browser, lambda u: u.endswith("page.html")) if sc.live else sc.fx.active_url(sc.browser)
    _expect(u.endswith("page.html"), f"forward: the page is {u!r}")
    if sc.live:
        time.sleep(0.5)
    before = sc.fx.page_stamp(sc.browser)
    sc.step("browser_nav", action="reload", app=sc.browser)
    after = before
    for _ in range(20 if sc.live else 1):
        after = sc.fx.page_stamp(sc.browser)
        if after != before:
            break
        time.sleep(0.25)
    _expect(after != before, f"reload: the page didn't load again (still {before!r})")
    return "back, forward and reload each did it"


def _form(sc: SelfCheck) -> str:
    _open_scratch(sc)
    sc.step("switch_tab", query="voxos selfcheck alpha")
    form = _local_url(sc, "form", FORM_HTML)
    sc.fx.navigate(sc.browser, form)
    if sc.live:
        time.sleep(1.0)
    out = sc.step("fill_form", fields="the full name Jane Selfcheck and the email jane@example.com", app=sc.browser)
    root = sc.reg.backend.ui_tree(sc.browser, 30)
    vals = {n.label: n.value for n in root.walk() if n.role in ("text_field", "text_area") and n.label}
    _expect(vals.get("Full name") == "Jane Selfcheck" and vals.get("Email") == "jane@example.com",
            f"fill_form said {out!r} but the fields read {vals}")
    _expect(not vals.get("Company"), f"Company was filled: {vals.get('Company')!r}")
    saw = sc.fx.page_saw(sc.browser)
    _expect("Jane Selfcheck" in saw and "jane@example.com" in saw,
            f"the fields show the values but the page's script saw {saw!r}: a React-style page would lose them")
    # Back from inside a focused text field (Cmd+[ there may indent instead)
    field = next((n for n in root.walk() if n.label == "Email" and n.role == "text_field"), None)
    _expect(field is not None, "no Email field to click into")
    sc.step("click", app=sc.browser, path=field.path)
    sc.step("browser_nav", action="back", app=sc.browser)
    u = sc.fx._settle(sc.browser, lambda u: "alpha" in u) if sc.live else sc.fx.active_url(sc.browser)
    _expect("alpha" in u, f"back from a focused text field: the page is {u!r} (the key may have gone to the field)")
    return "Full name and Email filled, Company left empty, the page saw both; Back worked from a text field"


def _tabs_cleanup(sc: SelfCheck) -> None:
    sc.fx.close_scratch_tabs(sc.browser)
    left = [t["url"] for t in sc.reg.backend.list_tabs() if MARK in t["url"]]
    if left:
        raise CheckFailed(f"self-check tabs left open: {left}")


def _open_settings(sc: SelfCheck) -> None:
    sc.state.setdefault("settings_was_running", SETTINGS in sc.reg.backend.running_apps())
    sc.step("open_app", name=SETTINGS)
    sc.step("wait", seconds=1.5 if sc.live else 0)
    sc.step("read_ui", app=SETTINGS)


def _pane(sc: SelfCheck, name: str) -> None:
    """Select the sidebar row named name and check its pane came up."""
    root = sc.reg.backend.ui_tree(SETTINGS, 30)
    want = _key(name)          # "Wi-Fi" as System Settings writes it may have a non-breaking hyphen
    rows = [n for n in root.walk() if n.role in ("row", "cell", "outline_row") and _key(n.label) == want and n.path]
    _expect(len(rows) >= 1, f"no sidebar row labelled {name!r} (rows: "
            + ", ".join(sorted({n.label for n in root.walk() if n.role in ('row', 'cell') and n.label}))[:200] + ")")
    sc.step("click", app=SETTINGS, path=rows[0].path)
    sc.step("wait", seconds=1.0 if sc.live else 0)


def _key(label: str | None) -> str:
    return "".join(re.findall(r"[a-z0-9]+", str(label or "").lower()))


def _switches(sc: SelfCheck, label: str) -> list:
    return sc.reg._toggles(SETTINGS, label)


def _settings_read(sc: SelfCheck) -> str:
    _open_settings(sc)
    found = []
    for name in ("Wi-Fi", "Bluetooth"):
        _pane(sc, name)
        hits = _switches(sc, name)
        _expect(len(hits) == 1, f"{name} pane: {len(hits)} switches labelled {name!r} "
                f"({[(n.role, n.label) for n in hits[:4]]})")
        on = str(hits[0].value).strip().lower() in sc.reg._ON
        found.append(f"{name} {'on' if on else 'off'} ({hits[0].role})")
        if name == "Wi-Fi":
            truth = sc.fx.wifi_on()
            _expect(truth is None or truth == on, f"the Wi-Fi switch reads {'on' if on else 'off'}, "
                    f"but networksetup says {'on' if truth else 'off'}")
    return "read " + ", ".join(found) + "; nothing pressed"


def _appearance(sc: SelfCheck) -> str:
    _open_settings(sc)
    _pane(sc, "Appearance")
    modes = {m: _switches(sc, m) for m in ("Light", "Dark", "Auto")}
    missing = [m for m in ("Light", "Dark") if len(modes[m]) != 1]
    _expect(not missing, f"Appearance: no single option labelled {missing} "
            f"({ {m: [(n.role, n.label) for n in h[:3]] for m, h in modes.items()} })")
    truth = sc.fx.appearance()
    shown = [m for m, h in modes.items() if h and str(h[0].value).strip().lower() in sc.reg._ON]
    _expect(shown == [truth], f"Appearance shows {shown or 'nothing'} selected; the Mac is in {truth} mode")
    other = "Light" if truth == "Dark" else "Dark"
    if not sc.yes(f"  Switch the Mac to {other} mode and straight back to {truth}?"):
        return f"read: {truth} selected (not switched)"
    sc.state["appearance"] = truth
    sc.step("set_toggle", app=SETTINGS, label=other, on=True, section="Appearance")
    _wait_for(sc, lambda: sc.fx.appearance() == other)
    _expect(sc.fx.appearance() == other, f"set_toggle {other}: the Mac is still {sc.fx.appearance()}")
    sc.step("set_toggle", app=SETTINGS, label=truth, on=True, section="Appearance")
    _wait_for(sc, lambda: sc.fx.appearance() == truth)
    _expect(sc.fx.appearance() == truth, f"set_toggle {truth}: the Mac is {sc.fx.appearance()}")
    sc.state.pop("appearance", None)
    return f"switched {truth} -> {other} -> {truth}"


def _wait_for(sc: SelfCheck, cond: Callable[[], bool]) -> None:
    for _ in range(12 if sc.live else 1):
        if cond():
            return
        time.sleep(0.25)


def _settings_cleanup(sc: SelfCheck) -> None:
    want = sc.state.pop("appearance", None)
    if want and sc.fx.appearance() != want:          # a switch that wasn't undone is put back
        sc.reg.execute(Action("set_toggle", {"app": SETTINGS, "label": want, "on": True, "section": "Appearance"}))
        if sc.fx.appearance() != want:
            raise CheckFailed(f"couldn't put Appearance back to {want}: do it in System Settings")
    if not sc.state.pop("settings_was_running", True) and SETTINGS in sc.reg.backend.running_apps():
        sc.reg.execute(Action("quit_app", {"name": SETTINGS}))


def _mail_read(sc: SelfCheck) -> str:
    msgs = sc.reg.backend.mail_messages(5)
    _expect(all(str(m.get("id", "")).isdigit() and "subject" in m and m.get("from") for m in msgs),
            f"mail_messages: rows without an id / sender ({len(msgs)} rows)")
    ages = [m["age"] for m in msgs if m.get("age") is not None]
    _expect(ages == sorted(ages), "mail_messages: not newest first")
    return f"read {len(msgs)} messages" + ("" if msgs else " (the inbox is empty)")


def _finder(sc: SelfCheck) -> str:
    sc.fx.write_file(posixpath.join(sc.scratch, "hello.txt"), "made by voxos selfcheck\n")
    sc.step("open_file", path=sc.scratch)
    got = ""
    for _ in range(12 if sc.live else 1):
        got = sc.fx.finder_folder()
        if got == sc.scratch:
            break
        time.sleep(0.25)
    _expect(got == sc.scratch, f"open_file: Finder's front window shows {got!r}, not {sc.scratch}")
    return "Finder showed the scratch folder"


def _program(sc: SelfCheck) -> str:
    prog = posixpath.join(sc.scratch, f"{MARK}-program")       # no extension: only its x bit says
    proof = posixpath.join(sc.scratch, "it-ran.txt")
    sc.fx.write_file(prog, f"#!/bin/sh\ntouch {shlex.quote(proof)}\n", executable=True)
    sc.decline_confirms, sc.state["asked"] = True, None
    try:
        r = sc.reg.execute(Action("open_file", {"path": prog}, why="voxos selfcheck: open_file"))
    finally:
        sc.decline_confirms = False
    sc.ran.append(Action("open_file", {"path": prog}))
    _expect(sc.state.get("asked") is not None, "open_file on a program wasn't asked about")
    _expect(not r.ok and r.skipped, f"open_file on a program wasn't stopped: {r.output or r.error}")
    if sc.live:
        time.sleep(1.0)
    _expect(not sc.fx.exists(proof), "the program ran")
    return f"asked first ({sc.state['asked']}); declined, nothing ran"


def _finder_cleanup(sc: SelfCheck) -> None:
    sc.fx.close_finder_window(sc.scratch)
    if sc.fx.exists(sc.scratch):
        sc.fx.remove_dir(sc.scratch)


# ---------------------------------------------------------------------------------------------- entry
def build(live: bool, browser: str = "Safari", setup: dict | None = None, **kw) -> SelfCheck:
    from voxos.executors.registry import ToolRegistry
    from voxos.executors.safety import SafetyPolicy
    if live:
        from voxos.executors.audit import AuditLog
        from voxos.executors.mac import MacBackend
        backend = MacBackend()
        fx: Any = MacFixtures(backend)
        audit = AuditLog()
    else:
        from voxos.executors.sim import SimBackend
        backend = SimBackend(setup or {"running": ["Finder"]})
        fx = SimFixtures(backend)
        audit = None
        kw.setdefault("ask", lambda q: "y")
        kw.setdefault("report", None)
    sc = SelfCheck(None, fx, browser=browser, live=live, **kw)
    sc.reg = ToolRegistry(backend, policy=SafetyPolicy("normal"), confirm=sc.confirm, audit=audit,
                          sleep=time.sleep if live else (lambda s: None))
    return sc


def main(live: bool, browser: str = "Safari", report: str | None = None, only: list[str] | None = None,
         each_step: bool = False, stdin_tty: bool | None = None) -> int:
    import sys
    if live:
        if not (sys.stdin.isatty() if stdin_tty is None else stdin_tty):
            print("voxos selfcheck --live asks before every check: run it in a terminal you type into.")
            return 2
        sc = build(True, browser, report=report or REPORT, each_step=each_step)
    else:
        sc = build(False, browser, report=report, each_step=each_step)
    sc.run(only)
    return 0 if all(r.status != "FAIL" for r in sc.results) else 1
