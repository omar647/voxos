"""'open my resume', 'open report.pdf', 'open the budget spreadsheet', 'open chapter 1 of my thesis', 'open the boarding
pass in downloads': a file of the user's, found by the words said (each word in its path; a kind of file said as
"spreadsheet" / "pdf" / "photo" is its extension), and opened when exactly one fits.

Not for apps or websites ("open spotify", "open github"), and nothing is guessed: no file with every word, or
several that fit, is left to the planners (the agent asks which one).
"""

from __future__ import annotations

import os
import re
from typing import Callable, Iterable

from voxos.core.types import Action

FILE_EXT = ("pdf", "doc", "docx", "pages", "txt", "md", "rtf", "xlsx", "xls", "csv", "numbers", "key", "ppt", "pptx",
            "png", "jpg", "jpeg", "heic", "gif", "mov", "mp4", "mp3", "wav", "zip", "dmg", "py", "js", "json", "html",
            "log", "tex", "epub")
KINDS = {"spreadsheet": ("xlsx", "xls", "csv", "numbers"), "sheet": ("xlsx", "xls", "csv", "numbers"),
         "excel": ("xlsx", "xls"), "pdf": ("pdf",), "document": ("docx", "doc", "pages", "pdf", "txt", "md", "rtf"),
         "doc": ("docx", "doc", "pages"), "word": ("docx", "doc"), "presentation": ("key", "pptx", "ppt"),
         "slides": ("key", "pptx", "ppt"), "deck": ("key", "pptx", "ppt"), "photo": ("jpg", "jpeg", "png", "heic"),
         "picture": ("jpg", "jpeg", "png", "heic"), "image": ("jpg", "jpeg", "png", "heic", "gif"),
         "pic": ("jpg", "jpeg", "png", "heic"), "video": ("mov", "mp4"), "text": ("txt", "md")}
_FILLER = {"my", "the", "a", "an", "of", "in", "on", "from", "file", "files", "thing", "that", "this", "please",
           "for", "me", "up", "folder", "called", "named", "one", "i", "have", "got", "and", "to", "with", "it",
           "can", "you", "uh", "um", "so", "just", "real", "quick"}
_OPEN = re.compile(r"^(?:(?:please|can you|could you|uh|um|so|hey|just)[\s,]+)*(?:open|show me|pull up|bring up|"
                   r"open up|find and open)\s+(?P<what>.+?)(?:\s+(?:for me|please))?[.!?]*$", re.I)


def looks_like_file(name: str) -> bool:
    """'report.pdf', 'chapter2.md': a file's name, not a web address."""
    return bool(re.search(r"\.(?:" + "|".join(FILE_EXT) + r")$", (name or "").strip().lower()))


def _tok(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def file_open_steps(text: str, find: Callable[[str], Iterable[str]] | None, not_files: Iterable[str] = ()) -> \
        list[Action] | None:
    hits = files_that_fit(text, find, not_files)
    if hits is None or len(hits) != 1:
        return None
    return [Action("open_file", {"path": hits[0]}, why=(text or "").strip())]


def files_that_fit(text: str, find: Callable[[str], Iterable[str]] | None, not_files: Iterable[str] = ()) -> \
        list[str] | None:
    """The files 'open my resume' / 'open the budget spreadsheet' can mean (sorted), or None when it isn't that."""
    m = _OPEN.match((text or "").strip())
    if not m or find is None:
        return None
    what = m.group("what").strip()
    low = re.sub(r"^(?:the|my|a)\s+", "", what.lower())
    if low in {x.lower() for x in not_files} or re.search(r"\b(?:and|then|tab|tabs|app|website|site|page|terminal|"
                                                          r"window|note|notes|email|mail)\b", low) or \
            re.search(r"\b(?:folder|directory)$", low):
        return None
    if re.search(r"\b(?:https?|www)\b|\.(?:com|org|net|io|ai|dev|app|edu|gov)\b|/", low):
        return None
    words = re.findall(r"[a-z0-9]+(?:[._-][a-z0-9]+)*", low)
    named = any(looks_like_file(w) for w in words)
    exts: tuple = ()
    stems = []
    for w in words:
        if w in KINDS:
            exts = KINDS[w]
        elif w not in _FILLER:
            stems.append(w[:-1] if w.endswith("s") and len(w) > 4 and not looks_like_file(w) else w)
    if not stems:
        return None
    if not named and not exts and len(stems) > 4:
        return None
    try:
        q = next(w for w in reversed(words) if looks_like_file(w)).rsplit(".", 1)[0] if named else \
            max((s.split(".")[0] for s in stems), key=len)
        pool = list(find(q))
    except Exception:
        return None
    hits = []
    for p in pool:
        base = os.path.basename(p.rstrip("/")).lower()
        if "." not in base or base.startswith("."):
            continue
        if exts and base.rsplit(".", 1)[-1] not in exts:
            continue
        whole = _tok(p)
        if named:
            name = next(w for w in reversed(words) if looks_like_file(w))
            rest = [s for s in stems if not looks_like_file(s)]
            if base == name and all(_tok(s) in whole for s in rest):
                hits.append(p)
        elif all(_tok(s) in whole for s in stems):
            hits.append(p)
    if named and not hits:
        # "open budget.pdf" with only "Budget 2026.pdf": the one file of that kind whose name starts with the words
        name = next(w for w in reversed(words) if looks_like_file(w))
        stem, ext = name.rsplit(".", 1)
        hits = [p for p in pool if os.path.basename(p).lower().endswith("." + ext) and
                _tok(os.path.basename(p)).startswith(_tok(stem))]
    return sorted(set(hits))


_OPEN_FOLDER = re.compile(r"^(?:(?:please|can you|could you|uh|um|so|hey|just)[\s,]+)*(?:open|show\s+me|pull\s+up|bring\s+up|"
                          r"open\s+up|go\s+to|take\s+me\s+to)\s+(?:the\s+|my\s+|our\s+)?(?P<name>[\w .-]+?)\s+(?:folder|directory)"
                          r"(?:\s+(?:in|inside|under|from|that'?s\s+in)\s+(?:the\s+|my\s+)?(?!finder\b)(?P<parent>[\w .-]+?)(?:\s+folder)?)?"
                          r"(?:\s+in\s+(?:the\s+)?finder)?(?:\s+(?:for\s+me|please))?[.!?]*$", re.I)


_FINDER_GO = re.compile(r"^(?:(?:please|can you|could you|uh|um|so|hey|just)[\s,]+)*(?:in\s+(?:the\s+)?finder\s*,?\s*(?:go\s+to|open|"
                        r"show(?:\s+me)?|switch\s+to|navigate\s+to)\s+(?:the\s+|my\s+)?(?P<a>[\w .-]+?)|(?:go|navigate|switch)\s+to"
                        r"\s+(?:the\s+|my\s+)?(?P<b>[\w .-]+?)\s+in\s+(?:the\s+)?finder)(?:\s+(?:folder|directory))?[.!?]*$", re.I)


def folder_open_steps(text: str, files) -> list[Action] | None:
    """'open the downloads folder', 'open the slides folder in documents', 'show me my thesis folder in finder': the
    one folder of that name (under the folder said), opened in Finder. None when it isn't that or no single folder
    fits (left to the planners)."""
    g = _FINDER_GO.match((text or "").strip())
    if g and files is not None:
        # "in finder go to documents": that folder, shown in Finder
        whole = files.folder(g.group("a") or g.group("b"))
        if whole:
            return [Action("open_file", {"path": whole}, why=(text or "").strip())]
    m = _OPEN_FOLDER.match((text or "").strip())
    if not m or files is None:
        return None
    name, parent = m.group("name").strip(), (m.group("parent") or "").strip()
    if re.search(r"\b(?:and|then|terminal|tab|app)\b", name, re.I):
        return None
    if not parent:
        whole = files.folder(name)
        if whole:
            return [Action("open_file", {"path": whole}, why=(text or "").strip())]
    under = files.folder(parent) if parent else None
    if parent and not under:
        return None
    try:
        pool = list(files.find(name)) if files.find else []
    except Exception:
        return None
    hits = sorted({p.rstrip("/") for p in pool if os.path.basename(p.rstrip("/")).lower() == name.lower()
                   and not looks_like_file(p) and (not under or p.startswith(under.rstrip("/") + "/"))})
    if len(hits) != 1:
        return None
    return [Action("open_file", {"path": hits[0]}, why=(text or "").strip())]
