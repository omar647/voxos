"""Answers to a "which one?": the options named the way they are said, and the one an answer picks."""

from __future__ import annotations

import os
import re
import shlex


_PICK_N = {"first": 0, "1st": 0, "second": 1, "2nd": 1, "third": 2, "3rd": 2, "fourth": 3, "4th": 3, "fifth": 4,
           "5th": 4, "last": -1, "top": 0, "bottom": -1}


# several of the files just listed: "open the first two", "delete the last two", "open both", "open all of them",
# "open the first and third ones", "trash the second and the last"
_ORD = r"(?:first|second|third|fourth|fifth|last|1st|2nd|3rd|4th|5th)"


_PICK_MANY = re.compile(
    r"^(?:(?:ok(?:ay)?|now|so|and|then|please|just|yes|yeah|yep)[\s,]+)*(?P<v>open|show(?:\s+me)?|pull\s+up|delete|"
    r"remove|trash|get\s+rid\s+of)\s+(?:"
    r"(?:the\s+)?(?P<end>first|top|last|bottom)\s+(?P<k>two|three|four|five|2|3|4|5)|"
    r"(?P<both>both(?:\s+of\s+them)?|them\s+both|the\s+two\s+of\s+them)|"
    r"(?P<all>all(?:\s+of\s+them|\s+of\s+those|\s+of\s+these|\s+(?:three|four|five))?|them\s+all|every\s+one(?:\s+of\s+them)?|"
    r"each\s+of\s+them|all\s+the\s+(?:files|ones|results))|"
    r"(?:the\s+)?(?P<a>" + _ORD + r")(?:\s+one)?\s*(?:,|and|&)\s*(?:the\s+)?(?P<b>" + _ORD + r"))"
    r"(?:\s+(?:ones?|files?|results?|matches))?(?:\s+(?:of\s+them|from\s+(?:the|that)\s+list|on\s+(?:the|that)\s+list))?"
    r"(?:\s+(?:too|please))?[.!]*$", re.I)


_K = {"two": 2, "three": 3, "four": 4, "five": 5, "2": 2, "3": 3, "4": 4, "5": 5}


_NUM_WORD = {"one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7", "eight": "8",
             "nine": "9", "ten": "10"}


def _pieces(t: str) -> list[str]:
    """Words and numbers apart, number words as digits: 'chapter2.md' and 'chapter two' are both chapter, 2."""
    out = []
    for w in re.findall(r"[a-z]+|\d+", t.lower()):
        out.append(_NUM_WORD.get(w, w))
    return out


def shlex_split(c: str) -> list[str]:
    try:
        return shlex.split(c)
    except ValueError:
        return c.split()


def option_names(paths: list[str]) -> list[str]:
    """How files are named in "which one?": by their names, and by their folders too when two have the same name
    ("report.pdf in Documents or report.pdf in Downloads")."""
    base = [os.path.basename(p.rstrip("/")) for p in paths]
    return [f"{b} in {os.path.basename(os.path.dirname(p.rstrip('/'))) or '/'}" if base.count(b) > 1 else b
            for b, p in zip(base, paths)]


def pick_option(answer: str, options: list[str], paths: bool = True) -> int | None:
    """Which of the options (file paths or names; paths=False: names or titles taken whole) an answer to "which
    one?" names: by the words that tell them apart ("chapter 2", "the q4 one"), else by position ("the second",
    "2", "the last one"). None: no single one."""
    if not answer or not options:
        return None
    words = re.findall(r"[a-z]+|\d+", answer.lower())
    for w in words:                     # "the second one", "the last": by position ("one" isn't a number there)
        k = _PICK_N.get(w)
        if k is not None and -len(options) <= k < len(options):
            return k % len(options)
    # "the final one": that "one" is the option, not the number 1 ("chapter one", "one" alone still are)
    said = _pieces(re.sub(r"\b((?:the|that|this)\s+(?:[\w.-]+\s+){1,3}?)one\b", r"\1", answer.lower()))
    names = [_pieces((option_names(options)[i] if paths else o)) for i, o in enumerate(options)]
    common = set.intersection(*(set(n) for n in names)) if names else set()
    score = [len((set(n) - common) & set(said)) for n in names]
    best = max(score)
    if best and score.count(best) == 1:
        return score.index(best)
    if best == 0:
        # "february" for report_feb.pdf, "the jan one": a word said that one name has the start of (or the other way)
        heard = [w for w in said if w.isalpha() and len(w) >= 3 and w not in _NOT_A_NAME]

        def near(p: str) -> bool:
            return p.isalpha() and len(p) >= 3 and any(w.startswith(p) or p.startswith(w) for w in heard)
        near_score = [sum(1 for p in set(n) - common if near(p)) for n in names]
        if max(near_score) and near_score.count(max(near_score)) == 1:
            return near_score.index(max(near_score))
    nums = [w for w in said if w.isdigit()]
    if best == 0 and len(nums) == 1 and 1 <= int(nums[0]) <= len(options):
        return int(nums[0]) - 1         # "number 2", "two": the second one listed
    return None


_NOT_A_NAME = frozenset("open show pull find get bring display view launch start please can could you would the my a an "
                        "me up file files document doc one that this for and then now just".split())


def _pick_many(m: re.Match, items: list[str]) -> list[str]:
    """The items a _PICK_MANY match names, in list order ([] when they aren't there: "the first three" of two)."""
    n = len(items)
    if m.group("end"):
        k = _K[m.group("k").lower()]
        if k > n:
            return []
        return items[:k] if m.group("end").lower() in ("first", "top") else items[-k:]
    if m.group("both"):
        return list(items) if n == 2 else []
    if m.group("all"):
        w = re.search(r"(three|four|five)$", m.group("all"), re.I)
        return list(items) if not w or _K[w.group(1).lower()] == n else []
    i, j = _PICK_N[m.group("a").lower()], _PICK_N[m.group("b").lower()]
    if not (-n <= i < n and -n <= j < n):
        return []
    i, j = i % n, j % n
    return [items[x] for x in sorted({i, j})]
