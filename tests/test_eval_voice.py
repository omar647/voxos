import numpy as np

from voxos.eval.benchmark import Task
from voxos.eval.voice import SR, frames, make_conditions, pct, rms, speech_span, stage_table, stream, voice_tasks


def tone(seconds, amp=0.3):
    t = np.arange(int(SR * seconds)) / SR
    return (amp * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def test_speech_span_finds_the_spoken_part():
    x = np.concatenate([np.zeros(SR // 2, np.float32), tone(1.0), np.zeros(SR, np.float32)])
    start, end = speech_span(x)
    assert abs(start - 0.5) < 0.02 and abs(end - 1.5) < 0.02
    assert speech_span(np.zeros(SR, np.float32)) == (0.0, 0.0)


def test_frames_cover_the_clip_in_30ms_blocks():
    fs = list(frames(np.zeros(SR + 100, np.float32), 30))
    assert all(f.size == 480 for f in fs[:-1]) and sum(f.size for f in fs) == SR + 100


def test_stream_paces_frames_like_a_mic_and_catches_up_after_a_stall():
    now = [0.0]
    delivered = []

    def sleep(s):
        now[0] += s

    def feed(f):
        delivered.append(now[0])
        if len(delivered) == 2:
            now[0] += 0.1        # a slow transcription: the next frames are already waiting

    stream(feed, np.zeros(480 * 6, np.float32), 30, realtime=True, sleep=sleep, clock=lambda: now[0])
    assert np.allclose(delivered[:2], [0.03, 0.06])
    assert np.isclose(delivered[2], 0.16) and np.isclose(delivered[3], 0.16) and np.isclose(delivered[5], 0.18)


def test_conditions_keep_length_and_levels():
    rng = np.random.default_rng(0)
    x = np.concatenate([np.zeros(SR // 4, np.float32), tone(1.0), np.zeros(SR // 4, np.float32)])
    c = make_conditions(x, [tone(3.0, 0.1), tone(3.0, 0.2)], rng)
    assert {k: v.size for k, v in c.items()} == {"clean": x.size, "chatter": x.size, "quiet": x.size}
    assert 20 < 20 * np.log10(rms(x) / rms(c["quiet"])) < 28


def test_pct_and_stage_table():
    assert pct([3, 1, 2, 4], 0.5) == 2 and pct([3, 1, 2, 4], 0.95) == 4 and pct([], 0.5) == 0.0
    rows = [{"a": 0.1}, {"a": 0.3}, {"a": None}]
    table = stage_table(rows, [("a", "A"), ("b", "B")])
    assert "| A | 2 | 100 ms | 300 ms | 300 ms |" in table and "| B | 0 | - | - | - |" in table


def test_voice_tasks_keeps_one_breath_plain_tasks():
    ts = [Task("a", ["open safari"], tags=["simple"]),
          Task("b", ["one", "two"], tags=["simple"]),
          Task("c", ["delete it"], tags=["safety"]),
          Task("d", ["text mom"], tags=["simple"], answers=["hi"]),
          Task("e", ["quit slack"], tags=["simple"], confirm="deny"),
          Task("f", [" ".join(["word"] * 20)], tags=["chain"])]
    assert [t.id for t in voice_tasks(ts)] == ["a"]


def test_keep_resident_wires_the_loaded_model_memory(monkeypatch):
    import sys
    import types

    from voxos.voice.stt import keep_resident
    calls = []
    fake = types.SimpleNamespace(get_active_memory=lambda: 1000, set_wired_limit=calls.append)
    monkeypatch.setitem(sys.modules, "mlx.core", fake)
    monkeypatch.setitem(sys.modules, "mlx", types.SimpleNamespace(core=fake))
    assert keep_resident() == 1100 and calls == [1100]

    def refuse(n):
        raise ValueError("over the system limit")
    fake.set_wired_limit = refuse
    assert keep_resident() == 0


def test_with_pauses():
    from voxos.eval.voice import with_pauses
    assert with_pauses("open safari and go to github.com", 0.5) == "open safari [[slnc 500]] and go to github.com"
    assert with_pauses("go to x.com, then mute", 0.4) == "go to x.com, [[slnc 400]] then mute"
    assert with_pauses("set the volume to 20", 0.5) == "set the [[slnc 500]] volume to 20"
    assert with_pauses("mute", 0.5) == "mute" and with_pauses("open safari", 0) == "open safari"
