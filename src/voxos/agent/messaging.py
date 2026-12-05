"""'Text Arsalan hi' -> send_message(to='Arsalan', text='hi'), deterministically, before the router.

The router has no messaging intent: it confidently read "Text Arsalan Hi." as type_text('Arsalan'). Texting has a
small, fixed shape, so a pattern handles it, and the backend resolves the name against Contacts. send_message is
DANGEROUS, so the user always hears the message and the recipient and says yes before it is sent.

  text Arsalan hi                       message mom I'm on my way
  text Arsalan saying running late      send a text to John Smith: see you at 8
  send Sara a message that dinner is ready
"""

from __future__ import annotations

import re

_VERB = r"(?:please\s+)?(?:can you\s+)?(?:text|message|imessage|send\s+(?:a\s+)?(?:text|message|imessage)\s+to)"
_SEP = r"(?:\s*[,:]\s*|\s+(?:saying|that says|and say|to say|that)\s+)"
_EXPLICIT = re.compile(rf"^{_VERB}\s+(?P<to>[^,:]+?){_SEP}(?P<body>.+)$", re.I)
_SEND_X_A = re.compile(r"^(?:please\s+)?send\s+(?P<to>[\w' .-]+?)\s+an?\s+(?:text|message|imessage)"
                       rf"(?:{_SEP}|\s+)(?P<body>.+)$", re.I)
_BARE = re.compile(rf"^{_VERB}\s+(?P<rest>.+)$", re.I)

# a capitalised second word that starts the message, not a surname ("Text Arsalan Hi")
_MESSAGE_START = {
    "hi", "hey", "hello", "yo", "sup", "i", "i'm", "im", "i'll", "i've", "i'd", "are", "can", "could", "do", "did",
    "what", "what's", "when", "where", "why", "how", "who", "thanks", "thank", "ok", "okay", "sorry", "good", "happy",
    "yes", "yeah", "no", "nope", "let's", "lets", "call", "running", "on", "see", "be", "love", "miss", "just",
    "please", "we", "we're", "you", "your", "you're", "want", "is", "it's", "its", "dinner", "lunch", "come", "coming",
    "leaving", "here", "there", "omw", "lol", "congrats", "congratulations", "morning", "night", "goodnight",
    "will", "would", "should", "have", "has", "got", "the", "my", "don't", "dont", "that", "this", "almost", "meet",
}
_NOT_A_NAME = {"the", "a", "an", "it", "that", "this", "me", "editor", "edit", "field", "box", "message", "messages"}


_GLUED_TAILS = {"hi", "hey", "hello", "yo", "sup", "ok", "okay", "thanks", "lol", "omw", "bro", "man", "dude"}


def _clean(body: str) -> str:
    body = body.strip().strip('"').strip()
    if body.endswith(".") and body.count(".") == 1:
        body = body[:-1]
    return body


def _unglue(word: str, contacts: list[str]) -> tuple[str, str] | None:
    """'Arsalanhi' -> ('Arsalan', 'hi'): Whisper sometimes glues the name and the message together. Splits where the
    front sounds most like a contact's first name."""
    import difflib
    firsts = {n.split()[0].lower() for n in contacts if n.split()}
    w = word.strip(",.").lower()
    best = (0.0, 0)
    for k in range(3, len(w)):
        for fn in firsts:
            r = difflib.SequenceMatcher(None, w[:k], fn).ratio()
            if r > best[0]:
                best = (r, k)
    if best[0] >= 0.8:
        k = best[1]
        clean = word.strip(",.")
        if clean[k:].lower() in _GLUED_TAILS:     # only a short greeting gets glued on; "Nikhila" stays a name
            return clean[:k], clean[k:]
    return None


_OPEN_MESSAGES = re.compile(r"^(?:please\s+)?(?:open|launch|go to|pull up)\s+(?:the\s+)?(?:i\s?messages?|messages?)"
                            r"(?:\s+app)?$", re.I)
_CLAUSE_SPLIT = re.compile(r"\s*,?\s+(?:and then|and|then)\s+(?=(?:please\s+)?(?:text|message|imessage|send)\b)", re.I)


def split_message(text: str, contacts: list[str] | None = None) -> tuple[str, tuple[str, str]] | None:
    """('open safari', ('Arsalan', 'hi')) for 'open safari and text Arsalan hi'. The prefix is '' when there is none,
    or when it only opens Messages (sending does that anyway). The message runs to the end of the utterance, so
    'text mom I'm home and safe' keeps its 'and'."""
    whole = parse_message(text, contacts)
    if whole:
        return "", whole
    parts = _CLAUSE_SPLIT.split(text.strip(), maxsplit=1)
    if len(parts) == 2:
        msg = parse_message(parts[1], contacts)
        if msg:
            pre = parts[0].strip().rstrip(",.")
            return ("" if _OPEN_MESSAGES.match(pre) else pre), msg
    return None


def parse_message(text: str, contacts: list[str] | None = None) -> tuple[str, str] | None:
    """(recipient, message) if the utterance is a request to text someone, else None."""
    t = text.strip().rstrip("!?").strip()
    for pat in (_EXPLICIT, _SEND_X_A):
        m = pat.match(t)
        if m:
            to, body = m.group("to").strip(), _clean(m.group("body"))
            if to.lower() not in _NOT_A_NAME and body:
                return to, body
    m = _BARE.match(t)
    if not m:
        return None
    words = m.group("rest").split()
    if len(words) == 1 and contacts:
        glued = _unglue(words[0], contacts)
        if glued and glued[1]:
            return glued[0], _clean(glued[1])
    if len(words) == 1 and words[0].lower().strip(",.") not in _NOT_A_NAME and len(words[0].strip(",.")) > 1:
        return words[0].strip(",."), ""          # "text Nikhil": a recipient, no message yet (the agent asks)
    if len(words) < 2 or words[0].lower().strip(",.") in _NOT_A_NAME:
        return None
    n = 1
    second = words[1].strip(",.")
    if (len(words) > 2 and second[:1].isupper() and second.lower() not in _MESSAGE_START):
        n = 2           # "Text John Smith see you soon"
    to = " ".join(w.strip(",.") for w in words[:n])
    body = _clean(" ".join(words[n:]))
    return (to, body) if body else None
