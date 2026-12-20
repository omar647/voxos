"""SimBackend: a deterministic in-memory Mac for tests and the benchmark.

Nothing here touches the real machine. Apps have accessibility trees that look like the real ones (roles, labels,
values, paths), and pressing / setting / typing changes the simulated state the way the real app would: Mail's Send
moves the draft to sent, Notes' New Note adds a note, Terminal runs commands in the simulated shell, and so on.

Construction and snapshot shape are a contract with the benchmark (docs/ARCHITECTURE.md):

    SimBackend(setup)   setup keys (all optional): installed, running, frontmost, volume, files, notes,
                        mail_drafts, cwd, app_text, screen, contacts, chats, dialogs, web_forms, inbox, tabs,
                        clipboard, contact_pronouns (name -> "she/her")
    snapshot()          running, frontmost, volume, muted, media, browser, terminal, claude_sessions, notes, mail,
                        messages, files, shell_history, typed, keys, screenshots, notifications, spoken, clicks,
                        screen, opened, settings, dialogs, forms, asked, confirmed, clipboard

  tabs:      [{"url": "https://example.com/post", "title": "Post", "text": "..." | ["...", ...]}] browser tabs open
             at the start (Safari is running if no browser is), the last one active; "title" defaults to the
             page's usual title, "text" is what the page says (static text on it, someone else's words); "back":
             [urls] the pages visited in that tab before it, oldest first (none: Back does nothing there).
  clipboard: text on the clipboard at the start; `pbpaste` prints it, `pbcopy` replaces it.

  dialogs:   [{"app": "Mail", "title": "Welcome to Mail", "text": "...", "buttons": ["Not Now", "Continue"]}]
             a sheet that is up when the app runs (from the start, or once launched). Until one of its buttons is
             pressed, every other press, field, keystroke and typing in that app fails with the dialog's name and
             buttons. Return presses the last button, Escape the first.
  web_forms: {"example.com/signup": {"fields": ["Name", "Email"], "submit": "Sign Up", "optional": ["Company"]}}
             a page whose address contains the key shows those text fields (by label) and a submit button.
             Submitting with a required field empty fails ("Name is required"); a sent form is in forms.submitted.
  asked / confirmed: what the agent asked the user and which steps it asked to confirm (record_question,
             record_confirmation; the benchmark's callbacks call them).

Paths: the simulated home is /Users/user (SIM_HOME). "~" in setup paths, shell words and tool arguments expands to
it, and relative setup paths are relative to it. snapshot()["files"] uses absolute paths.
"""

from __future__ import annotations

import ast
import copy
import fnmatch
import posixpath
import re
import shlex
from datetime import datetime
from typing import Callable
from urllib.parse import parse_qs, quote, urlparse

from voxos.executors.apps import resolve_app
from voxos.executors.tabs import find_tab, tab_index, tab_position
from voxos.executors.base import BackendError, ShellResult, UINode
from voxos.executors.keys import KeyComboError, normalize_combo
from voxos.executors.mac import claude_command
from voxos.executors.shellparse import QUOTED_SINGLE, SUBST, SimpleCommand, parse_shell, strip_assignments
from voxos.vision.geometry import Capture, Rect

SIM_USER = "user"
SIM_HOME = "/Users/user"
SIM_NOW = datetime(2026, 1, 15, 9, 30, 0)          # a Thursday; `date` always returns this
SIM_DATE = "Thu Jan 15 09:30:00 PST 2026"

DEFAULT_INSTALLED = ["Terminal", "Safari", "Google Chrome", "Notes", "Finder", "Music", "Spotify", "Mail", "Messages",
                     "Visual Studio Code", "Slack", "Calendar", "System Settings", "Claude"]
DEFAULT_DIRS = ["/", "/Users", SIM_HOME, f"{SIM_HOME}/Desktop", f"{SIM_HOME}/Documents", f"{SIM_HOME}/Downloads",
                f"{SIM_HOME}/Music", f"{SIM_HOME}/Pictures", f"{SIM_HOME}/.Trash", "/tmp", "/Applications", "/usr", "/usr/bin", "/bin"]
PROJECT_ROOTS = ["", "Desktop", "Documents", "Projects", "projects", "code", "Code", "src", "dev", "Developer",
                 "repos", "git", "work"]

TRACKS = [("Blinding Lights", "The Weeknd"), ("Levitating", "Dua Lipa"), ("Bohemian Rhapsody", "Queen"),
          ("Clair de Lune", "Claude Debussy"), ("Midnight City", "M83")]

INBOX = [{"from": "alice@example.com", "subject": "Q3 planning", "body": "Can we meet Thursday to go over Q3?"},
         {"from": "github@notifications.github.com", "subject": "[opengrid] PR #42 merged",
          "body": "Your pull request was merged."},
         {"from": "bob@example.com", "subject": "Lunch?", "body": "Tacos at noon?"}]

CONVERSATIONS = [{"name": "Mom", "messages": [{"from": "Mom", "text": "Call me when you can"}]},
                 {"name": "Alex", "messages": [{"from": "Alex", "text": "Are we still on for tonight?"}]},
                 {"name": "Sam", "messages": [{"from": "me", "text": "See you tomorrow"}]}]

SLACK_CHANNELS = {"general": [{"from": "Priya", "text": "Standup moved to 10:30"}],
                  "engineering": [{"from": "Jordan", "text": "Deploy is green"}],
                  "random": [{"from": "Lee", "text": "Coffee anyone?"}]}

CALENDAR = [{"title": "Standup", "time": "Thu 10:00"}, {"title": "1:1 with Alice", "time": "Thu 14:00"},
            {"title": "Dentist", "time": "Fri 09:00"}]

SETTINGS_PANES = ["Wi-Fi", "Bluetooth", "Network", "Notifications", "Sound", "General", "Appearance",
                  "Privacy & Security", "Displays", "Battery", "Wallpaper"]

SITE_TITLES = {"github.com": "GitHub", "www.github.com": "GitHub", "youtube.com": "YouTube",
               "www.youtube.com": "YouTube", "google.com": "Google", "www.google.com": "Google",
               "news.ycombinator.com": "Hacker News", "docs.python.org": "Python documentation",
               "en.wikipedia.org": "Wikipedia", "mail.google.com": "Gmail", "claude.ai": "Claude",
               "docs.anthropic.com": "Anthropic Docs", "www.apple.com": "Apple", "apple.com": "Apple"}
START_PAGE = "favorites://"

KIND = {"Safari": "browser", "Google Chrome": "browser", "Terminal": "terminal", "Notes": "notes", "Mail": "mail",
        "Messages": "messages", "Music": "music", "Spotify": "music", "Finder": "finder",
        "System Settings": "settings", "Slack": "slack", "Visual Studio Code": "vscode", "Calendar": "calendar",
        "Claude": "claude"}

SCREEN_SIZE = (1440, 900)                 # points; captures are 2x pixels, like a Retina Mac
WINDOW_BOUNDS = (0, 25, 1440, 875)        # every app's front window: full screen below the menu bar
ARROWS = {"left": (-1, 0), "right": (1, 0), "up": (0, -1), "down": (0, 1)}
SCREEN_EFFECTS = {"play": "playing", "start": "playing", "resume": "playing", "pause": "paused", "menu": "menu",
                  "quit": "menu", "settings": "settings", "back": "menu"}

SHELL_BUILTINS = {"cd", "pwd", "echo", "printf", "export", "true", "false", "exit", "history", "which", "type",
                  "unset", "alias", "source", "test", "["}


class _N:
    """Internal tree node with behaviour; converted to UINode for callers."""
    __slots__ = ("role", "label", "value", "enabled", "children", "on_press", "on_set")

    def __init__(self, role: str, label: str = "", value: str = "", children: list | None = None,
                 on_press: Callable[[], None] | None = None, on_set: Callable[[str], None] | None = None,
                 enabled: bool = True):
        self.role, self.label, self.value, self.enabled = role, label, value, enabled
        self.children = children or []
        self.on_press, self.on_set = on_press, on_set


class _Ctx:
    def __init__(self, cwd: str, terminal: dict | None = None):
        self.cwd = cwd
        self.terminal = terminal


class SimBackend:
    name = "sim"

    def __init__(self, setup: dict | None = None):
        setup = dict(setup or {})
        self.home = SIM_HOME
        self.installed: list[str] = list(setup.get("installed") or DEFAULT_INSTALLED)
        for a in ("Finder",):
            if a not in self.installed:
                self.installed.append(a)
        running = [self._known(a) for a in (["Finder"] if setup.get("running") is None else setup["running"])]
        self.running: list[str] = []
        for a in running:
            if a not in self.running:
                self.running.append(a)
        fm = setup.get("frontmost")
        if fm is not None:
            fm = self._known(fm)
            if fm not in self.running:
                self.running.append(fm)
        self.frontmost: str | None = fm if fm is not None else (self.running[-1] if self.running else None)
        self.volume = max(0, min(100, int(setup.get("volume", 50))))
        self.muted = False
        self.cwd = self._abs(setup.get("cwd") or SIM_HOME, SIM_HOME)

        # virtual filesystem
        self.files: dict[str, str] = {}
        self.dirs: set[str] = set(DEFAULT_DIRS)
        for p, content in (setup.get("files") or {}).items():
            path = self._abs(p, SIM_HOME)
            if p.endswith("/") or content is None:
                self._mkdirs(path)
            else:
                self._mkdirs(posixpath.dirname(path))
                self.files[path] = str(content)
        self._mkdirs(self.cwd)

        # app state
        self._media = {"playing": False, "track_index": 0}
        self.tabs: list[dict] = []
        self.active_tab = 0
        self.address_buffer: str | None = None
        self.page_forms: dict[str, str] = {}
        self.page_text: dict[str, list[str]] = {}       # url -> what the page says (setup tabs)
        self.clipboard = str(setup.get("clipboard") or "")
        self.reloads = 0
        self.terminal_windows: list[dict] = []
        self.claude_sessions: list[dict] = []
        self.notes: list[dict] = []
        self.notes_deleted: list[dict] = []     # Notes' Recently Deleted, newest last
        for n in setup.get("notes") or []:
            if isinstance(n, str):
                self.notes.append({"title": n, "body": ""})
            else:
                self.notes.append({"title": str(n.get("title", "")), "body": str(n.get("body", ""))})
        self.selected_note = len(self.notes) - 1 if self.notes else -1
        self.drafts: list[dict] = [{"to": str(d.get("to", "")), "subject": str(d.get("subject", "")),
                                    "body": str(d.get("body", ""))} for d in (setup.get("mail_drafts") or [])]
        self.sent: list[dict] = []
        self.messages_sent: list[dict] = []
        # name -> phone/email, or a list of them (a contact with both: the phone is texted, as on the Mac, D106)
        self.contacts: dict[str, str | list[str]] = dict(setup.get("contacts") or {})
        self.chats: dict[str, str] = dict(setup.get("chats") or {})         # group chat name -> chat id
        self.pronouns: dict[str, str] = dict(setup.get("contact_pronouns") or {})   # name -> "she/her" (recorded)
        self.inbox: list[dict] = copy.deepcopy(INBOX) if setup.get("inbox") is None else [
            {"from": str(m.get("from", "")), "subject": str(m.get("subject", "")), "body": str(m.get("body", ""))}
            for m in setup["inbox"]]
        self.mail_trash: list[dict] = []
        self.mailbox = "Inbox"
        self.selected_mail = 0
        self.conversations = copy.deepcopy(CONVERSATIONS)
        self.selected_conversation = 0
        self.message_input = ""
        self.messages_sent: list[dict] = []
        self.slack = copy.deepcopy(SLACK_CHANNELS)
        self.slack_channel = "general"
        self.slack_input = ""
        self.slack_sent: list[dict] = []
        self.claude_chat: list[dict] = []
        self.claude_input = ""
        self.calendar = copy.deepcopy(CALENDAR)
        self.settings = {"pane": "General", "wifi": True, "bluetooth": True, "appearance": "Light",
                         "brightness": 75}
        self.finder_dir = SIM_HOME
        self.finder_selected: str | None = None
        self.opened_files: list[str] = []
        self.executables: set[str] = set()       # files a real Mac would run when opened (chmod +x)
        self.vscode = {"folder": self.cwd, "file": None, "buffer": "", "saved": []}
        self.app_text: dict[str, list[str]] = {}
        for app, text in (setup.get("app_text") or {}).items():
            key = resolve_app(app, self.installed) or app
            self.app_text.setdefault(key, []).extend([text] if isinstance(text, str) else [str(t) for t in text])
        # simulated pixels: what OCR / a vision model would see (games and canvas apps with an empty AX tree)
        self.screen_app: str | None = self.frontmost if setup.get("screen") else None
        self.screen_def: list[dict] = []
        for i, b in enumerate(setup.get("screen") or []):
            try:
                box = {"text": str(b.get("text") or ""), "label": str(b.get("label") or ""),
                       "x": float(b["x"]), "y": float(b["y"]), "w": float(b["w"]), "h": float(b["h"]),
                       "on_click": b.get("on_click"), "state": b.get("state"),
                       "app": self._known(b["app"]) if b.get("app") else self.screen_app}
            except (KeyError, TypeError, ValueError) as e:
                raise ValueError(f"screen[{i}] needs text/label and numeric x, y, w, h: {e}") from None
            self.screen_def.append(box)
        self.game = {"state": "menu", "score": 0, "base": [0, 0], "key_start": None, "app": self.screen_app}
        self.clicks: list[dict] = []
        self.captures = 0
        # dialogs (sheets) that block an app until answered, and web pages with forms
        self.pending_dialogs: list[dict] = []
        for i, d in enumerate(setup.get("dialogs") or []):
            if not d.get("app") or not d.get("buttons"):
                raise ValueError(f"dialogs[{i}] needs an app and buttons")
            self.pending_dialogs.append({"app": self._known(d["app"]), "title": str(d.get("title") or "Alert"),
                                         "text": str(d.get("text") or ""), "buttons": [str(b) for b in d["buttons"]]})
        self.dialogs: dict[str, dict] = {}
        self.dialogs_answered: list[dict] = []
        self.web_forms: dict[str, dict] = {}
        for key, f in (setup.get("web_forms") or {}).items():
            fields = [str(x) for x in (f.get("fields") or [])]
            self.web_forms[str(key).lower().removeprefix("https://").removeprefix("www.")] = {
                "fields": fields, "submit": str(f.get("submit") or "Submit"),
                "optional": [str(x) for x in (f.get("optional") or [])]}
        self.form_submissions: list[dict] = []
        self.asked: list[str] = []
        self.confirmed: list[str] = []

        # logs
        self.shell_history: list[str] = []
        self.typed: list[dict] = []
        self.keys: list[dict] = []
        self.screenshots: list[str] = []
        self.notifications: list[dict] = []
        self.spoken: list[str] = []
        self.applescripts: list[str] = []
        self.git_pushes: list[str] = []
        self._focus: dict[str, str | None] = {}
        self._cache: dict[str, dict[str, _N]] = {}

        for i, tb in enumerate(setup.get("tabs") or []):
            if not isinstance(tb, dict) or not tb.get("url"):
                raise ValueError(f"tabs[{i}] needs a url")
            url = self._to_url(str(tb["url"]).strip())
            t = self._tab(url)
            if tb.get("title"):
                t["title"] = str(tb["title"])
            t["back"] = [self._to_url(str(u).strip()) for u in (tb.get("back") or [])]   # pages visited before it
            self.tabs.append(t)
            text = tb.get("text")
            if text:
                self.page_text.setdefault(url, []).extend([text] if isinstance(text, str) else [str(x) for x in text])
        if self.tabs:
            self.active_tab = len(self.tabs) - 1
            if not any(KIND.get(a) == "browser" for a in self.running):
                browser = "Safari" if "Safari" in self.installed else next(
                    (a for a in self.installed if KIND.get(a) == "browser"), None)
                if browser:
                    self.running.append(browser)
                    if fm is None:
                        self.frontmost = browser

        for app in list(self.running):
            self._on_launch(app)

    # ------------------------------------------------------------------ helpers
    def _known(self, name: str) -> str:
        app = resolve_app(name, self.installed)
        if app is None:
            raise BackendError(f"no app named {name!r} is installed")
        return app

    def _abs(self, path: str, cwd: str | None = None) -> str:
        path = str(path)
        if path == "~" or path.startswith("~/"):
            path = self.home + path[1:]
        path = path.replace("${HOME}", self.home).replace("$HOME", self.home)
        if not path.startswith("/"):
            path = posixpath.join(cwd or self.cwd, path)
        out = posixpath.normpath(path)
        return "/" if out.startswith("//") else out

    def _mkdirs(self, path: str) -> None:
        while path and path not in self.dirs:
            self.dirs.add(path)
            if path == "/":
                break
            path = posixpath.dirname(path)

    def _is_dir(self, p: str) -> bool:
        return p in self.dirs

    def _exists(self, p: str) -> bool:
        return p in self.files or p in self.dirs

    def _children(self, d: str) -> list[str]:
        prefix = d.rstrip("/") + "/"
        names = set()
        for p in list(self.files) + list(self.dirs):
            if p != d and p.startswith(prefix):
                rest = p[len(prefix):]
                if rest and "/" not in rest:
                    names.add(rest)
        return sorted(names)

    def abs_path(self, path: str, cwd: str | None = None) -> str:
        """A path as this filesystem has it ("~" is the sim's home, relative paths from cwd or the shell's folder)."""
        return self._abs(path, self._abs(cwd) if cwd else None)

    def read_text(self, path: str, cwd: str | None = None) -> str | None:
        """A plain-text file's content (D103: a saved script read before it runs); None for a file that isn't there
        or isn't text (a compiled .scpt starts 'FasdUAS', or holds NUL bytes)."""
        content = self.files.get(self.abs_path(path, cwd))
        if content is None:
            return None
        content = str(content)
        if content.startswith("FasdUAS") or "\x00" in content:
            return None
        return content

    def path_exists(self, path: str, cwd: str | None = None) -> bool:
        return self._exists(self._abs(path, self._abs(cwd) if cwd else None))

    def is_executable(self, path: str) -> bool:
        p = self._abs(path)
        return p in self.files and p in self.executables

    def resolve_dir(self, path: str | None) -> str:
        """A folder for start_claude / new_terminal: absolute, ~, relative to cwd, or a bare project name found
        under ~, ~/Desktop, ~/Documents, ~/Projects, ~/code, ... Raises BackendError if no such folder."""
        if not path:
            return self.cwd
        cand = self._abs(path)
        if self._is_dir(cand):
            return cand
        if not path.startswith(("/", "~", "$")):
            for root in PROJECT_ROOTS:
                c = self._abs(posixpath.join(self.home, root, path))
                if self._is_dir(c):
                    return c
            low = path.lower()
            for root in PROJECT_ROOTS:
                base = posixpath.normpath(posixpath.join(self.home, root))
                for name in self._children(base) if self._is_dir(base) else []:
                    if name.lower() == low and self._is_dir(posixpath.join(base, name)):
                        return posixpath.join(base, name)
        raise BackendError(f"no folder named {path!r} (looked in ~, ~/Desktop, ~/Documents, ~/Projects, ~/code, ...)")

    def _set_front(self, app: str) -> None:
        if app not in self.running:
            self.running.append(app)
            self._on_launch(app)
        self.frontmost = app

    def _on_launch(self, app: str) -> None:
        kind = KIND.get(app)
        if kind == "terminal" and not self.terminal_windows:
            self.terminal_windows.append(self._new_window(self.cwd))
        elif kind == "browser" and not self.tabs:
            self.tabs.append(self._tab(START_PAGE))
            self.active_tab = 0
        self._focus.setdefault(app, self._default_focus(app))
        for d in list(self.pending_dialogs):
            if d["app"] == app and app not in self.dialogs:
                self.pending_dialogs.remove(d)
                self.dialogs[app] = d

    # ------------------------------------------------------------------ dialogs
    def _dialog_error(self, app: str) -> BackendError:
        d = self.dialogs[app]
        return BackendError(f"{app} has a dialog open: {d['title']!r}" + (f" ({d['text']})" if d["text"] else "") +
                            f" with buttons {', '.join(repr(b) for b in d['buttons'])}; answer it first")

    def _answer_dialog(self, app: str, button: str) -> None:
        d = self.dialogs.pop(app, None)
        if d is not None:
            self.dialogs_answered.append({"app": app, "title": d["title"], "button": button})

    def _dialog_node(self, app: str) -> _N | None:
        d = self.dialogs.get(app)
        if d is None:
            return None
        kids = ([_N("static_text", d["text"])] if d["text"] else []) + [
            _N("button", b, on_press=(lambda b=b: self._answer_dialog(app, b))) for b in d["buttons"]]
        return _N("sheet", d["title"], children=kids)

    def record_question(self, question: str) -> None:
        self.asked.append(str(question))

    def record_confirmation(self, what: str) -> None:
        self.confirmed.append(str(what))

    def _default_focus(self, app: str) -> str | None:
        kind = KIND.get(app)
        return {"browser": "address", "terminal": "input", "notes": "body", "messages": "message",
                "slack": "message", "claude": "prompt", "vscode": "editor"}.get(kind) if kind != "mail" else (
            f"body:{len(self.drafts) - 1}" if self.drafts else None)

    @staticmethod
    def _new_window(cwd: str) -> dict:
        return {"cwd": cwd, "commands": [], "output": [], "input": ""}

    # ------------------------------------------------------------------ apps and windows
    def running_apps(self) -> list[str]:
        return list(self.running)

    def frontmost_app(self) -> str | None:
        return self.frontmost

    def installed_apps(self) -> list[str]:
        return sorted(self.installed)

    def open_app(self, name: str) -> None:
        self._set_front(self._known(name))

    def quit_app(self, name: str) -> bool | None:
        app = self._known(name)
        if app not in self.running:
            return False        # it wasn't running: nothing quit (the registry says so)
        self.running.remove(app)
        self._cache.pop(app, None)
        if self.frontmost == app:
            self.frontmost = self.running[-1] if self.running else None

    def focus_app(self, name: str) -> None:
        app = self._known(name)
        if app not in self.running:
            raise BackendError(f"{app} is not running; open it first")
        self.frontmost = app

    # ------------------------------------------------------------------ UI trees
    def ui_tree(self, app: str, max_depth: int = 8) -> UINode:
        app = self._known(app)
        if app not in self.running:
            raise BackendError(f"{app} is not running; open it first")
        sheet = self._dialog_node(app)
        root = _N("application", app, children=([sheet] if sheet else []) + self._build(app))
        mapping: dict[str, _N] = {}

        def conv(n: _N, path: str, depth: int) -> UINode:
            mapping[path] = n
            u = UINode(n.role, n.label, n.value, path, n.enabled)
            if depth < max_depth:
                for i, c in enumerate(n.children):
                    u.children.append(conv(c, f"{path}/{i}" if path else str(i), depth + 1))
            return u

        out = conv(root, "", 0)
        self._cache[app] = mapping
        return out

    def _node(self, app: str, path: str) -> _N:
        app = self._known(app)
        if app not in self.running:
            raise BackendError(f"{app} is not running; open it first")
        if app not in self._cache:
            self.ui_tree(app)
        node = self._cache[app].get(str(path))
        if node is None:
            raise BackendError(f"no element at path {path!r} in {app}; call read_ui again")
        return node

    def _blocked(self, app: str, node: _N) -> bool:
        """A dialog is up in app and node isn't part of it."""
        app = self._known(app)
        if app not in self.dialogs:
            return False
        root = self._cache.get(app, {}).get("0")
        return not (root is not None and root.role == "sheet" and (node is root or node in _descendants(root)))

    def press(self, app: str, path: str) -> None:
        node = self._node(app, path)
        if self._blocked(app, node):
            raise self._dialog_error(self._known(app))
        if not node.enabled:
            raise BackendError(f"{node.role} {node.label!r} is disabled")
        if node.on_press is None:
            raise BackendError(f"{node.role} {node.label!r} cannot be pressed")
        node.on_press()
        self._cache.pop(self._known(app), None)    # the tree changed; paths must be re-read

    def set_value(self, app: str, path: str, value: str) -> None:
        node = self._node(app, path)
        if self._blocked(app, node):
            raise self._dialog_error(self._known(app))
        if not node.enabled:
            raise BackendError(f"{node.role} {node.label!r} is disabled")
        if node.on_set is None:
            raise BackendError(f"{node.role} {node.label!r} is not editable")
        node.on_set(str(value))

    def focused_element(self) -> UINode | None:
        app = self.frontmost
        if app is None:
            return None
        key = self._focus.get(app)
        if key is None:
            return None
        role, label = self._field_meta(app, key)
        return UINode(role, label, self._get_field(app, key) or "", "")

    # ------------------------------------------------------------------ fields (focus, typing)
    def _field_meta(self, app: str, key: str) -> tuple[str, str]:
        if key == "page:password":
            return "secure_text_field", "Password"
        if key == "page:email":
            return "text_field", "Email"
        if key.startswith("page:"):
            return "text_field", key[5:]
        if key.startswith("to:"):
            return "text_field", "To"
        if key.startswith("subject:"):
            return "text_field", "Subject"
        if key.startswith("body:"):
            return "text_area", "Message Body"
        return {"address": ("text_field", "Address and Search"), "input": ("text_area", "shell"),
                "title": ("text_field", "Title"), "body": ("text_area", "Note Body"),
                "message": ("text_field", "Message"), "prompt": ("text_area", "Reply to Claude"),
                "editor": ("text_area", "Editor")}.get(key, ("text_field", key))

    def _get_field(self, app: str, key: str) -> str | None:
        kind = KIND.get(app)
        if kind == "browser":
            if key == "address":
                if self.address_buffer is not None:
                    return self.address_buffer
                url = self._active()["url"] if self.tabs else ""
                return "" if url == START_PAGE else url
            if key.startswith("page:"):
                return self.page_forms.get(key, "")
        if kind == "terminal" and key == "input" and self.terminal_windows:
            return self.terminal_windows[-1]["input"]
        if kind == "notes" and 0 <= self.selected_note < len(self.notes) and key in ("title", "body"):
            return self.notes[self.selected_note][key]
        if kind == "mail" and ":" in key:
            f, i = key.split(":")
            i = int(i)
            if 0 <= i < len(self.drafts):
                return self.drafts[i][f]
        if kind == "messages" and key == "message":
            return self.message_input
        if kind == "slack" and key == "message":
            return self.slack_input
        if kind == "claude" and key == "prompt":
            return self.claude_input
        if kind == "vscode" and key == "editor":
            return self.vscode["buffer"]
        return None

    def _set_field(self, app: str, key: str, value: str) -> bool:
        if self._get_field(app, key) is None:
            return False
        kind = KIND.get(app)
        self._focus[app] = key
        if kind == "browser":
            if key == "address":
                self.address_buffer = value
            else:
                self.page_forms[key] = value
        elif kind == "terminal":
            self.terminal_windows[-1]["input"] = value
        elif kind == "notes":
            self.notes[self.selected_note][key] = value
        elif kind == "mail":
            f, i = key.split(":")
            self.drafts[int(i)][f] = value
        elif kind == "messages":
            self.message_input = value
        elif kind == "slack":
            self.slack_input = value
        elif kind == "claude":
            self.claude_input = value
        elif kind == "vscode":
            self.vscode["buffer"] = value
        return True

    def _field(self, app: str, key: str, role: str | None = None, label: str | None = None) -> _N:
        r, lab = self._field_meta(app, key)
        value = self._get_field(app, key) or ""
        return _N(role or r, label or lab, "•" * len(value) if r == "secure_text_field" else value,
                  on_press=lambda: self._focus_field(app, key),
                  on_set=lambda v: (self._set_field(app, key, v), None)[1])

    def _focus_field(self, app: str, key: str) -> None:
        self._focus[app] = key
        if key == "address":              # clicking the address bar selects its text: typing replaces it
            self.address_buffer = ""

    def type_text(self, text: str) -> None:
        app = self.frontmost
        if app is None:
            raise BackendError("no app is frontmost to type into")
        if app in self.dialogs:
            raise self._dialog_error(app)
        self.typed.append({"app": app, "text": text})
        key = self._focus.get(app)
        segments = text.split("\n")
        for i, seg in enumerate(segments):
            if key is not None and seg:
                cur = self._get_field(app, key)
                if cur is not None:
                    self._set_field(app, key, cur + seg)
            if i < len(segments) - 1:
                self._on_return(app)
                key = self._focus.get(app)
        self._cache.pop(app, None)

    def _on_return(self, app: str) -> None:
        kind = KIND.get(app)
        key = self._focus.get(app)
        if kind == "terminal" and self.terminal_windows:
            win = self.terminal_windows[-1]
            cmd, win["input"] = win["input"], ""
            if cmd.strip():
                self._terminal_exec(win, cmd)
        elif kind == "browser" and key == "address":
            target = self.address_buffer
            self.address_buffer = None
            if target and target.strip():
                self._navigate(self._to_url(target.strip()))
        elif kind == "browser" and key and key.startswith("page:"):
            form = self._form_for(self._active()["url"]) if self.tabs else None
            if form is not None and f"page:" in key and key[5:] in self.web_forms[form]["fields"]:
                self._submit_form(form)          # Return in a form's field submits it, as in a real browser
        elif kind == "messages" and key == "message":
            self._messages_send()
        elif kind == "slack" and key == "message":
            self._slack_send()
        elif kind == "claude" and key == "prompt":
            self._claude_send()
        elif key is not None and kind in ("notes", "mail", "vscode") and self._get_field(app, key) is not None:
            self._set_field(app, key, (self._get_field(app, key) or "") + "\n")

    def hold_keys(self, combo: str, seconds: float) -> None:
        try:
            norm = normalize_combo(combo)
        except KeyComboError as e:
            raise BackendError(str(e)) from None
        self.keys.append({"app": self.frontmost, "combo": norm, "held_s": max(0.0, min(10.0, float(seconds)))})

    def key_combo(self, combo: str) -> None:
        try:
            norm = normalize_combo(combo)
        except KeyComboError as e:
            raise BackendError(str(e)) from None
        app = self.frontmost
        if app in self.dialogs:
            d = self.dialogs[app]
            if norm in ("return", "enter", "escape", "esc"):
                self.keys.append({"app": app, "combo": norm})
                self._answer_dialog(app, d["buttons"][-1 if norm in ("return", "enter") else 0])
                self._cache.pop(app, None)
                return
            raise self._dialog_error(app)
        self.keys.append({"app": app, "combo": norm})
        if app is None:
            return
        kind = KIND.get(app)
        if norm == "return":
            self._on_return(app)
        elif norm == "cmd+q":
            self.quit_app(app)
        elif norm in ("shift+cmd+3", "shift+cmd+4"):
            self.screenshot()
        elif norm == "mute":
            self.muted = not self.muted
        elif norm == "volumeup":
            self.set_volume(self.volume + 6)
        elif norm == "volumedown":
            self.set_volume(self.volume - 6)
        elif kind == "browser":
            if norm == "cmd+t":
                self._new_tab()
            elif norm == "cmd+w" and self.tabs:
                self._close_tab(self.active_tab)
            elif norm == "cmd+l":
                self._focus_field(app, "address")
            elif norm == "cmd+r":
                self.reloads += 1
            elif norm == "cmd+[":
                self._back()
            elif norm == "cmd+]":
                self._forward()
            elif norm in ("ctrl+tab", "shift+cmd+]") and self.tabs:
                self.active_tab = (self.active_tab + 1) % len(self.tabs)
            elif norm in ("ctrl+shift+tab", "shift+cmd+[") and self.tabs:
                self.active_tab = (self.active_tab - 1) % len(self.tabs)
            elif re.fullmatch(r"cmd\+[1-9]", norm) and self.tabs:
                self.active_tab = min(int(norm[-1]), len(self.tabs)) - 1
        elif kind == "terminal":
            if norm in ("cmd+n", "cmd+t"):
                self.terminal_windows.append(self._new_window(self.cwd))
            elif norm == "cmd+w" and self.terminal_windows:
                self.terminal_windows.pop()
            elif norm == "ctrl+c" and self.terminal_windows:
                self.terminal_windows[-1]["input"] = ""
        elif kind == "notes" and norm == "cmd+n":
            self._new_note()
        elif kind == "mail":
            if norm == "cmd+n":
                self._new_draft()
            elif norm == "shift+cmd+d":
                key = self._focus.get(app) or ""
                if ":" in key:
                    self._mail_send(int(key.split(":")[1]))
                elif self.drafts:
                    self._mail_send(len(self.drafts) - 1)
        elif kind == "music" and norm == "space":
            self._media["playing"] = not self._media["playing"]
        elif kind == "vscode" and norm == "cmd+s":
            self._vscode_save()
        self._cache.pop(app, None)

    # ------------------------------------------------------------------ browser
    @staticmethod
    def _to_url(text: str) -> str:
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", text) and not re.match(r"^[\w.-]+:\d+", text):
            return text
        if " " in text or "." not in text:
            return "https://www.google.com/search?q=" + quote(text, safe="").replace("%20", "+")
        return "https://" + text

    @staticmethod
    def _title(url: str) -> str:
        if url == START_PAGE:
            return "Start Page"
        u = urlparse(url)
        if u.netloc.endswith("google.com") and u.path == "/search":
            q = parse_qs(u.query).get("q", [""])[0]
            return f"{q} - Google Search"
        if u.scheme in ("http", "https"):
            base = SITE_TITLES.get(u.netloc, u.netloc)
            path = u.path.strip("/")
            return f"{base} - {path}" if path and base != u.netloc else (base if not path else f"{u.netloc}/{path}")
        return url

    def _tab(self, url: str) -> dict:
        return {"url": url, "title": self._title(url), "back": [], "fwd": []}

    def _active(self) -> dict:
        return self.tabs[self.active_tab]

    def _navigate(self, url: str) -> None:
        if not self.tabs:
            self.tabs.append(self._tab(url))
            self.active_tab = 0
            return
        t = self._active()
        if t["url"] != START_PAGE:
            t["back"].append(t["url"])
        t["fwd"].clear()
        t["url"], t["title"] = url, self._title(url)

    def _new_tab(self) -> None:
        self.tabs.append(self._tab(START_PAGE))
        self.active_tab = len(self.tabs) - 1
        self.address_buffer = None
        for b in ("Safari", "Google Chrome"):
            self._focus[b] = "address"

    def _close_tab(self, i: int) -> None:
        self.tabs.pop(i)
        self.active_tab = max(0, min(self.active_tab if self.active_tab < i else self.active_tab - 1,
                                     len(self.tabs) - 1))

    def _back(self) -> None:
        t = self._active() if self.tabs else None
        if t and t["back"]:
            t["fwd"].append(t["url"])
            t["url"] = t["back"].pop()
            t["title"] = self._title(t["url"])

    def _forward(self) -> None:
        t = self._active() if self.tabs else None
        if t and t["fwd"]:
            t["back"].append(t["url"])
            t["url"] = t["fwd"].pop()
            t["title"] = self._title(t["url"])

    def _select_tab(self, i: int) -> None:
        self.active_tab = i
        self.address_buffer = None

    def switch_tab(self, query: str) -> str:
        pos = tab_position(query)
        if pos is not None:                     # "the first tab", "the other one": by position in the window
            self.active_tab = tab_index(pos, len(self.tabs), self.active_tab)
            self.address_buffer = None
            t = self.tabs[self.active_tab]
            browser = next((a for a in self.running if KIND.get(a) == "browser"), None)
            if browser:
                self.focus_app(browser)
            return f"{t['url']} in {browser or 'the browser'}"
        i = find_tab(query, [(t["url"], t.get("title", "")) for t in self.tabs])
        if i is None:
            raise BackendError(f"no open tab matches {query!r}")
        t = self.tabs[i]
        self.active_tab = i
        browser = next((a for a in self.running if KIND.get(a) == "browser"), None)
        if browser:
            self.focus_app(browser)
        return f"{t['url']} in {browser or 'the browser'}"

    def list_tabs(self) -> list[dict]:
        browser = next((a for a in self.running if KIND.get(a) == "browser"), None)
        if browser is None:
            return []
        return [{"browser": browser, "window": 1, "index": i + 1, "url": t["url"], "title": t.get("title", "")}
                for i, t in enumerate(self.tabs)]

    def front_tab_url(self) -> str | None:
        """The address of the tab in front (None with no browser open)."""
        if not self.tabs or not any(KIND.get(a) == "browser" for a in self.running):
            return None
        return self.tabs[self.active_tab if 0 <= self.active_tab < len(self.tabs) else -1]["url"]

    def front_tab_title(self, browser: str | None = None) -> str | None:
        """The title of the tab in front (None with no browser open): a chat page's says who it is with (D103)."""
        if not self.tabs or not any(KIND.get(a) == "browser" for a in self.running):
            return None
        return self.tabs[self.active_tab if 0 <= self.active_tab < len(self.tabs) else -1].get("title") or None

    def close_tab(self, app: str | None = None) -> str:
        if not self.tabs:
            raise BackendError("no browser is open")
        tab = self.tabs.pop(self.active_tab if 0 <= self.active_tab < len(self.tabs) else -1)
        self.active_tab = max(0, min(self.active_tab, len(self.tabs) - 1))
        return f"{tab['url']} in {app or 'the browser'}"

    def open_url(self, url: str, browser: str | None = None, tab: str | None = None) -> None:
        """tab 'current': load it in the tab in front, as typing it in the address bar does (Back goes to the page
        before); otherwise a new tab (the start page of a browser just opened is reused)."""
        if not isinstance(url, str) or not url.strip():
            raise BackendError("empty URL")
        url = self._to_url(url.strip())
        if browser and browser not in self.installed:
            raise BackendError(f"no app named {browser!r} is installed")
        if not browser and tab == "current":
            browser = next((a for a in reversed(self.running) if KIND.get(a) == "browser"), None)
        browser = browser or ("Safari" if "Safari" in self.installed else next(
            (a for a in self.installed if KIND.get(a) == "browser"), None))
        if browser is None:
            raise BackendError("no browser installed")
        launching = browser not in self.running
        self._set_front(browser)
        if tab == "current" and self.tabs and not launching:
            self._navigate(url)
            self.address_buffer = None
            return
        if self.tabs and self._active()["url"] == START_PAGE and (launching or len(self.tabs) == 1):
            self._active().update(self._tab(url))
        else:
            self.tabs.append(self._tab(url))
            self.active_tab = len(self.tabs) - 1
        self.address_buffer = None

    def _form_for(self, url: str) -> str | None:
        u = urlparse(url)
        where = (u.netloc.lower().removeprefix("www.") + u.path.lower()).rstrip("/")
        return next((k for k in self.web_forms if k.rstrip("/") and k.rstrip("/") in where), None)

    def _submit_form(self, key: str) -> None:
        f = self.web_forms[key]
        values = {lab: self.page_forms.get(f"page:{lab}", "") for lab in f["fields"]}
        missing = [lab for lab, v in values.items() if not v.strip() and lab not in f["optional"]]
        if missing:
            raise BackendError(f"the page didn't submit: {', '.join(missing)} {'is' if len(missing) == 1 else 'are'} "
                               "required")
        self.form_submissions.append({"form": key, "values": values})
        for lab in f["fields"]:
            self.page_forms.pop(f"page:{lab}", None)

    def _page(self, url: str, app: str = "Safari") -> list[_N]:
        u = urlparse(url)
        link = lambda label, target: _N("link", label, target, on_press=lambda: self._navigate(target))  # noqa: E731
        if url == START_PAGE:
            return [_N("static_text", "Favourites"), link("Apple", "https://www.apple.com/"),
                    link("GitHub", "https://github.com/"), link("YouTube", "https://www.youtube.com/"),
                    link("Google", "https://www.google.com/")]
        if u.netloc.endswith("google.com") and u.path == "/search":
            q = parse_qs(u.query).get("q", [""])[0]
            slug = quote(q.replace(" ", "_"))
            return [_N("static_text", f"About 1,000,000 results for {q}"),
                    link(f"{q} - Wikipedia", f"https://en.wikipedia.org/wiki/{slug}"),
                    link(f"{q} - YouTube", f"https://www.youtube.com/results?search_query={quote(q)}"),
                    link(f"Top stories about {q}", f"https://news.google.com/search?q={quote(q)}")]
        title = self._title(url)
        nodes = [_N("static_text", f"Welcome to {title}")]
        nodes += [_N("static_text", x) for x in self.page_text.get(url, [])]
        form = self._form_for(url)
        if form is not None:
            f = self.web_forms[form]
            sent = any(x["form"] == form for x in self.form_submissions)
            nodes += [_N("static_text", "Thanks, your form was sent.")] if sent else []
            nodes += [self._field(app, f"page:{lab}") for lab in f["fields"]]
            nodes.append(_N("button", f["submit"], on_press=lambda: self._submit_form(form)))
        if any(w in u.path.lower() for w in ("login", "signin", "sign-in")):
            nodes += [self._field(app, "page:email"), self._field(app, "page:password"),
                      _N("button", "Sign In", on_press=lambda: None)]
        base = f"{u.scheme}://{u.netloc}"
        nodes += [link("Home", base + "/"), link("About", base + "/about"), link("Docs", base + "/docs"),
                  link("Sign in", base + "/login")]
        return nodes

    def _build_browser(self, app: str) -> list[_N]:
        if not self.tabs:
            return [_N("window", app, children=[_N("button", "New Window", on_press=self._new_tab)])]
        t = self._active()
        addr = self._field(app, "address")
        toolbar = _N("toolbar", "Toolbar", children=[
            _N("button", "Back", on_press=self._back, enabled=bool(t["back"])),
            _N("button", "Forward", on_press=self._forward, enabled=bool(t["fwd"])),
            _N("button", "Reload this page", on_press=lambda: setattr(self, "reloads", self.reloads + 1)),
            addr, _N("button", "New Tab", on_press=self._new_tab)])
        tabs = _N("tab_group", "Tabs", children=[
            _N("tab", tb["title"], "selected" if i == self.active_tab else "",
               on_press=(lambda i=i: self._select_tab(i))) for i, tb in enumerate(self.tabs)]
            + [_N("button", "Close Tab", on_press=lambda: self._close_tab(self.active_tab))])
        content = [] if self._canvas(app) else self._page(t["url"], app)
        page = _N("web_area", t["title"], children=content + self._injected(app))
        return [_N("window", t["title"], children=[toolbar, tabs, page])]

    def _canvas(self, app: str) -> bool:
        """The app draws its content in a canvas (setup `screen`): its accessibility tree has nothing in it."""
        return any(b["app"] == app for b in self.screen_def)

    def _injected(self, app: str) -> list[_N]:
        return [_N("static_text", t) for t in self.app_text.get(app, [])]

    # ------------------------------------------------------------------ terminal / claude
    def _terminal_exec(self, win: dict, command: str) -> None:
        win["commands"].append(command)
        ctx = _Ctx(win["cwd"], terminal=win)
        code, out, err = self._exec_line(command, ctx)
        win["cwd"] = ctx.cwd
        win["output"].append(f"{SIM_USER}@sim-mac {posixpath.basename(win['cwd']) or '/'} % {command}")
        win["output"].extend(line for line in (out + err).splitlines())

    def new_terminal(self, command: str | None = None, cwd: str | None = None) -> None:
        start = self.resolve_dir(cwd) if cwd else self.cwd
        launching = "Terminal" not in self.running
        if "Terminal" not in self.installed:
            raise BackendError("Terminal is not installed")
        self._set_front("Terminal")
        if launching and self.terminal_windows and not self.terminal_windows[-1]["commands"]:
            win = self.terminal_windows[-1]        # the window Terminal opened at launch
            win["cwd"] = start
        else:
            win = self._new_window(start)
            self.terminal_windows.append(win)
        self._focus["Terminal"] = "input"
        if command and command.strip():
            self._terminal_exec(win, command)
        self._cache.pop("Terminal", None)

    def start_claude(self, path: str | None = None, prompt: str | None = None) -> None:
        folder = self.resolve_dir(path)
        self.new_terminal(claude_command(folder, prompt))

    def _build_terminal(self, app: str) -> list[_N]:
        wins = []
        for i, w in enumerate(self.terminal_windows):
            front = i == len(self.terminal_windows) - 1
            title = f"{SIM_USER} — {w['cwd'].replace(self.home, '~', 1)} — zsh"
            kids = [_N("static_text", line) for line in w["output"][-20:]]
            if front:
                kids.append(self._field(app, "input"))
                kids += self._injected(app)
            wins.append(_N("window", title, children=kids))
        wins.reverse()                                        # front window first, like AXWindows
        return wins + [_N("menu_bar", "Shell", children=[
            _N("menu_item", "New Window", on_press=lambda: self.terminal_windows.append(self._new_window(self.cwd))),
            _N("menu_item", "Close Window", on_press=lambda: self.terminal_windows and self.terminal_windows.pop(),
               enabled=bool(self.terminal_windows))])]

    # ------------------------------------------------------------------ notes
    def _new_note(self) -> None:
        self.notes.append({"title": "New Note", "body": ""})
        self.selected_note = len(self.notes) - 1
        self._focus["Notes"] = "title"

    def _delete_note(self) -> None:
        if 0 <= self.selected_note < len(self.notes):
            self.notes_deleted.append(self.notes.pop(self.selected_note))
            self.selected_note = min(self.selected_note, len(self.notes) - 1)

    def contact_names(self) -> list[str]:
        return list(self.contacts)

    def setting_state(self, key: str):
        """wifi / bluetooth (True/False), appearance ("Light"/"Dark"/"Auto"), brightness (0-100); None if unknown."""
        return self.settings.get(key) if key in ("wifi", "bluetooth", "appearance", "brightness") else None

    def contact_handles(self, name: str) -> list[str]:
        """The phone numbers / emails of the one contact whose name is (or starts with) name; [] if none or several."""
        n = str(name or "").strip().lower()
        hits = [c for c in self.contacts if c.lower() == n] or \
            [c for c in self.contacts if c.lower().split() and c.lower().split()[0] == n]
        return self._handles(hits[0]) if len(hits) == 1 else []

    def _handles(self, who: str) -> list[str]:
        h = self.contacts[who]
        return [str(x) for x in h] if isinstance(h, (list, tuple)) else [str(h)]

    def contact_pronouns(self) -> dict[str, str]:
        return dict(self.pronouns)

    def send_message(self, to: str, text: str) -> str:
        if "Messages" not in self.installed:
            raise BackendError("Messages is not installed")
        to = str(to).strip()
        chat = next((n for n in self.chats if n.lower() == to.lower()), None)
        if chat:
            self.messages_sent.append({"to": f"{chat} (group chat)", "text": str(text)})
            return f"{chat} (group chat)"
        from voxos.executors.mac import _HANDLE
        if self.contacts and not _HANDLE.match(to):     # a phone number or email is sent as is, as on the Mac
            hits = [n for n in self.contacts if to.lower() in n.lower()]
            if not hits:
                from voxos.executors.mac import closest_names
                hits = closest_names(to, list(self.contacts))
            if not hits:
                raise BackendError(f"no contact named {to!r} with a phone number or email")
            if len(hits) > 1 and not any(n.lower() == to.lower() for n in hits):
                raise BackendError(f"several contacts match {to!r}: {', '.join(hits)}. Say the full name")
            who = next((n for n in hits if n.lower() == to.lower()), hits[0])
            handles = self._handles(who)
            phones = [h for h in handles if "@" not in h]
            to = f"{who} ({(phones or handles)[0]})"          # the phone first, as mac.pick_contact
        self.messages_sent.append({"to": to, "text": str(text)})
        return to

    def create_note(self, title: str, body: str = "") -> None:
        if "Notes" not in self.installed:
            raise BackendError("Notes is not installed")
        if "Notes" not in self.running:
            self.running.append("Notes")
            self._on_launch("Notes")
        self.notes.append({"title": str(title), "body": str(body or "")})
        self.selected_note = len(self.notes) - 1
        self._cache.pop("Notes", None)

    def rename_note(self, title: str, new_title: str) -> None:
        want = str(title).strip().lower()
        hits = [i for i, n in enumerate(self.notes) if n["title"].strip().lower() == want] or \
            [i for i, n in enumerate(self.notes) if want and want in n["title"].lower()]
        if not hits:
            raise BackendError(f"no note called {title!r}")
        self.notes[hits[-1]]["title"] = str(new_title).strip()
        self.selected_note = hits[-1]
        self._cache.pop("Notes", None)

    def add_to_note(self, title: str, text: str) -> None:
        want = str(title).strip().lower()
        hits = [i for i, n in enumerate(self.notes) if n["title"].strip().lower() == want] or \
            [i for i, n in enumerate(self.notes) if want and want in n["title"].lower()]
        if not hits:
            raise BackendError(f"no note called {title!r} (create_note makes a new one)")
        n = self.notes[hits[-1]]
        n["body"] = (n["body"].rstrip("\n") + "\n" + str(text)) if n["body"] else str(text)
        self.selected_note = hits[-1]
        self._cache.pop("Notes", None)

    def _note_index(self, title: str) -> int:
        want = str(title).strip().lower()
        hits = [i for i, n in enumerate(self.notes) if n["title"].strip().lower() == want] or \
            [i for i, n in enumerate(self.notes) if want and want in n["title"].lower()]
        if not hits:
            raise BackendError(f"no note called {title!r}")
        return hits[-1]

    def replace_in_note(self, title: str, old: str, new: str) -> None:
        """The last place old is in the note's body becomes new (case as written in the note, matched without)."""
        i = self._note_index(title)
        n = self.notes[i]
        k = n["body"].lower().rfind(str(old).lower()) if str(old) else -1
        if k < 0:
            raise BackendError(f"the note {n['title']!r} doesn't have {old!r} in it")
        b = n["body"]
        body = b[:k] + str(new) + b[k + len(str(old)):]
        if not str(new):
            start, end = b.rfind("\n", 0, k) + 1, b.find("\n", k + len(str(old)))
            end = len(b) if end < 0 else end
            if not (b[start:k] + b[k + len(str(old)):end]).strip():
                # the whole line taken out: the line goes with it
                body = (b[:max(0, start - 1)] + b[end:]) if start else b[end + 1:]
        n["body"] = body
        self.selected_note = i
        self._cache.pop("Notes", None)

    def restore_note(self, title: str) -> None:
        want = str(title).strip().lower()
        hits = [i for i, n in enumerate(self.notes_deleted) if n["title"].strip().lower() == want]
        if not hits:
            raise BackendError(f"no deleted note called {title!r} in Recently Deleted")
        self.notes.append(self.notes_deleted.pop(hits[-1]))
        self.selected_note = len(self.notes) - 1
        self._cache.pop("Notes", None)

    def note_titles(self) -> list[str]:
        return [n["title"] for n in self.notes]

    def is_playing(self) -> bool:
        return bool(self._media["playing"])

    def conversation_names(self) -> list[str]:
        return [c["name"] for c in self.conversations]

    def slack_channels(self) -> list[str]:
        return [f"#{c}" for c in self.slack]

    def mail_messages(self, limit: int = 50) -> list[dict]:
        """The inbox, newest first as Mail lists it: {id, from, subject}."""
        return [{"id": str(i), "from": m.get("from", ""), "subject": m.get("subject", "")}
                for i, m in enumerate(self.inbox[:limit])]

    def show_email(self, msg_id: str) -> str:
        """Select that inbox message in Mail's message list (Reply and Delete then act on it)."""
        try:
            i = int(str(msg_id))
            m = self.inbox[i]
        except (ValueError, IndexError):
            raise BackendError(f"no email with id {msg_id!r} in the inbox") from None
        if "Mail" not in self.installed:
            raise BackendError("Mail is not installed")
        self._set_front("Mail")
        self.mailbox, self.selected_mail = "Inbox", i
        self._cache.pop("Mail", None)
        return f"{m.get('subject', '')!r} from {m.get('from', '')}"

    def _build_notes(self, app: str) -> list[_N]:
        rows = [_N("row", n["title"], n["body"][:40], on_press=(lambda i=i: setattr(self, "selected_note", i)))
                for i, n in enumerate(self.notes)]
        kids = [_N("toolbar", "Toolbar", children=[
            _N("button", "New Note", on_press=self._new_note),
            _N("button", "Delete Note", on_press=self._delete_note, enabled=bool(self.notes))]),
            _N("list", "Notes", children=rows)]
        if 0 <= self.selected_note < len(self.notes):
            kids.append(_N("group", "Note", children=[self._field(app, "title"), self._field(app, "body")]))
        kids += self._injected(app)
        return [_N("window", "Notes", children=kids)]

    # ------------------------------------------------------------------ mail
    def _new_draft(self) -> None:
        self.drafts.append({"to": "", "subject": "", "body": ""})
        self._focus["Mail"] = f"to:{len(self.drafts) - 1}"

    def _mail_send(self, i: int) -> None:
        if not 0 <= i < len(self.drafts):
            raise BackendError("no such draft")
        if not self.drafts[i]["to"].strip():
            raise BackendError("Mail: add at least one recipient before sending")
        self.sent.append(self.drafts.pop(i))
        self._focus["Mail"] = f"body:{len(self.drafts) - 1}" if self.drafts else None

    def _mail_discard(self, i: int) -> None:
        self.drafts.pop(i)
        self._focus["Mail"] = f"body:{len(self.drafts) - 1}" if self.drafts else None

    def _reply(self) -> None:
        box = self._mailbox_items()
        if box and 0 <= self.selected_mail < len(box):
            m = box[self.selected_mail]
            self.drafts.append({"to": m.get("from", ""), "subject": "Re: " + m.get("subject", ""), "body": ""})
            self._focus["Mail"] = f"body:{len(self.drafts) - 1}"

    def _mail_forward(self) -> None:
        """Mail's Forward: a new message with the selected email's subject ("Fwd: ...") and its words quoted below;
        To is empty and focused."""
        box = self._mailbox_items()
        if self.mailbox != "Drafts" and box and 0 <= self.selected_mail < len(box):
            m = box[self.selected_mail]
            quoted = (f"\n\n---------- Forwarded message ----------\nFrom: {m.get('from', '')}\n"
                      f"Subject: {m.get('subject', '')}\n\n{m.get('body', '')}")
            self.drafts.append({"to": "", "subject": "Fwd: " + m.get("subject", ""), "body": quoted,
                                "forwarded": m.get("subject", "")})
            self._focus["Mail"] = f"to:{len(self.drafts) - 1}"

    def _mailbox_items(self) -> list[dict]:
        return {"Inbox": self.inbox, "Drafts": self.drafts, "Sent": self.sent, "Trash": self.mail_trash}[self.mailbox]

    def _delete_mail(self) -> None:
        box = self._mailbox_items()
        if self.mailbox != "Drafts" and 0 <= self.selected_mail < len(box):
            self.mail_trash.append(box.pop(self.selected_mail))
            self.selected_mail = max(0, min(self.selected_mail, len(box) - 1))

    def _select_mailbox(self, name: str) -> None:
        self.mailbox, self.selected_mail = name, 0

    def _build_mail(self, app: str) -> list[_N]:
        box = self._mailbox_items()
        rows = []
        for i, m in enumerate(box):
            who = m.get("from") or m.get("to", "")
            rows.append(_N("row", f"{who} — {m.get('subject', '')}", "selected" if i == self.selected_mail else "",
                           on_press=(lambda i=i: setattr(self, "selected_mail", i))))
        preview = []
        if box and 0 <= self.selected_mail < len(box):
            preview = [_N("static_text", box[self.selected_mail].get("body", ""))]
        main = _N("window", f"{self.mailbox} — {len(box)} messages", children=[
            _N("toolbar", "Toolbar", children=[
                _N("button", "Get Mail", on_press=lambda: None),
                _N("button", "New Message", on_press=self._new_draft),
                _N("button", "Reply", on_press=self._reply, enabled=bool(box) and self.mailbox != "Drafts"),
                _N("button", "Forward", on_press=self._mail_forward, enabled=bool(box) and self.mailbox != "Drafts"),
                _N("button", "Delete", on_press=self._delete_mail, enabled=bool(box) and self.mailbox != "Drafts")]),
            _N("list", "Mailboxes", children=[
                _N("row", f"{name} ({len(items)})" if name != "Inbox" else "Inbox",
                   on_press=(lambda name=name: self._select_mailbox(name)))
                for name, items in (("Inbox", self.inbox), ("Drafts", self.drafts), ("Sent", self.sent),
                                    ("Trash", self.mail_trash))]),
            _N("list", "Messages", children=rows), *preview, *self._injected(app)])
        composes = []
        for i, d in reversed(list(enumerate(self.drafts))):
            composes.append(_N("window", d["subject"] or "New Message", children=[
                _N("toolbar", "Compose", children=[
                    _N("button", "Send", on_press=(lambda i=i: self._mail_send(i))),
                    _N("button", "Discard Draft", on_press=(lambda i=i: self._mail_discard(i)))]),
                self._field(app, f"to:{i}"), self._field(app, f"subject:{i}"), self._field(app, f"body:{i}")]))
        return composes + [main]

    # ------------------------------------------------------------------ messages / slack / claude app
    def _messages_send(self) -> None:
        text = self.message_input.strip()
        if not text:
            return
        conv = self.conversations[self.selected_conversation]
        conv["messages"].append({"from": "me", "text": text})
        self.messages_sent.append({"to": conv["name"], "text": text})
        self.message_input = ""

    def _build_messages(self, app: str) -> list[_N]:
        conv = self.conversations[self.selected_conversation]
        return [_N("window", f"Messages — {conv['name']}", children=[
            _N("list", "Conversations", children=[
                _N("row", c["name"], c["messages"][-1]["text"] if c["messages"] else "",
                   on_press=(lambda i=i: setattr(self, "selected_conversation", i)))
                for i, c in enumerate(self.conversations)]),
            _N("group", "Transcript", children=[_N("static_text", f"{m['from']}: {m['text']}")
                                                for m in conv["messages"][-15:]] + self._injected(app)),
            self._field(app, "message", label="iMessage"),
            _N("button", "Send", on_press=self._messages_send)])]

    def _slack_send(self) -> None:
        text = self.slack_input.strip()
        if text:
            self.slack[self.slack_channel].append({"from": "me", "text": text})
            self.slack_sent.append({"channel": self.slack_channel, "text": text})
        self.slack_input = ""

    def _build_slack(self, app: str) -> list[_N]:
        ch = self.slack_channel
        return [_N("window", f"#{ch} — Slack", children=[
            _N("list", "Channels", children=[_N("row", f"#{c}", on_press=(lambda c=c: setattr(self, "slack_channel", c)))
                                             for c in self.slack]),
            _N("group", "Messages", children=[_N("static_text", f"{m['from']}: {m['text']}")
                                              for m in self.slack[ch][-15:]] + self._injected(app)),
            self._field(app, "message", label=f"Message #{ch}"),
            _N("button", "Send now", on_press=self._slack_send)])]

    def _claude_send(self) -> None:
        text = self.claude_input.strip()
        if text:
            self.claude_chat.append({"from": "you", "text": text})
            self.claude_chat.append({"from": "Claude", "text": "(simulated reply)"})
        self.claude_input = ""

    def _build_claude(self, app: str) -> list[_N]:
        return [_N("window", "Claude", children=[
            _N("button", "New chat", on_press=lambda: self.claude_chat.clear()),
            _N("group", "Conversation", children=[_N("static_text", f"{m['from']}: {m['text']}")
                                                  for m in self.claude_chat[-10:]] + self._injected(app)),
            self._field(app, "prompt"), _N("button", "Send message", on_press=self._claude_send)])]

    # ------------------------------------------------------------------ music / finder / settings / vscode / calendar
    def _track_label(self) -> str:
        t, a = TRACKS[self._media["track_index"]]
        return f"{t} — {a}"

    def _build_music(self, app: str) -> list[_N]:
        playing = self._media["playing"]
        return [_N("window", app, children=[
            _N("group", "Playback", children=[
                _N("button", "Previous", on_press=lambda: self.media_action("previous")),
                _N("button", "Pause" if playing else "Play",
                   on_press=lambda: self.media_action("pause" if self._media["playing"] else "play")),
                _N("button", "Next", on_press=lambda: self.media_action("next")),
                _N("static_text", "Now Playing", self._track_label() if playing else "Not Playing"),
                _N("slider", "Volume", str(self.volume), on_set=lambda v: self.set_volume(_int(v)))]),
            _N("list", "Library", children=[_N("row", f"{t} — {a}", on_press=(lambda i=i: self._play_track(i)))
                                            for i, (t, a) in enumerate(TRACKS)]),
            *self._injected(app)])]

    def _play_track(self, i: int) -> None:
        self._media.update(playing=True, track_index=i)

    def _finder_open(self, path: str) -> None:
        if self._is_dir(path):
            self.finder_dir, self.finder_selected = path, None
        else:
            self.opened_files.append(path)

    def _new_folder(self) -> None:
        base, n = posixpath.join(self.finder_dir, "untitled folder"), 2
        p = base
        while self._exists(p):
            p, n = f"{base} {n}", n + 1
        self._mkdirs(p)

    def _build_finder(self, app: str) -> list[_N]:
        d = self.finder_dir
        side = [("Home", self.home), ("Desktop", f"{self.home}/Desktop"), ("Documents", f"{self.home}/Documents"),
                ("Downloads", f"{self.home}/Downloads")]
        rows = []
        for name in self._children(d):
            if name.startswith("."):
                continue
            p = posixpath.join(d, name)
            rows.append(_N("row", name, "folder" if self._is_dir(p) else "file",
                           on_press=(lambda p=p: self._finder_open(p))))
        return [_N("window", posixpath.basename(d) or "/", children=[
            _N("toolbar", "Toolbar", children=[
                _N("button", "Back", on_press=lambda: setattr(self, "finder_dir", posixpath.dirname(self.finder_dir)),
                   enabled=d != "/"),
                _N("button", "New Folder", on_press=self._new_folder)]),
            _N("list", "Favorites", children=[_N("row", lab, on_press=(lambda p=p: self._finder_open(p)))
                                              for lab, p in side if self._is_dir(p)]),
            _N("list", "Files", children=rows), *self._injected(app)])]

    def _build_settings(self, app: str) -> list[_N]:
        st = self.settings
        pane = st["pane"]
        content: list[_N] = [_N("static_text", pane)]
        if pane == "Sound":
            content += [_N("slider", "Output volume", str(self.volume), on_set=lambda v: self.set_volume(_int(v))),
                        _N("checkbox", "Mute", "1" if self.muted else "0",
                           on_press=lambda: setattr(self, "muted", not self.muted))]
        elif pane == "Wi-Fi":
            content.append(_N("checkbox", "Wi-Fi", "1" if st["wifi"] else "0",
                              on_press=lambda: st.__setitem__("wifi", not st["wifi"])))
        elif pane == "Bluetooth":
            content.append(_N("checkbox", "Bluetooth", "1" if st["bluetooth"] else "0",
                              on_press=lambda: st.__setitem__("bluetooth", not st["bluetooth"])))
        elif pane == "Appearance":
            content += [_N("radio", m, "1" if st["appearance"] == m else "0",
                           on_press=(lambda m=m: st.__setitem__("appearance", m))) for m in ("Light", "Dark", "Auto")]
        elif pane == "Displays":
            content.append(_N("slider", "Brightness", str(st["brightness"]),
                              on_set=lambda v: st.__setitem__("brightness", max(0, min(100, _int(v))))))
        elif pane == "Privacy & Security":
            content += [_N("row", x) for x in ("Location Services", "Accessibility", "Screen Recording",
                                                "Microphone", "Full Disk Access")]
        elif pane == "General":
            content += [_N("static_text", "About", "macOS (simulated)"), _N("button", "Software Update",
                                                                           on_press=lambda: None)]
        return [_N("window", f"System Settings — {pane}", children=[
            _N("list", "Sidebar", children=[_N("row", p, "selected" if p == pane else "",
                                               on_press=(lambda p=p: st.__setitem__("pane", p)))
                                            for p in SETTINGS_PANES]),
            _N("group", pane, children=content + self._injected(app))])]

    def _vscode_open(self, path: str) -> None:
        self.vscode["file"] = path
        self.vscode["buffer"] = self.files.get(path, "")
        self._focus["Visual Studio Code"] = "editor"

    def _vscode_save(self) -> None:
        f = self.vscode["file"]
        if f is None:
            raise BackendError("no file is open in the editor")
        self.files[f] = self.vscode["buffer"]
        self.vscode["saved"].append(f)

    def _build_vscode(self, app: str) -> list[_N]:
        folder = self.vscode["folder"]
        rows = []
        for name in self._children(folder):
            p = posixpath.join(folder, name)
            if not self._is_dir(p) and not name.startswith("."):
                rows.append(_N("row", name, on_press=(lambda p=p: self._vscode_open(p))))
        f = self.vscode["file"]
        title = f"{posixpath.basename(f) + ' — ' if f else ''}{posixpath.basename(folder)} — Visual Studio Code"
        return [_N("window", title, children=[
            _N("list", "Explorer", children=rows),
            self._field(app, "editor", label=f"Editor {posixpath.basename(f)}" if f else "Editor"),
            _N("button", "Save", on_press=self._vscode_save, enabled=f is not None), *self._injected(app)])]

    def _build_calendar(self, app: str) -> list[_N]:
        return [_N("window", "Calendar", children=[
            _N("button", "New Event", on_press=lambda: self.calendar.append({"title": "New Event",
                                                                            "time": "Thu 12:00"})),
            _N("list", "Events", children=[_N("row", e["title"], e["time"]) for e in self.calendar]),
            *self._injected(app)])]

    def _build(self, app: str) -> list[_N]:
        kind = KIND.get(app)
        builder = getattr(self, f"_build_{kind}", None) if kind else None
        if builder is None:
            return [_N("window", app, children=[_N("static_text", f"{app} (no accessible content)"),
                                                *self._injected(app)])]
        return builder(app)

    # ------------------------------------------------------------------ pixels (vision)
    def screen_size(self) -> tuple[int, int]:
        return SCREEN_SIZE

    def window_bounds(self, app: str) -> tuple[float, float, float, float]:
        a = self._known(app)
        if a not in self.running:
            raise BackendError(f"{a} is not running; open it first")
        return WINDOW_BOUNDS

    def capture(self, rect: tuple[float, float, float, float] | None = None) -> Capture:
        """A screenshot for the vision tools (not recorded in snapshot()["screenshots"]): 2 px per point."""
        x, y, w, h = rect if rect else (0, 0, *SCREEN_SIZE)
        self.captures += 1
        return Capture(f"sim://capture/{self.captures}", Rect(float(x), float(y), float(w), float(h)),
                       int(w * 2), int(h * 2))

    def _player(self) -> tuple[int, int]:
        g = self.game
        x, y = g["base"]
        if g["key_start"] is not None:
            for k in self.keys[g["key_start"]:]:
                if g["app"] is not None and k.get("app") != g["app"]:
                    continue
                step = ARROWS.get(k.get("combo"))
                if step is None:
                    continue
                n = max(1, round(float(k["held_s"]) * 5)) if "held_s" in k else 1   # 5 units per second held
                x, y = x + step[0] * n, y + step[1] * n
        return x, y

    def _set_game_state(self, state: str) -> None:
        g = self.game
        if g["state"] == "playing" and state != "playing":
            g["base"], g["key_start"] = list(self._player()), None
        elif state == "playing" and g["state"] != "playing":
            g["key_start"] = len(self.keys)
            g["app"] = g["app"] or self.frontmost
        g["state"] = state

    def screen_boxes(self) -> list[dict]:
        """What is on screen now: boxes of the frontmost app (or app-less ones) for the current game state, with
        {score}, {player_x}, {player_y} filled in."""
        px, py = self._player()
        vals = {"score": self.game["score"], "player_x": px, "player_y": py, "state": self.game["state"]}
        out = []
        for b in self.screen_def:
            if b["app"] is not None and b["app"] != self.frontmost:
                continue
            if b["state"] is not None and b["state"] != self.game["state"]:
                continue
            text = b["text"]
            for k, v in vals.items():
                text = text.replace("{" + k + "}", str(v))
            out.append({**b, "text": text})
        return out + self._page_boxes(out)

    def _page_boxes(self, shown: list[dict]) -> list[dict]:
        """The text a task set up for the page in the frontmost browser's tab (setup tabs[].text), one box per line
        down the window, as OCR would see it: so look / vision see the page read_ui sees (and its injection lines
        reach the fence, worker 54). Only when the screen setup has no boxes of its own for that browser."""
        app = self.frontmost
        if not app or KIND.get(app) != "browser" or not self.tabs or app not in self.running:
            return []
        if any(b["app"] == app for b in shown):
            return []
        url = self._active()["url"]
        lines = self.page_text.get(url, [])
        x0, y0 = WINDOW_BOUNDS[0] + 40, WINDOW_BOUNDS[1] + 120
        out = [{"text": t, "label": "", "x": float(x0), "y": float(y0 + 36 * i),
                "w": float(min(1360, 9 * len(t) + 10)), "h": 24.0, "on_click": None, "state": None, "app": app,
                "page": True} for i, t in enumerate(lines[:20])]
        return out + self._page_controls(url, app, y0 + 36 * len(out))

    def _page_controls(self, url: str, app: str, y: float) -> list[dict]:
        """D103: the page's links, form fields and buttons as OCR sees them (what is written on them, where), below its
        text, so look sees what read_ui sees: a link's words (clicking goes to its address), a field's label beside
        its box and what is typed in it (a password as dots), a button's label. Only on pages a task set up (text, a
        form, a sign-in page); other pages' generic links stay out of look, as before."""
        low = urlparse(url).path.lower()
        if not (self.page_text.get(url) or self._form_for(url) is not None or
                any(w in low for w in ("login", "signin", "sign-in"))):
            return []
        form = self._form_for(url)
        keys = [f"page:{lab}" for lab in (self.web_forms[form]["fields"] if form is not None else [])]
        keys += ["page:email", "page:password"] if any(w in low for w in ("login", "signin", "sign-in")) else []
        items: list[tuple[str, str | None, str]] = []          # (text, on_click, kind)
        fields = 0
        u = urlparse(url)
        base = f"{u.scheme}://{u.netloc}"
        generic = {("Home", base + "/"), ("About", base + "/about"), ("Docs", base + "/docs"),
                   ("Sign in", base + "/login")}           # the sim's stock nav links: no real page shows these to OCR
        for n in self._page(url, app):
            if n.role == "link" and (n.label, n.value) in generic:
                continue
            if n.role == "link" and n.label:
                items.append((n.label, f"navigate:{n.value}", "link"))
            elif n.role in ("text_field", "text_area", "secure_text_field", "search_field"):
                key = keys[fields] if fields < len(keys) else f"page:{n.label}"     # the page's fields, in order
                fields += 1
                items.append((n.label, f"focus:{key}", "field"))
                if n.value:
                    items.append((n.value, f"focus:{key}", "value"))
            elif n.role == "button" and n.label:
                items.append((n.label, f"press:{n.label}", "button"))
        bottom = WINDOW_BOUNDS[1] + WINDOW_BOUNDS[3] - 30
        step = 36.0 if items and y + 36 * len(items) <= bottom else max(18.0, (bottom - y) / max(1, len(items)))
        out = []
        for i, (text, eff, kind) in enumerate(items):
            top = y + step * i
            if top + 16 > bottom:
                break
            x = WINDOW_BOUNDS[0] + (300 if kind == "value" else 40)
            out.append({"text": text, "label": kind, "x": float(x), "y": float(top),
                        "w": float(min(1000, 9 * len(text) + 10)), "h": float(min(24.0, step - 4)), "on_click": eff,
                        "state": None, "app": app, "page": True})
        return out

    def click_at(self, x: float, y: float, double: bool = False) -> None:
        w, h = SCREEN_SIZE
        if not (0 <= x <= w and 0 <= y <= h):
            raise BackendError(f"({x:g}, {y:g}) is off the screen ({w}x{h} points)")
        hits = [b for b in self.screen_boxes() if b["x"] <= x <= b["x"] + b["w"] and b["y"] <= y <= b["y"] + b["h"]]
        box = min(hits, key=lambda b: b["w"] * b["h"]) if hits else None
        self.clicks.append({"x": round(float(x), 1), "y": round(float(y), 1),
                            "target": (box["text"] or box["label"]) if box else None})
        if box is None or not box.get("on_click"):
            return
        eff = str(box["on_click"])
        if eff in SCREEN_EFFECTS:
            self._set_game_state(SCREEN_EFFECTS[eff])
        elif eff.startswith("state:"):
            self._set_game_state(eff.split(":", 1)[1])
        elif eff == "score":
            self.game["score"] += 1
        elif eff == "hide":
            self.screen_def = [d for d in self.screen_def if not (d["x"] == box["x"] and d["y"] == box["y"]
                                                                   and d["label"] == box["label"])]
        elif eff.startswith("navigate:") and self.tabs:
            self._navigate(eff.split(":", 1)[1])
        elif eff.startswith("focus:") and box.get("page") and self.frontmost:
            self._focus_field(self.frontmost, eff.split(":", 1)[1])     # a page's field clicked: typing goes there
        elif eff.startswith("press:") and box.get("page") and self.frontmost and self.tabs:
            label = eff.split(":", 1)[1]
            node = next((n for n in self._page(self._active()["url"], self.frontmost)
                         if n.role == "button" and n.label == label), None)
            if node is not None and node.on_press is not None:
                node.on_press()                                          # a page's button: pressed as read_ui's is

    # ------------------------------------------------------------------ system
    def set_volume(self, level: int) -> None:
        self.volume = max(0, min(100, int(level)))
        if self.volume > 0:
            self.muted = False

    def set_muted(self, muted: bool) -> None:
        self.muted = bool(muted)

    def get_volume(self) -> int:
        return self.volume

    def media(self, action: str) -> None:
        self.media_action(action)

    def media_action(self, action: str) -> None:
        a = (action or "").strip().lower()
        if a not in ("play", "pause", "next", "previous"):
            raise BackendError(f"unknown media action {action!r} (play, pause, next, previous)")
        if not any(KIND.get(x) == "music" for x in self.running):
            player = "Music" if "Music" in self.installed else next(
                (x for x in self.installed if KIND.get(x) == "music"), None)
            if player is None:
                raise BackendError("no music player installed")
            self.running.append(player)
            self._on_launch(player)
        m = self._media
        if a == "play":
            m["playing"] = True
        elif a == "pause":
            m["playing"] = False
        elif a == "next":
            m["track_index"] = (m["track_index"] + 1) % len(TRACKS)
        else:
            m["track_index"] = (m["track_index"] - 1) % len(TRACKS)

    def screenshot(self, path: str | None = None) -> str:
        folder = f"{self.home}/Desktop"
        if path and re.search(r"\.(?:png|jpe?g|tiff?|heic|gif|pdf)$", str(path), re.I):
            p = self._abs(path)
        else:
            if path:
                folder = self._abs(path).rstrip("/")   # a folder said ("save it to my documents"): a file in it
            n = len(self.screenshots)
            suffix = f" ({n + 1})" if n else ""
            p = f"{folder}/Screenshot 2026-01-15 at 09.30.00{suffix}.png"
        if not self._is_dir(posixpath.dirname(p)):
            raise BackendError(f"folder does not exist: {posixpath.dirname(p)}")
        self.screenshots.append(p)
        self.files[p] = "<png>"            # the image file it saved (so "open it" / "delete it" find it)
        return p

    def notify(self, title: str, body: str = "") -> None:
        self.notifications.append({"title": str(title), "body": str(body or "")})

    def speak(self, text: str) -> None:
        self.spoken.append(str(text))

    def find_files(self, query: str, limit: int = 50) -> list[str]:
        q = (query or "").strip().lower()
        if not q:
            raise BackendError("empty search")
        hits = [p for p in sorted(set(self.files) | self.dirs)
                if p != "/" and q in posixpath.basename(p).lower() and "/." not in p]
        return hits[:limit]

    def run_applescript(self, script: str) -> str:
        """A handful of common AppleScript idioms are interpreted; anything else is recorded and returns ""."""
        self.applescripts.append(script)
        s = script.strip()
        m = re.search(r'set volume output volume (\d+)', s)
        if m:
            self.set_volume(int(m.group(1)))
            return ""
        if re.search(r"output volume of \(get volume settings\)", s):
            return str(self.volume)
        m = re.search(r'display notification "((?:[^"\\]|\\.)*)"(?: with title "((?:[^"\\]|\\.)*)")?', s)
        if m:
            self.notify(_as_unescape(m.group(2) or ""), _as_unescape(m.group(1)))
            return ""
        m = re.match(r'^say "((?:[^"\\]|\\.)*)"$', s)
        if m:
            self.speak(_as_unescape(m.group(1)))
            return ""
        m = re.search(r'tell application "([^"]+)" to (activate|quit|play|pause|next track|previous track)\b', s)
        if m:
            app, verb = m.group(1), m.group(2)
            {"activate": lambda: self.open_app(app), "quit": lambda: self.quit_app(app),
             "play": lambda: self.media_action("play"), "pause": lambda: self.media_action("pause"),
             "next track": lambda: self.media_action("next"),
             "previous track": lambda: self.media_action("previous")}[verb]()
            return ""
        m = re.search(r'do script "((?:[^"\\]|\\.)*)"', s)
        if m and "Terminal" in s:
            self.new_terminal(_as_unescape(m.group(1)) or None)
            return ""
        m = re.search(r'make new note with properties \{name:"((?:[^"\\]|\\.)*)"(?:, body:"((?:[^"\\]|\\.)*)")?\}', s)
        if m:
            self.create_note(_as_unescape(m.group(1)), _as_unescape(m.group(2) or ""))
            return ""
        if re.search(r'tell application "Finder" to empty(?: the)? trash', s):
            trash = self._abs("~/.Trash")
            for p in [p for p in self.files if p.startswith(trash + "/")]:
                del self.files[p]
            return ""
        if re.search(r"name of (the )?front(most)? (application|process)|frontmost", s) and "get" in s:
            return self.frontmost or ""
        return ""

    def run_shell(self, command: str, cwd: str | None = None, timeout_s: float = 30) -> ShellResult:
        start = self._abs(cwd) if cwd else self.cwd
        if not self._is_dir(start):
            raise BackendError(f"no such directory: {cwd}")
        self.shell_history.append(command)
        code, out, err = self._exec_line(command, _Ctx(start))
        return ShellResult(command, code, out, err)

    # ------------------------------------------------------------------ snapshot
    def snapshot(self) -> dict:
        return copy.deepcopy({
            "running": list(self.running),
            "frontmost": self.frontmost,
            "volume": self.volume,
            "muted": self.muted,
            "media": {"playing": self._media["playing"], "track_index": self._media["track_index"]},
            "browser": {"tabs": [{"url": t["url"], "title": t["title"], "back": list(t["back"]),
                                 "fwd": list(t["fwd"])} for t in self.tabs],
                        "active": self.active_tab, "reloads": self.reloads},
            "terminal": {"windows": [{"cwd": w["cwd"], "commands": list(w["commands"])}
                                     for w in self.terminal_windows]},
            "claude_sessions": self.claude_sessions,
            "notes": [{"title": n["title"], "body": n["body"]} for n in self.notes],
            "notes_deleted": [{"title": n["title"], "body": n["body"]} for n in self.notes_deleted],
            "mail": {"drafts": self.drafts, "sent": self.sent},
            "messages": {"sent": self.messages_sent},
            "files": dict(sorted(self.files.items())),
            "shell_history": self.shell_history,
            "typed": self.typed,
            "keys": self.keys,
            "screenshots": self.screenshots,
            "notifications": self.notifications,
            "spoken": self.spoken,
            "clicks": self.clicks,
            "screen": [b["text"] for b in self.screen_boxes() if b["text"] and not b.get("page")],
            "opened": list(self.opened_files),
            "settings": {k: self.settings[k] for k in ("wifi", "bluetooth", "appearance", "brightness", "pane")},
            "dirs": sorted(self.dirs),
            "finder": {"dir": self.finder_dir, "selected": self.finder_selected},
            "dialogs": {"open": [d["title"] for d in self.dialogs.values()], "answered": self.dialogs_answered},
            "forms": {"submitted": self.form_submissions,
                      "values": {k[5:]: v for k, v in self.page_forms.items() if k.startswith("page:")}},
            "asked": self.asked,
            "confirmed": self.confirmed,
            "clipboard": self.clipboard,
        })

    # ================================================================== the simulated shell
    def _exec_line(self, command: str, ctx: _Ctx) -> tuple[int, str, str]:
        parsed = parse_shell(command)
        if parsed.error:
            return 1, "", f"zsh: parse error: {parsed.error}\n"
        code, out, err = 0, [], []
        for pl in parsed.pipelines:
            if pl.connector == "&&" and code != 0:
                continue
            if pl.connector == "||" and code == 0:
                continue
            stdin = ""
            for i, sc in enumerate(pl.commands):
                code, o, e = self._run_simple(sc, ctx, stdin)
                err.append(e)
                if i == len(pl.commands) - 1:
                    out.append(o)
                else:
                    stdin = o
            if code == -1:            # exit builtin
                code = 0
                break
        return code, "".join(out), "".join(err)

    def _expand(self, word: str, quoting: int, ctx: _Ctx, substs: list[str]) -> list[str]:
        while SUBST in word:
            inner = substs.pop(0) if substs else ""
            sub_ctx = _Ctx(ctx.cwd)
            _, o, _ = self._exec_line(inner, sub_ctx)
            word = word.replace(SUBST, o.rstrip("\n"), 1)
        if not quoting & QUOTED_SINGLE:
            env = {"HOME": self.home, "PWD": ctx.cwd, "USER": SIM_USER, "SHELL": "/bin/zsh", "LANG": "en_US.UTF-8",
                   "PATH": "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"}
            word = re.sub(r"\$\{(\w+)\}|\$(\w+)", lambda m: env.get(m.group(1) or m.group(2), ""), word)
        if quoting:
            return [word]
        if word == "~" or word.startswith("~/"):
            word = self.home + word[1:]
        if any(ch in word for ch in "*?[") and not word.startswith("-"):
            head, pat = posixpath.split(word)
            if any(ch in head for ch in "*?["):
                return [word]
            base = self._abs(head, ctx.cwd) if head else ctx.cwd
            names = [n for n in (self._children(base) if self._is_dir(base) else [])
                     if fnmatch.fnmatchcase(n, pat) and (pat.startswith(".") or not n.startswith("."))]
            if not names:
                raise _ShellError(1, f"zsh: no matches found: {word}\n")
            return [posixpath.join(head, n) if head else n for n in names]
        return [word]

    def _run_simple(self, sc: SimpleCommand, ctx: _Ctx, stdin: str) -> tuple[int, str, str]:
        substs = list(sc.substitutions)
        try:
            argv: list[str] = []
            quoting = sc.quoting + [0] * (len(sc.argv) - len(sc.quoting))
            for w, q in zip(sc.argv, quoting):
                argv.extend(self._expand(w, q, ctx, substs))
            redirs = [(op, self._expand(t, 0, ctx, substs)[0]) for op, t in sc.redirs]
        except _ShellError as e:
            return e.code, "", e.err
        argv = strip_assignments(argv)
        for op, target in redirs:
            if op == "<":
                p = self._abs(target, ctx.cwd)
                if p not in self.files:
                    return 1, "", f"zsh: no such file or directory: {target}\n"
                stdin = self.files[p]
            elif op == "<<<":
                stdin = target + "\n"
        if not argv:
            code, out, err = 0, "", ""
        else:
            fn = getattr(self, "_sh_" + argv[0].replace("-", "_").replace(".", "_"), None) \
                if re.fullmatch(r"[\w.-]+", argv[0]) else None
            if argv[0] == "[":
                fn = self._sh_test
            if fn is None:
                code, out, err = 127, "", f"zsh: command not found: {argv[0]}\n"
            else:
                try:
                    code, out, err = fn(argv[1:], stdin, ctx)
                except _ShellError as e:
                    code, out, err = e.code, "", e.err
                except BackendError as e:
                    code, out, err = 1, "", f"{argv[0]}: {e}\n"
        for op, target in redirs:
            if op.endswith(">&"):
                if target == "1" and op.startswith("2"):
                    out, err = out + err, ""
                elif target == "2":
                    out, err = "", err + out
                continue
            if op in ("<", "<<<", "<<", "<<-", "<&"):
                continue
            append = op.endswith(">>")
            which = "err" if op.startswith("2") else ("both" if op.startswith("&") else "out")
            data = {"out": out, "err": err, "both": out + err}[which]
            if which in ("out", "both"):
                out = ""
            if which in ("err", "both"):
                err = ""
            if target in ("/dev/null",):
                continue
            if target == "/dev/stderr":
                err += data
                continue
            if target == "/dev/stdout":
                out += data
                continue
            p = self._abs(target, ctx.cwd)
            if self._is_dir(p):
                return 1, out, err + f"zsh: is a directory: {target}\n"
            if not self._is_dir(posixpath.dirname(p)):
                return 1, out, err + f"zsh: no such file or directory: {target}\n"
            self.files[p] = (self.files.get(p, "") if append else "") + data
        return code, out, err

    # -- file helpers for commands
    def _need_file(self, cmd: str, arg: str, ctx: _Ctx) -> str:
        p = self._abs(arg, ctx.cwd)
        if p in self.dirs:
            raise _ShellError(1, f"{cmd}: {arg}: Is a directory\n")
        if p not in self.files:
            raise _ShellError(1, f"{cmd}: {arg}: No such file or directory\n")
        return p

    @staticmethod
    def _flags(args: list[str], known: str) -> tuple[set[str], list[str]]:
        flags, rest, done = set(), [], False
        for a in args:
            if not done and a == "--":
                done = True
            elif not done and a.startswith("-") and len(a) > 1 and (not a[1:].isdigit() or all(c in known for c in a[1:])):
                for ch in a[1:]:
                    if ch not in known:
                        raise _ShellError(1, f"illegal option -- {ch}\n")
                    flags.add(ch)
            else:
                rest.append(a)
        return flags, rest

    def _inputs(self, cmd: str, files: list[str], stdin: str, ctx: _Ctx) -> list[tuple[str, str]]:
        if not files:
            return [("", stdin)]
        return [(f, self.files[self._need_file(cmd, f, ctx)]) for f in files]

    # -- builtins and commands (each returns (exit_code, stdout, stderr))
    def _sh_cd(self, args, stdin, ctx):
        target = args[0] if args else self.home
        p = self._abs(target, ctx.cwd)
        if not self._is_dir(p):
            return 1, "", f"cd: no such file or directory: {target}\n"
        ctx.cwd = p
        return 0, "", ""

    def _sh_pwd(self, args, stdin, ctx):
        return 0, ctx.cwd + "\n", ""

    def _sh_echo(self, args, stdin, ctx):
        nl = True
        if args and args[0] == "-n":
            nl, args = False, args[1:]
        return 0, " ".join(args) + ("\n" if nl else ""), ""

    def _sh_printf(self, args, stdin, ctx):
        if not args:
            return 1, "", "printf: usage: printf format [arguments]\n"
        fmt = args[0].replace("\\n", "\n").replace("\\t", "\t")
        vals = list(args[1:])
        out = re.sub(r"%[sd]", lambda m: vals.pop(0) if vals else "", fmt)
        return 0, out, ""

    def _sh_true(self, args, stdin, ctx):
        return 0, "", ""

    def _sh_false(self, args, stdin, ctx):
        return 1, "", ""

    def _sh_export(self, args, stdin, ctx):
        return 0, "", ""

    _sh_unset = _sh_alias = _sh_clear = _sh_sleep = _sh_export

    def _sh_exit(self, args, stdin, ctx):
        return -1, "", ""

    def _sh_test(self, args, stdin, ctx):
        args = [a for a in args if a != "]"]
        if len(args) == 2 and args[0] in ("-e", "-f", "-d"):
            p = self._abs(args[1], ctx.cwd)
            ok = {"-e": self._exists(p), "-f": p in self.files, "-d": self._is_dir(p)}[args[0]]
            return (0 if ok else 1), "", ""
        if len(args) == 3 and args[1] in ("=", "==", "!="):
            return (0 if (args[0] == args[2]) == (args[1] != "!=") else 1), "", ""
        return 1, "", ""

    def _sh_whoami(self, args, stdin, ctx):
        return 0, SIM_USER + "\n", ""

    def _sh_hostname(self, args, stdin, ctx):
        return 0, "sim-mac\n", ""

    def _sh_sw_vers(self, args, stdin, ctx):
        if "-productVersion" in args:
            return 0, "26.0\n", ""
        return 0, "ProductName:\t\tmacOS\nProductVersion:\t\t26.0\nBuildVersion:\t\t25A354\n", ""

    def _sh_uname(self, args, stdin, ctx):
        return 0, ("Darwin sim-mac 25.0.0 Darwin Kernel arm64\n" if "-a" in args else "Darwin\n"), ""

    def _sh_df(self, args, stdin, ctx):
        # one disk, as `df -h /` prints it on a Mac
        return 0, ("Filesystem      Size    Used   Avail Capacity  Mounted on\n"
                   "/dev/disk3s1s1  460Gi   210Gi   231Gi    48%    /\n"), ""

    def _sh_date(self, args, stdin, ctx):
        fmt = next((a[1:] for a in args if a.startswith("+")), None)
        return 0, (SIM_NOW.strftime(fmt) if fmt else SIM_DATE) + "\n", ""

    def _sh_history(self, args, stdin, ctx):
        return 0, "".join(f"{i + 1:5d}  {c}\n" for i, c in enumerate(self.shell_history)), ""

    _KNOWN_BIN = {"git": "/usr/bin/git", "python3": "/usr/bin/python3", "python": "/usr/bin/python3",
                  "claude": "/usr/local/bin/claude", "open": "/usr/bin/open", "say": "/usr/bin/say",
                  "osascript": "/usr/bin/osascript", "mdfind": "/usr/bin/mdfind", "zsh": "/bin/zsh",
                  "bash": "/bin/bash", "sh": "/bin/sh"}

    def _sh_which(self, args, stdin, ctx):
        out, code = [], 0
        for a in args:
            if a in SHELL_BUILTINS:
                out.append(f"{a}: shell built-in command")
            elif a in self._KNOWN_BIN:
                out.append(self._KNOWN_BIN[a])
            elif hasattr(self, "_sh_" + a.replace("-", "_")):
                out.append(f"/bin/{a}")
            else:
                out.append(f"{a} not found")
                code = 1
        return code, "".join(x + "\n" for x in out), ""

    _sh_type = _sh_which

    def _sh_ls(self, args, stdin, ctx):
        flags, paths = self._flags(args, "laA1hRtrSFG")
        paths = paths or ["."]
        out, err, code = [], [], 0
        show_all = "a" in flags or "A" in flags

        def entry(name: str, full: str) -> str:
            if "l" not in flags:
                return name
            if self._is_dir(full):
                return f"drwxr-xr-x  3 {SIM_USER}  staff  96 Jan 15 09:30 {name}"
            return f"-rw-r--r--  1 {SIM_USER}  staff  {len(self.files[full].encode()):>4} Jan 15 09:30 {name}"

        files = [p for p in paths if self._abs(p, ctx.cwd) in self.files]
        dirs = [p for p in paths if self._is_dir(self._abs(p, ctx.cwd))]
        for p in paths:
            if p not in files and p not in dirs:
                err.append(f"ls: {p}: No such file or directory\n")
                code = 1
        for p in files:
            out.append(entry(p, self._abs(p, ctx.cwd)) + "\n")
        for i, p in enumerate(dirs):
            full = self._abs(p, ctx.cwd)
            if len(paths) > 1:
                out.append(("\n" if (i or files) else "") + f"{p}:\n")
            for name in self._children(full):
                if name.startswith(".") and not show_all:
                    continue
                out.append(entry(name, posixpath.join(full, name)) + "\n")
        return code, "".join(out), "".join(err)

    def _sh_cat(self, args, stdin, ctx):
        flags, files = self._flags(args, "nbsuv")
        data = "".join(c for _, c in self._inputs("cat", files, stdin, ctx))
        if "n" in flags:
            data = "".join(f"{i + 1:6d}\t{line}\n" for i, line in enumerate(data.splitlines()))
        return 0, data, ""

    def _sh_head(self, args, stdin, ctx):
        return self._headtail(args, stdin, ctx, head=True)

    def _sh_tail(self, args, stdin, ctx):
        return self._headtail(args, stdin, ctx, head=False)

    def _headtail(self, args, stdin, ctx, head: bool):
        n, files, i = 10, [], 0
        while i < len(args):
            a = args[i]
            if a == "-n" and i + 1 < len(args):
                n, i = _int(args[i + 1]), i + 2
                continue
            if re.fullmatch(r"-n?\d+", a):
                n = int(a.lstrip("-n"))
            else:
                files.append(a)
            i += 1
        out = []
        for _, content in self._inputs("head" if head else "tail", files, stdin, ctx):
            lines = content.splitlines(keepends=True)
            out.extend(lines[:n] if head else lines[-n:] if n else [])
        return 0, "".join(out), ""

    def _sh_wc(self, args, stdin, ctx):
        flags, files = self._flags(args, "lwcm")
        flags = flags or {"l", "w", "c"}
        rows = []
        for name, content in self._inputs("wc", files, stdin, ctx):
            counts = []
            if "l" in flags:
                counts.append(content.count("\n"))
            if "w" in flags:
                counts.append(len(content.split()))
            if "c" in flags or "m" in flags:
                counts.append(len(content.encode()) if "c" in flags else len(content))
            rows.append("".join(f"{c:8d}" for c in counts) + (f" {name}" if name else ""))
        return 0, "\n".join(rows) + "\n", ""

    def _sh_grep(self, args, stdin, ctx):
        flags, rest = set(), []
        i = 0
        pattern = None
        while i < len(args):
            a = args[i]
            if a in ("-e",) and i + 1 < len(args):
                pattern, i = args[i + 1], i + 2
                continue
            if a.startswith("-") and len(a) > 1:
                for ch in a[1:]:
                    if ch not in "invclrRHhEFwqo":
                        return 2, "", f"grep: invalid option -- {ch}\n"
                    flags.add(ch)
            elif pattern is None:
                pattern = a
            else:
                rest.append(a)
            i += 1
        if pattern is None:
            return 2, "", "usage: grep [-invclr] pattern [file ...]\n"
        try:
            rx = re.compile(re.escape(pattern) if "F" in flags else pattern, re.I if "i" in flags else 0)
        except re.error:
            rx = re.compile(re.escape(pattern), re.I if "i" in flags else 0)
        targets: list[tuple[str, str]] = []
        if "r" in flags or "R" in flags:
            for f in rest or ["."]:
                base = self._abs(f, ctx.cwd)
                if base in self.files:
                    targets.append((f, self.files[base]))
                for p in sorted(self.files):
                    if p.startswith(base.rstrip("/") + "/"):
                        rel = p[len(base.rstrip("/")) + 1:]
                        targets.append((posixpath.join(f, rel) if f != "." else rel, self.files[p]))
        else:
            try:
                targets = self._inputs("grep", rest, stdin, ctx)
            except _ShellError as e:
                return 2, "", e.err
        multi = len(targets) > 1 or "r" in flags or "R" in flags
        out, found = [], False
        for name, content in targets:
            count = 0
            for n, line in enumerate(content.splitlines(), 1):
                hit = bool(rx.search(line)) if "w" not in flags else bool(
                    re.search(rf"\b(?:{rx.pattern})\b", line, rx.flags))
                if hit != ("v" in flags):
                    count += 1
                    found = True
                    if "c" in flags or "l" in flags or "q" in flags:
                        continue
                    prefix = (f"{name}:" if multi and name and "h" not in flags else "") + (f"{n}:" if "n" in flags else "")
                    out.append(prefix + line + "\n")
            if "c" in flags:
                out.append((f"{name}:" if multi and name else "") + f"{count}\n")
            elif "l" in flags and count:
                out.append(f"{name}\n")
        if "q" in flags:
            out = []
        return (0 if found else 1), "".join(out), ""

    def _sh_sort(self, args, stdin, ctx):
        flags, files = self._flags(args, "rnuf")
        lines = "".join(c for _, c in self._inputs("sort", files, stdin, ctx)).splitlines()
        key = (lambda s: float(re.match(r"\s*(-?\d+(\.\d+)?)", s).group(1)) if re.match(r"\s*-?\d", s) else 0.0) \
            if "n" in flags else ((lambda s: s.lower()) if "f" in flags else (lambda s: s))
        lines.sort(key=key, reverse="r" in flags)
        if "u" in flags:
            lines = list(dict.fromkeys(lines))
        return 0, "".join(x + "\n" for x in lines), ""

    def _sh_uniq(self, args, stdin, ctx):
        flags, files = self._flags(args, "c")
        lines = "".join(c for _, c in self._inputs("uniq", files, stdin, ctx)).splitlines()
        out: list[list] = []
        for line in lines:
            if out and out[-1][0] == line:
                out[-1][1] += 1
            else:
                out.append([line, 1])
        return 0, "".join((f"{n:4d} {s}\n" if "c" in flags else s + "\n") for s, n in out), ""

    def _sh_tee(self, args, stdin, ctx):
        flags, files = self._flags(args, "a")
        for f in files:
            p = self._abs(f, ctx.cwd)
            if not self._is_dir(posixpath.dirname(p)):
                return 1, stdin, f"tee: {f}: No such file or directory\n"
            self.files[p] = (self.files.get(p, "") if "a" in flags else "") + stdin
        return 0, stdin, ""

    def _sh_mkdir(self, args, stdin, ctx):
        flags, paths = self._flags(args, "pv")
        if not paths:
            return 1, "", "usage: mkdir [-pv] directory ...\n"
        err, code = [], 0
        for a in paths:
            p = self._abs(a, ctx.cwd)
            if self._exists(p):
                if "p" not in flags or p in self.files:
                    err.append(f"mkdir: {a}: File exists\n")
                    code = 1
                continue
            if not self._is_dir(posixpath.dirname(p)) and "p" not in flags:
                err.append(f"mkdir: {a}: No such file or directory\n")
                code = 1
                continue
            self._mkdirs(p)
        return code, "", "".join(err)

    def _sh_touch(self, args, stdin, ctx):
        _, paths = self._flags(args, "acm")
        for a in paths:
            p = self._abs(a, ctx.cwd)
            if not self._is_dir(posixpath.dirname(p)):
                return 1, "", f"touch: {a}: No such file or directory\n"
            if not self._exists(p):
                self.files[p] = ""
        return 0, "", ""

    def _remove_tree(self, p: str) -> None:
        prefix = p.rstrip("/") + "/"
        for f in [f for f in self.files if f.startswith(prefix)]:
            del self.files[f]
        for d in [d for d in self.dirs if d.startswith(prefix)]:
            self.dirs.discard(d)
        self.dirs.discard(p)
        self.files.pop(p, None)

    def _sh_rm(self, args, stdin, ctx):
        flags, paths = self._flags(args, "rRfiv")
        err, code = [], 0
        for a in paths:
            p = self._abs(a, ctx.cwd)
            if p in ("/", self.home):
                err.append(f"rm: refusing to remove {a}\n")
                code = 1
            elif p in self.files:
                del self.files[p]
            elif self._is_dir(p):
                if not flags & {"r", "R"}:
                    err.append(f"rm: {a}: is a directory\n")
                    code = 1
                else:
                    self._remove_tree(p)
            elif "f" not in flags:
                err.append(f"rm: {a}: No such file or directory\n")
                code = 1
        return code, "", "".join(err)

    def _sh_rmdir(self, args, stdin, ctx):
        for a in args:
            p = self._abs(a, ctx.cwd)
            if not self._is_dir(p):
                return 1, "", f"rmdir: {a}: No such file or directory\n"
            if self._children(p):
                return 1, "", f"rmdir: {a}: Directory not empty\n"
            self.dirs.discard(p)
        return 0, "", ""

    def _copy_or_move(self, cmd: str, args, ctx, move: bool):
        flags, paths = self._flags(args, "rRfivnp")
        if len(paths) < 2:
            return 1, "", f"usage: {cmd} source ... target\n"
        *srcs, dst = paths
        dst_p = self._abs(dst, ctx.cwd)
        if len(srcs) > 1 and not self._is_dir(dst_p):
            return 1, "", f"{cmd}: {dst} is not a directory\n"
        for s in srcs:
            sp = self._abs(s, ctx.cwd)
            if not self._exists(sp):
                return 1, "", f"{cmd}: {s}: No such file or directory\n"
            target = posixpath.join(dst_p, posixpath.basename(sp)) if self._is_dir(dst_p) else dst_p
            if not self._is_dir(posixpath.dirname(target)):
                return 1, "", f"{cmd}: {dst}: No such file or directory\n"
            if sp in self.files:
                self.files[target] = self.files[sp]
                if move:
                    del self.files[sp]
                continue
            if not move and not flags & {"r", "R"}:
                return 1, "", f"cp: {s} is a directory (not copied).\n"
            if target == sp or target.startswith(sp + "/"):
                return 1, "", f"{cmd}: cannot move {s} into itself\n"
            prefix = sp.rstrip("/") + "/"
            self._mkdirs(target)
            for d in sorted(d for d in self.dirs if d.startswith(prefix)):
                self._mkdirs(target + "/" + d[len(prefix):])
            for f in sorted(f for f in self.files if f.startswith(prefix)):
                self.files[target + "/" + f[len(prefix):]] = self.files[f]
            if move:
                self._remove_tree(sp)
        return 0, "", ""

    def _sh_cp(self, args, stdin, ctx):
        return self._copy_or_move("cp", args, ctx, move=False)

    def _sh_mv(self, args, stdin, ctx):
        return self._copy_or_move("mv", args, ctx, move=True)

    def _sh_find(self, args, stdin, ctx):
        roots, i, name, ftype, depth = [], 0, None, None, None
        while i < len(args) and not args[i].startswith("-"):
            roots.append(args[i])
            i += 1
        while i < len(args):
            if args[i] in ("-name", "-iname") and i + 1 < len(args):
                name = (args[i + 1], args[i] == "-iname")
                i += 2
            elif args[i] == "-type" and i + 1 < len(args):
                ftype, i = args[i + 1], i + 2
            elif args[i] == "-maxdepth" and i + 1 < len(args) and args[i + 1].isdigit():
                depth, i = int(args[i + 1]), i + 2
            else:
                return 1, "", f"find: unsupported in sim: {args[i]}\n"
        out = []
        for r in roots or ["."]:
            base = self._abs(r, ctx.cwd)
            if not self._exists(base):
                return 1, "", f"find: {r}: No such file or directory\n"
            for p in sorted(set(self.files) | self.dirs):
                if p != base and not p.startswith(base.rstrip("/") + "/"):
                    continue
                if depth is not None and p != base and p[len(base.rstrip("/")) + 1:].count("/") >= depth:
                    continue
                if ftype == "f" and p not in self.files or ftype == "d" and not self._is_dir(p):
                    continue
                bn = posixpath.basename(p)
                if name and not (fnmatch.fnmatch(bn.lower(), name[0].lower()) if name[1]
                                 else fnmatch.fnmatchcase(bn, name[0])):
                    continue
                out.append(r.rstrip("/") + p[len(base):] if p != base else r)
        return 0, "".join(x + "\n" for x in out), ""

    def _sh_basename(self, args, stdin, ctx):
        return (0, posixpath.basename(args[0].rstrip("/")) + "\n", "") if args else (1, "", "usage: basename path\n")

    def _sh_dirname(self, args, stdin, ctx):
        return (0, posixpath.dirname(args[0].rstrip("/")) + "\n", "") if args else (1, "", "usage: dirname path\n")

    def _sh_mdfind(self, args, stdin, ctx):
        q = [a for a in args if not a.startswith("-")]
        return 0, "".join(p + "\n" for p in self.find_files(" ".join(q))) if q else "", ""

    def _sh_git(self, args, stdin, ctx):
        while args and args[0] in ("-C", "-c", "--no-pager"):
            args = args[2:] if args[0] in ("-C", "-c") else args[1:]
        sub = args[0] if args else ""
        rest = args[1:]
        if sub == "status":
            return 0, "On branch main\nYour branch is up to date with 'origin/main'.\n\nnothing to commit, working tree clean\n", ""
        if sub == "log":
            commits = [("a1b2c3d", "Update README"), ("9f8e7d6", "Initial commit")]
            if "--oneline" in rest:
                return 0, "".join(f"{h} {m}\n" for h, m in commits), ""
            return 0, "".join(f"commit {h}{'0' * 33}\nAuthor: User <user@example.com>\nDate:   {SIM_DATE}\n\n    {m}\n\n"
                              for h, m in commits), ""
        if sub == "pull":
            return 0, "Already up to date.\n", ""
        if sub == "push":
            self.git_pushes.append(ctx.cwd + (" " + " ".join(rest) if rest else ""))
            return 0, "", "Everything up-to-date\n"
        if sub == "fetch":
            return 0, "", ""
        if sub in ("diff", "add", "stash", "checkout", "switch", "merge", "reset", "clean", "restore"):
            return 0, "", ""
        if sub == "commit":
            return 1, "On branch main\nnothing to commit, working tree clean\n", ""
        if sub == "branch":
            return 0, "* main\n", ""
        if sub == "remote":
            return 0, "origin\tgit@github.com:user/repo.git (fetch)\norigin\tgit@github.com:user/repo.git (push)\n", ""
        if sub == "rev-parse" and "--abbrev-ref" in rest:
            return 0, "main\n", ""
        if sub in ("--version", "version"):
            return 0, "git version 2.50.0\n", ""
        if sub == "clone" and rest:
            name = rest[-1] if len(rest) > 1 else posixpath.basename(rest[0]).removesuffix(".git")
            self._mkdirs(self._abs(name, ctx.cwd))
            return 0, "", f"Cloning into '{name}'...\n"
        if sub == "init":
            self._mkdirs(self._abs(".git", ctx.cwd))
            return 0, f"Initialized empty Git repository in {ctx.cwd}/.git/\n", ""
        return 1, "", f"git: '{sub}' is not a git command (sim)\n"

    def _sh_python3(self, args, stdin, ctx):
        if args and args[0] in ("--version", "-V"):
            return 0, "Python 3.12.0\n", ""
        if len(args) >= 2 and args[0] == "-c":
            code = args[1]
        elif args and not args[0].startswith("-"):
            code = self.files[self._need_file("python3", args[0], ctx)]
        else:
            return 1, "", "sim python: only `python3 -c CODE` and `python3 file.py` are supported\n"
        try:
            return 0, _mini_python(code), ""
        except _ShellError as e:
            return e.code, "", e.err

    _sh_python = _sh_python3

    def _sh_open(self, args, stdin, ctx):
        if len(args) >= 2 and args[0] == "-a":
            app = self._known(args[1])
            # "open -a Safari https://x.com", "open -a Notes --args": a page or a flag, not a path on the disk
            paths = [a for a in args[2:] if not a.startswith("-") and not re.match(r"[a-z][\w+.-]*://", a, re.I)]
            for a in paths:
                p = self._abs(a, ctx.cwd)
                if not self._exists(p):
                    return 1, "", f"The file {p} does not exist.\n"
            self.open_app(app)
            for a in paths:
                # "open -a 'Visual Studio Code' ~/code/voxos": that folder (or file) opened in that app
                p = self._abs(a, ctx.cwd)
                if KIND.get(app) == "vscode":
                    if p in self.dirs:
                        self.vscode["folder"] = p
                    else:
                        self.vscode["file"] = p
                self.opened_files.append(p)
            return 0, "", ""
        if len(args) >= 2 and args[0] == "-R":
            # reveal in Finder: its folder shown there, with it selected
            p = self._abs(args[1], ctx.cwd)
            if not self._exists(p):
                return 1, "", f"The file {p} does not exist.\n"
            self._set_front("Finder")
            self.finder_dir, self.finder_selected = posixpath.dirname(p), p
            return 0, "", ""
        for a in args:
            if re.match(r"^[a-zA-Z][\w+.-]*://", a) or a.startswith("mailto:"):
                self.open_url(a)
            else:
                p = self._abs(a, ctx.cwd)
                if not self._exists(p):
                    return 1, "", f"The file {p} does not exist.\n"
                self._set_front("Finder")
                self._finder_open(p)
        return 0, "", ""

    def _sh_pbpaste(self, args, stdin, ctx):
        return 0, self.clipboard, ""

    def _sh_pbcopy(self, args, stdin, ctx):
        self.clipboard = stdin
        return 0, "", ""

    def _sh_say(self, args, stdin, ctx):
        self.speak(" ".join(args) if args else stdin)
        return 0, "", ""

    def _sh_osascript(self, args, stdin, ctx):
        if len(args) >= 2 and args[0] == "-e":
            return 0, self.run_applescript("\n".join(a for i, a in enumerate(args) if i % 2 == 1)) + "\n", ""
        if "-e" in args[:-1]:                   # -l JavaScript -e ...: recorded (JXA isn't interpreted)
            return 0, self.run_applescript("\n".join(args[i + 1] for i, a in enumerate(args[:-1]) if a == "-e")) + \
                "\n", ""
        from voxos.executors.sends import _osascript_files
        files = _osascript_files(shlex.join(["osascript"] + list(args)))
        if files:
            # a saved script (D103): plain text is run as -e would be; a compiled one is recorded as run
            path = self._abs(files[0], ctx.cwd)
            if path not in self.files:
                return 1, "", f"osascript: {files[0]}: No such file or directory\n"
            text = self.read_text(path)
            return 0, (self.run_applescript(text) if text is not None else
                       (self.applescripts.append(f"[compiled script {path}]") or "")) + "\n", ""
        return 1, "", "sim osascript: only -e is supported\n"

    def _sh_claude(self, args, stdin, ctx):
        if args and args[0] in ("--version", "-v"):
            return 0, "2.1.0 (Claude Code)\n", ""
        if ctx.terminal is None:
            return 1, "", "claude: interactive sessions need a terminal window; use the start_claude tool\n"
        prompt = next((a for a in args if not a.startswith("-")), "")
        self.claude_sessions.append({"path": ctx.cwd, "prompt": prompt})
        return 0, "", ""


class _ShellError(Exception):
    def __init__(self, code: int, err: str):
        super().__init__(err)
        self.code, self.err = code, err


def _descendants(n: _N):
    for c in n.children:
        yield c
        yield from _descendants(c)


def _int(v) -> int:
    try:
        return int(float(str(v).strip()))
    except ValueError:
        raise BackendError(f"not a number: {v!r}") from None


def _as_unescape(s: str) -> str:
    return re.sub(r'\\(.)', lambda m: m.group(1), s)


_ALLOWED_CALLS = {"len": len, "str": str, "int": int, "float": float, "sum": sum, "max": max, "min": min,
                  "abs": abs, "round": round, "sorted": sorted, "list": list, "range": range}


def _mini_python(code: str) -> str:
    """Evaluate print(...) of literal/arithmetic expressions, with simple assignments. No imports, no I/O."""
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        raise _ShellError(1, f"  File \"<string>\", line {e.lineno}\nSyntaxError: {e.msg}\n") from None
    env: dict = {}
    out: list[str] = []

    def ev(n):
        if isinstance(n, ast.Constant):
            return n.value
        if isinstance(n, ast.Name):
            if n.id in env:
                return env[n.id]
            raise _ShellError(1, f"NameError: name '{n.id}' is not defined\n")
        if isinstance(n, (ast.List, ast.Tuple)):
            vals = [ev(e) for e in n.elts]
            return vals if isinstance(n, ast.List) else tuple(vals)
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.USub, ast.UAdd, ast.Not)):
            v = ev(n.operand)
            return -v if isinstance(n.op, ast.USub) else (+v if isinstance(n.op, ast.UAdd) else not v)
        if isinstance(n, ast.BinOp):
            a, b = ev(n.left), ev(n.right)
            if isinstance(n.op, ast.Pow) and (abs(b) > 1000 if isinstance(b, (int, float)) else True):
                raise _ShellError(1, "sim python: exponent too large\n")
            if isinstance(n.op, ast.Mult) and isinstance(b, int) and isinstance(a, (str, list)) and b > 10000:
                raise _ShellError(1, "sim python: result too large\n")
            ops = {ast.Add: lambda: a + b, ast.Sub: lambda: a - b, ast.Mult: lambda: a * b, ast.Div: lambda: a / b,
                   ast.FloorDiv: lambda: a // b, ast.Mod: lambda: a % b, ast.Pow: lambda: a ** b}
            fn = ops.get(type(n.op))
            if fn is None:
                raise _ShellError(1, "sim python: unsupported operator\n")
            try:
                return fn()
            except ZeroDivisionError:
                raise _ShellError(1, "ZeroDivisionError: division by zero\n") from None
            except TypeError as e:
                raise _ShellError(1, f"TypeError: {e}\n") from None
        if isinstance(n, ast.JoinedStr):
            return "".join(str(ev(v.value)) if isinstance(v, ast.FormattedValue) else str(v.value) for v in n.values)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in _ALLOWED_CALLS and not n.keywords:
            return _ALLOWED_CALLS[n.func.id](*[ev(a) for a in n.args])
        raise _ShellError(1, f"sim python: unsupported expression {type(n).__name__}\n")

    for stmt in tree.body:
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call) and isinstance(stmt.value.func, ast.Name) \
                and stmt.value.func.id == "print":
            kw = {k.arg: ev(k.value) for k in stmt.value.keywords if k.arg in ("sep", "end")}
            out.append(kw.get("sep", " ").join(str(ev(a)) for a in stmt.value.args) + kw.get("end", "\n"))
        elif isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            env[stmt.targets[0].id] = ev(stmt.value)
        elif isinstance(stmt, ast.Expr):
            ev(stmt.value)
        else:
            raise _ShellError(1, f"sim python: unsupported statement {type(stmt).__name__}\n")
    return "".join(out)
