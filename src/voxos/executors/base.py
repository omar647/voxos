"""The Backend contract: everything VoxOS can do to a computer. Two implementations:

- MacBackend (executors/mac.py): the real Mac via the Accessibility API (AXUIElement), AppleScript (osascript),
  NSWorkspace, Quartz key events and subprocess.
- SimBackend (executors/sim.py): a deterministic in-memory desktop with fake apps (Terminal, Safari, Notes, Finder,
  Music, Mail, Messages, VS Code, Claude). Every test and the benchmark run against it, so the whole agent is
  testable without touching the real machine.

Both must behave identically at this interface. Methods raise BackendError on failure (never return None silently).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable


class BackendError(RuntimeError):
    pass


@dataclass
class UINode:
    """One element in an app's accessibility tree (AXRole/AXTitle/AXValue). path is a stable id within a snapshot."""
    role: str                 # "button", "text_field", "menu_item", "window", "tab", "link", "static_text", ...
    label: str = ""
    value: str = ""
    path: str = ""            # e.g. "0/2/5"
    enabled: bool = True
    children: list["UINode"] = field(default_factory=list)

    def walk(self):
        yield self
        for c in self.children:
            yield from c.walk()


@dataclass
class ShellResult:
    command: str
    exit_code: int
    stdout: str
    stderr: str


@runtime_checkable
class Backend(Protocol):
    name: str

    # apps and windows
    def running_apps(self) -> list[str]: ...
    def frontmost_app(self) -> str | None: ...
    def open_app(self, name: str) -> None: ...          # launches or focuses; raises BackendError if no such app
    def quit_app(self, name: str) -> None: ...
    def focus_app(self, name: str) -> None: ...
    def installed_apps(self) -> list[str]: ...

    # reading and driving UI
    def ui_tree(self, app: str, max_depth: int = 8) -> UINode: ...
    def press(self, app: str, path: str) -> None: ...   # AXPress the node at path from the latest ui_tree(app)
    def set_value(self, app: str, path: str, value: str) -> None: ...
    def type_text(self, text: str) -> None: ...         # into the focused element of the frontmost app
    def key_combo(self, combo: str) -> None: ...        # "cmd+t", "cmd+shift+4", "return", "escape"

    def hold_keys(self, combo: str, seconds: float) -> None: ...   # press, hold, release (games)

    # pixels (vision): for apps/games whose accessibility tree is empty
    def screen_size(self) -> tuple[int, int]: ...      # main display in points
    def click_at(self, x: float, y: float, double: bool = False) -> None: ...   # points, origin top-left

    # system
    def open_url(self, url: str, browser: str | None = None) -> None: ...
    def close_tab(self, app: str | None = None) -> str: ...   # closes the browser's active tab; returns what closed
    def switch_tab(self, query: str) -> str: ...   # front the tab whose URL is / URL or title matches; returns its URL
    def list_tabs(self) -> list[dict]: ...   # every open tab: {browser, window, index, url, title}
    def run_shell(self, command: str, cwd: str | None = None, timeout_s: float = 30) -> ShellResult: ...
    def run_applescript(self, script: str) -> str: ...
    def set_volume(self, level: int) -> None: ...       # 0..100
    def set_muted(self, muted: bool) -> None: ...
    def get_volume(self) -> int: ...
    def media(self, action: str) -> None: ...           # play | pause | next | previous
    def screenshot(self, path: str | None = None) -> str: ...   # returns file path
    def notify(self, title: str, body: str) -> None: ...
    def send_message(self, to: str, text: str) -> str: ...   # Messages; returns who it went to ("Arsalan (+1…)")
    def speak(self, text: str) -> None: ...             # TTS to the user
