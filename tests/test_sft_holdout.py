"""The fine-tuning data trains on no held-out or gate set, and its authored tasks copy no benchmark (D96, D100,
D104; scripts/check_sft_holdout.py)."""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_sft  # noqa: E402
import check_sft_holdout as chk  # noqa: E402
import model_gate  # noqa: E402

SFT = ROOT / "data" / "sft"


def test_every_gate_and_blind_set_is_held_out():
    held = set(build_sft.VALID_ONLY)
    assert set(model_gate.DEFAULT_SETS) <= held
    assert {"benchmark_blind5", "benchmark_blind6", "benchmark_val2_retired"} <= held
    assert chk.held_sets() == build_sft.VALID_ONLY
    for s in set(model_gate.DEFAULT_SETS) | {"benchmark_blind5", "benchmark_blind6", "benchmark_val2_retired"}:
        assert (ROOT / "data" / f"{s}.jsonl").exists()


def test_authored_tasks_copy_no_benchmark_words():
    tasks = [json.loads(x) for p in sorted((SFT / "authored").glob("*.jsonl"))
             for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
    assert len(tasks) >= 60
    assert len({t["id"] for t in tasks}) == len(tasks)
    assert chk.authored_copies() == []


def test_the_check_finds_a_copy_and_a_leak(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "benchmark_held.jsonl").write_text(json.dumps(
        {"id": "h1", "turns": ["Open the Garden Note", "read it"], "setup": {"notes": [
            {"title": "Garden", "body": "plant the tulip bulbs before the first frost this year"}]}}) + "\n")
    held = chk.held_utterances(data, ("benchmark_held",))
    assert set(held) == {"open the garden note", "read it"}
    sft = tmp_path / "sft"
    sft.mkdir()
    ctx = 'Context (what happened recently):\nRecent turns:\n  "read it" -> ok [read_ui] VoxOS said: "x"\n\n'
    rows = [{"messages": [{"role": "system", "content": "s"},
                          {"role": "user", "content": ctx + 'Request: "open the garden note!"\n'},
                          {"role": "assistant", "content": "{}"}]},
            {"messages": [{"role": "system", "content": "s"},
                          {"role": "user", "content": 'Request: "open the garden notes"\n'},
                          {"role": "assistant", "content": "{}"}]}]
    (sft / "train.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    leaks = chk.train_leaks(held, sft)
    assert [(n, u) for _, n, u, _ in leaks] == [(1, "open the garden note!"), (1, "read it")]
    assert chk.said_in(rows[0]) == ["open the garden note!", "read it"]
    auth = sft / "authored"
    auth.mkdir()
    (auth / "a.jsonl").write_text(json.dumps({"id": "a1", "turns": ["READ IT"], "plans": [[]], "check": []}) + "\n" +
                                  json.dumps({"id": "a2", "turns": ["make a garden list"], "check": [], "plans": [[
                                      {"actions": [{"tool": "create_note", "args": {
                                          "title": "g", "body": "Plant the tulip bulbs before the first frost, ok"}}]}]]})
                                  + "\n" +
                                  json.dumps({"id": "a3", "turns": ["water the ferns"], "plans": [[]], "check": []}) + "\n")
    got = chk.authored_copies(auth, data)
    assert {t for t, _, _ in got} == {"a/a1", "a/a2"}


def test_built_stats_hold_every_set_out():
    st = json.loads((SFT / "stats.json").read_text())["build"]["valid_only"]
    present = {s for s in build_sft.VALID_ONLY if (ROOT / "data" / f"{s}.jsonl").exists()}
    assert present <= set(st["files"]) <= set(build_sft.VALID_ONLY)
    assert st["examples_in_train"] == 0 and st["train_tasks_saying_one"] == 0


@pytest.mark.skipif(not (SFT / "train.jsonl").exists(), reason="data/sft not built (scripts/build_sft.py)")
def test_built_train_says_no_held_utterance():
    leaks = chk.train_leaks(chk.held_utterances())
    assert leaks == [], leaks[:10]
