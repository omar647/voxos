"""A keyword/regex router with the same RouterResult output, as the baseline the trained model must beat.

It splits on joiner words/punctuation, strips politeness and filler prefixes, and tries ordered per-intent regexes
with named groups for slots. It is a fair, hand-tuned baseline (about what you would write in an afternoon), not a
strawman: it handles "can you", "please", number words, spoken URLs and the common phrasings.
"""

from __future__ import annotations

import re
import time

from voxos.core.types import Clause, RouterResult, Span
from voxos.nlu.normalize import DEFAULT_APPS, Normalizer

_JOIN = re.compile(r"(?:\s*[,.;]\s*|\s+)(?:(?:and then|and also|and after that|after that|once that's done|"
                   r"then also|then|also|and|afterwards)\b\s*)+|\s*[,.;]\s+", re.I)
_PREFIX = re.compile(r"^(?:(?:please|can you|could you|would you|can you please|could you please|i want you to|"
                     r"i need you to|go ahead and|um+|uh+|like|so|ok|okay|alright|hey vox|hey|vox|just|now|"
                     r"i'd like you to|let's|yo)\b[\s,]*)+", re.I)
_SUFFIX = re.compile(r"(?:[\s,]+(?:please|for me|thanks|thank you|now|real quick|right now))+[.!?]*$|[.!?]+$", re.I)

NUM = (r"(?:\d{1,3}\s*%?|(?:a\s+|one\s+)?hundred|half|max|(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)"
       r"(?:[\s-](?:one|two|three|four|five|six|seven|eight|nine))?|zero|one|two|three|four|five|six|seven|eight|"
       r"nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen)")
URL = r"(?:\S+\.(?:com|org|net|io|dev|ai|co|so|tv|uk|gov|edu)\S*|\S+ dot \S+(?: (?:dot|slash) \S+)*|localhost\S*)"
MODS = r"(?:command|cmd|control|ctrl|option|alt|shift|fn)"

_P = lambda s: re.compile(s, re.I)
RULES: list[tuple[str, re.Pattern]] = [
    ("cancel", _P(r"^(?:never ?mind|cancel(?: that| it)?|forget it|stop(?: stop)*|abort|scratch that|no wait.*)$")),
    ("confirm", _P(r"^(?:yes|yeah|yep|yup|sure|ok|okay|confirm|do it|go ahead|go for it|sounds good)\b.*$")),
    ("complex", _P(r"\b(?:figure out|summarize|explain|why|compare|reply|draft|organize|clean up|weather|remind|"
                   r"translate|help me|alarm|timer|message to|check if|go through|book|schedule)\b")),
    ("volume_set", _P(rf"\b(?:volume|sound)\b.*?\b(?:to|at)?\s*(?:like\s+)?(?P<level>{NUM})(?:\s*percent)?\s*$")),
    ("volume_up", _P(r"\b(?:louder|volume up|turn (?:it|the volume|the music|the sound) up|turn up|crank|"
                     r"raise the volume|increase the volume|up a (?:bit|little))\b")),
    ("volume_down", _P(r"\b(?:quieter|softer|volume down|turn (?:it|the volume|the music|the sound) down|turn down|"
                       r"lower the volume|decrease the volume)\b")),
    ("mute", _P(r"\bmute\b|\bsilence\b")),
    ("screenshot", _P(r"\bscreen ?shot\b|\bscreen grab\b|capture the screen")),
    ("new_tab", _P(r"\bnew tab\b")),
    ("close_window", _P(r"^close (?:this|the|that) (?:window|tab)$|^close (?:it|this)$")),
    ("start_claude", _P(r"\bclaude(?: code)?\b.*?(?:\b(?:in|for) (?:the |my )?(?P<path>[\w~/.-]+)(?: (?:folder|repo|"
                        r"directory|project))?)?(?: and)?(?: (?:ask it to|tell it to|have it|to) (?P<prompt>.+))?$")),
    ("new_terminal", _P(r"\b(?:a|new|another|fresh) terminal(?: window)?(?: (?:running|that runs|with|to run) "
                        r"(?P<command>.+))?$")),
    ("run_command", _P(r"^(?:run|execute)\s+(?:the command\s+)?(?P<command>.+?)(?:\s+in (?:the )?terminal)?$")),
    ("type_text", _P(r"^(?:type|write|enter)(?: out)?\s+(?P<text>.+)$")),
    ("create_note", _P(r"\bnote\b.*?(?:(?:called|titled|named)\s+(?P<title>.+?)(?:\s+(?:that says|saying)\s+"
                       r"(?P<text>.+))?$|(?:that says|saying)?\s*(?P<text2>.+)$)")),
    ("create_note", _P(r"^(?:jot down|note to self)\s+(?P<text>.+)$")),
    ("click", _P(r"^(?:click|tap|press|hit|select)(?: on)?\s+(?:the\s+)?(?P<target>.+?)\s+(?:button|link|icon)"
                 r"(?:\s+in\s+(?P<app>.+))?$")),
    ("click", _P(r"^(?:click|tap)(?: on)?\s+(?:the\s+)?(?P<target>.+?)$")),
    ("press_keys", _P(rf"^(?:press|hit|push|tap)\s+(?:the\s+)?(?P<keys>(?:{MODS}[\s+]+)*\w+)(?:\s+key)?$")),
    ("find_file", _P(r"^(?:find|locate|where's|where is|search my files for)\s+(?:my |the )?(?:file called\s+)?"
                     r"(?P<query>.+?)(?:\s+file)?$")),
    ("read_screen", _P(r"\b(?:read|what's on|what does)\b(?:.*?\b(?:in|does)\s+(?P<app>\w+))?")),
    ("open_url", _P(rf"^(?:go to|open|visit|navigate to|pull up|take me to|load)\s+(?P<url>{URL})$")),
    ("web_search", _P(r"^(?:search(?: the web)?(?: for)?|google|look up)\s+(?P<query>.+)$")),
    ("media_next", _P(r"\b(?:next|skip)\b")),
    ("media_previous", _P(r"\b(?:previous|last song|last track|go back a song)\b")),
    ("media_pause", _P(r"\bpause\b|\bstop the (?:music|song)\b")),
    ("media_play", _P(r"\b(?:play|resume|unpause)\b")),
    ("quit_app", _P(r"^(?:quit|close|kill|exit|force quit)\s+(?:the\s+)?(?P<app>.+?)(?:\s+app)?$")),
    ("switch_app", _P(r"^(?:switch(?: over)? to|go(?: back)? to|jump to|show me|bring up|focus)\s+(?P<app>.+)$")),
    ("open_app", _P(r"^(?:open|launch|start|fire up|open up|pull up)\s+(?:up\s+)?(?:the\s+)?(?P<app>.+?)"
                    r"(?:\s+app)?$")),
]


class BaselineRouter:
    def __init__(self, known_apps=DEFAULT_APPS):
        self.norm = Normalizer(tuple(known_apps))

    def _segments(self, text: str) -> list[tuple[int, int]]:
        cuts, pos = [], 0
        for m in _JOIN.finditer(text):
            cuts.append((pos, m.start()))
            pos = m.end()
        cuts.append((pos, len(text)))
        return [(s, e) for s, e in cuts if text[s:e].strip(" ,.;!?")]

    def parse(self, text: str) -> RouterResult:
        t0 = time.perf_counter()
        clauses = []
        for s, e in self._segments(text):
            seg = text[s:e].strip()
            s = text.index(seg, s)
            clauses.append(self._clause(seg))
        return RouterResult(text, tuple(clauses), (time.perf_counter() - t0) * 1000.0)

    def _clause(self, seg: str) -> Clause:
        pm = _PREFIX.match(seg)
        off = pm.end() if pm else 0
        body = seg[off:]
        sm = _SUFFIX.search(body)
        body = body[:sm.start()] if sm else body
        for intent, rx in RULES:
            m = rx.search(body)
            if not m:
                continue
            spans = []
            for name, val in m.groupdict().items():
                if not val:
                    continue
                label = {"text2": "text"}.get(name, name)
                a, b = m.start(name) + off, m.end(name) + off
                spans.append(Span(label, self.norm.slot(label, seg[a:b]), a, b))
            return Clause(seg.rstrip(" ,.;!?"), intent, 1.0 if intent != "complex" else 0.5, tuple(spans))
        return Clause(seg.rstrip(" ,.;!?"), "complex", 0.3, ())
