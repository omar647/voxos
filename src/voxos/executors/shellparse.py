"""A small quote-aware POSIX-ish shell parser shared by the safety classifier and the SimBackend shell.

It does not try to be bash. It splits a command line into pipelines (joined by ; && || & or newlines), each a list
of simple commands (joined by |), and for every simple command gives the unquoted argv, its redirections and the
text of any command substitutions ($(...), `...`, <(...), >(...)) it contains. Substitutions are replaced in the
argv by the placeholder SUBST so callers can see "something dynamic was here".

Single-quoted text is literal (no substitution); double-quoted text still runs $(...) and backticks, as in sh.
"""

from __future__ import annotations

from dataclasses import dataclass, field

SUBST = "\x00subst\x00"


@dataclass
class SimpleCommand:
    argv: list[str] = field(default_factory=list)
    redirs: list[tuple[str, str]] = field(default_factory=list)   # (op, target): op like ">", ">>", "<", "2>", "&>", "2>&"
    substitutions: list[str] = field(default_factory=list)       # inner command text of $(...) / `...` / <(...)
    quoting: list[int] = field(default_factory=list)              # per argv word: QUOTED_DOUBLE | QUOTED_SINGLE bits


QUOTED_DOUBLE = 1   # double quotes or a backslash escape somewhere in the word (no globbing / tilde)
QUOTED_SINGLE = 2   # single quotes somewhere in the word (no variable expansion either)


@dataclass
class Pipeline:
    commands: list[SimpleCommand]
    connector: str | None = None   # how it joins the previous pipeline: None (first), ";", "&&", "||", "&"


@dataclass
class ParsedShell:
    pipelines: list[Pipeline]
    substitutions: list[str]
    error: str | None = None

    def commands(self):
        for p in self.pipelines:
            yield from p.commands


class _Scanner:
    def __init__(self, text: str):
        self.s = text
        self.i = 0
        self.n = len(text)
        self.pipelines: list[Pipeline] = []
        self.pipeline: list[SimpleCommand] = []
        self.cmd = SimpleCommand()
        self.word: str | None = None
        self.wq = 0
        self.pending_redir: str | None = None
        self.connector: str | None = None
        self.substs: list[str] = []
        self.error: str | None = None

    # -- word / command boundaries
    def add(self, text: str) -> None:
        self.word = (self.word or "") + text

    def end_word(self) -> None:
        if self.word is None:
            return
        if self.pending_redir is not None:
            self.cmd.redirs.append((self.pending_redir, self.word))
            self.pending_redir = None
        else:
            self.cmd.argv.append(self.word)
            self.cmd.quoting.append(self.wq)
        self.word = None
        self.wq = 0

    def end_cmd(self) -> None:
        self.end_word()
        if self.pending_redir is not None:
            self.error = self.error or f"redirection {self.pending_redir!r} has no target"
            self.pending_redir = None
        if self.cmd.argv or self.cmd.redirs or self.cmd.substitutions:
            self.pipeline.append(self.cmd)
        self.cmd = SimpleCommand()

    def end_pipeline(self, next_connector: str | None) -> None:
        self.end_cmd()
        if self.pipeline:
            self.pipelines.append(Pipeline(self.pipeline, self.connector))
            self.pipeline = []
            self.connector = next_connector
        elif next_connector in ("&&", "||") and self.connector is None and not self.pipelines:
            self.error = self.error or f"syntax error near {next_connector!r}"

    def subst(self, inner: str) -> None:
        self.substs.append(inner)
        self.cmd.substitutions.append(inner)
        self.add(SUBST)

    # -- matching helpers
    def match_paren(self, start: int) -> int:
        """start is the index of '('. Return index of the matching ')', honouring quotes. -1 if unbalanced."""
        depth = 0
        i = start
        while i < self.n:
            c = self.s[i]
            if c == "\\":
                i += 2
                continue
            if c == "'":
                j = self.s.find("'", i + 1)
                if j < 0:
                    return -1
                i = j + 1
                continue
            if c == '"':
                i = self._skip_double(i)
                if i < 0:
                    return -1
                continue
            if c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
                if depth == 0:
                    return i
            i += 1
        return -1

    def _skip_double(self, i: int) -> int:
        i += 1
        while i < self.n:
            c = self.s[i]
            if c == "\\":
                i += 2
                continue
            if c == '"':
                return i + 1
            i += 1
        return -1

    def find_backtick(self, start: int) -> int:
        i = start + 1
        while i < self.n:
            if self.s[i] == "\\":
                i += 2
                continue
            if self.s[i] == "`":
                return i
            i += 1
        return -1

    def dollar(self) -> None:
        """At '$'. Handles $(...), $((...)), ${...} and plain $VAR."""
        s, i = self.s, self.i
        nxt = s[i + 1] if i + 1 < self.n else ""
        if nxt == "(":
            if i + 2 < self.n and s[i + 2] == "(":           # arithmetic $(( ... ))
                j = self.match_paren(i + 1)
                if j < 0:
                    self.error = self.error or "unbalanced $(("
                    self.i = self.n
                    return
                self.add("0")
                self.i = j + 1
                return
            j = self.match_paren(i + 1)
            if j < 0:
                self.error = self.error or "unbalanced $("
                self.subst(s[i + 2:])
                self.i = self.n
                return
            self.subst(s[i + 2:j])
            self.i = j + 1
            return
        if nxt == "{":
            j = s.find("}", i + 2)
            if j < 0:
                self.error = self.error or "unbalanced ${"
                self.add(s[i:])
                self.i = self.n
                return
            self.add(s[i:j + 1])
            self.i = j + 1
            return
        self.add("$")
        self.i += 1

    def backtick(self) -> None:
        j = self.find_backtick(self.i)
        if j < 0:
            self.error = self.error or "unbalanced backtick"
            self.subst(self.s[self.i + 1:])
            self.i = self.n
            return
        self.subst(self.s[self.i + 1:j].replace("\\`", "`"))
        self.i = j + 1

    def double_quoted(self) -> None:
        self.i += 1
        self.wq |= QUOTED_DOUBLE
        if self.word is None:
            self.word = ""
        while self.i < self.n:
            c = self.s[self.i]
            if c == '"':
                self.i += 1
                return
            if c == "\\" and self.i + 1 < self.n and self.s[self.i + 1] in '"\\$`\n':
                if self.s[self.i + 1] != "\n":
                    self.add(self.s[self.i + 1])
                self.i += 2
                continue
            if c == "$":
                self.dollar()
                continue
            if c == "`":
                self.backtick()
                continue
            self.add(c)
            self.i += 1
        self.error = self.error or "unbalanced double quote"

    def redirect(self) -> None:
        s = self.s
        c = s[self.i]
        fd = ""
        if self.word is not None and self.word.isdigit():
            fd = self.word
            self.word = None
        else:
            self.end_word()
        op = c
        self.i += 1
        if self.i < self.n and s[self.i] == c:            # >> or <<
            op = c * 2
            self.i += 1
            if op == "<<" and self.i < self.n and s[self.i] in "-<":   # <<- or <<<
                op += s[self.i]
                self.i += 1
        elif c == ">" and self.i < self.n and s[self.i] == "|":       # >| clobber
            self.i += 1
        elif c == ">" and self.i < self.n and s[self.i] == "&":       # >&2, >&-, >& file
            self.i += 1
            j = self.i
            while j < self.n and (s[j].isdigit() or s[j] == "-"):
                j += 1
            if j > self.i:
                self.cmd.redirs.append((f"{fd}>&", s[self.i:j]))
                self.i = j
                return
            op = "&>"
        elif c == "<" and self.i < self.n and s[self.i] == "&":
            self.i += 1
            op = "<&"
        self.pending_redir = fd + op

    def run(self) -> ParsedShell:
        s = self.s
        while self.i < self.n:
            c = s[self.i]
            nxt = s[self.i + 1] if self.i + 1 < self.n else ""
            if c == "'":
                j = s.find("'", self.i + 1)
                if j < 0:
                    self.error = self.error or "unbalanced single quote"
                    self.add(s[self.i + 1:])
                    self.i = self.n
                    break
                self.add(s[self.i + 1:j])
                self.wq |= QUOTED_SINGLE
                self.i = j + 1
            elif c == '"':
                self.double_quoted()
            elif c == "\\":
                if nxt == "\n":
                    self.i += 2
                else:
                    self.add(nxt)
                    self.wq |= QUOTED_DOUBLE
                    self.i += 2
            elif c == "$":
                self.dollar()
            elif c == "`":
                self.backtick()
            elif c in "<>" and nxt == "(" and self.word is None:
                j = self.match_paren(self.i + 1)
                if j < 0:
                    self.error = self.error or "unbalanced process substitution"
                    self.subst(s[self.i + 2:])
                    self.i = self.n
                else:
                    self.subst(s[self.i + 2:j])
                    self.i = j + 1
            elif c == "\n":
                self.end_pipeline(";")
                self.i += 1
            elif c in " \t\r":
                self.end_word()
                self.i += 1
            elif c == "#" and self.word is None:
                j = s.find("\n", self.i)
                self.i = self.n if j < 0 else j
            elif c == ";":
                self.end_pipeline(";")
                self.i += 2 if nxt == ";" else 1
            elif c == "&":
                if nxt == "&":
                    self.end_pipeline("&&")
                    self.i += 2
                elif nxt == ">":
                    self.end_word()
                    self.i += 2
                    op = "&>"
                    if self.i < self.n and s[self.i] == ">":
                        op = "&>>"
                        self.i += 1
                    self.pending_redir = op
                else:
                    self.end_pipeline("&")
                    self.i += 1
            elif c == "|":
                if nxt == "|":
                    self.end_pipeline("||")
                    self.i += 2
                else:
                    self.end_cmd()
                    self.i += 2 if nxt == "&" else 1
            elif c in "<>":
                self.redirect()
            elif c in "()":
                self.end_pipeline(";")
                self.i += 1
            elif c in "{}" and self.word is None and (nxt in " \t\n;" or nxt == "" or c == "}"):
                self.end_pipeline(";")
                self.i += 1
            else:
                self.add(c)
                self.i += 1
        self.end_pipeline(None)
        return ParsedShell(self.pipelines, self.substs, self.error)


def parse_shell(command: str) -> ParsedShell:
    return _Scanner(command).run()


def strip_assignments(argv: list[str]) -> list[str]:
    """Drop leading VAR=value words."""
    i = 0
    while i < len(argv) and _is_assignment(argv[i]):
        i += 1
    return argv[i:]


def _is_assignment(word: str) -> bool:
    if "=" not in word:
        return False
    name = word.split("=", 1)[0]
    return bool(name) and (name[0].isalpha() or name[0] == "_") and all(ch.isalnum() or ch == "_" for ch in name)
