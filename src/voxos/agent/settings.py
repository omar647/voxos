"""System Settings switches, said the way people say them: "turn off wi-fi", "turn wi-fi and bluetooth off",
"enable bluetooth", "switch to dark mode", "in system settings turn off wi-fi and bluetooth and switch to dark mode".

Each one is set_toggle: the switch is read and pressed only if it isn't that way already, after its pane in the
sidebar is opened (the registry does that). Live, the rules read "turn off wi-fi" as quitting an app called Wi-fi.
The names are the settings every Mac has, with their System Settings pane and the switch's label in it; any other
"turn off X in system settings" is the switch labelled X.
"""

from __future__ import annotations

import re

from voxos.nlu.normalize import words_to_int

from voxos.core.types import Action

APP = "System Settings"
# spoken name -> (switch label, pane in the sidebar)
SETTINGS = {"wi-fi": ("Wi-Fi", "Wi-Fi"), "wifi": ("Wi-Fi", "Wi-Fi"), "wi fi": ("Wi-Fi", "Wi-Fi"),
            "the internet": ("Wi-Fi", "Wi-Fi"), "wireless": ("Wi-Fi", "Wi-Fi"),
            "bluetooth": ("Bluetooth", "Bluetooth"), "blue tooth": ("Bluetooth", "Bluetooth"),
            "bt": ("Bluetooth", "Bluetooth"), "blutooth": ("Bluetooth", "Bluetooth"),
            "bluetoth": ("Bluetooth", "Bluetooth"), "blootooth": ("Bluetooth", "Bluetooth")}
MODES = {"dark": "Dark", "light": "Light", "auto": "Auto", "automatic": "Auto"}

_IN = re.compile(r"^(?:in|on|open)\s+(?:the\s+)?(?:system\s+settings|system\s+preferences|settings)(?:\s+app)?"
                 r"\s*(?:,\s*|\s+and\s+(?:then\s+)?|\s+then\s+|\s+)", re.I)
_LEAD = re.compile(r"^(?:(?:ok(?:ay)?|now|so|and|then|please|can you|could you|would you(?: please)?|will you|just|"
                   r"actually|hey|yo|uh|um|oh|sorry|can i get|could i get|i want|i'd like|give me|(?:can|could|would) ya)[\s,]+)+", re.I)
# said after the request: "switch off bluetooth please", "turn bluetooth on again", "... airplane mode basically"
# (a word said to the listener: "..., mate", "... for me buddy")
_TRAIL = re.compile(r"(?:[\s,]+(?:please|pls|thanks|thank you|thx|for me|again|now|basically|real quick|too|as well|also|"
                    r"mate|buddy|bud|dude|pal|bro|my friend|"
                    r"airplane mode(?: basically)?|(?:from|in|on|using|via|through)\s+(?:the\s+)?(?:menu\s*bar|"
                    r"control\s+cent(?:er|re))))+$", re.I)
# "turn off the wifi but leave bluetooth alone": the part that is left as it is isn't a step
_KEEP = re.compile(r"[\s,]+(?:but\s+)?(?:leave|keep)\s+(?:the\s+|my\s+)?[\w -]+?\s+(?:alone|as it is|on|be)$", re.I)
_TAIL_IN = re.compile(r"\s+(?:in|on)\s+(?:the\s+)?(?:system\s+settings|system\s+preferences|settings)$", re.I)
_SWITCH = re.compile(r"^(?:(?P<v1>turn|switch|toggle|flip|set|shut|pop|flick)\s+(?P<s1>on|off)\s+(?P<x1>.+)|"
                     r"(?:turn|switch|flip|set|shut|pop|flick|put|stick)\s+(?P<x2>.+?)\s+(?P<s2>on|off)|"
                     r"(?P<v3>enable|disable|activate|deactivate|kill|cut)\s+(?P<x3>.+)|"
                     r"(?P<x4>[\w -]+?)\s+(?:both\s+)?(?P<s4>on|off))$", re.I)
_MODE = re.compile(r"^(?:switch|change|go|set\s+(?:it|the\s+(?:appearance|theme|mac))|move|put\s+it)\s+(?:over\s+)?"
                   r"(?:back\s+)?to\s+(?:the\s+)?(?P<m1>dark|light|auto(?:matic)?)\s+(?:mode|theme|appearance)|"
                   r"^(?:turn\s+on|enable|use|activate|put\s+on|switch\s+on|do|go|go\s+with|give\s+me|i\s+want|"
                   r"let'?s\s+(?:do|go\s+with|use|have|try|switch\s+to|go)|i'?d\s+like)\s+(?:the\s+)?"
                   r"(?P<m2>dark|light)\s+(?:mode|theme)|"
                   r"^(?:make\s+it|go)\s+(?P<m3>dark|light)$|"
                   r"^(?:put|set|switch|change)\s+(?:it|the\s+(?:mac|computer|screen|laptop)|my\s+(?:mac|computer|screen|laptop))"
                   r"\s+(?:in|into|to)\s+(?:the\s+)?(?P<m4>dark|light)\s+(?:mode|theme)|"
                   r"^(?:the\s+)?(?P<m5>dark|light)\s+(?:mode|theme)(?:\s+on)?$", re.I)
# the screen's brightness (System Settings > Displays): a level, all the way, or a step said as "dim" / "brighter"
_BRIGHT_SET = re.compile(r"^(?:(?:set|put|change|make|turn)\s+)?(?:the\s+|my\s+)?(?:screen(?:'s)?\s+|display\s+)?brightness"
                         r"(?:\s+(?:to|at|up to|down to))?\s+(?P<n>\d{1,3})\s*(?:percent|%)?$|"
                         r"^(?:set|put|turn|change)\s+(?:the\s+|my\s+)?(?:screen|display)\s+(?:brightness\s+)?(?:to|at)\s+"
                         r"(?P<m>\d{1,3})\s*(?:percent|%)?$|"
                         # "lower the brightness to 30", "dim the screen to 20", "bump the brightness up to 70": a level
                         r"^(?:lower|raise|increase|decrease|reduce|drop|bump|bring|dim|darken|brighten|crank|knock|turn|"
                         r"put|set|change|adjust)\s+(?:the\s+|my\s+)?(?:screen(?:'s)?\s+|display(?:'s)?\s+)?"
                         r"(?:brightness|screen|display)(?:\s+(?:up|down|back))?\s+(?:to|at)\s+(?P<k>\d{1,3})\s*"
                         r"(?:percent|%)?$", re.I)
_BRIGHT_ALL = re.compile(r"^(?:turn|put|set|crank|bring|make)?\s*(?:the\s+)?(?:screen\s+)?brightness\s+(?:(?:all\s+the\s+way\s+|"
                         r"right\s+)(?P<d>up|down)|(?P<d3>up|down)\s+all\s+the\s+way)$|"
                         r"^(?:turn|put|set|crank|bring)\s+(?:the\s+)?(?:screen\s+)?brightness\s+(?:all\s+the\s+way\s+)"
                         r"(?P<e>up|down)$|^(?:max|full|maximum)\s+brightness$|^(?P<z>min|minimum|lowest|zero)\s+brightness$",
                         re.I)
_DIM = re.compile(r"^(?:dim|darken)\s+(?:the\s+|my\s+)?(?:screen|display|brightness)(?P<bit>\s+(?:a\s+(?:little\s+)?bit|a\s+little|"
                  r"slightly|a\s+tad))?$|^(?:turn|bring)\s+(?:the\s+)?(?:screen\s+)?brightness\s+down(?P<bit2>\s+a\s+(?:little\s+)?bit)?$|"
                  r"^(?:you\s+)?(?:make\s+)?(?:the\s+)?(?:screen|display)\s+(?:a\s+(?:little\s+)?bit\s+)?(?:darker|dimmer|"
                  r"more\s+dark|more\s+dim|less\s+bright)$|"
                  r"^lower\s+(?:the\s+)?(?:screen\s+)?brightness$|^(?:the\s+)?(?:screen\s+)?brightness\s+down$|"
                  r"^(?:(?:it's|it\s+is|its)\s+)?(?:the\s+|my\s+)?(?:screen|display)(?:'s|\s+is|s)\s+(?:(?:way|a\s+bit|kind\s+of|kinda|really|so)\s+)?"
                  r"too\s+bright$|^(?:the\s+)?screen\s+is\s+(?:blinding|hurting\s+my\s+eyes)$|"
                  # "the screen is so bright" (said as a complaint: "so", "really", "way too")
                  r"^(?:(?:it's|it\s+is|its)\s+)?(?:the\s+|my\s+|this\s+)?(?:screen|display)(?:'s|\s+is|s)\s+(?:so|really|super|"
                  r"insanely|crazy|ridiculously|painfully)\s+bright$", re.I)
_BRIGHTER = re.compile(r"^(?:you\s+)?(?:make|turn)\s+(?:the\s+|my\s+)?(?:screen|display)\s+(?:a\s+(?:little\s+)?bit\s+)?"
                       r"(?:brighter|more\s+bright|less\s+dark)|"
                       r"^(?:brighten|light up)\s+(?:the\s+|my\s+)?(?:screen|display)|"
                       r"^(?:turn|bring)\s+(?:the\s+)?(?:screen\s+)?brightness\s+up|^(?:the\s+)?(?:screen\s+)?brightness\s+up$|^(?:raise|increase)\s+(?:the\s+)?(?:screen\s+)?brightness|"
                       r"\b(?:can't|cannot|can barely|hard to|barely)\s+see\s+(?:the|my)\s+screen\b|"
                       r"^(?:(?:it's|it\s+is|its)\s+)?(?:the\s+|my\s+)?(?:screen|display)(?:'s|\s+is|s)\s+(?:(?:way|a\s+bit|kind\s+of|kinda|really|so)\s+)?"
                       r"(?:too\s+)?(?:dark|dim)$", re.I)
# a pane said by name ("open the sound settings", "show me the wi-fi settings", "go to bluetooth in system settings",
# "in system settings open the battery pane"): spoken name -> the pane's row in the sidebar
PANES = {"wi-fi": "Wi-Fi", "wifi": "Wi-Fi", "wi fi": "Wi-Fi", "wireless": "Wi-Fi", "bluetooth": "Bluetooth",
         "network": "Network", "networking": "Network", "notification": "Notifications", "notifications": "Notifications",
         "sound": "Sound", "sounds": "Sound", "audio": "Sound", "general": "General", "appearance": "Appearance",
         "privacy": "Privacy & Security", "security": "Privacy & Security", "privacy and security": "Privacy & Security",
         "privacy & security": "Privacy & Security", "security and privacy": "Privacy & Security",
         "display": "Displays", "displays": "Displays", "monitor": "Displays", "screen": "Displays",
         "battery": "Battery", "power": "Battery", "keyboard": "Keyboard", "trackpad": "Trackpad", "mouse": "Mouse",
         "focus": "Focus", "control center": "Control Center", "control centre": "Control Center",
         "desktop and dock": "Desktop & Dock", "dock": "Desktop & Dock", "lock screen": "Lock Screen",
         "users and groups": "Users & Groups", "passwords": "Passwords", "accessibility": "Accessibility",
         "screen time": "Screen Time", "siri": "Siri", "wallpaper": "Wallpaper", "printers": "Printers & Scanners",
         "printers and scanners": "Printers & Scanners", "time machine": "General", "software update": "General",
         "date and time": "General", "storage": "General", "sharing": "General", "login items": "General"}
_PANE = re.compile(r"^(?:(?:in|on)\s+(?:the\s+)?(?:system\s+settings|system\s+preferences|settings)\s*,?\s*)?"
                   r"(?:open(?:\s+up)?|show(?:\s+me)?|go\s+to|take\s+me\s+to|bring\s+up|pull\s+up|get\s+me\s+to|jump\s+to|"
                   r"switch\s+to|click(?:\s+on)?)\s+(?:the\s+|my\s+)?(?P<p>[\w&' -]+?)"
                   r"(?:\s+(?P<k>settings|preferences|prefs|pane|section|page|panel|tab)|\s+(?:in|on)\s+(?:the\s+)?"
                   r"(?P<k2>system\s+settings|system\s+preferences|settings)(?:\s+app)?)$", re.I)


# "change my wallpaper" with no picture said (D77): the Wallpaper pane, where the user picks one (it searched files
# for "wallpaper", found none, and ran a script setting a picture that isn't there)
_WALLPAPER = re.compile(r"^(?:change|set|switch|update|swap|pick|choose|replace)\s+(?:out\s+)?(?:the\s+|my\s+)?"
                        r"(?:(?:desktop|screen|mac)\s+)?(?:wallpaper|background(?:\s+(?:image|picture|photo))?|"
                        r"desktop\s+(?:picture|image|photo))$", re.I)


def pane_steps(text: str) -> list[Action] | None:
    """'open the sound settings', 'go to bluetooth in system settings': System Settings opened at that pane."""
    t = _TRAIL.sub("", _LEAD.sub("", (text or "").strip(" ,.!?"))).strip(" ,.!?")
    if _WALLPAPER.match(t):
        why = (text or "").strip()
        return [Action("open_app", {"name": APP}, why=why), Action("wait", {"seconds": 1.0}, why="let it open"),
                Action("click", {"app": APP, "path": "Wallpaper"}, why="the Wallpaper pane: pick a picture there")]
    in_app = bool(re.match(r"^(?:in|on)\s+(?:the\s+)?(?:system\s+settings|system\s+preferences|settings)\b", t, re.I))
    m = _PANE.match(t)
    if not m:
        return None
    name = re.sub(r"\s+", " ", m.group("p").strip().lower())
    name = re.sub(r"\s+(?:system)$", "", name)
    pane = PANES.get(name)
    if pane is None:
        return None
    k = (m.group("k") or "").lower()
    if k in ("tab", "page", "section", "panel", "pane") and not in_app and not m.group("k2"):
        return None                       # "open the sound tab": not said to be in System Settings
    why = (text or "").strip()
    return [Action("open_app", {"name": APP}, why=why), Action("wait", {"seconds": 1.0}, why="let it open"),
            Action("click", {"app": APP, "path": pane}, why=f"the {pane} pane")]


_SPLIT = re.compile(r"\s*(?:,\s*(?:and\s+)?(?:then\s+)?|\s+and\s+(?:then\s+)?|\s+then\s+)\s*", re.I)


def brightness_steps(text: str) -> list[Action] | None:
    """The screen brightness, said as a level ("set brightness to 40", "screen brightness 20 percent"), all the way
    ("turn the brightness all the way down"), or a step ("dim the screen a bit", "make the screen brighter", "I can
    barely see the screen"): the Displays pane's Brightness slider (a step is relative: "-15", "+25")."""
    t = _TRAIL.sub("", _LEAD.sub("", (text or "").strip(" ,.!?"))).strip(" ,.!?")
    t = re.sub(r"\s+i\s+(?:can't|cant|cannot)\s+see(?:\s+anything)?$", "", t, flags=re.I)
    # "my eyes are dying, the screen is so bright": what it does to the eyes is said first, the screen is the request
    t = re.sub(r"^(?:(?:ugh|ow|oh|man)[\s,]+)*my\s+eyes\s+(?:are|r)\s+(?:dying|killing\s+me|burning|hurting|on\s+fire)"
               r"(?:\s+(?:here|rn|right\s+now))?[\s,.;!-]+(?=(?:the|my|this)\s+(?:screen|display)\b)", "", t, flags=re.I)
    # "all the way up like max": the same level said again after a filler
    if re.search(r"\b(?:all\s+the\s+way|right)\s+up\b|\bup\s+all\s+the\s+way\b", t, re.I):
        t = re.sub(r"[\s,]+(?:like\s+)?(?:to\s+(?:the\s+)?)?(?:max|maximum|full)$", "", t, flags=re.I)
    said = re.search(r"\b(?:to|at)\s+(?P<w>[a-z][a-z -]*?)(?:\s*(?:percent|%))?$", t, re.I) or \
        re.search(r"\bbrightness\s+(?P<w>[a-z][a-z -]*?)(?:\s*(?:percent|%))?$", t, re.I)
    if said and words_to_int(said.group("w")) is not None:
        # "set brightness to fifty", "brightness at seventy five percent": the number said in words
        t = t[:said.start("w")] + str(words_to_int(said.group("w"))) + t[said.end("w"):]
    value = None
    m = _BRIGHT_SET.match(t)
    if m:
        value = str(max(0, min(100, int(m.group("n") or m.group("m") or m.group("k")))))
    elif _BRIGHT_ALL.match(t):
        m = _BRIGHT_ALL.match(t)
        d = (m.group("d") or m.group("d3") or m.group("e") or "").lower()
        value = "0" if d == "down" or m.group("z") else "100"
    elif _DIM.match(t):
        m = _DIM.match(t)
        value = "-15" if (m.group("bit") or m.group("bit2")) else "-25"
    elif _BRIGHTER.search(t):
        if re.match(r"\s*(?:,|and\b|then\b|also\b|plus\b)\s*\S", t[_BRIGHTER.search(t).end():], re.I):
            return None             # "make the screen brighter and the sound louder": more than the brightness
        value = "+25"
    if value is None:
        return None
    why = (text or "").strip()
    return [Action("open_app", {"name": APP}, why=why), Action("wait", {"seconds": 1.0}, why="let it open"),
            Action("click", {"app": APP, "path": "Displays"}, why="the Displays pane has Brightness"),
            Action("set_field", {"app": APP, "path": "Brightness", "value": value}, why=why)]


def _one(part: str, named_app: bool) -> list[Action] | None:
    t = _TAIL_IN.sub("", _LEAD.sub("", part.strip(" ,.!?")))
    if _TAIL_IN.search(part.strip(" ,.!?")):
        named_app = True
    t = re.sub(r"\bboth\s+", "", t, flags=re.I)        # "turn off both wifi and bluetooth"
    m = _MODE.match(t)
    if m:
        mode = MODES[next(g for g in m.groups() if g).lower()]
        return [Action("set_toggle", {"app": APP, "label": mode, "on": True, "section": "Appearance"},
                       why=part.strip())]
    m = _SWITCH.match(t)
    if not m:
        return None
    state = (m.group("s1") or m.group("s2") or m.group("s4") or "").lower()
    on = state == "on" if state else m.group("v3").lower() in ("enable", "activate")
    things = m.group("x1") or m.group("x2") or m.group("x3") or m.group("x4")
    if m.group("x4") is not None and not all(re.sub(r"^(?:the|my)\s+", "", n.strip().lower()) in SETTINGS
                                             for n in re.split(r"\s*,\s*|\s+and\s+", things) if n.strip()):
        return None                      # "lights off": only a setting the Mac has, said before on/off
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
        elif low in ("dark mode", "light mode", "dark theme", "light theme") and not on:
            # "turn off dark mode", "switch dark mode off": the other look (it quit an app called "Dark Mode")
            other = "Light" if low.startswith("dark") else "Dark"
            out.append(Action("set_toggle", {"app": APP, "label": other, "on": True, "section": "Appearance"},
                              why=part.strip()))
        elif named_app and re.fullmatch(r"[\w][\w &'-]{0,40}", n) and not re.search(
                r"\b(?:turn|switch|set|enable|disable|to|on|off|open|go|it|this|that|them)\b", n, re.I):
            out.append(Action("set_toggle", {"app": APP, "label": n, "on": on}, why=part.strip()))
        else:
            return None                  # "turn off the lights", "turn the volume up": not a setting here
    return out or None


def settings_steps(text: str) -> list[Action] | None:
    """set_toggle steps for a request (or a clause) that only turns System Settings switches, or None."""
    bright = brightness_steps(text)
    if bright is not None:
        return bright
    pane = pane_steps(text)
    if pane is not None:
        return pane
    t = _LEAD.sub("", (text or "").strip())
    t = _KEEP.sub("", _TRAIL.sub("", t.strip(" .!?")))
    said_after = re.match(r"^(?P<x>[\w ,-]+?)\s+(?:both\s+)?(?P<s>on|off)$", t, re.I)
    if said_after and all(re.sub(r"^(?:the|my)\s+", "", n.strip().lower()) in SETTINGS
                          for n in re.split(r"\s*,\s*|\s+and\s+", said_after.group("x")) if n.strip()):
        t = f"turn {said_after.group('s')} {said_after.group('x')}"     # "wifi and bluetooth both off"
    named = bool(_IN.match(t))
    t = _IN.sub("", t)
    acts: list[Action] = []
    state: str | None = None
    for part in _SPLIT.split(t):
        if not part.strip():
            continue
        one = _one(part, named)
        if one is not None and state == "off" and re.fullmatch(r"(?:the\s+)?(?:dark|light)\s+(?:mode|theme)", part.strip(),
                                                                re.I):
            return None                  # "turn off wi-fi, bluetooth and dark mode": not one of the options to pick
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
