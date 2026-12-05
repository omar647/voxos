"""Session-log distillation: mapping single-tool plans back to (intent, slots) and mixing them into training."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from voxos.nlu.distill import distill_logs, distill_records, example_from_record, find_span
from voxos.nlu.labels import validate

REPO = Path(__file__).resolve().parents[1]

LOG = [
    {"utterance": "um open safari please", "plan_source": "claude", "success": True,
     "actions": [{"tool": "open_app", "args": {"name": "Safari"}}, {"tool": "done", "args": {"summary": "ok"}}]},
    {"utterance": "turn it to fifty", "plan_source": "ollama", "success": True,
     "actions": [{"tool": "set_volume", "args": {"level": 50}}]},
    {"utterance": "go to github dot com", "plan_source": "claude", "success": True,
     "actions": [{"tool": "open_url", "args": {"url": "https://github.com"}}]},
    {"utterance": "start claude in opengrid and have it fix the tests", "plan_source": "claude", "success": True,
     "actions": [{"tool": "start_claude", "args": {"path": "~/code/opengrid", "prompt": "fix the tests"}}]},
    {"utterance": "fire up vs code", "plan_source": "rules", "success": True,
     "actions": [{"tool": "open_app", "args": {"name": "Visual Studio Code"}}]},
    {"utterance": "skip this one", "plan_source": "ollama", "success": True,
     "actions": [{"tool": "media", "args": {"action": "next"}}]},
    {"utterance": "hit command t", "plan_source": "claude", "success": True,
     "actions": [{"tool": "press_keys", "args": {"keys": "cmd+t"}}]},
    {"utterance": "make it louder", "plan_source": "claude", "success": True,
     "actions": [{"tool": "set_volume", "args": {"delta": 10}}]},
    # rejected: failed, multi-tool, value not in utterance, unmappable tool, duplicate
    {"utterance": "open slack", "plan_source": "claude", "success": False,
     "actions": [{"tool": "open_app", "args": {"name": "Slack"}}]},
    {"utterance": "open safari and mute", "plan_source": "claude", "success": True,
     "actions": [{"tool": "open_app", "args": {"name": "Safari"}}, {"tool": "set_volume", "args": {"level": 0}}]},
    {"utterance": "open my editor", "plan_source": "claude", "success": True,
     "actions": [{"tool": "open_app", "args": {"name": "Cursor"}}]},
    {"utterance": "click the send button", "plan_source": "claude", "success": True,
     "actions": [{"tool": "click", "args": {"app": "Mail", "path": "0/3/1"}}]},
    {"utterance": "UM OPEN SAFARI PLEASE", "plan_source": "claude", "success": True,
     "actions": [{"tool": "open_app", "args": {"name": "Safari"}}]},
]


def test_distill_maps_single_tool_plans():
    exs = distill_records(LOG)
    got = {e.text: (e.intents[0], [(lab, " ".join(e.tokens[s:t])) for _, lab, s, t in e.spans()]) for e in exs}
    assert got == {
        "um open safari please": ("open_app", [("app", "safari")]),
        "turn it to fifty": ("volume_set", [("level", "fifty")]),
        "go to github dot com": ("open_url", [("url", "github dot com")]),
        "start claude in opengrid and have it fix the tests": ("start_claude", [("path", "opengrid"),
                                                                               ("prompt", "fix the tests")]),
        "fire up vs code": ("open_app", [("app", "vs code")]),
        "skip this one": ("media_next", []),
        "hit command t": ("press_keys", [("keys", "command t")]),
        "make it louder": ("volume_up", []),
    }
    for e in exs:
        assert validate(e) == []
        assert e.meta["source"] == "distill"


def test_rejections():
    assert example_from_record(LOG[8]) is None     # failed
    assert example_from_record(LOG[9]) is None     # two tools
    assert example_from_record(LOG[10]) is None    # "Cursor" not said
    assert example_from_record(LOG[11]) is None    # click carries an AX path, not the spoken target
    assert example_from_record({"utterance": "", "success": True, "actions": []}) is None


def test_find_span_word_boundaries():
    assert find_span("open notes app", "app", "Notes") == (5, 10)
    assert find_span("open keynotes", "app", "Notes") is None


def test_distill_logs_file_and_train_mixing(tmp_path):
    p = tmp_path / "s1.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in LOG) + "\nnot json\n")
    exs = distill_logs([p])
    assert len(exs) == 8
    from voxos.nlu.train import TrainConfig, load_extra, train
    assert [e.text for e in load_extra([str(p)])] == [e.text for e in exs]
    cfg = TrainConfig(n_train=200, n_dev=40, n_gen=10, epochs=1, dims=32, layers=1, heads=2, mlp_dims=64,
                      extra=[str(p)], extra_repeat=2, save=False, verbose=False, warmup_steps=5)
    res = train(cfg)
    assert res["history"][0]["epoch"] == 1
    assert "temperature" in res["calibration"]


def test_train_script_cli_help():
    out = subprocess.run([sys.executable, str(REPO / "scripts" / "train_router.py"), "--help"], capture_output=True,
                         text=True, timeout=60)
    assert out.returncode == 0 and "--extra" in out.stdout


@pytest.mark.slow
def test_full_training_reproduces_shipped_quality(tmp_path):
    """Full from-scratch run (~2-4 min on an M-series Mac). VOXOS_SLOW_TESTS=1 to run."""
    from voxos.nlu.train import TrainConfig, train
    res = train(TrainConfig(out_dir=str(tmp_path / "router"), write_data=False, verbose=False))
    real = res["report"]["real"]["model"]
    assert real["intent_acc"] >= 0.93 and real["slot_f1"] >= 0.90 and real["segmentation_em"] >= 0.90
