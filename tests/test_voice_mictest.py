"""voxos mic-test: word error rate, model choice and the saved config."""

import json

import numpy as np
import pytest

from voxos.core.types import Transcript
from voxos.voice import mictest


@pytest.mark.parametrize("ref,hyp,want", [
    ("open safari", "Open Safari.", 0.0),
    ("turn the volume down to twenty", "Turn the volume down to 20.", 0.0),
    ("text arsalan hi", "That's our salon high.", 1.0),       # every word wrong, plus an extra one: WER >= 1
    ("quit spotify", "quit", 0.5),
])
def test_wer(ref, hyp, want):
    got = mictest.wer(ref, hyp)
    assert got == pytest.approx(want) if want < 1 else got >= 1.0


def test_choose_prefers_accuracy_within_the_latency_budget():
    fast_bad = {"model": "small", "wer": 0.20, "median_s": 0.15}
    slow_good = {"model": "turbo", "wer": 0.05, "median_s": 0.40}
    too_slow = {"model": "huge", "wer": 0.01, "median_s": 3.0}
    assert mictest.choose([fast_bad, slow_good, too_slow]) == "turbo"
    assert mictest.choose([fast_bad, {**slow_good, "wer": 0.20}]) == "small"   # a tie goes to the faster one


def test_config_round_trip(tmp_path):
    cfg = tmp_path / "config.json"
    assert mictest.configured_model("default", cfg) == "default"
    cfg.write_text(json.dumps({"other": 1}))
    mictest.write_choice("turbo", cfg)
    assert mictest.configured_model("default", cfg) == "turbo" and json.loads(cfg.read_text())["other"] == 1


def test_evaluate_with_fake_models():
    clips = [("open safari", np.zeros(1600, np.float32)), ("quit spotify", np.zeros(1600, np.float32))]

    class S:
        def __init__(self, m):
            self.m = m

        def transcribe(self, a, sr):
            return Transcript("open safari" if self.m == "good" else "over seventy")

    res = mictest.evaluate(clips, S, models=["good", "bad"], log=lambda *_: None)
    assert res[0]["wer"] == pytest.approx(0.5) and res[1]["wer"] == pytest.approx(1.0)
    assert mictest.choose(res) == "good"


def test_wav_round_trip(tmp_path):
    a = (np.sin(np.arange(1600) / 10) * 0.5).astype(np.float32)
    mictest.save_wav(tmp_path / "x.wav", a)
    assert np.allclose(mictest.load_wav(tmp_path / "x.wav"), a, atol=1e-4)


def test_phrases_use_a_real_contact_name():
    assert any("Nikhil" in p for p in mictest.phrases("Nikhil"))


def test_recordings_of_other_people_are_not_scored():
    """The first live mic test recorded the room; both models 'failed' on speech that wasn't the prompt."""
    clips = [("open safari", None), ("quit spotify", None), ("take a screenshot", None)]
    results = [{"model": "a", "heard": ["Open Safari.", "Alexis, and she's pregnant.", "take a screen shot"]},
               {"model": "b", "heard": ["open safari", "And they're like, she's pregnant.", "take a screenshot"]}]
    keep = mictest.valid_clips(clips, results)
    assert keep == [0, 2]
    scored = mictest.restrict(clips, results, keep)
    assert scored[1]["wer"] == 0.0 and scored[0]["wer"] > 0


def test_speech_vocabulary_adds_first_names_and_apps_capped():
    from voxos.voice.stt import speech_vocabulary
    v = speech_vocabulary(["Vox", "Safari"], ["Siobhan Byrne", "Joaquin Ortiz", "siobhan x"], ["Safari", "Obsidian",
                                                                                              "System Information"])
    assert v == ["Vox", "Safari", "Siobhan", "Joaquin", "Obsidian"]
    assert len(speech_vocabulary([], [f"N{i} X" for i in range(100)], max_extra=40)) == 40


def test_normalized_wer_ignores_how_numbers_and_spelling_are_written():
    from voxos.voice.mictest import normalized_wer, wer
    assert normalized_wer("set the volume to thirty five", "Set the volume to 35.") == 0
    assert normalized_wer("open S L A C K", "Open Slack.") == 0
    assert normalized_wer("text Siobhan see you at the gym", "Text Siobhan CU at the gym.") == 0
    assert wer("set the volume to thirty five", "Set the volume to 35.") > 0
    assert normalized_wer("text Arsalan hi", "Text Arcelon hi") > 0
