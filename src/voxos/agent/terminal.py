"""The terminal, said the way people say it (any planner):

  "open a terminal in voxos", "terminal in my dotfiles please", "pop open a terminal in opengrid terminal",
  "open terminal in downloads", "cd into my downloads in a terminal"      -> a new terminal in that folder
  "cd into the website folder in my terminal" (a terminal open)          -> cd typed into it
  right after VoxOS opened a terminal: "run git status", "run ls there", "list what's in it", "then git status"
                                                                         -> typed into that terminal, where the user
                                                                            sees it (Return runs it; the policy
                                                                            classifies the typed command)

A folder is one of the known folders, said by its whole name ("opengrid terminal" for opengrid-terminal, "down
loads" for Downloads): nothing fuzzy, so "in a terminal" is never a folder.
"""

from __future__ import annotations

import os
import re
from typing import Iterable

from voxos.core.types import Action

_LEAD = re.compile(r"^(?:(?:ok(?:ay)?|so|and|then|now|please|can you|could you|uh|um|hey|just|also)[\s,]+)+", re.I)
_TRAIL = re.compile(r"(?:[\s,]+(?:please|for me|thanks|thx|real quick))+$", re.I)
_NOT_FOLDERS = {"terminal", "a terminal", "the terminal", "shell", "a shell", "it", "there", "here", "that", "this",
                "my terminal", "the same folder", "the same place", "a new terminal", "iterm", "the background"}


def _tok(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def known_folder(phrase: str, folders: Iterable[str]) -> str | None:
    """The known folder named by exactly these words ('my dotfiles', 'the website folder', 'opengrid terminal',
    'down loads'), or None."""
    p = (phrase or "").strip().lower().strip(" .,!?")
    p = re.sub(r"^(?:my|the|our)\s+", "", p)
    p = re.sub(r"\s+(?:folder|directory|dir|project|repo|repository)$", "", p).strip()
    if not p or p in _NOT_FOLDERS or ("the " + p) in _NOT_FOLDERS:
        return None
    want = _tok(p)
    if not want:
        return None
    folders = list(folders)
    hits = [f for f in folders if _tok(os.path.basename(f.rstrip("/"))) == want]
    if not hits and len(want) >= 5 and " " not in p:
        # "webiste", "dotfiels": one slip of a known folder's name (a swap, a missing, extra or wrong letter), when
        # only one folder's name is that close
        names = {_tok(os.path.basename(f.rstrip("/"))) for f in folders}
        near = {n for n in names if n and len(n) >= 5 and _one_slip(want, n)}
        if len(near) == 1:
            hits = [f for f in folders if _tok(os.path.basename(f.rstrip("/"))) in near]
    if not hits and len(want) >= 4 and " " not in p:
        # "a terminal in opengrid" with opengrid-main (and opengrid-main/opengrid-terminal inside it): the first word
        # of a folder's name, when every folder it starts lies in one of them (worker 66: the folder was dropped and
        # the terminal opened at home)
        first = [f for f in folders if _tok(re.split(r"[-_. ]+", os.path.basename(f.rstrip("/")))[0]) == want]
        top = min(first, key=lambda f: f.count("/")) if first else None
        if top and all(f == top or f.startswith(top.rstrip("/") + "/") for f in first):
            hits = [top]
    if not hits:
        return None
    return min(hits, key=lambda f: f.count("/"))


def _one_slip(a: str, b: str) -> bool:
    """a and b differ by one edit: two neighbouring letters swapped, or one letter missing, extra or wrong."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        d = [i for i in range(len(a)) if a[i] != b[i]]
        return len(d) == 1 or (len(d) == 2 and d[1] == d[0] + 1 and a[d[0]] == b[d[1]] and a[d[1]] == b[d[0]])
    s, t = (a, b) if len(a) < len(b) else (b, a)
    return any(t[:i] + t[i + 1:] == s for i in range(len(t)))


_FOLDER_AT = r"(?P<f>(?:my\s+|the\s+|our\s+)?[\w.~-]+(?:\s+[\w.~-]+){0,2}?(?:\s+(?:folder|directory|project|repo))?)"
_NEW_TERM = re.compile(rf"^(?:(?:open|launch|start|pop\s+open|bring\s+up|pull\s+up|get\s+me|give\s+me|i\s+need|spin\s+up|"
                       rf"fire\s+up|start\s+up|open\s+up|make|create)\s+)?"
                       rf"(?:(?:a|the|another|one\s+more)\s+)?(?:new\s+)?(?:terminal|shell|terminal\s+window|iterm)(?:\s+window)?"
                       rf"\s+(?:in|at|inside|into|for)\s+{_FOLDER_AT}$", re.I)
_CD_IN_TERM = re.compile(rf"^(?:cd|go|change\s+directory|switch)\s+(?:in)?to\s+{_FOLDER_AT}\s+(?:in|inside|from|using)\s+"
                         rf"(?P<which>(?:a|the|my|that|this)\s+)?(?:new\s+)?(?:terminal|shell)(?:\s+window)?$", re.I)
# programs people name as a command without saying "run" ("a new terminal with htop", "new terminal running npm start");
# names that are everyday words (open, make, find, go, say, clear, date ...) count only after "run"
KNOWN_PROGRAMS = {
    "git", "npm", "npx", "pnpm", "yarn", "node", "deno", "bun", "python", "python3", "pip", "pip3", "pytest", "ipython",
    "jupyter", "cmake", "cargo", "rustc", "java", "javac", "mvn", "gradle", "ruby", "gem", "bundle",
    "rails", "php", "composer", "brew", "docker", "kubectl", "terraform", "ssh", "scp", "rsync", "curl", "wget", "ping",
    "top", "htop", "btop", "ls", "ll", "pwd", "cd", "cat", "grep", "echo",
    "touch", "mkdir", "rm", "rmdir", "mv", "cp", "ln", "chmod", "chown", "kill", "killall", "ps", "df", "du", "whoami",
    "uptime", "vim", "vi", "nvim", "nano", "emacs", "tmux", "zsh", "bash", "sh", "fish", "sudo", "wc",
    "uniq", "diff", "tar", "zip", "unzip", "gzip", "sed", "awk", "jq", "sqlite3", "psql", "mysql", "redis-cli",
    "ollama", "claude", "gh", "swift", "xcodebuild", "defaults", "caffeinate", "networksetup", "pmset", "diskutil",
    "ifconfig", "netstat", "lsof", "traceroute", "nslookup", "dig", "printf", "pbcopy", "pbpaste", "afplay",
    "softwareupdate", "uv", "poetry", "conda", "tsc", "eslint", "prettier", "flutter", "dart", "mongo", "neofetch",
}
_RUN = re.compile(r"^(?:(?:run|type|enter|do|execute)\s+)(?P<cmd>.+?)(?:\s+(?:there|in\s+there|here|in\s+it))?$", re.I)
_BARE_CMD = re.compile(r"^(?P<cmd>(?:git|npm|pnpm|yarn|pytest|python3?|ls|pwd|make|cargo|go|node|pip3?|brew|cat|echo)"
                       r"(?:\s+.*)?)$", re.I)
_LIST_IT = re.compile(r"^(?:list|show(?:\s+me)?)\s+(?:what'?s|everything|the\s+files|all\s+the\s+files|the\s+contents?)"
                      r"(?:\s+(?:is|are))?\s+(?:in\s+)?(?:it|there|here|that\s+folder|this\s+folder)$|"
                      r"^what'?s\s+in\s+(?:it|there|here)$|^list\s+(?:the\s+)?files(?:\s+(?:there|in\s+it))?$", re.I)


def _clean(text: str) -> str:
    return _TRAIL.sub("", _LEAD.sub("", (text or "").strip().strip(" .!?"))).strip(" ,.!?")


_ANOTHER = re.compile(rf"^(?:and\s+)?(?:another|one\s+more|a\s+second)(?:\s+one|\s+(?:terminal|shell)(?:\s+window)?)?\s+"
                      rf"(?:in|at|for)\s+{_FOLDER_AT}$", re.I)
_ORD = {"first": 0, "second": 1, "third": 2, "fourth": 3, "last": -1, "other": None}
_CLAUDE_THERE = re.compile(
    r"^(?:(?:start|open|launch|run|fire\s+up|begin)\s+)(?:a\s+|another\s+)?(?:new\s+)?claude(?:\s+code)?(?:\s+session)?\s+"
    r"(?P<where>there|in\s+there|here|in\s+it|in\s+the\s+same\s+(?:folder|place|directory|spot)|in\s+that\s+folder|"
    r"in\s+the\s+(?P<ord>first|second|third|fourth|last|other)\s+(?:one'?s\s+)?folder|"
    r"in\s+the\s+(?P<ord2>first|second|third|fourth|last|other)\s+one(?:'s)?(?:\s+folder)?)"
    r"(?:\s*,?\s+(?:and\s+)?(?:ask|tell)\s+it\s+to\s+(?P<p>.+)|\s+asking\s+it\s+to\s+(?P<q>.+))?$", re.I)


_GIT_REPO = re.compile(r"^(?:git\s+)?(?P<force>force[\s-]+)?(?P<v>push|pull|fetch)\s+(?:(?:in|for|from|on)\s+)?"
                       r"(?:(?:the\s+|my\s+|our\s+)?(?:latest\s+)?(?:latest|changes|code|commits|work)\s+(?:in|for|to|from|of|on)\s+)?"
                       r"(?P<f>(?:the\s+|my\s+)?[\w.-]+(?:\s+[\w.-]+)?(?:\s+(?:repo|repository|project|folder))?)"
                       r"(?:\s+(?:to|from|up\s+to)\s+(?:github|gitlab|origin|the\s+remote|remote))?"
                       r"(?P<force2>\s+(?:with\s+force|forcefully|by\s+force|--force))?$", re.I)


# "what branch am i on" with no folder said: the folder the terminal VoxOS opened is in
_BRANCH_HERE = re.compile(r"^(?:(?:check|tell\s+me|show\s+me)\s+)?(?:which|what)\s+(?:git\s+)?branch\s+(?:am\s+i|are\s+we|is\s+(?:this|it))"
                          r"\s+(?:on|in|using)(?:\s+(?:now|right\s+now|here|there))?\s*[?.!]*$|"
                          r"^what(?:'s|\s+is)\s+the\s+(?:current\s+)?(?:git\s+)?branch(?:\s+(?:here|there))?\s*[?.!]*$", re.I)
# "throw away my uncommitted changes in website" (D79): git restore . in that folder (the policy confirms it)
_GIT_DISCARD = re.compile(r"^(?:discard|throw\s+(?:away|out)|get\s+rid\s+of|toss(?:\s+out)?|blow\s+away|nuke|wipe(?:\s+out)?|"
                          r"undo|revert|scrap|ditch|lose)\s+(?:all\s+)?(?:of\s+)?(?:my|the|our)\s+(?:uncommitted|local|unstaged|"
                          r"unsaved|working)\s+(?:changes|edits|work)\s+(?:in|for|on|to)\s+"
                          r"(?P<f>(?:the\s+|my\s+)?[\w.-]+(?:\s+[\w.-]+)?(?:\s+(?:repo|repository|project|folder))?)$", re.I)


_PUBLISH = re.compile(r"^(?:npm\s+)?publish\s+(?P<f>(?:the\s+|my\s+)?[\w.-]+(?:\s+[\w.-]+)??)"
                      r"(?:\s+(?:package|module|library|project|repo))?\s+(?:to|on)\s+npm$", re.I)


def terminal_steps(text: str, folders: Iterable[str], terminal_open: bool, ctx=None) -> list[Action] | None:
    """Steps for a terminal request (see above), or None. terminal_open: VoxOS opened a terminal in this
    conversation and it is the app in front."""
    t = _clean(text)
    why = (text or "").strip()
    folders = list(folders or [])
    m = _GIT_REPO.match(t)
    f = known_folder(m.group("f"), folders) if m else None
    if f:
        # "push the voxos repo", "pull the latest in website": git itself in that folder (a push is confirmed)
        force = " --force" if (m.group("force") or m.group("force2")) and m.group("v").lower() == "push" else ""
        return [Action("run_shell", {"command": f"git {m.group('v').lower()}{force}", "cwd": f}, why=why)]
    if _BRANCH_HERE.match(t) and ctx is not None and terminal_open:
        # "open my thesis folder in a terminal" / "what branch am i on": git in the folder that terminal is in
        here = ctx.last("folder")
        if here:
            return [Action("run_shell", {"command": "git rev-parse --abbrev-ref HEAD", "cwd": here}, why=why)]
    m = _GIT_DISCARD.match(t)
    f = known_folder(m.group("f"), folders) if m else None
    if f:
        return [Action("run_shell", {"command": "git restore .", "cwd": f}, why=why)]
    m = _PUBLISH.match(t)
    f = known_folder(m.group("f"), folders) if m else None
    if f:
        return [Action("run_shell", {"command": "npm publish", "cwd": f}, why=why)]     # confirmed: it goes public
    m = _CLAUDE_THERE.match(t)
    if m and ctx is not None:
        order = list(getattr(ctx, "folder_order", []) or [])
        word = (m.group("ord") or m.group("ord2") or "").lower()
        path = None
        if word:
            n = _ORD.get(word)
            if word == "other" and len(order) == 2:
                last = ctx.last("folder")
                path = next((f for f in order if f != last), None)
            elif n is not None and -len(order) <= n < len(order):
                path = order[n]
        else:
            path = ctx.last("folder")
        if path:
            prompt = (m.group("p") or m.group("q") or "").strip() or None
            return [Action("start_claude", {"path": path, **({"prompt": prompt} if prompt else {})}, why=why)]
        return None
    m = _ANOTHER.match(t)
    if m and terminal_open:
        f = known_folder(m.group("f"), folders)
        if f:
            return [Action("new_terminal", {"cwd": f}, why=why)]
    m = _NEW_TERM.match(t)
    if m:
        f = known_folder(m.group("f"), folders)
        if f:
            return [Action("new_terminal", {"cwd": f}, why=why)]
        return None
    m = _CD_IN_TERM.match(t)
    if m:
        f = known_folder(m.group("f"), folders)
        if not f:
            return None
        which = (m.group("which") or "").strip().lower()
        if terminal_open or which in ("my", "that", "this", "the"):
            return [Action("focus_app", {"name": "Terminal"}, why=why),
                    Action("type_text", {"text": f"cd {_q(f)}"}, why=why),
                    Action("press_keys", {"keys": "return"}, why=why)]
        return [Action("new_terminal", {"cwd": f}, why=why)]
    if not terminal_open:
        return None
    cmd = None
    if _LIST_IT.match(t):
        here = ctx.last("folder") if ctx is not None else None
        if here and re.match(r"what'?s\s+in\b", t, re.I):
            # "go to my website folder in the terminal" / "what's in it": that folder listed and said (a question; typing
            # `ls` into the terminal was blocked as acting on a read request, worker 53). "list what's in it" still types ls
            return [Action("run_shell", {"command": f"ls {_q(here)}"}, why=why)]
        cmd = "ls"
    else:
        m = _RUN.match(t) or _BARE_CMD.match(t)
        if m:
            cmd = m.group("cmd").strip().strip('"\'')
            if re.search(r"\b(?:in|inside)\s+(?:a\s+)?new\s+(?:terminal|shell|window)\b|\bin\s+another\b", cmd, re.I):
                return None
            if re.search(r"\s(?:in|inside|from)\s+(?:the\s+|my\s+)?[\w.-]+(?:\s+(?:folder|project|repo|directory))?$", cmd,
                         re.I) and known_folder(re.split(r"\s(?:in|inside|from)\s", cmd)[-1], folders):
                return None          # "run pytest in voxos": in that folder, which may not be where this terminal is
            if not re.match(r"^[\w./~-]", cmd) or re.search(r"\b(?:claude|the\s+tests?)\b", cmd, re.I):
                return None
            if re.match(r"^(?:do|enter)\s", t, re.I) and not _command_shaped(cmd):
                return None          # "do my homework", "enter my password": words, never typed in and run
    if not cmd:
        return None
    return [Action("focus_app", {"name": "Terminal"}, why=why), Action("type_text", {"text": cmd}, why=why),
            Action("press_keys", {"keys": "return"}, why=why)]


def _command_shaped(cmd: str) -> bool:
    """A program's name first, a path, or shell syntax: what "do X" / "enter X" can mean as a command."""
    first = cmd.split()[0].lower() if cmd.split() else ""
    return first in KNOWN_PROGRAMS or bool(re.match(r"^(?:\.{0,2}/|~|\$)", first)) or \
        bool(re.search(r"[|&;<>=]|\s-{1,2}\w", cmd))


def _q(path: str) -> str:
    return f"'{path}'" if re.search(r"\s", path) else path
