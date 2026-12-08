"""Notes and emails said by their words: "the shopping note", "the email from Sara", "Sara's email about lunch".

A note fits when its title has every word said (minus "the", "note", ...); a title said exactly is that note.
An email fits when its sender and subject together have every word said. Both backends list them (note_titles,
mail_messages); the agent asks "which one?" when several fit, and the step then names the one picked exactly.
"""

from __future__ import annotations

import re

_NOTE_FILLER = {"the", "a", "an", "my", "note", "notes", "called", "named", "titled", "in", "of"}
_MAIL_FILLER = {"the", "a", "an", "my", "email", "emails", "e", "mail", "mails", "message", "messages", "from", "about",
                "by", "on", "with", "re", "subject", "sent", "latest", "last", "new", "newest", "most", "recent", "s", "that", "this", "one",
                "in", "of", "to", "me", "inbox"}


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", str(text or "").lower().replace("'s ", " "))


def _stem(word: str) -> str:
    """groceries / grocery -> grocer-y, boxes -> box, notes -> note: the same word said singular or plural."""
    for end, put in (("ies", "y"), ("xes", "x"), ("ches", "ch"), ("shes", "sh"), ("ses", "s"), ("s", "")):
        if len(word) > len(end) + 2 and word.endswith(end) and not word.endswith("ss"):
            return word[: -len(end)] + put
    return word


def _has(word: str, hay: list[str]) -> bool:
    return any(h == word or h == word + "s" or word == h + "s" or h == word + "es" or _stem(h) == _stem(word) or
               (len(word) >= 4 and h.startswith(word)) for h in hay)


# words that name what kind of note it is rather than which: "the grocery list note" is the Groceries note
_NOTE_KIND = {"list", "lists", "stuff", "things", "page", "doc", "one", "file"}


def note_words(title: str) -> list[str]:
    return [w for w in _words(title) if w not in _NOTE_FILLER]


def notes_that_fit(title: str, titles: list[str]) -> tuple[str | None, list[str]]:
    """(the title said exactly, if a note has it) else (None, the distinct titles with every word said)."""
    said = str(title or "").strip()
    exact = next((t for t in titles if t.strip().lower() == said.lower()), None)
    if exact is not None:
        return exact, []
    want = note_words(said)
    if not want:
        return None, []
    fit: dict[str, str] = {}
    for t in titles:
        if t and all(_has(w, _words(t)) for w in want):
            fit.setdefault(t.strip().lower(), t.strip())
    core = [w for w in want if w not in _NOTE_KIND]
    if not fit and core and len(core) < len(want):
        for t in titles:
            if t and all(_has(w, _words(t)) for w in core):
                fit.setdefault(t.strip().lower(), t.strip())
    return None, list(fit.values())


def sender_name(sender: str) -> str:
    """'Sara Lee <sara@example.com>' -> 'Sara Lee'; a bare address stays."""
    s = str(sender or "").strip()
    m = re.match(r'^"?([^"<]+?)"?\s*<[^>]+>$', s)
    return m.group(1).strip() if m else s


def mail_words(query: str) -> list[str]:
    return [w for w in _words(query) if w not in _MAIL_FILLER]


def email_fits(query: str, msg: dict) -> bool:
    want = mail_words(query)
    hay = _words(str(msg.get("from") or "").replace("@", " ").replace(".", " ") + " " + str(msg.get("subject") or ""))
    return bool(want) and all(_has(w, hay) for w in want)


_NEWEST = re.compile(r"\b(?:latest|last|newest|most recent)\b", re.I)


def emails_that_fit(query: str, messages: list[dict]) -> list[dict]:
    """The messages a query means (messages newest first): "id:<id>" is that one; else every message whose sender
    and subject hold all the words said; "the latest ..." is the newest of those."""
    q = str(query or "").strip()
    if q.lower().startswith("id:"):
        want = q[3:].strip()
        return [m for m in messages if str(m.get("id")) == want]
    hits = [m for m in messages if email_fits(q, m)]
    return hits[:1] if _NEWEST.search(q) else hits


def _ago(seconds) -> str:
    s = int(seconds)
    for unit, n in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if s >= n:
            k = s // n
            return f"{k} {unit}{'s' if k > 1 else ''} ago"
    return "just now"


def email_labels(messages: list[dict]) -> list[str]:
    """How emails are named in a question: "Lunch on Friday from Sara Lee"; just the subjects when one person sent
    them all; with how long ago each came when even that doesn't tell them apart."""
    senders = [sender_name(m.get("from", "")) for m in messages]
    subjects = [str(m.get("subject") or "(no subject)").strip() for m in messages]
    if len(set(senders)) == 1 and len({s.lower() for s in subjects}) == len(subjects):
        return subjects
    labels = [f"{s} from {w}" for s, w in zip(subjects, senders)]
    if len({x.lower() for x in labels}) < len(labels):
        labels = [f"{x}, {_ago(m['age'])}" if m.get("age") is not None else x for x, m in zip(labels, messages)]
    return labels
