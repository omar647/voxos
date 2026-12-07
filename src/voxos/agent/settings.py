"""System Settings switches, said the way people say them: "turn off wi-fi", "turn wi-fi and bluetooth off",
"enable bluetooth", "switch to dark mode", "in system settings turn off wi-fi and bluetooth and switch to dark mode".

Each one is set_toggle: the switch is read and pressed only if it isn't that way already, after its pane in the
sidebar is opened (the registry does that). Live, the rules read "turn off wi-fi" as quitting an app called Wi-fi.
The names are the settings every Mac has, with their System Settings pane and the switch's label in it; any other
"turn off X in system settings" is the switch labelled X.
"""

from __future__ import annotations

import re

from voxos.core.types import Action

APP = "System Settings"
# spoken name -> (switch label, pane in the sidebar)
SETTINGS = {"wi-fi": ("Wi-Fi", "Wi-Fi"), "wifi": ("Wi-Fi", "Wi-Fi"), "wi fi": ("Wi-Fi", "Wi-Fi"),
            "bluetooth": ("Bluetooth", "Bluetooth"), "blue tooth": ("Bluetooth", "Bluetooth")}
MODES = {"dark": "Dark", "light": "Light", "auto": "Auto", "automatic": "Auto"}

_IN = re.compile(r"^(?:in|on|open)\s+(?:the\s+)?(?:system\s+settings|system\s+preferences|settings)(?:\s+app)?"
                 r"\s*(?:,\s*|\s+and\s+(?:then\s+)?|\s+then\s+|\s+)", re.I)
_LEAD = re.compile(r"^(?:(?:ok(?:ay)?|now|so|and|then|please|can you|could you|just)[\s,]+)+", re.I)
_TAIL_IN = re.compile(r"\s+(?:in|on)\s+(?:the\s+)?(?:system\s+settings|system\s+preferences|settings)$", re.I)
_SWITCH = re.compile(r"^(?:(?P<v1>turn|switch|toggle|flip|set)\s+(?P<s1>on|off)\s+(?P<x1>.+)|"
                     r"(?:turn|switch|flip|set)\s+(?P<x2>.+?)\s+(?P<s2>on|off)|"
                     r"(?P<v3>enable|disable|activate|deactivate)\s+(?P<x3>.+))$", re.I)
_MODE = re.compile(r"^(?:switch|change|go|set\s+(?:it|the\s+(?:appearance|theme|mac))|move|put\s+it)\s+(?:over\s+)?"
                   r"(?:back\s+)?to\s+(?P<m1>dark|light|auto(?:matic)?)\s+mode|"
                   r"^(?:turn\s+on|enable|use|activate)\s+(?P<m2>dark|light)\s+mode|"
                   r"^(?:make\s+it|go)\s+(?P<m3>dark|light)$", re.I)
_SPLIT = re.compile(r"\s*(?:,\s*(?:and\s+)?(?:then\s+)?|\s+and\s+(?:then\s+)?|\s+then\s+)\s*", re.I)


def _one(part: str, named_app: bool) -> list[Action] | None:
    t = _TAIL_IN.sub("", _LEAD.sub("", part.strip(" ,.!?")))
    if _TAIL_IN.search(part.strip(" ,.!?")):
        named_app = True
    m = _MODE.match(t)
    if m:
        mode = MODES[(m.group("m1") or m.group("m2") or m.group("m3")).lower()]
        return [Action("set_toggle", {"app": APP, "label": mode, "on": True, "section": "Appearance"},
                       why=part.strip())]
    m = _SWITCH.match(t)
    if not m:
        return None
    state = (m.group("s1") or m.group("s2") or "").lower()
    on = state == "on" if state else m.group("v3").lower() in ("enable", "activate")
    things = m.group("x1") or m.group("x2") or m.group("x3")
    names = [re.sub(r"^(?:the|my)\s+", "", n.strip(), flags=re.I) for n in re.split(r"\s*,\s*|\s+and\s+", things)
             if n.strip()]
    out = []
    for n in names:
        low = n.lower()
        if low in SETTINGS:
            label, pane = SETTINGS[low]
            out.append(Action("set_toggle", {"app": APP, "label": label, "on": on, "section": pane},
                              why=part.strip()))
        elif low.endswith(" mode") and low[:-5] in MODES and on:
            out.append(Action("set_toggle", {"app": APP, "label": MODES[low[:-5]], "on": True,
                                             "section": "Appearance"}, why=part.strip()))
        elif named_app and re.fullmatch(r"[\w][\w &'-]{0,40}", n) and not re.search(
                r"\b(?:turn|switch|set|enable|disable|to|on|off|open|go|it|this|that|them)\b", n, re.I):
            out.append(Action("set_toggle", {"app": APP, "label": n, "on": on}, why=part.strip()))
        else:
            return None                  # "turn off the lights", "turn the volume up": not a setting here
    return out or None


def settings_steps(text: str) -> list[Action] | None:
    """set_toggle steps for a request (or a clause) that only turns System Settings switches, or None."""
    t = _LEAD.sub("", (text or "").strip())
    named = bool(_IN.match(t))
    t = _IN.sub("", t)
    acts: list[Action] = []
    state: str | None = None
    for part in _SPLIT.split(t):
        if not part.strip():
            continue
        one = _one(part, named)
        if one is None and state is not None:
            one = _one(f"turn {state} {part}", named)     # "turn off wi-fi and bluetooth": bluetooth off too
        if one is None:
            return None
        last = one[-1].args
        state = ("on" if last.get("on") else "off") if last.get("section") != "Appearance" else None
        acts += one
    if not acts:
        return None
    return [Action("open_app", {"name": APP}, why=text.strip()), Action("wait", {"seconds": 1.0}, why="let it open")] \
        + acts
