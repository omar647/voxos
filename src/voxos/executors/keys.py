"""Key combo parsing and the macOS virtual keycode map (ANSI layout, from HIToolbox/Events.h).

parse_combo("Cmd+Shift+4") -> (("shift", "cmd"), "4");  normalize_combo(...) -> "shift+cmd+4".
Shared by MacBackend (to post Quartz events) and SimBackend (to validate and interpret combos identically).
"""

from __future__ import annotations

MOD_ORDER = ("ctrl", "option", "shift", "cmd", "fn")

MODIFIER_ALIASES = {
    "cmd": "cmd", "command": "cmd", "meta": "cmd", "super": "cmd", "win": "cmd", "⌘": "cmd",
    "shift": "shift", "⇧": "shift",
    "ctrl": "ctrl", "control": "ctrl", "ctl": "ctrl", "⌃": "ctrl",
    "option": "option", "opt": "option", "alt": "option", "⌥": "option",
    "fn": "fn",
}

# Quartz CGEventFlags
MOD_FLAGS = {"shift": 1 << 17, "ctrl": 1 << 18, "option": 1 << 19, "cmd": 1 << 20, "fn": 1 << 23}

# Modifier keys' own keycodes (pressed down/up around the main key)
MOD_KEYCODES = {"cmd": 55, "shift": 56, "option": 58, "ctrl": 59, "fn": 63}

KEYCODES: dict[str, int] = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12, "w": 13,
    "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25,
    "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "return": 36,
    "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44, "n": 45, "m": 46, ".": 47,
    "tab": 48, "space": 49, "`": 50, "delete": 51, "escape": 53, "capslock": 57,
    "f17": 64, "volumeup": 72, "volumedown": 73, "mute": 74, "f18": 79, "f19": 80, "f20": 90,
    "f5": 96, "f6": 97, "f7": 98, "f3": 99, "f8": 100, "f9": 101, "f11": 103, "f13": 105, "f16": 106,
    "f14": 107, "f10": 109, "f12": 111, "f15": 113, "help": 114, "home": 115, "pageup": 116,
    "forwarddelete": 117, "f4": 118, "end": 119, "f2": 120, "pagedown": 121, "f1": 122,
    "left": 123, "right": 124, "down": 125, "up": 126,
    "keypadenter": 76,
}

KEY_ALIASES = {
    "enter": "return", "ret": "return", "newline": "return", "esc": "escape", "backspace": "delete",
    "bksp": "delete", "del": "forwarddelete", "forward_delete": "forwarddelete", "fwddelete": "forwarddelete",
    "spacebar": "space", " ": "space", "arrowleft": "left", "arrowright": "right", "arrowup": "up",
    "arrowdown": "down", "leftarrow": "left", "rightarrow": "right", "uparrow": "up", "downarrow": "down",
    "pgup": "pageup", "pgdn": "pagedown", "page_up": "pageup", "page_down": "pagedown",
    "minus": "-", "dash": "-", "hyphen": "-", "equal": "=", "equals": "=", "comma": ",", "period": ".",
    "dot": ".", "slash": "/", "backslash": "\\", "semicolon": ";", "quote": "'", "apostrophe": "'",
    "backtick": "`", "grave": "`", "leftbracket": "[", "rightbracket": "]", "lbracket": "[", "rbracket": "]",
    "caps": "capslock", "caps_lock": "capslock", "volume_up": "volumeup", "volume_down": "volumedown",
}

# characters that need shift on a US layout -> (shifted-from key)
SHIFTED = {"+": "=", "_": "-", "!": "1", "@": "2", "#": "3", "$": "4", "%": "5", "^": "6", "&": "7", "*": "8",
           "(": "9", ")": "0", "{": "[", "}": "]", "|": "\\", ":": ";", '"': "'", "<": ",", ">": ".", "?": "/",
           "~": "`"}


class KeyComboError(ValueError):
    pass


def parse_combo(combo: str) -> tuple[tuple[str, ...], str]:
    """Return (modifiers in canonical order, key). Raises KeyComboError for unknown keys."""
    if not isinstance(combo, str) or not combo.strip():
        raise KeyComboError("empty key combo")
    raw = combo.strip()
    if raw == "+":
        parts = ["+"]
    elif raw.endswith("++"):
        parts = raw[:-2].split("+") + ["+"]
    else:
        parts = raw.split("+")
    parts = [p.strip() for p in parts]
    if any(p == "" for p in parts):
        raise KeyComboError(f"malformed key combo {combo!r}")
    mods: set[str] = set()
    key: str | None = None
    for idx, part in enumerate(parts):
        low = part.lower()
        is_last = idx == len(parts) - 1
        if low in MODIFIER_ALIASES and not is_last:
            mods.add(MODIFIER_ALIASES[low])
            continue
        if not is_last:
            raise KeyComboError(f"{part!r} is not a modifier (in {combo!r})")
        if low in MODIFIER_ALIASES:            # a bare modifier, e.g. "shift"
            key = MODIFIER_ALIASES[low]
            continue
        low = KEY_ALIASES.get(low, low)
        if low in SHIFTED:
            mods.add("shift")
            low = SHIFTED[low]
        if low not in KEYCODES:
            raise KeyComboError(f"unknown key {part!r} (in {combo!r})")
        key = low
    assert key is not None
    return tuple(m for m in MOD_ORDER if m in mods), key


def normalize_combo(combo: str) -> str:
    mods, key = parse_combo(combo)
    return "+".join(mods + (key,))


def keycode(key: str) -> int:
    if key in MOD_KEYCODES:
        return MOD_KEYCODES[key]
    return KEYCODES[key]


def flags_for(mods: tuple[str, ...]) -> int:
    f = 0
    for m in mods:
        f |= MOD_FLAGS[m]
    return f
