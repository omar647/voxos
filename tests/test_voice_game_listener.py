"""Streaming game-mode speech (voice/game_listener.py): moves fire while you're still talking, late modifiers add to
moves already fired, anything that isn't a game word goes to Whisper, and a broken recogniser never kills the loop."""

import os
import shutil
import subprocess
import wave

import numpy as np
import pytest

from voxos.agent.loop import Agent
from voxos.core.types import TurnResult
from voxos.executors.registry import ToolRegistry
from voxos.executors.safety import SafetyPolicy
from voxos.executors.sim import SimBackend
from voxos.game import GRAMMAR_EXCLUDE, VERBS, GameMode, Move, render, vocabulary
from voxos.voice.audio import chunked
from voxos.voice.game_listener import (UNK, StreamingGameListener, default_model_path, game_words,
                                       load_aliases)
from voxos.voice.session import VoiceSession
from voxos.voice.stt import FakeSTT
from voxos.voice.tts import FakeTTS
from voxos.voice.vad import EnergyVAD

SR, FRAME = 16000, 320          # 20 ms frames
F = np.zeros(FRAME, np.float32)


class FakeRec:
    """Scripted streaming recogniser: each accept() consumes one step. A step is a partial string, or ("final", text)
    for a segment Vosk ended itself. After the script, the last partial repeats (nothing new heard)."""

    def __init__(self, steps, at_end=""):
        self.steps, self.i, self.cur, self.seg, self.at_end = list(steps), 0, "", "", at_end
        self.accepted = 0
        self.finals = 0

    def accept(self, pcm):
        assert isinstance(pcm, bytes) and len(pcm) == FRAME * 2
        self.accepted += 1
        if self.i < len(self.steps):
            s = self.steps[self.i]
            self.i += 1
            if isinstance(s, tuple):
                self.seg, self.cur = s[1], ""
                return True
            self.cur = s
        return False

    def partial(self):
        return self.cur

    def result(self):
        return self.seg

    def final(self):
        self.finals += 1
        out = self.at_end or self.cur
        self.cur, self.at_end = "", ""
        return out


def listener(steps, at_end="", active=True, settle_ms=150, check=None):
    g = GameMode(active=active)
    rec = FakeRec(steps, at_end)
    kw = {"check_factory": (lambda: check), "allowed": game_words() | {"john"}} if check is not None else {}
    return StreamingGameListener(g, lambda: rec, settle_ms=settle_ms, **kw), rec, g


def run(lst, frames):
    """Feed n frames; return [(frame_index, text)] for everything dispatched."""
    out = []
    for i in range(frames):
        out += [(i, t) for t in lst.feed(F)]
    return out


# -- vocabulary and render ---------------------------------------------------------------------------------------

def test_vocabulary_covers_every_parser_word():
    v = set(vocabulary())
    for phrase in VERBS:
        if not set(phrase.split()) & GRAMMAR_EXCLUDE:
            assert set(phrase.split()) <= v, phrase
    assert {"hold", "seconds", "times", "little", "lot", "two", "three", "again", "a", "for"} <= v
    assert not v & GRAMMAR_EXCLUDE and UNK not in v and len(v) == len(vocabulary())
    for act in ("left", "right", "up", "down", "jump", "fire", "use", "pause", "start", "run"):
        assert act in v                         # every action stays sayable by its own name


def test_misheard_for_as_four_before_a_number():
    g = GameMode(active=True)
    assert g.parse("hold right four two seconds") == [Move("right", 1, 2.0)]
    assert g.parse("left four times") == [Move("left", 4)]


@pytest.mark.parametrize("move", [Move("left"), Move("jump", 3), Move("right", hold=1.5), Move("up", hold=0.25),
                                  Move("fire", 20), Move("down", 2, hold=2.0), Move("run", hold=10.0)])
def test_render_round_trips_through_the_parser(move):
    g = GameMode(active=True)
    key = lambda acts: [(a.tool, a.args) for a in acts]
    assert key(g.actions(g.parse(render(move)))) == key(g.actions([move]))


# -- when moves fire -----------------------------------------------------------------------------------------------

def test_single_move_waits_to_settle_then_fires():
    lst, _, _ = listener(["left"])
    fired = run(lst, 12)
    assert fired == [(8, "left")]           # 7 quiet frames = 140 ms < 150 ms; the 8th crosses it


def test_a_new_move_completes_the_previous_one_at_once():
    lst, _, _ = listener(["left", "left left", "left left jump"])
    fired = run(lst, 3)
    assert fired == [(1, "left"), (2, "left")]      # jump still open: "jump twice" may follow
    assert lst.feed(F) == []
    assert run(lst, 10)[0][1] == "jump"


def test_count_said_quickly_is_one_move():
    lst, _, _ = listener(["left", "left three", "left three times"])
    assert [t for _, t in run(lst, 15)] == ["left 3 times"]


def test_late_count_adds_the_missing_presses():
    lst, _, _ = listener(["left"] + ["left"] * 9 + ["left three", "left three times"])
    assert [t for _, t in run(lst, 25)] == ["left", "left 2 times"]


def test_late_hold_fires_a_hold():
    steps = ["left"] * 10 + ["left for", "left for two", "left for two seconds"]
    lst, _, _ = listener(steps)
    assert [t for _, t in run(lst, 25)] == ["left", "left for 2 seconds"]


def test_hold_said_first_applies_to_the_move():
    lst, _, _ = listener(["hold", "hold right", "hold right for", "hold right for two", "hold right for two seconds"])
    assert [t for _, t in run(lst, 15)] == ["right for 2 seconds"]


def test_speech_keeps_the_last_move_open_even_without_new_words():
    """Vosk's partials lag the audio: 'left' ... (still saying 'three') must not fire 'left' early."""
    lst, _, _ = listener(["left"])
    out = [t for _ in range(20) for t in lst.feed(F, speaking=True)]
    assert out == []
    out = [(i, t) for i in range(10) for t in lst.feed(F, speaking=False)]
    assert out == [(7, "left")]


def test_pause_flushes_the_recogniser_so_a_lagging_word_counts():
    lst, rec, _ = listener(["left"] + ["left"] * 5, at_end="left three times")
    for _ in range(6):
        lst.feed(F, speaking=True)
    out = [t for _ in range(10) for t in lst.feed(F, speaking=False)]
    assert out == ["left 3 times"] and rec.finals == 1      # flushed once per pause, not every frame


def test_end_of_utterance_fires_the_open_move_and_uses_the_final_text():
    lst, rec, _ = listener(["hold", "hold right"], at_end="hold right for two seconds")
    assert run(lst, 2) == []
    texts, handled = lst.end_utterance()
    assert handled and texts == ["right for 2 seconds"] and rec.finals == 1


def test_segment_ended_by_the_recogniser_keeps_counting():
    lst, _, _ = listener(["left", ("final", "left left"), "jump"])
    fired = [t for _, t in run(lst, 3)]
    assert fired == ["left", "left"]
    texts, handled = lst.end_utterance()
    assert texts == ["jump"] and handled


def test_end_resets_for_the_next_utterance():
    lst, rec, _ = listener(["left"], at_end="left")
    run(lst, 2)
    assert lst.end_utterance() == (["left"], True)
    rec.steps, rec.i, rec.cur = ["jump"], 0, ""
    assert [t for _, t in run(lst, 12)] == ["jump"]


def test_modifier_after_a_pause_adds_to_the_previous_move():
    """'left' ... 'twice' as two VAD utterances (a slow speaker): one move, two presses in total."""
    lst, rec, _ = listener(["left"], at_end="left")
    run(lst, 2)
    assert lst.end_utterance() == (["left"], True)
    rec.steps, rec.i, rec.cur, rec.at_end = ["twice"], 0, "", "twice"
    run(lst, 1)
    assert lst.end_utterance() == (["left"], True)          # the one press "twice" was missing


def test_late_hold_after_a_pause():
    lst, rec, _ = listener(["right"], at_end="right")
    run(lst, 2)
    lst.end_utterance()
    rec.steps, rec.i, rec.cur, rec.at_end = [], 0, "", "for two seconds"
    run(lst, 1)
    assert lst.end_utterance() == (["right for 2 seconds"], True)


def test_carry_expires():
    lst, rec, _ = listener(["left"], at_end="left")
    run(lst, 2)
    lst.end_utterance()
    run(lst, 60)                                            # 1.2 s of silence
    rec.steps, rec.i, rec.cur, rec.at_end = [], 0, "", "twice"
    assert lst.end_utterance() == ([], False)               # a stray "twice" now goes to Whisper


def test_carry_does_not_join_a_new_move():
    lst, rec, _ = listener(["left"], at_end="left")
    run(lst, 2)
    lst.end_utterance()
    rec.steps, rec.i, rec.cur, rec.at_end = [], 0, "", "jump"
    assert lst.end_utterance() == (["jump"], True)


# -- not a game command ----------------------------------------------------------------------------------------------

def test_unknown_words_go_to_whisper():
    lst, _, _ = listener(["[unk]", "[unk] [unk]"])
    assert run(lst, 12) == []
    assert lst.end_utterance() == ([], False)


def test_left_then_unknown_stops_firing_but_skips_whisper():
    lst, _, _ = listener(["left", "left left", "left left [unk]", "left left [unk] jump"])
    fired = [t for _, t in run(lst, 15)]
    assert fired == ["left"]                    # the second left was still open when [unk] arrived
    assert lst.end_utterance() == ([], True)    # a move fired: Whisper must not fire it again


def test_silence_is_not_handled():
    lst, _, _ = listener([])
    assert run(lst, 20) == [] and lst.end_utterance() == ([], False)


def test_again_is_passed_through_as_text():
    lst, _, _ = listener(["again"])
    assert run(lst, 12) == []
    assert lst.end_utterance() == (["again"], True)


# -- the unrestricted check ---------------------------------------------------------------------------------------------

def test_check_rejects_speech_the_word_list_snapped_onto_game_words():
    """The restricted recogniser hears 'play the start'; the unrestricted one hears 'click the start button'."""
    check = FakeRec(["click", "click the", "click the start", "click the start button"])
    lst, _, _ = listener(["play", "play the", "play the start", "play the start"], check=check)
    assert run(lst, 15) == []
    assert lst.end_utterance() == ([], False)       # -> Whisper


def test_check_allows_its_own_mishearings_of_game_words():
    check = FakeRec(["john", "john john"])          # 'john' is a learned alias of 'jump'
    lst, _, _ = listener(["jump", "jump jump"], check=check)
    assert [t for _, t in run(lst, 12)] == ["jump", "jump"]


def test_check_word_arriving_late_stops_further_moves():
    check = FakeRec(["", "", "left volume"])
    lst, _, _ = listener(["left", "left left", "left left down"], check=check)
    fired = [t for _, t in run(lst, 15)]
    assert fired == ["left"]                        # fired before the check heard 'volume'; nothing after


def test_check_is_flushed_with_the_recogniser():
    check = FakeRec(["left"], at_end="left safari")
    lst, _, _ = listener(["left"], at_end="left", check=check)
    lst.feed(F, speaking=True)
    assert lst.end_utterance() == ([], False)       # the flushed check heard 'safari' before the move fired


def test_learned_aliases_are_not_game_words_or_commands():
    aliases = load_aliases()
    assert aliases, "run scripts/learn_game_aliases.py"
    for w in ("click", "safari", "volume", "open", "game", "mode", "off", "screenshot", "music", "score", "terminal"):
        assert w not in aliases, w


# -- game mode on / off ------------------------------------------------------------------------------------------------

def test_inactive_does_nothing_and_builds_no_recogniser():
    made = []
    lst = StreamingGameListener(GameMode(active=False), lambda: made.append(1) or FakeRec([]))
    assert run(lst, 30) == [] and made == []


def test_turning_game_mode_on_starts_clean():
    lst, rec, g = listener(["left"] * 3, active=False)
    run(lst, 5)
    assert rec.accepted == 0
    g.active = True
    rec.steps, rec.i = ["jump"], 0
    assert [t for _, t in run(lst, 12)] == ["jump"]
    g.active = False
    assert run(lst, 3) == [] and rec.accepted == 12


def test_parse_failure_is_not_fatal():
    lst, _, _ = listener(["hold"])           # "hold" with no move yet: Whisper gets a second opinion
    assert run(lst, 15) == []
    assert lst.end_utterance() == ([], False)


# -- in the voice session --------------------------------------------------------------------------------------------

def tone(s, amp=0.3):
    t = np.arange(int(SR * s)) / SR
    return (amp * np.sin(2 * np.pi * 200 * t)).astype(np.float32)


def sil(s):
    return np.zeros(int(SR * s), np.float32)


def feed_all(sess, audio):
    for f in chunked(audio, FRAME):
        sess.feed(f)


def sim_agent():
    b = SimBackend({"running": ["Finder", "Safari"], "frontmost": "Safari"})
    reg = ToolRegistry(b, SafetyPolicy("normal"), confirm=lambda *a: True, sleep=lambda s: None)
    return Agent(router=None, planners={}, registry=reg, mode="rules"), b


def test_session_fires_moves_before_the_utterance_ends_and_skips_whisper():
    agent, b = sim_agent()
    agent.handle("game mode")
    rec = FakeRec([""] * 15 + ["left", "left left", "left left jump"])
    stt = FakeSTT(["SHOULD NOT BE USED"])
    sess = VoiceSession(agent, stt, FakeTTS(), game_listener=StreamingGameListener(agent.game, lambda: rec))
    feed_all(sess, np.concatenate([sil(0.3), tone(0.2)]))       # still talking
    assert sess.wait_idle(2)
    assert [k["combo"] for k in b.snapshot()["keys"]] == ["left", "left"]   # fired mid-utterance
    feed_all(sess, sil(0.6))                                     # utterance ends
    assert sess.wait_idle(2)
    assert [k["combo"] for k in b.snapshot()["keys"]] == ["left", "left", "space"]
    assert stt.calls == []


def test_session_sends_non_game_speech_to_whisper():
    agent, b = sim_agent()
    agent.handle("game mode")
    rec = FakeRec([""] * 15 + ["[unk]"] * 3, at_end="[unk] [unk]")
    stt = FakeSTT(["game mode off"])
    sess = VoiceSession(agent, stt, FakeTTS(), game_listener=StreamingGameListener(agent.game, lambda: rec))
    feed_all(sess, np.concatenate([sil(0.3), tone(0.5), sil(0.6)]))
    assert sess.wait_idle(2)
    assert len(stt.calls) == 1 and not agent.game.active and b.snapshot()["keys"] == []


def test_session_uses_whisper_when_game_mode_is_off():
    agent, _ = sim_agent()
    rec = FakeRec(["left"] * 50)
    stt = FakeSTT(["open notes"])
    sess = VoiceSession(agent, stt, FakeTTS(), game_listener=StreamingGameListener(agent.game, lambda: rec))
    feed_all(sess, np.concatenate([sil(0.3), tone(0.5), sil(0.6)]))
    assert sess.wait_idle(2)
    assert len(stt.calls) == 1 and rec.accepted == 0


def test_broken_recogniser_falls_back_to_whisper():
    class Boom(FakeRec):
        def accept(self, pcm):
            raise RuntimeError("model file corrupt")

    agent, b = sim_agent()
    agent.handle("game mode")
    stt = FakeSTT(["left"])
    sess = VoiceSession(agent, stt, FakeTTS(), game_listener=StreamingGameListener(agent.game, lambda: Boom([])))
    feed_all(sess, np.concatenate([sil(0.3), tone(0.5), sil(0.6)]))
    assert sess.wait_idle(2)
    assert sess.game_listener is None and any(k == "error" for k, _ in sess.events)
    assert [k["combo"] for k in b.snapshot()["keys"]] == ["left"]     # Whisper path still played the move


def test_moves_during_a_hold_are_queued_in_order():
    class SlowAgent:
        def __init__(self):
            self.game = GameMode(active=True)
            self.handled, self.busy = [], False

        def handle(self, tr):
            import time
            self.handled.append(tr.text)
            time.sleep(0.05)
            return TurnResult(tr, None, [], [], "", True)

    agent = SlowAgent()
    rec = FakeRec(["right", "right jump", "right jump left"])
    sess = VoiceSession(agent, FakeSTT([]), FakeTTS(), game_listener=StreamingGameListener(agent.game, lambda: rec))
    for _ in range(15):
        sess.feed(F)
    import time
    deadline = time.time() + 2
    while len(agent.handled) < 3 and time.time() < deadline:
        time.sleep(0.01)
    assert agent.handled == ["right", "jump", "left"]


# -- real Vosk (slow) -------------------------------------------------------------------------------------------------

def _say(text, path):
    subprocess.run(["say", "-o", str(path), "--data-format=LEI16@16000", text], check=True, timeout=60)
    w = wave.open(str(path))
    return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768


@pytest.fixture(scope="module")
def real():
    if os.environ.get("VOXOS_SLOW_TESTS") != "1":
        pytest.skip("VOXOS_SLOW_TESTS=1")
    if shutil.which("say") is None or not (default_model_path() / "am").exists():
        pytest.skip("needs macOS say and the Vosk model")
    pytest.importorskip("vosk")
    from voxos.voice.game_listener import VoskRecognizer
    return lambda: VoskRecognizer(vocabulary()), lambda: VoskRecognizer(None)


class Recorder:
    """Stands in for the agent: records what the session dispatches and when (audio time)."""

    def __init__(self):
        self.game = GameMode(active=True)
        self.busy = False
        self.got: list[str] = []
        self.clock = 0.0
        self.times: list[float] = []

    def handle(self, tr):
        self.got.append(tr.text)
        self.times.append(self.clock)
        return TurnResult(tr, None, [], [], "", True)


def run_session(real, audio):
    agent, stt = Recorder(), FakeSTT(["(whisper)"])
    sess = VoiceSession(agent, stt, FakeTTS(), vad=EnergyVAD(hangover_ms=150),
                        game_listener=StreamingGameListener(agent.game, real[0], check_factory=real[1]))
    for i, f in enumerate(chunked(audio, FRAME)):
        agent.clock = (i + 1) * FRAME / SR
        sess.feed(f)
        sess.wait_idle(2)
    return agent, stt


@pytest.mark.slow
@pytest.mark.parametrize("spoken,want", [
    ("left left jump", ["left", "left", "jump"]),
    ("turn right three times", ["right 3 times"]),
    ("hold right for two seconds", ["right for 2 seconds"]),
    ("jump then shoot", ["jump", "fire"]),
    pytest.param("up up down down", ["up", "up", "down", "down"], marks=pytest.mark.xfail(
        reason="macOS say is not deterministic (about 1 render in 6 differs); on that render Vosk merges the fast "
               "repeated 'up'. A real accuracy limit on quick repeats, counted in the README numbers.", strict=False)),
])
def test_real_vosk_streams_moves(real, tmp_path, spoken, want):
    speech = _say(spoken, tmp_path / "u.wav")
    audio = np.concatenate([sil(0.3), speech, sil(0.6)])
    agent, stt = run_session(real, audio)
    assert agent.got == want and stt.calls == [], agent.got
    if len(want) > 1:   # earlier moves fire while the later ones are still being said
        assert agent.times[0] < 0.3 + speech.size / SR, agent.times


@pytest.mark.slow
@pytest.mark.parametrize("spoken", ["open safari please", "game mode off", "what is my score",
                                    "click the start button",
                                    pytest.param("click play", marks=pytest.mark.xfail(
                                        reason="known limit: game mode's 150 ms end-of-utterance pause splits this into "
                                               "'click' + 'play', and a lone 'play' is a game word. The Whisper-only "
                                               "game mode did the same.", strict=False)),
                                    "turn the volume down",
                                    "take a screenshot", "pause the music"])
def test_real_vosk_leaves_commands_to_whisper(real, tmp_path, spoken):
    audio = np.concatenate([sil(0.3), _say(spoken, tmp_path / "u.wav"), sil(0.6)])
    agent, stt = run_session(real, audio)
    assert agent.got == ["(whisper)"] and len(stt.calls) == 1, agent.got


def test_no_flush_while_nothing_was_said():
    """Flushing an empty segment resets Vosk's adaptation and hurt accuracy on real audio ('up up' -> 'up')."""
    lst, rec, _ = listener([])
    for _ in range(50):
        lst.feed(F, speaking=False)
    assert rec.finals == 0
