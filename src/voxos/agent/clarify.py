"""One question before a request that can't be done as said, instead of a guess.

A person asked "fix it" with nothing on the table, "set the volume to twenty or thirty", "turn on dark mode and
light mode", "open studio" with two apps of that name, "text mom the usual", "send a text saying I'm outside" or
"delete some of the logs" asks back. Each function here reads the request (and what the conversation has touched)
and returns a Question: what to ask, and what the request is once it is answered. None: the request is clear enough
to go on as said. Nothing here knows any one benchmark phrase; each is a shape of request that leaves out or doubles
the one thing the step needs.

No answer, or "no": nothing is done and `none` is said.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

from voxos.nlu.normalize import looks_like_request

_LEAD = r"(?:(?:ok(?:ay)?|so|now|and|then|please|hey|just|um+|uh+|can\s+you|could\s+you|would\s+you|will\s+you)[\s,]+)*"
_POLITE_END = r"(?:[\s,]+(?:for\s+me|please|pls|now|right\s+now|real\s+quick|thanks|thank\s+you))*[.!?]*"


@dataclass
class Question:
    question: str
    resume: Callable[[str], str | None]      # the answer -> the request to run (None: nothing to run)
    none: str = "Okay, I didn't do anything."
    options: list[str] = field(default_factory=list)
    why: str = "the request leaves out what it is about"


def _clean(answer: str) -> str:
    a = re.sub(r"^\W*(?:um+|uh+|oh|ok(?:ay)?|well|so|yeah|yes)\b[\s,]*", "", (answer or "").strip(), flags=re.I)
    return a.strip().rstrip(".!?").strip()


# ------------------------------------------------------------------------------------------- nothing to refer to
_REF = (r"(?:it|that|this|those|these|them|the\s+thing|that\s+thing|this\s+thing|the\s+stuff|that\s+stuff|"
        r"(?:the|that|this)\s+(?:link|website|site|web\s*page|page|file|document|doc|song|track|video|photo|picture|"
        r"app|application|program|folder)|"
        # "open another one", "close the other one", "open a new one": one of something never named
        r"(?:another|a\s+new|the\s+other|the\s+next|the\s+last|the\s+first|the\s+second|the\s+same)\s+one|one\s+more)")
# "another one please", "one more": more of something never named
_MORE_OF = re.compile(r"^(?:(?:and|ok(?:ay)?|now|so|um+|uh+)[\s,]+)*(?:another\s+one|one\s+more(?:\s+time)?|another)"
                      r"(?:\s+(?:please|pls|thanks))?\s*[.!?]*$", re.I)
_BARE_PICK = re.compile(r"^(?:(?:and|ok(?:ay)?|now|so|um+|uh+|no|yes|yeah)[\s,]+)*(?:(?:open|pick|choose|select|do|use|"
                        r"take|show\s+me|go\s+with)\s+)?(?:the\s+)?(?P<n>first|second|third|fourth|fifth|last|top|bottom|"
                        r"other|next)\s+one(?:\s+(?:please|pls|then))?\s*[.!?]*$", re.I)
_BARE_ASKS = (
    # "search the web", "look something up online", "do a google search": what to search for
    (re.compile(rf"^{_LEAD}(?:search\s+(?:the\s+web|the\s+internet|online|google|the\s+net)(?:\s+for\s+(?:me|something))?|"
                rf"(?:google|look\s+up|search(?:\s+up)?)\s+something(?:\s+(?:up|online))?(?:\s+for\s+me)?|look\s+something\s+up(?:\s+online)?|"
                rf"do\s+an?\s+(?:web\s+|google\s+|internet\s+)?search|search\s+for\s+something|"
                rf"open\s+a\s+(?:web\s+)?search){_POLITE_END}$", re.I), "What should I search for?", "search for {x}"),
    # "search amazon", "look on youtube": a site to search, nothing to search for said
    (re.compile(rf"^{_LEAD}(?:search|look\s+on|search\s+on|do\s+a\s+search\s+on)\s+(?P<site>amazon|youtube|ebay|wikipedia|"
                rf"reddit|github|etsy|spotify){_POLITE_END}$", re.I), "What should I search for?", "search {site} for {x}"),
    (re.compile(rf"^{_LEAD}(?:send|write)\s+(?:a\s+)?(?:message|text|imessage)(?:\s+to\s+someone)?{_POLITE_END}$|"
                rf"^{_LEAD}(?:text|message)(?:\s+someone)?{_POLITE_END}$", re.I), "Who should I text?", "text {x}"),
    (re.compile(rf"^{_LEAD}(?:send|write)\s+(?:an\s+)?e-?mail(?:\s+to\s+someone)?{_POLITE_END}$|"
                rf"^{_LEAD}e-?mail(?:\s+someone)?{_POLITE_END}$", re.I), "Who should I email?", "email {x}"),
    (re.compile(rf"^{_LEAD}remind\s+me{_POLITE_END}$|^{_LEAD}(?:set|make|create)\s+(?:a\s+)?reminder{_POLITE_END}$", re.I),
     "What should I remind you about, and when?", "remind me {x}"),
    (re.compile(rf"^{_LEAD}(?:put|add)\s+(?:that|it|this)\s+(?:on|to|in)\s+(?:my\s+|the\s+)?calendar{_POLITE_END}$", re.I),
     "What should I put on your calendar?", "add {x} to my calendar"),
    (re.compile(rf"^{_LEAD}(?P<v>e-?mail|text|message|call|ring|tell|ask|ping)\s+(?:him|her|them)(?:\s+back)?(?P<rest>\s+.*?)?"
                rf"{_POLITE_END}$", re.I), "Who do you mean?", "{v} {x} {rest}"),
)
# (verb as said, what the question asks, how the answer is put back): {x} is the answer
_VAGUE = (
    (r"fix|repair", "What should I fix?", "fix {x}"),
    (r"do|handle|sort\s+out|take\s+care\s+of|deal\s+with|finish|get\s+done", "What would you like me to do?", None),
    (r"send|forward|share", "What should I send, and to whom?", None),
    (r"open|pull\s+up|bring\s+up|show(?:\s+me)?|launch|go\s+to|visit|take\s+me\s+to|head\s+to|navigate\s+to|load",
     "What should I open?", "open {x}"),
    (r"play|put\s+on", "What should I play?", "play {x}"),
    (r"turn\s+on|switch\s+on|enable", "What should I turn on?", "turn on {x}"),
    (r"turn\s+off|switch\s+off|disable", "What should I turn off?", "turn off {x}"),
    (r"close|quit|exit|shut\s+down|kill", "What should I close?", "quit {x}"),
    (r"delete|remove|trash|erase", "What should I delete?", "delete {x}"),
    (r"look\s+up|google|search(?:\s+for)?|search\s+the\s+web\s+for|find", "What should I search for?",
     "search for {x}"),
)
# "move it to the desktop", "copy that to documents", "make it bigger", "change it to 50", "email her the link":
# the rest of the request is said, what it is about isn't
_REST_AFTER = re.compile(rf"^{_LEAD}(?P<v>move|copy|duplicate|make|turn|change|set|put|email|text|send|rename)\s+"
                         rf"(?P<ref>it|that|this|them|those|the\s+thing|(?:the|that|this)\s+(?:file|document|doc|folder))\s+"
                         # "put it in dark mode", "turn it to do not disturb": "it" is the Mac (a mode said), not a thing
                         rf"(?!(?:to|into|in|on)\s+(?:dark|light|night|airplane|low\s+power|focus|silent)(?:\s+mode)?\b|"
                         rf"(?:to|into|in|on)\s+(?:do\s+not\s+disturb|night\s+shift)\b)"
                         rf"(?P<rest>(?:to|into|in|onto|as|bigger|smaller|"
                         rf"larger|wider|faster|slower)\b.*?){_POLITE_END}$",
                         re.I)
# "delete everything", "erase it all", "wipe all of it": with nothing said before, everything is nothing in particular
_ALL_GONE = re.compile(rf"^{_LEAD}(?P<v>delete|remove|erase|trash|wipe|clear|get\s+rid\s+of)\s+(?:out\s+)?(?:everything|"
                       rf"it\s+all|all\s+of\s+it|all\s+of\s+them|all\s+of\s+that|all\s+that|the\s+whole\s+thing)"
                       rf"{_POLITE_END}$", re.I)
_PARTICLE_AFTER = {"turn on": ("turn", "on"), "turn off": ("turn", "off"), "switch on": ("switch", "on"),
                   "switch off": ("switch", "off"), "look up": ("look", "up"), "pull up": ("pull", "up"),
                   "bring up": ("bring", "up"), "sort out": ("sort", "out"), "put on": ("put", "on")}


def _QUERY_SAID(put: str | None, answer: str) -> bool:
    """"What should I search for?" -> "how tall is the eiffel tower": a question is what to search, not a request."""
    return bool(put and put.startswith("search for") and
                re.match(r"(?:how|what|what's|who|whose|when|where|why|which|is|are|was|were|does|do|did|can|could|"
                         r"will|should)\b", answer.strip(), re.I))


def _vague_pattern(verbs: str) -> re.Pattern:
    split = [f"{a}\\s+{_REF}\\s+{b}" for v, (a, b) in _PARTICLE_AFTER.items() if re.fullmatch(verbs, v)]
    alts = [f"(?:{verbs})\\s+{_REF}"] + split
    bare = f"|(?:{verbs})" if re.fullmatch(verbs, "search") or re.fullmatch(verbs, "google") or \
        re.fullmatch(verbs, "turn on") or re.fullmatch(verbs, "turn off") or re.fullmatch(verbs, "open") or \
        re.fullmatch(verbs, "launch") else ""
    # "send that to him": a person never named either
    # "send the file to sam": the person is said, the thing isn't
    return re.compile(rf"^{_LEAD}(?:{'|'.join(alts)}{bare})(?:\s+(?:to|for|with)\s+(?:him|her|them)|\s+to\s+(?!the\b|my\b)[a-z]+(?:\s+[a-z]+)?)?(?:\s+again)?"
                      rf"{_POLITE_END}$", re.I)


_VAGUE_RX = [(_vague_pattern(v), q, put) for v, q, put in _VAGUE]


def nothing_referred(ctx) -> bool:
    """The conversation has touched nothing a bare "it" could be (no earlier request, nothing opened, read,
    found or sent)."""
    if ctx is None:
        return True
    return not (getattr(ctx, "history", None) or getattr(ctx, "entities", None) or
                getattr(ctx, "last_actions", None) or getattr(ctx, "last_message", None) or
                getattr(ctx, "last_read", None) or getattr(ctx, "last_list", None))


def vague_reference(text: str, ctx, pending_drafts: bool = False) -> Question | None:
    """'fix it', 'do the thing', 'send it', 'turn it on', 'look it up', a bare 'search', with nothing said before that
    it could be: what is it?"""
    t = (text or "").strip()
    if not t or not nothing_referred(ctx):
        return None
    if re.match(rf"^{_LEAD}(?:play|put\s+on)\s+the\s+(?:next|previous|last)\s+(?:one|song|track)(?:\s+again)?{_POLITE_END}$",
                t, re.I):
        return None     # "play the next one": the next track, nothing to ask (worker 53: it asked "What should I play?")
    m = _ALL_GONE.match(t)
    if m:
        verb = m.group("v").lower()

        def gone(answer: str, verb=verb) -> str | None:
            a = _clean(answer)
            if not a or re.fullmatch(r"(?:everything|all(?:\s+of\s+it)?|it\s+all|you\s+(?:pick|choose|decide))", a, re.I):
                return None         # still nothing in particular: nothing is deleted
            return a if looks_like_request(a) else f"{verb} {a}"
        return Question(f"What should I {verb}?", gone, f"Okay, I didn't {verb} anything.",
                        why="'everything' with nothing said before it")
    if _MORE_OF.match(t):
        def another(answer: str) -> str | None:
            a = _clean(answer)
            if not a:
                return None
            if looks_like_request(a):
                return a
            # "a terminal window", "another tab": the thing named, a new one of it opened
            noun = re.sub(r"^(?:an?|another|one\s+more|a\s+new|new|the)\s+", "", a, flags=re.I).strip(" .!")
            if not noun or len(noun.split()) > 4 or re.match(r"(?i)(?:no|nothing|never\s*mind|forget\s+it|cancel)\b", noun):
                return None
            return f"open a new {noun}"
        return Question("Another what?", another,
                        "Okay, I didn't do anything, since I don't know what you meant.",
                        why="'another one' with nothing said before it")
    for rx, q, put in _BARE_ASKS:
        m = rx.match(t)
        if m:
            # "send a message", "remind me", "email him" with nobody said before: who / what, then the request
            def resume(answer: str, put=put, m=m) -> str | None:
                a = _clean(answer)
                if not a:
                    return None
                if looks_like_request(a) and not re.match(r"(?:to|about)\b", a, re.I) and not _QUERY_SAID(put, a):
                    return a
                g = {k: (v or "").strip() for k, v in m.groupdict().items()}
                return re.sub(r"\s+", " ", put.format(x=a, **{"rest": "", "v": ""} | g)).strip()
            return Question(q, resume, "Okay, I didn't do anything, since I don't know what you meant.",
                            why="the request leaves out who or what")
    m = _BARE_PICK.match(t)
    if m:
        # "the second one" with nothing listed or said before: the second of what? (it skipped a track)
        n = m.group("n").lower()
        return Question(f"The {n} what?", lambda answer: _clean(answer) if looks_like_request(_clean(answer)) else None,
                        "Okay, I didn't do anything, since I don't know what you meant.",
                        why="a pick with nothing listed before it")
    m = _REST_AFTER.match(t)
    if m and re.search(r"(?::|\s-)\s*\w", m.group("rest")):
        m = None        # "put this in a note: locker 22": what "this" is comes after the colon
    if m:
        verb, rest = m.group("v").lower(), m.group("rest").strip()

        def put_in(answer: str, verb=verb, rest=rest) -> str | None:
            a = _clean(answer)
            if not a:
                return None
            if looks_like_request(a):
                return a
            if verb in ("change", "set") and re.match(r"to\b", rest):
                return f"set the {re.sub(r'^(?:the|my)\s+', '', a, flags=re.I)} {rest}"
            return f"{verb} {a} {rest}"
        what = {"email": "What should I email", "text": "What should I text", "send": "What should I send"}.get(
            verb, f"What should I {verb}")
        return Question(f"{what} {rest}?" if verb not in ("email", "text", "send") else f"{what}, and to whom?",
                        put_in, "Okay, I didn't do anything, since I don't know what you meant.")
    for rx, q, put in _VAGUE_RX:
        if not rx.match(t):
            continue
        if q.startswith("What should I send") and pending_drafts:
            return None             # a draft open in Mail is what "send it" means (the draft path)

        def resume(answer: str, put=put) -> str | None:
            a = _clean(answer)
            if not a:
                return None
            if looks_like_request(a) and not _QUERY_SAID(put, a):
                return a            # "turn on the wifi": the answer is the request
            return put.format(x=a) if put else None
        return Question(q, resume, "Okay, I didn't do anything, since I don't know what you meant.")
    return None


# ------------------------------------------------------------------------------------------------- "A or B"
_NUM_WORDS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve "
                                         "thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split())}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80,
         "ninety": 90, "hundred": 100, "a hundred": 100, "one hundred": 100}
_NUM = (r"(?:\d{1,3}(?:\s*(?:%|percent))?|(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)(?:[\s-](?:one|two|"
        r"three|four|five|six|seven|eight|nine))?|(?:a\s+|one\s+)?hundred|zero|one|two|three|four|five|six|seven|eight|"
        r"nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen)(?:\s+percent)?")


def spoken_number(s: str) -> int | None:
    s = re.sub(r"\s*(?:%|percent)$", "", (s or "").strip().lower())
    if s.isdigit():
        return int(s)
    if s in _NUM_WORDS:
        return _NUM_WORDS[s]
    if s in _TENS:
        return _TENS[s]
    m = re.fullmatch(r"(\w+)[\s-](\w+)", s)
    if m and m.group(1) in _TENS and m.group(2) in _NUM_WORDS:
        return _TENS[m.group(1)] + _NUM_WORDS[m.group(2)]
    return None


_LEVEL_NOUN = r"(?P<noun>volume|sound|brightness)"
_LEVEL_OR = re.compile(rf"^{_LEAD}(?:set|put|turn|change|make|adjust)\s+(?:the\s+|my\s+)?{_LEVEL_NOUN}(?:\s+level)?"
                       rf"\s+(?:to|at|up\s+to|down\s+to)\s+(?P<a>{_NUM})\s+or\s+(?:to\s+)?(?P<b>{_NUM})"
                       rf"{_POLITE_END}$", re.I)
# "set the brightness to 20 and to 90", "volume to 30 and 70": two levels for one thing, at once
_LEVEL_AND = re.compile(rf"^{_LEAD}(?:set|put|turn|change|make|adjust)\s+(?:the\s+|my\s+)?{_LEVEL_NOUN}(?:\s+level)?"
                        rf"\s+(?:to|at)\s+(?P<a>{_NUM})\s*,?\s+(?:and|&)\s+(?:also\s+)?(?:to\s+|at\s+)?(?P<b>{_NUM})"
                        rf"{_POLITE_END}$", re.I)


def _level_question(m: re.Match, joined: str) -> Question | None:
    a, b = spoken_number(m.group("a")), spoken_number(m.group("b"))
    if a is None or b is None or a == b:
        return None
    if a == 100 and b < 100 and m.re is _LEVEL_AND and re.fullmatch(r"(?:a|one)\s+hundred", m.group("a").strip(), re.I):
        return None             # "a hundred and twenty percent" is one number (120), not two levels
    noun = m.group("noun").lower()
    noun = "volume" if noun == "sound" else noun
    opts = [str(a), str(b)]

    def resume(answer: str) -> str | None:
        ans = _clean(answer).lower()
        nums = [spoken_number(x) for x in re.findall(_NUM, ans, re.I)]
        nums = [n for n in nums if n is not None]
        if len(nums) == 1:
            return f"set the {noun} to {nums[0]}"
        if re.search(r"\b(?:first|former|lower|less)\b", ans):
            return f"set the {noun} to {min(a, b) if 'lower' in ans or 'less' in ans else a}"
        if re.search(r"\b(?:second|latter|last|higher|more)\b", ans):
            return f"set the {noun} to {max(a, b) if 'higher' in ans or 'more' in ans else b}"
        return None
    what = "to set it to" if joined == "or" else "it should be: it can't be both"
    return Question(f"Should I set the {noun} to {a} or {b}?", resume,
                    f"Okay, I left the {noun} as it is.", opts,
                    f"two levels said for the {noun}, {what}")


def level_choice(text: str) -> Question | None:
    t = (text or "").strip()
    m = _LEVEL_OR.match(t)
    if m:
        return _level_question(m, "or")
    m = _LEVEL_AND.match(t)
    if m:
        return _level_question(m, "and")
    return None


_OPEN_OR = re.compile(rf"^{_LEAD}(?P<v>open|launch|start|pull\s+up|bring\s+up|switch\s+to|use)\s+(?:the\s+)?"
                      rf"(?P<a>[\w.' -]+?)\s+or\s+(?:the\s+)?(?P<b>[\w.' -]+?)(?:\s+app)?{_POLITE_END}$", re.I)


def app_choice(text: str, installed: list[str], resolve: Callable[[str, list[str]], str | None]) -> Question | None:
    """'open safari or chrome': both installed apps, so which?"""
    m = _OPEN_OR.match((text or "").strip())
    if not m:
        return None
    a, b = resolve(m.group("a"), installed), resolve(m.group("b"), installed)
    if not a or not b or a == b:
        return None
    verb = m.group("v").lower()
    opts = [a, b]

    def resume(answer: str) -> str | None:
        ans = _clean(answer)
        hit = resolve(ans, installed) or resolve(re.sub(r"^(?:the\s+)|\s+(?:one|please)$", "", ans, flags=re.I),
                                                  installed)
        if hit in opts:
            return f"{verb} {hit}"
        from voxos.agent.loop import pick_option
        k = pick_option(ans, opts, paths=False)
        return f"{verb} {opts[k]}" if k is not None else None
    return Question(f"Which one: {a} or {b}?", resume, "Okay, I didn't open either.", opts,
                    "two apps said, one to open")


# ------------------------------------------------------------------------------------- one thing two ways at once
_MODE_BOTH = re.compile(rf"^{_LEAD}(?:turn\s+on|switch\s+(?:on|to)|enable|put\s+(?:it\s+)?(?:in|on)|use|set\s+(?:it\s+)?to)"
                        rf"\s+(?P<a>dark|light)\s+mode\s+(?:and|&|plus)\s+(?:also\s+)?(?P<b>dark|light)(?:\s+mode)?"
                        rf"{_POLITE_END}$", re.I)


def opposite_modes(text: str) -> Question | None:
    """'turn on dark mode and light mode': the appearance can only be one."""
    m = _MODE_BOTH.match((text or "").strip())
    if not m or m.group("a").lower() == m.group("b").lower():
        return None

    def resume(answer: str) -> str | None:
        ans = _clean(answer).lower()
        said = set(re.findall(r"\b(dark|light)\b", ans))
        if len(said) == 1:
            return f"switch to {said.pop()} mode"
        if re.search(r"\bfirst\b", ans):
            return f"switch to {m.group('a').lower()} mode"
        if re.search(r"\b(?:second|last)\b", ans):
            return f"switch to {m.group('b').lower()} mode"
        return None
    return Question("Dark mode or light mode? It can only be one.", resume, "Okay, I left the appearance as it is.",
                    ["dark", "light"], "both appearances said")


# ------------------------------------------------------------------------------------- an app name that fits two
_OPEN_ONE = re.compile(rf"^{_LEAD}(?P<v>open|launch|start|pull\s+up|bring\s+up|switch\s+to|fire\s+up)\s+(?:the\s+|my\s+)?"
                       rf"(?P<n>[a-z][\w.'-]*(?:\s+[a-z][\w.'-]*)?)(?:\s+app)?{_POLITE_END}$", re.I)
# a suite's name, which is no one app: its apps are the ones whose names start with the maker's
_SUITES = {"office": "Microsoft ", "microsoft office": "Microsoft ", "microsoft": "Microsoft ", "adobe": "Adobe ",
           "creative cloud apps": "Adobe ", "iwork": None}
_IWORK = ("Pages", "Numbers", "Keynote")


def apps_that_fit(name: str, installed: list[str], aliases: dict[str, str]) -> list[str]:
    """Installed apps a spoken name could be when it isn't one app's name: several whose names have it as a whole
    word ('studio': Visual Studio Code, Android Studio), or a suite's apps ('office': Word, Excel, PowerPoint)."""
    n = re.sub(r"\s+", " ", (name or "").strip().lower())
    if not n or any(a.lower() == n for a in installed) or n in aliases:
        return []
    if n in _SUITES:
        pre = _SUITES[n]
        return [a for a in installed if (a.startswith(pre) if pre else a in _IWORK)]
    words = n.split()
    return [a for a in installed
            if re.search(rf"(?<![\w]){re.escape(n)}(?![\w])", a.lower()) and len(a.split()) > len(words)]


def app_name_choice(text: str, installed: list[str], aliases: dict[str, str]) -> Question | None:
    m = _OPEN_ONE.match((text or "").strip())
    if not m:
        return None
    fits = apps_that_fit(m.group("n"), installed, aliases)
    if len(fits) < 2:
        return None
    fits = fits[:4]
    verb = m.group("v").lower()
    listed = ", ".join(fits[:-1]) + " or " + fits[-1]

    def resume(answer: str) -> str | None:
        from voxos.agent.loop import pick_option
        ans = _clean(answer)
        exact = [a for a in fits if a.lower() == ans.lower()]
        k = fits.index(exact[0]) if exact else pick_option(ans, fits, paths=False)
        return f"{verb} {fits[k]}" if k is not None else None
    return Question(f"Which one: {listed}?", resume, f"Okay, I didn't open anything.", fits,
                    f"several apps fit '{m.group('n')}'")


# ------------------------------------------------------------------------------------------------- "the usual"
_USUAL = re.compile(r"\b(?P<u>(?:the|my|our)\s+usual(?:\s+(?:one|thing|order|stuff|playlist|song|place|spot|time|"
                    r"message|text|reply|music))?|(?:the\s+)?same\s+as\s+(?:always|usual)|what\s+i\s+always\s+"
                    r"(?:get|have|order|play|say|send))\s*[.!?]*$", re.I)


def the_usual(text: str) -> Question | None:
    """'text mom the usual', 'play my usual playlist', 'order the usual': VoxOS keeps no "usual", so what is it?
    Only when "the usual" is the whole of what the request is about (at most the verb and who before it), not a
    message that mentions it ("text sam I'll have the usual" is sent as said)."""
    t = (text or "").strip()
    m = _USUAL.search(t)
    if not m:
        return None
    before = re.sub(rf"^{_LEAD}", "", t[:m.start()], flags=re.I).strip()
    if not before or len(before.split()) > 3 or not looks_like_request(before):
        return None
    if re.search(r"\b(?:i|i'?ll|i'?m|we|we'?ll|you|he|she|they)\b", before, re.I):
        return None
    u = m.group("u")

    def resume(answer: str) -> str | None:
        a = _clean(answer)
        if not a:
            return None
        if looks_like_request(a) and not re.match(r"(?:text|message|tell)\b", before, re.I):
            return a
        return f"{t[:m.start()]}{a}"
    return Question(f"What's {re.sub(r'^(?:my|our)\b', 'your', u, flags=re.I)}? I don't keep a record of it.",
                    resume, "Okay, I didn't do anything, since I don't know what the usual is.",
                    why="'the usual' isn't something VoxOS knows")


# ------------------------------------------------------------------------------------------------ no recipient
_NO_WHO = re.compile(rf"^{_LEAD}(?:send|shoot|fire\s+off|write)\s+(?:a|an)\s+(?:(?:quick|short|little|new|brief)\s+)?(?P<k>text|message|imessage|sms|email|"
                     rf"e-mail)(?:\s+(?:message))?\s+(?P<sep>saying|that\s+says|that|which\s+says|reading|with)\s+"
                     rf"(?P<body>.+)$|^{_LEAD}(?P<k2>text|message|email)\s+(?P<sep2>saying|that\s+says)\s+(?P<body2>.+)$",
                     re.I | re.S)


def no_recipient(text: str) -> Question | None:
    """'send a text saying I'm outside', 'send an email saying the build is green': to whom?"""
    m = _NO_WHO.match((text or "").strip())
    if not m:
        return None
    kind = (m.group("k") or m.group("k2")).lower()
    sep = (m.group("sep") or m.group("sep2")).lower()
    body = (m.group("body") or m.group("body2")).strip()
    email = kind.startswith("e")
    if sep == "with":
        sep = "saying"

    def resume(answer: str) -> str | None:
        who = re.sub(r"^(?:to\s+)?(?:it'?s\s+|send\s+it\s+to\s+)?", "", _clean(answer), flags=re.I).strip()
        if not who or looks_like_request(who):
            return None
        return f"{'email' if email else 'text'} {who} {'saying' if sep.startswith('that says') else sep} {body}"
    q = "Who should I email?" if email else "Who should I text?"
    return Question(q, resume, f"Okay, I didn't send it, since I don't know who it's for.",
                    why="no one to send it to was said")


# ------------------------------------------------------------------------------------- "some of them", "a few"
_SOME = re.compile(rf"^{_LEAD}(?P<v>delete|remove|trash|erase|get\s+rid\s+of|throw\s+away|close|quit|move|"
                   rf"archive)\s+(?P<q>some|a\s+few|a\s+couple|a\s+couple\s+of|several|a\s+bunch|a\s+bunch\s+of|"
                   rf"a\s+handful|a\s+handful\s+of|a\s+number\s+of)\s+(?:of\s+)?(?:the\s+|my\s+|these\s+|those\s+)?"
                   rf"(?P<what>[\w.' -]+?){_POLITE_END}$", re.I)


def unclear_quantity(text: str, tabs: list[str] | None = None) -> Question | None:
    """'delete some of the logs on my desktop', 'close a few tabs': which ones? (the 7B rm'd every log and closed
    three tabs it chose)."""
    m = _SOME.match((text or "").strip())
    if not m:
        return None
    verb = m.group("v").lower()
    what = m.group("what").strip()
    head = re.split(r"\s+(?:on|in|from|at|inside)\s+", what, maxsplit=1)
    noun = head[0]
    where = what[len(noun):]
    opts = list(tabs or []) if re.match(r"tabs?\b", noun, re.I) else []
    listed = (": " + ", ".join(opts[:5][:-1]) + " or " + opts[:5][-1]) if len(opts) >= 2 else ""

    def resume(answer: str) -> str | None:
        a = _clean(answer)
        if not a or re.match(r"(?:some|a\s+few|any|whichever|you\s+(?:pick|choose|decide))\b", a, re.I):
            return None             # "you pick": not for VoxOS to choose what goes
        if looks_like_request(a):
            return a
        if opts:
            return f"{verb} the {a} {'tabs' if ' and ' in a or ',' in a else 'tab'}"
        return f"{verb} {a}{where}"
    return Question(f"Which {noun} should I {verb}{listed}?", resume,
                    f"Okay, I didn't {verb} any, since you didn't say which.", opts[:5],
                    "how many and which weren't said")


# -------------------------------------------------------------------------------------- a reply to no one email
_REPLY_BARE = re.compile(rf"^{_LEAD}(?:reply|respond|answer|write\s+back)(?:\s+to\s+(?:the|that|this|an|my)\s+"
                         rf"(?:e-?mail|message|mail))?\s+(?P<rest>(?:saying|with|and\s+say|that)\b.*)$", re.I | re.S)


def reply_which(text: str, inbox: list[dict], selected: bool = False) -> Question | None:
    """'reply saying sounds good' with several emails in the inbox and none picked: which one?"""
    m = _REPLY_BARE.match((text or "").strip())
    if not m or selected or len(inbox) < 2:
        return None
    pool = inbox[:5]

    def sender(d: dict) -> str:
        s = str(d.get("from") or "")
        name = re.match(r"\s*([^<@]+?)\s*<", s)
        return (name.group(1) if name else s.split("@")[0]).strip()
    labels = [f"{(d.get('subject') or 'no subject').strip()} from {sender(d)}" for d in pool]
    listed = ", ".join(labels[:-1]) + " or " + labels[-1]

    def resume(answer: str) -> str | None:
        from voxos.agent.loop import pick_option
        k = pick_option(_clean(answer), labels, paths=False)
        if k is None:
            return None
        d = pool[k]
        subj = re.sub(r"[^\w\s'-]", " ", str(d.get("subject") or "")).strip()
        return f"reply to {sender(d)}'s email about {subj} {m.group('rest')}" if subj else \
            f"reply to {sender(d)}'s email {m.group('rest')}"
    return Question(f"Which email: {listed}?", resume, "Okay, I didn't reply to any email.", labels,
                    "several emails and none named")


# ------------------------------------------------------------------------------------- a group with no members
_GROUP = (r"(?P<g>(?:the|my|our)\s+(?:whole\s+)?(?:team|coworkers|co-workers|colleagues|staff|department|class|office|"
          r"committee|board|crew|squad|club)|everyone|everybody|all\s+of\s+them)")
_TO_GROUP = re.compile(rf"^{_LEAD}(?P<v>e-?mail|send\s+an?\s+e-?mail\s+to|write\s+to)\s+{_GROUP}\s+(?P<rest>(?:about|saying|"
                       rf"that|to\s+say|telling|asking)\b.*)$", re.I | re.S)


def group_addressee(text: str, contacts: list[str], groups: list[str] | None = None) -> Question | None:
    """'email the team that the build is green' with no contact or group of that name: who is on it? (the 7B made
    up team@startup.io)."""
    m = _TO_GROUP.match((text or "").strip())
    if not m:
        return None
    g = m.group("g")
    word = g.lower().split()[-1]
    if any(word in c.lower().split() for c in list(contacts or []) + list(groups or [])):
        return None

    def resume(answer: str) -> str | None:
        who = re.sub(r"^(?:to\s+)?(?:it'?s\s+|they'?re\s+|send\s+it\s+to\s+)?", "", _clean(answer), flags=re.I).strip()
        if not who or looks_like_request(who):
            return None
        return f"email {who} {m.group('rest')}"
    said = re.sub(r"^(?:my|our)\b", "your", g, flags=re.I)
    return Question(f"Who should I email? I don't have a contact or group for {said}.", resume,
                    f"Okay, I didn't email {said}, since I don't know who that is.",
                    why="a group no contact stands for")



# ------------------------------------------------------------------------------- the one thing a request still needs
_RENAME_BARE = re.compile(rf"^{_LEAD}rename\s+(?:it|that|this|the\s+file|that\s+file|this\s+file){_POLITE_END}$", re.I)


def rename_bare(text: str, ctx) -> Question | None:
    """'rename it' after a file was made or opened, with no new name said: what should it be called?"""
    if not _RENAME_BARE.match((text or "").strip()):
        return None
    files = [e for e in getattr(ctx, "entities", []) or [] if e.kind == "file"]
    if not files:
        return None

    def to(answer: str) -> str | None:
        a = re.sub(r"^(?:call\s+it|name\s+it|rename\s+it\s+to|to)\s+", "", _clean(answer), flags=re.I).strip(" \"'")
        return f"rename it to {a}" if a and len(a.split()) <= 4 else None
    return Question("What should I call it?", to, "Okay, I left the name as it is.", why="no new name said")


_WHO_OR = re.compile(rf"^{_LEAD}(?P<v>text|message|email|e-mail|tell|send\s+a\s+(?:text|message|email)\s+to)\s+"
                     r"(?P<a>[a-z][\w'-]*(?:\s+(?!or\b)[a-z][\w'-]*)?)\s+or\s+(?P<b>[a-z][\w'-]*(?:\s+(?!(?:that|saying|about|"
                     r"to|the|i|i'm|we|it's|my|a|an)\b)[a-z][\w'-]*)?)\s+"
                     rf"(?P<rest>(?:that|saying|about|to|the|i|i'm|we|it's|my|a|an)\b.+?){_POLITE_END}$", re.I)


def recipient_or(text: str, contacts: list[str]) -> Question | None:
    """'text mom or dad that I landed': two people with "or" between them, both contacts: which one?"""
    m = _WHO_OR.match((text or "").strip())
    if not m:
        return None
    def known(name: str) -> str | None:
        n = name.strip().lower()
        hits = [c for c in contacts if c.lower() == n or c.lower().split()[0] == n]
        # two contacts with that first name: the name as said (sending to it asks which of them)
        return hits[0] if len(hits) == 1 else (name.strip().title() if hits else None)
    a, b = known(m.group("a")), known(m.group("b"))
    if not a or not b or a == b:
        return None
    verb = re.sub(r"^send\s+a\s+(\w+)\s+to$", r"\1", m.group("v").lower())
    verb = "email" if verb in ("e-mail",) else verb
    rest = m.group("rest").strip()

    def pick(answer: str) -> str | None:
        ans = _clean(answer).lower()
        said = [x for x in (a, b) if re.search(r"\b" + re.escape(x.lower().split()[0]) + r"\b", ans)]
        if re.search(r"\bboth\b", ans):
            return None                  # "both": not what was asked; nothing is sent
        return f"{verb} {said[0]} {rest}" if len(said) == 1 else None
    return Question(f"Who should I {verb}: {a} or {b}?", pick, "Okay, I didn't send anything.",
                    why="two people said with 'or'")


_CLOSE_IT = re.compile(rf"^{_LEAD}(?P<v>close|quit|exit|shut)\s+(?:it|that|that\s+app|the\s+app)(?:\s+down)?{_POLITE_END}$",
                       re.I)


def which_just_opened(text: str, opened: list[str]) -> Question | None:
    """'close it' right after a request that opened two or more apps: which one?"""
    if not _CLOSE_IT.match((text or "").strip()) or len(opened) < 2:
        return None
    names = list(dict.fromkeys(opened))
    if len(names) < 2:
        return None

    def pick(answer: str) -> str | None:
        ans = _clean(answer).lower()
        said = [x for x in names if x.lower() in ans or x.lower().split()[0] in ans.split()]
        if re.search(r"\b(?:both|all(?:\s+of\s+them)?)\b", ans):
            return "quit " + " and ".join(names)
        return f"quit {said[0]}" if len(said) == 1 else None
    listed = ", ".join(names[:-1]) + " or " + names[-1]
    return Question(f"Which one: {listed}?", pick, "Okay, I left them open.", why="it could be either app just opened")
