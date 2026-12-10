"""The "Vox" wake word, shared by the voice session and the agent (answers like "Vox, hi").

"Vox" itself (and its spellings), or "Hey Vox", wakes VoxOS anywhere a request starts. The speech model often mishears it, most
often with other people talking: "Box", "Fox", "Boss", "Vosk"... Those sound-alikes (learned across voices by
scripts/learn_wake_aliases.py, stored in wake_aliases.json) count only at the start of an utterance and only when
what follows starts like a request ("Box, open Safari"), never in ordinary talk ("Box it up and send it back",
"Fox News had it on all night").
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from voxos.nlu.normalize import REQUEST_STARTS, looks_like_request  # noqa: F401  (re-exported)

ALIASES_PATH = Path(__file__).with_name("wake_aliases.json")
STRICT = re.compile(r"vox(?:\s?os)?|voxos|vocs|vocks|vox's|vaux", re.I)
# "Hey Vox" and "Vox" both wake it (decision D11); "Heyvox" is how the speech model often writes the first
_LEAD = r"^\W*(?:(?:hey|hay|heyy)[\s,.!-]*|(?:hi|ok|okay|yo)[\s,]+)?"
_TAIL = r"\b[\s,.!?:-]*"
_STRICT_RE = re.compile(_LEAD + r"(?:" + STRICT.pattern + r")" + _TAIL, re.I)

_LIKE_VOX = re.compile(r"[bcdfghjklmnpqrstvwz]{1,2}[aeiou]{1,2}[a-z]{0,2}(?:x|ks|cks|cs|ss|s|z|ce|se|sk)")
_NOT_ALIKE = {"this", "yes", "does", "goes", "was", "has", "his", "hers", "thus", "plus", "miss", "less", "guess",
              "kiss", "loss", "boys", "guys", "these", "those", "whose", "lots", "gets", "lets", "let's", "that's",
              "what's", "it's", "he's", "she's", "nice", "yours", "ours", "says", "makes", "takes", "knows"}


# "Vox" with a near consonant in front (v, b, f, w: all made with the lips) and an s/x sound after the vowel: "Vogs",
# "Voffs", "Bobs", "Vars", "Voss"; one vowel sound, so not "boxes". Too varied to all be learned one by one.
_NEAR_VOX = re.compile(r"(?:v|b|f|ph|w)[aeiou]{1,2}[b-df-hj-np-tv-z]{0,2}(?:x|ks|cks|cs|ss|s|z|sk)")


def sounds_like_vox(word: str) -> bool:
    """Could `word` be "Vox" misheard: one syllable, a consonant onset, ending in an s/x sound ("box", "voice",
    "marks", "votes"), and not a common word that starts ordinary sentences ("this", "yes", "what's")."""
    w = (word or "").lower().strip("'")
    w = w[:-2] if w.endswith("'s") else w
    return bool(_LIKE_VOX.fullmatch(w)) and w not in _NOT_ALIKE and w not in REQUEST_STARTS


def _load_aliases(path: Path = ALIASES_PATH) -> tuple[str, ...]:
    try:
        return tuple(json.loads(path.read_text()).get("aliases") or ())
    except (OSError, ValueError):
        return ("box", "fox")


ALIASES = _load_aliases()
_ALIKE_RE = re.compile(_LEAD + r"(?:the\s+)?([a-z']+)" + _TAIL, re.I)


def is_sound_alike(word: str) -> bool:
    """A learned mishearing of "Vox" (wake_aliases.json), or a word in its close neighbourhood (_NEAR_VOX)."""
    w = (word or "").lower().strip("'")
    w = w[:-2] if w.endswith("'s") else w
    return w in ALIASES or (bool(_NEAR_VOX.fullmatch(w)) and sounds_like_vox(w))


@dataclass(frozen=True)
class Wake:
    rest: str           # the request after the wake word ('' for the wake word alone)
    sure: bool          # "Vox" itself; False for a sound-alike ("Box")


def find_wake(text: str) -> Wake | None:
    """The wake word at the start of `text`: "Vox" always; a sound-alike only when the rest starts like a request
    (a sound-alike alone comes back with rest '' and sure=False: the caller decides)."""
    text = text or ""
    m = _STRICT_RE.match(text)
    if m:
        return Wake(text[m.end():].strip(), True)
    m = _ALIKE_RE.match(text)
    if m and is_sound_alike(m.group(1)):
        rest = text[m.end():].strip()
        if not rest.strip(" .,!?") or looks_like_request(rest):
            return Wake(rest if rest.strip(" .,!?") else "", False)
    return None


def strip_wake_word(text: str) -> str | None:
    """The request after a leading wake word ("Vox, open Safari" -> "open Safari", "Box, open Safari" -> "open
    Safari"); '' for "Vox" alone; None when the utterance doesn't start with it (a sound-alike alone doesn't count)."""
    w = find_wake(text)
    if w is None or (not w.sure and not w.rest):
        return None
    return w.rest


def strip_wake(text: str) -> str:
    """The text without a leading wake word (unchanged if it has none)."""
    rest = strip_wake_word(text)
    return text if rest is None else rest
