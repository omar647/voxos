"""App-name resolution shared by both backends: "chrome" -> "Google Chrome", "vscode" -> "Visual Studio Code"."""

from __future__ import annotations

ALIASES = {
    "chrome": "Google Chrome", "google chrome": "Google Chrome",
    "vscode": "Visual Studio Code", "vs code": "Visual Studio Code", "code": "Visual Studio Code",
    "visual studio": "Visual Studio Code",
    "settings": "System Settings", "system preferences": "System Settings", "preferences": "System Settings",
    "itunes": "Music", "apple music": "Music",
    "imessage": "Messages", "imessages": "Messages", "texts": "Messages", "sms": "Messages",
    "email": "Mail", "apple mail": "Mail", "mail app": "Mail",
    "files": "Finder", "file browser": "Finder",
    "browser": "Safari", "web browser": "Safari",
    "the terminal": "Terminal", "shell": "Terminal", "console": "Terminal",
    "claude desktop": "Claude", "claude app": "Claude",
    "cal": "Calendar", "ical": "Calendar",
    "iterm": "iTerm", "iterm2": "iTerm",
}


def resolve_app(name: str, installed: list[str] | tuple[str, ...]) -> str | None:
    """Map a spoken/typed app name onto an installed app's exact name, or None."""
    if not isinstance(name, str):
        return None
    q = name.strip()
    if q.lower().endswith(".app"):
        q = q[:-4]
    q = q.strip().lower()
    if not q:
        return None
    by_lower = {a.lower(): a for a in installed}
    if q in by_lower:
        return by_lower[q]
    if q.startswith("the ") and q[4:] in by_lower:
        return by_lower[q[4:]]
    alias = ALIASES.get(q) or ALIASES.get(q.removeprefix("the "))
    if alias and alias.lower() in by_lower:
        return by_lower[alias.lower()]
    prefix = [a for low, a in by_lower.items() if low.startswith(q)]
    if len(prefix) == 1:
        return prefix[0]
    words = [a for low, a in by_lower.items() if q in low.split()]
    if len(words) == 1:
        return words[0]
    return None
