"""MacBackend: drives the real Mac.

- apps: NSWorkspace (running / frontmost / launch / activate / terminate); installed apps by scanning
  /Applications, /System/Applications (+ Utilities) and ~/Applications
- UI: the Accessibility API (AXUIElement*) through pyobjc. ui_tree() caches the AX element for every path so
  press(path) / set_value(path) hit exactly the element the planner saw.
- keys: Quartz CGEvents (key_combo with the full keycode map, type_text via CGEventKeyboardSetUnicodeString)
- pixels: screen_size (CGDisplayBounds of the main display, points), click_at (Quartz mouse events: move, down, up;
  double-click via kCGMouseEventClickState), window_bounds (CGWindowListCopyWindowInfo), capture (screencapture -R)
- system: osascript (volume, media, notifications, Notes, Terminal), `open`, `screencapture -x`, `mdfind`, `say`

Every subprocess has a timeout. All AppleScript string literals go through applescript_quote(); all shell words
through shlex.quote(). pyobjc is imported lazily and every OS dependency is injectable, so the command construction
is unit-tested without touching the machine.

Permissions: Accessibility (for AX and synthetic key/mouse events), Automation (Apple Events to Terminal, Notes, Music,
System Events) and Screen Recording (for look / click_text screenshots of other apps' windows) for whichever app runs
VoxOS (your terminal, or the VoxOS app).
"""

from __future__ import annotations

import html
import os
import re
import shlex
import subprocess
import tempfile
import time
from typing import Any, Callable

from voxos.executors.apps import resolve_app
from voxos.executors.base import BackendError, ShellResult, UINode
from voxos.executors.keys import KeyComboError, flags_for, keycode, parse_combo
from voxos.executors.tabs import find_tab, tab_index, tab_position, tab_words
from voxos.nlu.normalize import sound_key  # noqa: F401  (re-exported: callers import it from here)
from voxos.vision.geometry import Capture, Rect

ACCESSIBILITY_HELP = ("VoxOS needs Accessibility access to read and control apps: open System Settings > Privacy & "
                      "Security > Accessibility and enable your terminal app (or VoxOS), then restart it.")

APP_DIRS = ("/Applications", "/Applications/Utilities", "/System/Applications", "/System/Applications/Utilities",
            "~/Applications")

AX_ROLES = {
    "AXApplication": "application", "AXWindow": "window", "AXSheet": "sheet", "AXDialog": "dialog",
    "AXButton": "button", "AXTextField": "text_field", "AXTextArea": "text_area", "AXStaticText": "static_text",
    "AXSecureTextField": "secure_text_field", "AXSearchField": "text_field", "AXComboBox": "combo_box",
    "AXLink": "link", "AXCheckBox": "checkbox", "AXRadioButton": "radio", "AXPopUpButton": "popup",
    "AXMenuButton": "menu_button", "AXMenuBar": "menu_bar", "AXMenuBarItem": "menu_bar_item", "AXMenu": "menu",
    "AXMenuItem": "menu_item", "AXTabGroup": "tab_group", "AXTab": "tab", "AXRadioGroup": "radio_group",
    "AXToolbar": "toolbar", "AXGroup": "group", "AXScrollArea": "scroll_area", "AXScrollBar": "scroll_bar",
    "AXWebArea": "web_area", "AXList": "list", "AXTable": "table", "AXOutline": "outline", "AXRow": "row",
    "AXColumn": "column", "AXCell": "cell", "AXSlider": "slider", "AXImage": "image", "AXSplitGroup": "split_group",
    "AXSplitter": "splitter", "AXHeading": "heading", "AXDisclosureTriangle": "disclosure",
    "AXIncrementor": "stepper", "AXProgressIndicator": "progress", "AXValueIndicator": "value_indicator",
    "AXBrowser": "browser", "AXLayoutArea": "layout_area", "AXLayoutItem": "layout_item", "AXUnknown": "unknown",
}

# roles whose name is often a text beside them rather than their own title
_LABELLED_BY = frozenset({"text_field", "text_area", "combo_box", "secure_text_field", "checkbox", "radio", "popup",
                          "slider"})


def _label_from_text(node: UINode) -> None:
    """Names from the text a person reads: a sidebar row / cell without a title is named by its first text (System
    Settings' "Wi-Fi" row), and the one untitled switch or field in a group with one text is named by that text
    (a System Settings switch row: [text "Wi-Fi", switch])."""
    if not node.label and node.role in ("row", "cell", "layout_item"):
        stack = list(node.children)
        while stack:
            k = stack.pop(0)
            if k.role == "static_text" and (k.value or k.label).strip():
                node.label = (k.value or k.label).strip()[:200]
                break
            stack[:0] = k.children
    texts = [k for k in node.children if k.role == "static_text" and (k.value or k.label).strip()]
    bare = [k for k in node.children if k.role in _LABELLED_BY and not k.label]
    if len(texts) == 1 and len(bare) == 1:
        bare[0].label = (texts[0].value or texts[0].label).strip()[:200]


MEDIA_VERBS = {"play": "play", "pause": "pause", "next": "next track", "previous": "previous track"}
PROJECT_ROOTS = ("", "Desktop", "Documents", "Projects", "projects", "code", "Code", "src", "dev", "Developer",
                 "repos", "git", "work")
MAX_AX_NODES = 1500


# ---------------------------------------------------------------------------------------------- quoting helpers
def applescript_quote(text: str) -> str:
    """Return an AppleScript expression that evaluates to exactly `text`.

    Inside AppleScript string literals only backslash and double quote need escaping; control characters are
    emitted as the named constants (linefeed, return, tab) joined with &, so the script stays on one line and no
    character can terminate the literal early. Any other Unicode is passed through unchanged.
    """
    text = str(text)
    pieces: list[str] = []
    buf: list[str] = []
    names = {"\n": "linefeed", "\r": "return", "\t": "tab"}

    def flush():
        pieces.append('"' + "".join(buf).replace("\\", "\\\\").replace('"', '\\"') + '"')
        buf.clear()

    for ch in text:
        if ch in names:
            if buf:
                flush()
            pieces.append(names[ch])
        elif ord(ch) < 32 or ord(ch) == 127:
            if buf:
                flush()
            pieces.append(f"(character id {ord(ch)})")
        else:
            buf.append(ch)
    if buf or not pieces:
        flush()
    return " & ".join(pieces)


def claude_command(path: str | None, prompt: str | None) -> str:
    """The shell line a new Terminal window runs to start Claude Code: cd <path> && claude <prompt>."""
    parts = []
    if path:
        parts.append(f"cd {shlex.quote(path)}")
    parts.append("claude" + (f" {shlex.quote(prompt)}" if prompt else ""))
    return " && ".join(parts)


def terminal_script(command: str | None) -> str:
    """AppleScript that opens a new Terminal window, optionally running command in it."""
    return ('tell application "Terminal"\n'
            f"    do script {applescript_quote(command or '')}\n"
            "    activate\n"
            "end tell")


def note_script(title: str, body: str) -> str:
    html_body = "<div><h1>" + html.escape(title) + "</h1></div>" + "".join(
        f"<div>{html.escape(line) or '<br>'}</div>" for line in (body or "").split("\n")) if body else \
        "<div><h1>" + html.escape(title) + "</h1></div>"
    return ('tell application "Notes"\n'
            f"    make new note with properties {{name:{applescript_quote(title)}, body:{applescript_quote(html_body)}}}\n"
            "end tell")


# the first of the notes found that isn't in Recently Deleted ("notes whose name is" lists those too)
_LIVE_NOTE = ('    set n to missing value\n'
              '    repeat with x in found\n'
              '        if name of container of x is not "Recently Deleted" then\n'
              '            set n to contents of x\n'
              '            exit repeat\n'
              '        end if\n'
              '    end repeat\n'
              '    if n is missing value then return "missing"\n')


def add_to_note_script(title: str, text: str) -> str:
    """Append lines to the newest note named title (the HTML body keeps one <div> per line)."""
    extra = "".join(f"<div>{html.escape(line) or '<br>'}</div>" for line in text.split("\n"))
    return ('tell application "Notes"\n'
            f"    set found to (notes whose name is {applescript_quote(title)})\n"
            + _LIVE_NOTE +
            f"    set body of n to (body of n) & {applescript_quote(extra)}\n"
            '    return "ok"\n'
            "end tell")


def rename_note_script(title: str, new_title: str) -> str:
    """Rename the newest note named title. A note's name is its first line, so the title line of its body changes too
    (note_script writes it as an <h1>)."""
    old_h1 = "<h1>" + html.escape(title) + "</h1>"
    new_h1 = "<h1>" + html.escape(new_title) + "</h1>"
    return ('tell application "Notes"\n'
            f"    set found to (notes whose name is {applescript_quote(title)})\n"
            + _LIVE_NOTE +
            "    set b to body of n\n"
            f"    if b contains {applescript_quote(old_h1)} then\n"
            "        set AppleScript's text item delimiters to " + applescript_quote(old_h1) + "\n"
            "        set parts to text items of b\n"
            "        set AppleScript's text item delimiters to " + applescript_quote(new_h1) + "\n"
            "        set body of n to (parts as text)\n"
            "        set AppleScript's text item delimiters to \"\"\n"
            "    else\n"
            f"        set name of n to {applescript_quote(new_title)}\n"
            "    end if\n"
            '    return "ok"\n'
            "end tell")


def replace_in_note_script(title: str, old: str, new: str) -> str:
    """The last place old is in the newest note named title becomes new. With new '' a whole line (<div>old</div>)
    goes with its line."""
    tries = ([f"<div>{html.escape(old)}</div>"] if not new else []) + [html.escape(old)]
    lines = ['tell application "Notes"',
             f"    set found to (notes whose name is {applescript_quote(title)})", _LIVE_NOTE.rstrip("\n"),
             "    set b to body of n"]
    for t in tries:
        lines += [f"    set AppleScript's text item delimiters to {applescript_quote(t)}",
                  "    set parts to text items of b",
                  "    if (count of parts) > 1 then",
                  "        set head to (items 1 thru -2 of parts) as text",
                  "        set AppleScript's text item delimiters to \"\"",
                  f"        set body of n to head & {applescript_quote(html.escape(new))} & (item -1 of parts)",
                  '        return "ok"',
                  "    end if"]
    lines += ["    set AppleScript's text item delimiters to \"\"", '    return "absent"', "end tell"]
    return "\n".join(lines)


def restore_note_script(title: str) -> str:
    """Move the newest note named title out of Recently Deleted, back to the default folder."""
    return ('tell application "Notes"\n'
            f"    set found to (notes whose name is {applescript_quote(title)})\n"
            "    repeat with x in found\n"
            '        if name of container of x is "Recently Deleted" then\n'
            "            move x to default folder of default account\n"
            '            return "ok"\n'
            "        end if\n"
            "    end repeat\n"
            '    return "missing"\n'
            "end tell")


def current_tab_script(browser: str, url: str) -> str | None:
    """Load url in the front window's tab in front (as typing it in the address bar does), or None for a browser
    without that in its AppleScript."""
    q = applescript_quote(url)
    if browser == "Safari":
        tab = "current tab"
    elif browser in ("Google Chrome", "Brave Browser", "Microsoft Edge", "Chromium", "Vivaldi", "Arc"):
        tab = "active tab"
    else:
        return None
    return (f'tell application "{browser}"\n'
            f'    if (count of windows) is 0 then return "none"\n'
            f"    set URL of {tab} of front window to {q}\n"
            '    return "ok"\n'
            "end tell")


# every live note's title (Recently Deleted left out), one per line
NOTE_TITLES_SCRIPT = ('tell application "Notes"\n    set out to {}\n    repeat with n in notes\n'
                      '        if name of container of n is not "Recently Deleted" then set end of out to (name of n)\n'
                      "    end repeat\n    set AppleScript's text item delimiters to linefeed\n"
                      "    return out as text\nend tell")


def mail_list_script(limit: int = 50) -> str:
    """The first inbox messages as id TAB sender TAB subject TAB seconds-since-received lines."""
    return ('tell application "Mail"\n    set out to {}\n    set k to count of messages of inbox\n'
            f"    if k > {int(limit)} then set k to {int(limit)}\n"
            "    repeat with i from 1 to k\n        set m to message i of inbox\n"
            "        set end of out to ((id of m) as text) & tab & (sender of m) & tab & (subject of m) & tab & "
            "(((current date) - (date received of m)) as integer as text)\n"
            "    end repeat\n    set AppleScript's text item delimiters to linefeed\n    return out as text\nend tell")


def show_email_script(msg_id: str) -> str:
    """Select the inbox message with that id in Mail's front viewer (showing the inbox), so Reply acts on it."""
    n = int(str(msg_id))
    return ('tell application "Mail"\n    activate\n'
            f"    set m to first message of inbox whose id is {n}\n"
            "    if (count of message viewers) is 0 then make new message viewer\n"
            "    set v to message viewer 1\n"
            "    set selected mailboxes of v to {inbox}\n"
            "    set selected messages of v to {m}\n"
            '    return "ok"\nend tell')


# Child processes inherit MallocStackLogging* from some terminals and print "can't turn off malloc stack logging"
_CHILD_ENV = {k: v for k, v in os.environ.items() if not k.startswith("MallocStackLogging")}

_HANDLE = re.compile(r"^\+?[\d\s().-]{7,}$|^[^@\s]+@[^@\s]+\.[^@\s]+$")


def contacts_lookup_script(name: str) -> str:
    """Every phone/email of people whose name contains `name`, as 'Full Name<TAB>handle' lines."""
    return ('tell application "Contacts"\n'
            f"    set ps to (every person whose name contains {applescript_quote(name)})\n"
            "    set out to {}\n"
            "    repeat with p in ps\n"
            "        set n to name of p\n"
            "        repeat with ph in phones of p\n"
            "            set end of out to n & tab & (value of ph)\n"
            "        end repeat\n"
            "        repeat with em in emails of p\n"
            "            set end of out to n & tab & (value of em)\n"
            "        end repeat\n"
            "    end repeat\n"
            "    set AppleScript's text item delimiters to linefeed\n"
            "    return out as text\n"
            "end tell")


CONTACT_NAMES_SCRIPT = 'tell application "Contacts" to get name of every person'


def closest_names(name: str, names: list[str], cutoff: float = 0.72) -> list[str]:
    """Contact names that sound like `name`: speech-to-text spells names wrong ('ARSALON' for 'Arsalan', 'Arcelon',
    'Nick Hiller' for 'Nikhila')."""
    import difflib
    key = name.lower().strip()
    sk = sound_key(key)
    scored = []
    for full in names:
        parts = [full.lower()] + full.lower().split()
        best = max(difflib.SequenceMatcher(None, key, p).ratio() for p in parts)
        if len(sk) >= 3 and any(sound_key(p) == sk for p in parts):
            best = max(best, 0.9)
        if best >= cutoff:
            scored.append((best, full))
    scored.sort(key=lambda x: -x[0])
    if len(scored) > 1 and scored[0][0] - scored[1][0] >= 0.12:
        return [scored[0][1]]           # one clearly closest
    return [n for _, n in scored]


def pick_contact(name: str, lookup_output: str) -> tuple[str, str]:
    """(full name, handle) from contacts_lookup_script output; BackendError if none or ambiguous."""
    rows = [line.split("\t", 1) for line in lookup_output.splitlines() if "\t" in line]
    if not rows:
        raise BackendError(f"no contact named {name!r} with a phone number or email")
    names = list(dict.fromkeys(r[0] for r in rows))
    exact = [n for n in names if n.lower() == name.lower() or n.lower().split()[0] == name.lower()]
    if len(names) > 1 and len(exact) != 1:
        raise BackendError(f"several contacts match {name!r}: {', '.join(names[:4])}. Say the full name")
    who = exact[0] if len(names) > 1 else names[0]
    handles = [h.strip() for n, h in rows if n == who]
    phones = [h for h in handles if "@" not in h]
    return who, (phones or handles)[0]


CHATS_SCRIPT = """tell application "Messages"
    set out to {}
    repeat with c in chats
        try
            set n to name of c
            if n is not missing value then set end of out to (id of c) & tab & n
        end try
    end repeat
    set AppleScript's text item delimiters to linefeed
    return out as text
end tell"""


def chat_message_script(chat_id: str, text: str) -> str:
    return ('tell application "Messages"\n'
            f"    send {applescript_quote(text)} to chat id {applescript_quote(chat_id)}\n"
            "end tell")


def message_script(handle: str, text: str) -> str:
    return ('tell application "Messages"\n'
            "    set svc to 1st account whose service type = iMessage\n"
            f"    send {applescript_quote(text)} to participant {applescript_quote(handle)} of svc\n"
            "end tell")


def notification_script(title: str, body: str) -> str:
    return f"display notification {applescript_quote(body or '')} with title {applescript_quote(title)}"


# ---------------------------------------------------------------------------------------------- the backend
class MacBackend:
    name = "mac"

    def __init__(self, run: Callable[..., Any] | None = None, workspace: Any = None, ax: Any = None,
                 quartz: Any = None, home: str | None = None, sleep: Callable[[float], None] = time.sleep,
                 app_dirs: tuple[str, ...] = APP_DIRS, listdir: Callable[[str], list[str]] | None = None,
                 isdir: Callable[[str], bool] | None = None, exists: Callable[[str], bool] | None = None):
        self._run = run or subprocess.run
        self._workspace = workspace
        self._ax = ax
        self._quartz = quartz
        self.home = home or os.path.expanduser("~")
        self._sleep = sleep
        self._app_dirs = app_dirs
        self._listdir = listdir or os.listdir
        self._isdir = isdir or os.path.isdir
        self._exists = exists or os.path.exists
        self._installed: list[str] | None = None
        self._app_paths: dict[str, str] = {}
        self._cache: dict[str, dict[str, Any]] = {}     # app -> {path: AXUIElement}
        self._roots: dict[str, UINode] = {}              # app -> the tree those paths came from

    def _expand(self, p: str) -> str:
        p = str(p)
        if p == "~" or p.startswith("~/"):
            return self.home + p[1:]
        return p.replace("$HOME", self.home)

    # ------------------------------------------------------------------ lazy OS bindings
    @property
    def workspace(self):
        if self._workspace is None:
            try:
                from AppKit import NSWorkspace
            except ImportError as e:   # pragma: no cover
                raise BackendError(f"pyobjc Cocoa is not installed: {e}") from None
            self._workspace = NSWorkspace.sharedWorkspace()
        return self._workspace

    @property
    def ax(self):
        if self._ax is None:
            try:
                import ApplicationServices
            except ImportError as e:   # pragma: no cover
                raise BackendError(f"pyobjc ApplicationServices is not installed: {e}") from None
            self._ax = ApplicationServices
        return self._ax

    @property
    def quartz(self):
        if self._quartz is None:
            try:
                import Quartz
            except ImportError as e:   # pragma: no cover
                raise BackendError(f"pyobjc Quartz is not installed: {e}") from None
            self._quartz = Quartz
        return self._quartz

    # ------------------------------------------------------------------ subprocess
    def _exec(self, argv: list[str], timeout: float = 15, input: str | None = None, check: bool = True) -> str:
        try:
            p = self._run(argv, capture_output=True, text=True, timeout=timeout, input=input, env=_CHILD_ENV)
        except subprocess.TimeoutExpired:
            raise BackendError(f"{argv[0]} timed out after {timeout:g}s") from None
        except FileNotFoundError:
            raise BackendError(f"{argv[0]} not found") from None
        if check and p.returncode != 0:
            msg = (p.stderr or p.stdout or "").strip()
            raise BackendError(f"{argv[0]} failed ({p.returncode}): {msg[:500]}")
        return p.stdout or ""

    def run_applescript(self, script: str, timeout: float = 20) -> str:
        out = self._exec(["osascript", "-"], timeout=timeout, input=script)
        return out.rstrip("\n")

    # ------------------------------------------------------------------ apps
    def _regular_apps(self) -> list:
        return [a for a in self.workspace.runningApplications() if a.activationPolicy() == 0 and a.localizedName()]

    def running_apps(self) -> list[str]:
        raw = re.findall(r'ASN:[^"]*"([^"]+)"', self._lsappinfo("visibleProcessList") or "")
        if raw:
            known = {n.replace(" ", "_"): n for n in self._installed_names_safe()}
            return list(dict.fromkeys(known.get(r, r.replace("_", " ")) for r in raw))
        seen: list[str] = []
        for a in self._regular_apps():
            n = str(a.localizedName())
            if n not in seen:
                seen.append(n)
        return seen

    def _installed_names_safe(self) -> list[str]:
        try:
            return self.installed_apps()
        except BackendError:
            return []

    # NSWorkspace's frontmostApplication / runningApplications only refresh when the calling thread runs an AppKit
    # run loop. VoxOS's voice loop doesn't, so they went stale. Live: every open_app "failed its check" ("Terminal is
    # in front, not System Settings"), each failure went to the slow local LLM, and focus_app said "not running".
    # lsappinfo asks LaunchServices directly: fresh, about 60 ms. NSWorkspace stays as the fallback.
    def _lsappinfo(self, *args: str) -> str | None:
        try:
            return self._exec(["lsappinfo", *args], timeout=5)
        except BackendError:
            return None

    def frontmost_app(self) -> str | None:
        asn = (self._lsappinfo("front") or "").strip()
        out = self._lsappinfo("info", "-only", "name", asn) if asn else None
        m = re.search(r'"LSDisplayName"="([^"]*)"', out or "")
        if m and m.group(1):
            return m.group(1)
        a = self.workspace.frontmostApplication()
        return str(a.localizedName()) if a is not None and a.localizedName() else None

    def installed_apps(self) -> list[str]:
        if self._installed is None:
            names: dict[str, str] = {}
            for d in self._app_dirs:
                d = self._expand(d)
                try:
                    entries = self._listdir(d)
                except OSError:
                    continue
                for e in entries:
                    if e.endswith(".app"):
                        names.setdefault(e[:-4], os.path.join(d, e))
            finder = "/System/Library/CoreServices/Finder.app"
            if "Finder" not in names and self._exists(finder):
                names["Finder"] = finder
            self._app_paths = names
            self._installed = sorted(names)
        return list(self._installed)

    def _resolve(self, name: str) -> str:
        installed = self.installed_apps()
        app = resolve_app(name, installed) or resolve_app(name, self.running_apps())
        if app is None:
            raise BackendError(f"no app named {name!r} is installed")
        return app

    def _running(self, app: str):
        """The NSRunningApplication for app, looked up by pid from lsappinfo (fresh), else NSWorkspace."""
        m = re.search(r'"pid"=(\d+)', self._lsappinfo("info", "-only", "pid", app) or "")
        if m:
            from AppKit import NSRunningApplication
            ra = NSRunningApplication.runningApplicationWithProcessIdentifier_(int(m.group(1)))
            if ra is not None:
                return ra
        for a in self._regular_apps():
            if str(a.localizedName()) == app:
                return a
        return None

    def open_app(self, name: str) -> None:
        app = self._resolve(name)
        path = self._app_paths.get(app)
        self._exec(["open", "-a", path or app], timeout=15)
        # macOS may not bring an app forward for a process that isn't frontmost itself (live: Notes opened behind
        # the editor and the step "failed its check"). If it isn't in front shortly after, activate it directly.
        for _ in range(8):
            if self.frontmost_app() == app:
                return
            time.sleep(0.15)
        ra = self._running(app)
        if ra is not None:
            ra.activateWithOptions_(1 << 1)    # NSApplicationActivateIgnoringOtherApps

    def quit_app(self, name: str) -> bool | None:
        app = self._resolve(name)
        ra = self._running(app)
        if ra is None:
            return False        # it wasn't running: nothing quit (the registry says so)
        if not ra.terminate():
            raise BackendError(f"{app} refused to quit")
        self._cache.pop(app, None)

    def focus_app(self, name: str) -> None:
        app = self._resolve(name)
        ra = self._running(app)
        if ra is None:
            raise BackendError(f"{app} is not running; open it first")
        ra.activateWithOptions_(1 << 1)    # NSApplicationActivateIgnoringOtherApps

    # ------------------------------------------------------------------ accessibility
    def accessibility_trusted(self) -> bool:
        return bool(self.ax.AXIsProcessTrusted())

    def _require_ax(self) -> None:
        if not self.accessibility_trusted():
            raise BackendError(ACCESSIBILITY_HELP)

    def _attr(self, el, name: str):
        err, val = self.ax.AXUIElementCopyAttributeValue(el, name, None)
        return val if err == 0 else None

    def ui_tree(self, app: str, max_depth: int = 8) -> UINode:
        self._require_ax()
        name = self._resolve(app)
        ra = self._running(name)
        if ra is None:
            raise BackendError(f"{name} is not running; open it first")
        root_el = self.ax.AXUIElementCreateApplication(ra.processIdentifier())
        mapping: dict[str, Any] = {}
        count = [0]

        def build(el, path: str, depth: int) -> UINode:
            count[0] += 1
            mapping[path] = el
            ax_role = str(self._attr(el, "AXRole") or "AXUnknown")
            subrole = str(self._attr(el, "AXSubrole") or "")
            role = "secure_text_field" if subrole == "AXSecureTextField" else AX_ROLES.get(
                ax_role, ax_role.removeprefix("AX").lower())
            label = ""
            for attr in ("AXTitle", "AXDescription", "AXPlaceholderValue", "AXHelp"):
                v = self._attr(el, attr)
                if v:
                    label = str(v)
                    break
            if not label and role in _LABELLED_BY:
                # a field or switch named by a text beside it (System Settings, web forms): AXTitleUIElement
                t = self._attr(el, "AXTitleUIElement")
                if t is not None:
                    label = str(self._attr(t, "AXValue") or self._attr(t, "AXTitle") or "")
            value = self._attr(el, "AXValue")
            value = "" if value is None or role == "secure_text_field" else str(value)
            enabled = self._attr(el, "AXEnabled")
            node = UINode(role, label[:200], value[:500], path, True if enabled is None else bool(enabled))
            # Don't walk into menus: browsers list every bookmark and history entry there (hundreds of items), which used
            # up the node budget before the web page. Menu bar titles (File, Edit, ...) stay.
            if depth < max_depth and ax_role != "AXMenu":
                kids = self._attr(el, "AXChildren") or []
                for i, k in enumerate(kids):
                    if count[0] >= MAX_AX_NODES:
                        break
                    node.children.append(build(k, f"{path}/{i}" if path else str(i), depth + 1))
            _label_from_text(node)
            return node

        tree = build(root_el, "", 0)
        tree.label = tree.label or name
        self._cache[name] = mapping
        self._roots[name] = tree
        return tree

    def _element(self, app: str, path: str):
        self._require_ax()
        name = self._resolve(app)
        if name not in self._cache:
            self.ui_tree(name)
        el = self._cache[name].get(str(path))
        if el is None:
            raise BackendError(f"no element at path {path!r} in {name}; call read_ui again")
        return el

    def _actions(self, el) -> list[str]:
        try:
            err, names = self.ax.AXUIElementCopyActionNames(el, None)
            return [str(n) for n in names] if err == 0 and names else []
        except Exception:
            return []

    def _center(self, el) -> tuple[float, float] | None:
        """Screen centre of an element in points, from AXPosition + AXSize."""
        try:
            from ApplicationServices import AXValueGetValue, kAXValueCGPointType, kAXValueCGSizeType
            pos, size = self._attr(el, "AXPosition"), self._attr(el, "AXSize")
            ok1, p = AXValueGetValue(pos, kAXValueCGPointType, None)
            ok2, sz = AXValueGetValue(size, kAXValueCGSizeType, None)
            if ok1 and ok2 and sz.width > 0 and sz.height > 0:
                return p.x + sz.width / 2, p.y + sz.height / 2
        except Exception:
            pass
        return None

    def _dialog_in_the_way(self, app: str, path: str) -> None:
        """A sheet open over the window (Save?, "Welcome to Mail"): pressing or typing behind it does nothing or
        the wrong thing. Raise the error the agent answers cautiously ("<app> has a dialog open: ... with buttons
        ...; answer it first"), unless the element is in that sheet."""
        name = self._resolve(app)
        root = self._roots.get(name)
        if root is None:
            return
        for sheet in (n for n in root.walk() if n.role in ("sheet", "dialog") and n.path):
            if str(path) == sheet.path or str(path).startswith(sheet.path + "/"):
                return
            buttons = [n.label for n in sheet.walk() if n.role == "button" and n.label]
            if not buttons:
                continue
            title = sheet.label or next((n.value or n.label for n in sheet.walk()
                                         if n.role == "static_text" and (n.value or n.label)), "")
            raise BackendError(f"{name} has a dialog open: {title!r} with buttons "
                               f"{', '.join(repr(b) for b in dict.fromkeys(buttons))}; answer it first")

    def press(self, app: str, path: str) -> None:
        el = self._element(app, path)
        self._dialog_in_the_way(app, path)
        actions = self._actions(el)
        if actions and "AXPress" not in actions:
            # Chrome's web links offer only AXShowMenu / AXScrollToVisible, and "pressing" them anyway reports success
            # while doing nothing (live: "Markets" was "pressed" and the page never changed). Scroll it into view and
            # click its exact centre instead.
            if "AXScrollToVisible" in actions:
                self.ax.AXUIElementPerformAction(el, "AXScrollToVisible")
                time.sleep(0.2)
            c = self._center(el)
            if c is None:
                raise BackendError(f"could not press element {path!r}: it can't be pressed and has no position")
            self.click_at(*c)
            self._cache.pop(self._resolve(app), None)
            return
        err = self.ax.AXUIElementPerformAction(el, "AXPress")
        if err != 0:
            # text fields and rows often don't support AXPress: focus / select them instead. A row (System
            # Settings' sidebar) is selected first: focusing it "works" and leaves the pane as it was.
            order = ("AXSelected", "AXFocused") if str(self._attr(el, "AXRole") or "") in (
                "AXRow", "AXCell", "AXOutlineRow") else ("AXFocused", "AXSelected")
            if all(self.ax.AXUIElementSetAttributeValue(el, a, True) != 0 for a in order):
                raise BackendError(f"could not press element {path!r} (AX error {err})")
        self._cache.pop(self._resolve(app), None)

    def set_value(self, app: str, path: str, value: str) -> None:
        el = self._element(app, path)
        self._dialog_in_the_way(app, path)
        self.ax.AXUIElementSetAttributeValue(el, "AXFocused", True)
        err = self.ax.AXUIElementSetAttributeValue(el, "AXValue", str(value))
        if err != 0:
            raise BackendError(f"could not set value of element {path!r} (AX error {err})")

    def focused_element(self) -> UINode | None:
        if not self.accessibility_trusted():
            return None
        sys_el = self.ax.AXUIElementCreateSystemWide()
        el = self._attr(sys_el, "AXFocusedUIElement")
        if el is None:
            return None
        ax_role = str(self._attr(el, "AXRole") or "")
        subrole = str(self._attr(el, "AXSubrole") or "")
        role = "secure_text_field" if "AXSecureTextField" in (ax_role, subrole) else AX_ROLES.get(ax_role, ax_role)
        label = str(self._attr(el, "AXTitle") or self._attr(el, "AXDescription") or "")
        return UINode(role, label)

    # ------------------------------------------------------------------ keyboard
    def _post(self, code: int, down: bool, flags: int, text: str | None = None) -> None:
        q = self.quartz
        ev = q.CGEventCreateKeyboardEvent(None, code, down)
        if text is not None:
            q.CGEventKeyboardSetUnicodeString(ev, len(text.encode("utf-16-le")) // 2, text)
        q.CGEventSetFlags(ev, flags)
        q.CGEventPost(q.kCGHIDEventTap, ev)

    def key_combo(self, combo: str) -> None:
        self._require_ax()
        try:
            mods, key = parse_combo(combo)
        except KeyComboError as e:
            raise BackendError(str(e)) from None
        flags = flags_for(mods)
        for m in mods:
            self._post(keycode(m), True, flags)
        self._post(keycode(key), True, flags)
        self._post(keycode(key), False, flags)
        for m in reversed(mods):
            self._post(keycode(m), False, 0)

    def hold_keys(self, combo: str, seconds: float) -> None:
        self._require_ax()
        try:
            mods, key = parse_combo(combo)
        except KeyComboError as e:
            raise BackendError(str(e)) from None
        seconds = max(0.0, min(10.0, float(seconds)))
        flags = flags_for(mods)
        for m in mods:
            self._post(keycode(m), True, flags)
        self._post(keycode(key), True, flags)
        try:
            self._sleep(seconds)
        finally:   # never leave a key stuck down
            self._post(keycode(key), False, flags)
            for m in reversed(mods):
                self._post(keycode(m), False, 0)

    # ------------------------------------------------------------------ pixels (vision)
    def screen_size(self) -> tuple[int, int]:
        q = self.quartz
        b = q.CGDisplayBounds(q.CGMainDisplayID())
        return int(b.size.width), int(b.size.height)

    def _mouse(self, kind: int, x: float, y: float, clicks: int = 0) -> None:
        q = self.quartz
        ev = q.CGEventCreateMouseEvent(None, kind, (float(x), float(y)), q.kCGMouseButtonLeft)
        if clicks:
            q.CGEventSetIntegerValueField(ev, q.kCGMouseEventClickState, clicks)
        q.CGEventPost(q.kCGHIDEventTap, ev)

    def _on_a_display(self, x: float, y: float) -> bool:
        """Whether a point (global coordinates, points) lies on any connected display. Live: Chrome was on a second
        monitor and a link at x=1578 was refused as 'off the main display'."""
        try:
            q = self.quartz
            err, ids, n = q.CGGetActiveDisplayList(16, None, None)
            for d in (ids or [])[:n]:
                r = q.CGDisplayBounds(d)
                if r.origin.x <= x <= r.origin.x + r.size.width and r.origin.y <= y <= r.origin.y + r.size.height:
                    return True
            return False
        except Exception:
            w, h = self.screen_size()
            return 0 <= x <= w and 0 <= y <= h

    def click_at(self, x: float, y: float, double: bool = False) -> None:
        """Left-click at screen points (top-left origin, main display): move there, then down/up (twice for a
        double-click, the second pair with click state 2 so apps see a real double-click)."""
        self._require_ax()
        x, y = float(x), float(y)
        if not self._on_a_display(x, y):
            w, h = self.screen_size()
            raise BackendError(f"({x:g}, {y:g}) is not on any display (main display {w}x{h} points)")
        q = self.quartz
        self._mouse(q.kCGEventMouseMoved, x, y)
        self._sleep(0.03)
        for n in ((1, 2) if double else (1,)):
            self._mouse(q.kCGEventLeftMouseDown, x, y, n)
            self._mouse(q.kCGEventLeftMouseUp, x, y, n)
            if double and n == 1:
                self._sleep(0.05)

    def window_bounds(self, app: str) -> tuple[float, float, float, float] | None:
        """The app's front on-screen window (layer 0, front-to-back order) in screen points, or None."""
        name = self._resolve(app)
        q = self.quartz
        opts = q.kCGWindowListOptionOnScreenOnly | q.kCGWindowListExcludeDesktopElements
        for wi in q.CGWindowListCopyWindowInfo(opts, q.kCGNullWindowID) or []:
            if str(wi.get("kCGWindowOwnerName", "")) != name or int(wi.get("kCGWindowLayer", 0)) != 0:
                continue
            b = wi.get("kCGWindowBounds") or {}
            w, h = float(b.get("Width", 0)), float(b.get("Height", 0))
            if w >= 50 and h >= 50:
                return float(b.get("X", 0)), float(b.get("Y", 0)), w, h
        return None

    def image_size(self, path: str) -> tuple[int, int]:
        q = self.quartz
        from Foundation import NSURL
        src = q.CGImageSourceCreateWithURL(NSURL.fileURLWithPath_(path), None)
        props = q.CGImageSourceCopyPropertiesAtIndex(src, 0, None) if src is not None else None
        if not props:
            raise BackendError(f"cannot read screenshot {path}")
        return int(props["PixelWidth"]), int(props["PixelHeight"])

    def capture(self, rect: tuple[float, float, float, float] | None = None) -> Capture:
        """Screenshot a region (screen points; default the main display) to a temp PNG for OCR / the vision model.
        Needs Screen Recording permission, or other apps' windows come out blank."""
        if rect is None:
            w, h = self.screen_size()
            rect = (0, 0, w, h)
        x, y, w, h = (int(round(v)) for v in rect)
        fd, path = tempfile.mkstemp(prefix="voxos-look-", suffix=".png")
        os.close(fd)
        self._exec(["screencapture", "-x", "-t", "png", f"-R{x},{y},{w},{h}", path], timeout=20)
        pw, ph = self.image_size(path)
        return Capture(path, Rect(float(x), float(y), float(w), float(h)), pw, ph)

    def type_text(self, text: str) -> None:
        self._require_ax()
        lines = str(text).split("\n")
        for i, line in enumerate(lines):
            for chunk in _utf16_chunks(line, 20):
                self._post(0, True, 0, chunk)
                self._post(0, False, 0, chunk)
                self._sleep(0.005)
            if i < len(lines) - 1:
                self._post(keycode("return"), True, 0)
                self._post(keycode("return"), False, 0)

    # ------------------------------------------------------------------ system
    _TAB_SCRIPTS = {   # browser -> (url of the active tab, close it): asks the browser itself, no key press
        "Safari": ('tell application "Safari" to get URL of current tab of front window',
                   'tell application "Safari" to close current tab of front window'),
    }
    _CHROMIUM = ("Google Chrome", "Arc", "Brave Browser", "Microsoft Edge", "Chromium", "Vivaldi")

    @staticmethod
    def _tab_listing(browser: str) -> str:
        """AppleScript listing every tab of a browser, one per line: window index, tab index, URL, title, separated
        by tab characters. Inside a browser's tell block "tab" means a browser tab, so the separator is
        character id 9; Safari calls a tab's title "name", Chromium browsers "title"."""
        title = "name" if browser == "Safari" else "title"
        return (f'set sep to character id 9\ntell application "{browser}"\n set out to {{}}\n set wi to 0\n'
                f' repeat with w in windows\n  set wi to wi + 1\n  set ti to 0\n  repeat with t in tabs of w\n'
                f'   set ti to ti + 1\n'
                f'   set end of out to (wi as text) & sep & (ti as text) & sep & (URL of t) & sep & ({title} of t)\n'
                f'  end repeat\n end repeat\n'
                f" set AppleScript's text item delimiters to linefeed\n return out as text\nend tell")

    def front_tab_url(self, browser: str | None = None) -> str | None:
        """The address of the front window's current tab in the browser in front (only verifiable live)."""
        browser = browser or self.frontmost_app()
        if browser not in (*self._TAB_SCRIPTS, *self._CHROMIUM):
            return None
        tab = "current tab" if browser == "Safari" else "active tab"
        try:
            url = self.run_applescript(f'tell application "{browser}" to get URL of {tab} of front window').strip()
        except BackendError:
            return None
        return url or None

    def front_tab_title(self, browser: str | None = None) -> str | None:
        """The title of the front window's current tab in the browser in front (D103: who a web chat is with; only
        verifiable live)."""
        browser = browser or self.frontmost_app()
        if browser not in (*self._TAB_SCRIPTS, *self._CHROMIUM):
            return None
        tab, title = ("current tab", "name") if browser == "Safari" else ("active tab", "title")
        try:
            out = self.run_applescript(f'tell application "{browser}" to get {title} of {tab} of front window').strip()
        except BackendError:
            return None
        return out or None

    def read_text(self, path: str, cwd: str | None = None, limit: int = 262144) -> str | None:
        """A plain-text file's content, read (never run) so a saved script can be judged before osascript runs it
        (D103). None for a compiled .scpt ('FasdUAS'), a bundle, a binary, a file too big or not there, and anything
        in VoxOS's own folder."""
        p = os.path.expanduser(str(path or ""))
        if not p.startswith("/"):
            p = os.path.join(os.path.expanduser(str(cwd)) if cwd else os.path.expanduser("~"), p)
        p = os.path.realpath(p)
        if p.startswith(os.path.realpath(os.path.expanduser("~/.voxos"))):
            return None
        try:
            if not os.path.isfile(p) or os.path.getsize(p) > limit:
                return None
            with open(p, "rb") as f:
                data = f.read(limit)
        except OSError:
            return None
        if data.startswith(b"FasdUAS") or b"\x00" in data:
            return None
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            return None

    def list_tabs(self) -> list[dict]:
        """Every tab of every open browser that VoxOS can drive: {browser, window, index, url, title} (window and
        index 1-based, as the browser numbers them). Asks each browser; one that won't answer is left out."""
        out: list[dict] = []
        for browser in [a for a in self.running_apps() if a in (*self._TAB_SCRIPTS, *self._CHROMIUM)]:
            try:
                listing = self.run_applescript(self._tab_listing(browser))
            except BackendError:
                continue
            for row in listing.splitlines():
                parts = row.split("\t", 3)
                if len(parts) < 4 or not parts[0].strip().isdigit() or not parts[1].strip().isdigit():
                    continue
                wi, ti, url, title = parts
                out.append({"browser": browser, "window": int(wi), "index": int(ti), "url": url.strip(),
                            "title": title.strip()})
        return out

    def switch_tab(self, query: str) -> str:
        """Front the tab (in any open browser) whose URL is the query, else whose URL or title contains every word
        of the query. A position ("first", "last", "other", "next") picks among the front window's tabs of the
        browser in front (else the first one running)."""
        pos = tab_position(query)
        if pos is not None:
            return self._switch_tab_at(pos)
        if not tab_words(query) and "://" not in str(query or ""):
            raise BackendError("which tab?")
        tabs = self.list_tabs()
        k = find_tab(query, [(t["url"], t["title"]) for t in tabs])
        if k is None:
            raise BackendError(f"no open tab matches {query!r}")
        t = tabs[k]
        browser, wi, ti = t["browser"], t["window"], t["index"]
        pick = (f"set current tab of window {wi} to tab {ti} of window {wi}" if browser == "Safari"
                else f"set active tab index of window {wi} to {ti}")
        self.run_applescript(f'tell application "{browser}"\n {pick}\n set index of window {wi} to 1\n'
                             f" activate\nend tell")
        for _ in range(15):                  # wait until it is really in front before anything clicks
            if self.frontmost_app() == browser:
                break
            time.sleep(0.15)
        return f"{t['url']} in {browser}"

    def _switch_tab_at(self, pos: str) -> str:
        browsers = (*self._TAB_SCRIPTS, *self._CHROMIUM)
        running = [a for a in self.running_apps() if a in browsers]
        front = self.frontmost_app()
        browser = front if front in running else (running[0] if running else None)
        if browser is None:
            raise BackendError("no browser is open")
        safari = browser == "Safari"
        active = "index of current tab of front window" if safari else "active tab index of front window"
        out = self.run_applescript(f'tell application "{browser}" to return ((count of tabs of front window) as text) '
                                   f'& "," & (({active}) as text)').strip()
        try:
            count, current = (int(x) for x in out.split(",")[:2])
        except ValueError:
            raise BackendError(f"couldn't read the tabs of {browser}") from None
        ti = tab_index(pos, count, current - 1) + 1
        pick = (f"set current tab of front window to tab {ti} of front window" if safari
                else f"set active tab index of front window to {ti}")
        url = self.run_applescript(f'tell application "{browser}"\n {pick}\n activate\n'
                                   f' return URL of tab {ti} of front window\nend tell').strip()
        for _ in range(15):                      # wait until it is really in front before anything clicks
            if self.frontmost_app() == browser:
                break
            time.sleep(0.15)
        return f"{url or f'tab {ti}'} in {browser}"

    @classmethod
    def browser_nav_script(cls, browser: str, action: str) -> str | None:
        """The browser's own Back / Forward / Reload, no key press (Cmd+[ in a focused web text field can indent
        instead of going back). Chromium browsers script all three; Safari only reload (its URL set again)."""
        if browser in cls._CHROMIUM:
            verb = {"back": "go back", "forward": "go forward", "reload": "reload"}.get(action)
            return f'tell application "{browser}" to {verb} active tab of front window' if verb else None
        if browser == "Safari" and action == "reload":
            return ('tell application "Safari" to set URL of current tab of front window to '
                    '(URL of current tab of front window)')
        return None

    def browser_nav(self, browser: str, action: str) -> bool:
        """Back / Forward / Reload done by the browser itself; False when it has no script for it (keys then)."""
        script = self.browser_nav_script(self._resolve(browser), action)
        if script is None:
            return False
        self.run_applescript(script)
        return True

    def close_tab(self, app: str | None = None) -> str:
        """Close only the active tab of the browser (named, else the one used most recently). Live bug: Cmd+W went
        to whatever app was in front (the editor), not the browser that had the tab."""
        browsers = (*self._TAB_SCRIPTS, *self._CHROMIUM)
        front = None if app else self.frontmost_app()
        # the browser in front ("close this tab" in Chrome with Safari open too), else the first one running
        target = self._resolve(app) if app else front if front in browsers else next(
            (a for a in self.running_apps() if a in browsers), None)
        if target is None:
            raise BackendError("no browser is open")
        if target in self._TAB_SCRIPTS:
            get, close = self._TAB_SCRIPTS[target]
        elif target in self._CHROMIUM:
            get = f'tell application "{target}" to get URL of active tab of front window'
            close = f'tell application "{target}" to close active tab of front window'
        else:
            raise BackendError(f"{target} is not a browser VoxOS can close tabs in")
        try:
            url = self.run_applescript(get).strip()
        except BackendError:
            url = ""
        self.run_applescript(close)
        return f"{url or 'the tab'} in {target}"

    def open_url(self, url: str, browser: str | None = None, tab: str | None = None) -> None:
        if not isinstance(url, str) or not url.strip():
            raise BackendError("empty URL")
        url = url.strip()
        if "://" not in url and not url.startswith(("mailto:", "tel:")):
            url = "https://" + url
        if tab == "current":
            # "go to X" with a browser open: in its tab in front, so Back returns (decision D2); no window: as usual
            front = self.frontmost_app()
            target = self._resolve(browser) if browser else front
            script = current_tab_script(target or "", url) if target and self._running(target) is not None else None
            if script is not None:
                try:
                    if self.run_applescript(script, timeout=10).strip() == "ok":
                        self.focus_app(target)
                        return
                except BackendError:
                    pass
        if browser:
            self._exec(["open", "-a", self._resolve(browser), url], timeout=15)
        else:
            self._exec(["open", url], timeout=15)

    def run_shell(self, command: str, cwd: str | None = None, timeout_s: float = 30) -> ShellResult:
        wd = self._expand(cwd) if cwd else self.home
        if not self._isdir(wd):
            raise BackendError(f"no such directory: {cwd}")
        try:
            p = self._run(["/bin/zsh", "-c", command], capture_output=True, text=True, timeout=timeout_s, cwd=wd)
        except subprocess.TimeoutExpired:
            raise BackendError(f"command timed out after {timeout_s:g}s: {command}") from None
        return ShellResult(command, p.returncode, p.stdout or "", p.stderr or "")

    def set_volume(self, level: int) -> None:
        level = max(0, min(100, int(level)))
        self.run_applescript(f"set volume output volume {level}" + (" without output muted" if level else ""))

    def set_muted(self, muted: bool) -> None:
        self.run_applescript("set volume " + ("with" if muted else "without") + " output muted")

    def get_volume(self) -> int:
        out = self.run_applescript("output volume of (get volume settings)").strip()
        try:
            return int(out)
        except ValueError:
            raise BackendError(f"could not read the output volume (got {out!r}; is the output device digital?)") \
                from None

    def _player(self) -> str:
        running = self.running_apps()
        if "Spotify" in running and ("Music" not in running or self.frontmost_app() == "Spotify"):
            return "Spotify"
        return "Music"

    def media(self, action: str) -> None:
        verb = MEDIA_VERBS.get((action or "").strip().lower())
        if verb is None:
            raise BackendError(f"unknown media action {action!r} (play, pause, next, previous)")
        self.run_applescript(f"tell application {applescript_quote(self._player())} to {verb}")

    def screenshot(self, path: str | None = None) -> str:
        stamp = time.strftime("%Y-%m-%d at %H.%M.%S")
        if path and re.search(r"\.(?:png|jpe?g|tiff?|heic|gif|pdf)$", str(path), re.I):
            p = self._expand(path)
        else:
            # no path, or a folder ("save it to my documents"): a dated file there
            folder = self._expand(path).rstrip("/") if path else os.path.join(self.home, "Desktop")
            p = os.path.join(folder, f"VoxOS Screenshot {stamp}.png")
        if not self._isdir(os.path.dirname(p) or "."):
            raise BackendError(f"folder does not exist: {os.path.dirname(p)}")
        self._exec(["screencapture", "-x", p], timeout=20)
        return p

    def notify(self, title: str, body: str = "") -> None:
        self.run_applescript(notification_script(title, body))

    def speak(self, text: str) -> None:
        self._exec(["say", "-f", "-"], timeout=120, input=str(text))

    # ------------------------------------------------------------------ extensions used by the registry
    def path_exists(self, path: str, cwd: str | None = None) -> bool:
        p = self._expand(path)
        if not os.path.isabs(p):
            p = os.path.join(self._expand(cwd) if cwd else self.home, p)
        return self._exists(p)

    def is_executable(self, path: str) -> bool:
        """A file (not a folder) the user may run: "open" on it runs it in Terminal instead of showing it."""
        p = self._expand(path)
        return os.path.isfile(p) and os.access(p, os.X_OK)

    def resolve_dir(self, path: str | None) -> str:
        if not path:
            return self.home
        p = self._expand(path)
        if os.path.isabs(p):
            if self._isdir(p):
                return p
        else:
            for root in PROJECT_ROOTS:
                c = os.path.normpath(os.path.join(self.home, root, p))
                if self._isdir(c):
                    return c
        raise BackendError(f"no folder named {path!r} (looked in ~, ~/Desktop, ~/Documents, ~/Projects, ~/code, ...)")

    def new_terminal(self, command: str | None = None, cwd: str | None = None) -> None:
        line = command or ""
        if cwd:
            d = self.resolve_dir(cwd)
            line = f"cd {shlex.quote(d)}" + (f" && {line}" if line else "")
        self.run_applescript(terminal_script(line or None))

    def start_claude(self, path: str | None = None, prompt: str | None = None) -> None:
        folder = self.resolve_dir(path) if path else None
        self.new_terminal(claude_command(folder, prompt))

    def create_note(self, title: str, body: str = "") -> None:
        self.run_applescript(note_script(str(title), str(body or "")))

    def rename_note(self, title: str, new_title: str) -> None:
        out = self.run_applescript(rename_note_script(str(title), str(new_title)))
        if out.strip() == "missing":
            raise BackendError(f"no note called {title!r}")

    def add_to_note(self, title: str, text: str) -> None:
        out = self.run_applescript(add_to_note_script(str(title), str(text)))
        if out.strip() == "missing":
            raise BackendError(f"no note called {title!r} (create_note makes a new one)")

    def replace_in_note(self, title: str, old: str, new: str) -> None:
        out = self.run_applescript(replace_in_note_script(str(title), str(old), str(new))).strip()
        if out == "missing":
            raise BackendError(f"no note called {title!r}")
        if out == "absent":
            raise BackendError(f"the note {title!r} doesn't have {old!r} in it")

    def restore_note(self, title: str) -> None:
        if self.run_applescript(restore_note_script(str(title))).strip() != "ok":
            raise BackendError(f"no deleted note called {title!r} in Recently Deleted")

    def note_titles(self) -> list[str]:
        """Every note's title (not Recently Deleted): to tell which note was meant."""
        return [t for t in self.run_applescript(NOTE_TITLES_SCRIPT, timeout=20).splitlines() if t.strip()]

    def conversation_names(self) -> list[str]:
        """The names of Messages' conversations (only verifiable live): to pick the one a person asked about."""
        out = self.run_applescript('tell application "Messages" to get name of every chat', timeout=10)
        return [t.strip() for t in out.split(",") if t.strip() and t.strip() != "missing value"]

    def mail_messages(self, limit: int = 50) -> list[dict]:
        """Inbox messages, newest first: {id, from, subject, age (seconds since received)}."""
        out = []
        for line in self.run_applescript(mail_list_script(limit), timeout=20).splitlines():
            parts = line.split("\t", 3)
            if len(parts) >= 3 and parts[0].strip().isdigit():
                age = parts[3].strip() if len(parts) > 3 else ""
                out.append({"id": parts[0].strip(), "from": parts[1].strip(), "subject": parts[2].strip(),
                            "age": int(age) if age.lstrip("-").isdigit() else None})
        # newest first, whatever order Mail keeps them in
        return sorted(out, key=lambda m: m["age"] if m["age"] is not None else 1 << 60)

    def show_email(self, msg_id: str) -> str:
        if not str(msg_id).strip().isdigit():
            raise BackendError(f"no email with id {msg_id!r}")
        self.run_applescript(show_email_script(str(msg_id).strip()))
        return str(msg_id)

    def setting_state(self, key: str):
        """A setting read without touching the UI (only verifiable live): wifi from networksetup, appearance from the
        global AppleInterfaceStyle default, bluetooth from its preferences file; None when it can't be read."""
        try:
            if key == "wifi":
                out = self._exec(["networksetup", "-getairportpower", "en0"], timeout=5)
                return None if ":" not in out else out.rsplit(":", 1)[1].strip().lower() == "on"
            if key == "appearance":
                try:
                    out = self._exec(["defaults", "read", "-g", "AppleInterfaceStyle"], timeout=5).strip()
                except BackendError:
                    return "Light"           # the key is absent in light mode
                return "Dark" if out.lower() == "dark" else "Light"
            if key == "bluetooth":
                out = self._exec(["defaults", "read", "/Library/Preferences/com.apple.Bluetooth",
                                  "ControllerPowerState"], timeout=5).strip()
                return out == "1" if out in ("0", "1") else None
        except BackendError:
            return None
        return None

    def contact_handles(self, name: str) -> list[str]:
        """The phone numbers / emails of the one contact name fits (only verifiable live); [] if none or several."""
        try:
            out = self._contacts_script(contacts_lookup_script(str(name)))
        except BackendError:
            return []
        rows = [line.split("\t", 1) for line in out.splitlines() if "\t" in line]
        names = list(dict.fromkeys(r[0] for r in rows))
        exact = [x for x in names if x.lower() == str(name).lower() or x.lower().split()[0] == str(name).lower()]
        who = names[0] if len(names) == 1 else (exact[0] if len(exact) == 1 else None)
        return [h.strip() for x, h in rows if x == who] if who else []

    def _contacts_script(self, script: str) -> str:
        """Run a Contacts script. Contacts refuses scripting until it is running (-600), so start it hidden first."""
        def go():
            return self.run_applescript(script)
        if "Contacts" not in self.running_apps():
            self._exec(["open", "-g", "-a", "Contacts"], timeout=10)    # -j (hidden) leaves it unscriptable
            for _ in range(24):
                if "Contacts" in self.running_apps():
                    break
                time.sleep(0.25)
        for attempt in range(3):
            try:
                return go()
            except BackendError as e:
                if "-600" not in str(e) or attempt == 2:
                    raise
                time.sleep(1.0)
        return ""

    def contact_names(self) -> list[str]:
        """Names of all people in Contacts (cached; needs the Contacts permission)."""
        if getattr(self, "_contact_names", None) is None:
            try:
                out = self._contacts_script(CONTACT_NAMES_SCRIPT)
                self._contact_names = [n.strip() for n in out.split(", ") if n.strip() and n.strip() != "missing value"]
            except BackendError:
                self._contact_names = []
        return self._contact_names

    def message_chats(self) -> dict[str, str]:
        """Named conversations in Messages (group chats like "Pariti"): name -> chat id. Cached for 5 minutes."""
        now = time.time()
        if getattr(self, "_chats", None) is None or now - getattr(self, "_chats_at", 0) > 300:
            try:
                out = self.run_applescript(CHATS_SCRIPT, timeout=20)
                self._chats = {n.strip(): cid.strip() for cid, n in
                               (line.split("\t", 1) for line in out.splitlines() if "\t" in line)}
            except BackendError:
                self._chats = {}
            self._chats_at = now
        return self._chats

    def send_message(self, to: str, text: str) -> str:
        """Send through Messages. A named conversation (group chat) wins, as it would for a person texting; then
        a phone number or email; then a contact looked up by name."""
        to = str(to).strip()
        chats = self.message_chats()
        exact = [n for n in chats if n.lower() == to.lower()]
        near = exact or [n for n in closest_names(to, list(chats), cutoff=0.8)]
        if len(near) == 1:
            self.run_applescript(chat_message_script(chats[near[0]], text))
            return f"{near[0]} (group chat)"
        if _HANDLE.match(to):
            who, handle = to, to
        else:
            found = self._contacts_script(contacts_lookup_script(to))
            if not found.strip():       # no exact substring match: try names that sound alike
                near = closest_names(to, self.contact_names())
                if len(near) > 1:
                    raise BackendError(f"several contacts sound like {to!r}: {', '.join(near[:4])}. Say the full name")
                if near:
                    found = self._contacts_script(contacts_lookup_script(near[0]))
            who, handle = pick_contact(to, found)
        self.run_applescript(message_script(handle, text))
        return who if who == handle else f"{who} ({handle})"

    def find_files(self, query: str, limit: int = 50) -> list[str]:
        q = (query or "").strip()
        if not q:
            raise BackendError("empty search")
        out = self._exec(["mdfind", "-name", q], timeout=15)
        return [line for line in out.splitlines() if line][:limit]


def _utf16_chunks(text: str, units: int):
    """Split text into pieces of at most `units` UTF-16 code units without splitting surrogate pairs."""
    chunk, n = [], 0
    for ch in text:
        w = 2 if ord(ch) > 0xFFFF else 1
        if n + w > units and chunk:
            yield "".join(chunk)
            chunk, n = [], 0
        chunk.append(ch)
        n += w
    if chunk:
        yield "".join(chunk)
