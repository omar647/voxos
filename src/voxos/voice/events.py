"""`voxos listen --events jsonl`: a machine-readable event stream for front ends (the macOS app), and the stdin
commands that drive a session from outside. The schema is versioned and documented in docs/EVENTS.md.

    EventWriter     one JSON object per line on stdout for each state change (thread-safe; a closed pipe is ignored)
    parse_command   one stdin line -> (command, argument)
    Control         applies stdin commands to a running session: push-to-talk start / stop, confirm and answer,
                    typed requests, cancel, quit; stdin EOF ends the session in events mode
    watch_parent    ends the session when the process that started it goes away (--parent-pid)

Nothing here decides anything for the agent: confirmations are answered exactly as a spoken "yes" / "no" would be
(VoiceSession.answer), so the policy, the guard and the turn are the same whichever way the answer came.
"""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Callable, Iterable

SCHEMA = "voxos.events"
VERSION = 1

STATES = ("loading", "idle", "listening", "thinking", "acting", "confirming", "asking", "stopped")
TYPES = ("hello", "state", "planner", "ptt", "transcript", "ignored", "plan", "step", "confirm", "confirm_answer",
         "ask", "answer", "reply", "cancel", "queued", "note", "error", "exit")
OUTPUT_MAX = 500        # a step's output is cut to this many characters


def _short(v: Any, n: int = OUTPUT_MAX) -> str | None:
    if v is None:
        return None
    from voxos.core.privacy import kept_private
    s = kept_private(str(v))        # D112: before the cut, so no piece of a secret is left at the end
    return s if len(s) <= n else s[: n - 1] + "…"


class EventWriter:
    """Writes schema-v1 events. Every object has "v" (schema version), "type" and "t" (unix seconds)."""

    def __init__(self, out, ptt: bool = False, clock: Callable[[], float] = time.time):
        self.out = out
        self.ptt = ptt                  # push-to-talk session: "idle" until the talk key is held
        self.held = False
        self.clock = clock
        self._lock = threading.RLock()
        self._last_state: tuple | None = None
        self._ids = 0
        self.closed = False

    # -- writing --------------------------------------------------------------------------------------------------
    def emit(self, type_: str, **fields: Any) -> dict:
        obj = {"v": VERSION, "type": type_, "t": round(self.clock(), 3)}
        obj.update({k: v for k, v in fields.items() if v is not None})
        # D112: a secret read from the user's sensitive data (a step's output, a plan's or step's args, a note) is
        # never shown by the app: cut to "[kept private]" by provenance, whatever its shape
        from voxos.core.privacy import kept_private_obj, kept_values
        if kept_values():
            obj = kept_private_obj(json.loads(json.dumps(obj, ensure_ascii=False, default=str)))
        line = json.dumps(obj, ensure_ascii=False, default=str)
        with self._lock:
            if not self.closed:
                try:
                    self.out.write(line + "\n")
                    self.out.flush()
                except (BrokenPipeError, ValueError, OSError):
                    self.closed = True      # the reader is gone; the session ends through EOF / the parent watch
        return obj

    def state(self, state: str, **detail: Any) -> None:
        """A state change; repeated identical states are written once."""
        key = (state, tuple(sorted((k, str(v)) for k, v in detail.items() if v is not None)))
        with self._lock:
            if key == self._last_state:
                return
            self._last_state = key
            self.emit("state", state=state, **detail)

    def ready_state(self) -> str:
        return "idle" if self.ptt and not self.held else "listening"

    def ready(self) -> None:
        self.state(self.ready_state())

    def next_id(self) -> int:
        with self._lock:
            self._ids += 1
            return self._ids

    # -- session lifecycle ----------------------------------------------------------------------------------------
    def hello(self, **info: Any) -> None:
        self.emit("hello", schema=SCHEMA, pid=os.getpid(), **info)

    def loading(self, what: str) -> None:
        self.state("loading", what=what)

    def planner_check(self, ok: bool, reason: str, using: list[str]) -> None:
        self.emit("planner", ok=ok, reason=reason, using=using)

    def set_ptt(self, held: bool) -> None:
        with self._lock:
            self.held = held
            self.emit("ptt", held=held)
            if self._last_state is None or self._last_state[0] in ("idle", "listening"):
                self.ready()

    def exit(self, reason: str) -> None:
        self.state("stopped")
        self.emit("exit", reason=reason)

    # -- the agent's on_event -------------------------------------------------------------------------------------
    def agent(self, kind: str, payload: Any) -> None:
        if kind == "router":
            self.state("thinking")
        elif kind == "thinking":
            self.state("thinking", waiting="planner")
        elif kind == "plan":
            acts = [{"tool": a.tool, "args": a.args} for a in getattr(payload, "actions", [])]
            self.emit("plan", source=getattr(payload, "source", None), actions=acts,
                      notes=getattr(payload, "notes", None) or None)
        elif kind == "step":
            s = payload
            a = getattr(s, "action", None)
            tool = getattr(a, "tool", None)
            self.state("acting", step=tool)
            self.emit("step", tool=tool, args=getattr(a, "args", None), ok=bool(getattr(s, "ok", False)),
                      skipped=bool(getattr(s, "skipped", False)), ms=round(float(getattr(s, "duration_ms", 0.0)), 1),
                      error=_short(getattr(s, "error", None)), output=_short(getattr(s, "output", None)))
        elif kind == "error":
            self.emit("error", message=_short(payload))
        elif kind == "reply":
            pass                            # the session's "result" is the reply event (one per turn)
        else:                               # escalate, guard, game, ...
            self.emit("note", kind=kind, text=_short(payload))

    # -- the voice session's on_event -----------------------------------------------------------------------------
    def session(self, kind: str, payload: Any) -> None:
        if kind == "transcript":
            self.emit("transcript", text=payload.text, confidence=round(float(payload.confidence), 3))
            self.state("thinking")
        elif kind == "result":
            tr = payload
            self.emit("reply", text=getattr(tr, "spoken_reply", ""), done=bool(getattr(tr, "success", False)),
                      ms=round(float(getattr(tr, "total_ms", 0.0) or 0.0), 1))
            self.ready()
        elif kind == "ignored":
            tr, why = payload
            self.emit("ignored", text=getattr(tr, "text", ""), reason=str(why))
        elif kind in ("cancel", "queued"):
            self.emit(kind, text=_short(payload))
        elif kind == "error":
            self.emit("error", message=_short(payload))
            if isinstance(payload, BaseException):     # the turn itself failed: no reply comes
                self.ready()
        elif kind in ("ack", "barge_in", "hold"):
            self.emit("note", kind=kind, text=_short(payload))
        # echo, wake_retry: internal to the audio path

    # -- confirmations and questions ------------------------------------------------------------------------------
    def wrap_confirm(self, confirm: Callable[..., bool], question: Callable[..., str]) -> Callable[..., bool]:
        """The agent's confirm callback, with a confirm event before and a confirm_answer event after."""
        def wrapped(*a: Any) -> bool:
            what = a[0] if a else None
            cid = self.next_id()
            reason = next((str(r) for r in a[1:] if isinstance(r, str) and r), None)
            self.pending = ("confirm", cid)
            self.state("confirming", id=cid)
            self.emit("confirm", id=cid, question=question(*a), tool=getattr(what, "tool", None), reason=reason)
            ok = False
            try:
                ok = bool(confirm(*a))
            finally:
                self.pending = None
                self.emit("confirm_answer", id=cid, yes=ok)
                self.state("acting")
            return ok
        return wrapped

    def wrap_ask(self, ask: Callable[[str], str | None]) -> Callable[[str], str | None]:
        def wrapped(q: str) -> str | None:
            qid = self.next_id()
            self.pending = ("ask", qid)
            self.state("asking", id=qid)
            self.emit("ask", id=qid, question=q)
            ans = None
            try:
                ans = ask(q)
            finally:
                self.pending = None
                self.emit("answer", id=qid, text=ans)
                self.state("thinking")
            return ans
        return wrapped

    pending: tuple[str, int] | None = None


# ---------------------------------------------------------------------------------------------- stdin commands
COMMANDS = ("toggle", "start", "stop", "confirm", "answer", "text", "cancel", "quit")


def parse_command(line: str) -> tuple[str, str]:
    """One stdin line -> (command, argument). An empty line is "toggle" (the old --ptt behaviour); a line that
    isn't a command is ("unknown", line)."""
    t = line.strip()
    if not t:
        return "toggle", ""
    head, _, rest = t.partition(" ")
    head = head.lower()
    if head in COMMANDS and head != "toggle":
        return head, rest.strip()
    return "unknown", t


class Control:
    """Applies stdin commands to a running listen session.

    held:        the push-to-talk Event VoiceSession reads (None: not a push-to-talk session)
    session:     returns the VoiceSession (None until it exists)
    events:      the EventWriter, or None (text mode)
    stop:        set to end the session
    exit_on_eof: end the session when stdin closes (events mode: the app is gone or closed the pipe)
    on_ptt:      called with the new held state after start / stop / toggle (text mode prints [listening])
    lenient:     text mode: a line that isn't a command toggles push-to-talk, as any line did before
    on_end:      called with the reason when stdin ends the session (quit, EOF)
    """

    def __init__(self, held: threading.Event | None, session: Callable[[], Any], events: EventWriter | None,
                 stop: threading.Event, exit_on_eof: bool = False, on_ptt: Callable[[bool], None] | None = None,
                 lenient: bool = False, answer_wait_s: float = 2.0, on_end: Callable[[str], None] | None = None):
        self.held = held
        self.session = session
        self.events = events
        self.stop = stop
        self.exit_on_eof = exit_on_eof
        self.on_ptt = on_ptt
        self.lenient = lenient
        self.answer_wait_s = answer_wait_s
        self.exit_reason: str | None = None
        self.on_end = on_end

    def run(self, lines: Iterable[str]) -> None:
        for line in lines:
            if self.stop.is_set():
                return
            self.handle(line)
        if self.exit_on_eof and not self.stop.is_set():
            self.end("stdin closed")

    def end(self, reason: str) -> None:
        if self.exit_reason is None:
            self.exit_reason = reason
        if self.on_end is not None:
            self.on_end(reason)
        self.stop.set()

    def _error(self, msg: str) -> None:
        if self.events is not None:
            self.events.emit("error", message=msg)

    def _ptt(self, held: bool | None) -> None:
        if self.held is None:
            self._error("push-to-talk is off (start voxos listen with --ptt)")
            return
        if held is None:
            held = not self.held.is_set()
        self.held.set() if held else self.held.clear()
        if self.events is not None:
            self.events.set_ptt(held)
        if self.on_ptt is not None:
            self.on_ptt(held)

    def handle(self, line: str) -> None:
        cmd, arg = parse_command(line)
        if cmd == "unknown" and self.lenient:
            cmd = "toggle"
        if cmd == "toggle":
            self._ptt(None)
        elif cmd == "start":
            self._ptt(True)
        elif cmd == "stop":
            self._ptt(False)
        elif cmd == "confirm":
            self._confirm(arg)
        elif cmd == "answer":
            self._answer("ask", None, arg)
        elif cmd == "text":
            self._text(arg)
        elif cmd == "cancel":
            s = self.session()
            if s is not None:
                s.cancel_turn()
        elif cmd == "quit":
            self.end("quit")
        else:
            self._error(f"unknown command {arg[:80]!r} (start, stop, confirm [id] yes|no, answer <text>, "
                        f"text <request>, cancel, quit)")

    def _confirm(self, arg: str) -> None:
        parts = arg.split()
        cid = None
        if len(parts) == 2 and parts[0].isdigit():
            cid, parts = int(parts[0]), parts[1:]
        if len(parts) != 1 or parts[0].lower() not in ("yes", "no", "y", "n"):
            self._error("confirm needs yes or no: confirm [id] yes|no")
            return
        self._answer("confirm", cid, "yes" if parts[0].lower() in ("yes", "y") else "no")

    def _answer(self, kind: str, wanted: int | None, text: str) -> None:
        """Hand the answer to the session exactly as a spoken one. Waits briefly for the question to be asked (the
        event can reach the app before the session starts waiting)."""
        deadline = time.monotonic() + self.answer_wait_s
        while True:
            pend = self.events.pending if self.events is not None else None
            s = self.session()
            if pend is not None and pend[0] == kind and (wanted is None or wanted == pend[1]) and s is not None \
                    and s.answer(text):
                return
            if time.monotonic() >= deadline or self.stop.is_set():
                break
            time.sleep(0.02)
        what = "confirmation" if kind == "confirm" else "question"
        self._error(f"no {what} {'#' + str(wanted) + ' ' if wanted else ''}is waiting for an answer")

    def _text(self, text: str) -> None:
        s = self.session()
        if not text:
            self._error("text needs a request: text <request>")
        elif s is None:
            self._error("not ready yet")
        else:
            s.typed(text)


def watch_parent(pid: int, on_gone: Callable[[], None], interval: float = 0.5,
                 getppid: Callable[[], int] = os.getppid, alive: Callable[[int], bool] | None = None,
                 stop: threading.Event | None = None) -> threading.Thread:
    """Calls on_gone() once when this process's parent is no longer `pid` (it died and we were re-parented) or
    `pid` no longer exists. Runs on a daemon thread."""
    def is_alive(p: int) -> bool:
        try:
            os.kill(p, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True

    check = alive or is_alive

    def loop() -> None:
        while stop is None or not stop.is_set():
            if getppid() != pid or not check(pid):
                on_gone()
                return
            time.sleep(interval)

    t = threading.Thread(target=loop, daemon=True, name="voxos-parent-watch")
    t.start()
    return t
