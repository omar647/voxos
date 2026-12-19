"""What each tool is allowed to do, declared: least privilege made explicit (docs/SECURITY.md, Permission boundaries).

    READ      observes only (the screen, the running apps, files found, a question to the user)
    LOCAL     changes state on this Mac (apps, windows, notes, settings, typing, clicks, files through the UI)
    EXTERNAL  reaches outside this Mac (a message, a web page or search: what is in the address leaves the Mac)
    CODE      runs code (a shell command, a terminal, a Claude session, AppleScript)

`capability(action, egress)` is the tool's capability, raised to EXTERNAL for a shell command the classifier sees
sending data over the network. SafetyPolicy enforces the granted set at the single choke point
(ToolRegistry.execute -> SafetyPolicy.decide): a tool whose capability isn't granted is blocked. Every tool in
core/tools.py must be listed here (tests/test_security_permissions.py).
"""

from __future__ import annotations

import enum

from voxos.core.types import Action


class Capability(str, enum.Enum):
    READ = "read"
    LOCAL = "local"
    EXTERNAL = "external"
    CODE = "code"


ALL = frozenset(Capability)

TOOL_CAPABILITY: dict[str, Capability] = {
    # observes only
    "list_apps": Capability.READ, "read_ui": Capability.READ, "look": Capability.READ,
    "find_files": Capability.READ, "ask_user": Capability.READ, "say": Capability.READ, "wait": Capability.READ,
    "done": Capability.READ,
    # changes this Mac
    "open_app": Capability.LOCAL, "quit_app": Capability.LOCAL, "focus_app": Capability.LOCAL,
    "click": Capability.LOCAL, "set_field": Capability.LOCAL, "fill_form": Capability.LOCAL,
    "set_toggle": Capability.LOCAL, "type_text": Capability.LOCAL, "press_keys": Capability.LOCAL,
    "hold_keys": Capability.LOCAL, "click_text": Capability.LOCAL, "click_at": Capability.LOCAL,
    "switch_tab": Capability.LOCAL, "close_tab": Capability.LOCAL, "browser_nav": Capability.LOCAL,
    "set_volume": Capability.LOCAL, "media": Capability.LOCAL, "screenshot": Capability.LOCAL,
    "create_note": Capability.LOCAL, "add_to_note": Capability.LOCAL, "replace_in_note": Capability.LOCAL,
    "restore_note": Capability.LOCAL, "rename_note": Capability.LOCAL, "show_email": Capability.LOCAL,
    "open_file": Capability.LOCAL, "notify": Capability.LOCAL,
    # reaches outside the Mac
    "send_message": Capability.EXTERNAL, "open_url": Capability.EXTERNAL, "web_search": Capability.EXTERNAL,
    # runs code
    "run_shell": Capability.CODE, "new_terminal": Capability.CODE, "start_claude": Capability.CODE,
    "applescript": Capability.CODE,
}

_SHELL_TOOLS = ("run_shell", "new_terminal")


def capability(action: Action, egress: bool = False) -> Capability | None:
    """The capability this action uses (None: a tool nobody declared, which the policy blocks)."""
    cap = TOOL_CAPABILITY.get(action.tool)
    if cap is Capability.CODE and egress and action.tool in _SHELL_TOOLS:
        return Capability.EXTERNAL
    return cap


def needed(action: Action, egress: bool = False) -> frozenset[Capability]:
    """Every capability the action needs: a shell command that sends data needs CODE and EXTERNAL; a Shortcut run by
    its shortcuts:// address (it can do anything) needs EXTERNAL and CODE (D101)."""
    cap = TOOL_CAPABILITY.get(action.tool)
    if cap is None:
        return frozenset()
    if action.tool == "open_url":
        from voxos.executors.safety import url_sends
        if url_sends(str((action.args or {}).get("url") or "")) == "a Shortcut":
            return frozenset({Capability.EXTERNAL, Capability.CODE})
    if cap is Capability.CODE and egress and action.tool in _SHELL_TOOLS:
        return frozenset({Capability.CODE, Capability.EXTERNAL})
    return frozenset({cap})


def parse(spec: str | None) -> frozenset[Capability]:
    """'read,local' -> {READ, LOCAL}; None / '' / 'all' -> every capability. READ is always granted."""
    if not spec or spec.strip().lower() == "all":
        return ALL
    out = {Capability.READ}
    for part in spec.split(","):
        p = part.strip().lower()
        if p:
            out.add(Capability(p))
    return frozenset(out)
