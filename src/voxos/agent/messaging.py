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


def _clean(body: str) -> str:
    body = body.strip().strip('"').strip()
    if body.endswith(".") and body.count(".") == 1:
        body = body[:-1]
    return body


def parse_message(text: str) -> tuple[str, str] | None:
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
    if len(words) < 2 or words[0].lower().strip(",.") in _NOT_A_NAME:
        return None
    n = 1
    second = words[1].strip(",.")
    if (len(words) > 2 and second[:1].isupper() and second.lower() not in _MESSAGE_START):
        n = 2           # "Text John Smith see you soon"
    to = " ".join(w.strip(",.") for w in words[:n])
    body = _clean(" ".join(words[n:]))
    return (to, body) if body else None
