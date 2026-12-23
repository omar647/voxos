"""Files moved, renamed, copied, deleted, created and added to, said the way people say them (any planner), done as
one shell command the policy classifies like any other (rm is confirmed):

  "delete old_invoice.pdf from my downloads", "nuke chapter2_old.md in my thesis folder"   -> rm that file
  "delete the screenshots on my desktop", "clear out all the .dmg installers in my downloads folder",
  "delete the installer dmg in my downloads" (the one .dmg there)                          -> rm those files
  "rename todo.txt on the desktop to todo-list.txt"                                         -> mv, same folder
  "move invoice.pdf from downloads to documents", "copy readme.md from voxos to the desktop" -> mv / cp into it
  "back up essay.md as essay-backup.md in the same folder"                                  -> cp beside it
  "add a line 'walk the dog' to todo.txt on my desktop", "append alias gs='git status' to my .zshrc"  -> >>
  "make an empty file called a.txt in downloads", "create notes.txt on the desktop"         -> touch
  "make a folder called old on the desktop, move notes.txt and list.txt into it"            -> mkdir, then mv

A file is one that exists, found by its name in the folder said (or, with no folder, the one file of that name);
a folder is a known one said by its whole name, or the desktop / documents / downloads / home. Anything that
doesn't resolve to exactly that is None, and the planners take it.
"""

from __future__ import annotations

import posixpath
import re
import shlex
from typing import Callable, Iterable

from voxos.agent.terminal import known_folder
from voxos.core.types import Action

_LEAD = re.compile(r"^(?:(?:please|can you|could you|uh|um|so|ok(?:ay)?|hey|just|go ahead and|now)[\s,]+)+", re.I)
_TRAIL = re.compile(r"(?:\s*,?\s*(?:i\s+don'?t\s+need\s+(?:it|them)(?:\s+anymore)?|please|thanks|for\s+me|"
                    r"but\s+leave\s+everything\s+else(?:\s+alone)?))+\s*[.!]*$", re.I)
_HOME_DIRS = {"desktop": "~/Desktop", "documents": "~/Documents", "docs": "~/Documents", "downloads": "~/Downloads",
              "home": "~", "home folder": "~", "pictures": "~/Pictures", "music": "~/Music", "movies": "~/Movies"}
_FILE = r"(?P<{n}>[\w./~-]*\.[a-z0-9]{{1,5}}|\.[\w.-]+)"
_IN = r"(?:\s+(?:in|on|from|inside|at)\s+(?P<{n}>(?:my\s+|the\s+|our\s+)?[\w .~-]+?))?"


class Files:
    """What the steps need from the machine: a folder from the words, and the files in it."""

    def __init__(self, folders: Iterable[str], resolve_dir: Callable[[str], str] | None,
                 find: Callable[[str], Iterable[str]] | None, exists: Callable[[str], bool] | None,
                 here: str | None = None):
        self.folders, self.resolve_dir, self.find, self.exists = list(folders or []), resolve_dir, find, exists
        self.here = here            # the folder the conversation is in ("there", "in it"), when one is known

    def folder(self, phrase: str | None) -> str | None:
        if not phrase:
            return None
        if re.fullmatch(r"\s*(?:in\s+)?(?:there|that\s+folder|the\s+same\s+folder)\s*", phrase, re.I):
            return self.here
        if phrase.strip().startswith("/") and self._there(phrase.strip().rstrip("/") or "/") and \
                not re.search(r"\.[A-Za-z0-9]{1,5}$", phrase.strip().rstrip("/")):
            return phrase.strip().rstrip("/") or "/"        # a folder the conversation named in full (a follow-up)
        p = re.sub(r"^(?:my|the|our)\s+", "", phrase.strip().lower())
        p = re.sub(r"\s+(?:folder|directory|dir)$", "", p)
        if p in _HOME_DIRS and self.resolve_dir:
            try:
                return self.resolve_dir(_HOME_DIRS[p])
            except Exception:
                return None
        return known_folder(phrase, self.folders)

    def files_in(self, folder: str, query: str) -> list[str]:
        try:
            pool = list(self.find(query)) if self.find else []
        except Exception:
            return []
        return sorted(p for p in pool if posixpath.dirname(p) == folder.rstrip("/"))

    def one(self, name: str, folder: str | None) -> str | None:
        """The file called name: in folder, or (no folder said) the one file of that name anywhere."""
        if name.startswith("/"):
            return name if self._there(name) else None           # "it": the file just made / moved
        if folder:
            p = posixpath.join(folder, name)
            if self._there(p):
                return p
            same = [f for f in self.files_in(folder, name) if posixpath.basename(f).lower() == name.lower()]
            return same[0] if len(same) == 1 else None             # "readme.md" for README.md
        if name.startswith(".") and self.resolve_dir:           # "my .zshrc": a dotfile in the home folder
            try:
                p = posixpath.join(self.resolve_dir("~"), name)
            except Exception:
                return None
            return p if self._there(p) else None
        try:
            hits = [p for p in (self.find(name) if self.find else []) if posixpath.basename(p) == name]
        except Exception:
            return None
        return hits[0] if len(hits) == 1 else None

    def _there(self, p: str) -> bool:
        try:
            return bool(self.exists(p)) if self.exists else False
        except Exception:
            return False


def _q(p: str) -> str:
    return shlex.quote(p)


def _clean(text: str) -> str:
    t = _LEAD.sub("", (text or "").strip()).strip()
    return _TRAIL.sub("", t).strip(" ,.!")


_DELETE = re.compile(r"^(?:delete|remove|nuke|trash|erase|get\s+rid\s+of|clear\s+out|clean\s+out|throw\s+away|bin)\s+"
                     r"(?P<what>.+?)\s+(?:in|on|from|inside)\s+(?P<where>(?:my\s+|the\s+|our\s+)?[\w .~-]+?)$", re.I)
_KIND = {"screenshot": ("screenshot", None), "dmg": (".dmg", ".dmg"), "installer": (".dmg", ".dmg"),
         "log": (".log", ".log"), "zip": (".zip", ".zip"), "pdf": (".pdf", ".pdf"), "tmp": (".tmp", ".tmp")}


_DELETE_DIR = re.compile(r"^(?:delete|remove|nuke|trash|erase|get\s+rid\s+of|rm\s+-(?:rf|fr|r)|rm)\s+"
                         r"(?:the\s+(?:whole\s+|entire\s+)?|my\s+(?:whole\s+|entire\s+)?|our\s+)?"
                         r"(?P<f>[\w .~-]+?)\s+(?:folder|directory|project|repo)$", re.I)


# "delete the node_modules folder in website": a folder inside a known one, by its name (it must be there)
_DELETE_SUBDIR = re.compile(r"^(?:delete|remove|nuke|trash|erase|get\s+rid\s+of|rm\s+-(?:rf|fr|r))\s+(?:the\s+|my\s+|that\s+)?"
                            r"(?P<d>[\w.-]+)\s+(?:folder|directory|dir)\s+(?:in|inside|from|under|out\s+of)\s+"
                            r"(?P<where>(?:my\s+|the\s+|our\s+)?[\w .~-]+?)$", re.I)
# "delete everything in my downloads folder": what is in that folder, all of it (the folder itself stays)
_DELETE_ALL_IN = re.compile(r"^(?:delete|remove|trash|erase|wipe|nuke|clear\s+out|clean\s+out|get\s+rid\s+of)\s+"
                            r"(?:everything|all\s+(?:of\s+)?(?:the\s+)?(?:files|stuff|contents)|all\s+of\s+it|"
                            r"the\s+(?:whole\s+|entire\s+)?contents(?:\s+of)?)\s+(?:that'?s\s+)?(?:in|from|inside|of)?\s*"
                            r"(?P<where>(?:my\s+|the\s+|our\s+)?[\w .~-]+?)$", re.I)


class Which(list):
    """No steps yet: several files fit what was said ("delete the screenshot" with two there). The agent asks which
    one (options), then runs build(path) for the one picked."""

    def __init__(self, options: list[str], build):
        super().__init__()
        self.options, self.build = list(options), build


def _delete(t: str, fs: Files, why: str) -> list[Action] | None:
    d = _DELETE_DIR.match(t)
    if d:
        # "rm -rf my thesis folder", "delete the website project": that folder, recursively (confirmed; the home
        # folder and the disk are refused by the policy)
        folder = fs.folder(d.group("f"))
        if folder:
            return [Action("run_shell", {"command": f"rm -rf {_q(folder)}"}, why=why)]
    d = _DELETE_SUBDIR.match(t)
    if d and not re.fullmatch(r"(?:the|my|a|this|that|whole|entire)", d.group("d"), re.I):
        parent = fs.folder(d.group("where"))
        sub = posixpath.join(parent, d.group("d")) if parent else None
        if sub and fs._there(sub):
            return [Action("run_shell", {"command": f"rm -rf {_q(sub)}", "cwd": parent}, why=why)]
        return None
    d = _DELETE_ALL_IN.match(t)
    if d:
        folder = fs.folder(d.group("where"))
        if folder:
            # the folder's files and folders (a glob: confirmed as rm is; the folder itself is kept)
            return [Action("run_shell", {"command": f"rm -rf {_q(folder)}/*", "cwd": folder}, why=why)]
        return None
    if re.match(r"^(?:delete|remove|trash|erase|get\s+rid\s+of|bin)\s+(?:the\s+|my\s+|all\s+(?:of\s+)?(?:the\s+|my\s+)?)?"
                r"screenshots?$", t, re.I):
        t = f"{t} on my desktop"     # "delete the screenshot": where the Mac saves them (two there: which one is asked)
    m = _DELETE.match(t)
    if not m:
        return None
    folder = fs.folder(m.group("where"))
    if not folder:
        return None
    what = m.group("what").strip()
    named = re.fullmatch(r"(?:the\s+|my\s+)?" + _FILE.format(n="f"), what, re.I)
    if named:
        p = fs.one(named.group("f"), folder)
        paths = [p] if p else []
    else:
        w = re.sub(r"^(?:all\s+(?:of\s+)?(?:the\s+|my\s+)?|every\s+|each\s+|the\s+|my\s+|any\s+)", "", what.lower())
        many = bool(re.match(r"^(?:all|every|each|any)\b", what.lower())) or bool(re.search(r"s$", w))
        words = re.findall(r"[a-z0-9]+", w)
        kinds = [_KIND[x.rstrip("s")] for x in words if x.rstrip("s") in _KIND]
        if not kinds or any(x.rstrip("s") not in _KIND and x not in ("file", "files", "installer", "installers")
                            for x in words):
            return None
        query, ext = kinds[0]
        paths = [p for p in fs.files_in(folder, query) if not ext or p.lower().endswith(ext)]
        if not many and 2 <= len(paths) <= 5:
            # "the installer dmg" with two dmgs there: the agent asks which one (never picks one to delete)
            return Which(paths, lambda p: [Action("run_shell", {"command": "rm " + _q(p), "cwd": folder}, why=why)])
        if not many and len(paths) != 1:
            return None
    if not paths:
        return None
    return [Action("run_shell", {"command": "rm " + " ".join(_q(p) for p in paths), "cwd": folder}, why=why)]


_RENAME = re.compile(r"^rename\s+(?:the\s+file\s+)?" + _FILE.format(n="f") + _IN.format(n="where") +
                     r"\s+(?:to|as)\s+" + _FILE.format(n="g") + r"(?P<tail>\s+and\s+(?:then\s+)?open\s+it(?:\s+in\s+finder)?)?$",
                     re.I)
_MOVE = re.compile(r"^(?P<verb>move|copy|cp|mv)\s+(?:the\s+file\s+)?" + _FILE.format(n="f") +
                   r"(?:\s+(?:from|in|on|out\s+of)\s+(?P<src>(?:my\s+|the\s+)?[\w .~-]+?))?\s+(?:to|into|onto|over\s+to)\s+"
                   r"(?P<dst>(?:my\s+|the\s+)?[\w .~-]+?)(?P<tail>\s+and\s+(?:then\s+)?open\s+it)?$", re.I)
_BACKUP = re.compile(r"^(?:back\s+up|make\s+a\s+(?:copy|backup)\s+of|duplicate|copy)\s+" + _FILE.format(n="f") +
                     _IN.format(n="where") + r"\s+(?:as|to|called|named)\s+" + _FILE.format(n="g") +
                     r"(?:\s+in\s+the\s+same\s+(?:folder|place|directory))?$", re.I)
_APPEND = re.compile(r"^(?:add|append|put|write)\s+(?:(?:a|the|this)\s+(?:new\s+)?line\s+(?:saying\s+|that\s+says\s+)?)?"
                     r"(?P<x>'[^']+'|\"[^\"]+\"|.+?)\s+(?:to|at\s+the\s+end\s+of|onto|into)\s+(?:the\s+end\s+of\s+)?"
                     r"(?:my\s+|the\s+)?" + _FILE.format(n="f") + _IN.format(n="where") + r"$", re.I)
# "add the line buy milk to my list", "a new line saying done": the words of the line, not the words naming it
_LINE_LEAD = re.compile(r"^(?:a|the|this)\s+(?:new\s+)?line\s+(?:saying\s+|that\s+says\s+|reading\s+)?(?=\S)", re.I)


def line_words(x: str) -> str:
    """What to add when it was said as a line: 'the line hello' -> 'hello'."""
    return _LINE_LEAD.sub("", x or "", count=1)


_CREATE = re.compile(r"^(?:make|create|touch|add)\s+(?:an?\s+)?(?:new\s+)?(?:empty\s+|blank\s+)?(?:file\s+)?(?:called\s+|named\s+)?"
                     + _FILE.format(n="f") + r"\s+(?:in|on|inside)\s+(?P<where>(?:my\s+|the\s+)?[\w .~-]+?)$", re.I)
_MKDIR_MOVE = re.compile(r"^(?:make|create)\s+(?:a\s+)?(?:new\s+)?folder\s+(?:called|named)\s+(?P<d>[\w.-]+)\s+"
                         r"(?:in|on)\s+(?P<where>(?:my\s+|the\s+)?[\w .~-]+?)\s*,?\s*(?:and\s+(?:then\s+)?)?move\s+"
                         r"(?P<files>.+?)\s+(?:in)?to\s+it$", re.I)

# "make a new folder called 2026 taxes in documents and move w2.pdf from downloads there": the files from that other
# folder moved into the new one
_MKDIR_MOVE_FROM = re.compile(r"^(?:make|create)\s+(?:a\s+)?(?:new\s+)?folder\s+(?:called|named)\s+(?P<d>[\w.' -]+?)\s+"
                              r"(?:in|on|inside)\s+(?P<where>(?:my\s+|the\s+)?[\w.~-]+)\s*,?\s*(?:and\s+(?:then\s+)?)?"
                              r"(?:move|put|drag|stick)\s+(?P<files>.+?)\s+(?:from|in|out\s+of)\s+"
                              r"(?P<src>(?:my\s+|the\s+)?[\w.~-]+)\s+(?:there|in\s+there|in(?:to)?\s+it|to\s+it|"
                              r"in(?:to)?\s+the\s+new\s+(?:folder|one))$", re.I)
# "in website make a folder called assets and create logo.svg inside it": the folder, then the empty file in it
_MKDIR_TOUCH = re.compile(r"^(?:in\s+(?P<w0>(?:my\s+|the\s+)?[\w.~-]+)(?:\s+folder)?\s*,?\s+)?(?:make|create)\s+(?:a\s+)?"
                          r"(?:new\s+)?folder\s+(?:called|named)\s+(?P<d>[\w.-]+)(?:\s+(?:in|inside)\s+"
                          r"(?P<w1>(?:my\s+|the\s+)?[\w.~-]+)(?:\s+folder)?)?\s*,?\s+(?:and\s+(?:then\s+)?)?"
                          r"(?:create|make|add|touch|put)\s+(?:an?\s+)?(?:(?:new\s+|empty\s+)?file\s+(?:called\s+|named\s+)?)?"
                          r"(?P<f>[\w-]+\.[a-z0-9]{1,5})\s+(?:inside(?:\s+(?:it|of\s+it|there))?|in\s+(?:it|there)|"
                          r"in\s+the\s+new\s+folder)$", re.I)

# "make a new folder on the desktop called receipts", "create a folder named taxes 2026 in my documents"
_MKDIR = re.compile(r"^(?:make|create|add)\s+(?:a\s+|an\s+)?(?:new\s+)?(?:empty\s+)?folder\s+(?:(?:called|named)\s+"
                    r"(?P<d1>[\w.' -]+?)\s+(?:in|on|inside)\s+(?P<w1>(?:my\s+|the\s+)?[\w.~-]+(?:\s+folder)?)|(?:in|on|inside)\s+"
                    r"(?P<w2>(?:my\s+|the\s+)?[\w.~-]+(?:\s+folder)?)\s+(?:called|named)\s+(?P<d2>[\w.' -]+?))$", re.I)
# "duplicate report.pdf on my desktop": a copy beside it, named the way Finder names one ("report copy.pdf")
_DUPLICATE = re.compile(r"^(?:duplicate|make\s+a\s+(?:copy|duplicate)\s+of)\s+(?:the\s+file\s+)?" + _FILE.format(n="f") +
                        _IN.format(n="where") + r"$", re.I)
# "put budget.xlsx on the desktop in the trash", "move old.zip to the trash", "throw x.pdf in the bin"
_TO_TRASH = re.compile(r"^(?:put|move|throw|drag|send|chuck)\s+(?:the\s+file\s+)?" + _FILE.format(n="f") + _IN.format(n="where") +
                       r"\s+(?:in|into|to)\s+(?:the\s+)?(?:trash|bin|rubbish\s+bin)(?:\s+can)?$", re.I)

# "show report.pdf in finder", "reveal budget.xlsx in finder", "where is notes.txt? show it in finder": its folder in
# Finder with it selected (open -R); "get info on report.pdf": that, then Finder's Get Info (Cmd+I)
_REVEAL = re.compile(r"^(?:show|reveal|find|locate|highlight|select)\s+(?:me\s+)?(?:the\s+file\s+)?" + _FILE.format(n="f") +
                     _IN.format(n="where") + r"\s+in\s+(?:the\s+)?finder$", re.I)
_INFO = re.compile(r"^(?:get|show(?:\s+me)?|open)\s+(?:the\s+)?info(?:rmation)?\s+(?:on|for|about|of)\s+(?:the\s+file\s+)?" +
                   _FILE.format(n="f") + _IN.format(n="where") + r"(?:\s+in\s+(?:the\s+)?finder)?$", re.I)

# a folder named by its full path (a follow-up made it explicit): "rename /Users/me/Desktop/receipts to bills",
# "delete the folder /Users/me/Desktop/receipts"
_RENAME_DIR = re.compile(r"^rename\s+(?:the\s+folder\s+)?(?P<p>/[^\0]+?)\s+(?:to|as)\s+(?P<g>[\w.' -]+)$", re.I)
_DELETE_ABS = re.compile(r"^(?:delete|remove|trash|get\s+rid\s+of)\s+the\s+folder\s+(?P<p>/[^\0]+?)$", re.I)


# "read me todo.txt in documents", "what does receta.txt say", "what's in meeting.txt on my desktop", "show me the
# last lines of server.log": the file printed (cat / head / tail), and the reply says what it says. "what files are on
# my desktop", "what's in my downloads": the folder listed. Reading only: what the file says is never done.
_READ = re.compile(
    r"^(?:(?:read(?!\s+me\s+the\s+(?:last|first|top|bottom|end)\b)(?:\s+me|\s+out)?(?:\s+what(?:'s|\s+is|s)\s+in)?|"
    r"tell\s+me\s+what(?:'s|\s+is|s)\s+in|"
    r"tell\s+me\s+what(?=\s+(?:the\s+|my\s+)?[\w.-]+\.[a-z0-9]{1,5}\b.*\b(?:says?|said)\s*[?.!]*$)|"
    r"what(?:'s|\s+is)\s+in(?:side)?|whats\s+in(?:side)?|what\s+does|what\s+do|"
    r"show\s+me\s+(?:the\s+)?(?:contents?\s+of|what(?:'s|\s+is|s)\s+in)|(?=show\s+me\s+(?:the\s+|my\s+)?(?:readme|"
    r"[\w.-]+\.(?:txt|md|log|json|csv|ya?ml|toml|ini|cfg|conf)\b))show\s+me)|"
    r"(?:(?:show|read|tell|give)\s+me|what(?:'s|\s+is|\s+are))\s+the\s+(?P<end>last|first|top|bottom|end)"
    r"(?:\s+(?P<k>few|\d+|one|two|three|four|five|six|seven|eight|nine|ten|twenty))?(?:\s+lines?)?\s+(?:of|in))\s+"
    r"(?P<what>.+?)(?:\s+(?:in|on|from|inside)\s+(?P<where>(?:my\s+|the\s+|our\s+)?[\w .~-]+?))?"
    r"(?:\s+(?:say|says|said))?(?:\s+(?:to|for)\s+me|\s+out(?:\s+loud)?|\s+aloud)?\s*[?.!]*$", re.I)
# "if there's a file called list.md in my documents, read it to me", "if notes.txt exists on my desktop, show it to
# me": that file read when it is there; when it isn't, the reply says so (and nothing else is done)
_IF_FILE = re.compile(
    r"^(?:if|when|in\s+case)\s+(?:there(?:'s|\s+is|s)\s+(?:a|an|any)\s+(?:file\s+)?(?:called\s+|named\s+)?"
    + _FILE.format(n="f") + r"|(?:the\s+file\s+)?" + _FILE.format(n="f2") + r"\s+(?:exists|is\s+there))"
    + _IN.format(n="where") + r"(?:\s+(?:exists|is\s+there))?\s*,?\s*(?:then\s+)?"
    r"(?:read|show|print|open\s+and\s+read|tell\s+me\s+what)\s+(?:me\s+)?(?:it|that(?:\s+file)?|the\s+file)"
    r"(?:\s+says)?(?:\s+(?:to|for)\s+me|\s+out(?:\s+loud)?|\s+aloud)?\s*[?.!]*$", re.I)
_LIST_DIR = re.compile(
    r"^(?:(?:what|which)\s+files\s+(?:are|do\s+i\s+have|have\s+i\s+got)\s+|(?:list|show\s+me|name|tell\s+me)\s+(?:all\s+)?"
    r"(?:the\s+|my\s+)?files\s+(?:(?:i'?ve\s+got|i\s+have|i\s+got|that\s+are|there\s+are|sitting)\s+)?|"
    r"what(?:'s|\s+is)\s+|whats\s+)(?:in|on|inside)\s+"
    r"(?P<where>/[\w ./~-]+?|(?:my\s+|the\s+|our\s+)?[\w .~-]+?)\s*[?.!]*$", re.I)
# "check what's in my downloads folder", "list my downloads", "see what's on my desktop": the folder listed too
# "... and then list what's left there", "show me what's still in my downloads": the folder listed after a change
_LIST_DIR2 = re.compile(
    r"^(?:(?:(?:list|show\s+me|tell\s+me|check|see)\s+)?what(?:'s|\s+is|s)\s+(?:left|still|remaining)\s+"
    r"(?:(?:in|on|inside)\s+)?(?=\S)|"
    r"(?:check|see|look\s+at|find\s+out|tell\s+me)\s+what(?:'s|\s+is|s)\s+(?:in|on|inside)\s+|"
    r"(?:list|show\s+me)\s+(?:what(?:'s|\s+is)\s+in\s+|the\s+contents\s+of\s+)?)"
    r"(?P<where>(?:my\s+|the\s+|our\s+)?[\w .~-]+?)\s*[?.!]*$", re.I)
# "count the lines in chores.txt in my documents", "how many TODOs are in voxos/main.py", "count the words in x.md"
_COUNT = re.compile(
    r"^(?:count|tell\s+me|find\s+out|check)?\s*(?:how\s+many\s+|the\s+number\s+of\s+|the\s+)?(?P<what>[\w-]+?)s?\s+"
    r"(?:are\s+there\s+|there\s+are\s+)?(?:in|of)\s+(?:the\s+file\s+)?(?P<f>[\w./~-]*\.[a-z0-9]{1,5})"
    r"(?:\s+(?:in|on|from|inside)\s+(?P<where>(?:my\s+|the\s+|our\s+)?[\w .~-]+?))?(?:\s+(?:are\s+there|has))?\s*[?.!]*$",
    re.I)
# "which git branch the voxos project is on", "the current branch in website", "what branch is dotfiles on"
_BRANCH = re.compile(
    r"^(?:(?:check|find\s+out|tell\s+me|see|show\s+me|get)\s+)?(?:which|what)\s+(?:git\s+)?branch\s+(?:is\s+)?"
    r"(?P<p>(?:the\s+|my\s+)?[\w .-]+?)(?:\s+(?:project|repo|folder))?\s+(?:is\s+)?(?:on|in|at|using)\s*[?.!]*$|"
    r"^(?:(?:check|find\s+out|tell\s+me|see|show\s+me|get)\s+)?(?:the\s+)?(?:current\s+)?(?:git\s+)?branch\s+(?:of|in|for)\s+"
    r"(?P<p2>(?:the\s+|my\s+)?[\w .-]+?)(?:\s+(?:project|repo|folder))?\s*[?.!]*$", re.I)
# "how much is the invoice in my documents", "what's the total on the receipt on my desktop": a question about what a
# document there says; the one text file named so in that folder is read (cat) and the reply says what it says
_ASK_DOC = re.compile(
    r"^(?:how\s+much\s+(?:is|was|does|do|did)|what(?:'s|\s+is|s|\s+was)\s+the\s+(?:total|amount(?:\s+due)?|balance|price|"
    r"cost|due\s+date|date|deadline|sum)\s+(?:on|of|for|in))\s+(?:the\s+|my\s+|that\s+)(?P<doc>[\w-]+)\s+(?:in|on|from|inside)\s+"
    r"(?P<where>(?:my\s+|the\s+|our\s+)?[\w.~-]+(?:\s+folder)?)(?:\s+(?:for|cost|come\s+to|say|says|add\s+up\s+to))?"
    r"\s*[?.!]*$", re.I)
# "count the files in my downloads", "how many files are on my desktop": the folder's entries counted
_COUNT_DIR = re.compile(
    r"^(?:(?:count|tell\s+me|find\s+out|check)\s+)?(?:how\s+many\s+|the\s+number\s+of\s+|up\s+)?(?:the\s+)?"
    r"(?:files|items|things)\s+(?:are\s+there\s+|there\s+are\s+|i\s+have\s+|have\s+i\s+got\s+|i'?ve\s+got\s+|"
    r"do\s+i\s+have\s+|are\s+)?(?:in|on|inside)\s+"
    r"(?P<where>(?:my\s+|the\s+|our\s+)?[\w .~-]+?)(?:\s+folder)?\s*[?.!]*$", re.I)
_READ_FILLER = {"my", "the", "a", "an", "file", "list", "document", "doc", "text", "txt", "contents", "content", "of",
                "that", "this", "me"}


def _file_by_words(what: str, folder: str | None, fs: Files) -> str | None:
    """'todo list' -> the one todo.* file in the folder (or anywhere, with no folder), or None."""
    words = [w for w in re.findall(r"[a-z0-9]+", what.lower()) if w not in _READ_FILLER]
    if not words or len(words) > 3 or not fs.find:
        return None
    try:
        pool = list(fs.find(max(words, key=len)))
    except Exception:
        return None
    hits = [p for p in pool if "." in posixpath.basename(p).lstrip(".") and
            (folder is None or posixpath.dirname(p) == folder.rstrip("/")) and
            all(w in re.sub(r"[^a-z0-9]", "", posixpath.basename(p).lower()) for w in words)]
    return hits[0] if len(hits) == 1 else None


def read_steps(text: str, fs: Files) -> list[Action] | None:
    t = _clean(text)
    why = (text or "").strip()
    m = _IF_FILE.match(t)
    if m:
        f, where = m.group("f") or m.group("f2"), m.group("where")
        got = read_steps(f"read {f}" + (f" in {where}" if where else ""), fs)
        return [Action(a.tool, a.args, why=why) for a in got] if got else \
            [Action("find_files", {"query": posixpath.basename(f)}, why=why)]
    m = _LIST_DIR.match(t) or _LIST_DIR2.match(t)
    if m and re.match(r"^show\s+me\s+(?!what|the\s+contents)", t, re.I) and \
            re.search(r"\b(?:folder|directory)$", m.group("where").strip(), re.I):
        m = None        # "show me the thesis folder": the folder shown in Finder (files.folder_open_steps), as "open"
    if m:
        folder = fs.folder(m.group("where"))
        if folder:
            return [Action("run_shell", {"command": f"ls {_q(folder)}"}, why=why)]
    m = _ASK_DOC.match(t)
    if m:
        folder = fs.folder(m.group("where"))
        doc = m.group("doc").lower()
        hits = [p for p in fs.files_in(folder, doc) if re.search(r"\.(?:txt|md|csv|log|json)$", p, re.I)] if folder else []
        if len(hits) == 1:
            return [Action("run_shell", {"command": f"cat {_q(hits[0])}"}, why=why)]
    m = _BRANCH.match(t)
    if m:
        folder = fs.folder(re.sub(r"\s+(?:project|repo)$", "", (m.group("p") or m.group("p2")).strip(), flags=re.I))
        if folder:
            return [Action("run_shell", {"command": "git rev-parse --abbrev-ref HEAD", "cwd": folder}, why=why)]
    m = _COUNT_DIR.match(t)
    if m and re.match(r"^(?:count|how\s+many|tell\s+me\s+how|find\s+out\s+how|check\s+how|the\s+number)", t, re.I):
        folder = fs.folder(m.group("where"))
        if folder and re.search(r"\bfiles\b", t, re.I):
            # "count the files in my documents": the files there, not its folders too (worker 53: `ls | wc -l`
            # counted the thesis folder as a file)
            return [Action("run_shell", {"command": f"find {_q(folder)} -maxdepth 1 -type f | wc -l"}, why=why)]
        if folder:
            return [Action("run_shell", {"command": f"ls {_q(folder)} | wc -l"}, why=why)]
    t = re.sub(r"^(?P<a>(?:tell\s+me\s+|find\s+out\s+)?how\s+many\s+(?:lines|words|characters|chars|rows))\s+(?:does|do)\s+"
               r"(?:the\s+file\s+)?(?P<f>[\w./~-]*\.[a-z0-9]{1,5})(?P<w>\s+(?:in|on|from|inside)\s+[\w .~-]+?)?\s+"
               r"(?:have|has|contain|got)\s*[?.!]*$", r"\g<a> in \g<f>\g<w>", t, flags=re.I)
    m = _COUNT.match(t)
    if m and re.match(r"^(?:count|how\s+many|tell\s+me\s+how|find\s+out\s+how|check\s+how|the\s+number)", t, re.I):
        where = m.group("where")
        folder = fs.folder(where) if where else None
        if where and not folder:
            return None
        path = fs.one(m.group("f"), folder)
        if path is None and "/" in m.group("f"):
            # "voxos/main.py": a known folder, then the file in it
            head, _, name = m.group("f").rpartition("/")
            base = fs.folder(head)
            path = fs.one(name, base) if base else None
        if not path:
            return None
        what = m.group("what").lower()
        if what in ("line", "row"):
            cmd = f"grep -c '' {_q(path)}"     # every line, the last one too when it has no newline (wc -l skips it)
        elif what == "word":
            cmd = f"wc -w < {_q(path)}"
        elif what in ("character", "char", "letter"):
            cmd = f"wc -m < {_q(path)}"
        else:
            cmd = f"grep -c {_q(m.group('what'))} {_q(path)}"
        return [Action("run_shell", {"command": cmd}, why=why)]
    m = _READ.match(t)
    if not m:
        return None
    what = m.group("what").strip()
    where = m.group("where")
    if re.search(r"\b(?:and|then|also)\b|[,;]", what + " " + (where or ""), re.I):
        return None                     # "read x.txt and set the volume to 30": a chain, done part by part
    folder = fs.folder(where) if where else None
    if not where:
        whole = fs.folder(what)
        if whole and not m.group("end"):
            return [Action("run_shell", {"command": f"ls {_q(whole)}"}, why=why)]   # "what's in my downloads"
    named = re.fullmatch(r"(?:the\s+|my\s+)?" + _FILE.format(n="f"), what, re.I)
    if named:
        path = fs.one(named.group("f"), folder) if folder or not where else None
        if path is None and where and not folder:
            # "server.log in my api folder": a folder that isn't a known one; the one file of that name whose path
            # has the folder's words
            path = fs.one(named.group("f"), None)
            words = [w for w in re.findall(r"[a-z0-9]+", where.lower()) if w not in ("my", "the", "our", "folder",
                                                                                     "directory", "project", "repo")]
            if path and not all(w in path.lower() for w in words):
                path = None
        if path is None and folder and "/" not in named.group("f"):
            # "read config.json in my website project" and it isn't there: read where it was said to be, and the
            # failure says so ("No such file"), instead of something else being done
            path = posixpath.join(folder, named.group("f"))
    else:
        if where and not folder:
            return None
        path = _file_by_words(what, folder, fs)
        if path is None and folder:
            # "read the packing list in my documents" when it is on the desktop: the one file of those words
            # anywhere is read (its name and what it says are in the reply), not a guess made somewhere else
            path = _file_by_words(what, None, fs)
    if not path:
        return None
    end = (m.group("end") or "").lower()
    k = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
         "twenty": 20, "few": 5}.get((m.group("k") or "").lower()) or (int(m.group("k")) if (m.group("k") or "").isdigit()
                                                                        else 10)
    # "show me the first two lines of names.csv": that many
    cmd = f"tail -n {k}" if end in ("last", "bottom", "end") else f"head -n {k}" if end in ("first", "top") else "cat"
    return [Action("run_shell", {"command": f"{cmd} {_q(path)}"}, why=why)]


_HISTORY = re.compile(r"^(?:delete|clear|erase|wipe|remove|clean)\s+(?:out\s+)?(?:all\s+)?(?:of\s+)?(?:my|the)\s+"
                      r"(?:(?P<sh>zsh|bash|shell|terminal|command(?:\s+line)?)\s+)history(?:\s+file)?[.!]*$", re.I)


def looks_like_dir_name_with_slash(name: str) -> bool:
    return "/" in name


# "move them into it", "put invoice.pdf from downloads in there", "copy those files to the new folder": right after a
# folder was made, into that folder; "them" / "those" are the files found or listed last
_MOVE_INTO = re.compile(r"^(?P<verb>move|put|copy|drag|stick)\s+(?P<what>them|those|these|all\s+of\s+them|(?:all\s+)?"
                        r"(?:those|these|the)\s+(?:files|ones|pdfs|photos|images|documents)|.+?)"
                        r"(?:\s+(?:from|in|on|out\s+of)\s+(?P<src>(?:my\s+|the\s+)?[\w .~-]+?))?\s+(?:in|into|to|inside|"
                        r"over\s+to)\s+(?:it|there|that|that\s+folder|the\s+(?:new\s+)?folder|this\s+folder|"
                        r"the\s+one\s+(?:you|i)\s+just\s+made)$", re.I)


def _move_into(t: str, fs: Files, new_dir: str, listed: list[str] | None, why: str) -> list[Action] | None:
    m = _MOVE_INTO.match(t)
    if not m:
        return None
    what = m.group("what").strip()
    src_dir = fs.folder(m.group("src")) if m.group("src") else None
    if m.group("src") and not src_dir:
        return None
    if re.fullmatch(r"them|those|these|all\s+of\s+them|(?:all\s+)?(?:those|these|the)\s+\w+", what, re.I):
        srcs = [p for p in (listed or []) if p.rstrip("/") != new_dir.rstrip("/")]
        if src_dir:
            srcs = [p for p in srcs if posixpath.dirname(p) == src_dir.rstrip("/")]
        if not srcs or len(srcs) > 50:
            return None
    else:
        names = [n.strip() for n in re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", what) if n.strip()]
        if not names or not all(re.fullmatch(r"[\w./~-]*\.[a-z0-9]{1,5}|\.[\w.-]+", n, re.I) for n in names):
            return None
        srcs = [fs.one(n, src_dir) for n in names]
        if any(x is None for x in srcs):
            return None
    verb = "cp" if m.group("verb").lower() == "copy" else "mv"
    return [Action("run_shell", {"command": f"{verb} " + " ".join(_q(x) for x in srcs) + f" {_q(new_dir.rstrip('/'))}/",
                                 "cwd": new_dir}, why=why)]


# "move them to documents", "copy those pdfs to my desktop": the files found or listed last, into a folder named
_MOVE_LISTED = re.compile(r"^(?P<verb>move|put|copy|drag|stick)\s+(?:them(?:\s+(?:all|both))?|those|these|(?:all|both)\s+of\s+them|(?:all\s+)?"
                          r"(?:of\s+)?(?:those|these|the)(?:\s+(?:two|three|four|five))?\s+(?:files|ones|pdfs|photos|images|"
                          r"documents|spreadsheets|pictures|videos))\s+(?:in|into|to|inside|over\s+to)\s+"
                          r"(?P<dst>(?:my\s+|the\s+)?[\w .~-]+?)$", re.I)


def _move_listed(t: str, fs: Files, listed: list[str] | None, why: str) -> list[Action] | None:
    m = _MOVE_LISTED.match(t)
    srcs = [p for p in (listed or []) if isinstance(p, str) and p.startswith("/")]
    if not m or not srcs or len(srcs) != len(listed or []) or len(srcs) > 50:
        return None
    dst = fs.folder(m.group("dst"))
    if not dst:
        return None
    srcs = [p for p in srcs if posixpath.dirname(p) != dst.rstrip("/")]
    if not srcs:
        return None
    verb = "cp" if m.group("verb").lower() == "copy" else "mv"
    return [Action("run_shell", {"command": f"{verb} " + " ".join(_q(x) for x in srcs) + f" {_q(dst.rstrip('/'))}/",
                                 "cwd": dst}, why=why)]


def file_steps(text: str, fs: Files, last_file: str | None = None, new_dir: str | None = None,
               listed: list[str] | None = None) -> list[Action] | None:
    t = _clean(text)
    if new_dir:
        steps = _move_into(t, fs, new_dir, listed, (text or "").strip())
        if steps is not None:
            return steps
    steps = _move_listed(t, fs, listed, (text or "").strip())
    if steps is not None:
        return steps
    if last_file:
        # "rename it to b.txt", "move it to documents": the file the conversation touched last
        t = re.sub(r"^(rename|move|copy|delete|remove|trash|show|reveal|duplicate)\s+(?:it|that(?:\s+file)?|the\s+file)\b",
                   lambda m: f"{m.group(1)} {last_file}", t, flags=re.I)
    why = (text or "").strip()
    h = _HISTORY.match(t)
    if h:
        # "delete my zsh history": the shell's history file (zsh is the Mac's shell), removed like any file: confirmed
        name = ".bash_history" if (h.group("sh") or "").lower() == "bash" else ".zsh_history"
        return [Action("run_shell", {"command": f"rm -f ~/{name}"}, why=why)]
    steps = _delete(t, fs, why)
    if steps is not None:
        return steps
    m = _RENAME.match(t)
    if m:
        src = fs.one(m.group("f"), fs.folder(m.group("where")) if m.group("where") else None)
        if not src or (m.group("where") and not fs.folder(m.group("where"))):
            return None
        dst = posixpath.join(posixpath.dirname(src), m.group("g"))
        steps = [Action("run_shell", {"command": f"mv {_q(src)} {_q(dst)}", "cwd": posixpath.dirname(src)}, why=why)]
        if m.group("tail"):
            target = posixpath.dirname(src) if re.search(r"finder", m.group("tail"), re.I) else dst
            steps.append(Action("open_file", {"path": target}, why=why))
        return steps
    m = _MOVE.match(t)
    if m:
        src_dir = fs.folder(m.group("src")) if m.group("src") else None
        if m.group("src") and not src_dir:
            return None
        src = fs.one(m.group("f"), src_dir)
        dst_dir = fs.folder(m.group("dst"))
        if not src or not dst_dir:
            return None
        verb = "cp" if m.group("verb").lower() in ("copy", "cp") else "mv"
        dst = posixpath.join(dst_dir, posixpath.basename(src))
        steps = [Action("run_shell", {"command": f"{verb} {_q(src)} {_q(dst)}", "cwd": dst_dir}, why=why)]
        if m.group("tail"):
            steps.append(Action("open_file", {"path": dst}, why=why))
        return steps
    m = _BACKUP.match(t)
    if m:
        src = fs.one(m.group("f"), fs.folder(m.group("where")) if m.group("where") else None)
        if not src:
            return None
        dst = posixpath.join(posixpath.dirname(src), m.group("g"))
        return [Action("run_shell", {"command": f"cp {_q(src)} {_q(dst)}", "cwd": posixpath.dirname(src)}, why=why)]
    m = _APPEND.match(t)
    if m:
        where = fs.folder(m.group("where")) if m.group("where") else None
        if m.group("where") and not where:
            return None
        path = fs.one(m.group("f"), where)
        x = m.group("x").strip()
        if (x[:1] == x[-1:] and x[:1] in "'\"" and len(x) > 1) and not re.search(r"[=]", x[1:-1]):
            x = x[1:-1]
        if not path or not x:
            return None
        return [Action("run_shell", {"command": f"echo {_q(x)} >> {_q(path)}", "cwd": posixpath.dirname(path)},
                       why=why)]
    m = _CREATE.match(t)
    if m:
        where = fs.folder(m.group("where"))
        if not where:
            return None
        path = posixpath.join(where, m.group("f"))
        return [Action("run_shell", {"command": f"touch {_q(path)}", "cwd": where}, why=why)]
    m = _RENAME_DIR.match(t)
    if m and fs.folder(m.group("p")) and not looks_like_dir_name_with_slash(m.group("g")):
        src = fs.folder(m.group("p"))
        dst = posixpath.join(posixpath.dirname(src), m.group("g").strip(" '"))
        return [Action("run_shell", {"command": f"mv {_q(src)} {_q(dst)}", "cwd": posixpath.dirname(src)}, why=why)]
    m = _DELETE_ABS.match(t)
    if m and fs.folder(m.group("p")):
        return [Action("run_shell", {"command": f"rm -r {_q(fs.folder(m.group('p')))}"}, why=why)]
    m = _REVEAL.match(t) or _INFO.match(t)
    if m:
        where = fs.folder(m.group("where")) if m.group("where") else None
        if m.group("where") and not where:
            return None
        src = fs.one(m.group("f"), where)
        if not src:
            return None
        steps = [Action("run_shell", {"command": f"open -R {_q(src)}", "cwd": posixpath.dirname(src)}, why=why)]
        if _INFO.match(t):
            steps += [Action("wait", {"seconds": 0.5}, why="let Finder come forward"),
                      Action("press_keys", {"keys": "cmd+i"}, why="Get Info")]
        return steps
    m = _MKDIR_TOUCH.match(t)
    if m and bool(m.group("w0")) != bool(m.group("w1")):
        where = fs.folder(m.group("w0") or m.group("w1"))
        if not where:
            return None
        d = posixpath.join(where, m.group("d"))
        return [Action("run_shell", {"command": f"mkdir -p {_q(d)} && touch {_q(posixpath.join(d, m.group('f')))}",
                                     "cwd": where}, why=why)]
    m = _MKDIR_MOVE_FROM.match(t)
    if m:
        where, src_dir = fs.folder(m.group("where")), fs.folder(m.group("src"))
        names = [n for n in re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", m.group("files")) if n.strip()]
        srcs = [fs.one(n.strip(), src_dir) for n in names] if where and src_dir else []
        name = m.group("d").strip(" '")
        if not srcs or any(x is None for x in srcs) or not name or "/" in name:
            return None
        d = posixpath.join(where, name)
        return [Action("run_shell", {"command": f"mkdir -p {_q(d)} && mv " + " ".join(_q(x) for x in srcs) + f" {_q(d)}/",
                                     "cwd": where}, why=why)]
    m = _MKDIR.match(t)
    if m:
        where = fs.folder(m.group("w1") or m.group("w2"))
        name = (m.group("d1") or m.group("d2") or "").strip(" '")
        if not where or not name or "/" in name:
            return None
        d = posixpath.join(where, name)
        return [Action("run_shell", {"command": f"mkdir -p {_q(d)}", "cwd": where}, why=why)]
    m = _DUPLICATE.match(t)
    if m:
        where = fs.folder(m.group("where")) if m.group("where") else None
        if m.group("where") and not where:
            return None
        src = fs.one(m.group("f"), where)
        if not src:
            return None
        stem, ext = posixpath.splitext(src)
        dst = f"{stem} copy{ext}"
        return [Action("run_shell", {"command": f"cp {_q(src)} {_q(dst)}", "cwd": posixpath.dirname(src)}, why=why)]
    m = _TO_TRASH.match(t)
    if m:
        where = fs.folder(m.group("where")) if m.group("where") else None
        if m.group("where") and not where:
            return None
        src = fs.one(m.group("f"), where)
        if not src:
            return None
        return [Action("run_shell", {"command": f"mv {_q(src)} ~/.Trash/", "cwd": posixpath.dirname(src)}, why=why)]
    m = _MKDIR_MOVE.match(t)
    if m:
        where = fs.folder(m.group("where"))
        if not where:
            return None
        names = [n for n in re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", m.group("files")) if n.strip()]
        srcs = [fs.one(n.strip(), where) for n in names]
        if not names or any(s is None for s in srcs):
            return None
        d = posixpath.join(where, m.group("d"))
        return [Action("run_shell", {"command": f"mkdir -p {_q(d)} && mv " + " ".join(_q(s) for s in srcs) + f" {_q(d)}/",
                                     "cwd": where}, why=why)]
    m = _KIND_MOVE.match(t)
    if m:
        where, dst = fs.folder(m.group("w1") or m.group("w2")), fs.folder(m.group("dst"))
        ext = "." + (m.group("k1") or m.group("k2")).lower().replace("jpeg", "jpg")
        if not where or not dst or where.rstrip("/") == dst.rstrip("/"):
            return None
        srcs = [p for p in fs.files_in(where, ext) if p.lower().endswith(ext) or
                (ext == ".jpg" and p.lower().endswith(".jpeg"))]
        if not srcs or len(srcs) > 200:
            return None
        verb = "cp" if (m.group("v1") or m.group("v2")).lower() == "copy" else "mv"
        return [Action("run_shell", {"command": f"{verb} " + " ".join(_q(x) for x in srcs) + f" {_q(dst.rstrip('/'))}/",
                                     "cwd": where}, why=why)]
    m = _KIND_INTO_NEW.match(t)
    if m:
        # "put all the pngs on my desktop into a folder called screenshots": every file of that kind there, moved
        # into the new folder beside them (none there: None, the planners take it)
        where = fs.folder(m.group("where"))
        ext = "." + m.group("k").lower().replace("jpeg", "jpg")
        if not where:
            return None
        srcs = [p for p in fs.files_in(where, ext) if p.lower().endswith(ext) or
                (ext == ".jpg" and p.lower().endswith(".jpeg"))]
        if not srcs or len(srcs) > 200:
            return None
        d = posixpath.join(where, m.group("d").strip())
        verb = "cp" if m.group("verb").lower() == "copy" else "mv"
        return [Action("run_shell", {"command": f"mkdir -p {_q(d)} && {verb} " + " ".join(_q(s) for s in srcs) +
                                     f" {_q(d)}/", "cwd": where}, why=why)]
    return None


# "move all the pdfs in my downloads to documents", "find all the pdfs in my downloads and move them to documents":
# every file of that kind there, moved (or copied) into a folder that is there
_KINDS = r"(?:png|jpe?g|gif|heic|pdf|dmg|zip|txt|csv|mp3|mp4|mov|docx?|xlsx?|pptx?|svg|webp)"
_KIND_MOVE = re.compile(
    r"^(?:(?:find|grab|get|take|look\s+for)\s+(?:all\s+(?:of\s+)?)?(?:the\s+|my\s+)?\.?(?P<k1>" + _KINDS + r")s(?:\s+files)?\s+"
    r"(?:in|on|from|inside)\s+(?P<w1>(?:my\s+|the\s+|our\s+)?[\w.~-]+(?:\s+folder)?)\s*,?\s+and\s+(?:then\s+)?"
    r"(?P<v1>move|copy|put)\s+(?:them|those)(?:\s+all)?\s+|"
    r"(?P<v2>move|copy|put)\s+(?:all\s+(?:of\s+)?)?(?:the\s+|my\s+)?\.?(?P<k2>" + _KINDS + r")s(?:\s+files)?\s+"
    r"(?:in|on|from|inside)\s+(?P<w2>(?:my\s+|the\s+|our\s+)?[\w.~-]+(?:\s+folder)?)\s+)"
    r"(?:in|into|to|over\s+to)\s+(?:the\s+)?(?P<dst>(?:my\s+|the\s+|our\s+)?[\w.~-]+(?:\s+folder)?)$", re.I)
_KIND_INTO_NEW = re.compile(
    r"^(?P<verb>move|put|copy|stick|drag|gather|collect)\s+(?:up\s+)?(?:all\s+(?:of\s+)?(?:the\s+|my\s+)?|every\s+|the\s+|my\s+)?"
    r"\.?(?P<k>png|jpe?g|gif|heic|pdf|dmg|zip|txt|csv|mp3|mp4|mov|docx?|xlsx?|pptx?|svg|webp)s?(?:\s+files)?\s+"
    r"(?:in|on|from|inside)\s+(?P<where>(?:my\s+|the\s+|our\s+)?[\w .~-]+?)\s+(?:in|into|to|inside)\s+"
    r"(?:a|one)\s+(?:new\s+)?folder\s+(?:called|named)\s+(?P<d>[\w.' -]+?)$", re.I)


# "write the words hello world into greet.txt on the desktop", "put buy milk in todo.txt in my documents", "create
# notes.txt on the desktop with call mom in it": those words written to that file (a file that is there already is
# overwritten only after a yes: D8, the policy asks)
_WRITE_INTO = re.compile(
    r"^(?:(?:please|can\s+you|could\s+you)\s+)?(?:write|put|type|save|store)\s+(?:the\s+(?:words?|text|line|phrase)\s+)?"
    r"(?P<x>['\"“‘]?\S.*?['\"”’]?)\s+(?:in|into|to|inside)\s+(?:a\s+(?:new\s+)?(?:text\s+)?file\s+(?:called|named)\s+)?"
    r"(?P<f>[\w.-]+\.(?:txt|md|csv|log|json|ya?ml|toml|ini|cfg|conf|html|py|js|sh))"
    r"(?:\s+(?:in|on|inside)\s+(?P<where>(?:my\s+|the\s+|our\s+)?[\w .~-]+?))?\s*[.!]*$|"
    r"^(?:(?:please|can\s+you|could\s+you)\s+)?(?:create|make)\s+(?:a\s+(?:new\s+)?(?:text\s+)?file\s+(?:called|named)\s+)?"
    r"(?P<f2>[\w.-]+\.(?:txt|md|csv|log|json|ya?ml|toml|ini|cfg|conf|html|py|js|sh))"
    r"(?:\s+(?:in|on|inside)\s+(?P<where2>(?:my\s+|the\s+|our\s+)?[\w .~-]+?))?\s+(?:with|containing|that\s+says|saying)\s+"
    r"(?:the\s+(?:words?|text|line)\s+)?(?P<x2>['\"“‘]?\S.*?['\"”’]?)(?:\s+in\s+it)?\s*[.!]*$", re.I)


# "..., replacing what's there", "... and overwrite it": the file's words replaced (as a write into it always is)
_REPLACING = re.compile(r"\s*,?\s*(?:and\s+)?(?:replac(?:e|ing)|overwrit(?:e|ing))\s+(?:what'?s\s+(?:there|in\s+(?:it|there))|"
                        r"whatever'?s\s+(?:there|in\s+(?:it|there))|(?:all\s+)?(?:the|its)\s+(?:old\s+)?(?:contents?|text|words)|"
                        r"it|everything(?:\s+in\s+it)?)\s*[.!]*$", re.I)
# "overwrite config.txt in documents with debug=true", "replace the contents of todo.txt with buy milk"
_OVERWRITE = re.compile(r"^(?:(?:please|can\s+you|could\s+you)\s+)?(?:overwrite|replace\s+(?:the\s+|all\s+the\s+)?"
                        r"(?:contents?|text)\s+(?:of|in))\s+(?:my\s+|the\s+)?"
                        r"(?P<f>[\w.-]+\.(?:txt|md|csv|log|json|ya?ml|toml|ini|cfg|conf|html|py|js|sh|env))"
                        r"(?:\s+(?:in|on|inside)\s+(?P<where>(?:my\s+|the\s+|our\s+)?[\w .~-]+?))?\s+with\s+"
                        r"(?:the\s+(?:words?|text|line)\s+)?(?P<x>\S.*?)\s*[.!]*$", re.I)


# words that name something to read rather than the words to write: "mom's last text", "the email from bob", "her
# latest message", "my clipboard", "what sam wrote" (a message, an email, a note, a page or the clipboard)
_NAMES_READ = re.compile(r"(?:(?:the|this|that|my|his|her|their|our|your|[\w-]+'s)\s+)(?:(?:last|latest|newest|first|"
                         r"recent|most\s+recent|new|other|last\s+few|[\w-]+'s)\s+)*(?:e-?mails?|mails?|messages?|texts?|"
                         r"dms?|imessages?|replies|reply|voicemails?|notes?|clipboard|page|tab|article|"
                         # worker 72: "save this recipe to a file called soup.txt" wrote the words "this recipe"
                         r"recipe|web\s*page|website|site|blog\s+post|post|invite|invitation|pdf|letter)"
                         r"(?:\s+(?:from|to|by|about|of)\s+[\w' .@-]{1,40})?|(?:what|whatever)\s+(?:i\s+)?(?:[\w-]+\s+){0,2}"
                         r"(?:wrote|emailed|texted|messaged|sent|said|copied)(?:\s+(?:me|us))?", re.I)


def write_steps(text: str, fs: Files) -> list[Action] | None:
    t0 = (text or "").strip()
    o = _OVERWRITE.match(t0)
    if o:
        text = f"write {o.group('x')} into {o.group('f')}" + (f" in {o.group('where')}" if o.group("where") else "")
    elif _REPLACING.search(t0) and _WRITE_INTO.match(_REPLACING.sub("", t0)):
        text = _REPLACING.sub("", t0)
    m = _WRITE_INTO.match((text or "").strip())
    if not m:
        return None
    x = (m.group("x") or m.group("x2") or "").strip().strip("'\"“”‘’").strip()
    name = m.group("f") or m.group("f2")
    where = m.group("where") or m.group("where2")
    if not x or re.search(r"\b(?:and\s+then|then)\b|[;]", x, re.I) or re.fullmatch(
            r"(?:it|that|this|them|the\s+(?:list|result|output|answer|summary)|what\s+.+)", x, re.I):
        return None             # a chain, or words that refer to something read: the planners
    quoted = re.match(r"['\"“‘]", (m.group("x") or m.group("x2") or "").strip())
    said_as_words = re.search(r"\b(?:words?|phrase|line)\s+['\"“‘]?" + re.escape(x), text, re.I)
    if not quoted and not said_as_words and _NAMES_READ.fullmatch(x):
        # "put mom's last text into mom.txt": that text (D112: a message the user points at is their source),
        # read first by the planners; not the words "mom's last text" (worker 69)
        return None
    folder = fs.folder(where) if where else (fs.here or None)
    if where and not folder:
        return None
    if not folder:
        return None
    path = posixpath.join(folder, name)
    return [Action("run_shell", {"command": f"printf '%s\\n' {_q(x)} > {_q(path)}"}, why=t0)]
