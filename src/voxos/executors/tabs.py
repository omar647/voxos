"""Browser tabs said by position: "the first tab", "the second one", "the last tab", "the other tab", "the next tab",
"this tab". Both backends list the front window's tabs and pick the one meant; a query that isn't a position
("the youtube tab") is matched against addresses and titles as before.
"""

from __future__ import annotations

import re

from voxos.executors.base import BackendError

_ORDINAL = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4, "fifth": 5,
            "5th": 5, "sixth": 6, "6th": 6, "seventh": 7, "7th": 7, "eighth": 8, "8th": 8, "ninth": 9, "9th": 9,
            "tenth": 10, "10th": 10}
_NUMBER = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
           "ten": 10}
_FILLER = {"the", "tab", "tabs", "one", "page", "browser", "number", "no", "my", "over", "back"}


def tab_position(query: str | None) -> str | None:
    """The position a tab query says ('1', '2', '-1', '-2', 'other', 'next', 'previous', 'current'), or None when it
    names a tab by its address or title instead."""
    if not query:
        return None
    raw = re.findall(r"[a-z0-9]+", query.lower())
    if not raw:
        return None
    if len(raw) <= 3 and raw[-1] in _NUMBER and "tab" in raw:
        return str(_NUMBER[raw[-1]])            # "tab two"
    words = [w for w in raw if w not in _FILLER]
    if not words:
        return None
    key = " ".join(words)
    if key in _ORDINAL:
        return str(_ORDINAL[key])
    if key.isdigit() and 0 < int(key) < 100:
        return key                              # "tab 2"
    if key in ("last", "final", "rightmost", "right most", "newest", "latest"):
        return "-1"
    if key in ("second to last", "second last", "next to last", "penultimate"):
        return "-2"
    if key in ("leftmost", "left most", "left", "on left", "far left", "on far left", "left hand", "left side"):
        return "1"
    if key in ("right", "on right", "far right", "on far right", "right hand", "right side"):
        return "-1"
    if key in ("middle", "in middle", "center", "centre", "in center", "in centre"):
        return "middle"
    if key in ("other", "another"):
        return "other"
    if key in ("next", "following", "after this", "after that", "to right", "to right of this", "on right of this",
               "right of this", "after current"):
        return "next"
    if key in ("previous", "prior", "before this", "before that", "to left", "to left of this", "on left of this",
               "left of this", "before current"):
        return "previous"
    if key in ("this", "that", "current", "same", "open", "active", "this current", "that same"):
        return "current"
    return None


def tab_index(position: str, count: int, active: int) -> int:
    """0-based index of the tab at a position among count tabs (active is the selected one's 0-based index)."""
    if count <= 0:
        raise BackendError("no browser tab is open")
    if position == "current":
        return max(0, min(active, count - 1))
    if position == "next":
        return (active + 1) % count
    if position == "previous":
        return (active - 1) % count
    if position == "other":
        if count == 2:
            return 1 - max(0, min(active, 1))
        if count == 1:
            raise BackendError("only one tab is open")
        raise BackendError(f"which tab? {count} tabs are open")
    if position == "middle":
        if count % 2 == 0 or count < 3:
            raise BackendError(f"which tab? {count} tabs are open, so none is in the middle")
        return count // 2
    n = int(position)
    i = n - 1 if n > 0 else count + n
    if not 0 <= i < count:
        raise BackendError(f"there {'is' if count == 1 else 'are'} only {count} tab{'' if count == 1 else 's'} "
                           f"open")
    return i


_NOT_A_TAB_WORD = ("the", "site", "website", "page", "tab")


def tab_words(query: str | None) -> list[str]:
    """The words of a tab query that must all be in a tab's address or title ("the github tab" -> ["github"])."""
    return [w for w in re.findall(r"[a-z0-9]+", str(query or "").lower()) if w not in _NOT_A_TAB_WORD]


def tab_matches(query: str | None, url: str, title: str = "") -> bool:
    """A tab fits a query when its address or title holds every word of the query."""
    words = tab_words(query)
    hay = (url + " " + title).lower().replace("-", " ").replace(".", " ").replace("/", " ")
    return bool(words) and all(w in hay for w in words)


def find_tab(query: str | None, tabs: list[tuple[str, str]]) -> int | None:
    """Index of the tab (url, title) a query means: the one whose address is the query exactly (a tab picked from a
    list of several), else the first that holds every word. None: no tab fits."""
    q = str(query or "").strip()
    for i, (url, _title) in enumerate(tabs):
        if q and url.strip() == q:
            return i
    return next((i for i, (url, title) in enumerate(tabs) if tab_matches(q, url, title)), None)
