"""Spoken self-corrections ("X, no, Y", "I mean ...", "actually ...", "skip the Z"): the request as finally meant.
Pure text in, text out."""

from __future__ import annotations

import re
from voxos.agent.turn.common import _DICTATED, _EMAIL_WORD, _THINGS, _is_app, is_cancel_phrase
from voxos.nlu.normalize import looks_like_request


_CORRECTION = re.compile(r"(?:^|[\s,.;]+)(?:never ?mind|no wait|wait no|no,\s+wait(?=[\s,]+\w)|wait,\s+no(?=[\s,]+\w)|i mean|scratch that|or rather|actually no|"
                         r"no actually|actually wait|wait actually|"
                         # "..., actually make that ramen recipes", "... thirty no make it fifty": the words that
                         # say what replaces what follow
                         r"(?:actually|no|nah|sorry)(?=[\s,]+(?:make|change)\s+(?:it|that)\b))(?:[\s,.;]+|$)|"
                         # "make it louder, no, quieter", "turn off wifi, no, bluetooth": a bare no between commas
                         r"\s*,\s*(?:no|nah|sorry|actually)(?:\s*,?\s*(?:sorry|no|wait|my\s+bad))?\s*,\s*|"
                         # "text diego hold on not diego, text liam ...": the name taken back, then the request
                         r"(?:^|[\s,.;]+)(?:hold\s+on|hang\s+on|wait|oops|sorry)[\s,]+not\s+[\w']+(?:\s+[\w']+)?\s*[,.;]\s*|"
                         # "open calendar, wait, open notes instead": a wait between commas fixes what came before
                         # ("..., wait, then type hi" is a pause between steps, not a fix)
                         r"\s*,\s*wait\s*,(?!\s*(?:(?:and\s+)?then\b|and\b|\d|a\s+(?:sec|second|moment|minute)\b))\s*", re.I)


# "... actually no make it terminal": the words that only say what replaces what
_FIX_LEAD = re.compile(r"^(?:(?:make|change|switch)\s+(?:it|that)(?:\s+to)?|(?:let'?s\s+)?(?:do|use|go\s+with)|rather|"
                       r"i\s+meant?)\s+(?P<x>\S.*?)(?:\s+instead)?$", re.I)


_VERB_APP = re.compile(r"^(?P<v>(?:open|launch|start|quit|close|switch\s+to|go\s+to|bring\s+up|pull\s+up|focus)\s+)"
                       r"(?:the\s+)?(?P<obj>.+?)(?:\s+app)?$", re.I)


# "leggimi l'email di lucia... i mean read me lucia's email": a pause, "I mean", and the whole request said over
_SAID_AGAIN = re.compile(r"^(?P<a>\S.*?)(?:\s*(?:\.{2,}|\u2026)\s*|\s*[,;-]\s*)(?:(?:no|sorry|oops|um+|uh+)[\s,]+)*"
                         r"(?:i\s+mean|i\s+meant|or\s+rather)[\s,]+(?P<b>(?:read|open|show|play|tell|find|search|check|"
                         r"what|close|quit|go\s+to|turn|set)\b.+)$", re.I)


_WHO_FIX = re.compile(r"^[\s,]*(?:i\s+mean|i\s+meant|no\s+wait|wait\s+no|no|sorry|actually|or\s+rather)[\s,]+"
                      r"(?:(?:to|text|tell)\s+)?(?P<rest>\S.*)$", re.I)


_NO_FIX = re.compile(r"^(?:no|nope|sorry|actually|oops)\b[\s,.!]+(?:(?:i\s+meant?|i\s+said|make\s+(?:it|that)|change\s+(?:it|that)\s+to|rather)\b[\s,]*)?"
                     r"(?P<fix>\S.*)$|"
                     # "make that rome instead", "change it to 8 instead" said on its own, after the request it fixes
                     r"^(?:(?:ok(?:ay)?|hmm|um|uh)[\s,]+)?(?:make|change)\s+(?:it|that)(?:\s+to)?\s+(?P<fix2>\S.*?)\s+instead$",
                     re.I)


_SAME_BUT = re.compile(r"^(?:(?:and|now|ok(?:ay)?|so)[\s,]+)*(?:(?:do\s+|try\s+)?(?:the\s+)?same\s+(?:thing\s+|search\s+|again\s+)?"
                       r"(?:but\s+)?(?:for|with)|(?:now\s+)?(?:do|try)\s+(?:it|that|one)\s+for|(?:and\s+)?what\s+about)\s+"
                       r"(?P<x>[\w' .-]{1,40}?)(?:\s+(?:instead|now|too))?[?.!]*$", re.I)


_AND_FOR = re.compile(r"^(?:(?:and|also|oh|now)[\s,]+)+(?:(?:only|just)\s+)?(?P<p>for|in|near|under|from|with|without|"
                      r"around|on)\s+(?P<x>[\w$' .-]{1,40}?)(?:\s+(?:too|as\s+well|instead))?[?.!]*$", re.I)


_HEADS = (r"videos?|recipes?|pictures?|photos?|images?|news|songs?|music|tutorials?|reviews?|deals?|jobs?|hotels?|"
          r"flights?|restaurants?|movies?|shows?|ideas?|memes?|tickets?|trains?|buses|car\s+rentals?|apartments?|"
          r"things\s+to\s+do|weather|events?|bars?|cafes?|coffee\s+shops?|museums?|maps?|directions")


_HEAD_WORD = re.compile(rf"\b(?P<h>{_HEADS})\b", re.I)


_TRAVEL = re.compile(r"^(?:flights?|tickets?|trains?|buses|directions)$", re.I)


def _head_swapped(last: str, x: str) -> str | None:
    """'search for flights to paris' / 'what about hotels': the new thing is a kind of thing searched for (a head
    noun) and the last search had another one: swap the head, keep the rest ('hotels in paris'). A travel head
    ('flights to') becomes 'in' for a place-bound head (hotels, restaurants ...), and back."""
    x = x.strip()
    if not re.fullmatch(rf"(?:{_HEADS})", x, re.I):
        return None
    m = _HEAD_WORD.search(last)
    if not m or m.group("h").lower() == x.lower():
        return None
    rest = last[m.end():]
    if _TRAVEL.match(m.group("h")) and not _TRAVEL.match(x):
        rest = re.sub(r"^\s+(?:to|for)\b", " in", rest, flags=re.I)
    elif not _TRAVEL.match(m.group("h")) and _TRAVEL.match(x):
        rest = re.sub(r"^\s+(?:in|at|near)\b", " to", rest, flags=re.I)
    return f"{last[:m.start()]}{x}{rest}"


def _place_swapped(last: str, x: str) -> str | None:
    """'google the weather in boston' / 'same for new york': the last search was a kind of thing (a head noun) in a
    place, and the new words aren't another kind: they are the other place ('the weather in new york'). Said with
    its own word ('in new york', 'near denver') that word replaces the old one."""
    x = x.strip()
    if not x or len(x.split()) > 4 or re.fullmatch(rf"(?:{_HEADS})", x, re.I) or re.search(r"\b(?:and|then)\b", x, re.I):
        return None
    m = re.search(rf"\b(?:{_HEADS})\b(?:.*?)\s(?P<p>in|near|at|around|to|from)\s+(?P<tail>[\w' .-]{{1,40}})$", last, re.I)
    if not m or re.search(rf"\b(?:{_HEADS})\b", m.group("tail"), re.I):
        return None
    own = re.match(r"(?:in|near|at|around|to|from)\s+\S", x, re.I)
    return f"{last[:m.start('p')]}{x}" if own else f"{last[:m.start('tail')]}{x}"


_NOT_FIX_TALK = re.compile(r"^(?:thanks?|thank you|ty|problem|worries|way|nothing|not now|not yet|no+|nope|ok(?:ay)?|"
                           r"good|fine|great|cool|all good|i'?m (?:good|fine|ok(?:ay)?)|that'?s (?:fine|ok(?:ay)?|all|it|"
                           r"good|right|wrong)|it'?s (?:fine|ok(?:ay)?|good|wrong)|you'?re (?:wrong|right)|wrong|"
                           r"i (?:don'?t|didn'?t|do|did)\b.*|that'?s not\b.*|not that\b.*|that'?s not what i\b.*)"
                           r"[\s,.!]*(?:thanks?|thank you|please)?[.!]*$", re.I)


_FIX_THEN = re.compile(r"^(?P<fix>.+?)(?:\s*,\s*(?:and then|and|then)?|\s+(?:and then|then|and))\s+(?P<rest>\S.*)$", re.I)


# what follows a correction word and only takes the request back: "no, don't", "sorry, wait", "no, not that"
_TAKE_BACK = re.compile(r"^(?:(?:no|nah|nope|wait|oh|um|uh|sorry)[\s,]+)*(?:don'?t|do\s+not|wait|hold\s+on|"
                        r"not\s+(?:that|it|this|now|yet)|leave\s+it|let'?s\s+not|skip\s+it|no+|nope|nah|"
                        r"don'?t\s+(?:do|bother|worry)(?:\s+(?:it|that|about\s+it))?)(?:[\s,]+(?:please|then|now|"
                        r"thanks|thank\s+you))*[.!]*$", re.I)


_NOT_THIS = re.compile(r"^(?:not|don'?t|do\s+not|never)\s+(?P<x>\S.*)$", re.I)


_ALL_OF = re.compile(r"\b(?:all|every|everything|each)\b", re.I)


_NOT_A_FIX = {"is", "was", "it", "that", "this", "to", "by", "and", "but", "so", "i", "you", "we", "they", "he", "she",
              "like", "well"}


# "set volume to 33 and brightness... skip the brightness, just play the next track": a part said earlier is taken
# out ("skip / forget / drop / leave out the X", "not the X") and what follows is said instead
_DROP_PART = re.compile(r"(?:\s*\.{2,}\s*|\s*[,;.]\s*|\s+)(?:(?:no|nah|wait|actually|oh)[\s,]+)*(?:skip|forget(?:\s+about)?|drop|"
                        r"leave\s+out|scratch|never\s*mind|not)\s+(?:the|that)\s+(?P<x>[\w-]+(?:\s+[\w-]+)?)"
                        r"(?:\s+(?:part|bit|one))?\s*(?:,|\.{2,}|;)?\s*(?:(?:just|only|and|but|instead)\s+)*(?P<rest>.*)$", re.I)


# "... open keynote... actually just open the slides folder": "just" says this replaces the whole request
_JUST_THIS = re.compile(r"(?:\s*\.{2,}\s*|\s*[,;.]\s*|\s+)actually[\s,]+just\s+(?P<rest>\S.*)$", re.I)


def drop_part(text: str) -> str:
    """The request with a part taken back mid-sentence: 'set the volume to 33 and the brightness... skip the
    brightness, just play the next track' -> 'set the volume to 33 and play the next track'; '..., actually just open
    the slides folder' -> 'open the slides folder'. Unchanged when the words taken back weren't said before."""
    t = text or ""
    j = _JUST_THIS.search(t)
    if j and t[:j.start()].strip() and looks_like_request(j.group("rest")):
        return j.group("rest").strip()
    m = _DROP_PART.search(t)
    if not m or not t[:m.start()].strip():
        return text
    before, x, rest = t[:m.start()].strip(" ,.;"), m.group("x").lower(), m.group("rest").strip(" ,.;")
    parts = re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+(?:then\s+)?|\s+then\s+", before)
    keep = [p for p in parts if not re.search(rf"\b{re.escape(x)}\b", p, re.I)]
    if len(keep) == len(parts) or not keep or (rest and not looks_like_request(rest)):
        return text
    return " and ".join(keep + ([rest] if rest else []))


_NUM_SAID = (r"(?:\d+(?:\.\d+)?(?:\s*%|\s+percent)?|(?:(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)"
             r"(?:[\s-](?:one|two|three|four|five|six|seven|eight|nine))?|one|two|three|four|five|six|seven|eight|nine|"
             r"ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|a\s+hundred|hundred)"
             r"(?:\s+percent)?)")


# "brightness to fifty no eighty", "volume to ten, actually, thirty": a number fixed by a number right after it, with
# or without commas, is the same correction as "fifty, no, eighty" (the new number replaces the old one in place)
_NUM_FIX = re.compile(rf"\b(?P<a>{_NUM_SAID})(?:[\s,]+|\.\s+)(?:(?:oh|wait|um|uh)[\s,.]+)*"
                      r"(?:no|nah|nope|sorry|actually|oops|wait|i\s+mean|i\s+meant)"
                      r"(?:[\s,]+(?:no|wait|actually|sorry|sorry|make\s+(?:it|that)|i\s+mean))*[\s,]+"
                      rf"(?P<b>{_NUM_SAID})(?:[\s,]+(?:actually|instead))?(?=[\s,.!?]|$)", re.I)


# "turn wifi off, actually on", "dark mode on, no, off": the switch's way said again after a correction word
_PARTICLE_FIX = re.compile(r"^(?P<head>.*?\b)(?P<a>on|off)(?:\s*(?:,|\.\.\.|\u2026)\s*|\s+)(?:(?:um+|uh+|oh)[\s,]+)*"
                           r"(?:no|nah|actually|sorry|wait|i\s+mean|i\s+meant|or\s+rather)(?:\s*,?\s*(?:no|wait|actually|"
                           r"sorry|i\s+mean))*\s*,?\s*(?:turn\s+it\s+|switch\s+it\s+|make\s+(?:it|that)\s+)?(?P<b>on|off)"
                           r"\s*[.!]*$", re.I)


def particle_fixed(text: str) -> str:
    """'turn the wifi off, actually on' -> 'turn the wifi on': on / off fixed by the other one said right after a
    correction word (it was turned off, or nothing was done). Only at the end, and only on for off or off for on."""
    m = _PARTICLE_FIX.match((text or "").strip())
    if not m or m.group("a").lower() == m.group("b").lower() or not m.group("head").strip():
        return text
    return f"{m.group('head')}{m.group('b')}"


_ACTUALLY_AGAIN = re.compile(r"^(?P<a>.+?)\s*,\s*(?:(?:no|oh|um+|uh+)[\s,]+)?actually\s*,?\s+(?P<w>[a-z][a-z']{2,})\b(?P<rest>[^,]*)$",
                             re.I)


_NOT_ANCHOR = {"the", "and", "you", "for", "but", "not", "can", "will", "that", "this", "its", "it's", "i'm", "was", "are"}


def actually_again(text: str) -> str:
    """'text leo bring chips, actually bring salsa' -> 'text leo bring salsa': after "actually", words that start
    with a word said before replace what was said from there (Leo got "actually bring salsa" or it failed). Only
    when that word was said earlier; anything else stays as said."""
    m = _ACTUALLY_AGAIN.match((text or "").strip())
    if not m or m.group("w").lower() in _NOT_ANCHOR:
        return text
    head = m.group("a")
    at = [x for x in re.finditer(rf"\b{re.escape(m.group('w'))}\b", head, re.I)]
    if not at or at[-1].start() == 0 and len(head.split()) < 2:
        return text
    return head[:at[-1].start()] + m.group("w") + m.group("rest")


def number_fixed(text: str) -> str:
    """'brightness to thirty, um, no, seventy' -> 'brightness to seventy': a number fixed by the number said right
    after it ("no" / "sorry" / "actually" / "I mean" between them). "two no one ..." stays ("no one" is words)."""
    def fix(m: re.Match) -> str:
        if m.group("b").lower() == "one" and re.search(r"\bno[\s,]+$", m.string[:m.start("b")], re.I):
            return m.group(0)
        return m.group("b")
    return _NUM_FIX.sub(fix, text or "")


# "email jonas, no, nadia, that the report is done", "text kai i mean leo saying hi": the person said again after a
# correction word, before the message
_WHO_AGAIN = re.compile(
    r"^(?P<lead>(?:(?:please|can\s+you|could\s+you)\s+)?(?P<v>text|txt|tell|message|e-?mail|mail|ask|write\s+to|"
    r"send\s+(?:a\s+)?(?:text|message|e-?mail)\s+to)\s+)(?P<a>[a-z][\w'-]*(?:\s+[a-z][\w'-]*)?)"
    r"(?P<fix>\s*,\s*(?:no|nah|sorry|actually|oops|wait)(?:\s*,?\s*(?:no|wait|sorry|actually|i\s+mean))*\s*,\s*|"
    r"\s*,?\s+(?:i\s+mean|i\s+meant|or\s+rather|no\s+wait|wait\s+no|actually\s+no|no\s+actually|no\s+sorry|sorry\s+no)"
    r"\s*,?\s+)(?P<again>(?P=v)\s+|to\s+)?(?P<b>[a-z][\w'-]*(?:\s+[a-z][\w'-]*)?)(?P<rest>(?:\s*[,:]\s*|\s+)\S.*)$", re.I)


_STRONG_FIX = re.compile(r"(?:i\s+mean|i\s+meant|or\s+rather|wait|actually\s+no|no\s+actually)", re.I)


_MSG_START = re.compile(r"^\s*(?:[,:]|(?:that|saying|to\s+say|asking|about|telling)\b)", re.I)


def who_said_again(text: str, contacts: list[str]) -> str:
    """'email jonas, no, nadia, that the report is done' -> 'email nadia, that the report is done': a person fixed by
    the person said right after the correction word. Only when both are contacts (one each) and the fix can't be the
    message's own words: a strong word ("I mean", "wait"), the verb said again, or the message starting after it
    ("that", "saying", a comma). "tell leo no sofia can't come" stays (that may be the message)."""
    m = _WHO_AGAIN.match((text or "").strip())
    if not m or not contacts:
        return text
    from voxos.executors.mac import closest_names

    def one(name: str) -> bool:
        return len(name) >= 2 and len(closest_names(name, contacts)) == 1
    a = m.group("a")
    if not one(a):
        a = a.split()[0]
        if not one(a) or len(m.group("a").split()) > 1:
            return text         # "tell leo grant, no ...": the whole name before the fix
    words = (m.group("b") + m.group("rest")).split()
    for n in (2, 1):
        b = " ".join(words[:n]).strip(",:")
        if n > len(words) - 1 or any(w[-1] in ",:" for w in words[:n - 1]) or not one(b) or closest_names(b, contacts) == closest_names(a, contacts):
            continue
        rest = (m.group("b") + m.group("rest"))
        rest = rest[rest.lower().find(b.lower()) + len(b):]
        if not (_STRONG_FIX.search(m.group("fix")) or m.group("again") or _MSG_START.match(rest)):
            return text
        rest = re.sub(r"^\s*,\s*", " ", rest)
        return f"{m.group('lead')}{b}{rest}" if rest.strip() else text
    return text


_APP_NO_APP = re.compile(r"^(?P<v>(?:open|launch|start|quit|close|switch\s+to|go\s+to|bring\s+up|pull\s+up)\s+)"
                         r"(?P<apps>[\w .]+?(?:\s*,?\s+no(?:\s*,?\s*wait)?\s*,?\s+[\w .]+?)+)\s*[.!]*$", re.I)


_OR_ACTUALLY = re.compile(r"\s*,?\s+or\s*,?\s*(?:(?:hmm+|um+|uh+|er+m?|well)\s*,?\s*)*(?:actually|no(?:\s+wait)?|wait|"
                          r"better(?:\s+yet)?|rather|make\s+(?:it|that))\b\s*,?\s*", re.I)


_TLDS = {"com", "org", "net", "io", "ai", "dev", "app", "co", "edu", "gov", "tv", "me", "uk", "us", "ca", "de", "fr",
         "info", "news", "es", "it", "nl", "au", "in", "jp"}


_SAID_ADDRESS = re.compile(r"\b[a-z0-9-]+(?:\s+dot\s+[a-z0-9-]+)*\s+dot\s+(?P<tld>[a-z]{2,4})\b", re.I)


def apply_correction(text: str) -> str:
    """What was meant after a spoken correction, said literally: "quit slack I mean spotify" -> "quit spotify" (the
    correction replaces as many words at the end as it has), "open safari, never mind, open notes" -> "open notes"
    (a new request replaces the old one), "never mind, close it" -> "close it". Unchanged without a correction, or
    when nothing follows it (that's a cancel)."""
    fixed = number_fixed(text or "")
    if fixed != text:
        return apply_correction(fixed)      # the new number in place of the old; anything else said stays
    chain = _APP_NO_APP.match(text or "")
    if chain:
        names = re.split(r"\s*,?\s+no(?:\s*,?\s*wait)?\s*,?\s+", chain.group("apps"))
        if len(names) > 1 and all(_is_app(n) for n in names):
            return chain.group("v") + names[-1]     # "open chrome no firefox no safari": the last one said
    fixed = _OR_ACTUALLY.sub(" I mean ", text or "")
    if fixed != text and _CORRECTION.search(fixed):
        return apply_correction(fixed)      # "open terminal or, hmm, actually vs code": the second one, not both
    dropped = drop_part(text)
    if dropped != text:
        return dropped
    ms = list(_CORRECTION.finditer(text or ""))
    if not ms:
        return text
    if re.search(r"\bdot\s+\w", text[ms[-1].end():], re.I):
        # "go to espn dot com, i mean bbc dot co dot uk": an address said with "dot" is one word here (five words
        # were read as talk, not a fix, and both sites were opened)
        joined = _SAID_ADDRESS.sub(lambda a: a.group(0) if a.group("tld").lower() not in _TLDS else
                                   re.sub(r"\s+dot\s+", ".", a.group(0), flags=re.I).lower(), text)
        if joined != text and _CORRECTION.search(joined):
            return apply_correction(joined)
    m = ms[-1]
    before, after = text[:m.start()].strip(" ,.;"), text[m.end():].strip(" ,.;")
    if not after:
        if before and re.search(r"(?:never ?mind|scratch\s+that)[\s,.;]*$", m.group(0), re.I) and \
                not _DICTATED.search(before):
            return "never mind"     # "open notes, actually never mind": taken back, nothing done
        return text
    if len(ms) > 1 and before and not (is_cancel_phrase(after) or _TAKE_BACK.match(after)):
        # "open safari, I mean, chrome, I mean, firefox": the fixes in order, so the last one counts (Safari was
        # opened as well)
        inner = apply_correction(before)
        if inner != before and inner and inner != "never mind":
            before = inner.strip(" ,.;")
    if before:
        # "..., wait, open notes instead": "instead" only says it replaces what came before
        after = re.sub(r"[\s,]+instead$", "", after, flags=re.I) or after
    if before and (is_cancel_phrase(after) or _TAKE_BACK.match(after)):
        # "delete the logs folder, no, don't", "empty the trash, no, never mind", "..., sorry, wait": the request is
        # taken back, not fixed (it was "delete the logs don't", "empty never mind")
        return "never mind"
    neg = _NOT_THIS.match(after)
    if before and neg:
        # "quit all my apps, no, not chrome": everything but that; any other "no, not X" takes the request back
        # (it quit Chrome: the one thing said not to)
        x = neg.group("x")
        if _ALL_OF.search(before) and len(x.split()) <= 4 and "," not in x and not _NOT_THIS.match(x):
            return f"{before} except {x}"
        then = re.match(r"^[^,.;]+?\s*[,.;]\s*(?:but\s+|rather\s+|instead\s+)?(?P<y>\w.*)$", x)
        if then and not _NOT_THIS.match(then.group("y")) and not _TAKE_BACK.match(then.group("y")):
            # "quit slack, no, not slack, spotify": the fix is what follows
            return apply_correction(f"{before} I mean {then.group('y')}")
        return "never mind"
    first = after.split()[0].strip(",.;") if after.split() else ""
    olds = _EMAIL_WORD.findall(before)
    if _EMAIL_WORD.fullmatch(first) and olds:
        # "as rae kim, rae@kim.io, no wait rae@kim.org, saying thanks": the address replaces the address
        at = before.rfind(olds[-1])
        rest = after[after.find(first) + len(first):]
        return (before[:at] + first + before[at + len(olds[-1]):] + rest).strip()
    named = re.match(r"^(?:no[\s,]+)?(?:call|name|title)\s+it\s+(?P<y>\S.*?)(?:\s+instead)?$", after, re.I)
    called = re.search(r"\b(?:called|named|titled)\s+(?P<x>[^,]+?)(?P<rest>\s+(?:that\s+says|saying|with)\b.*)?$", before,
                       re.I) if named else None
    if named and called:
        # "make a note called recipes, wait no, call it dinners": the new name in place of the old one
        return before[:called.start("x")] + named.group("y") + (called.group("rest") or "")
    lead = _FIX_LEAD.match(after)
    if lead and before:
        after = lead.group("x").strip(" ,.;")
        va = _VERB_APP.match(before)
        if va and _is_app(va.group("obj")) and _is_app(after):
            return va.group("v") + after        # "launch vs code actually no make it terminal" -> "launch terminal"
    if not before or looks_like_request(after):
        return after
    tail = ""
    cut = _FIX_THEN.match(after)
    if cut and looks_like_request(cut.group("rest")):
        # "set the volume to 70, no wait, 30, and open notes": the fix is "30"; the rest is the next request
        after, tail = cut.group("fix"), after[cut.end("fix"):]
    bw, aw = before.split(), after.split()
    low = [w.lower().strip(",.") for w in bw]
    anchor = aw[0].lower()
    if len(aw) <= 4 and anchor in low[1:] and anchor not in ("i", "it", "is", "was"):
        # "search for flights to paris" / "no, to rome": the fix starts with a word it replaces from
        at = len(low) - 1 - low[::-1].index(anchor)
        return " ".join(bw[:at] + aw) + tail
    if aw[0].lower() in _NOT_A_FIX or len(aw) > 3:    # "what I mean is ...": talk, not a correction
        return text
    k = 0
    while k < min(len(aw), len(bw)) and aw[-1 - k].lower().strip(",.!?") == bw[-1 - k].lower().strip(",.!?"):
        k += 1
    if 0 < k < len(aw) and k < len(bw) - 1 and re.match(r"(?:\d|(?:a|an|one|two|three|four|five|ten|fifteen|twenty|"
                                                          r"thirty|forty|fifty|sixty|a\s+few|a\s+couple)\b)",
                                                          " ".join(aw[:len(aw) - k]), re.I):
        # "text sam I'm running late, sorry, 10 minutes late": the fix ends where the request ends and only adds an
        # amount before it, so it goes in before that end ("I'm running 10 minutes late")
        return " ".join(bw[:len(bw) - k] + aw) + tail
    if len(aw) >= len(bw):
        va = _VERB_APP.match(before)
        if va and not looks_like_request(after):
            return va.group("v") + after + tail     # "open spotify no wait apple music" -> "open apple music"
        return after + tail
    whole = _thing_at_end(before)
    if whole and (_thing_at_end(after) == after.lower().strip(" .!") or _is_app(after)):
        # "turn on do not disturb, I mean dark mode": the whole name is replaced, not as many words as the fix has
        # (it was "turn on do dark mode")
        return before[:len(before) - len(whole)].rstrip() + " " + after + tail
    return " ".join(bw[: len(bw) - len(aw)] + aw) + tail


def _thing_at_end(text: str) -> str | None:
    """The longest known multi-word thing (a setting, an app's name) that the text ends with, as said."""
    low = (text or "").lower().strip(" .!,")
    from voxos.agent.rules import APP_ALIASES
    best = None
    for p in (*_THINGS, *APP_ALIASES):
        if (low == p or low.endswith(" " + p)) and (best is None or len(p) > len(best)):
            best = p
    return best


# "text ines, no wait, text kofi ...": a message request said again after a correction
_MESSAGE_AGAIN = re.compile(r"^(?:text|txt|message|tell|ask|e-?mail|send\s+(?:a\s+)?(?:text|message))\s+\w", re.I)


_NAME_BACK = re.compile(r"[\s,]+(?:hold\s+on|hang\s+on|wait|oops|sorry|no)[\s,]+not\s+(?:to\s+)?[\w']+(?:\s+[\w']+)?\s*[,.;]\s*", re.I)
