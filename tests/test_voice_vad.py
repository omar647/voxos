import numpy as np
import pytest

from voxos.voice.audio import MicStream, chunked, utterances
from voxos.voice.vad import EnergyVAD, frame_features

SR = 16000
rng = np.random.default_rng(0)


def silence(s):
    return np.zeros(int(SR * s), np.float32)


def tone(s, f=220.0, amp=0.3):
    t = np.arange(int(SR * s)) / SR
    # voiced-like: fundamental + harmonics, slow amplitude modulation
    x = np.sin(2 * np.pi * f * t) + 0.4 * np.sin(2 * np.pi * 2 * f * t) + 0.2 * np.sin(2 * np.pi * 3 * f * t)
    return (amp * x / 1.6 * (0.8 + 0.2 * np.sin(2 * np.pi * 3 * t))).astype(np.float32)


def noise(s, amp=0.05):
    return (amp * rng.standard_normal(int(SR * s))).astype(np.float32)


def cat(*parts):
    return np.concatenate(parts)


def close(a, b, tol=0.05):
    return abs(a - b) <= tol


def test_features():
    db, z = frame_features(tone(0.02))
    assert db > -20 and z < 0.1
    db, z = frame_features(noise(0.02, 0.2))
    assert z > 0.35
    assert frame_features(silence(0.02))[0] == -100.0


def test_two_segments_with_correct_boundaries():
    audio = cat(silence(0.5), tone(0.8), silence(0.7), tone(0.6, f=180), silence(0.6))
    segs = EnergyVAD().segments(audio)
    assert len(segs) == 2
    (s1, e1), (s2, e2) = segs
    assert close(s1, 0.5) and close(e1, 1.3)
    assert close(s2, 2.0) and close(e2, 2.6)


def test_ignores_broadband_noise():
    audio = cat(silence(0.3), noise(1.0, 0.1), silence(0.3), noise(0.5, 0.3), silence(0.3))
    assert EnergyVAD().segments(audio) == []


def test_speech_over_background_noise():
    bg = noise(3.0, 0.01)
    sp = cat(silence(1.0), tone(1.0), silence(1.0))
    segs = EnergyVAD().segments(bg + sp)
    assert len(segs) == 1 and close(segs[0][0], 1.0) and close(segs[0][1], 2.0)


def test_short_click_ignored():
    audio = cat(silence(0.5), tone(0.04), silence(0.5))
    assert EnergyVAD(min_speech_ms=100).segments(audio) == []


def test_hangover_bridges_short_pauses():
    audio = cat(silence(0.3), tone(0.5), silence(0.2), tone(0.5), silence(0.8))
    segs = EnergyVAD(hangover_ms=350).segments(audio)
    assert len(segs) == 1 and close(segs[0][0], 0.3) and close(segs[0][1], 1.5)
    segs = EnergyVAD(hangover_ms=100).segments(audio)
    assert len(segs) == 2


def test_preroll_and_hangover_in_audio():
    audio = cat(silence(0.5), tone(0.5), silence(1.0))
    vad = EnergyVAD(preroll_ms=200, hangover_ms=300, min_speech_ms=100, frame_ms=20)
    us = list(utterances(chunked(audio, 512), vad))
    assert len(us) == 1
    u = us[0]
    expected = 0.2 + 0.5 + 0.3          # pre-roll + speech + hangover
    assert close(len(u.audio) / SR, expected, 0.06)
    # the pre-roll is (near) silent, the speech part is loud
    assert np.abs(u.audio[: int(0.15 * SR)]).max() < 1e-3
    assert np.abs(u.audio[int(0.25 * SR): int(0.6 * SR)]).max() > 0.1


def test_streaming_chunk_sizes_agree():
    audio = cat(silence(0.4), tone(0.6), silence(0.6), tone(0.4), silence(0.6))
    a = EnergyVAD().segments(audio)
    for block in (160, 333, 1024, 4096):
        vad = EnergyVAD()
        got = [(u.start_s, u.end_s) for u in utterances(chunked(audio, block), vad)]
        assert got == a


def test_flush_and_in_speech():
    vad = EnergyVAD()
    vad.feed(silence(0.2))
    assert not vad.in_speech
    vad.feed(tone(0.3))
    assert vad.in_speech
    u = vad.flush()
    assert u is not None and not vad.in_speech and close(u.start_s, 0.2)
    assert vad.flush() is None


def test_max_utterance_length():
    us = list(utterances(chunked(cat(silence(0.2), tone(3.0), silence(0.5))), EnergyVAD(max_utterance_s=1.0)))
    assert len(us) >= 2 and us[0].duration_s <= 1.05


class FakeInputStream:
    instances = []

    def __init__(self, **kw):
        self.kw = kw
        self.started = self.closed = False
        FakeInputStream.instances.append(self)

    def start(self):
        self.started = True
        cb = self.kw["callback"]
        for block in chunked(cat(silence(0.3), tone(0.5), silence(0.6)), self.kw["blocksize"]):
            cb(block.reshape(-1, 1), len(block), None, None)

    def stop(self):
        pass

    def close(self):
        self.closed = True


def test_mic_stream_with_injected_stream():
    import threading
    stop = threading.Event()
    with MicStream(stream_factory=FakeInputStream) as mic:
        s = FakeInputStream.instances[-1]
        assert s.kw["samplerate"] == 16000 and s.kw["channels"] == 1 and s.started
        frames = []
        for f in mic.frames(stop, timeout=0.01):
            frames.append(f)
            if len(frames) * 320 >= int(1.4 * SR):
                break
    assert s.closed
    us = list(utterances(frames))
    assert len(us) == 1 and close(us[0].start_s, 0.3)


@pytest.mark.parametrize("frame_ms", [10, 20, 30])
def test_frame_sizes(frame_ms):
    audio = cat(silence(0.5), tone(0.7), silence(0.7))
    segs = EnergyVAD(frame_ms=frame_ms).segments(audio)
    assert len(segs) == 1 and close(segs[0][0], 0.5) and close(segs[0][1], 1.2)


def test_quieter_voices_after_the_speaker_stops_end_the_utterance():
    """Other people talking further from the mic kept the utterance open until the room went quiet, so the
    transcript came seconds after the speaker stopped. Voices 18 dB under the speaker now end it."""
    room = tone(4.0, f=150.0, amp=0.3 * 10 ** (-18 / 20))
    audio = cat(silence(0.5), tone(1.0, amp=0.3) + room[:SR], room[SR:], silence(0.5))
    old = EnergyVAD(end_drop_db=None)
    assert len(old.feed(audio)) == 1 and old.segments(audio)[0][1] > 3.9      # held open by the room
    v, fired = EnergyVAD(), []
    for i, f in enumerate(chunked(audio, 320)):
        if v.feed(f):
            fired.append((i + 1) * 320 / SR)
    assert fired and 1.5 < fired[0] < 2.3                                     # ~0.6 s after the speaker stopped


def test_relative_end_keeps_a_quiet_room_and_pauses_as_before():
    audio = cat(silence(0.5), tone(0.6), silence(0.25), tone(0.3, amp=0.1), silence(1.0))
    us = EnergyVAD().feed(audio)
    assert len(us) == 1 == len(EnergyVAD(end_drop_db=None).segments(audio))
    assert us[0].start_s - 0.2 + us[0].audio.size / SR > 1.65                  # the soft word is in the audio


def test_main_speaker_keeps_speaker_cuts_room():
    from voxos.voice.vad import main_speaker
    room = 0.3 * 10 ** (-12 / 20)
    x = cat(tone(1.0, amp=room), tone(0.8), tone(1.5, amp=room))
    y = main_speaker(x)
    assert 0.8 * SR <= y.size <= (0.8 + 0.2 + 0.35 + 0.25) * SR


def test_main_speaker_leaves_silence_and_quiet_tails_alone():
    from voxos.voice.vad import main_speaker
    x = cat(silence(0.5), tone(0.8), silence(0.8))
    assert main_speaker(x).size == x.size        # nothing but silence around the speaker: unchanged
    soft = cat(silence(0.2), tone(0.8), tone(0.3, amp=0.3 * 10 ** (-14 / 20)), silence(0.4))
    assert main_speaker(soft).size == soft.size  # the speaker trailing off inside the end pad is kept
    assert main_speaker(tone(0.1)).size == int(0.1 * SR)


def test_level_window_ends_on_room_voices():
    room = 0.3 * 10 ** (-10 / 20)                # other voices 10 dB under the speaker: pass the 12 dB frame test
    audio = cat(silence(0.3), tone(1.0), tone(3.0, f=170, amp=room), silence(0.5))
    held = EnergyVAD(end_drop_db=12, level_window_ms=0, level_decay_db_s=3).segments(audio)    # the old rule
    quick = EnergyVAD().segments(audio)
    assert held[0][1] > 4.0 and len(quick) >= 1 and quick[0][1] < 1.5


def test_pause_and_close_api():
    vad = EnergyVAD()
    vad.feed(cat(silence(0.3), tone(0.5), silence(0.2)))
    assert vad.in_speech and 150 <= vad.pause_ms <= 220
    assert vad.pending().size > 0.5 * SR
    u = vad.close()
    assert u is not None and not vad.in_speech and vad.close() is None
