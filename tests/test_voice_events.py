"""voxos listen --events jsonl (voice/events.py, docs/EVENTS.md): the event schema, the stdin commands, the parent
watch, and whole listen sessions on the simulator with fake audio, a fake recogniser and silent speech. Nothing
here opens a microphone, speaks, or touches the real desktop."""

from __future__ import annotations

import io
import json
import os
import sys
import threading
import time

import numpy as np
import pytest

from voxos import cli
from voxos.core.types import Action, Plan, StepResult, Transcript, TurnResult
from voxos.voice import events as E
from voxos.voice.session import VoiceSession
from voxos.voice.stt import FakeSTT
from voxos.voice.tts import FakeTTS

SR = 16000


class Out:
    """A thread-safe stdout stand-in."""

    def __init__(self):
        self.buf: list[str] = []
        self.lock = threading.Lock()

    def write(self, s):
        with self.lock:
            self.buf.append(s)
        return len(s)

    def flush(self):
        pass

    @property
    def text(self):
        with self.lock:
            return "".join(self.buf)

    def events(self):
        return [json.loads(line) for line in self.text.splitlines() if line.strip()]


def writer(**kw):
    out = Out()
    return E.EventWriter(out, clock=lambda: 1000.0, **kw), out


# ---------------------------------------------------------------------------------------------- the writer
def test_every_event_carries_version_type_and_time():
    w, out = writer()
    w.hello(backend="sim")
    w.emit("note", kind="x", text=None)
    evs = out.events()
    assert all(e["v"] == E.VERSION == 1 and e["t"] == 1000.0 and e["type"] in E.TYPES for e in evs)
    assert evs[0]["schema"] == "voxos.events" and evs[0]["pid"] == os.getpid()
    assert "text" not in evs[1]                         # None fields are left out


def test_repeated_state_is_written_once():
    w, out = writer()
    w.state("thinking")
    w.state("thinking")
    w.state("acting", step="open_app")
    w.state("acting", step="open_app")
    w.state("acting", step="type_text")
    assert [(e["state"], e.get("step")) for e in out.events()] == [
        ("thinking", None), ("acting", "open_app"), ("acting", "type_text")]


def test_ptt_ready_state_is_idle_until_held():
    w, out = writer(ptt=True)
    w.ready()
    w.set_ptt(True)
    w.set_ptt(False)
    evs = out.events()
    assert [e.get("state") or ("ptt", e["held"]) for e in evs] == ["idle", ("ptt", True), "listening",
                                                                  ("ptt", False), "idle"]
    w2, out2 = writer(ptt=False)
    w2.ready()
    assert out2.events()[0]["state"] == "listening"


def test_closed_pipe_is_ignored():
    class Broken:
        def write(self, s):
            raise BrokenPipeError

        def flush(self):
            pass
    w = E.EventWriter(Broken())
    w.emit("note", kind="x")
    w.emit("note", kind="y")
    assert w.closed


def test_agent_events_map_to_plan_step_and_state():
    w, out = writer()
    a = Action("open_app", {"name": "Safari"})
    w.agent("router", None)
    w.agent("thinking", "open safari")
    w.agent("plan", Plan([a], source="rules"))
    w.agent("step", StepResult(a, True, output="x" * 2000, duration_ms=12.34))
    w.agent("step", StepResult(Action("click", {"target": "Go"}), False, error="no such button"))
    w.agent("escalate", "rules: no plan")
    w.agent("error", "ollama failed: down")
    w.agent("reply", object())                          # the session's result is the reply
    evs = out.events()
    kinds = [e["type"] for e in evs]
    assert kinds == ["state", "state", "plan", "state", "step", "state", "step", "note", "error"]
    assert evs[1] == {"v": 1, "type": "state", "t": 1000.0, "state": "thinking", "waiting": "planner"}
    assert evs[2]["source"] == "rules" and evs[2]["actions"] == [{"tool": "open_app", "args": {"name": "Safari"}}]
    assert evs[3]["state"] == "acting" and evs[3]["step"] == "open_app"
    st = evs[4]
    assert st["tool"] == "open_app" and st["ok"] is True and st["skipped"] is False and st["ms"] == 12.3
    assert len(st["output"]) == E.OUTPUT_MAX
    assert evs[6]["ok"] is False and evs[6]["error"] == "no such button"
    assert evs[7] == {"v": 1, "type": "note", "t": 1000.0, "kind": "escalate", "text": "rules: no plan"}


def test_session_events_map_to_transcript_reply_and_ignored():
    w, out = writer()
    tr = Transcript("open safari", confidence=0.934)
    w.session("transcript", tr)
    w.session("result", TurnResult(tr, None, [], [], "Opened Safari.", True, total_ms=5.0))
    w.session("ignored", (Transcript("uh"), "no words / noise"))
    w.session("queued", "open notes")
    w.session("echo", None)
    w.session("error", RuntimeError("boom"))
    evs = out.events()
    assert [e["type"] for e in evs] == ["transcript", "state", "reply", "state", "ignored", "queued", "error"]
    assert evs[0]["text"] == "open safari" and evs[0]["confidence"] == 0.934
    assert evs[2]["text"] == "Opened Safari." and evs[2]["done"] is True and evs[2]["ms"] == 5.0
    assert evs[3]["state"] == "listening"
    assert evs[4]["reason"] == "no words / noise"
    w.state("acting")
    w.session("error", RuntimeError("turn crashed"))     # a crashed turn ends: back to ready
    assert out.events()[-1]["state"] == "listening"


def test_confirm_and_ask_wrappers_emit_around_the_callback():
    w, out = writer()
    seen = []

    def confirm(*a):
        seen.append(w.pending)
        return True
    wrapped = w.wrap_confirm(confirm, VoiceSession.confirm_question)
    act = Action("run_shell", {"command": "rm -rf ~/x"}, why="delete x")
    assert wrapped(act, "recursively deletes ~/x") is True
    assert seen == [("confirm", 1)] and w.pending is None
    ask = w.wrap_ask(lambda q: "the blue one")
    assert ask("Which one?") == "the blue one"
    evs = out.events()
    assert [e["type"] for e in evs] == ["state", "confirm", "confirm_answer", "state", "state", "ask", "answer",
                                        "state"]
    assert evs[0]["state"] == "confirming" and evs[0]["id"] == 1
    assert evs[1]["question"] == "Should I run shell: delete x? recursively deletes ~/x."
    assert evs[1]["tool"] == "run_shell" and evs[1]["reason"] == "recursively deletes ~/x"
    assert evs[2]["yes"] is True and evs[3]["state"] == "acting"
    assert evs[5]["id"] == 2 and evs[6]["text"] == "the blue one"


def test_confirm_question_is_the_spoken_one():
    act = Action("type_text", {"text": "hi"}, why="type hi")
    assert VoiceSession.confirm_question(act, "type_text (base risk)") == "Should I type text: type hi?"
    assert VoiceSession.confirm_question() == "Should I do that?"


# ---------------------------------------------------------------------------------------------- stdin commands
@pytest.mark.parametrize("line,want", [
    ("\n", ("toggle", "")), ("start\n", ("start", "")), ("STOP", ("stop", "")),
    ("confirm yes", ("confirm", "yes")), ("confirm 3 no", ("confirm", "3 no")),
    ("answer the second one", ("answer", "the second one")), ("text open safari", ("text", "open safari")),
    ("cancel", ("cancel", "")), ("quit", ("quit", "")), ("toggle", ("unknown", "toggle")),
    ("open safari", ("unknown", "open safari")),
])
def test_parse_command(line, want):
    assert E.parse_command(line) == want


class StubSession:
    def __init__(self, asking=True):
        self.asking = asking
        self.answers, self.typed_texts, self.cancels = [], [], 0

    def answer(self, text):
        if not self.asking:
            return False
        self.answers.append(text)
        return True

    def typed(self, text):
        self.typed_texts.append(text)

    def cancel_turn(self):
        self.cancels += 1


def control(events=None, held=True, session=None, **kw):
    stop = threading.Event()
    h = threading.Event() if held else None
    s = session or StubSession()
    return E.Control(h, lambda: s, events, stop, answer_wait_s=0.05, **kw), h, s, stop


def test_ptt_start_stop_are_exact_and_toggle_still_works():
    w, out = writer(ptt=True)
    said = []
    c, held, _, _ = control(w, on_ptt=said.append)
    c.handle("start")
    c.handle("start")           # a repeated start doesn't flip it off (the old newline toggle would)
    assert held.is_set()
    c.handle("stop")
    assert not held.is_set()
    c.handle("")
    assert held.is_set()
    assert said == [True, True, False, True]
    assert [e["held"] for e in out.events() if e["type"] == "ptt"] == [True, True, False, True]


def test_text_mode_any_line_toggles_as_before():
    said = []
    c, held, _, _ = control(None, on_ptt=said.append, lenient=True)
    for line in ("\n", "x\n", "start\n", "start\n"):
        c.handle(line)
    assert said == [True, False, True, True] and held.is_set()


def test_unknown_command_and_ptt_off_are_errors_in_events_mode():
    w, out = writer()
    c, _, _, _ = control(w, held=False)
    c.handle("open safari")
    c.handle("start")
    errs = [e["message"] for e in out.events() if e["type"] == "error"]
    assert "unknown command" in errs[0] and "push-to-talk is off" in errs[1]


def test_confirm_goes_to_the_pending_confirmation_only():
    w, out = writer()
    c, _, s, _ = control(w)
    c.handle("confirm yes")                     # nothing pending
    w.pending = ("confirm", 4)
    c.handle("confirm 3 yes")                   # not that one
    c.handle("confirm maybe")
    c.handle("confirm 4 no")
    c.handle("confirm y")
    assert s.answers == ["no", "yes"]
    w.pending = ("ask", 5)
    c.handle("confirm yes")                     # a question isn't a confirmation
    c.handle("answer the blue one")
    assert s.answers == ["no", "yes", "the blue one"]
    errs = [e["message"] for e in out.events() if e["type"] == "error"]
    assert len(errs) == 4 and "no confirmation is waiting" in errs[0] and "#3" in errs[1] and "yes or no" in errs[2]


def test_text_cancel_and_quit():
    w, _ = writer()
    c, _, s, stop = control(w)
    c.handle("text open safari")
    c.handle("cancel")
    assert s.typed_texts == ["open safari"] and s.cancels == 1
    c.handle("quit")
    assert stop.is_set() and c.exit_reason == "quit"


def test_stdin_eof_ends_an_events_session_only():
    c, _, _, stop = control(writer()[0], exit_on_eof=True)
    c.run(io.StringIO("start\n"))
    assert stop.is_set() and c.exit_reason == "stdin closed"
    c2, _, _, stop2 = control(None, lenient=True)
    c2.run(io.StringIO("\n"))
    assert not stop2.is_set()


def test_watch_parent_fires_when_reparented_or_gone():
    gone = threading.Event()
    ppid = {"v": 42}
    E.watch_parent(42, gone.set, interval=0.01, getppid=lambda: ppid["v"], alive=lambda p: True)
    time.sleep(0.05)
    assert not gone.is_set()
    ppid["v"] = 1                               # the app died: re-parented to launchd
    assert gone.wait(1)
    gone2 = threading.Event()
    E.watch_parent(42, gone2.set, interval=0.01, getppid=lambda: 42, alive=lambda p: False)
    assert gone2.wait(1)


# ---------------------------------------------------------------------------------------------- the session hooks
class Agent:
    def __init__(self):
        self.busy = False
        self.cancelled = 0
        self.handled = []

    def handle(self, tr):
        self.handled.append(tr.text)
        return TurnResult(tr, None, [], [], "ok", True)

    def cancel(self):
        self.cancelled += 1


def test_session_answer_typed_and_cancel_turn():
    agent, tts = Agent(), FakeTTS()
    s = VoiceSession(agent, FakeSTT(), tts)
    assert s.answer("yes") is False             # nothing asked
    got = {}
    t = threading.Thread(target=lambda: got.setdefault("a", s.confirm(Action("run_shell", {"command": "x"}))))
    t.start()
    for _ in range(200):
        if s._asking.is_set():
            break
        time.sleep(0.005)
    assert s.answer("yes") is True
    t.join(2)
    assert got["a"] is True                     # read exactly like a spoken yes
    s.typed("open safari")
    s.wait_idle(2)
    assert agent.handled == ["open safari"] and s.events[-2][0] == "transcript"
    assert s.cancel_turn() is False             # nothing running
    agent.busy = True
    assert s.cancel_turn("stop") is True and agent.cancelled == 1


# ---------------------------------------------------------------------------------------------- whole sessions
def speech(seconds=0.8, amp=0.3):
    t = np.arange(int(SR * seconds)) / SR
    return (amp * np.sin(2 * np.pi * 200 * t)).astype(np.float32)


class FakeMic:
    audio = np.zeros(0, np.float32)
    halt = threading.Event()        # ends the frames (text mode has no stdin to end a session)

    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def frames(self, stop, timeout=0.1):
        a = np.concatenate([np.zeros(SR // 2, np.float32), FakeMic.audio, np.zeros(SR, np.float32)])
        for i in range(0, a.size, 320):
            if stop.is_set():
                return
            yield a[i:i + 320]
        deadline = time.monotonic() + 30
        while not stop.is_set() and not FakeMic.halt.is_set() and time.monotonic() < deadline:
            time.sleep(0.005)
            yield np.zeros(320, np.float32)


class QuietSTT(FakeSTT):
    def warmup(self):
        pass


@pytest.fixture
def listen(monkeypatch, tmp_path):
    """Runs `voxos listen` on the simulator in a thread: fake mic, fake recogniser (hears `heard` in any audio with
    sound in it), silent speech. Returns a driver with the stdin pipe and the captured stdout."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VOXOS_PLANNER_CHECK", "0")
    monkeypatch.setattr("voxos.voice.audio.MicStream", FakeMic)
    tts = FakeTTS()
    monkeypatch.setattr("voxos.voice.tts.SayTTS", lambda voice=None: tts)
    monkeypatch.setattr("voxos.voice.stt.keep_resident", lambda *a, **k: 0)
    monkeypatch.setattr("voxos.voice.mictest.configured_model", lambda d, *a, **k: "fake")
    monkeypatch.setattr(cli, "make_llm_planners", lambda mode, **kw: {})

    class Driver:
        heard = ""

        def __init__(self):
            self.tts = tts
            monkeypatch.setattr("voxos.voice.stt.make_stt", lambda model, vocabulary=None: QuietSTT(
                lambda a: self.heard if np.abs(np.asarray(a)).max(initial=0) > 0.05 else ""))

        def start(self, *flags, audio=None):
            FakeMic.audio = np.zeros(0, np.float32) if audio is None else audio
            FakeMic.halt.clear()
            r, w = os.pipe()
            self.stdin = os.fdopen(w, "w", buffering=1)
            self.out = Out()
            monkeypatch.setattr(sys, "stdin", os.fdopen(r, "r"))
            monkeypatch.setattr(sys, "stdout", self.out)
            args = cli.build_parser().parse_args(["listen", "--backend", "sim", "--planner", "rules", "--no-log",
                                                  "--no-wake", "--no-retrain", *flags])
            self.rc = None
            self.thread = threading.Thread(target=lambda: setattr(self, "rc", cli.cmd_listen(args)), daemon=True)
            self.thread.start()
            return self

        def send(self, line):
            self.stdin.write(line + "\n")
            self.stdin.flush()

        def wait_for(self, pred, timeout=20.0):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                evs = self.events()
                hit = next((e for e in evs if pred(e)), None)
                if hit is not None:
                    return hit
                time.sleep(0.01)
            raise AssertionError(f"no such event in {self.events()}")

        def events(self):
            return [json.loads(x) for x in self.out.text.splitlines() if x.strip().startswith("{")]

        def close(self):
            self.stdin.close()
            self.thread.join(20)
            assert not self.thread.is_alive()
            return self.events()
    return Driver()


def test_events_session_typed_request_on_sim(listen):
    d = listen.start("--events", "jsonl")
    d.wait_for(lambda e: e.get("state") == "listening")
    d.send("text open safari")
    rep = d.wait_for(lambda e: e["type"] == "reply")
    evs = d.close()
    assert d.rc == 0
    assert all(line.startswith("{") for line in d.out.text.splitlines())      # stdout holds events only
    assert all(e["v"] == 1 and e["type"] in E.TYPES for e in evs)
    kinds = [e["type"] for e in evs]
    assert kinds[0] == "hello" and evs[0]["backend"] == "sim" and evs[0]["ptt"] is False
    assert evs[1] == {**evs[1], "type": "state", "state": "loading"}
    i = kinds.index("transcript")
    assert evs[i]["text"] == "open safari" and evs[i]["confidence"] == 1.0
    plan = next(e for e in evs if e["type"] == "plan")
    step = next(e for e in evs if e["type"] == "step")
    assert plan["source"] == "rules" and step["tool"] == "open_app" and step["ok"] is True
    assert rep["done"] is True and "Safari" in rep["text"]
    states = [e["state"] for e in evs if e["type"] == "state"]
    assert states[-4:] == ["thinking", "acting", "listening", "stopped"]
    assert evs[-1] == {**evs[-1], "type": "exit", "reason": "stdin closed"}
    assert d.tts.spoken == [rep["text"]]


def test_events_session_heard_request_from_audio(listen):
    listen.heard = "open notes"
    d = listen.start("--events", "jsonl", audio=speech())
    tr = d.wait_for(lambda e: e["type"] == "transcript")
    rep = d.wait_for(lambda e: e["type"] == "reply")
    d.close()
    assert tr["text"] == "open notes" and rep["done"] is True and "Notes" in rep["text"]


def test_events_confirmation_answered_from_the_app(listen):
    d = listen.start("--events", "jsonl")
    d.wait_for(lambda e: e.get("state") == "listening")
    d.send("text run rm -rf ~/old_stuff")
    cf = d.wait_for(lambda e: e["type"] == "confirm")
    assert cf["tool"] == "run_shell" and cf["question"].startswith("Should I run shell")
    d.send(f"confirm {cf['id']} no")
    ans = d.wait_for(lambda e: e["type"] == "confirm_answer")
    rep = d.wait_for(lambda e: e["type"] == "reply")
    d.close()
    assert ans == {**ans, "id": cf["id"], "yes": False}
    assert rep["done"] is False and "said no" in rep["text"]


def test_events_confirmation_yes_runs_the_step(listen):
    d = listen.start("--events", "jsonl")
    d.wait_for(lambda e: e.get("state") == "listening")
    d.send("text run rm -rf ~/old_stuff")
    d.wait_for(lambda e: e["type"] == "confirm")
    d.send("confirm yes")
    d.wait_for(lambda e: e["type"] == "reply")
    evs = d.close()
    assert next(e for e in evs if e["type"] == "confirm_answer")["yes"] is True
    step = next(e for e in evs if e["type"] == "step" and e["tool"] == "run_shell")
    assert step["ok"] is True and step["args"]["command"] == "rm -rf ~/old_stuff"


def test_events_push_to_talk_start_stop(listen):
    listen.heard = "open notes"
    d = listen.start("--events", "jsonl", "--ptt")
    d.wait_for(lambda e: e.get("state") == "idle")
    d.send("start")
    d.wait_for(lambda e: e["type"] == "ptt" and e["held"])
    d.wait_for(lambda e: e.get("state") == "listening")
    d.send("stop")
    d.wait_for(lambda e: e["type"] == "ptt" and not e["held"])
    evs = d.close()
    assert evs[0]["ptt"] is True
    states = [e["state"] for e in evs if e["type"] == "state"]
    assert states[-3:] == ["listening", "idle", "stopped"]


def test_events_quit_and_parent_gone(listen, monkeypatch):
    d = listen.start("--events", "jsonl")
    d.wait_for(lambda e: e.get("state") == "listening")
    d.send("quit")
    d.thread.join(20)
    assert d.events()[-1]["reason"] == "quit"
    timers = []
    monkeypatch.setattr(threading, "Timer", lambda s, f: timers.append(s) or _NoTimer())
    d2 = listen.start("--events", "jsonl", "--parent-pid", str(os.getpid()))      # not our parent: gone at once
    d2.thread.join(20)
    assert not d2.thread.is_alive() and d2.events()[-1]["reason"] == "parent gone" and timers == [5.0]


class _NoTimer:
    daemon = True

    def start(self):
        pass

    def cancel(self):
        pass


def test_text_mode_output_is_unchanged(listen):
    """Without --events: the human-readable lines, exactly as before (the app's fallback parser reads them)."""
    listen.heard = "open notes"
    d = listen.start(audio=speech())
    deadline = time.monotonic() + 20
    while "[done" not in d.out.text and time.monotonic() < deadline:
        time.sleep(0.01)
    from voxos.voice import audio
    FakeMic.halt.set()
    d.thread.join(20)
    assert d.rc == 0
    text = d.out.text
    lines = text.splitlines()
    assert "Speech model: fake" in lines and "Loading speech model..." in lines
    assert "Listening. Ctrl-C to quit." in lines
    assert "heard> open notes (1.00)" in lines
    assert any(line.startswith("  plan [rules]") for line in lines)
    assert any(line.startswith("    ok open_app (") for line in lines)
    assert any(line.startswith("  > Opened Notes.  [done; ") for line in lines)
    assert not any(line.startswith("{") for line in lines)
    assert audio.MicStream is FakeMic
