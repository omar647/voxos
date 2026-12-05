"""The real-Mac event source for watch-me mode.

A listen-only Quartz event tap sees mouse-downs and key-downs (it can never block or change them). For each click
the element under the pointer is resolved with AXUIElementCopyElementAtPosition and walked up through AXParent to
the window, giving a role/label chain: that chain is the Locator, so what is recorded is the control, not the pixel.
Typing is not logged key by key: when focus leaves a field (or typing pauses) the field's final AXValue is read
once, and only if the field is not a secure (password) field.

Permissions: Accessibility (AX reads) and Input Monitoring (the event tap), granted to the app running VoxOS.

Everything that touches the OS goes through `AXAdapter`, so the event-to-step logic is unit-tested with fakes.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from voxos.executors.base import UINode
from voxos.executors.mac import AX_ROLES
from voxos.learn.demo import Recorder

TEXT_ROLES = ("text_field", "text_area", "combo_box")
MOD_FLAGS = {"cmd": 1 << 20, "ctrl": 1 << 18, "alt": 1 << 19, "shift": 1 << 17}   # kCGEventFlagMask*
SPECIAL_KEYS = {36: "return", 53: "escape", 48: "tab", 51: "delete", 123: "left", 124: "right", 125: "down",
                126: "up"}


@dataclass
class ElementInfo:
    role: str
    label: str
    value: str
    enabled: bool = True


class AXAdapter:
    """Thin pyobjc wrapper. Tests substitute a fake with the same four methods."""

    def __init__(self):
        import ApplicationServices as AS  # lazy: only on a real Mac
        self.AS = AS
        self.system = AS.AXUIElementCreateSystemWide()

    def _attr(self, el, name):
        err, v = self.AS.AXUIElementCopyAttributeValue(el, name, None)
        return v if err == 0 else None

    def element_at(self, x: float, y: float):
        err, el = self.AS.AXUIElementCopyElementAtPosition(self.system, x, y, None)
        return el if err == 0 else None

    def focused(self):
        return self._attr(self.system, "AXFocusedUIElement")

    def parent(self, el):
        return self._attr(el, "AXParent")

    def info(self, el) -> ElementInfo:
        ax_role = str(self._attr(el, "AXRole") or "AXUnknown")
        sub = str(self._attr(el, "AXSubrole") or "")
        role = "secure_text_field" if sub == "AXSecureTextField" else AX_ROLES.get(ax_role,
                                                                                ax_role.removeprefix("AX").lower())
        label = ""
        for a in ("AXTitle", "AXDescription", "AXPlaceholderValue", "AXHelp"):
            v = self._attr(el, a)
            if v:
                label = str(v)
                break
        value = "" if role == "secure_text_field" else str(self._attr(el, "AXValue") or "")
        enabled = self._attr(el, "AXEnabled")
        return ElementInfo(role, label[:200], value[:2000], True if enabled is None else bool(enabled))


def chain_tree(adapter, el, app: str, max_up: int = 25) -> tuple[UINode, str]:
    """Element -> (a minimal tree from the application down to it, the element's path in that tree)."""
    infos = []
    cur, n = el, 0
    while cur is not None and n < max_up:
        info = adapter.info(cur)
        if info.role == "application":
            break
        infos.append(info)
        cur, n = adapter.parent(cur), n + 1
    infos.reverse()
    root = UINode("application", app, path="")
    node, path = root, ""
    for info in infos:
        path = "0" if not path else f"{path}/0"
        child = UINode(info.role, info.label, info.value, path, info.enabled)
        node.children.append(child)
        node = child
    return root, path


def combo_name(keycode: int, flags: int, char: str) -> str | None:
    """Only shortcuts (a modifier other than shift) and navigation keys are steps; plain typing is not."""
    mods = [m for m in ("cmd", "ctrl", "alt") if flags & MOD_FLAGS[m]]
    if keycode in SPECIAL_KEYS:
        if flags & MOD_FLAGS["shift"]:
            mods.append("shift")
        return "+".join(mods + [SPECIAL_KEYS[keycode]])
    if not mods:
        return None
    if flags & MOD_FLAGS["shift"]:
        mods.append("shift")
    return "+".join(mods + [char.lower()]) if char else None


class LiveRecorder:
    """Feeds a Recorder from real (or fake) OS events. handle_click / handle_key / tick are the testable core;
    start() wires them to a Quartz event tap on a background run loop."""

    def __init__(self, recorder: Recorder, adapter=None, frontmost: Callable[[], str | None] | None = None,
                 clock: Callable[[], float] = time.monotonic, idle_flush_s: float = 1.5):
        self.rec = recorder
        self.ax = adapter if adapter is not None else AXAdapter()
        self.frontmost = frontmost or _frontmost_app
        self.clock, self.idle_flush_s = clock, idle_flush_s
        self._field: tuple[str, Any] | None = None     # (app, element) being typed into
        self._last_key = 0.0
        self._thread: threading.Thread | None = None
        self._loop = None

    # --- core logic -------------------------------------------------------------------------------------------
    def _app(self) -> str | None:
        app = self.frontmost()
        if app:
            self.rec.on_app(app)
        return app

    def flush_field(self) -> None:
        if self._field is None:
            return
        app, el = self._field
        self._field = None
        tree, path = chain_tree(self.ax, el, app)
        leaf = next(n for n in tree.walk() if n.path == path) if path else None
        if leaf is None or leaf.role not in TEXT_ROLES:
            return
        self.rec.on_value(app, tree, path, leaf.value)

    def handle_click(self, x: float, y: float) -> None:
        self.flush_field()
        app = self._app()
        el = self.ax.element_at(x, y)
        if not app or el is None:
            return
        tree, path = chain_tree(self.ax, el, app)
        if not path:
            return
        self.rec.on_press(app, tree, path)

    def handle_key(self, keycode: int, flags: int, char: str) -> None:
        app = self._app()
        if not app:
            return
        combo = combo_name(keycode, flags, char)
        if combo:
            self.flush_field()
            self.rec.on_keys(app, combo)
            return
        el = self.ax.focused()
        if el is None:
            return
        info = self.ax.info(el)
        if info.role == "secure_text_field":
            self.rec.dropped["secure_field"] += 1
            self._field = None
            return
        if self._field is not None and self._field[1] != el:
            self.flush_field()
        self._field = (app, el)
        self._last_key = self.clock()

    def tick(self) -> None:
        """Call periodically: a field is flushed once typing has paused for idle_flush_s."""
        if self._field is not None and self.clock() - self._last_key >= self.idle_flush_s:
            self.flush_field()

    # --- OS wiring ------------------------------------------------------------------------------------------------
    def start(self) -> None:
        import Quartz as Q
        if hasattr(Q, "CGPreflightListenEventAccess") and not Q.CGPreflightListenEventAccess():
            Q.CGRequestListenEventAccess()
            raise PermissionError("watch-me needs Input Monitoring: System Settings > Privacy & Security > "
                                  "Input Monitoring, enable your terminal (or VoxOS), then restart it.")
        mask = Q.CGEventMaskBit(Q.kCGEventLeftMouseDown) | Q.CGEventMaskBit(Q.kCGEventKeyDown)

        def cb(proxy, etype, event, refcon):
            try:
                if etype == Q.kCGEventLeftMouseDown:
                    p = Q.CGEventGetLocation(event)
                    self.handle_click(p.x, p.y)
                elif etype == Q.kCGEventKeyDown:
                    code = Q.CGEventGetIntegerValueField(event, Q.kCGKeyboardEventKeycode)
                    _, chars = Q.CGEventKeyboardGetUnicodeString(event, 4, None, None)
                    self.handle_key(int(code), int(Q.CGEventGetFlags(event)), chars or "")
            except Exception:   # a recorder bug must never break the user's input
                pass
            return event

        tap = Q.CGEventTapCreate(Q.kCGSessionEventTap, Q.kCGHeadInsertEventTap, Q.kCGEventTapOptionListenOnly, mask,
                                 cb, None)
        if tap is None:
            raise PermissionError("could not create the event tap (Input Monitoring not granted?)")

        def run():
            src = Q.CFMachPortCreateRunLoopSource(None, tap, 0)
            self._loop = Q.CFRunLoopGetCurrent()
            Q.CFRunLoopAddSource(self._loop, src, Q.kCFRunLoopCommonModes)
            Q.CGEventTapEnable(tap, True)
            timer = Q.CFRunLoopTimerCreate(None, Q.CFAbsoluteTimeGetCurrent() + 0.5, 0.5, 0, 0,
                                           lambda *a: self.tick(), None)
            Q.CFRunLoopAddTimer(self._loop, timer, Q.kCFRunLoopCommonModes)
            Q.CFRunLoopRun()

        self._thread = threading.Thread(target=run, name="voxos-watch-me", daemon=True)
        self._thread.start()

    def stop(self):
        if self._loop is not None:
            import Quartz as Q
            Q.CFRunLoopStop(self._loop)
        self.flush_field()
        return self.rec.stop()


def _frontmost_app() -> str | None:
    from AppKit import NSWorkspace
    app = NSWorkspace.sharedWorkspace().frontmostApplication()
    return str(app.localizedName()) if app else None
