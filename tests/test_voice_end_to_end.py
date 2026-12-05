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
