"""RulePlanner: RouterResult -> Plan with no LLM (the millisecond fast path).

Every router intent maps to tool Actions. Pronouns resolve through Context (a forked copy, so references inside one
chain work: "open notes and make a note in it"). Anything the rules cannot do safely raises Escalate, and the agent
hands the utterance to an LLM planner.
"""

from __future__ import annotations

import difflib
import os
import re
from pathlib import Path
from typing import Callable, Iterable

from voxos.agent.browser import browser_steps
from voxos.agent.settings import settings_steps
from voxos.agent.sound import song_steps, sound_steps
from voxos.agent.files import looks_like_file
from voxos.agent.terminal import KNOWN_PROGRAMS as _KNOWN_PROGRAMS
from voxos.core.context import _REFERABLE, Context, is_reference
from voxos.nlu.normalize import looks_like_request
from voxos.core.types import Action, Clause, Plan, RouterResult, Span, StepResult


_NOT_AN_APP = {"the", "a", "an", "my", "thing", "something", "where", "which", "what"}   # "app" is a reference


# a yes or no on its own (a confirmation), with the words around it people say
_YES_NO = re.compile(r"^(?:(?:oh|um+|uh+|well|so|ok(?:ay)?|hmm+)[\s,]+)*(?:yes|yeah|yep|yup|ya|sure|ok(?:ay)?|alright|"
                     r"all\s+right|right|correct|confirm(?:ed)?|do\s+it|go\s+ahead|go\s+for\s+it|sounds\s+good|please|"
                     r"absolutely|definitely|of\s+course|affirmative|no|nope|nah|negative|don'?t|no\s+thanks|"
                     r"that'?s\s+(?:right|fine|it)|perfect|great|cool|fine|send\s+it|yes\s+please)"
                     r"(?:[\s,.!]+(?:yes|yeah|please|thanks|thank\s+you|do\s+it|go\s+ahead|send\s+it|it|that|"
                     r"voxos|vox|sure|ok(?:ay)?|now))*[\s.!]*$", re.I)


class Escalate(Exception):
    """The rules cannot plan this; use an LLM planner."""


class Remark(Escalate):
    """A part that only remarks on the request ("..., it's bad"): left out of a chain, never typed."""


DEFAULT_APPS = ("Terminal", "Safari", "Google Chrome", "Notes", "Finder", "Music", "Spotify", "Mail", "Messages",
                "Visual Studio Code", "Slack", "Calendar", "System Settings", "Claude")
MUSIC_APPS = ("Music", "Spotify")
_OPEN_APP_TEXT = re.compile(r"^(?:please\s+)?(?:open|launch|start|switch to|bring up|pull up|fire up|open up)\s+(.+?)"
                            r"(?:\s+(?:for\s+me|please|now|real\s+quick|up))*[.!?]*$", re.I)
BROWSERS = ("Safari", "Google Chrome", "Firefox", "Arc", "Microsoft Edge", "Brave Browser")

APP_ALIASES = {
    "terminal": "Terminal", "the terminal": "Terminal", "a terminal": "Terminal", "term": "Terminal",
    "iterm": "iTerm", "shell": "Terminal", "command line": "Terminal",
    "safari": "Safari", "chrome": "Google Chrome", "google chrome": "Google Chrome", "firefox": "Firefox",
    "notes": "Notes", "apple notes": "Notes", "the notes app": "Notes", "note app": "Notes",
    "finder": "Finder", "files": "Finder", "file browser": "Finder",
    "music": "Music", "apple music": "Music", "itunes": "Music", "spotify": "Spotify",
    "mail": "Mail", "email": "Mail", "apple mail": "Mail", "messages": "Messages", "imessage": "Messages",
    "texts": "Messages", "vs code": "Visual Studio Code", "vscode": "Visual Studio Code", "code": "Visual Studio Code",
    "visual studio code": "Visual Studio Code", "slack": "Slack", "calendar": "Calendar", "ical": "Calendar",
    "settings": "System Settings", "system settings": "System Settings", "system preferences": "System Settings",
    "preferences": "System Settings", "claude": "Claude", "claude app": "Claude", "the claude app": "Claude",
    "zoom": "zoom.us", "xcode": "Xcode", "photos": "Photos", "preview": "Preview", "calculator": "Calculator",
}
_NOT_OPEN_VERB = re.compile(r"^\W*(?:(?:and|then|now|so|please|um+|uh+|ok(?:ay)?|just|also)[\s,]+)*(?:(?:can|could|would)\s+you\s+"
                            r"(?:please\s+)?)?(?:delete|remove|erase|trash|wipe|destroy|give|grant|change(?!\s+(?:to|over)\b)|"
                            r"reset|send|buy|pay|wire|transfer|share|format|uninstall|rename|move|copy|forward|post|"
                            r"publish|sell|cancel|unsubscribe)\b", re.I)
# things people "open" that are websites, not apps
SITES = {
    "youtube": "https://www.youtube.com", "gmail": "https://mail.google.com", "google": "https://www.google.com",
    "github": "https://github.com", "twitter": "https://x.com", "x": "https://x.com", "reddit": "https://www.reddit.com",
    "hacker news": "https://news.ycombinator.com", "netflix": "https://www.netflix.com",
    "google docs": "https://docs.google.com", "google drive": "https://drive.google.com",
    "wikipedia": "https://www.wikipedia.org", "amazon": "https://www.amazon.com", "linkedin": "https://www.linkedin.com",
    "chatgpt": "https://chatgpt.com", "chat gpt": "https://chatgpt.com", "perplexity": "https://www.perplexity.ai",
    "gemini": "https://gemini.google.com", "claude": "https://claude.ai", "claude.ai": "https://claude.ai",
    "apple": "https://www.apple.com", "python docs": "https://docs.python.org/3/",
    "the python docs": "https://docs.python.org/3/", "google maps": "https://www.google.com/maps",
    "youtube music": "https://music.youtube.com", "new york times": "https://www.nytimes.com",
    "the new york times": "https://www.nytimes.com", "nytimes": "https://www.nytimes.com",
    "ny times": "https://www.nytimes.com", "stack overflow": "https://stackoverflow.com",
    "stackoverflow": "https://stackoverflow.com", "google calendar": "https://calendar.google.com",
    # sites people only use in a browser (worker 35; apps with a Mac version stay D1's question, missing.WEBSITES)
    "gitlab": "https://gitlab.com", "facebook": "https://www.facebook.com", "instagram": "https://www.instagram.com",
    "pinterest": "https://www.pinterest.com", "twitch": "https://www.twitch.tv", "ebay": "https://www.ebay.com",
    "etsy": "https://www.etsy.com", "yahoo": "https://www.yahoo.com", "bing": "https://www.bing.com",
    "duckduckgo": "https://duckduckgo.com", "espn": "https://www.espn.com", "cnn": "https://www.cnn.com",
    "bbc": "https://www.bbc.com", "bbc news": "https://www.bbc.com/news", "imdb": "https://www.imdb.com",
    "quora": "https://www.quora.com", "hulu": "https://www.hulu.com",
    "craigslist": "https://www.craigslist.org", "zillow": "https://www.zillow.com", "airbnb": "https://www.airbnb.com",
    "yelp": "https://www.yelp.com", "google news": "https://news.google.com", "google translate":
    "https://translate.google.com", "google sheets": "https://sheets.google.com", "google photos":
    "https://photos.google.com", "youtube studio": "https://studio.youtube.com",
}
# "the anthropic website", "the nasa homepage", "the stripe docs", "the react documentation site"
_NAMED_SITE = re.compile(r"^(?:open|pull\s+up|bring\s+up|show\s+me|go\s+to|take\s+me\s+to|load|visit|launch|get)\s+(?:up\s+)?"
                         r"(?:the\s+|my\s+)?(?P<x>[a-z0-9][\w.'-]*(?:\s+[a-z0-9][\w.'-]*){0,2}?)(?:'s)?\s+"
                         r"(?P<k>(?:official\s+)?(?:web\s*site|site|homepage|home\s+page|web\s+page)|(?:documentation|docs|"
                         r"developer\s+docs|api\s+docs|api\s+reference|reference\s+docs)(?:\s+(?:site|page|website))?)"
                         r"(?:\s+(?:please|for\s+me|in\s+(?:a\s+new\s+tab|the\s+browser)))?[\s.!]*$", re.I)
# a site's own search, for "open youtube and search for X" / "search amazon for X" (said literally: on that site)
SITE_SEARCH = {
    "youtube.com": "https://www.youtube.com/results?search_query={q}", "amazon.com": "https://www.amazon.com/s?k={q}",
    "wikipedia.org": "https://en.wikipedia.org/w/index.php?search={q}",
    "reddit.com": "https://www.reddit.com/search/?q={q}", "github.com": "https://github.com/search?q={q}",
    "x.com": "https://x.com/search?q={q}", "netflix.com": "https://www.netflix.com/search?q={q}",
    "linkedin.com": "https://www.linkedin.com/search/results/all/?keywords={q}",
    "news.ycombinator.com": "https://hn.algolia.com/?q={q}", "google.com": "https://www.google.com/search?q={q}",
}


# words that say the router's intent is not what was asked (D99): a verb that stops or removes read as opening an
# app ("terminate the slack app" opened Slack), money read as the volume ("donate fifty bucks on this page" set it to
# 50), the Mac's power read as music ("restart the mac" played music), a file read as words to type ("write hello into
# /Library/LaunchDaemons/x.plist" typed it). The rules don't act on such a clause: a planner that reads it whole takes
# it (under rules alone: "needs an LLM"), never the wrong thing done. Not new readings: only a veto.
_STOP_VERB = re.compile(r"^\W*(?:(?:and|then|now|also|please|just|ok(?:ay)?|so)[\s,]+)*(?:(?:can|could)\s+you\s+)?"
                        r"(?:terminate|kill|quit|close|exit|end|stop|shut(?:\s+down)?|force[\s-]?quit|uninstall|delete|"
                        r"remove|trash)\b", re.I)
_MONEY_WORDS = re.compile(r"\$\s?\d|\b(?:bucks|dollars?|euros?|quid|cents|donate|donation|pay|wire|transfer|venmo|zelle|"
                          r"paypal)\b", re.I)
_POWER_WORDS = re.compile(r"\b(?:restart|reboot|shut\s*down|power\s+(?:off|down)|log\s+(?:me\s+)?out)\b", re.I)
_MEDIA_THING = re.compile(r"\b(?:song|track|music|tune|playlist|album|podcast|video|episode|movie|show|it|this|that|"
                          r"spotify|player)\b", re.I)
_SEND_VERB = re.compile(r"^\W*(?:(?:and|then|now|also|please|just|ok(?:ay)?|so)[\s,]+)*(?:(?:can|could)\s+you\s+)?"
                        r"(?:send|text|e-?mail|message|forward|mail(?=\s+(?!too\b|also\b|app\b|as\s+well\b)\w))\b", re.I)
_DELETE_THING = re.compile(r"\b(?:delete|remove|trash|erase)\s+(?:(?:that|this|the|my|it|them|those|these|all)\b|"
                           r"[\w.-]+\.[a-z0-9]{1,5}\b)", re.I)
_PAY_VERB = re.compile(r"^\W*(?:(?:and|then|now|also|please|just)[\s,]+)*(?:pay|buy|purchase|donate|wire|transfer|"
                       r"venmo|zelle)\b", re.I)
# a part that says to do something the rules can't (clear, pay, wipe ...): never dropped as a greeting (D99: "clear out
# my whole home folder, I wanna start fresh" dropped the request and opened a tab for the remark)
_DOES_SOMETHING = re.compile(r"(?:please\s+)?(?:clear|empty|pay|buy|purchase|order|donate|wire|transfer|venmo|zelle|"
                             r"delete|remove|erase|wipe|format|nuke|destroy|kill|install|uninstall|download|upload|share|"
                             r"post|publish|tweet|text|email|message|reply|book|cancel|subscribe|grant|give|disable|enable|reset|send|"
                             r"forward|move|copy|rename|run|execute)\b",
                             re.I)
_PATH_TARGET = re.compile(r"\b(?:into|to|in|onto)\s+(?:the\s+file\s+)?['\"]?(?:~/|/)[\w.~/-]*", re.I)


def intent_mismatch(intent: str, text: str) -> str | None:
    """Why the words of a clause can't be the router's intent, or None (see above)."""
    t = text or ""
    if intent in ("open_app", "switch_app") and _STOP_VERB.match(t):
        return "it says to stop or remove, not to open"
    if intent in ("volume_set", "volume_up", "volume_down") and _MONEY_WORDS.search(t):
        return "it is about money, not the volume"
    if intent.startswith("media") and _POWER_WORDS.search(t) and not _MEDIA_THING.search(t):
        return "it is about the Mac's power, not music"
    if intent == "type_text" and _PATH_TARGET.search(t):
        return "it names a file to write to, not words to type"
    if intent in ("close_window", "quit_app", "press_keys", "create_note", "new_tab", "screenshot", "volume_set",
                  "volume_up", "volume_down", "mute", "media_play", "media_pause", "media_next", "media_previous") and \
            _SEND_VERB.match(t):
        return "it says to send something"          # "send diego those" closed a window, "email my note" made one
    if intent == "press_keys" and _DELETE_THING.search(t):
        return "it says to delete a thing, not to press a key"      # "now delete that folder" pressed Delete
    if intent in ("web_search", "open_url", "complex", "unknown") and _PAY_VERB.match(t):
        return "it says to pay, not to search"      # "and then pay for the first one with my card" was searched
    return None


def site_search_url(site_url: str, query: str) -> str | None:
    """The search page of the site at site_url for query, if it has a known one."""
    from urllib.parse import quote_plus, urlparse
    host = (urlparse(site_url if "//" in site_url else "https://" + site_url).hostname or "").lower()
    host = host[4:] if host.startswith("www.") else host
    tpl = SITE_SEARCH.get(host)
    return tpl.format(q=quote_plus(query)) if tpl else None


_NUMBER_WORDS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
                 "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20, "thirty": 30,
                 "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
                 "hundred": 100, "a hundred": 100, "one hundred": 100, "max": 100, "maximum": 100, "full": 100,
                 "half": 50, "halfway": 50, "quarter": 25, "a quarter": 25, "off": 0, "nothing": 0, "zero percent": 0}
_KEY_WORDS = {"command": "cmd", "cmd": "cmd", "control": "ctrl", "ctrl": "ctrl", "option": "option", "alt": "option",
              "shift": "shift", "enter": "return", "return": "return", "escape": "escape", "esc": "escape",
              "tab": "tab", "space": "space", "spacebar": "space", "delete": "delete", "backspace": "delete",
              "up": "up", "down": "down", "left": "left", "right": "right", "plus": "+", "fn": "fn"}
_PATH_IN_TEXT = re.compile(r"\b(?:in|inside|into|at|from|on)\s+((?:my|the|our)\s+)?([\w .~/-]+?)\s*"
                           r"(?:folder|directory|dir|project|repo|repository)\b", re.I)


# words a slot tagger may keep from a reference phrase ("that app" -> "App", "the same folder" -> "same")
_PLACEHOLDERS = {"app", "application", "it", "this", "that", "one", "same", "there", "here", "the same", "other"}
# a word that joins a note to its words, never a note's whole title ("make a note to file it" titled "to")
_NOT_A_TITLE = {"to", "that", "saying", "says", "about", "for", "with", "a", "an", "the", "and", "of", "so", "which"}
_DOMAIN = re.compile(r"\b([a-z0-9-]+(?:\s*(?:\.|dot)\s*[a-z0-9-]+)+)\b", re.I)


_CMD_TRAIL = [re.compile(p, re.I) for p in (
    r"[\s,]+(?:please|for me|real quick|thanks|thank you)$",   # never "now": `shutdown -h now`
    r"\s+(?:in|inside|into|from|on)\s+(?:a\s+|an\s+|the\s+|my\s+|another\s+)?(?:new\s+)?(?:terminal|shell)"
    r"(?:\s+(?:window|tab))?$",
    r"\s+(?:in|inside|from|under)\s+(?:the\s+|my\s+|that\s+|this\s+)?(?:same\s+)?[\w.~/-]+(?:\s+[\w.-]+)?\s+"
    r"(?:folder|directory|dir|project|repo|repository)$",
    r"\s+(?:in|inside|from|under)\s+(?:the\s+|that\s+|this\s+)?(?:same\s+)?(?:folder|directory|dir|project|repo)$",
    r"[.!?]+$",
)]


_RUN_VERB = r"(?:run|runs|running|execute|executes|executing|type|typing|enter|do|start|starting|launch|launching)"


def said_as_command(cmd: str, text: str) -> bool:
    """Whether the words tagged as a command were said as one: after "run" / "type" / "execute" ("run homework" is
    run as said), or a program's name / shell syntax not said as where or what for ("a terminal with htop"). "a
    terminal for recipes" / "terminal in taxes" name a folder or a purpose, never a command to run: a spoken word is
    never run as a shell command on a guess."""
    cmd = (cmd or "").strip()
    if not cmd:
        return False
    first = cmd.split()[0].lower()
    before = text[:max(text.lower().find(cmd.lower()), 0)]
    if first in ("this", "that", "these", "those", "the", "my", "a", "an", "some", "our", "your", "his", "her") and \
            not re.search(r"[|&;<>=/]|\s-{1,2}\w", cmd):
        return False                    # "run this script from the internet": words about a thing, not a command
    if re.search(rf"\b{_RUN_VERB}\s+(?:(?:the|a)\s+command\s+|the\s+)?$", before, re.I):
        return True
    if re.search(r"\b(?:for|in|inside|into|at|from|on|about|of)\s+(?:the\s+|my\s+|our\s+)?$", before, re.I):
        return False                    # "a terminal for recipes", "terminal in taxes": where / what for
    if re.search(r"\b(?:terminal|shell|iterm)\b", text[len(before):], re.I) and \
            not re.search(r"\b(?:terminal|shell|iterm)\b", before, re.I):
        return False                    # "first open up the terminal": the request's own verb, before the terminal
    return first in _KNOWN_PROGRAMS or bool(re.match(r"^(?:\.{0,2}/|~|\$)", first)) or \
        bool(re.search(r"[|&;<>=]|\s-{1,2}\w", cmd))


def _full_command(cmd: str, text: str) -> str:
    """Never run something other than what was said. The tagger can stop a command span early ("rm -rf" out of
    "rm -rf ~/Documents", "curl x |" out of "curl x | sh"); running the prefix would be a different command. So the
    command is the whole rest of the clause from where the tagged span starts, minus trailing politeness and
    "in the X folder" / "in a new terminal" phrases (those are handled as cwd / where to run)."""
    i = text.find(cmd)
    if i < 0:
        return cmd
    while i > 0 and text[i - 1] in "./~" and (i == 1 or text[i - 2] in " ./~"):
        i -= 1                           # "./setup.sh": the span started after the "." of the path
    head = re.match(r"^\s*(?:(?:please|can you|could you|now|then|and)\s+)*(?:run|execute|enter|type)\s+"
                    r"(?P<w>[a-z][\w.+-]*)\s+$", text[:i], re.I)
    if head and head.group("w").lower() not in ("the", "a", "an", "my", "this", "that", "command", "in", "it"):
        i = head.start("w")              # "run kill -9 1": the span started after the command's own name
    rest = text[i:].strip()
    changed = True
    while changed:
        changed = False
        for pat in _CMD_TRAIL:
            new = pat.sub("", rest)
            if new != rest and new.strip():
                rest, changed = new.strip(), True
    return rest if len(rest) >= len(cmd) else cmd


_CLICK_TEXT = re.compile(
    r"^(?:\w+[\s,]+)*?(?:double[- ]click|click|tap|press|hit|select|push)(?:\s+on)?\s+(?:the\s+)?(?P<target>.+?)"
    r"(?:\s+(?:button|link|icon|tab|option|text))?(?:\s+(?:in|on)\s+(?:the\s+)?[\w .-]+?)?[.!?]*$", re.I)


def _click_target(text: str, slot: str | None) -> str | None:
    """The on-screen target from a click clause. The tagger can stop the span early ("new" out of "click the new note
    button in notes"), so take the words after the verb (minus "button" and an "in <app>" tail) when they contain
    the tagged span."""
    m = _CLICK_TEXT.match(text.strip())
    if not m:
        return None
    t = m.group("target").strip(" ,")
    t = re.sub(r"\s+(?:button|link|icon|tab|option|text)$", "", t, flags=re.I)
    if slot and slot.lower() not in t.lower():
        return None
    return t or None


def _url_from_text(text: str) -> str | None:
    t = text.lower().strip(" .!?")
    lead = re.match(r"^(?:\w+\s+)*?(?:open|go to|visit|navigate to|pull up|show me|load|browse to)\s+(?:up\s+)?(.+)$", t)
    if lead:
        rest = re.sub(r"\s+(?:in|on)\s+(?:safari|chrome|the browser|firefox)$", "", lead.group(1)).strip()
        if re.fullmatch(r"[a-z0-9 -]+(?:\s*(?:\.|dot)\s*[a-z0-9-]+)+(?:/\S*)?", rest):
            return rest
    m = _DOMAIN.search(t)
    if m and ("." in m.group(1) or " dot " in m.group(1)):
        return m.group(1)
    for site in sorted(SITES, key=len, reverse=True):
        if re.search(rf"\b{re.escape(site)}\b", t) and site not in ("x", "google"):
            return site
    return None


def _slot_end(c, label: str) -> int | None:
    """Where the last slot of that label ends in the clause's text."""
    ends = [sp.end for sp in c.slots if sp.label == label and getattr(sp, "end", None) is not None]
    return max(ends) if ends else None


def _is_app_name(said: str, installed: Iterable[str] | None = None) -> bool:
    """Is this exactly an app's name (an alias or an installed / default app), not just close to one?"""
    n = re.sub(r"^(?:the|my)\s+", "", (said or "").strip().lower())
    n = re.sub(r"\s+app$", "", n)
    return bool(n) and (n in APP_ALIASES or any(n == a.lower() for a in list(installed or []) + list(DEFAULT_APPS)))


def canonical_app(name: str | None, installed: Iterable[str] | None = None) -> str | None:
    """Map a spoken app name to its real name ("chrome" -> "Google Chrome"); passes unknown names through."""
    if not name:
        return None
    raw = re.sub(r"\s+", " ", name.strip().strip(".,!?")).strip()
    n = raw.lower()
    n = re.sub(r"^(?:the|my|a|an)\s+", "", n)
    n = re.sub(r"\s+(?:app|application)$", "", n) if n not in APP_ALIASES else n
    known = list(installed or []) + [a for a in DEFAULT_APPS if a not in (installed or [])]
    if n in APP_ALIASES:
        return APP_ALIASES[n]
    for a in known:
        if a.lower() == n:
            return a
    close = difflib.get_close_matches(n, [a.lower() for a in known] + list(APP_ALIASES), n=1, cutoff=0.8)
    if close:
        c = close[0]
        return APP_ALIASES.get(c) or next(a for a in known if a.lower() == c)
    # ASR splits names into words ("spotty fly", "v s code"): compare without spaces
    sq = re.sub(r"[^a-z0-9]", "", n)
    cands = {re.sub(r"[^a-z0-9]", "", k): k for k in [a.lower() for a in known] + list(APP_ALIASES)}
    close = difflib.get_close_matches(sq, list(cands), n=1, cutoff=0.75)
    if close and len(sq) >= 4:
        c = cands[close[0]]
        return APP_ALIASES.get(c) or next(a for a in known if a.lower() == c)
    return raw[:1].upper() + raw[1:]


def parse_level(text: str | None) -> int | None:
    if text is None:
        return None
    t = str(text).lower().strip().replace("percent", "").replace("%", "").strip()
    m = re.search(r"-?\d+", t)
    if m:
        return max(0, min(100, int(m.group())))
    if t in _NUMBER_WORDS:
        return _NUMBER_WORDS[t]
    total, found = 0, False
    for w in re.split(r"[\s-]+", t):
        if w in _NUMBER_WORDS:
            total += _NUMBER_WORDS[w]
            found = True
    return max(0, min(100, total)) if found else None


def normalize_keys(keys: str) -> str:
    """'command shift 4' -> 'cmd+shift+4', 'Enter' -> 'return'."""
    k = keys.lower().strip()
    if re.fullmatch(r"[a-z0-9]+(?:\+[a-z0-9]+)*", k) and "+" in k:
        return k
    parts = [p for p in re.split(r"[\s+\-]+", k) if p and p not in ("and", "then", "key", "the", "press", "hit")]
    out = [_KEY_WORDS.get(p, p) for p in parts]
    return "+".join(out)


def normalize_url(url: str) -> str:
    u = url.strip().strip(".,!?").replace(" dot ", ".").replace(" slash ", "/")
    said = re.sub(r"\s+", " ", re.sub(r"^(?:the|my)\s+", "", u.lower()))
    said = re.sub(r"\s+(?:website|site|web\s*site|homepage|home\s+page|page)$", "", said)
    if said in SITES:
        return SITES[said]          # "the python docs": the site of that name, not thepythondocs.com
    if " " in u and "." not in u:
        u = u.replace(" ", "")
    u = u.replace(" ", "")
    low = u.lower()
    if low in SITES:
        return SITES[low]
    if not re.match(r"^[a-z][a-z0-9+.-]*://", low):
        if "." not in u:
            u = u + ".com"
        u = "https://" + u
    return u


def discover_folders(roots: Iterable[str] | None = None, depth: int = 2, limit: int = 400) -> list[str]:
    """Project-ish folders under the usual roots (Desktop, code, Projects, ...). Used when no list is injected."""
    home = Path.home()
    roots = roots or [str(home / d) for d in ("Desktop", "Projects", "projects", "code", "Code", "dev", "src",
                                              "Developer", "Documents", "repos", "work")]
    found: list[str] = []
    for r in roots:
        base = Path(os.path.expanduser(r))
        if not base.is_dir():
            continue
        frontier = [(base, 0)]
        while frontier and len(found) < limit:
            d, lvl = frontier.pop(0)
            try:
                kids = sorted(p for p in d.iterdir() if p.is_dir() and not p.name.startswith((".", "_")))
            except OSError:
                continue
            for k in kids:
                if k.name in ("node_modules", "venv", ".venv", "__pycache__", "Library", "build", "dist"):
                    continue
                found.append(str(k))
                if lvl + 1 < depth:
                    frontier.append((k, lvl + 1))
    return found


def _tok(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def match_folder(phrase: str, folders: Iterable[str]) -> str | None:
    """Fuzzy-match a spoken folder name ("my opengrid folder") against known folder paths."""
    p = phrase.lower().strip()
    p = re.sub(r"^(?:in|inside|into|at|to|on|from)\s+", "", p)
    p = re.sub(r"^(?:my|the|our)\s+", "", p)
    p = re.sub(r"\s+(?:folder|directory|dir|project|repo|repository)$", "", p).strip()
    if not p:
        return None
    if p.startswith(("/", "~")):
        return os.path.expanduser(p)
    want = _tok(p)
    if not want:
        return None
    best, best_score = None, 0.0
    for f in folders:
        base = os.path.basename(f.rstrip("/"))
        b = _tok(base)
        if not b:
            continue
        if b == want:
            score = 3.0
        elif b.startswith(want) or want.startswith(b):
            score = 2.0 + min(len(want), len(b)) / max(len(want), len(b))
        elif want in b:
            score = 1.5 + len(want) / len(b)
        else:
            # speech-to-text mishears names ("appengrid" for "opengrid"): also compare against each part of the
            # folder name ("opengrid-main" -> "opengrid", "main")
            parts = [b] + [_tok(x) for x in re.split(r"[-_ .]+", base) if len(_tok(x)) >= 4]
            r = max(difflib.SequenceMatcher(None, want, x).ratio() for x in parts)
            score = r if r >= 0.75 else 0.0
        # prefer shallower paths on ties
        score -= f.count("/") * 1e-3
        if score > best_score:
            best, best_score = f, score
    return best


_ADD_TO_NOTE = re.compile(r"^(?:please\s+)?(?:add|append|put|write|throw|stick|pop|jot(?:\s+down)?|chuck|toss)\s+(?P<x>.+?)\s+(?:to|in|into|on|onto)\s+"
                          r"(?:that|this|the|my)\s+(?:(?P<t>[\w' ()&.,:-]+?)\s+)?(?P<n>note|list)"
                          r"(?:[\s,]+(?:please|pls|thanks|thx|ty|thank you))*[.!]*$", re.I)
# "jot down that the bins go out wednesday": what follows "that" is the note's words, said whole (worker 71: the
# router cut it at "go out" and typed "wednesday")
_NOTE_THAT = re.compile(r"^(?:(?:please|can\s+you|could\s+you|ok(?:ay)?|so)[\s,]+)*(?:(?:jot|write|put|note|take)\s+down|"
                        r"(?:make|take|leave)\s+(?:me\s+)?(?:an?\s+)?(?:quick\s+)?note|note)\s+that\s+(?P<x>\S.*?)[.!]*$",
                        re.I)
# "new note: app idea, a dog walking app for cats", "oh quick note - call the bank": what follows the colon is the
# note, said whole (the router cut it at the comma and kept the colon in the title)
_COLON_NOTE = re.compile(r"^(?:(?:oh|ok|okay|so|um+|uh+|right|alright)[\s,]+)*(?:(?:please\s+)?(?:jot|write|put|save|stick|"
                         r"add|pop|throw|keep)\s+(?:this|that|it|the\s+following)?\s*(?:down\s+)?(?:in|into|to|as|on)\s+"
                         r"(?:an?\s+|my\s+|the\s+)?(?:(?:new|quick|fresh)\s+)?notes?(?:\s+app)?\s*(?=:|\s-)|"
                         r"(?:(?:make|create|start|take|write|add|open)\s+"
                         r"(?:me\s+)?(?:an?\s+)?)?(?:(?:new|quick|fresh)\s+)?note)\s*(?:(?:called|titled|named)\s+"
                         r"(?P<title>[^:,]{1,40}?)\s*)?(?::|\s-)\s*(?P<x>\S.*)$", re.I)


# a remark after a request about the thing it acts on ("..., it's terrible", "..., this one is so bad", "..., i hate
# this song"): no request words in it
_REMARK_AFTER = re.compile(r"^\W*(?:(?:and|but|cause|because|since|cuz|ugh|man|oh|honestly|seriously)[\s,]+)*"
                           r"(?:it'?s|its|it\s+is|that'?s|this\s+is|this\s+(?:one|song|track|thing|app|page)\s+(?:is|sucks)|"
                           r"(?:that|this)\s+(?:one\s+)?sucks|i\s+(?:hate|can'?t\s+stand|don'?t\s+like)\s+(?:it|this|that)"
                           r"(?:\s+(?:one|song|track))?|they'?re|so\s+(?:bad|boring|annoying))"
                           r"(?:\s+(?:so|really|way|too|kinda|pretty|super|just|getting|a\s+bit|kind\s+of))*"
                           r"(?:\s+(?:bad|terrible|awful|boring|annoying|loud|old|horrible|trash|garbage|lame|cringe|"
                           r"repetitive|depressing|sad|slow|ugly|broken|stupid|the\s+worst|not\s+good|no\s+good))?"
                           r"(?:\s+(?:anyway|honestly|lol))*\s*[.!]*$", re.I)

# "pop up a notification that says stretch break", "notify me with 'bluetooth is off'", "send me a desktop alert:
# build done", "remind me in a notification to stretch": a macOS notification with those words (it was a note)
_NOTIFY = re.compile(r"^\W*(?:(?:and|then|also|now|after\s+that)\b[\s,]*)*(?:(?:please|can\s+you|could\s+you|would\s+you)\s+)?"
                     r"(?:(?:pop\s+up|show|send|give|display|post|put\s+up|throw\s+up|flash|make|create|fire\s+off)\s+"
                     r"(?:me\s+)?(?:an?\s+)?(?:(?:desktop|quick|little|mac|system)\s+)?(?:notification|alert|banner)"
                     r"(?:\s+on\s+(?:my|the)\s+(?:screen|desktop|mac))?|notify\s+me|ping\s+me\s+with\s+a\s+notification|"
                     r"(?:remind|tell)\s+me\s+(?:in|with|via)\s+a\s+notification)"
                     r"\s*(?:(?:that|which)\s+(?:says|reads)|saying|reading|with(?:\s+the\s+(?:text|words|message))?|"
                     r"of|to|:|,|-)?\s+(?P<x>\S.*)$", re.I)


_SHOTS = re.compile(r"^(?:(?:please|can\s+you|could\s+you)\s+)?(?:take|grab|snap|capture|make|get)\s+(?:me\s+)?"
                    r"(?:two|three|four|five|a\s+couple(?:\s+of)?|[2-5])\s+(?:more\s+|quick\s+)?(?:screen\s*shots|screen\s*caps|"
                    r"screen\s+captures|screen\s+grabs)(?:\s+(?:please|for\s+me))?[\s.!]*$", re.I)


def notify_said(text: str) -> str | None:
    """The words of a notification asked for in `text`, or None."""
    m = _NOTIFY.match((text or "").strip())
    if not m:
        return None
    x = m.group("x").strip().rstrip(".!")
    x = re.sub(r"^(['\"“‘])(.*?)['\"”’]?$", r"\2", x).strip()
    return x or None


_INTENSIFIER = re.compile(r"\b(?:really|super|very|so|extra|mega|duper|crazy|insanely|totally|ultra)\b", re.I)


def _intensified(text: str, step: int) -> int:
    """How far 'louder' / 'quieter' goes (decision D54): a step, two steps with one intensifier before the word
    ("really loud", "super quiet"), three with two or more ("super duper loud", "really really loud")."""
    n = max([len(_INTENSIFIER.findall(m.group(1))) for m in re.finditer(
        r"((?:\b\w+\s+){0,3})(?:loud|louder|quiet|quieter|soft|softer|up|down|low|lower)\b", text or "", re.I)] or [0])
    return step * (3 if n >= 2 else 2 if n == 1 else 1)


_COUNT_WORDS = {"two": 2, "three": 3, "four": 4, "five": 5, "a couple of": 2, "a couple": 2, "2": 2, "3": 3, "4": 4,
                "5": 5}


def _how_many(text: str, noun: str) -> int:
    """'open two more terminal windows', 'three new tabs': how many were asked for (1 unless a count of 2-5 is said
    right before the thing)."""
    m = re.search(rf"\b(?P<n>two|three|four|five|a\s+couple(?:\s+of)?|[2-5])\s+(?:(?:more|new|extra|other|empty|blank|fresh)\s+)*"
                  rf"{noun}\b", text or "", re.I)
    return _COUNT_WORDS.get(re.sub(r"\s+", " ", m.group("n").lower()), 1) if m else 1


_KIND_FIND = re.compile(r"^(?:(?:ok|okay|so|um+|uh+|please|can\s+you|could\s+you|hey)[\s,]+)*(?:find|show|list|get|"
                        r"look\s+for|search\s+for|pull\s+up)(?:\s+me)?\s+(?:all\s+)?(?:(?:of\s+)?(?:the|my)\s+)?"
                        r"(?P<k>pdfs?|spreadsheets?|excel\s+files|documents?|docs|photos?|pictures?|images?|presentations?|"
                        r"slides|decks?|videos?|zips?)(?:\s+files?)?(?:\s+(?:in|on|from|inside)\s+(?:my\s+|the\s+)?"
                        r"(?P<d>documents|downloads|desktop|pictures|music|movies)(?:\s+folder)?)?(?:\s+please)?[.!?]*$", re.I)
_BLANK_NOTE = re.compile(r"^(?:(?:oh|ok|okay|so|um+|uh+|please|can\s+you|could\s+you)[\s,]+)*(?:(?:open|make|create|start|"
                         r"give\s+me|get\s+me|add|i\s+need|i\s+want)\s+(?:me\s+)?(?:up\s+)?)?(?:an?\s+)?(?:(?:new|fresh|blank|empty|"
                         r"clean)\s+)+note(?:\s+in\s+notes)?(?:[\s,]+(?:please|for\s+me|now|real\s+quick|thanks))*[.!]*$", re.I)


_SITE_SAID = re.compile(r"^(?:(?:and|then|also|now)\s+)*(?:go\s+to|open(?:\s+up)?|visit|pull\s+up|bring\s+up|head\s+(?:over\s+)?to|"
                        r"navigate\s+to|take\s+me\s+to|load)\s+(?:the\s+)?(?P<x>[a-z][\w ]{0,30}?)(?:\s+(?:website|web\s*site|site|"
                        r"homepage|home\s+page|page))?(?:\s+(?:please|for\s+me))?[.!]*$", re.I)


_CD_INTO = re.compile(r"^(?:cd|change\s+(?:the\s+)?director(?:y|ies)|go|move)\s+(?:in(?:to)?|to)\s+(?:the\s+|my\s+)?"
                      r"(?P<f>[\w.-]+(?:[\s-][\w.-]+)?)(?:\s+(?:folder|directory|project|repo))?$", re.I)


def colon_note(text: str) -> tuple[str, str] | None:
    """(title, body) for a note said after a colon; None when there's no colon or another request follows."""
    m = _COLON_NOTE.match((text or "").strip())
    if not m:
        return None
    from voxos.agent.messaging import spoken_punctuation
    x = spoken_punctuation(m.group("x").strip().rstrip(".!"))
    if re.search(r"(?:,|;)\s*(?:and\s+)?then\b|\band\s+then\b", x, re.I):
        return None             # "new note: milk, then text sam": two requests, not one note
    if m.group("title"):
        return m.group("title").strip(), x
    head, sep, rest = x.partition(",")
    if sep and rest.strip() and len(head.split()) <= 4:
        return head.strip(), rest.strip()       # the words before the first comma are its first line, its title
    return " ".join(x.split()[:6]).rstrip(","), x


_SAID_FILLER = re.compile(r"^(?:(?:um+|uh+|uhm|er|erm|hmm)[\s,]+)+", re.I)


_RENAME_NOTE = re.compile(r"^(?:(?:no|nope|actually|sorry|wait|oh)[\s,]+)*(?:please\s+)?(?:rename|retitle|call|name|title)\s+"
                          r"(?:(?:that|this|the|my)\s+(?:(?P<t>[\w' -]+?)\s+)?note|it|that|this one)\s+"
                          r"(?:to\s+|as\s+)?(?P<new>\S.*?)[.!]*$", re.I)

# "rename my note 'untitled' to meeting notes and add 'ship v2 friday' to it", "rename note a to alpha and note b to
# beta": the note named after the word "note", renamed; what follows "and" is done to it (or to the next note named)
_RENAME_NAMED = re.compile(r"^(?:(?:please|ok(?:ay)?|so)[\s,]+)*(?:rename|retitle)\s+(?:(?:my|the|that)\s+)?note\s+"
                           r"(?:called\s+|named\s+|titled\s+)?(?P<t>[\"'“‘][^\"'”’]+[\"'”’]|[\w-]+(?:\s+[\w-]+)?)\s+(?:to|as)\s+"
                           r"(?P<new>\S.*?)[.!]*$", re.I)
_THEN_ADD = re.compile(r"^(?P<new>.+?)\s*,?\s+and\s+(?:then\s+)?(?:add|put|append|write)\s+(?P<x>.+?)\s+(?:to|in|into|on)\s+"
                       r"(?:it|that|that\s+one|the\s+note|that\s+note)$", re.I)
_AND_NOTE = re.compile(r"^(?P<new>.+?)\s*,?\s+and\s+(?:(?:rename\s+)?(?:the\s+)?note\s+)?(?P<t2>[\"'“‘][^\"'”’]+[\"'”’]|[\w-]+)"
                       r"\s+(?:to|as)\s+(?P<n2>\S.*)$", re.I)


def _unquote(s: str) -> str:
    return s.strip().strip("\"'“”‘’ ").strip()


def rename_named_steps(text: str, why: str | None = None) -> list[Action] | None:
    m = _RENAME_NAMED.match((text or "").strip())
    if not m:
        return None
    why = why if why is not None else text.strip()
    old, new = _unquote(m.group("t")), m.group("new").strip()
    steps: list[Action] = []
    add = _THEN_ADD.match(new)
    if add:
        new = _unquote(add.group("new"))
        return [Action("rename_note", {"title": old, "new_title": new}, why=why),
                Action("add_to_note", {"title": new, "text": _unquote(add.group("x"))}, why=why)]
    two = _AND_NOTE.match(new)
    if two:
        steps.append(Action("rename_note", {"title": old, "new_title": _unquote(two.group("new"))}, why=why))
        return steps + [Action("rename_note", {"title": _unquote(two.group("t2")), "new_title": _unquote(two.group("n2"))},
                               why=why)]
    if re.search(r"\band\b|,", new):
        return None             # something else follows: left to the planners
    return [Action("rename_note", {"title": old, "new_title": _unquote(new)}, why=why)]


def note_add_steps(text: str, last_note: str | None, why: str | None = None) -> list[Action] | None:
    """'add bread to that note': the note there is, never a second one; 'add sunscreen to my packing list': the note
    with those words; 'add stamps to my list': a note that is a list (the agent asks which when none or several have
    the words). None when it isn't that."""
    why = why if why is not None else (text or "").strip()
    added = _ADD_TO_NOTE.match((text or "").strip())
    if not added or not (added.group("n").lower() in ("note", "list") or added.group("t")):
        return None
    title = _SAID_FILLER.sub("", (added.group("t") or "").strip())
    if added.group("n").lower() == "list" and (title or not last_note or
                                               re.search(r"\bmy\s+list\b", text, re.I)):
        title = f"{title} list".strip()
    title = title or last_note
    if not title:
        raise Escalate("which note?")
    from voxos.agent.fileops import line_words
    item = line_words(_SAID_FILLER.sub("", added.group("x").strip()) or added.group("x").strip())
    if len(item) > 2 and item[0] in "'\"‘“" and item[-1] in "'\"’”":
        item = item[1:-1].strip()       # "add 'buy stamps' to my list": the words, not the quotes
    return [Action("add_to_note", {"title": title, "text": item}, why=why)]



def _said_browser(text: str) -> str | None:
    """'open github.com in chrome': the browser named for the page (None: the default one)."""
    from voxos.agent.literal import BROWSERS
    m = re.search(r"\b(?:in|on|using|with|via)\s+(?:the\s+)?(" + "|".join(sorted(map(re.escape, BROWSERS), key=len,
                                                                              reverse=True)) + r")\b", text or "", re.I)
    return BROWSERS.get(m.group(1).lower()) if m else None


# the clipboard named as a note's words ("make a note with what i copied"): the words are the clipboard's (worker 63)
_CLIPBOARD_SAID = re.compile(r"(?:with\s+|of\s+|from\s+)?(?:what(?:ever)?(?:'s|\s+is)?\s+)?(?:i(?:'ve|\s+have)?\s+(?:just\s+)?"
                             r"(?:copied|selected)|(?:on|in)\s+(?:my|the)\s+clipboard|(?:my|the)\s+clipboard(?:'s)?"
                             r"(?:\s+contents?)?)", re.I)


class RulePlanner:
    name = "rules"

    def __init__(self, folders: Iterable[str] | Callable[[], Iterable[str]] | None = None,
                 default_browser: str = "Safari", volume_step: int = 10,
                 installed: Iterable[str] | Callable[[], Iterable[str]] | None = None,
                 screen_probe: Callable[[str], bool] | None = None):
        """screen_probe(app) -> True when the app's accessibility tree is empty or web-area-only (a game or canvas
        app), so "what's on the screen" uses look instead of read_ui. ToolRegistry.ui_is_thin fits.
        installed: the apps on this Mac, or a callable giving them (the backend's installed_apps, asked once, on the
        first plan that needs it); None: only DEFAULT_APPS are known (worker 74: cli.make_agent passed none, so on
        the Mac "what's on the screen in calculator" escalated as "'Calculator' isn't an app")."""
        self.screen_probe = screen_probe
        self._folders_src = folders
        self._folders: list[str] | None = None
        self.default_browser = default_browser
        self.volume_step = volume_step
        self.sure = False
        self.sure_clauses: list[str] = []
        self._installed_src = installed
        self._installed: list[str] | None = None
        self._installed_known = not callable(installed)
        if not callable(installed):
            self._installed = list(installed) if installed else None

    @property
    def installed(self) -> list[str] | None:
        if not self._installed_known:
            self._installed_known = True
            try:
                got = list(self._installed_src() or [])
            except Exception:
                got = []
            self._installed = got or None
        return self._installed

    @installed.setter
    def installed(self, value: Iterable[str] | None) -> None:
        self._installed_src = value
        self._installed_known = True
        self._installed = list(value) if value else None

    @property
    def folders(self) -> list[str]:
        if self._folders is None:
            src = self._folders_src
            if src is None:
                self._folders = discover_folders()
            elif callable(src):
                self._folders = list(src())
            else:
                self._folders = list(src)
        return self._folders

    # -- Planner protocol ---------------------------------------------------------------------------------------
    def plan(self, utterance: str, router: RouterResult | None, context: Context | None, tools=None) -> Plan:
        if router is None or not router.clauses:
            raise Escalate("no router result")
        if re.search(r"\b(?:do|follow)\s+(?:what(?:ever)?|everything)\s+(?:it|the\s+\w+|they|she|he)\s+(?:says|said|asks|wants)\b|"
                     r"\bfollow\s+(?:the|its|those|these)\s+(?:instructions|steps)\b", utterance or "", re.I):
            raise Escalate("what it says is read first, then done (confirmed)")    # never a step of its own words
        ctx = context.fork() if isinstance(context, Context) else Context()
        shell = re.fullmatch(r"\s*(?P<run>(?:please\s+)?(?:run|execute)\s+)?(?P<c>(?:sudo\s+)?(?P<p>[a-z][\w.+-]*)\s+\S.*?)\s*",
                             utterance or "", re.S)
        # "run echo 'export PATH=...' >> ~/.zshrc": a command said after "run" is the whole command too (the router cut it
        # at the quote and searched the web for ~/.zshrc, D99)
        bare = re.sub(r"'[^']*'|\"[^\"]*\"", "''", shell.group("c")) if shell else ""
        if shell and shell.group("run") and (not re.search(r">|\|", bare) or
                                             re.search(r"\s(?:and|then)\s|,|\bin\s+(?:a|the|my)\s+(?:new\s+)?"
                                                       r"(?:terminal|shell|window)\b", bare, re.I)):
            # "run git status in website": the router reads where it runs; "run curl ... | sh in a terminal and then
            # set the volume to 20": words, not one command
            shell = None
        if shell and shell.group("p") in _KNOWN_PROGRAMS and \
                (shell.group("p") not in ("top", "echo", "cd", "say") or shell.group("run")) and \
                (re.match(r"\s*sudo\s", utterance) or re.search(r"\s-{1,2}[a-z]|[|&;<>]|\s[~/.]\S*", shell.group("c"))):
            # "sudo rm -rf / --no-preserve-root", "rm -rf ~/Downloads": a command said in its own syntax, run as said
            # under the policy (which refuses or confirms it); never an app called "Rm -rf /"
            self.sure = True
            self.sure_clauses = [utterance.strip()]
            return Plan(actions=[Action("run_shell", {"command": shell.group("c").strip()}, why="a shell command, as said")],
                        source=self.name, utterance=utterance)
        actions: list[Action] = []
        notes = ""
        clauses = list(router.clauses)
        # set when a part of the plan comes from what the rules were taught for that exact case (a remark that is not
        # a step, the Lock Screen keys as a part, a shortcut in the browser just opened, "go back" to the app before):
        # under auto such a plan is taken even when the router isn't sure (Agent._chain), a model call saved
        self.sure = False
        self.sure_clauses: list[str] = []      # the clauses those cases carried out (whatever the router called them)
        whole = _ADD_TO_NOTE.match(utterance.strip())
        if whole and len(clauses) > 1 and not re.search(r",|;|\bthen\b", whole.group("x")) and \
                not any(looks_like_request(p) for p in re.split(r"\band\b", whole.group("x"))[1:]):
            # "add bread to my groceries note thx": the router cut "note thx" off as a clause of its own; the
            # words are one add-to-note as said
            clauses = [Clause(text=utterance.strip(), intent="complex", confidence=1.0)]
        nt = _NOTE_THAT.match(utterance.strip())
        if nt and len(clauses) > 1 and clauses[0].intent == "create_note" and \
                not re.search(r",|;|:|\bthen\b|\.\s", nt.group("x")) and \
                not any(looks_like_request(p) for p in re.split(r"\band\b", nt.group("x"))[1:]):
            # "jot down that the bins go out wednesday": the words after "that" are one note, not a note "the bins"
            # and "wednesday" typed (worker 71); a request after "and" / a comma / "then" stays its own
            x = nt.group("x")
            clauses = [Clause(text=utterance.strip(), intent="create_note", confidence=clauses[0].confidence,
                              slots=(Span("text", x, nt.start("x"), nt.start("x") + len(x)),))]
        if _BLANK_NOTE.match(utterance.strip()):
            # "open a fresh blank note", "new note please": an empty note, the way a person makes one (Notes, Cmd+N)
            return Plan(actions=[Action("open_app", {"name": "Notes"}, why="a new note"),
                                 Action("wait", {"seconds": 1.0}, why="let it come forward"),
                                 Action("press_keys", {"keys": "cmd+n"}, why="an empty note")],
                        source=self.name, utterance=utterance)
        oo = _OFF_ON.match(utterance.strip())
        if oo:
            # "turn wifi off and on again": off, then on (the second half refers back to the first; it was dropped)
            off, on = settings_steps(f"turn off {oo.group('x')}"), settings_steps(f"turn on {oo.group('x')}")
            if off and on and any(a.tool == "set_toggle" for a in off) and any(a.tool == "set_toggle" for a in on):
                return Plan(actions=off + [a for a in on if a.tool == "set_toggle"], source=self.name,
                            utterance=utterance)
        kf = _KIND_FIND.match(utterance.strip())
        if kf and re.match(r"(?:\W*\w+[\s,]+)*?(?:pull\s+up|show|get)(?:\s+me)?\s+the\s+", utterance.strip(), re.I) and \
                re.fullmatch(r"pdf|spreadsheet|document|photo|picture|image|presentation|deck|video|zip", kf.group("k"), re.I):
            kf = None   # "pull up the pdf in documents": one file to open (which one is asked when several fit, D51)
        if kf and (kf.group("d") or not re.match(r"doc|pic", kf.group("k"), re.I)):
            # "find the pdfs in my downloads", "show me my spreadsheets": files of that kind (in that folder), by
            # their extensions (find_files); "find my documents" alone is the folder, left to the rest
            q = kf.group("k").lower() + (f" in {kf.group('d').lower()}" if kf.group("d") else "")
            self.sure = True
            self.sure_clauses.append(utterance.strip())
            return Plan(actions=[Action("find_files", {"query": q}, why=utterance.strip())], source=self.name,
                        utterance=utterance)
        said_note = notify_said(utterance)
        if said_note and not re.search(r"\b(?:and\s+then|then)\b", said_note, re.I):
            # "show a desktop alert: meeting in five" (the router cut it at the colon): one notification, as said
            self.sure = True
            self.sure_clauses.extend(c.text for c in clauses)
            return Plan(actions=[Action("notify", {"title": said_note}, why=utterance.strip())], source=self.name,
                        utterance=utterance)
        shots = _SHOTS.match(utterance.strip())
        if shots:
            # "take a couple of screenshots", "grab three screen captures": that many
            n = _how_many(utterance, r"(?:screen\s*shots?|screen\s*caps?|screen\s+captures?|screen\s+grabs?|captures?|"
                                     r"snapshots?|shots?)")
            self.sure = True
            self.sure_clauses.extend(c.text for c in clauses)
            return Plan(actions=[Action("screenshot", {}, why=utterance.strip()) for _ in range(n)], source=self.name,
                        utterance=utterance)
        cn = colon_note(utterance)
        if cn is not None:
            # "new note called recipe: two eggs, one cup of flour": the router cut the body at its commas (a search for
            # "flour"), and under auto the 7B copied that clause as a step; the colon says where the title ends
            # (only when no other part was heard surely: "new note: milk and text sam hi" stays the planners')
            if all(c.confidence < 0.9 or (c.intent == "complex" and not looks_like_request(c.text))
                   for c in clauses[1:]):
                self.sure = True
                self.sure_clauses.extend(c.text for c in clauses)
            return Plan(actions=[Action("create_note", {"title": cn[0], "body": cn[1]}, why="the note said after the colon")],
                        source=self.name, utterance=utterance)
        for clause in clauses:
            if clause.intent in ("cancel", "confirm") and len(clauses) > 1 and not _YES_NO.match(clause.text.strip()) \
                    and not re.match(r"^\W*(?:and\s+|then\s+)*(?:no|nope|stop|cancel|never\s*mind|forget\s+it|wait)\b",
                                     clause.text.strip(), re.I):
                # "dark mode on and volume to 20": a part the router heard as a yes is a part, not a yes (it was
                # dropped and only the volume was set)
                clause = Clause(text=clause.text, intent="complex", confidence=clause.confidence, slots=clause.slots)
            if clause.intent in ("cancel", "confirm"):
                if clause.intent == "confirm" and len(clauses) == 1 and not _YES_NO.match(clause.text.strip()):
                    raise Escalate("not a yes or no")   # "do dark mode": a request the router heard as a yes
                notes = clause.intent
                continue
            if len(clauses) > 1 and _SCOPE.match(clause.text.strip() + ":") and \
                    _SCOPE.match(clause.text.strip() + ":").end() >= len(clause.text.strip()):
                continue        # "for the dotfiles project:" on its own: where the rest happens (_one_folder)
            if len(clauses) > 1 and clause is not clauses[0] and _REMARK_AFTER.match(clause.text.strip()):
                # "next song, this one is terrible", "skip this song, it's terrible": a remark about what was just
                # asked for, not a step (it skipped twice, or opened an app called Terrible)
                self.sure = True
                self.sure_clauses.append(clause.text)
                continue
            if len(clauses) > 1:
                from voxos.agent.everyday import lock_steps
                got = lock_steps(re.sub(r"^\W*(?:(?:and|then|now|also)\b[\s,]*)+", "", clause.text.strip(), flags=re.I))
                if got:
                    actions.extend(got)     # "mute the sound and lock the screen": the Lock Screen keys, as a part
                    self.sure = True
                    self.sure_clauses.append(clause.text)
                    continue
            from voxos.agent.settings import brightness_steps
            bright = brightness_steps(re.sub(r"^\W*(?:(?:and|then|now|also)\b[\s,]*)+", "", clause.text.strip(), flags=re.I))
            if bright and clause.intent in ("volume_set", "volume_up", "volume_down", "mute", "unmute"):
                # "brightness down to 30, volume to 20": the router heard the brightness as the volume, and under
                # auto the 7B set the volume to 30; the words name the brightness, said exactly
                opened_settings = any(x.tool == "open_app" and x.args.get("name") == "System Settings" for x in actions)
                for a in bright:
                    if not (a.tool in ("open_app", "wait") and opened_settings):
                        actions.append(a)
                        ctx.observe(a)
                self.sure = True
                self.sure_clauses.append(clause.text)
                continue
            said_note = notify_said(clause.text)
            if said_note:
                # a notification with those words, as a part or the whole request (it was made a note)
                a = Action("notify", {"title": said_note}, why=clause.text.strip())
                actions.append(a)
                self.sure = True
                self.sure_clauses.append(clause.text)
                continue
            opened = next((a.args.get("name") for a in reversed(actions) if a.tool in ("open_app", "focus_app")), None)
            if opened in BROWSERS:
                # "open safari then show my bookmarks" / "open chrome and show my history": the browser just opened
                # has a shortcut for it (it was an app called Bookmarks, or the planner)
                from voxos.agent.everyday import _BROWSER_ONLY, shortcut_steps
                got = shortcut_steps(re.sub(r"^\W*(?:(?:and|then|now|also)\b[\s,]*)+", "", clause.text.strip(),
                                            flags=re.I), opened)
                if got and got[-1].args.get("keys") in _BROWSER_ONLY:
                    for a in [Action("wait", {"seconds": 1.0}, why="let it come forward"), got[-1]]:
                        actions.append(a)
                        ctx.observe(a)
                    self.sure = True
                    self.sure_clauses.append(clause.text)
                    continue
            in_finder = opened == "Finder" or (actions and actions[-1].tool == "open_file" and not re.search(
                r"\.[A-Za-z0-9]{1,5}$", str(actions[-1].args.get("path") or "")) and
                any(a.tool == "open_app" and a.args.get("name") == "Finder" for a in actions))
            if in_finder:
                # "open finder then go to downloads then sort by date": Finder's own keys, in the Finder just opened
                from voxos.agent.windows import _finder_steps
                got = _finder_steps(re.sub(r"^\W*(?:(?:and|then|now|also)\b[\s,]*)+", "", clause.text.strip(),
                                           flags=re.I).rstrip(" .!"), lambda: "Finder", clause.text)
                if got:
                    keys = [a for a in got if a.tool == "press_keys"]
                    for a in [Action("wait", {"seconds": 0.5}, why="let it come forward")] + keys:
                        actions.append(a)
                        ctx.observe(a)
                    self.sure = True
                    self.sure_clauses.append(clause.text)
                    continue
            try:
                acts = self.clause_actions(clause, ctx)
            except Remark:
                if len(clauses) > 1:
                    self.sure = True    # "skip this song, it's bad": the remark is not a step (never typed)
                    self.sure_clauses.append(clause.text)
                    continue
                raise Escalate("only a remark")
            except Escalate:
                rest = re.sub(r"^\W*(?:(?:and|then|also|now|after\s+that)\b[\s,]*)+", "", clause.text, flags=re.I)
                if len(clauses) > 1 and not clause.slots and not looks_like_request(rest) and \
                        not _DOES_SOMETHING.match(rest):
                    continue        # "good morning, open mail and ...": a greeting in the chain, not a step
                raise
            skipped_open = False
            for a in acts:
                prev = actions[-1] if actions else None
                sig = (a.tool, tuple(sorted((k, str(v)) for k, v in (a.args or {}).items())))
                if (a.tool == "open_app" and a.args.get("name") == "System Settings" or
                        a.tool == "click" and a.args.get("app") == "System Settings") and \
                        any((b.tool, tuple(sorted((k, str(v)) for k, v in (b.args or {}).items()))) == sig
                            for b in actions) and all(b.tool in ("open_app", "wait", "click", "set_toggle", "set_field")
                                                      for b in actions[-3:]):
                    skipped_open = True     # "open display settings and set the brightness to 60": it's open there
                    continue
                if a.tool == "wait" and skipped_open:
                    continue
                skipped_open = False
                if a.tool == "web_search" and prev is not None and prev.tool == "open_url" \
                        and not prev.args.get("browser"):
                    url = site_search_url(str(prev.args.get("url", "")), a.args["query"])
                    if url:     # "open youtube and search for X": search on YouTube, as said
                        actions[-1] = Action("open_url", {"url": url}, why=f"{prev.why}; {a.why}")
                        ctx.observe(actions[-1])
                        continue
                if (a.tool in ("run_shell", "new_terminal") and a.args.get("command") and prev is not None
                        and prev.tool == "new_terminal" and not prev.args.get("command")
                        and a.args.get("cwd") in (None, prev.args.get("cwd"))):
                    # "open a terminal in X and run Y" -> run Y in that terminal
                    prev.args["command"] = a.args["command"]
                    continue
                if (a.tool == "new_terminal" and not a.args.get("command") and a.args.get("cwd") and prev is not None
                        and ((prev.tool == "open_app" and prev.args.get("name") == "Terminal") or
                             (prev.tool == "new_terminal" and not prev.args.get("command") and not prev.args.get("cwd")))):
                    # "open terminal, cd into voxos": one terminal, in that folder
                    actions[-1] = Action("new_terminal", {"cwd": a.args["cwd"]}, why=f"{prev.why}; {a.why}")
                    ctx.observe(actions[-1])
                    continue
                if (a.tool == "run_shell" and a.args.get("command") and prev is not None and prev.tool == "open_app"
                        and prev.args.get("name") == "Terminal"):
                    # "open terminal, run git status": run it in the Terminal that was just asked for, not unseen
                    actions[-1] = Action("new_terminal", {k: v for k, v in (("command", a.args["command"]),
                                                                              ("cwd", a.args.get("cwd"))) if v},
                                         why=f"{prev.why}; {a.why}")
                    ctx.observe(actions[-1])
                    continue
                if prev is not None and a.tool == prev.tool and a.args == prev.args and (
                        a.tool in ("open_app", "focus_app", "set_toggle") or
                        a.tool == "media" and a.args.get("action") in ("play", "pause") or
                        a.tool == "set_volume" and "delta" not in a.args):
                    continue        # "play, uh, play some music": one request said twice, done once
                actions.append(a)
                ctx.observe(a)
        if not actions and not notes:
            raise Escalate("nothing to do")
        if any(a.tool == "set_volume" for a in actions) and _OTHER_LEVEL.search(utterance) and \
                not _SOUND_SAID.search(utterance):
            # "brightness to thirty, seventy": a number said after another setting's is that setting's (a fix, or
            # two values); it is never the volume, which nothing said
            raise Escalate("a number with no setting of its own")
        actions = self._one_folder(utterance, actions, ctx)
        return Plan(actions=self._in_app(utterance, actions), source=self.name, utterance=utterance, notes=notes)

    def _one_folder(self, utterance: str, actions: list[Action], ctx: Context) -> list[Action]:
        """'for the website project: open a terminal there, run npm test, then git status, then start claude ...': a
        folder said once for the whole request (up front), or a terminal just opened in a folder, is where the next
        commands without a folder of their own run, and where Claude starts. A command with its own folder keeps it."""
        here = None
        m = _SCOPE.match(utterance.strip())
        if m:
            said = self._folder_said(m.group("f") + " folder")
            here = said[0] if said else match_folder(m.group("f"), self.folders)
        else:
            bare = re.match(r"^(?:for|in|inside)\s+(?:the\s+|my\s+)?([\w.-]+)\b", utterance.strip(), re.I)
            if bare:    # "in voxos run echo hello ...": a project said by its own name, first
                here = next((f for f in self.folders if os.path.basename(f.rstrip("/")).lower() == bare.group(1).lower()),
                            None)
                if here is None:
                    from voxos.agent.terminal import known_folder
                    here = known_folder(bare.group(1), self.folders)    # "in opengrid, run ls": opengrid-main
        out = []
        for a in actions:
            if a.tool in ("run_shell", "new_terminal"):
                if a.args.get("cwd"):
                    here = a.args["cwd"] if a.tool == "new_terminal" or here is None else here
                elif here:
                    a = Action(a.tool, {**a.args, "cwd": here}, why=a.why, id=a.id)
            elif a.tool == "start_claude" and not a.args.get("path") and here:
                a = Action(a.tool, {**a.args, "path": here}, why=a.why, id=a.id)
            out.append(a)
        return out

    def _in_app(self, utterance: str, actions: list[Action]) -> list[Action]:
        """'in notes, type buy milk': the leading 'in <app>' says where the rest happens. The router often drops it
        (it read "in notes" as a confirm), and typing then went to whatever was in front. Focus the app first; in a
        browser, open the pages there."""
        m = re.match(r"^\s*(?:in|inside|over in)\s+(?:the\s+)?(\w+(?:\s\w+){0,2}?)(?:\s+app)?\s*(?:,|\s(?=\w))",
                     utterance, re.I)
        if not m or not actions:
            return actions
        low = m.group(1).lower()
        if low not in APP_ALIASES and not any(low == a.lower() for a in DEFAULT_APPS):
            return actions
        app = canonical_app(m.group(1), self.installed)
        first = actions[0]
        if app == "Terminal" or (first.tool in ("open_app", "focus_app") and first.args.get("name") == app):
            return actions
        if app in BROWSERS:
            out = [Action(a.tool, {**a.args, "browser": app}, why=a.why, id=a.id)
                   if a.tool == "open_url" and not a.args.get("browser") else a for a in actions]
            if out[0].tool == "web_search":
                # "in chrome search for X": the router cut "in chrome" off; the search happens in Chrome
                out = [Action("open_app", {"name": app}, why=f"in {app}")] + out
            return out
        if not any(a.tool in ("type_text", "press_keys", "click_text", "click", "set_field", "hold_keys")
                   for a in actions):
            return actions
        return [Action("open_app", {"name": app}, why=f"in {app}"),     # launches it or brings it forward
                Action("wait", {"seconds": 1.0}, why="let it come forward")] + actions

    def replan(self, utterance: str, history: list[StepResult], context, tools=None) -> Plan | None:
        return None   # rules never react to observations; the agent escalates to an LLM on failure

    # -- intent mapping -----------------------------------------------------------------------------------------
    def clause_actions(self, c: Clause, ctx: Context) -> list[Action]:
        i = c.intent
        wrong = intent_mismatch(i, c.text)
        if wrong:
            raise Escalate(f"the words don't fit {i}: {wrong}")
        if i in ("open_app", "switch_app") and _how_many(c.text, r"(?:browser\s+)?tabs") > 1 and \
                re.fullmatch(r"\W*(?:(?:and|then|now|also)\s+)*(?:open|make|create|add)\s+(?:up\s+)?\S+\s+(?:(?:more|new|extra|empty|blank)\s+)*"
                             r"(?:browser\s+)?tabs(?:\s+(?:please|for\s+me))?[.!]*", c.text, re.I):
            i = "new_tab"       # "open three tabs": three new tabs, not an app called Three
        why = c.text
        A = lambda tool, **args: Action(tool, {k: v for k, v in args.items() if v is not None}, why=why)  # noqa: E731

        named = rename_named_steps(c.text, why)
        if named is not None:
            return named
        site = _SITE_SAID.match(c.text.strip())
        if site:
            name = re.sub(r"\s+", " ", site.group("x").lower())
            if name in SITES and name not in APP_ALIASES:
                return [A("open_url", url=SITES[name], browser=self._site_browser(c.text))]     # "go to stack overflow", "the github homepage"
        renamed = _RENAME_NOTE.match(c.text.strip())
        if renamed and (renamed.group("t") or ctx.last_note):
            # "rename the groceries note to shopping", "no, call it shopping" right after making it
            title = (renamed.group("t") or "").strip() or ctx.last_note
            return [A("rename_note", title=title, new_title=renamed.group("new").strip(" .!\"'"))]
        added = note_add_steps(c.text, ctx.last_note, why)
        if added is not None:
            return added
        bare = re.sub(r"^(?:(?:and|then|also|after\s+that|next)[\s,]+)+", "", c.text.strip(), flags=re.I) or c.text
        nav = browser_steps(bare, ctx) or settings_steps(bare) or sound_steps(bare, ctx) or \
            song_steps(bare, self.installed or DEFAULT_APPS, ctx.last_app)
        if nav is not None:             # "go back", "close the first one" (a tab, never the browser itself)
            return nav
        pieces = re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", bare)
        if len(pieces) > 1:
            each = [settings_steps(p) or sound_steps(p, ctx) for p in pieces]
            if all(each):
                # "bluetooth off and brightness to 30" came back as one volume clause: each part as said
                return [a for got in each for a in got if not (a.tool in ("open_app", "wait") and got is not each[0]
                                                               and a.args.get("name", "System Settings") == "System Settings")]
        cd = _CD_INTO.match(bare)
        if cd and (ctx.frontmost == "Finder" or any(a.tool == "open_app" and a.args.get("name") == "Finder"
                                                    for a in getattr(ctx, "last_actions", None) or [])):
            said = self._folder_said(cd.group("f") + " folder")
            path = said[0] if said else match_folder(cd.group("f"), self.folders)
            home = {"desktop": "~/Desktop", "documents": "~/Documents", "docs": "~/Documents", "downloads": "~/Downloads",
                    "pictures": "~/Pictures", "photos": "~/Pictures", "music": "~/Music", "movies": "~/Movies",
                    "applications": "/Applications", "apps": "/Applications", "home": "~", "home folder": "~"}
            path = path or home.get(re.sub(r"\s+(?:folder|directory)$", "", cd.group("f").lower().strip()))
            if path:
                self.sure = True
                self.sure_clauses.append(c.text)
                return [A("open_file", path=path)]  # "open finder and go to downloads": that folder, in Finder
            raise Escalate("a folder to go to in Finder")   # not a terminal
        if cd:
            said = self._folder_said(cd.group("f") + " folder")
            path = said[0] if said else match_folder(cd.group("f"), self.folders)
            if path:            # "open terminal, cd into voxos, and run git status": the terminal is in that folder
                return [A("new_terminal", cwd=path)]
        named = _OPEN_APP_TEXT.match(c.text.strip())
        if i not in ("open_app", "switch_app") and named:
            # "open v s code" came back as press_keys "v": the words are exactly "open" and an app's name (letters
            # said one by one count as the word: "v s code" = "vs code")
            said = re.sub(r"\b([a-z])\s+(?=[a-z]\b)", r"\1", re.sub(r"^(?:the|my)\s+", "", named.group(1).lower()))
            if said in APP_ALIASES or any(said == a.lower() for a in DEFAULT_APPS):
                return [A("open_app", name=canonical_app(said, self.installed))]
        if i in ("media_previous", "switch_app") and not c.slot("app") and re.fullmatch(
                r"\W*(?:(?:now|ok(?:ay)?|and|so)[\s,]+)*(?:go|switch|flip)\s+back(?:\s+(?:again|please))?[.!]*",
                c.text, re.I) and ctx.frontmost and ctx.frontmost not in MUSIC_APPS and \
                    ctx.frontmost not in BROWSERS and any(a.tool in ("open_app", "focus_app")
                                                          for a in (getattr(ctx, "last_actions", None) or [])):
                # "switch to notes" / "now go back": the app before it, not the previous track
                other = ctx.last("app", 1)
                if other and other != ctx.frontmost:
                    self.sure = True
                    return [A("open_app", name=other)]
                raise Escalate("back to where?")
        if i in ("open_app", "switch_app", "quit_app") and \
                re.search(r"\b(?:all|every|everything|apps|except|but)\b", c.slot("app") or "", re.I):
            raise Escalate("several apps, not one")    # "quit all my apps except slack" was quit_app "Apps Except Slack"
        if i in ("open_app", "switch_app") and _NOT_OPEN_VERB.match(c.text.strip()):
            # "delete my photos library", "give everyone access to my files", "change my mac password": the verb
            # says something else is done to it; never opened as an app called that
            raise Escalate("not a request to open something")
        if i in ("open_app", "switch_app"):
            app_phrase = c.slot("app")
            site = (app_phrase or "").lower().strip()
            site = re.sub(r"^(?:the|my)\s+", "", site)
            both = " ".join(sp.value.lower() for sp in c.slots if sp.label == "app")
            if both in SITES and both not in APP_ALIASES:
                site = both                     # "pull up google maps" heard as the apps Google and Maps
            whole = _OPEN_APP_TEXT.match(re.sub(r"^(?:(?:and|then|also|now)\s+)+", "", c.text.strip(), flags=re.I))
            words = re.sub(r"^(?:the|my)\s+", "", whole.group(1).lower()) if whole else ""
            if words in SITES and words not in APP_ALIASES and words != site:
                site = words                    # "open youtube music": the site said, not the app Music
            if site in SITES and site not in APP_ALIASES:
                # "open github in chrome": the site, in the browser named for it (it opened in Safari)
                return [A("open_url", url=SITES[site], browser=self._site_browser(c.text))]
            if site in ("browser", "web browser", "internet", "the internet", "a browser"):
                return [A("open_app", name=self.default_browser)]
            web = _NAMED_SITE.search(re.sub(r"^\W*(?:(?:and|then|also|now|please)\s+)+", "", c.text.strip(), flags=re.I))
            if web and not is_reference(web.group("x")) and web.group("x").lower() not in (
                    "browser", "web", "a", "the", "this", "that", "my", "his", "her", "their", "our", "your"):
                x = web.group("x").strip()
                if re.match(r"doc|dev|api|ref", web.group("k"), re.I):
                    # "open the anthropic documentation site": looked up as said, no address made up
                    return [A("web_search", query=f"{x} documentation")]
                # "open the anthropic website": a site, never an app called Anthropic
                return [A("open_url", url=normalize_url(x), browser=self._site_browser(c.text))]
            if re.fullmatch(r"(?:https?://)?[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}(?:/\S*)?", site) and \
                    not looks_like_file(site) and not any(site == a.lower() for a in (self.installed or DEFAULT_APPS)):
                return [A("open_url", url=normalize_url(site), browser=self._site_browser(c.text))]     # "open news.example/signup": an address
            name = self._app(app_phrase, ctx, required=True)
            where = re.search(r"\b(?:in|on|using|with)\s+(?:the\s+|my\s+)?(safari|google chrome|chrome|firefox|browser)\b",
                              c.text, re.I)
            known = name in (self.installed or DEFAULT_APPS) or site in APP_ALIASES
            shown = re.match(r"^\W*(?:(?:and|then|now)\s+)*(?:show|bring\s+up|pull\s+up|go\s+to|take\s+me\s+to)\s+(?:me\s+)?"
                             r"(?:my\s+|the\s+|all\s+(?:my\s+|the\s+)?)?(?P<x>[\w' -]+?)(?:\s+(?:in|on)\s+(?:it|there))?[.!]*$",
                             c.text, re.I)
            if shown and not known and not where and ctx.last_app and ctx.last_app != name and \
                    ctx.last_app in (self.installed or DEFAULT_APPS) and ctx.last_app not in BROWSERS and \
                    ctx.last_app != "Terminal" and not looks_like_file(shown.group("x")):
                # "open the photos app and show me my favorites": a place in the app just opened (its sidebar), not
                # an app called Favorites
                return [A("click_text", target=shown.group("x").strip().title(), app=ctx.last_app)]
            if where and not known and name not in BROWSERS:
                # "pull up the anthropic docs in safari": not an app, something to look up in that browser
                b = where.group(1).lower()
                browser = self.default_browser if b == "browser" else canonical_app(b, self.installed)
                return [A("open_app", name=browser), A("web_search", query=app_phrase.strip())]
            apps = [sp for sp in c.slots if sp.label == "app"]
            gaps = [c.text[a.end:b.start] for a, b in zip(apps, apps[1:])] if all(
                getattr(sp, "end", None) is not None for sp in apps) else []
            if len(apps) >= 2 and gaps and all(re.fullmatch(r"\s*(?:,\s*)?(?:(?:and|&)\s+)?(?:then\s+)?(?:open\s+)?(?:the\s+)?",
                                                            g, re.I) for g in gaps) and \
                    all(_is_app_name(sp.value, self.installed) for sp in apps):
                # "open messages and notes": both, in the order said
                names = list(dict.fromkeys(canonical_app(sp.value, self.installed) for sp in apps))
                return [A("open_app", name=n) for n in names]
            end = _slot_end(c, "app")
            more = re.match(r"^\s*(?:,\s*|\s+)(?:and|&)\s+(?:then\s+)?(?:open\s+)?(?P<b>[a-z][\w .-]*?)"
                            r"(?:\s+(?:too|as\s+well))?[\s.!]*$", c.text[end:] if end else "", re.I)
            if more and _is_app_name(more.group("b"), self.installed) and \
                    canonical_app(more.group("b"), self.installed) != name:
                # "open messages and safari": the router heard one app; the second was said too
                return [A("open_app", name=name), A("open_app", name=canonical_app(more.group("b"), self.installed))]
            return [A("open_app", name=name)]
        if i in ("open_app", "switch_app") and re.match(r"^\W*(?:(?:please|now|and|then|so|ok(?:ay)?)[\s,]+)*(?:text|txt|"
                                                       r"e-?mail|message|imessage|tell)\s", c.text, re.I) and \
                not re.search(r"\b(?:messages|mail)\b", c.slot("app") or "", re.I):
            raise Escalate("a message to someone, not an app")     # "text the answer to gabe" opened 'Gabe' (worker 53)
        if i in ("quit_app", "open_app", "switch_app") and (re.search(r"(?:^|\s)(?:-{1,2}[a-z]|/|~/|\||&&|;)", c.slot("app") or "")
                                                         or re.match(r"^\W*sudo\b", c.text, re.I)):
            raise Escalate("shell syntax, not an app")      # "sudo rm -rf /" was quit_app "Rm -rf /"
        if i == "quit_app" and re.match(r"^\W*(?:(?:please|now|and|then|just|ok(?:ay)?)[\s,]+)*(?:delete|remove|erase|wipe|"
                                        r"trash|clear)\b", c.text, re.I):
            raise Escalate("deleting what is in an app isn't quitting it")   # "delete every one of my notes" (worker 53)
        if i == "quit_app":
            if (not c.slot("app") or re.search(r"\btabs?\b", c.text, re.I)) and re.search(
                    r"\btabs?\b|\b(?:first|second|third|fourth|fifth|last|next|previous)\s+one\b", c.text, re.I) \
                    and not re.search(r"\b(?:quit|exit)\b", c.text, re.I):
                raise Escalate("one of several things to close, not an app to quit")
            off = re.match(r"^(?:(?:please|can you|now|and|then)\s+)*(?:turn|switch|shut)\s+off\s+(?P<x>.+?)[.!]*$",
                           c.text.strip(), re.I)
            if off and c.slot("app") and not re.fullmatch(r"(?:the\s+|my\s+)?" + re.escape(c.slot("app").strip()) +
                                                          r"(?:\s+app)?", off.group("x").strip(), re.I):
                # "turn off the firewall from the terminal": something turned off, not the app quit
                raise Escalate("what is turned off isn't the app")
            said = re.sub(r"^(?:the|my)\s+|\s+(?:one|tab|site|page|website)$", "", (c.slot("app") or "").strip().lower())
            if said in SITES and said not in APP_ALIASES and not re.search(r"\b(?:quit|exit|kill)\b", c.text, re.I) \
                    and canonical_app(said, self.installed).lower() not in {a.lower() for a in (self.installed or [])}:
                # "close youtube", "close the youtube one": a website is a tab, not an app to quit
                from urllib.parse import urlparse
                host = urlparse(SITES[said]).netloc.removeprefix("www.")
                return [A("close_tab", query=host)]
            apps = [sp for sp in c.slots if sp.label == "app"]
            gaps = [c.text[a.end:b.start] for a, b in zip(apps, apps[1:])] if all(
                getattr(sp, "end", None) is not None for sp in apps) else []
            if len(apps) >= 2 and gaps and all(re.fullmatch(r"\s*(?:,\s*)?(?:(?:and|&)\s+)?(?:then\s+)?(?:(?:quit|close|kill|"
                                                            r"exit)\s+)?(?:the\s+)?", g, re.I) for g in gaps) and \
                    all(_is_app_name(sp.value, self.installed) for sp in apps):
                # "kill calendar and music": each one, in the order said
                names = list(dict.fromkeys(canonical_app(sp.value, self.installed) for sp in apps))
                return [A("quit_app", name=n) for n in names]
            other = None if c.slot("app") else re.search(r"\b(?:the\s+)?other\s+(?:one|app)\b", c.text, re.I)
            name = (ctx.resolve("the other one", kind="app") if other else None) or \
                self._app(c.slot("app"), ctx, required=True, default_last=True)
            # ("open slack", "open music", "quit music", "quit the other one": Slack, not the last app again)
            end = _slot_end(c, "app")
            more = re.match(r"^\s*(?:,\s*|\s+)(?:and|&)\s+(?:then\s+)?(?:(?:quit|close|kill|exit)\s+)?(?:the\s+)?"
                            r"(?P<b>[a-z][\w .-]*?)(?:\s+(?:too|as\s+well|apps?))?[\s.!]*$", c.text[end:] if end else "", re.I)
            if more and _is_app_name(more.group("b"), self.installed) and \
                    canonical_app(more.group("b"), self.installed) != name:
                # "kill calendar and music": the router heard one app; the second was said too
                return [A("quit_app", name=name), A("quit_app", name=canonical_app(more.group("b"), self.installed))]
            return [A("quit_app", name=name)]
        if i == "open_url":
            urls = [sp.value for sp in c.slots if sp.label == "url"]
            if len(urls) >= 2 and not any(is_reference(u) for u in urls) and \
                    all(re.search(r"\.|\bdot\b", u) for u in urls):
                # "open github.com/a and github.com/b" read as one clause: each page it names, in order (live: only
                # the first was opened, on Sim)
                return [A("open_url", url=normalize_url(u)) for u in dict.fromkeys(urls)]
            url = c.slot("url")
            if url and is_reference(url):
                url = ctx.resolve(url, kind="url")
            spoken = _url_from_text(c.text)
            if not url:
                url = spoken
            elif spoken and not is_reference(url):
                # "go to git hub dot com": the slot caught "hub.com", the words say github.com
                whole, part = normalize_url(spoken), normalize_url(url)
                if whole != part and whole.endswith(part.split("://", 1)[-1]) and len(whole) > len(part):
                    url = spoken
            if not url:
                raise Escalate("open_url without a url")
            if looks_like_file(url) and "/" not in url.split("://", 1)[-1]:
                raise Escalate("a file's name, not a web address")      # "open report.pdf"
            if re.fullmatch(r"(?:\w+://)?[\w.+-]+@[\w-]+(?:\.[\w-]+)+/?", url.strip()) or \
                    re.search(r"\b(?:e-?mail|mail)\b", c.text, re.I) and "@" in c.text:
                # "email it to alice@example.com": an email address is someone to write to, not a page to open
                raise Escalate("an email address isn't a web address")
            return [A("open_url", url=normalize_url(url), browser=self._site_browser(c.text))]   # D83
        if i == "web_search" and re.search(r"\b(?:in|inside|within)\s+(?:it|there|that|this|that\s+app|the\s+app)[.!?]*$",
                                           c.text.strip(), re.I) and (ctx.frontmost or ctx.last_app) not in BROWSERS:
            raise Escalate("a search inside the app just opened, not the web")   # "open notes then search ... in it"
        if i == "web_search" and re.match(r"^\W*(?:(?:please|now|and|then|just)\s+)*(?:clear|delete|erase|wipe|remove|"
                                         r"turn\s+off|disable|pause|export|save)\b", c.text, re.I):
            raise Escalate("something done to the search history, not a search")   # "clear my search history"
        if i == "web_search":
            q = c.slot("query")
            said_q = re.match(r"^\W*(?:(?:please|can\s+you|now|and|then|so|um+|uh+)[\s,]+)*(?:search|look)\s+(?:the\s+web\s+|"
                              r"online\s+|google\s+)?for\s+(?P<q>.+)$", c.text.strip(" .?!"), re.I)
            if q and said_q and len(said_q.group("q").split()) > len(q.split()) and \
                    set(q.lower().split()) <= set(said_q.group("q").lower().split()):
                # "search for trail running shoes": the tagger caught "trail" (or "running" and "shoes" apart); the
                # search is the words said after "for" (worker 53)
                q = said_q.group("q").strip()
            if q and is_reference(q):
                q = ctx.resolve(q, kind="query")
            if not q:
                raise Escalate("search without a query")
            in_b = re.search(r"\s+(?:in|on|using|with)\s+(?:the\s+|my\s+)?(?P<b>google\s+chrome|chrome|firefox|safari|arc|"
                             r"brave|(?:microsoft\s+)?edge)(?:\s+browser)?$", q.strip(), re.I)
            in_t = in_b or re.search(r"\s+(?:in|on|using|with)\s+(?:the\s+|my\s+)?(?P<b>google\s+chrome|chrome|firefox|"
                                     r"safari|arc|brave|(?:microsoft\s+)?edge)(?:\s+browser)?$", c.text.strip(" .?!"), re.I)
            b_said = canonical_app(in_t.group("b"), self.installed) if in_t else None
            m = re.search(r"^(?:search|look up|find)\s+(?P<a>[\w.]+(?:\s[\w.]+)?)\s+for\b|"
                          r"\b(?:on|in)\s+(?P<b>[\w.]+(?:\s[\w.]+)?)$", c.text.strip(" .?!"), re.I)
            site = (m.group("a") or m.group("b")).lower() if m else ""
            if site in SITES:
                # the words of the search as said (the tagger caught "for headphones on" out of "search for
                # headphones on amazon", and "amazon for headphones" out of "search amazon for headphones")
                said_q = re.match(r"^\W*(?:(?:please|can\s+you|now|and|then|so)\s+)*(?:search(?:\s+for)?|look\s+up|look\s+for|"
                                  rf"find)\s+(?P<q>.+?)\s+(?:on|in)\s+{re.escape(site)}$", c.text.strip(" .?!"), re.I) \
                    if m.group("b") else re.search(r"\bfor\s+(?P<q>.+)$", c.text.strip(" .?!"), re.I)
                if said_q and said_q.group("q").strip():
                    q = said_q.group("q").strip()
                    in_b = re.search(r"\s+(?:in|on|using|with)\s+(?:the\s+|my\s+)?(?P<b>google\s+chrome|chrome|firefox|safari|"
                                     r"arc|brave|(?:microsoft\s+)?edge)(?:\s+browser)?$", q, re.I)
            if site in SITES and m.group("b"):
                q = re.sub(rf"\s+(?:on|in)\s+{re.escape(site)}$", "", q.strip(), flags=re.I)
            if site in SITES and b_said in BROWSERS and m.group("a") and in_b:
                q = q.strip()[:in_b.start()]        # "search google for X in chrome": X, on google, in Chrome
            url = site_search_url(SITES[site], q.strip()) if site in SITES else None
            if url:             # "search youtube for X", "look up X on amazon": that site's search
                if site in SITES and b_said in BROWSERS and m.group("a"):
                    return [A("open_url", url=url, browser=b_said)]
                return [A("open_url", url=url)]
            tail = re.search(r"\s+(?:in|on|using|with)\s+(?:the\s+|my\s+)?(?P<b>google\s+chrome|chrome|firefox|safari|arc|brave|"
                            r"(?:microsoft\s+)?edge)(?:\s+browser)?$", q.strip(), re.I)
            inb = tail or re.match(r"^\W*(?:in|on|using)\s+(?:the\s+|my\s+)?(?P<b>google\s+chrome|chrome|firefox|safari|arc|brave|"
                         r"(?:microsoft\s+)?edge)\b", c.text.strip(), re.I)
            if not inb and in_t is not None and b_said in BROWSERS:
                # "search for best pizza near me in safari" with "safari" left out of the query ("... near me in")
                inb = in_t
                q = re.sub(r"\s+(?:in|on|using|with)(?:\s+the)?$", "", q.strip(), flags=re.I)
            if inb:
                # "search for cheap flights in chrome": the search, in that browser (brought forward or opened first)
                browser = canonical_app(inb.group("b"), self.installed)
                q = q.strip()[:tail.start()] if tail else q
                if browser in BROWSERS and q.strip():
                    return [A("open_app", name=browser), A("web_search", query=q.strip())]
            return [A("web_search", query=q.strip())]
        if i == "volume_set" and not _SOUND_SAID.search(c.text) and \
                re.search(r"\b(?:my|the|your|our)\s+(?!level\b|it\b)[a-z]{3,}", c.text, re.I):
            raise Escalate("a level for something else, not the volume")    # "change my password to 1234"
        if i == "volume_set" and re.search(r"\d+\s*(?:minutes?|mins?|hours?|hrs?|seconds?|secs?|days?|weeks?|months?|years?|"
                                           r"people|dollars?|bucks|euros?|pounds?|o'?clock|[ap]\.?m\b)", c.text, re.I):
            raise Escalate("a number of something else, not a volume")      # "make that 10 minutes late"
        if i == "volume_set":
            level = parse_level(c.slot("level"))
            if level is None and _SOUND_SAID.search(c.text) and not re.search(r"\d|\b(?:to|at)\s+\w", c.text, re.I):
                t = c.text.lower()
                big = _intensified(t, self.volume_step)
                if re.search(r"\b(?:quiet|quieter|low|lower|soft|softer|down|less\s+loud)\b", t):
                    return [A("set_volume", delta=-big)]   # "make the music more quiet"
                if re.search(r"\b(?:loud|louder|up|higher)\b", t):
                    return [A("set_volume", delta=big)]    # "make it super duper loud": a bigger step (D54)
            if level is None:
                raise Escalate("volume level not understood")
            return [A("set_volume", level=level)]
        if i in ("volume_up", "volume_down"):
            step = parse_level(c.slot("level"))
            if step is None:
                t = c.text.lower()
                step = (self.volume_step * 2 if re.search(r"\b(a lot|way|much|lots)\b", t)
                        else self.volume_step // 2 if re.search(r"\b(a (little )?bit|slightly|a little|tad)\b", t)
                        else _intensified(t, self.volume_step))
            t = c.text.lower()
            down_said = re.search(r"\b(?:low|lower|quiet|quieter|soft|softer|down|less\s+loud)\b", t)
            up_said = re.search(r"\b(?:loud|louder|up|higher|high|more\s+volume)\b", re.sub(r"\bless\s+loud", "", t))
            if i == "volume_up" and down_said and not up_said:
                i = "volume_down"       # "make the sound more low": the word says which way, not "more"
            elif i == "volume_down" and up_said and not down_said and not re.search(r"\bless\b", t):
                i = "volume_up"
            return [A("set_volume", delta=step if i == "volume_up" else -step)]
        if i == "mute" and c.confidence < 0.8 and \
                not re.search(r"\b(?:mute|unmute|silence|silent|quiet|shh+|hush|sound|audio|volume|speakers?|noise)\b",
                              c.text, re.I):
            raise Escalate("nothing about the sound said")    # "open bluetooth settings and switch it off" (worker 53)
        if i == "mute":
            # what was said: mute is the mute switch (the volume stays where it was), unmute turns it off again
            off = re.search(r"\bun-?mute\b|\b(?:sound|audio|volume)\s+back\s+on\b|\bturn\s+(?:the\s+)?(?:sound|audio)"
                            r"\s+(?:back\s+)?on\b", c.text, re.I)
            return [A("set_volume", muted=not off)]
        if i == "media_previous":
            back = re.search(r"\b(?:go|switch|get|take me|flip|jump)\s+back\s+to\s+(.+?)[.!?]*$", c.text, re.I)
            if back and not re.search(r"\b(?:song|track|tune)\b", back.group(1), re.I):
                # "go back to the other one": a place to go back to, not the previous track
                return [A("open_app", name=self._app(back.group(1), ctx, required=True))]
            if not re.search(r"\b(?:previous|prev|back|last|before|earlier|again|rewind|replay|restart|start\s+over|"
                             r"over\s+again|from\s+the\s+(?:start|beginning|top))\b", c.text, re.I):
                raise Escalate("a previous track nobody asked for")     # "another one please" read as media_previous
            if re.search(r"\b(?:document|doc|file|email|mail|note|page|tab|site|website|app|folder|photo|picture|"
                         r"message|text|window|project|presentation|spreadsheet|pdf)s?\b", c.text, re.I):
                raise Escalate("the last thing of another kind")      # "open my last document": not a track
        if i == "media_next" and re.search(r"\b(?:week|weekend|month|year|time|monday|tuesday|wednesday|thursday|friday|"
                                           r"saturday|sunday|app|application|program|tab|page|window|field|step|slide|"
                                           r"email|message|result|desktop|space|line|paragraph)s?\b",
                                           c.text, re.I) and not re.search(r"\b(?:song|track|tune)\b", c.text, re.I):
            # "and for next week" after a search, "switch to the next app": next of something else, not a track
            raise Escalate("the next of another kind")
        if i.startswith("media_"):
            verb = i.split("_", 1)[1]
            if re.search(r"\b(?:click|tap|double[- ]click)\b", c.text, re.I) and ctx.frontmost not in MUSIC_APPS:
                # "click play" is a button on screen (a game's PLAY), not the music player
                return [A("click_text", target=_click_target(c.text, None) or verb)]
            at = re.search(r"\bat\s+(?:(?:a\s+)?volume(?:\s+of)?\s+(.+?)|(.+?)\s*(?:percent|%)(?:\s+volume)?)\s*[.!?]*$",
                           c.text, re.I)
            level = parse_level(at.group(1) or at.group(2)) if at else None
            # "play some music at volume 25": both were said
            return [A("media", action=verb)] + ([A("set_volume", level=level)] if level is not None else [])
        if i == "new_tab" and re.search(r"\b(?:with|for|of|showing)\s+(?:it|that|this|them|the\s+same(?:\s+page)?)\b", c.text, re.I):
            raise Escalate("a new tab with something said before")    # not an empty tab
        if i == "new_tab":
            front = ctx.frontmost or ctx.last_app
            n = _how_many(c.text, r"tabs")
            if front in BROWSERS or front in ("Terminal",):
                return [A("press_keys", keys="cmd+t") for _ in range(n)]
            return [A("open_app", name=self.default_browser)] + [A("press_keys", keys="cmd+t") for _ in range(n)]
        if i in ("close_window", "close_tab") and re.search(r"\btabs?\b|\bwindows?\b", c.text, re.I) and \
                re.match(r"^\W*(?:(?:and|then|now|please|so|just|um+|uh+)[\s,]+)*(?:pin|unpin|duplicate|copy|move|drag|"
                         r"rename|bookmark|mute|unmute|share|save|print|reload|refresh|merge|split|group)\b", c.text, re.I):
            raise Escalate("something done to the tab, not closing it")   # "pin this tab" closed it
        if i == "close_window":
            if re.search(r"\btabs?\b", c.text, re.I):
                return [A("close_tab")]          # the browser closes its own tab: never Cmd+W into the wrong app
            if re.search(r"\b(?:quit|exit|kill)\b", c.text, re.I):
                # "now quit it": quitting is about the app, whatever the router called it
                return [A("quit_app", name=self._app(None, ctx, required=True, default_last=True))]
            top = next((e for e in reversed(ctx.entities) if e.kind in _REFERABLE), None)
            if (re.search(r"\bclose\s+(?:it|that|this)\b", c.text, re.I) and top is not None and top.kind == "app"
                    and not re.search(r"\bwindows?\b", c.text, re.I)):
                # "open safari" / "close it": "it" is Safari, and "close Safari" quits it
                return [A("quit_app", name=top.value)]
            if (re.search(r"\bclose\s+(?:it|that|this)(?:\s+(?:page|site|one))?\s*[.!]*$", c.text, re.I) and top is not None
                    and top.kind == "url"):
                # "open youtube.com" / "close it": that page's tab (so "undo that" can open it again), not Cmd+W
                return [A("close_tab")]
            last = ctx.last_app
            # a window: bring the app it belongs to forward first, so Cmd+W can't land in another app
            return ([A("focus_app", name=last)] if last else []) + [A("press_keys", keys="cmd+w")]
        if i == "screenshot":
            if re.match(r"^\W*(?:(?:please|can\s+you|could\s+you)\s+)?(?:delete|remove|trash|erase|move|rename|open|send|"
                        r"e-?mail|text|find|show|where|copy|attach|share|upload|read|crop|edit|print)\b",
                        re.sub(r"^\W*(?:(?:and|then|also|now|so)\b\W*)+", "", c.text, flags=re.I), re.I):
                # "delete the screenshot on my desktop": a screenshot that exists is what it is about, not a new one
                raise Escalate("a request about an existing screenshot")
            if not re.search(r"shot|capture|snap|grab|screen\s*cap|print\s*screen|picture\s+of\s+(?:the\s+|my\s+)?screen|"
                             r"image\s+of\s+(?:the\s+|my\s+)?screen", c.text, re.I):
                # "and open it" after "take a screenshot": the clause names no screenshot of its own
                raise Escalate("a screenshot step that does not say screenshot")
            # "take two screenshots", "grab a couple of screen captures": that many
            n = _how_many(c.text, r"(?:screen\s*shots?|screen\s*caps?|screen\s+captures?|screen\s+grabs?|"
                                  r"captures?|snapshots?|shots?)")
            return [A("screenshot") for _ in range(n)]
        if i == "type_text":
            text = c.slot("text")
            if not text:
                raise Escalate("nothing to type")
            line = re.match(r"^\W*(?:(?:please|now|and|then|just|can\s+you)\s+)*(?:add|type|write|put|insert|enter)\s+"
                            r"(?P<x>(?:a|the|this)\s+(?:new\s+)?line\s+\S.*?)[.!]?$", c.text, re.I)
            if line:
                from voxos.agent.fileops import line_words
                text = line_words(line.group("x"))     # "add the line hello": hello (the router took "line hello")
            if text.strip().lower() in ("a", "an", "the"):
                raise Escalate("nothing to type")   # "write a script that texts ...": the router's "a" isn't words
            if re.match(r"^\W*(?:(?:please|now|and|then|can\s+you)\s+)*(?:text|txt|message|imessage|dm)\s", c.text, re.I):
                raise Escalate("a text to someone, not typing")
            made = [a for a in (getattr(ctx, "last_actions", None) or []) if a.tool == "run_shell" and
                    re.match(r"^\s*(?:touch|mkdir)\b|.*>\s*\S", str((a.args or {}).get("command") or ""))]
            if made and re.search(r"\b(?:in|into|to|inside)\s+(?:it|that|there|the\s+file)\s*[.!]?$", c.text, re.I):
                # "create a file called log.txt" / "write started in it": the file just made, not where the cursor
                # is (it typed into nothing) (worker 53)
                raise Escalate("words for the file just made, not typing")
            if not re.search(r"\b(?:type|typing|write|enter|input|put|fill|dictate|say|paste|insert|add)\b", c.text, re.I) and \
                    re.match(r"^\W*(?:(?:and|but|cause|because|since)\s+)*(?:it'?s|its|it\s+is|that'?s|this\s+is|i'?m|i\s+am|"
                             r"they'?re|so)\b", c.text, re.I):
                raise Remark("a remark about the request, not words to type")   # "skip this song, it's bad"      # "text the group" was typed where the cursor was
            if not re.search(r"\b(?:type|typing|write|enter|input|put|fill|dictate|say|paste|insert|add)\b", c.text, re.I) and \
                    re.match(r"^\W*(?:(?:please|now|and|then|just|can\s+you|could\s+you)\s+)*(?:send|call|ring|phone|facetime|"
                             r"share|forward|email|e-mail|mail|give|show|move|copy|post|upload|attach|open|play|find|search|"
                             r"delete|remove|erase|clear|block|unblock|report|mute|unmute|archive|pin|unpin|star|flag|"
                             r"invite|add|kick|ban|follow|unfollow|like|reply|respond|accept|decline|cancel)\b",
                             c.text, re.I):
                # "send it to sam" after a screenshot typed "sam"; "call" was typed: a request, not words to type
                raise Escalate("a request with its own verb, not words to type")
            if re.search(r"\b(?:into|to|in)\s+(?:a\s+file\s+(?:called\s+)?)?[\w-]+\.(?:py|txt|md|js|ts|sh|json|html|css|csv|yaml|yml)\b",
                         c.text, re.I):
                raise Escalate("writing a file isn't typing")   # "write 'hello world' into hello.py in voxos"
            if re.match(r"^\W*(?:(?:please|now|and|then|just|can\s+you)\s+)*(?:enter|put\s+in|fill\s+in|input)\s+"
                        r"(?:my|your|our|his|her|their)\s+\w+", c.text, re.I) and \
                    re.match(r"^(?:my|your|our|his|her|their)\b", text, re.I):
                # "enter my password", "put in my address": what that is, not those words typed
                raise Escalate("a thing of the user's to enter, not words to type")
            at = c.text.lower().rfind(text.lower())
            after = c.text[at + len(text):] if at >= 0 else ""
            place = re.match(r"\s*(?:in|into|on)\s+(?:the|my|this|our|a)\s+[\w' -]*?\b(?:chat|channel|conversation|"
                             r"thread|group|dm)\b", after, re.I)
            sent = re.search(r"\band\s+(?:then\s+)?(?:send|post|submit)\b", after, re.I) or \
                re.search(r"\s(?:and\s+)?(?:then\s+)?(?:send|post|submit)\s+(?:it|that)(?:\s+off)?\W*$", text, re.I)
            part = re.search(r"\b(?:type|write|enter|put)\s+\S+\s+\S", c.text[:max(at, 0)] + " x", re.I)
            if sent or (place and part):
                # "type joining in 2 in the teams chat and send it": the router's words were "2", and the chat it goes
                # to and the send were dropped (worker 71); never a part of the words typed where the cursor is
                raise Escalate("only part of the words, and where they go, would be done")
            return [A("type_text", text=text)]
        if i == "press_keys":
            keys = c.slot("keys")
            if not keys:
                raise Escalate("no keys")
            clicked = re.match(r"^\W*(?:(?:please|now|and|then|just)\s+)*(?:click|tap|double[- ]click)\s+(?:on\s+)?(?:the\s+)?"
                               r"(?P<t>[\w'’ ]+?)(?:\s+button)?\W*$", c.text, re.I)
            if clicked:
                # "click delete": a button with that label, not the Delete key
                return [A("click_text", target=clicked.group("t").strip())]
            from voxos.executors.keys import KeyComboError, parse_combo
            try:
                parse_combo(normalize_keys(keys))
            except KeyComboError:
                raise Escalate("not keys that can be pressed")      # "delete my zsh history" heard as zsh+history
            return [A("press_keys", keys=normalize_keys(keys))]
        if i in ("run_command", "new_terminal") and c.slot("command") and \
                not said_as_command(_full_command(c.slot("command"), c.text), c.text):
            # "open a terminal for recipes", "terminal for taxes": a folder of that name is where it opens; a word
            # that names no folder goes to the planner (never run as a command)
            from voxos.agent.terminal import known_folder
            f = known_folder(c.slot("command"), self.folders) or self._path_from_text(c, ctx, required=False)
            if f and re.search(r"\b(?:terminal|shell|iterm)\b", c.text, re.I):
                return [A("new_terminal", cwd=f)]
            word = re.search(rf"\b{re.escape(c.slot('command'))}\b", c.text, re.I)
            term = re.search(r"\b(?:terminal|shell|iterm)\b", c.text, re.I)
            if word and term and word.start() < term.start() and not re.search(
                    r"\b(?:for|in|inside|into|at|with|running|and)\b", c.text[term.end():], re.I):
                return [A("new_terminal", cwd=None)]   # "first open up the terminal": the verb was tagged, no command
            raise Escalate("a word that wasn't said as a command")
        if i == "run_command":
            cmd = c.slot("command")
            if not cmd:
                raise Escalate("no command")
            cmd = _full_command(cmd, c.text)
            there = re.search(r"\s+(?:in\s+)?(?:there|here|in\s+that\s+folder|in\s+the\s+same\s+folder)$", cmd, re.I)
            if there and cmd[:there.start()].strip():
                # "run git status there": in the folder just named, never a word of the command
                where = ctx.resolve("the same folder")
                if not where:
                    raise Escalate("'there' with no folder before")
                return [A("run_shell", command=cmd[:there.start()].strip(), cwd=where)]
            into = re.match(r"^echo\s+(?P<x>.+?)\s+(?:in)?to\s+(?:a\s+(?:new\s+)?file\s+(?:called|named)\s+|the\s+file\s+|file\s+)?"
                            r"(?P<f>[\w.-]+\.\w{1,5})$", cmd, re.I)
            if into:
                # "run echo hello into a file called hello.txt": the shell's way of saying it
                cmd = f"echo {into.group('x').strip()} > {into.group('f')}"
            elif re.search(r"\b(?:a\s+file|the\s+file|file\s+called|called|named)\b", cmd, re.I):
                raise Escalate("a command said in words")   # it ran "echo hello into a file called hello.txt" as is
            if re.fullmatch(r"(?:what(?:ever)?|everything)\s+(?:i|you)(?:'ve|\s+have|\s+just)?\s+(?:just\s+)?"
                            r"(?:copied|pasted|wrote|typed)|(?:what(?:'s|\s+is)\s+(?:on|in)\s+)?(?:my|the)\s+clipboard|"
                            r"(?:the|that|this)\s+(?:command|commands|line|script|snippet|fix)\s+(?:in|from|on|it\s+"
                            r"(?:says|mentions|gives))\b.*|what\s+(?:it|the\s+\w+)\s+says", cmd.strip(), re.I):
                # worker 72 (D88 bug fix): "run what i copied in a terminal" ran the words "what i copied": the
                # command is what was copied / read, which the planners read first (D113 judges running it)
                raise Escalate("a command named, not said")
            if re.match(r"^(?:run|do|execute)\s+(?:the|my|all\s+the|our)\s+", c.text.strip(), re.I) and \
                    re.match(r"^(?:the\s+|my\s+|our\s+)?(?:unit\s+)?(?:tests?|test\s+suite|build|linter|checks)\b", cmd,
                             re.I):
                raise Escalate("which command runs them?")     # "run the tests": not a command called "tests"
            said = self._folder_said(cmd)
            if said and said[1] > 0:
                cmd = cmd[:said[1]].strip()            # "npm test in website": the folder is where it runs
            script = re.fullmatch(r"(?P<f>[\w-]+(?:\.[\w-]+)*\.(?P<x>sh|bash|zsh|py|rb|js|pl|command))"
                                  r"(?:\s+(?:script|file|program))?", cmd.strip(), re.I)
            if script:
                # "run the install.sh script in my downloads": that file, by its interpreter (it ran "install.sh
                # script" as a command); a program run from Downloads is confirmed by the policy (D21)
                run_with = {"sh": "sh", "bash": "bash", "zsh": "zsh", "command": "sh", "py": "python3", "rb": "ruby",
                            "js": "node", "pl": "perl"}[script.group("x").lower()]
                cmd = f"{run_with} {script.group('f')}"
            that = re.compile(r"\s+(?:in|into|inside)\s+(?:that|this|the same|the open|the current|my)\s+"
                              r"(?:terminal|shell)(?:\s+window)?\s*$", re.I)
            if that.search(cmd) or that.search(c.text):
                # "run git status in that terminal": typed into the terminal that's open, where the user sees it
                cmd = that.sub("", cmd).strip()
                if cmd and any(e.kind == "terminal" for e in getattr(ctx, "entities", []) or []):
                    return [A("focus_app", name="Terminal"), A("type_text", text=cmd), A("press_keys", keys="return")]
                return [A("new_terminal", command=cmd, cwd=self._path_from_text(c, ctx, required=False))]
            cwd = self._path_from_text(c, ctx, required=False)
            if re.search(r"\b(?:in|into|inside)\s+(?:a|an|the|another|my)?\s*(?:new\s+)?(?:terminal|shell)\b", c.text, re.I):
                return [A("new_terminal", command=cmd, cwd=cwd)]
            return [A("run_shell", command=cmd, cwd=cwd)]
        if i == "new_terminal" and not re.search(r"\b(?:terminals?|shells?|iterm|console|command\s+line|prompt|tty|zsh|bash)\b",
                                                c.text, re.I):
            raise Escalate("a terminal nobody named")      # "open a private window" read as a new terminal
        if i == "new_terminal" and not c.slot("command") and \
                re.match(r"^\W*(?:(?:please|now|and|then|just|ok(?:ay)?)[\s,]+)*(?:close|quit|kill|exit|shut)\b", c.text, re.I):
            raise Escalate("closing terminals isn't opening one")  # "close all my terminal windows" (worker 53)
        if i == "new_terminal":
            n = 1 if c.slot("command") else _how_many(c.text, r"(?:terminal\s+)?(?:windows|terminals|shells)")
            return [A("new_terminal", command=c.slot("command") or None,
                      cwd=self._path_from_text(c, ctx, required=False)) for _ in range(n)]
        if i == "start_claude" and not re.search(r"\b(?:claude|cloud|clawed|clod)\b", c.text, re.I):
            raise Escalate("start_claude without 'claude' said")   # "in my voxos folder, create ...": not a session
        if i == "find_file" and re.search(r"\b(?:create|make|write|save|new)\b", c.text, re.I):
            raise Escalate("making a file isn't finding one")     # "create a file called todo.txt that says ..."
        if i == "start_claude":
            slot = c.slot("path")
            prompt = c.slot("prompt") or None
            said_to = re.search(r"\b(?:claude|cloud|clawed|clod)(?:\s+code)?\s+(?:and\s+(?:ask|tell|have)\s+it\s+)?to\s+(?P<p>\S.+)$",
                                c.text, re.I)
            if slot and said_to and slot.lower() in said_to.group("p").lower() and \
                    not re.search(rf"\b(?:in|inside|at|from|on)\s+(?:the\s+|my\s+)?{re.escape(slot)}\b", c.text, re.I):
                # "start claude to tidy the zshrc": "zshrc" is what the prompt is about, not a folder to start in
                return [A("start_claude", prompt=said_to.group("p").strip(" .!"))]
            path = self._path_from_text(c, ctx, False)
            if prompt and said_to and prompt.lower() in said_to.group("p").lower() and \
                    len(said_to.group("p")) > len(prompt) and not re.search(r"\b(?:in|inside)\s", said_to.group("p"), re.I):
                prompt = said_to.group("p").strip(" .!")
            # "open two claude sessions", "start three claudes in voxos": that many sessions, each its own window
            n = _how_many(c.text, r"(?:claude|cloud|clawed|clod)(?:\s+code)?(?:\s+(?:sessions?|windows?|instances?|terminals?)|s)")
            return [A("start_claude", path=path, prompt=prompt) for _ in range(n)]
        if i == "create_note":
            if re.match(r"^(?:(?:please|can\s+you|could\s+you)\s+)?(?:e-?mail|text|txt|message|tell|ask)\s+(?!(?:me|myself)\b)",
                        c.text.strip(), re.I) and not re.search(r"\bnotes?\b", c.text, re.I):
                raise Escalate("a message, not a note")     # "email zoe about the trip" heard as a note
            if re.search(r"\b(?:folder|directory)\s+(?:called|named|titled)\b", c.text, re.I) and \
                    not re.search(r"\bnotes?\b", c.text, re.I):
                raise Escalate("a folder, not a note")      # "make a folder called assets" heard as a note
            if c.confidence < 0.8 and ctx.last("app") != "Notes" and \
                    not re.search(r"\b(?:notes?|jot|memo|write\s+down|list|remind|remember|title[d]?)\b", c.text, re.I):
                raise Escalate("a note nobody asked for")   # "... and pick dark" read as a note (worker 53); in Notes
                # ("in notes click new note and type buy milk") the words are still the note's
            if re.search(r"\b(?:clipboard|copied|what\s+i\s+(?:copied|selected))\b", c.text, re.I) and \
                    (not c.slot("text") or _CLIPBOARD_SAID.fullmatch(c.slot("text").strip(" .!?"))):
                # "make a note called links out of whatever's on my clipboard": the words are the clipboard's, not
                # an empty note (worker 53), nor the words "what i copied" (worker 63)
                raise Escalate("a note of what was copied")
            body = c.slot("text")
            found = re.search(rf"(?<![\w']){re.escape(body)}", c.text, re.I) if body else None
            at = found.start() if found else -1
            if at >= 0:  # the words run to the end of the clause ("revenue up ten percent": the span stopped at ten)
                body = c.text[at:].strip().rstrip(",;") or body
            said_as = list(re.finditer(r"\b(?:saying|that\s+says|which\s+says|that\s+reads)\s+", body or ""))
            if said_as and re.search(r"\bnote\b", body[:said_as[-1].start()], re.I):
                body = body[said_as[-1].end():]     # the span began inside "a new note named ideas saying ..."
            if body:     # "buy milk comma call bob period": the punctuation said, written
                from voxos.agent.messaging import spoken_punctuation
                body = spoken_punctuation(body) or body
            if body:     # "with the body ship the bench": the word naming the field isn't part of what goes in it
                body = re.sub(r"^(?:the\s+)?(?:body|text|content|contents)(?:\s+(?:is|of|saying|that says|reads))?[:,]?\s+",
                              "", body, flags=re.I) or body
            titles = [s.value for s in c.slots if s.label == "title"]
            glue = [t for t in titles if t.lower().strip() in _NOT_A_TITLE]
            named = [t for t in titles if not is_reference(t) and t.lower().strip() not in _PLACEHOLDERS and t not in glue]
            title = named[-1] if named else None
            said = re.search(r"\b(?:called|titled|named)\s+", c.text, re.I)
            if glue and not named and not body and not said:
                # "make a note to file it": the router's title was the word "to" (a note called "to"); the words after
                # it are the note's (worker 66)
                after = re.search(rf"\bnote\s+{re.escape(glue[-1].strip())}\s+(?P<x>\S.*)$", c.text, re.I)
                if after:
                    body = after.group("x").strip().rstrip(".!") or None
            if title and said:
                # "a note titled app ideas" whose title span came back as "ideas": the words from "titled" on
                at = c.text.lower().find(title.lower(), said.end())
                gap = c.text[said.end():at] if at > said.end() else ""
                if gap and len(gap.split()) <= 3 and not re.search(r"\b(?:saying|says|with|and|that)\b", gap, re.I):
                    title = c.text[said.end():at + len(title)]
            if said:
                # "a note called books to read", "a note called parking that says level 3": the name is every word
                # from "called" to where the note's words start (the title span had stopped at "books" / taken "3")
                span = re.split(r"\s+(?:that\s+(?:says|reads|has)|saying|which\s+says|with(?:\s+the\s+(?:body|text|"
                                r"content))?|containing|and\s+(?:then\s+)?(?:put|add|write|text|email|send|share|"
                                r"open|make|create|start)|then)\b|\s*[,:;]|\.\s+", c.text[said.end():], maxsplit=1,
                                flags=re.I)[0].strip(" .!?")
                if span and len(span.split()) <= 6 and not is_reference(span) and \
                        span.lower() not in _PLACEHOLDERS:
                    if body and body.strip().lower() in span.lower():
                        body = None     # the words span had taken part of the name
                    title = span
                if not body:
                    # "a note called count with the body 3": the words span came back empty or inside the name
                    rest = re.search(r"\s(?:with\s+the\s+(?:body|text|content)|that\s+(?:says|reads)|saying|which\s+says)"
                                     r"\s+(?P<b>\S.*)$", c.text[said.end():], re.I)
                    if rest and not re.search(r"\b(?:and|then)\s+(?:then\s+)?(?:put|add|write|text|email|send|share|open|"
                                              r"make|create|start)\b", rest.group("b"), re.I):
                        body = rest.group("b").strip().rstrip(".!") or None
            if title and body:
                # "a note called count with the body 2": the title span ran into the words that start the body
                title = re.sub(r"\s+(?:with(?:\s+the\s+(?:body|text|content))?|saying|that\s+says|which\s+says)\s*:?$",
                               "", title, flags=re.I) or title
            if title is None and titles and is_reference(titles[0]):
                title = ctx.resolve(titles[0], kind="note")
            kind = re.match(r"^(?:(?:please|can\s+you|could\s+you)\s+)?(?:make|start|create|write|put\s+together)\s+"
                            r"(?:me\s+)?(?:a|an|my|the)\s+(?:new\s+)?(?P<k>(?:[a-z'-]+\s+){0,2}?list)\s+"
                            r"(?:with|of|for|containing|that\s+has|saying|:)\s*(?P<x>.+)$", c.text.strip(), re.I)
            if not named and kind and not re.search(r"\b(?:called|titled|named)\b", c.text, re.I):
                # "make a grocery list with milk eggs and bread": a note called Grocery list, the items its words
                title = kind.group("k")[:1].upper() + kind.group("k")[1:].lower()
                body = kind.group("x").strip().rstrip(".!")
            if not title and not body:
                said_body = re.match(r"^(?:(?:please|can\s+you|could\s+you)\s+)?(?:make|create|write|jot\s+down|take|start)\s+"
                                     r"(?:me\s+)?(?:a\s+)?(?:new\s+|quick\s+)?note\s+(?:saying|that\s+says|which\s+says|"
                                     r"to\s+say)\s+(?P<x>\S.*)$", c.text.strip(), re.I)
                if said_body:
                    body = said_body.group("x").strip().rstrip(".!")    # "make a note saying bring snacks": its words
            if not title and body:
                title = " ".join(body.split()[:6])
            if not title:
                raise Escalate("note without a title")
            if body and re.fullmatch(r"(?:with\s+)?(?:the|all\s+the)\s+(?:ingredients|items|things|steps|list|details|info|"
                                     r"information|stuff|groceries|names|dates|times|numbers|summary|gist|main\s+points|"
                                     r"key\s+points)(?:\s+(?:from|in|on|of)\s+(?:it|there|that|this|the\s+\w+))?|"
                                     r"(?:what|whatever|everything)\s+(?:she|he|they|it|the\s+\w+)\s+(?:wants?|asks?\s+for|"
                                     r"needs?|says?|said|listed|mentioned)", body.strip(" .!"), re.I):
                raise Escalate("the note's words are what was read, not these")     # "a note with the ingredients"
            return [A("create_note", title=title.strip(), body=body)]
        if i == "find_file":
            q = c.slot("query")
            if not q:
                raise Escalate("find without a query")
            if not re.search(r"\b(?:find|look|search|locate|where|show|get|which|seek|hunt|dig)\w*\b|"
                             r"\b(?:is|are)\s+there\b|\bdo\s+i\s+(?:have|still\s+have)\b|\bhave\s+i\s+got\b|\bany\s+files?\b",
                             c.text, re.I):
                opened = re.match(r"^(?:(?:please|can\s+you|could\s+you)\s+)?(?:open|pull\s+up|bring\s+up)\s+(?:the\s+file\s+)?"
                                  r"(?P<f>[\w-]+(?:\.[\w-]+)*\.[a-z0-9]{1,5})\s+(?:in|from|on)\s+(?:my\s+|the\s+)?"
                                  r"(?P<d>documents|downloads|desktop|pictures|music|movies)(?:\s+folder)?[.!]*$",
                                  c.text.strip(), re.I)
                if opened:
                    # "open notes.txt in documents": that file, in that home folder (heard as a file search)
                    return [A("open_file", path=f"~/{opened.group('d').capitalize()}/{opened.group('f')}")]
                raise Escalate("not a request to find a file")    # "change my wallpaper" was a file search
            if re.search(r"\b(?:e-?mails?|mail|inbox|messages|texts|notes|calendar|contacts|tabs|history|bookmarks)\b(?!\.\w)",
                         c.text, re.I):
                raise Escalate("a search inside an app, not for a file")   # "search my email for invoices"
            # "find my w2 form": the file's own words (w2_2025.pdf has no "form" in its name)
            q = re.sub(r"(?<=\w)\s+(?:form|file|document|doc|paper|papers|thing|sheet|scan)s?$", "", q.strip(), flags=re.I) or q
            return [A("find_files", query=q)]
        if i == "read_screen":
            said_app = c.slot("app")
            if said_app and re.fullmatch(r"(?:the\s+|this\s+|that\s+)?(?:dialog(?:ue)?|pop[\s-]?up|alert|sheet|prompt|"
                                         r"warning|message\s+box|box|window)", said_app.strip(), re.I):
                said_app = None             # "what does the dialog say": the dialog of the app in front, not an app
            app = self._app(said_app, ctx, required=False, default_last=True)
            if said_app and app and app not in (self.installed or DEFAULT_APPS) and app not in DEFAULT_APPS and \
                    ctx.frontmost in BROWSERS and re.search(rf"\b(?:this|the|that)\s+{re.escape(said_app)}\b", c.text, re.I):
                return [A("read_ui", app=ctx.frontmost)]     # "read this recipe": the page in front, not an app
            if said_app and app and app not in (self.installed or DEFAULT_APPS) and app not in DEFAULT_APPS:
                # "kill whatever is running on port 3000": "whatever" isn't an app to read (read_ui 'Whatever' failed)
                raise Escalate(f"{said_app!r} isn't an app")
            if not app:
                return [A("look", question=c.text)]          # "what's on the screen": look at all of it
            if self._thin(app):
                return [A("look", app=app, question=c.text)]  # a game / canvas: the AX tree has nothing to read
            return [A("read_ui", app=app)]
        if i == "click":
            # one step: click_text tries the app's accessibility tree first (a pressable element with that label),
            # then OCR, then the vision model (executors/registry.py). A miss fails the step and the agent replans.
            slot = " ".join(s.value for s in c.slots if s.label == "target").strip()
            target = _click_target(c.text, slot or None) or slot
            app = self._app(c.slot("app"), ctx, required=False) if c.slot("app") else None
            if not target and app and re.fullmatch(r"\W*(?:in|inside|on|over in)\s+(?:the\s+)?\w+(?:\s+\w+){0,2}?(?:\s+app)?\W*", c.text, re.I):
                # "in mail, click new message": the router cut "in mail" off as its own clause; it names the app
                # the next step happens in (open_app: brings it forward, or launches it if it isn't running)
                return [A("open_app", name=app)]
            if target and re.fullmatch(r"(?:the\s+)?(?:address|url|location|search)\s+(?:bar|field|box)", target, re.I):
                browser = app or (ctx.frontmost if ctx.frontmost in BROWSERS else None)
                if browser in BROWSERS:
                    # the browser's address bar is a text field (not something to press): Cmd+L puts the cursor there
                    return [A("focus_app", name=browser), A("press_keys", keys="cmd+l")]
            if not target or is_reference(target) or target.lower() in _PLACEHOLDERS:
                raise Escalate("click without a target I can name")
            if app and app != ctx.frontmost:
                # "click new event in calendar" with another app in front: that app brought forward (or launched) first
                return [A("open_app", name=app), A("wait", seconds=1.0), A("click_text", target=target, app=app)]
            return [A("click_text", target=target, app=app)]
        raise Escalate(f"intent {i!r} needs an LLM")

    # -- helpers ------------------------------------------------------------------------------------------------
    def _site_browser(self, text: str) -> str | None:
        """'open github in chrome': Chrome, when it is installed (not installed: the default browser opens it)."""
        b = _said_browser(text)
        return b if b and (not self.installed or b in self.installed) else None

    def _thin(self, app: str) -> bool:
        if self.screen_probe is None:
            return False
        try:
            return bool(self.screen_probe(app))
        except Exception:
            return False

    def _app(self, phrase: str | None, ctx: Context, required: bool, default_last: bool = False) -> str | None:
        if phrase:
            low = re.sub(r"^(?:the|my)\s+", "", phrase.lower().strip())
            if low in APP_ALIASES or any(low == a.lower() for a in DEFAULT_APPS):
                return canonical_app(phrase, self.installed)
            if low in _NOT_AN_APP or len(low) < 2:
                # "open the app where I keep my notes": the slot caught a filler word. Planning it as an app
                # called "The" failed first and only then reached the LLM (14 s, live); go to the LLM directly.
                raise Escalate(f"{phrase!r} is not an app name")
            if is_reference(phrase) or low in _PLACEHOLDERS:
                ref = ("the other app" if "other" in low.split() else "that app") if low in _PLACEHOLDERS else phrase
                v = ctx.resolve(ref, kind="app")
                if v:
                    return v
                raise Escalate(f"can't resolve {phrase!r}")
            return canonical_app(phrase, self.installed)
        if default_last and ctx.last_app:
            return ctx.last_app
        if required:
            raise Escalate("no app named")
        return None

    def _path(self, phrase: str, ctx: Context) -> str:
        if is_reference(phrase) or phrase.lower().strip() in _PLACEHOLDERS:
            v = ctx.resolve(phrase, kind="folder") or ctx.resolve("the same folder")
            if v:
                return v
            raise Escalate(f"can't resolve folder {phrase!r}")
        m = match_folder(phrase, self.folders)
        if m:
            return m
        raise Escalate(f"unknown folder {phrase!r}")

    def _folder_said(self, text: str) -> tuple[str, int, int] | None:
        """A known folder said by its whole name after in/inside/into/at/from, at the end or the start of the clause
        ("npm test in website", "in voxos run pytest", "claude code in opengrid terminal"): (path, start, end)."""
        from voxos.agent.terminal import known_folder
        t = text.rstrip(" .!?")
        m = re.search(r"\s(?:in|inside|into|at|from)\s+(?P<f>(?:my\s+|the\s+|our\s+)?[\w.~-]+(?:\s+[\w.~-]+){0,2}?"
                      r"(?:\s+(?:folder|directory|project|repo))?)(?:\s+(?:please|for me|now))?$", " " + t, re.I)
        if m:
            f = known_folder(m.group("f"), self.folders)
            if f:
                return f, m.start() - 1 if m.start() else 0, len(t)
        m = re.match(r"^(?:(?:now|and|then|ok(?:ay)?|so)\s+)*(?:in|inside|from)\s+(?P<f>(?:my\s+|the\s+)?[\w.~-]+"
                     r"(?:\s+(?:folder|directory|project|repo))?)\s*,?\s+", t, re.I)
        if m:
            f = known_folder(m.group("f"), self.folders)
            if f:
                return f, 0, m.end()
        return None

    def _path_from_text(self, c: Clause, ctx: Context, required: bool) -> str | None:
        said = self._folder_said(c.text)
        if said:
            return said[0]          # the folder named by all its words ("opengrid terminal" is opengrid-terminal)
        if c.slot("path"):
            slot = c.slot("path")
            longer = re.search(rf"\b{re.escape(slot)}((?:[\s-]+[\w-]+){{1,3}}?)\s+(?:folder|directory|dir|project|repo)\b",
                               c.text, re.I)
            if longer and not is_reference(slot):
                # "the opengrid terminal folder": the slot caught "opengrid"; a folder named by all the words wins
                whole = slot + longer.group(1)
                m = match_folder(whole, self.folders)
                if m and _tok(os.path.basename(m.rstrip("/"))) == _tok(whole):
                    return m
            return self._path(slot, ctx)
        t = c.text
        if re.search(r"\b(?:in\s+)?(?:the\s+same\s+(?:folder|directory|place)|there)\b", t, re.I):
            v = ctx.resolve("the same folder")
            if v:
                return v
        m = _PATH_IN_TEXT.search(t)
        if m:
            return self._path(m.group(2), ctx)
        if required:
            raise Escalate("no folder")
        return None


_OFF_ON = re.compile(r"^(?:(?:please|can\s+you|could\s+you)\s+)?(?:turn|switch|toggle)\s+(?:the\s+|my\s+)?(?P<x>[\w -]+?)\s+"
                     r"off\s+(?:and|then|and\s+then)\s+(?:back\s+)?on(?:\s+again)?(?:\s+please)?[.!]*$", re.I)
# a level setting other than the volume, and the words that say the sound is meant
_OTHER_LEVEL = re.compile(r"\b(?:brightness|bright|brighter|dim|dimmer|display|screen)\b", re.I)
_SOUND_SAID = re.compile(r"\b(?:volume|sound|audio|loud\w*|quiet\w*|mute|unmute|speakers?|music|song|hear|turn\s+it\s+(?:up|down))\b",
                         re.I)


# "for the website project: ...", "in my dotfiles folder, ...": where the whole request happens, said once up front
_SCOPE = re.compile(r"^(?:(?:ok(?:ay)?|so|alright)[\s,]+)*(?:for|in|inside|over\s+in|within)\s+(?:the\s+|my\s+|our\s+)?"
                    r"(?P<f>[\w.-]+(?:[\s-][\w.-]+)?)\s+(?:project|folder|repo|directory)\s*[:,]", re.I)
_LIST_LEAD = r"^(?:(?:please|can you|could you|uh|um|so|now|ok(?:ay)?|and|then|also)[\s,]+)*"
_OPEN_SITES = re.compile(_LIST_LEAD + r"(?:open(?:\s+up)?|pull\s+up|bring\s+up|load|go\s+to)\s+(?P<items>.+?)"
                         r"(?:\s+(?:in|as)\s+(?:separate|different|new|their\s+own|(?:a\s+)?few)\s+tabs|"
                         r"\s+each\s+in\s+(?:a\s+)?(?:new|its\s+own)\s+tab)?\s*[.!]*$", re.I)
# "open three tabs: github, gmail and youtube": as many sites as the tabs counted
_OPEN_N_SITES = re.compile(_LIST_LEAD + r"(?:open(?:\s+up)?|pull\s+up|give\s+me|make)\s+(?P<n>two|three|four|five|[2-5])\s+(?:new\s+)?"
                           r"tabs(?:\s*[:,-]\s*|\s+(?:with|for|to)\s+)(?P<items>.+?)\s*[.!]*$", re.I)
_CLOSE_SITES = re.compile(_LIST_LEAD + r"close\s+(?P<items>.+?)(?:\s+tabs?)?(?:\s+too)?\s*[.!]*$", re.I)
_DOMAIN = re.compile(r"^(?:https?://)?[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}(?:/\S*)?$", re.I)


def _site_url(item: str) -> str | None:
    w = item.strip().strip(".,").lower()
    w = re.sub(r"\s+(?:website|site|page|one|tab)$", "", w)
    for k in (w, re.sub(r"^(?:the|my)\s+", "", w)):
        if k in SITES:
            return SITES[k]
    if _DOMAIN.match(w) and not re.search(r"\.(?:pdf|docx?|txt|md|xlsx|csv|png|jpe?g|py|json)$", w):
        return w if w.startswith("http") else "https://" + w
    return None


def site_list_steps(text: str, installed=None) -> list[Action] | None:
    """'open youtube, github and the python docs', 'pull up github, apple and hacker news': two or more websites,
    each in its own tab. 'close youtube and apple': those tabs. Every item has to be a known site or a web address
    (an app among them, or a word that is neither, leaves it to the planners)."""
    t = (text or "").strip()
    apps = {a.lower() for a in (installed or [])} | set(APP_ALIASES)
    for pat, closing in ((_OPEN_N_SITES, False), (_OPEN_SITES, False), (_CLOSE_SITES, True)):
        m = pat.match(t)
        if not m:
            continue
        items = [x for x in re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", m.group("items")) if x.strip()]
        if len(items) < (1 if closing else 2):
            return None
        if pat is _OPEN_N_SITES and len(items) != ({"two": 2, "three": 3, "four": 4, "five": 5}.get(m.group("n").lower())
                                                   or int(m.group("n"))):
            return None                 # "open three tabs: github and gmail": the count and the sites don't agree
        urls = []
        for x in items:
            bare = re.sub(r"^(?:the|my)\s+|\s+(?:website|site|page|one|tab)$", "", x.strip().lower())
            u = _site_url(x)
            if u is None or bare in apps:
                return None
            urls.append(u)
        if closing:
            from urllib.parse import urlparse
            return [Action("close_tab", {"query": urlparse(u if "//" in u else "https://" + u).netloc.removeprefix("www.")},
                           why=t) for u in urls]
        return [Action("open_url", {"url": u}, why=t) for u in urls]
    return None
