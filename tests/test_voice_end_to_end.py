"""Real audio in, real desktop state out: macOS `say` speaks a request, local Whisper transcribes it, the trained
router + rule planner act on the simulated desktop. Slow (loads Whisper); run with VOXOS_SLOW_TESTS=1."""

import shutil
import subprocess
import wave

import numpy as np
import pytest

pytestmark = pytest.mark.slow


def speak_to_array(text, path):
    subprocess.run(["say", "-o", str(path), "--data-format=LEI16@16000", text], check=True, timeout=60)
    w = wave.open(str(path))
    return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768


@pytest.fixture(scope="module")
def stt():
    if shutil.which("say") is None:
        pytest.skip("needs macOS say")
    from voxos.voice.stt import MlxWhisperSTT
    s = MlxWhisperSTT()
    s.warmup()
    return s


@pytest.mark.parametrize("spoken,check", [
    ("okay so open a terminal and start a new claude session in the opengrid folder, then turn the volume down to "
     "like twenty and search for b200 prices",
     lambda s: s["volume"] == 20 and s["claude_sessions"] and "opengrid" in s["claude_sessions"][0]["path"]
     and any("b200" in t["url"].lower() for t in s["browser"]["tabs"])),
    ("um can you open spotify and play some music", lambda s: "Spotify" in s["running"] and s["media"]["playing"]),
    ("make a note called groceries", lambda s: any("groceries" in n["title"].lower() for n in s["notes"])),
])
def test_spoken_request_changes_the_desktop(stt, tmp_path, spoken, check):
    from voxos.agent.loop import Agent
    from voxos.agent.rules import RulePlanner
    from voxos.eval.benchmark import BENCH_FOLDERS, sim_setup
    from voxos.executors.registry import ToolRegistry
    from voxos.executors.safety import SafetyPolicy
    from voxos.executors.sim import SimBackend
    from voxos.nlu.router import LocalRouter

    audio = speak_to_array(spoken, tmp_path / "u.wav")
    heard = stt.transcribe(audio, 16000)
    b = SimBackend(sim_setup(None))
    agent = Agent(router=LocalRouter(), planners={"rules": RulePlanner(folders=list(BENCH_FOLDERS))},
                  registry=ToolRegistry(b, SafetyPolicy("normal"), confirm=lambda *a: True, sleep=lambda s: None),
                  mode="rules")
    r = agent.handle(heard)
    assert r.success, (heard.text, r.spoken_reply)
    assert check(b.snapshot()), (heard.text, b.snapshot())


def test_threaded_voice_session_uses_the_router(stt, tmp_path):
    """The live loop: mic audio -> VoiceSession -> agent.handle on a worker thread. The first live run failed here:
    the router raised on the worker thread, so every request fell through to the LLM."""
    from voxos.agent.loop import Agent
    from voxos.agent.rules import RulePlanner
    from voxos.eval.benchmark import BENCH_FOLDERS, sim_setup
    from voxos.executors.registry import ToolRegistry
    from voxos.executors.safety import SafetyPolicy
    from voxos.executors.sim import SimBackend
    from voxos.nlu.router import LocalRouter
    from voxos.voice.audio import chunked
    from voxos.voice.session import VoiceSession
    from voxos.voice.tts import FakeTTS
    from voxos.voice.vad import EnergyVAD

    b = SimBackend(sim_setup(None))
    agent = Agent(router=LocalRouter(), planners={"rules": RulePlanner(folders=list(BENCH_FOLDERS))},
                  registry=ToolRegistry(b, SafetyPolicy("normal"), confirm=lambda *a: True, sleep=lambda s: None),
                  mode="rules")
    sess = VoiceSession(agent, stt, FakeTTS(), vad=EnergyVAD())
    silence = np.zeros(8000, np.float32)
    audio = np.concatenate([silence, speak_to_array("open safari", tmp_path / "a.wav"), silence, silence])
    for f in chunked(audio, 320):
        sess.feed(f)
    assert sess.wait_idle(10)
    errors = [p for k, p in sess.events if k == "error"]
    assert not errors, errors
    assert sess.results and sess.results[-1].success and sess.results[-1].plans[0].source == "rules"
    assert "Safari" in b.snapshot()["running"]


@pytest.mark.parametrize("spoken,want", [("open safari and search for b200 prices", {"safari", "b200", "prices"}),
                                         ("make a note called groceries", {"note", "groceries"})])
def test_hybrid_stt_on_real_audio(tmp_path, spoken, want):
    """The default speech engine (Parakeet, Whisper turbo when unsure) on real audio, and silence stays silent."""
    if shutil.which("say") is None:
        pytest.skip("needs macOS say")
    from voxos.voice.stt import HybridSTT
    h = HybridSTT()
    words = set(h.transcribe(speak_to_array(spoken, tmp_path / "h.wav")).text.lower().replace(",", "").replace(".", "").split())
    assert want <= words, words
    assert h.transcribe(np.zeros(32000, np.float32)).text.strip() == ""
