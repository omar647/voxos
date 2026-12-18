"""Post-processing of slot values: spoken numbers -> digits, "google dot com" -> "google.com", key names -> "cmd+t",
fuzzy app-name canonicalization, filler stripping. Every function is idempotent (normalize(normalize(x)) ==
normalize(x)), which the metrics rely on when comparing predictions to gold.
"""

from __future__ import annotations

import difflib
import re

DEFAULT_APPS: tuple[str, ...] = (
    "Terminal", "Safari", "Google Chrome", "Notes", "Finder", "Music", "Spotify", "Mail", "Messages",
    "Visual Studio Code", "Slack", "Calendar", "System Settings", "Claude",
)

# spoken alias -> canonical name (only used when the canonical is in the known-app list, or for well-known apps)
APP_ALIASES: dict[str, str] = {
    "chrome": "Google Chrome", "google chrome": "Google Chrome", "chrome browser": "Google Chrome",
    "vs code": "Visual Studio Code", "vscode": "Visual Studio Code", "visual studio": "Visual Studio Code",
    "code": "Visual Studio Code", "visual studio code": "Visual Studio Code", "v s code": "Visual Studio Code",
    "settings": "System Settings", "system preferences": "System Settings", "preferences": "System Settings",
    "imessage": "Messages", "i message": "Messages", "text messages": "Messages",
    "apple music": "Music", "itunes": "Music", "apple mail": "Mail", "email": "Mail", "apple notes": "Notes",
    "the terminal": "Terminal", "terminal app": "Terminal", "claude desktop": "Claude", "claude app": "Claude",
    "iterm": "iTerm", "iterm2": "iTerm", "iterm two": "iTerm", "word": "Microsoft Word", "excel": "Microsoft Excel",
    "powerpoint": "Microsoft PowerPoint", "teams": "Microsoft Teams", "one password": "1Password",
    "x code": "Xcode", "face time": "FaceTime", "app store": "App Store", "text edit": "TextEdit",
}

FILLERS = frozenset("um umm uh uhh uhm er erm ah hmm hm like mm".split())
FILLER_PHRASES = ("you know", "i mean", "so yeah", "kind of", "sort of")

ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
        "seventeen eighteen nineteen").split()
TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fourty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
        "eighty": 80, "ninety": 90}
SPECIAL_LEVELS = {"half": 50, "halfway": 50, "max": 100, "maximum": 100, "full": 100, "full blast": 100,
                  "all the way": 100, "a quarter": 25, "quarter": 25, "nothing": 0, "zero": 0, "min": 0,
                  "minimum": 0, "three quarters": 75}


def words_to_int(s: str) -> int | None:
    """'fifty' -> 50, 'twenty five' / 'twenty-five' -> 25, 'a hundred' -> 100, '50' / '50%' -> 50, 'half' -> 50."""
    s = s.lower().strip().replace("-", " ").replace("%", " ").replace("percent", " ")
    s = re.sub(r"\s+", " ", s).strip()
    if not s:
        return None
    if s in SPECIAL_LEVELS:
        return SPECIAL_LEVELS[s]
    if re.fullmatch(r"\d+(\.\d+)?", s):
        return int(round(float(s)))
    words = [w for w in s.split() if w not in ("a", "and", "like", "about", "around", "uh", "um")]
    if not words:
        return None
    total, cur, seen = 0, 0, False
    for w in words:
        if w in ("hundred",):
            cur = (cur or 1) * 100
            seen = True
        elif w in ONES or w in TENS:
            cur += ONES.index(w) if w in ONES else TENS[w]
            seen = True
        elif w.isdigit():
            cur += int(w)
            seen = True
        else:
            return None
    total += cur
    return total if seen else None


def strip_fillers(s: str) -> str:
    out = s.strip()
    changed = True
    while changed:
        changed = False
        low = out.lower()
        for p in FILLER_PHRASES:
            if low.startswith(p + " ") or low == p:
                out, changed = out[len(p):].strip(), True
                break
            if low.endswith(" " + p):
                out, changed = out[: -len(p)].strip(), True
                break
        if changed:
            continue
        parts = out.split()
        if parts and parts[0].lower().strip(",.") in FILLERS and len(parts) > 1:
            out, changed = " ".join(parts[1:]), True
        elif parts and parts[-1].lower().strip(",.") in FILLERS and len(parts) > 1:
            out, changed = " ".join(parts[:-1]), True
    return out.strip(" ,.;!?")


def normalize_level(s: str) -> str:
    n = words_to_int(s)
    if n is None:
        return s.strip()
    return str(max(0, min(100, n)))


def _spoken_symbols(s: str, table: tuple[tuple[str, str], ...]) -> str:
    for word, sym in table:
        s = re.sub(rf"\s*\b{word}\b\s*", sym, s)
    return s


def normalize_url(s: str) -> str:
    u = _spoken_symbols(s.lower().strip(), (("dot", "."), ("slash", "/"), ("colon", ":"), ("dash", "-"),
                                            ("hyphen", "-"), ("underscore", "_"), ("period", ".")))
    return re.sub(r"\s+", "", u).strip(".,")


KEY_NAMES = {
    "command": "cmd", "cmd": "cmd", "commands": "cmd", "control": "ctrl", "ctrl": "ctrl", "option": "option",
    "alt": "option", "opt": "option", "shift": "shift", "function": "fn", "fn": "fn",
    "return": "return", "enter": "return", "escape": "escape", "esc": "escape", "tab": "tab", "space": "space",
    "spacebar": "space", "delete": "delete", "backspace": "delete", "up": "up", "down": "down", "left": "left",
    "right": "right", "home": "home", "end": "end",
}
_MODS = ("cmd", "ctrl", "option", "shift", "fn")


def normalize_keys(s: str) -> str:
    t = s.lower().replace("+", " ").replace(" plus ", " ").replace("-", " ")
    words = [w for w in t.split() if w not in ("the", "key", "keys", "arrow", "button", "and", "plus")]
    out = []
    i = 0
    while i < len(words):
        w = words[i]
        if w == "page" and i + 1 < len(words) and words[i + 1] in ("up", "down"):
            out.append("page" + words[i + 1])
            i += 2
            continue
        if w in KEY_NAMES:
            out.append(KEY_NAMES[w])
        elif w in ONES[:10]:
            out.append(str(ONES.index(w)))
        else:
            out.append(w)
        i += 1
    mods = [m for m in _MODS if m in out]
    rest = [w for w in out if w not in _MODS]
    return "+".join(mods + rest)


def normalize_command(s: str) -> str:
    c = " " + s.strip() + " "
    c = re.sub(r" dash dash (?=\w)", " --", c)
    c = re.sub(r" dash (?=\w)", " -", c)
    return re.sub(r"\s+", " ", c).strip()


def normalize_path(s: str) -> str:
    p = _spoken_symbols(s.strip(), (("slash", "/"), ("tilde", "~")))
    return re.sub(r"\s*/\s*", "/", p).strip()


class Normalizer:
    def __init__(self, known_apps: tuple[str, ...] | list[str] = DEFAULT_APPS, app_cutoff: float = 0.8):
        self.known_apps = tuple(known_apps)
        self.cutoff = app_cutoff
        self._lower = {a.lower(): a for a in self.known_apps}

    def app(self, s: str) -> str:
        raw = re.sub(r"\s+", " ", s.strip(" ,.;!?")).strip()
        key = raw.lower()
        key = re.sub(r"^(the|my)\s+", "", key)
        key = re.sub(r"\s+(app|application)$", "", key)
        if key in self._lower:
            return self._lower[key]
        if key in APP_ALIASES:
            return APP_ALIASES[key]
        if key in TERMS:
            return key.capitalize()         # "gmail" is Gmail, a site, not Mail misheard
        compact = key.replace(" ", "")
        for low, canon in self._lower.items():
            if low.replace(" ", "") == compact:
                return canon
        m = difflib.get_close_matches(key, list(self._lower), n=1, cutoff=self.cutoff)
        if m:
            return self._lower[m[0]]
        # unknown app: keep it, but in a canonical-looking form (and leave already-cased names alone)
        return raw if any(ch.isupper() for ch in raw) else " ".join(w.capitalize() for w in key.split())

    def slot(self, label: str, value: str) -> str:
        v = strip_fillers(value)
        if label == "app":
            return self.app(v)
        if label == "level":
            return normalize_level(v)
        if label == "url":
            return normalize_url(v)
        if label == "keys":
            return normalize_keys(v)
        if label == "command":
            return normalize_command(v)
        if label == "path":
            return normalize_path(v)
        return v


def canon(label: str, value: str, norm: Normalizer | None = None) -> str:
    """Comparison key for metrics: normalized, lowercased, whitespace/punctuation-insensitive at the edges."""
    norm = norm or _DEFAULT
    v = norm.slot(label, value).lower()
    return re.sub(r"\s+", " ", v).strip(" .,;!?'\"")


_DEFAULT = Normalizer()


# How a request to VoxOS starts, after fillers and politeness: an imperative verb, a question word, or a command noun
# ("volume up", "screenshot"). Taken from the openings of the router grammar's requests (grammar.py).
REQUEST_STARTS = frozenset("""
open launch start run quit close kill exit go search google look find show bring pull get set turn make crank raise
lower increase decrease bump boost reduce mute unmute silence play pause resume stop skip next previous back type write
enter input press hit tap click select push take capture snap screenshot create new jot note add text message tell
send reply ask email remind read check what what's whats how where when who why which switch focus swap flip change
put move copy paste scroll reload refresh volume sound brightness help cancel forget nevermind undo minimize hide
maximize spin fire boot load visit head navigate translate explain compare summarize summarise display list empty
delete remove save lock restart shut begin continue keep use draft compose call dictate record mark fill sign log
zoom full split rename duplicate install update download upload share print plus minus louder quieter softer
""".split())
_POLITE = re.compile(r"^(?:(?:um+|uh+|er|erm|hmm+|so|and|ok|okay|alright|now|just|please|hey|yo|maybe|like|kindly|"
                     r"(?:can|could|would|will)\s+you|i\s+(?:want|need)\s+you\s+to|go\s+ahead\s+and)\b[\s,.]*)+", re.I)


_LEAD_TALK = re.compile(r"^(?:(?:um+|uh+|uhm+|er+|erm+|hmm+|ok(?:ay)?|alright|hey|yo|please|kindly|so|well|like|maybe|perhaps|"
                        r"(?:can|could|would|will)\s+you(?:\s+please)?(?:\s+like)?|i\s+(?:want|need)\s+you\s+to|"
                        r"go\s+ahead\s+and)\b[\s,.]*)+", re.I)
# "it's so bright can you like do dark mode": a remark, then the request asked for
_REMARK_THEN_ASK = re.compile(r"^(?P<remark>[^,.;?!]{3,60}?)[\s,.;]+(?:so\s+)?(?:can|could|would)\s+you\s+(?:please\s+)?(?:like\s+)?"
                              r"(?:just\s+)?(?P<rest>\S.*)$", re.I)
# "so i'm heading out now and i want you to text mom ...", "we're done here, and could you quit zoom": a remark about the
# speaker joined by "and" to the request asked for
_REMARK_AND_ASK = re.compile(r"^(?:(?:ok(?:ay)?|so|well|alright|right|um+|uh+)[\s,]+)*(?:i'?m|im|i\s+am|we'?re|we\s+are|i'?ve|"
                             r"i\s+have|i\s+just)\s+[^,.;?!]{3,60}?[\s,]+and\s+(?:so\s+)?(?:i\s+(?:want|need|would\s+like)\s+"
                             r"you\s+to|i'?d\s+like\s+you\s+to|(?:can|could|would)\s+you(?:\s+please)?|please)\s+(?P<rest>\S.*)$", re.I)
# "im going to sleep turn the volume down": a remark about the speaker, then the request
_OUT_OF_ADD = re.compile(r"^(?:i'?m|im|i\s+am|we'?re|we\s+are)\s+(?:all\s+|almost\s+|running\s+)?out\s+of\s+(?P<x>[\w' -]{2,40}?)"
                         r"\s*(?:,|\s+so)?\s+(?:(?:please|can\s+you)\s+)?(?P<v>add|put|write)\s+(?:it|them|that|those)\s+"
                         r"(?P<rest>(?:to|on|in|onto)\s+\S.*)$", re.I)
_SELF_REMARK = re.compile(r"^(?:(?:ok(?:ay)?|so|well|alright|right|um+|uh+)[\s,]+)*(?P<remark>(?P<subj>i'?m|im|i\s+am|we'?re|i'?ve|i\s+have|i\s+just|it'?s|its)\s+(?P<more>.+))$", re.I)
# "a terminal in like the voxos folder": "like" said as a filler before what is named
_LIKE_FILLER = re.compile(r"\b(?P<p>in|on|to|at|for|into|from|with)\s+like\s+(?=(?:the|my|a|an|this|that)\b)", re.I)
_MIND = re.compile(r"^(?:would|do|could)\s+you\s+mind\s+(?P<v>[a-z]+ing)\b(?P<rest>.*?)(?:[\s,]+for\s+me)?[\s,]*"
                   r"(?:please)?[?.!]*$", re.I)


def _base_verb(w: str) -> str | None:
    """'closing' -> 'close', 'putting' -> 'put', 'texting' -> 'text': a request verb, or None."""
    w = w.lower()
    if not w.endswith("ing") or len(w) < 5:
        return None
    b = w[:-3]
    for cand in ((b[:-1],) if len(b) > 2 and b[-1] == b[-2] else ()) + (b, b + "e"):
        if cand in REQUEST_STARTS:
            return cand
    return None


_HESITATION = re.compile(r"(?:^|(?<=[\s,]))(?:u+m+|u+h+|uhm+|e+r+m*|hm+)(?:[\s,]+|$)", re.I)
# "t-t-turn off the wifi", "text s-s-sofia", "c-could you": the first sound said over before the word (one letter, or
# two letters said at least twice: "te-te-terminal"); "e-mail", "re-read", "x-ray" stay
_STUTTER = re.compile(r"(?<![\w-])(?:(?P<f>[a-z])-(?:(?P=f)-)*(?=(?P=f)[a-z'])|(?P<g>[a-z]{2})-(?:(?P=g)-)+(?=(?P=g)[a-z']))",
                      re.I)
_FUNCTION_WORDS = r"(?:the|a|an|to|my|in|on|for|of|and|is|it|i)"
_RESTART = re.compile(rf"\b(?P<x>(?:[\w'./@:-]+\s+){{1,3}}[\w'./@:-]+|{_FUNCTION_WORDS})(?:\s+|\s*,\s*)(?P=x)(?![\w/@-])",
                      re.I)
# "uh open, um, open spotify", "quit, uh, slack": a hesitation said between commas goes with its commas
_THINKING = (r"(?:let\s+me\s+(?:think|see)|let'?s\s+see|i\s+don'?t\s+know|i\s+dunno|what'?s\s+it\s+called|"
             r"what'?s\s+the\s+word|how\s+do\s+(?:i|you)\s+say\s+(?:this|it)|one\s+sec(?:ond)?|hold\s+on|"
             r"give\s+me\s+a\s+(?:sec|second)|what\s+was\s+i\s+(?:gonna|going\s+to|about\s+to)\s+(?:say|ask)|"
             r"where\s+was\s+i|oh\s+(?:yeah|yes|right)|how\s+do\s+i\s+put\s+(?:this|it)|what\s+do\s+you\s+call\s+it|"
             r"what\s+was\s+it|hang\s+on|wait\s+a\s+(?:sec|second|minute))")
_HESITATION_COMMAS = re.compile(r"\s*,\s*(?:(?:u+m+|u+h+|uhm+|e+r+m*|hm+|like|you\s+know|" + _THINKING + r")\s*,\s*)+|"
                                r"^(?:(?:(?:u+m+|u+h+|uhm+|e+r+m*|hm+|so|ok(?:ay)?|well)[\s,]+)*(?:u+m+|u+h+|uhm+|e+r+m*|hm+|"
                                + _THINKING + r")\s*[,.]\s*)+", re.I)
# "volume to 30, erm, 40", "brightness at fifty, uh, sixty": a level said again after a hesitation is the level meant
_LEVEL_NUM = (r"(?:\d{1,3}(?:\s*%|\s+percent)?|(?:(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)"
              r"(?:[\s-](?:one|two|three|four|five|six|seven|eight|nine))?|one|two|three|four|five|six|seven|eight|nine|"
              r"ten|eleven|twelve|fifteen|a\s+hundred|hundred)(?:\s+percent)?)")
_LEVEL_AGAIN = re.compile(rf"\b(?P<p>to|at)\s+{_LEVEL_NUM}\s*,\s*(?:(?:u+m+|u+h+|uhm+|e+r+m*|hm+)\s*,\s*)+(?P<b>{_LEVEL_NUM})"
                          r"(?=[\s,.!?]|$)", re.I)
# "open safari. no, chrome": a fix said after a full stop is the same fix as "open safari, no, chrome"
_FIX_AFTER_STOP = re.compile(r"\s*(?:\.{2,}|…|[.!])\s+(?=(?:no|nah|sorry|wait|oops|actually)\s*,|i\s+mean\b)", re.I)
# "so, um, text mom ...", "okay so, uh, open notes": the "so" that leads in with a hesitation after it
_SO_LEAD = re.compile(r"^(?:(?:so|well|ok(?:ay)?|alright|right)[\s,]+)+(?=(?:u+m+|u+h+|uhm+|e+r+m*|hm+)\b)", re.I)
# "brightness to thirty, um, no, seventy": before a correction word the comma stays (it says where the fix starts)
_FIX_NEXT = re.compile(r"(?:no|nah|nope|sorry|actually|wait|i\s+mean|i\s+meant|scratch\s+that|or\s+rather|never\s*mind|"
                       r"make\s+(?:it|that)|change\s+(?:it|that))\b", re.I)
# "turn off the wi... the bluetooth", "take a screen... screenshot": a word cut off and said again
_CUT_OFF = re.compile(r"(?P<before>\b[\w']+\s+)?(?P<frag>\b[\w']+)(?:\.\.\.|\u2026|-)\s+(?P<next>[~./-]*[\w'][\w'@./-]*[\w'])", re.I)


def _cut_off(m: re.Match) -> str:
    """A word broken off and said again: kept out when the next word starts with it ("screen... screenshot"), or
    the words start over at the word before it ("the wi... the bluetooth"), or it is a fragment of 1-2 letters. A
    whole word with a pause after it ("and brightness... skip the brightness") stays."""
    before, frag, nxt = m.group("before") or "", m.group("frag"), m.group("next")
    core = nxt.lstrip("~./-")
    if core != nxt:
        # "rm -rf Doc... ~/Documents", "my zsh... .zshrc": a path started again; anything else stays as said
        return before + nxt if core.lower().startswith(frag.lower()) else m.group(0)
    if nxt.lower().startswith(frag.lower()) and nxt.lower() != frag.lower():
        return before + nxt
    if before and before.strip().lower() == nxt.lower():
        return nxt                                  # "the wi... the bluetooth" -> "the bluetooth"
    if frag.lower().startswith(nxt.lower()) and len(nxt) < len(frag) and m.string[m.end():m.end() + 3] == "...":
        return before + nxt                         # "a screen... scr... screenshot": started again, cut off again
    if len(frag) <= 2 and not frag.isdigit() and frag.lower() not in _SHORT_WORDS:
        return before + nxt                         # "the b... bluetooth"; "set the volume to... 40" keeps "to"
    return m.group(0)


_SHORT_WORDS = {"a", "i", "to", "in", "on", "at", "of", "it", "is", "my", "me", "up", "so", "no", "go", "do", "be",
                "we", "us", "an", "or", "if", "by", "as", "he", "am", "oh", "ok", "tv", "pm", "hi"}


_DIGITS_SAID = re.compile(r"(?:(?:zero|oh|o|one|two|three|four|five|six|seven|eight|nine|\d+)(?:\s+|$))+", re.I)


def hesitations_off(text: str) -> str:
    """The request without the sounds people make while thinking and the words they start over with: "set the um
    the volume to uh sixty" -> "set the volume to sixty", "turn off the turn off the wifi" -> "turn off the wifi",
    "search for search for flights" -> "search for flights". A word said twice on its own stays ("bye bye")."""
    t = _SO_LEAD.sub("", (text or "").strip())
    t = _STUTTER.sub("", t)
    t = _FIX_AFTER_STOP.sub(", ", t)
    t = _LEVEL_AGAIN.sub(lambda m: f"{m.group('p')} {m.group('b')}", t)
    t = _HESITATION_COMMAS.sub(lambda m: ", " if m.start() and _FIX_NEXT.match(m.string, m.end()) else " ", t)
    for _ in range(2):
        t = _CUT_OFF.sub(_cut_off, t)       # "take a screen... scr... screenshot": each start again
    t = _HESITATION.sub(" ", t)
    t = re.sub(r"\s*,\s*,", ",", re.sub(r"\s{2,}", " ", t)).strip(" ,")
    for _ in range(3):
        # digits said twice are the number's ("zero one zero one", "five five five five"), not a start over
        u = _RESTART.sub(lambda m: m.group(0) if _DIGITS_SAID.fullmatch(m.group("x")) else m.group("x"), t)
        if u == t:
            break
        t = u
    for _ in range(3):
        m = re.match(r"^(?P<w>[a-z]+(?:'[a-z]+)?)(?:\s+|\s*,\s*)(?P=w)(?![\w'])", t, re.I)
        if not m or m.group("w").lower() in ("bye", "ha", "no", "not", "yes", "yeah", "knock", "night", "so", "very",
                                             "really"):
            break
        t = t[m.end("w"):].lstrip(" ,")          # "open open spotify": the verb said again as it starts over
    return t if t else (text or "")


_IF_NO_TROUBLE = re.compile(r"^(?:(?:so|ok(?:ay)?|hey|um+|uh+)[\s,]+)*(?:if\s+(?:it'?s|it\s+is)\s+not\s+too\s+much\s+(?:trouble|bother|work)|"
                            r"if\s+you\s+(?:don'?t|do\s+not|wouldn'?t)\s+mind|if\s+you\s+(?:can|could|get\s+a\s+(?:chance|sec(?:ond)?|"
                            r"minute))|when(?:ever)?\s+you\s+(?:get\s+a\s+(?:chance|sec(?:ond)?|minute)|have\s+a\s+(?:sec(?:ond)?|"
                            r"minute|moment)|can)|if\s+possible|no\s+rush(?:\s+but)?)\s*,\s*(?P<rest>\S.*)$", re.I)


# "hey sorry to bother you but would you mind pausing the music": an apology before the request is talk
_SORRY_LEAD = re.compile(r"^(?:(?:so|ok(?:ay)?|hey|hi|um+|uh+)[\s,]+)*(?:i'?m\s+|so\s+)?sorry\s+(?:to\s+(?:bother|interrupt|trouble|"
                         r"pester|bug)\s+you|for\s+(?:bothering|interrupting|bugging)\s+you)(?:\s+again)?(?:\s*,\s*|\s+)"
                         r"(?:but\s+)?(?P<rest>\S.*)$", re.I)


def polite_off(text: str) -> str:
    """The request without the talk that leads into it: "uh can you text sam ..." -> "text sam ...", "yo text maya
    ..." -> "text maya ...", "would you mind closing spotify for me" -> "close spotify". Only when what is left starts
    like a request; otherwise the words stay as said."""
    t = _LIKE_FILLER.sub(lambda m: m.group("p") + " ", (text or "").strip())
    lead = _IF_NO_TROUBLE.match(t) or _SORRY_LEAD.match(t)
    if lead and (looks_like_request(lead.group("rest")) or
                 re.match(r"(?:(?:can|could|would|will)\s+you|please|let\s+(?!me\b|us\b)\w+\s+know)\b", lead.group("rest"), re.I)):
        t = lead.group("rest")      # "if it's not too much trouble, could you let fatima know ...": the request
    r = _REMARK_AND_ASK.match(t)
    if r and looks_like_request(r.group("rest")):
        # "okay so i'm heading out now and i want you to text mom that i'm leaving": what the user says about
        # themselves, then the request asked for (it was planned whole and the last part dropped)
        t = r.group("rest").strip()
    r = _REMARK_THEN_ASK.match(t)
    if r and not looks_like_request(r.group("remark")) and (
            looks_like_request(r.group("rest")) or re.match(r"(?:do|make|put)\s+\w", r.group("rest"), re.I)) and \
            not re.match(r"(?:text|txt|tell|ask|e-?mail|message|send|reply|write|remind)\b", r.group("remark"), re.I):
        t = r.group("rest").strip()
    out_of = _OUT_OF_ADD.match(t)
    if out_of:
        # "i'm out of oat milk, add it to my groceries note": "it" is what was named
        return f"{out_of.group('v')} {out_of.group('x').strip()} {out_of.group('rest').strip()}"
    r = _SELF_REMARK.match(t)
    colon = re.match(r"^(?P<remark>(?:i'?m|im|i\s+am|we'?re|it'?s|its)\b[^:;]{3,60}?)\s*[:;]\s*(?P<rest>\S.*)$", t, re.I)
    if colon and looks_like_request(colon.group("rest")) and len(colon.group("rest").split()) >= 2:
        # "we're about to start the call: quit spotify and mute": what comes before the colon is said about the user
        return colon.group("rest").strip()
    if r:
        words = r.group("more").split()
        for k in range(1, min(len(words), 8)):
            remark, rest = " ".join(words[:k]), " ".join(words[k:])
            if words[k].lower().strip(",.:") not in REQUEST_STARTS or len(words) - k < 2 or \
                    re.search(r"[,.;:]", " ".join(words[:k - 1])):
                continue
            if re.match(r"(?:gonna|going\s+to|about\s+to|want\s+to|wanna|trying\s+to)$", remark, re.I):
                break       # "im going to open safari": the request itself, said that way
            if re.search(r"\b(?:it|that|them|those|this)\b", rest, re.I) and \
                    re.search(r"\b(?:of|a|an|the|my|our|some)\b", remark, re.I):
                break       # "i'm out of milk, add it to my list": the request refers back into the remark
            # "im going to sleep turn the volume down and ...", "i'm about to present: mute, quit slack": what the
            # user says about themselves first is not a step ("going to sleep" had opened an app called Sleep)
            t = rest.lstrip(" ,.;:")
            break
    m = _MIND.match(t)
    if m:
        v = _base_verb(m.group("v"))
        if v:
            return f"{v}{m.group('rest')}".strip()
    rest = _LEAD_TALK.sub("", t).strip()
    if rest != t and rest and looks_like_request(rest):
        w = re.match(r"[a-z']+", rest.lower())
        if w and w.group(0) in REQUEST_STARTS:
            return rest
    return t


# "tell priya by email that the deck is ready", "let sam know by text that i'm here", "send nina an email saying ...":
# the channel said after the person; the same request with the verb that names it ("email priya that ...")
_BY_CHANNEL = re.compile(r"^(?P<v>tell|let|message)\s+(?P<who>[\w.@+'-]+(?:\s+[\w'-]+)?)\s+(?:know\s+)?"
                         r"(?:by|via|over|in\s+an?)\s+(?P<ch>e-?mail|mail|text|imessage|text\s+message|message)\s+"
                         r"(?P<rest>.+)$", re.I)


def channel_first(text: str) -> str:
    """'tell priya by email that X' -> 'email priya that X'; 'let sam know by text that X' -> 'text sam that X'."""
    m = _BY_CHANNEL.match((text or "").strip())
    if not m:
        return text
    verb = "email" if "mail" in m.group("ch").lower() else "text"
    return f"{verb} {m.group('who')} {m.group('rest').strip()}"


# "open chrome to claude.ai", "open safari at github.com": the page in that browser; "open a new tab with youtube",
# "then a new tab for github": the page (a page opens in a new tab)
_BROWSER_TO = re.compile(r"\b(?P<v>open|launch|start|pull\s+up)\s+(?:up\s+)?(?P<b>(?:google\s+)?chrome|safari|firefox|arc|"
                         r"brave|(?:microsoft\s+)?edge)\s+(?:to|at|on|with)\s+(?P<u>(?:[\w-]+\.)+[a-z]{2,}(?:/\S*)?)",
                         re.I)
_NEW_TAB_WITH = re.compile(r"\b(?:open\s+)?(?:up\s+)?an?\s+new\s+tab\s+(?:with|for|to|and\s+go\s+to|and\s+open)\s+"
                           r"(?!(?:it|that|this|them|those|these|the\s+same|same)\b)(?P<x>[\w.-]+(?:\.[a-z]{2,}(?:/\S*)?)?)", re.I)


# "go to wikipedia.org in a new tab": that page, opened (a page opens in a new tab); it was a tab switch
_GO_NEW_TAB = re.compile(r"\b(?:go|navigate|head)\s+to\s+(?P<x>(?:[\w-]+\.)+[a-z]{2,}(?:/\S*)?)\s+in\s+(?:a\s+)?(?:new|another)\s+tab\b",
                         re.I)


# "now go to wikipedia.org in this same tab", "open github.com here in this tab": that page where the user is (a "go
# to" loads in the tab in front, decision D2); it was a tab switch to "wikipedia.org in this same"
_SAME_TAB = re.compile(r"^(?P<lead>(?:(?:now|ok(?:ay)?|and|then|please)[\s,]+)*)(?:go|navigate|head|open|load|bring\s+up|pull\s+up)"
                       r"\s+(?:up\s+)?(?:to\s+)?(?P<x>(?:the\s+)?[\w.-]+(?:\s+[\w.-]+)?(?:/\S*)?)\s+(?:right\s+)?(?:here\s+)?"
                       r"in\s+(?:this|the|that|my)\s+(?:same\s+|current\s+|open\s+)?(?:tab|window|page)(?:\s+instead)?[.!]*$", re.I)
# "in a new tab search for llama facts", "search for llama facts in a new tab", "open a new tab and search for X": a
# search (which opens its own tab); an extra empty tab had been opened first, and "in" was searched for
_NEW_TAB_SEARCH = re.compile(r"^(?P<lead>(?:(?:now|ok(?:ay)?|and|then|please)[\s,]+)*)(?:in\s+an?\s+new\s+tab\s*,?\s*|"
                             r"(?:open\s+)?(?:up\s+)?an?\s+new\s+tab\s+and\s+)(?P<s>(?:search|google|look\s+up)\b.+)$|"
                             r"^(?P<s2>(?:(?:now|ok(?:ay)?|and|then|please)[\s,]+)*(?:search(?:\s+for)?|google|look\s+up)\s+.+?)"
                             r"\s+in\s+an?\s+new\s+tab[.!]*$", re.I)


def browser_page(text: str) -> str:
    m = _SAME_TAB.match((text or "").strip())
    if m:
        text = f"{m.group('lead')}go to {m.group('x')}"
    m = _NEW_TAB_SEARCH.match((text or "").strip())
    if m:
        text = f"{m.group('lead')}{m.group('s')}" if m.group("s") else m.group("s2")
    text = _GO_NEW_TAB.sub(lambda m: f"open {m.group('x')}", text or "")
    t = _BROWSER_TO.sub(lambda m: f"{m.group('v')} {m.group('u')} in {m.group('b')}", text or "")
    return _NEW_TAB_WITH.sub(lambda m: f"open {m.group('x')}", t)


# "make two notes, one called gym plan and one called meal plan", "create notes called monday and tuesday and put gym
# in the second one": one note after the other, each by its name; "the second one" after them is that note
_NOTES = re.compile(
    r"^(?P<v>make|create|start|add)\s+(?:(?:two|three|2|3)\s+)?(?:new\s+)?notes\s*,?\s+(?:"
    r"(?:one\s+)?(?:called|named|titled)\s+(?P<a>[\w' -]+?)\s*,?\s+and\s+(?:(?:one|another|the\s+other)\s+)?"
    r"(?:called|named|titled)\s+(?P<b>[\w' -]+?)|"
    r"(?:called|named|titled)\s+(?P<a2>[\w'-]+(?:\s+[\w'-]+)?)\s+and\s+(?P<b2>[\w'-]+(?:\s+[\w'-]+)?))"
    r"(?:\s*,?\s+(?:and\s+(?:then\s+)?|then\s+)(?P<rest>.+))?$", re.I)
_NTH = {"first": 0, "second": 1, "last": 1, "other": 1}


# "create three notes called monday, tuesday and wednesday": three or more names in a list (as many as counted)
_NOTES_LIST = re.compile(
    r"^(?:make|create|start|add)\s+(?:(?P<n>two|three|four|five|[2-5])\s+)?(?:new\s+)?notes\s*,?\s+(?:called|named|titled)\s+"
    r"(?P<l>[\w'-]+(?:\s+[\w'-]+)?(?:\s*,\s*[\w'-]+(?:\s+[\w'-]+)?)+\s*,?\s+and\s+[\w'-]+(?:\s+[\w'-]+)?)$", re.I)


def notes_one_by_one(text: str) -> str:
    lm = _NOTES_LIST.match((text or "").strip().rstrip(".!"))
    if lm:
        names = [x.strip() for x in re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", lm.group("l")) if x.strip()]
        n = lm.group("n")
        if (n is None or len(names) == ({"two": 2, "three": 3, "four": 4, "five": 5}.get(n.lower()) or int(n))) and \
                not any(re.search(r"\b(?:and|then|with|in|to)\b", x, re.I) for x in names):
            return ", then ".join(f"make a note called {x}" for x in names)
    m = _NOTES.match((text or "").strip().rstrip(".!"))
    if not m:
        return text
    names = [(m.group("a") or m.group("a2")).strip(), (m.group("b") or m.group("b2")).strip()]
    out = f"make a note called {names[0]}, then make a note called {names[1]}"
    rest = (m.group("rest") or "").strip()
    if rest:
        r = re.match(r"^(?:put|add|write|jot\s+down)\s+(?P<x>.+?)\s+(?:in|into|to|on)\s+the\s+(?P<o>first|second|last|other)"
                     r"\s+(?:one|note)$", rest, re.I)
        out += f", then add {r.group('x')} to the {names[_NTH[r.group('o').lower()]]} note" if r else f", then {rest}"
    return out


# "make a new note, title meeting notes, um, body: call the bank": the note's title and body said as fields
_NOTE_FIELDS = re.compile(
    r"^(?P<v>make|create|start|add|write)\s+(?:me\s+)?(?:a\s+)?(?:new\s+)?note\s*[,:;-]?\s+(?:with\s+)?(?:the\s+|a\s+)?"
    r"(?:title|heading|name)\s*[:,-]?\s+(?P<t>[\w' -]{1,40}?)\s*[,;.]?\s+(?:and\s+)?(?:(?:um+|uh+|er+m*)[\s,]+)*"
    r"(?:with\s+)?(?:the\s+|a\s+)?(?:body|text|content)\s*[:,-]?\s+(?P<b>\S.*?)\s*[.!]*$", re.I)


def note_fields(text: str) -> str:
    """'make a new note, title X, body: Y' -> 'make a note called X: Y' (one note with that body)."""
    m = _NOTE_FIELDS.match((text or "").strip())
    if not m or re.search(r"\b(?:um+|uh+)\b", m.group("t"), re.I):
        return text
    return f"make a note called {m.group('t').strip()}: {m.group('b').strip()}"


# "start claude in voxos and another one in website", "open a terminal in voxos and website": one of the thing in each
# folder (the second part had been dropped: one terminal, or one Claude session, opened)
_KIND_IN = r"(?P<head>(?:open|start|launch|spin\s+up|fire\s+up|run)\s+(?:up\s+)?(?:a\s+|an\s+)?(?:new\s+)?" \
           r"(?:terminal(?:\s+window)?|claude(?:\s+code)?(?:\s+session)?|finder\s+window))\s+(?:in|for|at|inside)\s+"
_PLACE = r"(?:the\s+|my\s+)?(?P<{n}>[\w.-]+)(?:\s+(?:folder|project|repo|directory))?"
_ANOTHER_IN = re.compile(r"^" + _KIND_IN + _PLACE.format(n="a") + r"\s*,?\s+and\s+(?:then\s+)?(?:another(?:\s+one)?|one\s+more|"
                         r"a\s+second(?:\s+one)?)\s+(?:in|for|at|inside)\s+" + _PLACE.format(n="b") + r"\s*[.!]*$", re.I)
_BOTH_IN = re.compile(r"^" + _KIND_IN + _PLACE.format(n="a") + r"\s*,?\s+and\s+(?:(?:also\s+)?(?:in|for|at)\s+)?" +
                      _PLACE.format(n="b") + r"\s*[.!]*$", re.I)


def each_place(text: str, is_folder=None) -> str:
    """'start claude in voxos and another one in website' -> 'start claude in voxos, then start claude in website'.
    'X in A and B' only when both A and B are folders (is_folder)."""
    t = (text or "").strip()
    m = _ANOTHER_IN.match(t)
    if not m and is_folder is not None:
        m = _BOTH_IN.match(t)
        if m and not (is_folder(m.group("a")) and is_folder(m.group("b"))):
            m = None
    if not m:
        return text
    head = m.group("head")
    return f"{head} in {m.group('a')}, then {head} in {m.group('b')}"


# "rename my note todo to weekend todo and add mow the lawn": what is added goes into that note ("to it" unsaid)
_NOTE_THEN_ADD = re.compile(r"^(?P<head>(?:(?:please|can\s+you|could\s+you)\s+)?(?:rename|make|create|start|open)\s+(?:my\s+|a\s+|the\s+)?"
                            r"(?:new\s+)?note\b[^,;]*?)\s*,?\s+and\s+(?:then\s+)?(?P<v>add|put|write|append|jot\s+down)\s+"
                            r"(?P<x>[^,;]+?)\s*[.!]*$", re.I)


def note_then_add(text: str) -> str:
    m = _NOTE_THEN_ADD.match((text or "").strip())
    if not m or re.search(r"\b(?:to|in|into|on|onto|inside|there|it|that|them)\b", m.group("x"), re.I) or \
            re.search(r"\b(?:saying|says|with|that\s+reads)\b", m.group("head"), re.I):
        return text
    return f"{m.group('head')} and {m.group('v')} {m.group('x')} to it"


def looks_like_request(text: str) -> bool:
    """Does `text` start the way a request to VoxOS starts ("open Safari", "can you mute", "volume up")?"""
    t = _POLITE.sub("", (text or "").strip()).strip()
    w = re.match(r"[a-z']+", t.lower())
    return bool(w) and w.group(0) in REQUEST_STARTS


_FOLDER_IN_TERMINAL = re.compile(
    r"\b(?:open|launch|pull up)\s+(?P<f>(?:the\s+|my\s+|that\s+|this\s+)?(?:same\s+)?(?:[\w.-]+\s+){0,2}?"
    r"(?:folder|directory|repo|project)|(?:the\s+)?same\s+(?:folder|directory|one))\s+in\s+(?:a\s+|the\s+)?"
    r"(?:new\s+)?(?:terminal|iterm)(?:\s+window)?\b", re.I)


def folder_in_terminal(text: str) -> str:
    """'open the voxos folder in a terminal' -> 'open a new terminal in the voxos folder': the order the intent model
    knows. (It read the first as start_claude, and 'open the same folder in a new terminal' as complex.)"""
    return _FOLDER_IN_TERMINAL.sub(lambda m: f"open a new terminal in {m.group('f')}", text or "")


# switches and settings as speech-to-text hears them ("dork mode", "bright ness", "turn of the wifi"): put back in a
# request (never in words that are sent or written down: the caller checks that)
_THING_HEARD = (
    (re.compile(r"\b(?:dork|drak|dirk)\s+mode\b|\bdark\s+mood\b", re.I), "dark mode"),
    (re.compile(r"\b(?:lite|lyte)\s+mode\b|\blight\s+mood\b", re.I), "light mode"),
    (re.compile(r"\bbright\s+ness\b|\bbrightnes\b|\bbritness\b|\bbrite\s*ness\b", re.I), "brightness"),
    (re.compile(r"\b(?:why|wy|whi|wai)[\s-]?fi\b", re.I), "wifi"),
    (re.compile(r"\bvolumn\b|\bvollume\b", re.I), "volume"),
    (re.compile(r"\bblue\s+tooth\b", re.I), "bluetooth"),
)
_SWITCHED = (r"(?:wi-?fi|wi\s+fi|bluetooth|dark\s+mode|light\s+mode|night\s+shift|do\s+not\s+disturb|airplane\s+mode|"
             r"sound|music|volume|notifications|focus(?:\s+mode)?|hotspot|airdrop|keyboard\s+(?:light|backlight)|caps\s+lock|"
             r"screen|display|computer|mac|laptop)")
_TURN_OF = re.compile(rf"\b(?P<v>turn|switch|flip|shut|power)\s+of(?=\s+(?:the\s+|my\s+)?{_SWITCHED}\b)|"
                      rf"\b(?P<v2>turn|switch|flip|shut|power)\s+(?P<t>(?:the\s+|my\s+)?{_SWITCHED})\s+of(?=\s*(?:please|now|"
                      rf"for\s+me)?\s*[.!]*$)", re.I)


def things_heard(text: str) -> str:
    """'switch on dork mode' -> 'switch on dark mode', 'turn the bright ness up' -> 'turn the brightness up', 'turn of
    the wifi' / 'switch the bluetooth of' -> '... off': names of switches and settings misheard, put back. Only these
    names; anything else stays as said."""
    t = text or ""
    for rx, word in _THING_HEARD:
        t = rx.sub(word, t)
    return _TURN_OF.sub(lambda m: f"{m.group('v')} off" if m.group("v") else f"{m.group('v2')} {m.group('t')} off", t)


# A read asked in Spanish, French or German (D71): the same read in English, so it is done like one ("lee el archivo
# nota.txt en mi escritorio" typed the words). Only reads (a file, a note, the page, an email); anything else stays.
_FOREIGN_LOC = {"escritorio": "on my desktop", "bureau": "on my desktop", "schreibtisch": "on my desktop",
                "desktop": "on my desktop", "documentos": "in my documents", "documents": "in my documents",
                "dokumente": "in my documents", "dokumenten": "in my documents", "descargas": "in my downloads",
                "téléchargements": "in my downloads", "telechargements": "in my downloads", "downloads": "in my downloads"}
_F_FILE = r"(?P<f>[\w-]+\.[a-z0-9]{1,5})"
_F_LOC = (r"(?:\s+(?:en|de|sur|dans|auf|in|im)\s+(?:mi|el|la|mis|los|mon|le|mes|meinem|dem|meinen|den|der)?\s*"
          r"(?:carpeta\s+(?:de\s+)?|dossier\s+(?:des\s+)?|ordner\s+)?(?P<loc>escritorio|documentos|descargas|bureau|documents|"
          r"t[ée]l[ée]chargements|schreibtisch|desktop|dokumenten?|downloads))?")
_F_END = r"(?:\s+(?:por\s+favor|s'il\s+(?:te|vous)\s+pla[iî]t|bitte|vor))?\s*[.!?¿¡]*$"
_F_LEAD = r"^[¿¡]?(?:(?:por\s+favor|bitte|s'il\s+te\s+pla[iî]t)[\s,]+)?"
_FOREIGN_READS = (
    (re.compile(_F_LEAD + r"(?:l[ée]e(?:me)?|lea|lis(?:-moi)?|lisez(?:-moi)?|lies(?:\s+mir)?|lese)\s+(?:el\s+|le\s+|die\s+)?"
                r"(?:archivo|fichero|documento|fichier|document|datei|dokument)\s+" + _F_FILE + _F_LOC + _F_END, re.I),
     lambda m: f"read {m.group('f')}" + (f" {_FOREIGN_LOC[m.group('loc').lower()]}" if m.group("loc") else "")),
    (re.compile(_F_LEAD + r"(?:l[ée]e(?:me)?|lis(?:-moi)?|lies(?:\s+mir)?)\s+(?:la\s+|mi\s+|ma\s+|die\s+|meine\s+)"
                r"(?:nota|note|notiz)\s+(?:de\s+|llamada\s+|appel[ée]e\s+|namens\s+)?(?P<n>[\w' -]{1,30}?)" + _F_END, re.I),
     lambda m: f"read my {m.group('n').strip()} note"),
    (re.compile(_F_LEAD + r"(?:(?:qu[ée]|que)\s+dice\s+(?:esta|la)\s+(?:p[áa]gina|web)|(?:qu'est-ce\s+que\s+dit|que\s+dit)\s+"
                r"(?:cette|la)\s+page|was\s+steht\s+(?:auf|in)\s+(?:dieser|der)\s+seite|(?:l[ée]e(?:me)?|lis(?:-moi)?|"
                r"lies(?:\s+mir)?)\s+(?:esta|la|cette|diese|die)\s+(?:p[áa]gina|page|seite))" + _F_END, re.I),
     lambda m: "what does this page say"),
    (re.compile(_F_LEAD + r"(?:l[ée]e(?:me)?|lis(?:-moi)?|lies(?:\s+mir)?)\s+(?:el\s+|le\s+|die\s+)?(?:[úu]ltimo\s+|dernier\s+|"
                r"letzte\s+)?(?:correo|e-?mail|courriel|mail)\s+(?:de|von)\s+(?P<w>[\w.@-]+)" + _F_END, re.I),
     lambda m: f"read the email from {m.group('w')}"),
)


def foreign_read(text: str) -> str:
    """'lee el archivo nota.txt en mi escritorio' -> 'read nota.txt on my desktop', 'qu'est-ce que dit cette page' ->
    'what does this page say': a read said in Spanish, French or German, said in English. Anything else: as said."""
    t = (text or "").strip()
    for rx, english in _FOREIGN_READS:
        m = rx.match(t)
        if m:
            return english(m)
    return text


def sound_key(word: str) -> str:
    """A rough phonetic key: the first letter, then the consonants as they sound ('Arcelon' and 'Arsalan' -> 'arsln';
    'Nick Hiller' and 'Nikhila' -> 'nkl' once a final r, a non-rhotic 'a', is dropped)."""
    s = re.sub(r"[^a-z]", "", word.lower())
    if not s:
        return ""
    for a, b in (("ph", "f"), ("ck", "k"), ("sch", "sk"), ("gh", "g"), ("q", "k"), ("x", "ks"), ("z", "s"),
                 ("v", "f")):
        s = s.replace(a, b)
    s = re.sub(r"c(?=[eiy])", "s", s).replace("c", "k")
    rest = re.sub(r"[aeiouhwy]", "", s[1:])
    key = s[0] + re.sub(r"(.)\1+", r"\1", rest)
    return re.sub(r"(.)\1+", r"\1", key).rstrip("r") if len(key) > 3 else re.sub(r"(.)\1+", r"\1", key)


# Names speech-to-text splits or misspells that a request is often about: command-line tools and well-known sites.
# The apps on the machine are added by the caller.
TERMS: tuple[str, ...] = (
    "pytest", "npm", "npx", "git", "github", "docker", "python", "python3", "pip", "brew", "node", "yarn", "cargo",
    "kubectl", "ruff", "mypy", "jest", "pnpm", "conda", "jupyter", "homebrew", "localhost",
    "google", "youtube", "gmail", "wikipedia", "reddit", "netflix", "linkedin", "amazon", "chatgpt", "twitter",
)
_LEADS = frozenset("the a an my your his her our their this that these those to in on at of for and or with from by "
                   "into".split())
# words that join others in a sentence, never a piece of a name ("message is ...", "find er file")
_GLUE = frozenset("is are was were be been am so then also just like um umm uh er erm ah hmm".split()) | FILLERS
# a verb and the pronoun it acts on: "read it to me" is not Reddit ("go to red it" still is)
_VERB_IT = re.compile(r"(?:read|open|play|show|send|close|quit|find|save|get|put|copy|do|make|take|give|tell|turn|try|"
                      r"keep|leave|delete|move|text|email|check|fix|run|start|stop|let|help|call|bring|pull|push) "
                      r"(?:it|me|him|them|us)")
_APP_VERBS = frozenset("open launch start quit close".split())
_MAKERS = frozenset("google microsoft apple adobe".split())     # "open google krome"
_DICT_PATH = "/usr/share/dict/words"
_DICT: frozenset[str] | None = None


def _english() -> frozenset[str]:
    """The system word list (macOS has one), lowercased; empty when there is none."""
    global _DICT
    if _DICT is None:
        try:
            with open(_DICT_PATH, encoding="utf-8", errors="ignore") as f:
                _DICT = frozenset(w.strip().lower() for w in f if w.strip())
        except OSError:
            _DICT = frozenset()
    return _DICT


def _sounds_like(said: str, term: str, cutoff: float) -> bool:
    k = sound_key(said)
    if cutoff < 0.8 and len(k) >= 4:
        cutoff = min(cutoff, 0.6)   # "spotty fie": words run together whose consonants are the name's, letter for letter
    if said[:1] == "k" and term[:1] == "c" and term[:2] not in ("ce", "ci", "cy"):
        said = "c" + said[1:]       # a k where the name has a hard c: "krome" is chrome, "kalender" calendar
    return (len(k) >= 2 and k == sound_key(term) and said[0] == term[0]
            and difflib.SequenceMatcher(None, said, term).ratio() >= cutoff)


def sound_alike_terms(text: str, apps: list[str] | tuple[str, ...] = ()) -> str:
    """Words speech-to-text heard for a name it doesn't know, put back as that name: "run pie test" -> "run pytest",
    "pull up spot if eye" -> "pull up Spotify", "go to gogle dot com" -> "go to google dot com". Two or three words
    are joined when together they sound and spell like one of the names (the apps on the machine, `TERMS`); a single
    word only when it isn't an English word itself. Anything quoted stays as said."""
    if not text or '"' in text:
        return text
    names: dict[str, str] = {}
    for a in (*apps, *TERMS):
        key = re.sub(r"[^a-z0-9]", "", a.lower())
        if len(key) >= 4 and key not in names:
            names[key] = a
    for alias, app in APP_ALIASES.items():
        # "open google krome": the one-word name an app is said by (chrome), put back as said
        if " " not in alias and len(alias) >= 5 and app in apps:
            names.setdefault(alias, alias)
    if not names:
        return text
    toks = list(re.finditer(r"[A-Za-z]+", text))
    words = [t.group(0).lower() for t in toks]
    english = _english()
    out, i, last = [], 0, 0
    while i < len(toks):
        hit = None
        for n in (3, 2, 1):
            if i + n > len(toks):
                continue
            span = words[i:i + n]
            # the words must be next to each other, with only spaces between them
            if n > 1 and any(text[toks[j].end():toks[j + 1].start()] != " " for j in range(i, i + n - 1)):
                continue
            joined = "".join(span)
            if n > 1 and (span[0] in _LEADS or any(w in names or w in _GLUE for w in span)
                          or _VERB_IT.fullmatch(" ".join(span[:2]))):
                continue                             # "the terminal" is Terminal already, said with "the"
            if joined in names:
                if n > 1 and " ".join(span) != names[joined].lower():
                    hit = (n, names[joined])         # "you tube" -> YouTube, "face time" -> FaceTime
                break
            # an English word only as the one word after open / launch / quit / close at the end ("launch krome": the
            # word list has "krome"), since there it can only be the app
            app_slot = n == 1 and i == len(toks) - 1 and i > 0 and text[toks[i - 1].end():toks[i].start()] == " " and \
                (words[i - 1] in _APP_VERBS or (i > 1 and words[i - 1] in _MAKERS and words[i - 2] in _APP_VERBS))
            if n == 1 and (not english or (joined in english and not app_slot) or len(joined) < 4):
                continue
            cands = [canon for key, canon in names.items() if _sounds_like(joined, key, 0.75 if n > 1 else 0.8)]
            if len(cands) == 1:
                hit = (n, cands[0])
                break
        if hit is None:
            i += 1
            continue
        n, canon = hit
        out.append(text[last:toks[i].start()])
        out.append(canon)
        last = toks[i + n - 1].end()
        i += n
    out.append(text[last:])
    return "".join(out)


_REMEMBER = re.compile(r"^(?:(?:please|also|and)\s+)*remember\s+(?:that\s+)?(?P<x>(?!(?:to|when|if|whether|what|where|how|"
                       r"who|why|which|me|this|that|it|these|those|the\s+(?:page|tab|file|window))\b)\S.*)$", re.I)


def remember_as_note(text: str) -> str:
    """'remember i parked on level three spot b12' is something to keep: a note, said the way the router knows it
    ('note to self ...'). Not 'remember to ...' (a reminder), questions ('remember when ...') or a thing on screen
    ('remember this page')."""
    m = _REMEMBER.match((text or "").strip())
    return f"note to self {m.group('x')}" if m else text
