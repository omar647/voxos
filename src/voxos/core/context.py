"""Conversation and world memory for the agent.

Context remembers what the conversation has touched (apps, URLs, files, folders, terminals, notes, searches), the
recent utterances and how they went, and the actions of the last successful turn. It resolves spoken references
("it", "that app", "the other one", "the same folder", "there", "again") and renders a compact summary for planner
prompts.

Entities live on one stack (newest last). Each push of an existing (kind, value) moves it to the top, so "the other
one" is always the second most recent *distinct* value of a kind.
"""

from __future__ import annotations

import copy
import json
import os
import re
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Iterable

from voxos.core.types import Action, StepResult, TurnResult

# worker 34: VoxOS's last two replies and the last text sent go in the planner's context; VOXOS_CTX_REPLY=0 leaves
# them out (for measuring it, worker 35)
_REPLY_IN_CONTEXT = os.environ.get("VOXOS_CTX_REPLY", "1") != "0"
# worker 38: the steps the last request ran, with their arguments ("same for new york", "do that for todo.txt" are
# that request again with one thing changed); VOXOS_CTX_STEPS=0 leaves them out
_STEPS_IN_CONTEXT = os.environ.get("VOXOS_CTX_STEPS", "1") != "0"
_NO_STEP = ("wait", "done", "say", "focus_app")

KINDS = ("app", "url", "file", "folder", "terminal", "note", "query", "text", "person")
# kinds a bare "it"/"this"/"that" can mean (typed text and search queries are rarely what "it" points at)
_REFERABLE = ("app", "url", "file", "folder", "terminal", "note")


@dataclass
class Entity:
    kind: str
    value: str
    turn: int


@dataclass
class TurnRecord:
    utterance: str
    success: bool
    tools: list[str] = field(default_factory=list)
    reply: str = ""
    source: str = ""


_PREPOSITIONS = ("in", "into", "inside", "to", "on", "at", "from", "with", "for", "of", "onto", "within")
_ARTICLES = ("the", "my", "our", "your")

# normalized phrase -> (kind or None for "any", rank: 0 = most recent, 1 = the other one)
_GENERIC = {"it": (None, 0), "this": (None, 0), "that": (None, 0), "them": (None, 0), "this one": (None, 0),
            "that one": (None, 0), "the last one": (None, 0), "the same one": (None, 0), "same one": (None, 0),
            "the other one": (None, 1), "other one": (None, 1), "the other": (None, 1), "the previous one": (None, 1),
            "the one before": (None, 1)}

_KIND_WORDS = {
    "app": ("app", "application", "program"),
    "folder": ("folder", "directory", "dir", "project", "repo", "repository", "place", "path"),
    "file": ("file", "document", "doc"),
    "url": ("link", "page", "site", "website", "url", "webpage", "tab"),
    "note": ("note",),
    "terminal": ("terminal", "terminal window", "shell", "window"),
    "query": ("search", "query"),
}
_PLACE_WORDS = {"there": ("folder", 0), "here": ("folder", 0), "over there": ("folder", 0)}
# "run it again", "do that one more time", "run it a second time same command", "same command again"
_AGAIN = re.compile(r"^(?:(?:please\s+)?(?:do|try|run|redo)\s+(?:that|it|this)(?:\s+(?:one|command))?\s+(?:again|one more time|"
                    r"a second time|once more|another time)|again|one more time|a second time|"
                    r"(?:do|run)\s+(?:the\s+)?same(?:\s+(?:thing|command))?(?:\s+(?:again|one more time|a second time))?|"
                    r"the same(?: thing| command)?(?: again)?|same command(?: again)?|repeat(?: that| it| the command)?|"
                    r"once more)(?:\s+(?:same command|the same command|please))?(?:\s+please)?$")


def _norm(phrase: str) -> str:
    p = re.sub(r"[^\w\s/~.-]", " ", phrase.lower()).strip()
    p = re.sub(r"\s+", " ", p).strip(" .")
    words = p.split()
    while words and words[0] in _PREPOSITIONS:
        words = words[1:]
    return " ".join(words)


def _reference(phrase: str) -> tuple[str | None, int] | None:
    """Parse a reference phrase into (kind, rank). None when the phrase is not a reference."""
    p = _norm(phrase)
    if not p:
        return None
    if p in _GENERIC:
        return _GENERIC[p]
    if p in _PLACE_WORDS:
        return _PLACE_WORDS[p]
    words = p.split()
    rank = 0
    # strip leading determiners: "that", "this", "the", "same", "other", "previous", "last", "my"
    mods: list[str] = []
    while words and words[0] in ("that", "this", "the", "same", "other", "previous", "last", "my", "our",
                                 "your", "those", "these", "first"):
        mods.append(words.pop(0))
    if not mods or not words:
        return None
    if "other" in mods or "previous" in mods:
        rank = 1
    rest = " ".join(words)
    for kind, nouns in _KIND_WORDS.items():
        if rest in nouns or (rest.endswith(" one") and rest[:-4] in nouns):
            return kind, rank
    if rest == "one":
        return None, rank
    return None


def is_reference(phrase: str | None) -> bool:
    """True if the phrase is a pronoun or anaphoric reference Context can try to resolve."""
    if not phrase:
        return False
    return _reference(phrase) is not None or bool(_AGAIN.match(_norm(phrase)))


class Context:
    def __init__(self, known_folders: Iterable[str] | None = None, max_entities: int = 64, max_turns: int = 12,
                 frontmost: str | None = None):
        self.known_folders: list[str] = list(known_folders or [])
        self.max_entities = max_entities
        self.entities: list[Entity] = []
        self.history: deque[TurnRecord] = deque(maxlen=max_turns)
        self.turn_actions: list[Action] = []   # the steps that ran in the latest turn that ran any (follow-ups)
        self.last_actions: list[Action] = []   # actions of the last successful turn (for "again")
        self.last_utterance: str | None = None
        self.turn = 0
        self.frontmost = frontmost
        self.last_list: list[str] = []         # the latest list of files found, in order ("open the second one")
        self.note_text: dict[str, str] = {}    # what VoxOS wrote in each note, by title ("email it to ...")
        self.last_message: tuple[str, str] | None = None
        self.mail_fields: dict[str, str] = {}   # the fields of the email being written in Mail
        self.last_email: tuple[str, str, str] | None = None   # (to, subject, body) of the email sent last
        self.last_sent: str | None = None      # "text" or "email": what was sent last ("text him the same thing")
        self.folder_order: list[str] = []      # folders in the order they first came up in the conversation
        self.volumes: list[tuple] = []          # (before, after, delta) of each volume change ("more", "put it back")
        self.last_read: str | None = None      # what the file read last says ("text what it says to sam" next)
        self.last_read_from: str | None = None  # who wrote what was read last ("who sent that")
        self.last_read_title: str | None = None  # its subject / title / file name ("save that as a note")
        self.last_emails: list[dict] = []      # the inbox as listed last ("open the second one" right after)
        self.emails_at: int | None = None      # len(history) when they were listed
        self.on_tabs = False                   # the latest step was on the browser's tabs (close / switch / back)
        self.last_closed: str | None = None    # the address of the tab closed last ("which one did you close")
        self.made_dir: str | None = None       # the folder VoxOS made last ("move them into it" right after)

    @property
    def last_actions(self) -> list[Action]:
        return self._last_actions

    @last_actions.setter
    def last_actions(self, value: list[Action]) -> None:
        self._last_actions = list(value or [])
        self.turn_actions = list(self._last_actions)    # set mid-request too ("open safari and text ..."): the latest

    # -- memory -------------------------------------------------------------------------------------------------
    def push(self, kind: str, value: Any) -> None:
        if kind not in KINDS or value is None:
            return
        value = str(value).strip()
        if not value:
            return
        self.entities = [e for e in self.entities if not (e.kind == kind and e.value == value)]
        self.entities.append(Entity(kind, value, self.turn))
        if kind == "folder" and value not in self.folder_order:
            self.folder_order.append(value)        # "the first folder" / "the second one's folder": as first used
        if len(self.entities) > self.max_entities:
            del self.entities[: len(self.entities) - self.max_entities]
        if kind == "app":
            self.frontmost = value

    def last(self, kind: str | None = None, n: int = 0) -> str | None:
        """n-th most recent distinct value of a kind (any referable kind when kind is None)."""
        seen = 0
        for e in reversed(self.entities):
            if (kind is None and e.kind in _REFERABLE) or e.kind == kind:
                if seen == n:
                    return e.value
                seen += 1
        return None

    def recent(self, kind: str, k: int = 3) -> list[str]:
        return [e.value for e in reversed(self.entities) if e.kind == kind][:k]

    last_app = property(lambda self: self.last("app"))
    last_url = property(lambda self: self.last("url"))
    last_file = property(lambda self: self.last("file"))
    last_folder = property(lambda self: self.last("folder"))
    last_terminal = property(lambda self: self.last("terminal"))
    last_note = property(lambda self: self.last("note"))
    last_query = property(lambda self: self.last("query"))

    def observe(self, action: Action, ok: bool = True, output: Any = None) -> None:
        """Learn entities from one executed (or, in a forked context, planned) action."""
        if not ok:
            return
        a, t = action.args or {}, action.tool
        if t in ("close_tab", "switch_tab", "browser_nav", "open_url", "web_search"):
            self.on_tabs = True                 # "close the last tab and switch to the first one": a tab, not a track
        elif t not in ("wait", "say", "done", "notify"):
            self.on_tabs = False
        if t in ("open_app", "focus_app", "quit_app"):
            self.push("app", a.get("name"))
            if t == "quit_app" and self.frontmost == a.get("name"):
                self.frontmost = None
        elif t in ("read_ui", "click", "set_field"):
            self.push("app", a.get("app"))
            if t == "read_ui" and str(a.get("app") or "") == "Mail":
                from voxos.agent.reply import mail_shown
                shown = mail_shown(output)
                if shown:
                    self.last_read = re.sub(r"(?<=[.!?])\s+", "\n", shown[1])   # "text jordan what it says" next
                    who, _, subject = str(shown[0]).partition(" \u2014 ")
                    self.last_read_from, self.last_read_title = who.strip() or None, subject.strip() or None
            if t == "read_ui" and str(a.get("app") or "") in ("Safari", "Google Chrome", "Firefox", "Arc",
                                                               "Brave Browser", "Microsoft Edge") and output:
                # "read this recipe", then "make a note with the ingredients": the page's text, its lines that are
                # instructions to me left out
                from voxos.agent.reply import _TREE_ITEM
                from voxos.executors.safety import detect_injection
                lines = [x.strip() for label, _v in _TREE_ITEM.findall(str(output))
                         for x in re.split(r"\\n|\n", label) if x.strip() and not detect_injection(x)]
                if lines:
                    self.last_read = "\n".join(dict.fromkeys(lines))
                    self.last_read_from, self.last_read_title = None, None
            if t == "read_ui" and str(a.get("app") or "") == "Notes":
                from voxos.agent.reply import note_shown
                shown = note_shown(output)
                if shown:
                    self.push("note", shown[0])          # "add marshmallows to it" after the note was read
                    self.last_read = shown[1].replace("\\n", "\n")
                    self.last_read_from, self.last_read_title = None, str(shown[0])
            if t == "click" and str(a.get("app") or "") == "Notes" and a.get("path") and \
                    not re.fullmatch(r"(?i)new\s+note|new\s+folder|delete|share|done|search|format|[\d/]+|.*\bbutton",
                                     str(a.get("path")).strip()):
                self.push("note", a.get("path"))         # "open my shopping note" (its row clicked), "add x to it"
            if t == "click" and str(a.get("app") or "") == "Messages" and a.get("path") and \
                    not re.fullmatch(r"(?i)send|new message|compose|[\d/]+", str(a.get("path"))):
                self.push("person", a.get("path"))       # "did alex text me" read, then "text him back ..."
            if str(a.get("app") or "") == "Mail":
                self._mail_step(t, str(a.get("path") or ""), str(a.get("value") or ""))
        elif t == "open_url":
            self.push("url", a.get("url"))
            q = _url_query(str(a.get("url") or ""))
            if q:
                self.push("query", q)               # a site's own search ("search youtube for X"): X was searched
        elif t == "switch_tab":
            m = re.match(r"(?:switched to\s+)?(?P<u>\S+)", str(output or ""))
            if m and "." in m.group("u"):
                self.push("url", m.group("u"))         # the tab in front now ("close the other tabs" keeps it)
        elif t == "web_search":
            self.push("query", a.get("query"))
        elif t == "close_tab":
            m = re.match(r"(?:closed\s+)?(?P<u>\S+\.\S+)", str(output or ""))
            if m:
                self.last_closed = m.group("u")
        elif t in ("new_terminal", "start_claude"):
            folder = a.get("cwd") or a.get("path")
            self.push("app", "Terminal")
            if folder:
                self.push("folder", folder)
            self.push("terminal", folder or "~")
        elif t == "run_shell":
            if a.get("cwd"):
                self.push("folder", a.get("cwd"))
            mk = re.match(r"\s*mkdir\s+(?:-p\s+)?(?P<p>'[^']+'|/\S+)\s*(?:&&|$)", str(a.get("command") or ""))
            if mk and ok and not (isinstance(output, dict) and output.get("exit_code")):
                self.made_dir = mk.group("p").strip("'")
                self.push("folder", self.made_dir)      # "make a folder called receipts ... move them into it"
            made = re.fullmatch(r"(?:touch|mv|cp)\s+(?:'[^']+'|\S+\s+)*?(?P<p>'[^']+'|/\S+)", str(a.get("command") or "").strip())
            if made:
                self.push("file", made.group("p").strip("'"))   # "make a.txt in downloads" / "rename it to b.txt"
            wrote = re.search(r">\s*(?P<p>'[^']+'|/\S+)\s*$", str(a.get("command") or ""))
            if wrote and re.match(r"\s*(?:printf|echo)\b", str(a.get("command") or "")):
                self.push("file", wrote.group("p").strip("'"))  # "write hello into greet.txt" / "read it back"
            listed = _ls_paths(str(a.get("command") or ""), a.get("cwd"), output)
            if listed:
                self.last_list = listed
                self.push("folder", os.path.dirname(listed[0]))    # "open the second one": in the folder listed
            read = re.fullmatch(r"\s*cat\s+(?P<p>'[^']+'|\S+)\s*", str(a.get("command") or ""))
            if read and isinstance(output, dict) and not output.get("exit_code") and output.get("stdout"):
                self.last_read = str(output.get("stdout"))
                self.push("file", read.group("p").strip("'"))
                self.last_read_from, self.last_read_title = None, os.path.basename(read.group("p").strip("'"))
        elif t == "create_note":
            self.push("app", "Notes")
            self.push("note", a.get("title"))
            if a.get("title"):
                self.note_text[str(a["title"])] = str(a.get("body") or "")
        elif t == "type_text":
            self.push("text", a.get("text"))
        elif t == "set_volume" and ("level" in a or "delta" in a):
            m = re.search(r"volume (\d+)(?: \(was (\d+)\))?", str(output or ""))
            after = int(m.group(1)) if m else (int(a["level"]) if a.get("level") is not None else None)
            before = int(m.group(2)) if m and m.group(2) else None
            self.volumes = (self.volumes + [(before, after, a.get("delta"))])[-8:]
        elif t == "send_message":
            self.push("person", a.get("to"))       # "text him ..." next: the person texted last
            self.last_message = (str(a.get("to") or ""), str(a.get("text") or ""))   # "send the same to alex"
            self.last_sent = "text"
        elif t in ("find_files", "screenshot"):
            paths = _paths_from(output) or ([a["path"]] if t == "screenshot" and a.get("path") else [])
            if paths:
                folder = os.path.dirname(paths[0].rstrip("/"))
                if folder:
                    self.push("folder", folder)
                self.push("file", paths[0])
                if t == "find_files":
                    self.last_list = list(paths)
        elif t == "open_file":
            path = str(a.get("path") or "").rstrip("/")
            if path and "." not in os.path.basename(path) and (path.startswith(("/", "~")) or "/" in path):
                self.push("folder", path)       # "open the dotfiles folder" / "open a terminal there": that folder
            self.push("file", a.get("path"))
        elif t == "rename_note":
            old, new = str(a.get("title") or ""), str(a.get("new_title") or "")
            self.entities = [e for e in self.entities if not (e.kind == "note" and e.value == old)]
            self.push("note", new)
            if old in self.note_text:
                self.note_text[new] = self.note_text.pop(old)
        elif t == "add_to_note":
            self.push("note", a.get("title"))
            if a.get("title") in self.note_text:
                self.note_text[a["title"]] = "\n".join(x for x in (self.note_text[a["title"]], str(a.get("text") or ""))
                                                       if x)

    def _mail_step(self, tool: str, path: str, value: str) -> None:
        """Follow an email written field by field in Mail: what it said once Send is clicked ("text him the same")."""
        key = path.strip().lower()
        if tool == "click" and key in ("new message", "reply"):
            self.mail_fields = {}
        elif tool == "set_field" and key in ("to", "subject", "message body", "body"):
            self.mail_fields["body" if key == "message body" else key] = value
        elif tool == "click" and key == "send":
            f, self.mail_fields = self.mail_fields, {}
            if f.get("body") or f.get("to"):
                self.last_email = (f.get("to", ""), f.get("subject", ""), f.get("body", ""))
                self.last_sent = "email"
                if f.get("to"):
                    self.push("person", f["to"])     # "..., then text her to check her email": the one just emailed

    def observe_step(self, step: StepResult) -> None:
        if not step.skipped:
            self.observe(step.action, step.ok, step.output)

    def update(self, turn_result: TurnResult) -> None:
        """Fold a finished turn into memory."""
        self.turn += 1
        for s in turn_result.steps:
            self.observe_step(s)
        text = turn_result.transcript.text if turn_result.transcript else ""
        tools = [s.action.tool for s in turn_result.steps if s.ok and not s.skipped]
        src = "+".join(dict.fromkeys(p.source for p in turn_result.plans)) if turn_result.plans else ""
        self.history.append(TurnRecord(text, bool(turn_result.success), tools, turn_result.spoken_reply, src))
        ran = [s.action for s in turn_result.steps
               if s.ok and not s.skipped and s.action.tool not in ("done", "ask_user", "say")]
        if ran or turn_result.success:
            self.turn_actions = ran        # what the latest request did, even if a step of it was stopped
        if not self.is_repeat(text):
            self.last_utterance = text
            if turn_result.success:
                replay = [s.action for s in turn_result.steps
                          if s.ok and not s.skipped and s.action.tool not in ("done", "ask_user", "say")]
                if replay:
                    self.last_actions = replay

    # -- resolution ---------------------------------------------------------------------------------------------
    def is_repeat(self, text: str | None) -> bool:
        return bool(text) and bool(_AGAIN.match(_norm(text)))

    def replay_actions(self) -> list[Action]:
        """Fresh copies (new ids) of the last successful turn's actions."""
        return [Action(a.tool, copy.deepcopy(a.args), why="repeat of the previous request") for a in self.last_actions]

    def resolve(self, phrase: str, kind: str | None = None) -> str | None:
        """Resolve a spoken reference to a concrete value, or None.

        kind narrows a generic pronoun ("close it" -> kind="app"); an explicit noun in the phrase ("that folder")
        wins over the hint. "again" resolves to the last non-repeat utterance.
        """
        if not phrase:
            return None
        if self.is_repeat(phrase):
            return self.last_utterance
        ref = _reference(phrase)
        if ref is None:
            return None
        rkind, rank = ref
        k = rkind or kind
        if k is None and rank == 1:
            top = next((e for e in reversed(self.entities) if e.kind in _REFERABLE), None)
            k = top.kind if top else None
        if k == "folder":
            v = self.last("folder", rank)
            if v is None and rank == 0:
                term = self.last("terminal")
                v = term if term and term != "~" else None
            return v
        return self.last(k, rank)

    # -- prompts ------------------------------------------------------------------------------------------------
    def summary(self, max_chars: int = 1500) -> str:
        lines: list[str] = []
        if self.frontmost:
            lines.append(f"Frontmost app (last known): {self.frontmost}")
        for kind, label in (("app", "Recent apps"), ("url", "Recent URLs"), ("folder", "Recent folders"),
                            ("file", "Recent files"), ("note", "Recent notes"), ("query", "Recent searches")):
            vals = self.recent(kind, 3)
            if vals:
                lines.append(f"{label} (newest first): " + "; ".join(_clip(v, 80) for v in vals))
        if self.history:
            lines.append("Recent turns:")
            recent = list(self.history)[-4:]
            for k, r in enumerate(recent):
                tools = ",".join(r.tools[:6]) or "-"
                said = f' VoxOS said: "{_clip(r.reply, 140)}"' if r.reply and k >= len(recent) - 2 and \
                    _REPLY_IN_CONTEXT else ""
                lines.append(f"  \"{_clip(r.utterance, 90)}\" -> {'ok' if r.success else 'failed'} [{tools}]{said}")
        acts = [a for a in (self.turn_actions or []) if a.tool not in _NO_STEP]
        if acts and self.history and _STEPS_IN_CONTEXT:
            def one(a) -> str:
                g = ", ".join(f"{k}={_clip(json.dumps(v, ensure_ascii=False), 50)}" for k, v in (a.args or {}).items()
                              if v not in (None, "", [], {}))
                return f"{a.tool}({g})"
            lines.append("Last request's steps: " + "; ".join(one(a) for a in acts[-5:]))
        if self.last_message and self.last_message[1] and _REPLY_IN_CONTEXT:
            # "what did I tell her", "send him the same": who got which words last
            lines.append(f'Last text sent: to {_clip(self.last_message[0], 40)}: "{_clip(self.last_message[1], 80)}"')
        refs = []
        for said, kind in (('"it" / "that app"', "app"), ('"the other app" / "the other one"', "app"),
                           ('"that folder" / "there"', "folder"), ('"that page"', "url")):
            v = self.resolve("the other app" if "other" in said else "that " + kind, kind=kind)
            if v:
                refs.append(f"{said} = {_clip(v, 60)}")
        if refs:     # resolved the way the rules do, so the LLM doesn't guess (it closed a tab for "close it")
            lines.append("References: " + "; ".join(refs))
        if self.last_list:      # "the second one" / "the last one" counts in this order
            lines.append("Last files found (in order): " + "; ".join(
                f"{i}. {_clip(p, 70)}" for i, p in enumerate(self.last_list[:8], 1)))
        if self.known_folders:
            lines.append("Known project folders: " + "; ".join(self.known_folders[:12]))
        out = "\n".join(lines) or "No prior context."
        return out if len(out) <= max_chars else out[: max_chars - 3] + "..."

    def fork(self) -> "Context":
        """A scratch copy (planners simulate their own actions on it to resolve intra-utterance references)."""
        return copy.deepcopy(self)

    def save(self, path, now: float | None = None) -> None:
        """Remember the referable state for the next one-shot command ("close tab" right after a search)."""
        import json
        import time as _t
        from voxos.core.privacy import redact, redact_obj, write_private
        write_private(path, json.dumps({"at": now or _t.time(),
                                        "entities": redact_obj([(e.kind, e.value) for e in self.entities]),
                                        "frontmost": self.frontmost, "last_utterance": redact(self.last_utterance)}))

    def load(self, path, max_age_s: float = 600, now: float | None = None) -> bool:
        """Restore what save() wrote if it is recent; True if anything was restored."""
        import json
        import time as _t
        from pathlib import Path
        try:
            d = json.loads(Path(path).read_text())
        except (OSError, ValueError):
            return False
        if (now or _t.time()) - float(d.get("at", 0)) > max_age_s:
            return False
        for kind, value in d.get("entities", []):
            self.push(kind, value)
        self.frontmost = d.get("frontmost") or self.frontmost
        self.last_utterance = d.get("last_utterance")
        return True

    def to_dict(self) -> dict:
        return {"entities": [(e.kind, e.value) for e in self.entities], "frontmost": self.frontmost,
                "history": [r.__dict__ for r in self.history], "last_utterance": self.last_utterance}


def _url_query(url: str) -> str | None:
    """The words searched for in a search page's address (youtube.com/results?search_query=lofi+beats -> "lofi
    beats"), else None."""
    from urllib.parse import parse_qs, urlparse
    try:
        u = urlparse(url)
    except ValueError:
        return None
    if not u.query:
        return None
    qs = parse_qs(u.query)
    for k in ("search_query", "q", "query", "k", "_nkw", "search", "p", "text"):
        v = qs.get(k)
        if v and v[0].strip():
            return v[0].strip()
    return None


def _clip(s: str, n: int) -> str:
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _ls_paths(command: str, cwd: Any, output: Any) -> list[str]:
    """The entries an 'ls [dir]' printed, as full paths, in order (for "open the second one")."""
    m = re.fullmatch(r"\s*ls(?:\s+-[a-zA-Z1]+)*(?:\s+(?P<d>[^\s|;&><]+))?\s*", command)
    out = output.get("stdout") if isinstance(output, dict) else None
    if not m or not isinstance(out, str) or (isinstance(output, dict) and output.get("exit_code")):
        return []
    d = m.group("d") or (str(cwd) if cwd else "")
    if not d.startswith(("/", "~")):
        return []
    names = [x.strip() for x in out.splitlines() if x.strip() and not x.startswith("total ") and " " not in x.strip()]
    return [os.path.join(d.rstrip("/"), n.rstrip("/")) for n in names][:50]


def _paths_from(output: Any) -> list[str]:
    if output is None:
        return []
    if isinstance(output, str):
        cands = output.splitlines()
    elif isinstance(output, (list, tuple)):
        cands = [str(x) for x in output]
    elif isinstance(output, dict):
        cands = [str(x) for x in output.get("paths", output.get("files", []))]
    else:
        return []
    return [c.strip() for c in cands if c.strip().startswith(("/", "~"))]
