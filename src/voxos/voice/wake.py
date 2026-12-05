"""The "Vox" wake word, shared by the voice session and the agent (answers like "Vox, hi")."""

import re

_WAKE = re.compile(r"^\W*(?:(?:hey|hi|ok|okay|yo)[\s,]+)?(?:vox(?:\s?os)?|voxos|vocs|vocks|vox's|box|fox|vaux)\b[\s,.!?:-]*",
                   re.I)


def strip_wake_word(text: str) -> str | None:
    """The request after a leading wake word ("Vox, open Safari" -> "open Safari"); '' for the wake word alone;
    None when the utterance doesn't start with it."""
    m = _WAKE.match(text or "")
    if not m:
        return None
    return text[m.end():].strip()


def strip_wake(text: str) -> str:
    """The text without a leading wake word (unchanged if it has none)."""
    rest = strip_wake_word(text)
    return text if rest is None else rest
