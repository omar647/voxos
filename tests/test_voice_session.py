import threading
import time

import numpy as np
import pytest

from voxos.core.types import Transcript, TurnResult
from voxos.voice.audio import chunked
from voxos.voice.session import VoiceSession, parse_yes
from voxos.voice.stt import FakeSTT, MlxWhisperSTT
from voxos.voice.tts import FakeTTS, SayTTS

SR = 16000


def tone(s, amp=0.3):
    t = np.arange(int(SR * s)) / SR
    return (amp * np.sin(2 * np.pi * 200 * t)).astype(np.float32)


def sil(s):
    return np.zeros(int(SR * s), np.float32)


class FakeAgent:
    """handle() blocks until released or cancelled, like a long-running turn."""

    def __init__(self, block=False):
        self.block = block
        self.handled: list[str] = []
        self.cancelled = threading.Event()
        self.release = threading.Event()
        self.started = threading.Event()
        self.busy = False

    def handle(self, tr):
        self.busy = True
        self.handled.append(tr.text)
        self.started.set()
        try:
            if self.block:
                while not (self.cancelled.is_set() or self.release.is_set()):
                    time.sleep(0.005)
            reply = "Okay, stopped." if self.cancelled.is_set() else f"did {tr.text}"
            return TurnResult(tr, None, [], [], reply, not self.cancelled.is_set())
        finally:
            self.busy = False

    def cancel(self):
        self.cancelled.set()
        return True


def feed_all(sess, audio, block=320):
    for f in chunked(audio, block):
        sess.feed(f)


def test_utterance_to_agent_to_tts():
    agent, tts = FakeAgent(), FakeTTS()
    sess = VoiceSession(agent, FakeSTT(["open safari"]), tts)
    feed_all(sess, np.concatenate([sil(0.3), tone(0.6), sil(0.6)]))
    assert sess.wait_idle(2)
    assert agent.handled == ["open safari"] and tts.spoken == ["did open safari"]
    kinds = [k for k, _ in sess.events]
    assert kinds[:1] == ["transcript"] and "result" in kinds


def test_barge_in_stop_cancels_agent_and_tts():
    agent, tts = FakeAgent(block=True), FakeTTS(seconds_per_utterance=5)
    stt = FakeSTT(["open safari and do a lot", "stop"])
    sess = VoiceSession(agent, stt, tts, full_duplex=True)     # headphones: talking over VoxOS is allowed
    feed_all(sess, np.concatenate([sil(0.3), tone(0.5), sil(0.5)]))
    assert agent.started.wait(1) and sess.agent_busy
    tts.speak("working on it")                      # VoxOS is talking
    assert tts.speaking
    stops_before = tts.stops
    feed_all(sess, np.concatenate([sil(0.1), tone(0.3)]))
    assert ("barge_in", None) in sess.events     # speech onset stopped playback immediately
    assert tts.stops > stops_before and not tts.speaking
    feed_all(sess, sil(0.5))                        # utterance completes -> "stop"
    assert agent.cancelled.is_set()
    assert sess.wait_idle(2)
    assert agent.handled == ["open safari and do a lot"]   # "stop" was not sent as a new task
    assert ("cancel", "stop") in sess.events


def test_non_cancel_speech_while_busy_is_queued_then_handled():
    agent = FakeAgent(block=True)
    sess = VoiceSession(agent, FakeSTT(), FakeTTS())
    sess.on_text(Transcript("first"))
    assert agent.started.wait(1)
    sess.on_text(Transcript("second"))
    assert ("queued", "second") in sess.events
    agent.release.set()
    deadline = time.time() + 2
    while len(agent.handled) < 2 and time.time() < deadline:
        time.sleep(0.01)
    assert sess.wait_idle(2) and agent.handled == ["first", "second"]


def test_cancel_when_idle_just_stops_speech():
    agent, tts = FakeAgent(), FakeTTS(seconds_per_utterance=5)
    sess = VoiceSession(agent, FakeSTT(), tts)
    tts.speak("long reply")
    sess.on_text("never mind")
    assert not tts.speaking and agent.handled == [] and not agent.cancelled.is_set()


def test_empty_or_low_confidence_transcripts_ignored():
    agent = FakeAgent()
    sess = VoiceSession(agent, FakeSTT([""]), FakeTTS())
    sess.on_utterance(tone(0.3))
    sess2 = VoiceSession(agent, FakeSTT(["hi"]), FakeTTS(), min_confidence=2.0)
    sess2.on_utterance(tone(0.3))
    assert agent.handled == []


def test_ask_and_confirm_take_next_utterance():
    agent, tts = FakeAgent(), FakeTTS()
    sess = VoiceSession(agent, FakeSTT(), tts, ask_timeout=2)
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("a", sess.confirm("send the email to bob")))
    t.start()
    time.sleep(0.05)
    sess.on_text("yes please")
    t.join(2)
    assert out["a"] is True and "send the email to bob" in tts.spoken[-1]
    assert agent.handled == []                     # the answer did not become a new task
    t = threading.Thread(target=lambda: out.__setitem__("b", sess.ask("which folder?")))
    t.start()
    time.sleep(0.05)
    sess.on_text("the voxos one")
    t.join(2)
    assert out["b"] == "the voxos one"


def test_ask_timeout_returns_none():
    sess = VoiceSession(FakeAgent(), FakeSTT(), FakeTTS(), ask_timeout=0.05)
    assert sess.ask("anyone?") is None and sess.confirm("x") is False


@pytest.mark.parametrize("t,yes", [("yes", True), ("yeah do it", True), ("sure", True), ("no", False),
                                   ("don't", False), ("no, never mind", False), ("hmm", False), ("", False)])
def test_parse_yes(t, yes):
    assert parse_yes(t) is yes


def test_push_to_talk_only_listens_while_held():
    held = {"v": False}
    agent = FakeAgent()
    sess = VoiceSession(agent, FakeSTT(["open notes"]), FakeTTS(), push_to_talk=lambda: held["v"])
    feed_all(sess, np.concatenate([sil(0.2), tone(0.5), sil(0.5)]))   # not held: ignored
    assert agent.handled == []
    held["v"] = True
    feed_all(sess, np.concatenate([sil(0.1), tone(0.4)]))              # held, speaking
    held["v"] = False
    sess.feed(sil(0.02))                                                 # release closes the utterance
    assert sess.wait_idle(2) and agent.handled == ["open notes"]


def test_agent_exception_does_not_kill_loop():
    class Bad(FakeAgent):
        def handle(self, tr):
            raise RuntimeError("boom")
    sess = VoiceSession(Bad(), FakeSTT(), FakeTTS())
    sess.on_text("x")
    assert sess.wait_idle(2) and any(k == "error" for k, _ in sess.events)


def test_run_flushes_at_end():
    agent = FakeAgent()
    sess = VoiceSession(agent, FakeSTT(["play music"]), FakeTTS())
    sess.run(chunked(np.concatenate([sil(0.2), tone(0.5)])))
    assert sess.wait_idle(2) and agent.handled == ["play music"]


# -- STT / TTS ------------------------------------------------------------------------------------------------------
def test_mlx_whisper_stt_with_injected_fn():
    seen = {}

    def fake_transcribe(audio, **kw):
        seen.update(kw, n=len(audio))
        return {"text": " Open Safari. ", "segments": [{"avg_logprob": -0.1, "no_speech_prob": 0.05}]}

    stt = MlxWhisperSTT(vocabulary=["Safari", "opengrid"], transcribe_fn=fake_transcribe)
    tr = stt.transcribe(tone(1.0))
    assert tr.text == "Open Safari." and 0.8 < tr.confidence < 0.9
    assert "opengrid" in seen["initial_prompt"] and seen["path_or_hf_repo"].startswith("mlx-community/whisper")
    assert seen["temperature"] == 0.0 and seen["language"] == "en"
    stt.transcribe(np.zeros(8000, np.float32), sample_rate=8000)
    assert seen["n"] == 16000     # resampled to 16 kHz


def test_mlx_whisper_is_lazy():
    import subprocess
    import sys
    code = ("import sys; from voxos.voice.stt import MlxWhisperSTT; MlxWhisperSTT(); "
            "assert 'mlx_whisper' not in sys.modules")
    assert subprocess.run([sys.executable, "-c", code], env={"PYTHONPATH": "src"}).returncode == 0


class FakeProc:
    def __init__(self, cmd, **kw):
        self.cmd, self.killed, self.done = cmd, False, False

    def poll(self):
        return 0 if (self.killed or self.done) else None

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        self.done = True


def test_say_tts_interruptible():
    procs = []

    def popen(cmd, **kw):
        procs.append(FakeProc(cmd))
        return procs[-1]
    tts = SayTTS(voice="Samantha", rate=200, popen=popen)
    tts.speak("hello there")
    assert procs[0].cmd == ["say", "-v", "Samantha", "-r", "200", "--", "hello there"] and tts.speaking
    tts.speak("second")                    # a new utterance kills the old one
    assert procs[0].killed and len(procs) == 2
    tts.stop()
    assert procs[1].killed and not tts.speaking
    tts.speak("")                          # nothing to say -> no process
    assert len(procs) == 2


def test_fake_tts():
    t = FakeTTS(seconds_per_utterance=10)
    t.speak("a")
    assert t.speaking and t.spoken == ["a"]
    t.stop()
    assert not t.speaking and t.stops == 1


def test_rapid_utterances_are_never_dropped():
    """Regression: the worker could see an empty queue and exit just as on_text queued behind it (it believed the
    worker was still alive), silently losing the utterance. Streaming game moves arrive microseconds apart. The
    queue below pauses before reporting "empty" to hold that window open on every turn."""
    import queue as q

    class SlowEmpty(q.Queue):
        def get_nowait(self):
            try:
                return super().get_nowait()
            except q.Empty:
                time.sleep(0.01)            # the worker decided "empty" and is preempted before it exits
                raise

    class Quick:
        busy = False

        def __init__(self):
            self.handled = []

        def handle(self, tr):
            self.handled.append(tr.text)
            return TurnResult(tr, None, [], [], "", True)

    agent = Quick()
    sess = VoiceSession(agent, FakeSTT([]), FakeTTS())
    sess._pending = SlowEmpty()
    for i in range(5):
        sess.on_text(f"move {i}")
        time.sleep(0.005)                   # lands inside the window
    deadline = time.time() + 2
    while len(agent.handled) < 5 and time.time() < deadline:
        time.sleep(0.001)
    assert agent.handled == [f"move {i}" for i in range(5)]


@pytest.mark.parametrize("junk", ["!", "...", " ", "Thank you.", "you", "Thanks for watching!", "Mm-hmm.", "'Kay.",
                                  "Hmm. Mm."])
def test_whisper_junk_is_ignored(junk):
    """Noise came back from Whisper as '!' and was sent to the planner, which asked 'could you clarify?'."""
    agent = FakeAgent()
    sess = VoiceSession(agent, FakeSTT([junk]), FakeTTS())
    feed_all(sess, np.concatenate([sil(0.3), tone(0.5), sil(0.6)]))
    assert sess.wait_idle(2) and agent.handled == []


def test_joined_words_are_split():
    from voxos.voice.stt import split_joined, DEFAULT_VOCAB
    assert split_joined("OpenSafari.", DEFAULT_VOCAB) == "Open Safari."
    assert split_joined("QuitSpotify and OpenNotes", DEFAULT_VOCAB) == "Quit Spotify and Open Notes"
    assert split_joined("VoxOS is open", DEFAULT_VOCAB) == "VoxOS is open"
    assert split_joined("open the Terminal", DEFAULT_VOCAB) == "open the Terminal"


# -- echo: VoxOS hearing itself on laptop speakers ------------------------------------------------------------------

def test_own_voice_is_not_heard_while_speaking():
    """Live bug: its spoken 'Should I...?' came back through the mic as the answer, and its 'Okay' as a new request."""
    agent, tts = FakeAgent(), FakeTTS(seconds_per_utterance=5)
    stt = FakeSTT(["Should I?"])
    sess = VoiceSession(agent, stt, tts)
    tts.speak("Should I type Arsalan?")
    feed_all(sess, np.concatenate([sil(0.3), tone(0.6), sil(0.6)]))
    assert stt.calls == [] and agent.handled == []
    assert ("barge_in", None) not in sess.events and tts.speaking      # it didn't interrupt itself either


def test_echo_tail_after_speech_is_ignored_then_listening_resumes():
    agent, tts = FakeAgent(), FakeTTS()
    stt = FakeSTT(["open notes"])
    sess = VoiceSession(agent, stt, tts, echo_tail_s=0.4)
    tts._until = time.monotonic() + 10       # speaking
    feed_all(sess, sil(0.1))
    tts._until = 0.0                          # just finished: the room still rings for a moment
    feed_all(sess, tone(0.3))                 # reverb / tail of its own voice
    assert stt.calls == []
    feed_all(sess, np.concatenate([sil(0.5), tone(0.6), sil(0.6)]))     # the user, after the tail
    assert sess.wait_idle(2) and agent.handled == ["open notes"]


def test_confirmation_answer_is_the_users_not_the_echo():
    """ask(): the question is spoken (echo ignored), then the user's 'yes' is the answer."""
    agent, tts = FakeAgent(), FakeTTS(seconds_per_utterance=0.3)
    stt = FakeSTT(["yes"])
    sess = VoiceSession(agent, stt, tts, ask_timeout=3, echo_tail_s=0.2)
    out = []
    t = threading.Thread(target=lambda: out.append(sess.confirm("type Arsalan")))
    t.start()
    time.sleep(0.05)
    for f in chunked(np.concatenate([tone(0.2)]), 320):      # its own question, heard while speaking
        sess.feed(f)
    time.sleep(0.5)                                           # question over, tail over
    feed_all(sess, np.concatenate([sil(0.3), tone(0.4), sil(0.6)]))
    t.join(3)
    assert out == [True] and stt.calls and len(stt.calls) == 1


def test_full_duplex_still_allows_barge_in():
    agent, tts = FakeAgent(), FakeTTS(seconds_per_utterance=5)
    sess = VoiceSession(agent, FakeSTT(["stop"]), tts, full_duplex=True)
    tts.speak("a long reply")
    feed_all(sess, np.concatenate([sil(0.3), tone(0.4)]))
    assert ("barge_in", None) in sess.events and not tts.speaking


def test_low_confidence_is_ignored_and_reported():
    """Live: 'Thank you. (0.11)' and 'Ooh. (0.21)' reached the planner, which invented actions for them."""
    class Low(FakeSTT):
        def transcribe(self, audio, sample_rate=16000):
            tr = super().transcribe(audio, sample_rate)
            return Transcript(tr.text, confidence=0.2)

    agent = FakeAgent()
    sess = VoiceSession(agent, Low(["open safari"]), FakeTTS())
    feed_all(sess, np.concatenate([sil(0.3), tone(0.5), sil(0.6)]))
    assert sess.wait_idle(2) and agent.handled == []
    assert [k for k, _ in sess.events] == ["ignored"]


def test_short_answer_accepted_at_low_confidence_while_asking():
    class Low(FakeSTT):
        def transcribe(self, audio, sample_rate=16000):
            tr = super().transcribe(audio, sample_rate)
            return Transcript(tr.text, confidence=0.2)

    sess = VoiceSession(FakeAgent(), Low(["yes"]), FakeTTS(), ask_timeout=3, echo_tail_s=0.0)
    out = []
    t = threading.Thread(target=lambda: out.append(sess.ask("Send it?")))
    t.start()
    time.sleep(0.05)
    feed_all(sess, np.concatenate([sil(0.3), tone(0.4), sil(0.6)]))
    t.join(3)
    assert out == ["yes"]


# -- wake word ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("said,want", [
    ("Vox, open Safari.", "open Safari."), ("Hey Vox open notes", "open notes"), ("VoxOS: quit spotify", "quit spotify"),
    ("Vox OS turn it down", "turn it down"), ("Box, text Arsalan hi", "text Arsalan hi"), ("Vox.", ""), ("vox", ""),
    ("Alexis, and she's pregnant.", None), ("I love the cute room.", None), ("Voxel art is cool", None),
    ("open safari", None),
    # sound-alikes count only before a request
    ("Fox, can you open notes", "can you open notes"), ("Box it up and send it back tomorrow.", None),
    ("Fox News had it on all night.", None), ("Box, the one on the left.", None), ("Box.", None),
])
def test_strip_wake_word(said, want):
    from voxos.voice.session import strip_wake_word
    assert strip_wake_word(said) == want


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def say_into(sess, n=1):
    for _ in range(n):
        feed_all(sess, np.concatenate([sil(0.3), tone(0.5), sil(0.6)]))
        sess.wait_idle(2)


def test_wake_word_filters_other_peoples_speech():
    """Live: the mic test recorded the room ('Alexis, and she's pregnant'), and every bit of chatter became a request."""
    agent, clock = FakeAgent(), Clock()
    stt = FakeSTT(["Alexis, and she's pregnant.", "Be somebody I can get to, bro.", "Vox, open Safari."])
    sess = VoiceSession(agent, stt, FakeTTS(), wake_words=True, clock=clock, echo_tail_s=0.0)
    say_into(sess, 3)
    assert agent.handled == ["open Safari."]
    assert sum(k == "ignored" for k, _ in sess.events) == 2


def test_follow_up_needs_no_wake_word_until_the_window_closes():
    agent, clock = FakeAgent(), Clock()
    stt = FakeSTT(["Vox open notes", "and make a note called ideas", "random chatter"])
    sess = VoiceSession(agent, stt, FakeTTS(), wake_words=True, follow_up_s=8, clock=clock, echo_tail_s=0.0)
    say_into(sess, 1)
    clock.t += 5
    say_into(sess, 1)                    # within 8 s of the reply: a follow-up
    clock.t += 20
    say_into(sess, 1)                    # long after: chatter again
    assert agent.handled == ["open notes", "and make a note called ideas"]


def test_wake_word_alone_answers_and_listens():
    agent, clock, tts = FakeAgent(), Clock(), FakeTTS()
    sess = VoiceSession(agent, FakeSTT(["Vox.", "open safari"]), tts, wake_words=True, clock=clock, echo_tail_s=0.0)
    say_into(sess, 2)
    assert tts.spoken[0] == "Yes?" and agent.handled == ["open safari"]


def test_answers_and_game_moves_need_no_wake_word():
    from voxos.game import GameMode
    agent, clock = FakeAgent(), Clock()
    agent.game = GameMode(active=True)
    sess = VoiceSession(agent, FakeSTT(["left left jump"]), FakeTTS(), wake_words=True, clock=clock, echo_tail_s=0.0)
    say_into(sess, 1)
    assert agent.handled == ["left left jump"]
    sess2 = VoiceSession(FakeAgent(), FakeSTT(["yes"]), FakeTTS(), wake_words=True, clock=Clock(), ask_timeout=3,
                         echo_tail_s=0.0)
    out = []
    t = threading.Thread(target=lambda: out.append(sess2.ask("Send it?")))
    t.start()
    time.sleep(0.05)
    say_into(sess2, 1)
    t.join(3)
    assert out == ["yes"]


def test_unclear_confirmation_is_asked_again():
    """Live: 'Text.' was taken as the answer to 'Should I...?' and counted as no."""
    tts = FakeTTS()
    sess = VoiceSession(FakeAgent(), FakeSTT([]), tts)
    answers = iter(["Text.", "yes"])
    sess.ask = lambda q: (tts.spoken.append(q), next(answers))[1]
    assert sess.confirm("send it") is True
    assert tts.spoken[-1] == "Sorry, was that a yes or a no?"
    answers2 = iter(["mumble", "hmm"])
    sess.ask = lambda q: next(answers2)
    assert sess.confirm("send it") is False


# -- speech models ----------------------------------------------------------------------------------------------------

def test_hybrid_uses_the_second_pass_only_when_unsure():
    from voxos.voice.stt import HybridSTT

    class M:
        def __init__(self, text, conf):
            self.text, self.conf, self.calls = text, conf, 0

        def transcribe(self, a, sr=16000):
            self.calls += 1
            return Transcript(self.text, confidence=self.conf)

    a = np.zeros(16000, np.float32)
    first, second = M("open safari", 0.95), M("open safari please", 0.8)
    h = HybridSTT(first, second)
    assert h.transcribe(a).text == "open safari" and second.calls == 0          # sure: one fast pass
    first.conf = 0.6
    assert h.transcribe(a).text == "open safari please" and second.calls == 1   # unsure: the second pass decides
    first.text, first.conf = "", 0.0
    assert h.transcribe(a).text == "" and second.calls == 1                     # noise: never escalated


def test_auto_gain_only_raises_quiet_speech():
    from voxos.voice.stt import auto_gain
    t = np.arange(16000) / 16000
    quiet = (0.003 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    loud = (0.5 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    assert auto_gain(quiet).max() > 10 * quiet.max()
    assert auto_gain(quiet).max() <= quiet.max() * 10 ** (26 / 20) + 1e-6           # capped at +26 dB
    assert np.array_equal(auto_gain(loud), loud)
    assert np.array_equal(auto_gain(np.zeros(16000, np.float32)), np.zeros(16000, np.float32))


def test_make_stt_picks_the_engine():
    from voxos.voice.stt import HybridSTT, MlxWhisperSTT, ParakeetSTT, make_stt
    assert isinstance(make_stt("hybrid"), HybridSTT)
    assert isinstance(make_stt("mlx-community/parakeet-tdt-0.6b-v2"), ParakeetSTT)
    assert isinstance(make_stt("mlx-community/whisper-small.en-mlx"), MlxWhisperSTT)


def test_backend_speech_mutes_the_mic():
    """Live: the agent's `say` tool spoke through the backend, the mic stayed open, and VoxOS answered itself."""
    from voxos.executors.sim import SimBackend
    agent, tts = FakeAgent(), FakeTTS(seconds_per_utterance=5)
    stt = FakeSTT(["I can read text from the screen"])
    sess = VoiceSession(agent, stt, tts)
    b = SimBackend()
    sess.attach_backend(b)
    threading.Thread(target=lambda: b.speak("I can read text from the screen"), daemon=True).start()
    time.sleep(0.05)
    feed_all(sess, np.concatenate([sil(0.3), tone(0.6), sil(0.6)]))
    assert tts.spoken == ["I can read text from the screen"] and stt.calls == [] and agent.handled == []


def test_unfinished_sentence_keeps_listening_through_a_longer_pause():
    agent, tts = FakeAgent(), FakeTTS()
    stt = FakeSTT(["Open.", "Open Safari."])
    sess = VoiceSession(agent, stt, tts, unfinished=lambda t: t == "Open.")
    feed_all(sess, np.concatenate([sil(0.3), tone(0.4), sil(0.6)]))   # past the 350 ms hangover
    assert agent.handled == [] and sess.vad.in_speech                   # "Open." is not the end
    assert any(k == "hold" for k, _ in sess.events)
    feed_all(sess, np.concatenate([tone(0.4), sil(0.8)]))
    assert sess.wait_idle(2) and agent.handled == ["Open Safari."]


def test_unfinished_hold_runs_out():
    agent, tts = FakeAgent(), FakeTTS()
    sess = VoiceSession(agent, FakeSTT(["Open the", "Open the"]), tts, unfinished=lambda t: True, hold_ms=800)
    feed_all(sess, np.concatenate([sil(0.3), tone(0.4), sil(0.6)]))
    assert sess.vad.in_speech
    feed_all(sess, sil(0.4))
    assert sess.wait_idle(2) and agent.handled == ["Open the"]


def test_without_unfinished_the_hangover_ends_it():
    agent = FakeAgent()
    sess = VoiceSession(agent, FakeSTT(["Open.", "Safari."]), FakeTTS())
    feed_all(sess, np.concatenate([sil(0.3), tone(0.4), sil(0.6), tone(0.4), sil(0.8)]))
    assert sess.wait_idle(2) and agent.handled == ["Open.", "Safari."]


def test_partial_reused_when_utterance_ends_without_more_speech():
    agent, tts = FakeAgent(), FakeTTS()
    stt = FakeSTT(["Search for prices."])
    sess = VoiceSession(agent, stt, tts)
    feed_all(sess, np.concatenate([sil(0.3), tone(0.6), sil(0.8)]))
    assert sess.wait_idle(2)
    assert agent.handled == ["Search for prices."] and len(stt.calls) == 1


def test_partial_not_used_when_they_go_on():
    agent = FakeAgent()
    stt = FakeSTT(["Open the", "Open the notes."])
    sess = VoiceSession(agent, stt, FakeTTS())
    feed_all(sess, np.concatenate([sil(0.3), tone(0.6), sil(0.25), tone(0.5), sil(0.8)]))
    assert sess.wait_idle(2) and agent.handled == ["Open the notes."]


def test_unsure_partial_is_not_used():
    class Hybrid:
        threshold = 0.85

        def __init__(self):
            self.first = self
            self.calls = 0

        def transcribe(self, audio, sr=16000):
            self.calls += 1
            return Transcript("Open Safari.", confidence=0.5)
    agent, stt = FakeAgent(), Hybrid()
    sess = VoiceSession(agent, stt, FakeTTS(), min_confidence=0.0)
    feed_all(sess, np.concatenate([sil(0.3), tone(0.6), sil(0.8)]))
    assert sess.wait_idle(2) and agent.handled == ["Open Safari."] and stt.calls == 2


def test_trim_speaker_cuts_quieter_voices_off_the_ends():
    seen = []
    agent = FakeAgent()
    stt = FakeSTT(lambda a: seen.append(a.size) or "Open Safari.")
    room = 0.3 * 10 ** (-12 / 20)
    audio = np.concatenate([tone(1.0, room), tone(0.8), tone(1.0, room), sil(0.6)])
    VoiceSession(agent, stt, FakeTTS(), trim_speaker=False).run(chunked(audio, 320))
    VoiceSession(agent, stt, FakeTTS()).run(chunked(audio, 320))
    assert seen[1] < seen[0] - SR                # about a second of the other voices is gone


def test_fillers_inside_a_request_are_not_junk():
    from voxos.voice.stt import is_junk
    assert not is_junk("Um, open Safari.") and not is_junk("Okay, mute.") and is_junk("Um, uh.")


def test_keep_warm_runs_a_tiny_inference_when_nothing_ran():
    stt = FakeSTT(lambda a: "")
    sess = VoiceSession(FakeAgent(), stt, FakeTTS(), keep_warm_s=0.05)
    sess._last_infer -= 1
    feed_all(sess, sil(0.1))
    assert stt.calls == [8000]
    feed_all(sess, sil(0.1))
    assert stt.calls == [8000]              # not again within keep_warm_s
    off = FakeSTT(lambda a: "")
    feed_all(VoiceSession(FakeAgent(), off, FakeTTS()), sil(0.2))
    assert off.calls == []


def test_sounds_like_vox():
    from voxos.voice.wake import sounds_like_vox
    assert all(sounds_like_vox(w) for w in ["box", "fox", "voice", "boss", "vosk", "marks", "votes", "Bobs"])
    assert not any(sounds_like_vox(w) for w in ["right", "what's", "this", "yes", "the", "open", "volume"])


def test_sound_alike_wakes_only_for_a_request():
    """Parakeet hears "Vox" as "Box"/"Fox" with people talking; the same words start ordinary talk too."""
    agent, clock = FakeAgent(), Clock()
    stt = FakeSTT(["Box it up and send it back tomorrow.", "Fox News had it on all night.", "Fox, open Safari."])
    sess = VoiceSession(agent, stt, FakeTTS(), wake_words=True, clock=clock, echo_tail_s=0.0)
    for _ in range(3):
        say_into(sess, 1)
        clock.t += 30
    assert agent.handled == ["open Safari."]


def test_sound_alike_alone_listens_quietly_for_a_request():
    agent, clock, tts = FakeAgent(), Clock(), FakeTTS()
    stt = FakeSTT(["Box.", "open safari", "Box.", "the game last night was great", "Box.", "open notes"])
    sess = VoiceSession(agent, stt, tts, wake_words=True, follow_up_s=8, clock=clock, echo_tail_s=0.0)
    say_into(sess, 2)                  # maybe-wake, then a request: runs, no "Yes?"
    clock.t += 30
    say_into(sess, 2)                  # maybe-wake, then talk: ignored
    clock.t += 30
    say_into(sess, 1)
    clock.t += 20                      # too late
    say_into(sess, 1)
    assert agent.handled == ["open safari"] and "Yes?" not in tts.spoken


def test_request_without_wake_word_is_heard_again_with_more_of_the_start():
    """With people talking, the trim to the loudest speech can cut a softer "Vox," off the front."""
    agent, clock = FakeAgent(), Clock()
    stt = FakeSTT(["open safari", "Vox, open safari", "open notes", "open notes"])
    sess = VoiceSession(agent, stt, FakeTTS(), wake_words=True, clock=clock, echo_tail_s=0.0,
                        transcribe_at_pause=False)
    feed_all(sess, np.concatenate([sil(0.3), tone(1.5), sil(0.6)]))
    sess.wait_idle(2)
    clock.t += 30
    feed_all(sess, np.concatenate([sil(0.3), tone(1.5), sil(0.6)]))   # heard again, still no wake word
    sess.wait_idle(2)
    assert agent.handled == ["open safari"] and sum(k == "wake_retry" for k, _ in sess.events) == 1


def test_near_vox_neighbourhood():
    from voxos.voice.wake import is_sound_alike
    assert all(is_sound_alike(w) for w in ["Vogs", "Voffs", "Bobs", "Vars", "Voss", "fox", "max"])
    assert not any(is_sound_alike(w) for w in ["boxes", "thanks", "docs", "right", "the", "focus", "was"])
