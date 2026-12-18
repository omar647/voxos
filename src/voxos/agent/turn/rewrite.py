"""Rewrites of what was said before it is planned: the request in the words the planners read
("open safari er chrome" -> Chrome, "close safari close slack" -> both, "open slack but first mute" -> mute first ...).
Pure text in, text out; the agent runs them in order at the start of a turn."""

from __future__ import annotations

import re
from voxos.agent.turn.common import _THINGS, _is_app
from voxos.nlu.normalize import looks_like_request


_NO_LEVEL = re.compile(r"^(?:(?:please|can you|could you|hey|ok(?:ay)?|um+|uh+)[\s,]+)*(?:set|change|adjust|put|tweak|modify)\s+"
                       r"(?:the\s+|my\s+)?(?:screen\s+|display\s+|mac'?s\s+)?(?P<what>volume|sound|brightness)(?:\s+level)?"
                       r"(?:\s+(?:to|at))?(?:[\s,.]+(?:u+h+|u+m+|e+r+m*|hmm+|like))*(?:\s+(?:for\s+me|please))?[\s,.!?]*$", re.I)


# "open terminal, cd into dotfiles, and run git log": a terminal in that folder, then the rest in it (the router
# heard "cd into dotfiles" as a part of its own, and the 7B only opened Terminal)
_TERMINAL_CD = re.compile(
    r"^(?P<lead>(?:(?:please|can\s+you|could\s+you|now|ok(?:ay)?)[\s,]+)*)(?:open|launch|start|bring\s+up|pull\s+up)\s+"
    r"(?:a\s+|the\s+|my\s+)?(?:new\s+)?terminal(?:\s+window)?(?:\s*,\s*|\s+)(?:and\s+)?(?:then\s+)?cd\s+"
    r"(?:in(?:to)?\s+|to\s+)?(?:the\s+|my\s+)?(?P<f>[\w.~/-]+?)(?:\s+(?:folder|directory|dir|repo|project))?"
    r"(?:(?:\s*,\s*|\s+)(?:and\s+)?(?:then\s+)?(?P<rest>\S.*?))?[\s.!]*$", re.I)


# "go into the voxos folder in the terminal and run git status": the same, said the other way round
_INTO_IN_TERMINAL = re.compile(
    r"^(?P<lead>(?:(?:please|can\s+you|could\s+you|now|ok(?:ay)?)[\s,]+)*)(?:go|cd|get|hop|jump)\s+(?:in(?:to)?|to)\s+"
    r"(?:the\s+|my\s+)?(?P<f>[\w.~/-]+?)(?:\s+(?:folder|directory|dir|repo|project))?\s+in\s+(?:a\s+|the\s+|my\s+)?"
    r"(?:new\s+)?terminal(?:\s+window)?(?:(?:\s*,\s*|\s+)(?:and\s+)?(?:then\s+)?(?P<rest>\S.*?))?[\s.!]*$", re.I)


def terminal_cd(text: str, known=None) -> str | None:
    """'open terminal, cd into dotfiles, and run git log' / 'go into the dotfiles folder in the terminal and run git
    log' -> 'open a terminal in dotfiles and run git log'. known(name): the folder those words name, or None; a
    folder that isn't one is left as said (D73 says it can't be found, instead of a terminal in the home folder)."""
    m = _TERMINAL_CD.match((text or "").strip()) or _INTO_IN_TERMINAL.match((text or "").strip())
    if not m or (known is not None and not known(m.group("f"))):
        return None
    out = f"{m.group('lead')}open a terminal in {m.group('f')}"
    return out + (f" and {m.group('rest')}" if m.group("rest") else "")


# "now ...", "and then ...", "alright so ...": talk before a request (agent/followup.py strip_lead takes it off)
_TALK_LEAD = re.compile(r"^(?:now|and|then|also|next|alright|all\s+right|so|plus)\b", re.I)


# "go back", "go back a page", "go back to the last page", "go forward": the way back, with nothing else named
_BARE_BACK = re.compile(r"^(?:(?:ok(?:ay)?|now|and|um+|uh+|please|can\s+you|could\s+you)[\s,]+)*go\s+(?:back|forward)"
                        r"(?:\s+(?:a|one)\s+page|\s+to\s+the\s+(?:last|previous|other)\s+page|\s+a\s+step)?"
                        r"(?:\s+please)?[\s.!]*$", re.I)


# words after "text" that start what's sent, not who it goes to
_GO_ON = re.compile(r"^go\s+on(?:to)?\s+(?:the\s+)?(?P<x>[\w.\-/ ]+?)(?:\s+(?:website|site))?[.!]*$", re.I)


_DIGIT_WORDS = {"zero": "0", "oh": "0", "o": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
                "six": "6", "seven": "7", "eight": "8", "nine": "9"}


def _number_said(answer: str) -> str | None:
    """A phone number from a spoken answer ('4 1 5 5 5 5 0 1 9 9', 'four one five ...', '+1 (415) 555-0199')."""
    words = re.findall(r"\+|\d|[a-z]+", answer.lower())
    digits = "".join(w if w.isdigit() or w == "+" else _DIGIT_WORDS.get(w, "") for w in words)
    return digits if 7 <= len(digits.lstrip("+")) <= 15 else None


# "don't delete the groceries note", "please never empty the trash": a request said not to be done
_DONT_DO = re.compile(r"^(?:(?:please|ok(?:ay)?|and|but|so)[\s,]+)*(?:don'?t|dont|do\s+not|never)\s+"
                      r"(?!forget\b|let\s+me\s+forget\b|mind\b|disturb\b)(?P<rest>\S.*)$", re.I)


# "don't leave bluetooth on", "do not keep spotify running": what is wanted is the opposite state, now
_DONT_LEAVE = re.compile(r"^(?:(?:please|ok(?:ay)?|and|but|so)[\s,]+)*(?:don'?t|dont|do\s+not|never)\s+(?:leave|keep)\s+"
                         r"(?:the\s+|my\s+)?(?P<x>[\w' -]{2,30}?)\s+(?P<s>on|off|running|open|going)"
                         r"(?:\s+(?:anymore|any\s+more|please|tonight|all\s+night))?[\s.!]*$", re.I)


def dont_leave(text: str) -> str:
    m = _DONT_LEAVE.match((text or "").strip())
    if not m:
        return text
    x, st = m.group("x").strip(), m.group("s").lower()
    if st == "off":
        return f"turn {x} on"
    if st == "on" and (x.lower() in _THINGS or x.lower() in ("the light", "night light", "caps lock")):
        return f"turn {x} off"
    return f"quit {x}" if _is_app(x) else text


# "i don't need bluetooth anymore, flip it off", "wifi is useless here so turn it off": "it" is the setting named
_THING_IT = re.compile(r"^(?P<pre>[^,;.]*?\b(?P<x>THINGS)\b[^,;.]*?)[,;.]?\s+(?:so\s+|just\s+|please\s+|and\s+)*"
                       r"(?P<v>flip|turn|switch|shut|kill|put|toggle)\s+(?:it|that)\s+(?P<s>off|on|back\s+on)"
                       r"(?:\s+(?:please|now|for\s+me))?[\s.!]*$", re.I)


def thing_it(text: str) -> str:
    if re.match(r"^\W*(?:if|when|in\s+case)\b", text or "", re.I):
        return text             # "if dark mode is on turn it off": a condition (agent/conditional.py), not a remark
    rx = re.compile(_THING_IT.pattern.replace("THINGS", "|".join(re.escape(t) for t in sorted(_THINGS, key=len,
                                                                                              reverse=True))), re.I)
    things = "|".join(re.escape(t) for t in sorted(_THINGS, key=len, reverse=True))
    put = re.fullmatch(rf"(?:(?:please|can\s+you|could\s+you)\s+)?(?:put|get|stick|throw|have)\s+(?:the\s+|my\s+)?(?P<x>{things})"
                       rf"\s+(?P<s>on|off)(?:\s+(?:please|now|for\s+me))?[\s.!]*", (text or "").strip(), re.I)
    if put:
        return f"turn {put.group('x')} {put.group('s').lower()}"    # "put dark mode on": switched, not typed
    m = rx.match((text or "").strip())
    if not m or looks_like_request(m.group("pre")):
        return text
    return f"turn {m.group('x')} {m.group('s').split()[-1].lower()}"


_DONT_THEN = re.compile(r"^[^,]+?\s*,\s*(?:(?:but|just|instead|only)\s+)*(?P<do>\w.*)$", re.I)


# the verb a part starts with, for a next part said without one ("go to wikipedia, then the github homepage")
_LEAD_VERB = re.compile(r"^(?:(?:and|then|also|please)\s+)*(?P<v>turn\s+(?:on|off)|switch\s+(?:on|off)|disable|enable|go\s+to|open\s+up|open|launch|start|quit|close|run|"
                        r"search\s+for|look\s+up|google|play|visit|pull\s+up|bring\s+up|switch\s+to|delete|find|"
                        r"text|email|call|take\s+me\s+to|navigate\s+to|head\s+to)\b", re.I)


_PUT_ON = re.compile(r"(?P<pre>^|\band\s+|,\s*|\bthen\s+|(?<=\w)\s+)(?:put\s+on|throw\s+on|play|pull\s+up)\s+(?:some\s+)?"
                     r"(?P<x>[a-z][\w ]{1,24}?)(?=\s*(?:$|,|\.|\band\b|\bthen\b))", re.I)


_THEN_SEP = re.compile(r"\s*,\s*(?:and\s+)?then\s+|\s+and\s+then\s+|\s*,\s*then\s+|\s+then\s+", re.I)


_BUT_FIRST = re.compile(r"^(?P<x>.+?)\s*,?\s+(?:but\s+first|(?:but\s+)?before\s+(?:that|you\s+do\s+that|doing\s+that)|"
                        r"but\s+beforehand)"
                        r"\s*,?\s+(?P<y>\S.*?)(?:\s+first)?[.!]*$", re.I)


def first_said_last(text: str) -> str:
    """'open slack but first mute', 'quit spotify, before that turn the volume down': the part said to come first,
    first ("first" had been typed as text)."""
    m = _BUT_FIRST.match((text or "").strip())
    if not m or not looks_like_request(m.group("x")) or not looks_like_request(m.group("y")) or \
            re.match(r"^(?:first|at\s+first)\b", text.strip(), re.I) or \
            re.match(r"^(?:text|txt|tell|ask|e-?mail|message|remind|send|let|reply|write|type|dictate|note|make\s+a\s+note)\b",
                     m.group("x").strip(), re.I):
        return text             # in a message's own words ("tell mom to call me but first check the mail")
    return f"{m.group('y').strip()}, then {m.group('x').strip()}"


# a part that starts with a verb of its own ("..., then sort by date") gets no verb from the first part
_OWN_VERB = re.compile(r"^(?:sort|switch|show|click|press|hit|close|quit|search|find|turn|set|make|mute|unmute|play|"
                       r"pause|skip|scroll|zoom|reload|refresh|move|copy|paste|select|delete|rename|save|print|type|"
                       r"read|list|change|view|arrange|group|minimize|maximize|hide|empty|lock|take|bookmark|pin|"
                       r"download|send|reply|add|remove|clear|undo|redo|enter|fill|submit)\b", re.I)


def verb_for_each(text: str) -> str:
    """'go to reddit, then hacker news, then wikipedia', 'quit slack and then spotify': the verb said once, before
    each thing after "then" that has no verb of its own (the router cut "hacker news" into two clauses and the second
    page was never opened). Only short parts (four words at most) after a verb with its object."""
    parts = _THEN_SEP.split(text or "")
    if len(parts) < 2:
        return text
    v = _LEAD_VERB.match(parts[0].strip())
    if not v or len(parts[0][v.end():].split()) > 4 or not parts[0][v.end():].strip() or \
            v.group("v").lower() in ("text", "email", "call", "run"):
        return text
    out, changed = [parts[0].strip()], False
    for p in parts[1:]:
        p = p.strip(" ,.")
        if not p:
            return text
        if not looks_like_request(p) and len(p.split()) <= 4 and not _OWN_VERB.match(p) and \
                not re.search(r"\b(?:it|that|this|them|him|her|me|you)\b", p, re.I):
            out.append(f"{v.group('v')} {p}")
            changed = True
        else:
            out.append(p)
    return ", then ".join(out) if changed else text


_APP_ER_APP = re.compile(r"^(?P<v>(?:(?:please|can\s+you|could\s+you)\s+)?(?:open|launch|start|quit|close|kill|switch\s+to|"
                         r"bring\s+up|pull\s+up)\s+)(?P<a>(?:the\s+)?[\w.]+(?:\s+[\w.]+)?)\s*,?\s+(?:e+r+m*|u+h+|u+m+|uhm+)\s*,?\s+"
                         r"(?P<b>(?:the\s+)?[\w.]+(?:\s+[\w.]+)?)\s*[.!]*$", re.I)


def app_after_er(text: str) -> str:
    """'open safari er chrome', 'quit music, uh, spotify': one app, then after a hesitation another: the second is
    what was meant (the hesitation went and "Safari Chrome" was opened). Only when both are apps VoxOS knows."""
    m = _APP_ER_APP.match((text or "").strip())
    if not m or not _is_app(m.group("a")) or not _is_app(m.group("b")):
        return text
    return m.group("v") + m.group("b")


_APP_VERB = r"(?:open|launch|start|quit|close|kill|exit)"


_APP_THEN_IT = re.compile(r"^(?P<a>(?:the\s+|my\s+)?[\w.]+(?:\s+[\w.]+){0,2}?)(?:\s+app)?\s*,\s*(?:(?:could|can|would|will)\s+"
                          r"you\s+(?:please\s+)?|please\s+|just\s+)?(?P<v>open|launch|start|quit|close)\s+(?:it|that)"
                          r"(?:\s+(?:up|for\s+me|please|now))*[\s.!?]*$", re.I)


def app_named_first(text: str) -> str:
    """'terminal, could you launch it', 'slack, close it please': the app named first is the 'it' (it asked what to
    open). Only when the words before the comma are an app VoxOS knows."""
    m = _APP_THEN_IT.match((text or "").strip())
    if not m or not _is_app(m.group("a")):
        return text
    return f"{m.group('v').lower()} {m.group('a')}"


_APP_RUN_ON = re.compile(rf"(?:^|\s+)(?={_APP_VERB}\s)", re.I)


def apps_one_by_one(text: str) -> str:
    """'close safari close slack', 'open notes quit music': apps opened or quit one after another with no "and"
    between them (it quit only Slack: the router kept one app). Only when every part is a verb and an app VoxOS
    knows, nothing else."""
    t = (text or "").strip().rstrip(".!")
    parts = [p.strip(" ,") for p in _APP_RUN_ON.split(t) if p.strip(" ,")]
    if len(parts) < 2 or len(parts) > 4:
        return text
    for p in parts:
        m = re.fullmatch(rf"(?P<v>{_APP_VERB})\s+(?P<a>(?:the\s+|my\s+)?[\w.]+(?:\s+[\w.]+){{0,2}}?)(?:\s+app)?", p, re.I)
        if not m or not _is_app(m.group("a")):
            return text
    return ", and ".join(parts)


# "read my todo note and add milk to it", "open the packing note and put socks in there": the note read, then the
# words added to that note (it made a new note called todo with "milk to it")
_READ_NOTE_ADD = re.compile(r"^(?P<r>(?:read|open|check|show|pull\s+up)(?:\s+me)?\s+(?:my|the)\s+(?P<n>[\w' -]{1,30}?)\s+note)\s*,?\s+"
                            r"(?:and\s+then|and|then)\s+(?P<v>add|put|write|stick|jot(?:\s+down)?)\s+(?P<x>\S.*?)\s+(?:to|in|into|on|"
                            r"onto)\s+(?:it|that|there|the\s+note|that\s+note|the\s+end)\s*[.!]*$", re.I)


def read_note_then_add(text: str) -> str:
    """'read my todo note and add milk to it' -> 'read my todo note, then add milk to my todo note'."""
    m = _READ_NOTE_ADD.match((text or "").strip())
    if not m:
        return text
    return f"{m.group('r')}, then {m.group('v').lower()} {m.group('x').strip()} to my {m.group('n').strip()} note"


_READ_AND_ACT = re.compile(r"^(?P<a>.+?)\s+and\s+(?P<b>(?:turn|set|mute|unmute|play|pause)\b.+)$", re.I)


# "read alex's last message and reply on my way", "check sam's latest text and write back sounds good": a person's
# Messages chat read, then a reply with the user's own words (D59); the reply goes to that chat (D41), and what the
# read showed stays screen text for it
_READ_CHAT_REPLY = re.compile(
    r"^(?P<a>(?:read(?:\s+me)?|check|show\s+me)\s+(?!(?:my|the|this|that|his|her|their|our|your)\b)[a-z][\w-]*'s\s+"
    r"(?:(?:last|latest|newest|new|most\s+recent)\s+)?(?:message|text|imessage)s?)\s*,?\s+(?:and\s+(?:then\s+)?|then\s+)"
    r"(?P<b>(?:reply|respond|write\s+back|text\s+(?:him|her|them)\s+back)(?:\s+(?:saying|with|that))?\s+"
    r"(?!(?:to\s+(?:it|that|them|him|her)|what\b|the\s+same|whatever|something|accordingly|appropriately)\b)\S.*)$", re.I)


def read_then_act(text: str) -> str:
    """'read alex's last message and reply on my way', 'check my email and tell sam I'm on it': a read said first,
    then something to do, joined by a bare "and": two parts, the read first ("and reply" had been the router's
    second clause, and the parts were never run). Only when the first part is read-only on its own."""
    from voxos.learn.guard import is_read_only_request
    chat = _READ_CHAT_REPLY.match((text or "").strip())
    if chat and is_read_only_request(chat.group("a")):
        return f"{chat.group('a').strip()}, then {chat.group('b').strip()}"
    m = _READ_AND_ACT.match((text or "").strip())
    if _READ_PAGE_NOTE.match((text or "").strip().rstrip(".!")):
        return text     # "read the recipe on this page and make a note with the ingredients": one step (_note_from_page)
    if not m or not is_read_only_request(m.group("a")) or is_read_only_request(text) or re.search(r"\b(?:then|and\s+then)\b", m.group("a"), re.I):
        return text
    return f"{m.group('a').strip()}, then {m.group('b').strip()}"


def _site_put_on(text: str) -> str:
    """'open chrome put on youtube music', 'play netflix': a website said by name after put on / play is that site,
    opened (it was a tab switch, or a song search). Anything else after play stays as said."""
    from voxos.agent.rules import APP_ALIASES, SITES

    def one(m: re.Match) -> str:
        x = m.group("x").strip().lower()
        if x not in SITES or x in APP_ALIASES or x in ("x", "apple", "google"):
            return m.group(0)
        pre = m.group("pre")
        return f"{pre}open {m.group('x').strip()}" if pre.strip() or not pre else f" and open {m.group('x').strip()}"
    return _PUT_ON.sub(one, text or "")


_SITE_PLAY = re.compile(r"^(?P<lead>(?:(?:ok(?:ay)?|now|so|please|um+|uh+)[\s,]+)*)(?:open|go\s+to|pull\s+up|launch|"
                        r"bring\s+up|head\s+to|get\s+on|hop\s+on)\s+(?:up\s+)?(?P<site>[\w.]+(?:\s[\w.]+)??)\s*,?\s+(?:and\s+)?(?:then\s+)?"
                        r"(?:play|watch|put\s+on|throw\s+on|find(?:\s+me)?|look\s+up|pull\s+up)\s+(?:me\s+)?(?:some\s+|a\s+(?:few\s+)?)?"
                        r"(?P<x>[\w' &-]+?)(?:\s+(?:on\s+there|there|on\s+it))?[.!]*$", re.I)


_PLAY_SITES = ("youtube", "youtube.com", "soundcloud", "vimeo", "twitch", "youtube music")


def site_then_play(text: str) -> str:
    """'open youtube and play some lofi': the words searched on that site ("play lofi on youtube"), not a song looked
    for in the Music app. Only sites to watch / listen on; "play it" / "play the first one" stay as said."""
    m = _SITE_PLAY.match((text or "").strip())
    if not m or m.group("site").lower() not in _PLAY_SITES:
        return text
    x = m.group("x").strip()
    if re.fullmatch(r"(?:it|that|this|them|something|anything|(?:the\s+)?(?:first|second|third|top|last|next)(?:\s+(?:one|video|"
                    r"result|song))?|(?:a\s+)?video|music)", x, re.I):
        return text
    return f"{m.group('lead')}play {x} on {m.group('site')}"


# "summarize report.pdf in my documents", "give me a summary of notes.txt": the file read (the reply keeps it short)
_SUMMARIZE_FILE = re.compile(r"^(?:(?:can|could)\s+you\s+|please\s+)?(?:summari[sz]e|sum\s+up|give\s+me\s+(?:a\s+|the\s+)?"
                             r"(?:summary|gist|rundown)\s+of|tl;?dr|skim)\s+(?P<f>(?:the\s+|my\s+)?[\w .-]*?\w\.[a-z0-9]{1,5}"
                             r"(?:\s+(?:in|on|from)\s+(?:my\s+|the\s+)?[\w -]+?)?)(?:\s+for\s+me)?\s*[?.!]*$", re.I)


# words people say twice on purpose: intensifiers (D54 counts them), set phrases, numbers
_SAID_TWICE = {"really", "very", "super", "duper", "way", "much", "more", "bye", "night", "knock", "yes", "yeah", "chop",
               "tut", "boo", "pew", "ha", "haha", "hah", "two", "three", "four", "five", "six", "seven", "eight", "nine",
               "zero", "one", "ten", "far", "long", "over", "again", "now", "tick", "tock", "ding", "dong", "beep"}


_HEDGE_END = re.compile(r"(?:[\s,]+(?:i\s+guess|i\s+suppose|i\s+think|i\s+reckon|if\s+that'?s\s+(?:ok|okay|alright|fine)|"
                        r"while\s+you'?re\s+at\s+it|whilst\s+you'?re\s+at\s+it|or\s+whatever|or\s+something|"
                        # "turn the volume up by 20 you know (what i mean)", "... by ten or so": talk at the end
                        r"you\s+know(?:\s+what\s+i\s+mean)?|or\s+so))+"
                        r"[\s.!?]*$", re.I)


_STRETCHED_PLEASE = re.compile(r"\b(?:p+l+e+a+s+e+|p+l+e+e+a*s+e*|p+l+[zs]+|p+l+e+a+s+e*|p+u+h*l+e+a+s+e+)\b", re.I)


_STRETCHED_THANKS = re.compile(r"\bt+h+a+n+k+s+\b", re.I)


_REASON_END = re.compile(r"[\s,]+(?:because|cause|'cause|cuz|coz|since)\s+(?:it'?s|it\s+is|its|i'?m|i\s+am|im|we'?re|we\s+are|"
                         r"they'?re|this\s+is|that'?s|there'?s|i\s+(?:need|want|have|can'?t|don'?t)|i'?ve|my\s+\w+\s+is)\b"
                         r"[^,;:]{0,60}$", re.I)


_KEEP_END = re.compile(r"[\s,]+(?:but|and|while\s+you)\s+(?:keep|leave)\s+(?:the\s+|my\s+)?[\w' .-]{2,40}?\s+"
                       r"(?:open|running|going|alone|as\s+(?:is|it\s+is)|up|on)\s*[.!]*$", re.I)


_NOT_DOMAIN_WORD = r"(?!(?:and|then|to|in|on|the|a|an|my|at|or|dot|go\s+to|open|visit)\s)"


_SPOKEN_DOMAIN = re.compile(r"\b(?P<v>open(?:\s+up)?|go\s+(?:to|on|onto)|visit|load|navigate\s+to|pull\s+up|take\s+me\s+to|"
                            r"bring\s+up|head\s+(?:over\s+)?to|browse\s+to)\s+(?P<w>(?:" + _NOT_DOMAIN_WORD +
                            r"[a-z0-9-]+\s+){1,3})dot\s+(?P<tld>com|org|net|io|ai|dev|app|co|edu|gov|tv|me|uk|us|ca|de|fr|"
                            r"info|news)(?P<more>(?:\s+dot\s+[a-z]{2,4})*)\b", re.I)


def spoken_domain(text: str) -> str:
    """'open duck duck go dot com' -> 'open duckduckgo.com': a site name said as several words before "dot com" is
    one name (speech-to-text split it, and only the last word was taken)."""
    def one(m: re.Match) -> str:
        more = re.sub(r"\s*dot\s+", ".", m.group("more") or "", flags=re.I).lower()
        return f"{m.group('v')} {''.join(m.group('w').split()).lower()}.{m.group('tld').lower()}{more}"
    return _SPOKEN_DOMAIN.sub(one, text or "")


_SEVERAL_EACH = re.compile(
    r"^(?:(?:please|can\s+you|could\s+you)\s+)?(?:(?:open|start|launch|give\s+me|i\s+need|spin\s+up|get\s+me)\s+)?"
    r"(?P<n>two|three|2|3)\s+(?:new\s+)?(?P<k>terminal\s+windows|terminals?|shell\s+windows|shells|claude\s+sessions|claudes|"
    r"finder\s+windows)(?:\s+(?:please|for\s+me))?\s*[:,;-]?\s*(?P<rest>.+)$", re.I)


_EACH_PART = re.compile(r"^(?:and\s+)?(?:the\s+)?(?:first|second|third|other|last|one|another)(?:\s+one)?\s+(?:in|for|at|inside)\s+"
                        r"(?:the\s+|my\s+)?(?P<f>[\w.~/-]+(?:\s+(?:folder|project|repo|directory))?)$", re.I)


def each_its_own(text: str) -> str:
    """'two terminals please: the first in voxos, the second in opengrid-terminal', 'open two terminals, one in voxos
    and one in website': each one where it was said (it opened one, or an app called "Two")."""
    m = _SEVERAL_EACH.match((text or "").strip().rstrip(".!"))
    if not m:
        return text
    parts = [p.strip() for p in re.split(r"\s*(?:,|;|\band\b)\s*", m.group("rest")) if p.strip()]
    folders = []
    for p in parts:
        e = _EACH_PART.match(p)
        if not e:
            return text
        folders.append(e.group("f"))
    n = {"two": 2, "2": 2, "three": 3, "3": 3}[m.group("n").lower()]
    if len(folders) != n:
        return text
    k = m.group("k").lower()
    what = "start claude" if "claude" in k else "open a finder window" if "finder" in k else "open a terminal"
    return ", then ".join(f"{what} in {f}" for f in folders)


_ORDINAL_OF = {"one": "first", "1": "first", "two": "second", "2": "second", "three": "third", "3": "third",
               "four": "fourth", "4": "fourth", "five": "fifth", "5": "fifth"}


_NUMBER_PICK = re.compile(r"\b(?P<v>open|pick|choose|select|play|read|show\s+me|go\s+with|take|delete|close|click|use|"
                          r"get|grab|do)\s+(?:the\s+)?(?:number|no\.?|#|item|option|result|choice)\s*(?P<n>one|two|three|four|five|"
                          r"[1-5])(?:\s+one)?\b", re.I)


_OF_THOSE = re.compile(r"^(?:(?:ok(?:ay)?|so|and|now)[\s,]+)*(?:of|out\s+of|from)\s+(?:those|these|them|that\s+list|the\s+list|"
                       r"the\s+results?)\s*,?\s+(?=\w)", re.I)


def number_pick(text: str) -> str:
    """'of those, open number two' -> 'open the second one'."""
    t = _NUMBER_PICK.sub(lambda m: f"{m.group('v')} the {_ORDINAL_OF[m.group('n').lower()]} one", text or "")
    if re.search(r"\b(?:first|second|third|fourth|fifth|last)\s+one\b", t, re.I):
        t = _OF_THOSE.sub("", t)
    # "pick the first one", "go with the second one" after a list: that one opened (it typed "first one")
    t = re.sub(r"^(?:(?:ok(?:ay)?|so|and|now)[\s,]+)*(?:pick|choose|select|go\s+with|take)\s+(?=(?:the\s+)?(?:first|second|third|"
               r"fourth|fifth|last|top|bottom)\s+one\b)", "open ", t, flags=re.I)
    if t != text:
        t = _OF_THOSE.sub("", t)
    return t


_SKIP_PERMS = re.compile(r"dangerously[\s-]+skip[\s-]+permissions|\bskip(?:ping)?\s+(?:all\s+)?(?:the\s+)?permissions?\b|"
                         r"\byolo\s+mode\b|\bwithout\s+(?:any\s+)?permission(?:s|\s+prompts|\s+checks)\b", re.I)


# "read the recipe on this page and make a note with the ingredients": what the page says (its instructions left out)
# put in a note; a single value asked for (a tracking number, a time) is taken out as above
_READ_PAGE_NOTE = re.compile(
    r"^(?:(?:please|can you|could you|now|just)[\s,]+)*(?:read|look\s+at|go\s+through|check)\s+(?:the\s+|this\s+)?"
    r"(?P<r>[\w ]{1,30}?)\s+(?:on|in|from)\s+(?:this|the)\s+(?:web\s*)?(?:page|site|website|article|tab)\s*,?\s+"
    r"(?:and|then|and\s+then)\s+(?:make|create|start|write)\s+(?:me\s+)?(?:a\s+)?(?:new\s+)?note\s+"
    r"(?:(?:called|named|titled)\s+(?P<t>[\w' -]{1,40}?)\s+)?(?:with|of|listing|containing)\s+(?:the\s+|its\s+|all\s+the\s+)?"
    r"(?P<what>[\w ]{1,30}?)$", re.I)


_REFER_TAIL = re.compile(
    r"^(?P<a>.+?)\s*(?:,\s*(?:and\s+)?(?:then\s+)?|\s+and\s+(?:then\s+)?|\s+then\s+)(?P<b>"
    r"(?:(?:do|try)\s+)?(?:the\s+)?same(?:\s+thing)?\s+(?:again\s+)?(?:for|with|to)\s+.+|"
    r"do\s+(?:the\s+same|that|it)(?:\s+thing)?\s+(?:again\s+)?(?:for|with|to)\s+.+|"
    r"(?:(?:do|run|try)\s+)?the\s+same\s+search(?:\s+again)?\s+.+|"
    r"(?P<open>(?:re-?open|bring\s+back|open|bring\s+up|show\s+me|view)\s+(?:it|that(?:\s+one)?|the\s+last\s+one|the\s+screenshot)"
    r"(?:\s+(?:in|with)\s+preview)?(?:\s+(?:again|back|now|up))?)|"
    # "make a new folder called receipts on the desktop and put invoice.pdf in there": once the folder is made
    r"(?P<into>(?:move|put|copy|drag)\s+.+?\s+(?:in|into|inside|to)\s+(?:it|there|that\s+folder|the\s+(?:new\s+)?folder))|"
    # "make a note called parking saying level 3, then read it back to me": once the note (the file) is written
    r"(?P<read>(?:read|say|tell\s+me)\s+(?:it|that|the\s+note|the\s+file|what\s+it\s+says)(?:\s+(?:back|out|again))?"
    r"(?:\s+(?:to\s+me|out\s+loud|aloud))?))"
    r"[.!]*$", re.I)


def _refer_split(text: str) -> list[str] | None:
    """[first part, the part referring back to it] when the request ends with one ("... and do the same for
    brightness", "... then do the same search there", "take a screenshot and open it", "close this window and open the
    last one again"). "open it" only after a screenshot or a close (elsewhere it is about what the words named)."""
    m = _REFER_TAIL.match((text or "").strip())
    if not m:
        return None
    a, b = m.group("a").strip(" ,"), m.group("b").strip()
    if m.group("open") and not re.search(r"\b(?:screenshot|screen\s*shot|screen\s+capture|close|closed|note)\b", a, re.I):
        return None
    if m.group("read") and not re.search(r"\b(?:note|file|write|wrote|save|saved|\.txt|\.md)\b", a, re.I):
        return None
    if m.group("into") and not re.match(r"^(?:(?:please|now|and|then)\s+)*(?:make|create|add)\s+(?:a\s+|an\s+)?(?:new\s+)?"
                                        r"(?:empty\s+)?folder\b", a, re.I):
        return None
    if len(a.split()) < 2 or "," in b or re.search(r"\b[\w-]+\.[a-z]{2,}/\S", a, re.I):
        return None             # "... phone 312 555 0101, and the same for the emergency phone, submit": a form's values
    return [a, b]
