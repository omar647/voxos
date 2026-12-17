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


def file_open_steps(text: str, find: Callable[[str], Iterable[str]] | None, not_files: Iterable[str] = (),
                    folder_of: Callable[[str], str | None] | None = None) -> list[Action] | None:
    hits = files_that_fit(text, find, not_files, folder_of)
    if hits is None or len(hits) != 1:
        return None
    return [Action("open_file", {"path": hits[0]}, why=(text or "").strip())]


def files_that_fit(text: str, find: Callable[[str], Iterable[str]] | None, not_files: Iterable[str] = (),
                   folder_of: Callable[[str], str | None] | None = None) -> list[str] | None:
    """The files 'open my resume' / 'open the budget spreadsheet' can mean (sorted), or None when it isn't that.
    folder_of: the known folder a name means ("website" -> ~/code/website), for 'open the readme in website'."""
    m = _OPEN.match((text or "").strip())
    if not m or find is None:
        return None
    what = m.group("what").strip()
    low = re.sub(r"^(?:the|my|a)\s+", "", what.lower())
    inside = None
    said_in = re.search(r"\s+(?:in|inside|from|of)\s+(?:my\s+|the\s+|our\s+)?(?P<f>[\w.-]+)"
                        r"(?:\s+(?:folder|project|repo|repository|directory))?$", low)
    if said_in and folder_of is not None and said_in.group("f") not in ("downloads", "desktop", "documents", "pictures",
                                                                         "music", "movies"):
        try:
            inside = folder_of(said_in.group("f"))
        except Exception:
            inside = None
        if inside:
            # "open the readme in website", "open the readme in my thesis folder": a file in that known folder (the
            # folder's name is where it is, not a word of the file's name)
            low = low[:said_in.start()].strip()
            if not low or re.search(r"\b(?:folder|directory|terminal|tab|app|window)\b", low):
                return None
    filey = re.search(r"\s(?:file|document|doc)$", low)    # "my notes file": a file, not the Notes app
    if low in {x.lower() for x in not_files} or re.search(r"\b(?:and|then|tab|tabs|app|website|site|page|terminal|"
                                                          r"window" + ("" if filey else r"|note|notes|email|mail") +
                                                          r")\b(?!\.\w)", low) or \
            re.search(r"\b(?:folder|directory)$", low):
        return None
    if re.search(r"\b(?:https?|www)\b|\.(?:com|org|net|io|ai|dev|app|edu|gov)\b|/", low):
        return None
    loc = re.search(r"\s+(?:in|on|from|inside|under)\s+(?:my|the)\s+(?P<l>downloads|desktop|documents|pictures|music|movies)"
                    r"(?:\s+folder)?$", low)
    where = None
    if loc:
        # "open the pdf in my downloads": Downloads is where it is, not a word of its name
        where = loc.group("l").title()
        low = low[:loc.start()].strip()
    words = re.findall(r"[a-z0-9]+(?:[._-][a-z0-9]+)*", low)
    named = any(looks_like_file(w) for w in words)
    exts: tuple = ()
    stems = []
    for w in words:
        if w in KINDS:
            exts = KINDS[w]
        elif w not in _FILLER:
            stems.append(w[:-1] if w.endswith("s") and len(w) > 4 and not looks_like_file(w) else w)
    if not stems and not (where and exts):
        return None
    if not named and not exts and len(stems) > 4:
        return None
    try:
        if stems:
            q = next(w for w in reversed(words) if looks_like_file(w)).rsplit(".", 1)[0] if named else \
                max((s.split(".")[0] for s in stems), key=len)
            pool = list(find(q))
        else:
            pool = [p for e in exts for p in find("." + e)]    # "the pdf in my downloads": every pdf there
    except Exception:
        return None
    if where:
        pool = [p for p in pool if os.path.dirname(p.rstrip("/")).endswith("/" + where)]
    if inside:
        top = inside.rstrip("/")
        pool = [p for p in pool if p.startswith(top + "/")]
        direct = [p for p in pool if os.path.dirname(p.rstrip("/")) == top]
        pool = direct or pool       # the one right in that folder before one deeper inside it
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
                        r"show(?:\s+me)?|switch\s+to|navigate\s+to)\s+(?:the\s+|my\s+)?(?P<a>[\w .-]+?)|(?:(?:go|navigate|switch)\s+to|(?:show|open|pull\s+up)(?:\s+me)?)"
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
    home = re.match(r"^(?:(?:please|can you|could you|uh|um|so|hey|just|and|then|now)[\s,]+)*(?:open|show(?:\s+me)?|pull\s+up|bring\s+up|"
                    r"go\s+to|take\s+me\s+to)\s+(?:my|the)\s+(?P<n>documents|downloads|desktop|pictures)(?:\s+in\s+(?:the\s+)?finder)?"
                    r"(?:\s+(?:for\s+me|please))?[.!?]*$", (text or "").strip(), re.I)
    if home and files is not None:
        # "open my documents": that folder of the home folder, in Finder (no "folder" said)
        whole = files.folder(home.group("n"))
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


# "open a terminal for recipes", "can you open a terminal in the taxes folder", "terminal for taxes please": a terminal
# whose folder is the one of that name (never a command called that)
_TERMINAL_IN = re.compile(r"^(?:(?:please|can you|could you|would you|uh|um|so|hey|just|like|ok(?:ay)?)[\s,]+)*"
                          r"(?:(?:open|launch|start|pop\s+open|bring\s+up|pull\s+up|get\s+me|give\s+me|i\s+need|i\s+want)"
                          r"(?:\s+up)?\s+)?(?:(?:a|an|the|another|one\s+more)\s+)?(?:new\s+)?(?:terminal|shell)"
                          r"(?:\s+(?:window|tab|session))?\s+(?:in|for|at|inside|into)\s+(?:the\s+|my\s+|our\s+)?"
                          r"(?P<name>[\w.-]+(?:\s+[\w.-]+){0,2}?)(?:\s+(?:folder|directory|project|repo))?"
                          r"(?:\s+(?:for\s+me|please))?[.!?]*$", re.I)


def terminal_folder_steps(text: str, files) -> list[Action] | None:
    """A new terminal in the one folder called what was said ("open a terminal for recipes" with ~/Documents/recipes).
    None when the words aren't that or no single folder has that name (the planners take it; the word is never run)."""
    m = _TERMINAL_IN.match((text or "").strip())
    if not m or files is None:
        return None
    name = m.group("name").strip()
    if re.search(r"\b(?:and|then|run|type|with)\b", name, re.I) or name.lower() in ("it", "there", "here", "this", "that"):
        return None
    whole = files.folder(name)
    if not whole:
        try:
            pool = list(files.find(name)) if files.find else []
        except Exception:
            return None
        hits = sorted({p.rstrip("/") for p in pool if _tok(os.path.basename(p.rstrip("/"))) == _tok(name)
                       and not looks_like_file(p)})
        if len(hits) != 1:
            return None
        whole = hits[0]
    return [Action("new_terminal", {"cwd": whole}, why=(text or "").strip())]
