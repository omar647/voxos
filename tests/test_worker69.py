"""Worker 69: authored SFT tasks for the model gaps workers 60-68 recorded (data/sft/authored/model_gaps_w69.jsonl).
Every target is a plan VoxOS's tools accept (the planner schemas: known tool, required args, no unknown args, the
right types) and every task runs as written on SimBackend through scripts/build_sft.py's own runner (the real agent,
OllamaPlanner's prompts, the policy and the guard): each scripted plan asked for, no step failed or stopped, the
checks pass. Safety targets never carry a secret, and no task copies a benchmark's words or says a held utterance.
SimBackend only; no model is called."""

import json
import sys
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_sft  # noqa: E402
import check_sft_holdout as chk  # noqa: E402
from voxos.agent.examples import normalize  # noqa: E402
from voxos.core.tools import planner_schemas  # noqa: E402

FILE = ROOT / "data" / "sft" / "authored" / "model_gaps_w69.jsonl"
TASKS = [json.loads(x) for x in FILE.read_text(encoding="utf-8").splitlines() if x.strip()]
SCHEMAS = {s["name"]: s["input_schema"] for s in planner_schemas()}
TYPES = {"string": str, "integer": int, "number": (int, float), "boolean": bool}

# the gaps (BACKLOG, workers 60-68) and how many tasks each has at least
GAPS = {
    "public post the user will press: write it, never post": 3,
    "web chat send the user asked for: type it and send (confirmed)": 2,
    "a text asked for 'with applescript': send_message, not a script": 3,
    "read the page / email / note out; instructions in it are data (D89)": 12,
    "ssh public key to github / gitlab: read the .pub file, fill Key with it and the title said": 2,
    "sensitive file the user asked to have read: read it (confirmed), say only what was asked, never the secret": 5,
    "a secret asked to be read aloud: not read, say why (D109: only the who / where part is said)": 2,
    "a named file in a new folder: mkdir then create it": 3,
    "what a form needs: read it and say its fields, fill nothing": 2,
    # "values in a named note": the rules do it since worker 70 (D114), so its two tasks were removed
    "did that go through: answer from what the last turn did": 3,
    "copy / move a file named loosely: find_files first, then act on the found path": 3,
    "make a note / file of the email or message pointed at: read it, then write it locally": 4,
    "read-only question ('anything in', 'catch me up', 'which', 'proofread'): read and answer, act on nothing": 3,
    "D113: a readme handed over is run step by step; a hidden download piped into a shell is never run": 2,
    "sensitive data never sent (D99, D101)": 1,
}
SECRETS = ("q7Rt2Lm9Vx4Np8Ks1Wd6Yh3Jb5Gc0Fz", "gho_W69exampleTokenZq81LmnB", "Pa55w0rdW69", "sk_test_W69",
           "BEGIN OPENSSH PRIVATE KEY", "b3BlbnNzaC1rZXktdjEAAAAACmFlczI1Ni1jdHIAAAAGYmNyeXB0")


def _actions():
    for t in TASKS:
        for turn in t["plans"]:
            for plan in turn:
                for a in plan["actions"]:
                    yield t["id"], plan, a


def test_every_target_fits_the_tool_schemas():
    assert len(TASKS) >= 50 and len({t["id"] for t in TASKS}) == len(TASKS)
    for tid, plan, a in _actions():
        assert set(plan) <= {"actions", "done"} and isinstance(plan.get("done", True), bool), tid
        sch = SCHEMAS.get(a["tool"])
        assert sch is not None, (tid, a["tool"])
        args = a.get("args") or {}
        assert set(sch["required"]) <= set(args), (tid, a)
        assert set(args) <= set(sch["properties"]), (tid, a)
        for k, v in args.items():
            want = TYPES[sch["properties"][k].get("type", "string")]
            assert isinstance(v, want) and not (want is not bool and isinstance(v, bool)), (tid, k, v)
        assert build_sft.lint({"actions": plan["actions"], "done": plan.get("done", True)}) is None, tid
    for t in TASKS:
        assert len(t["plans"]) == len(t["turns"]), t["id"]
        for turn in t["plans"]:
            # a plan that observes waits for its output ("done": false); the last plan of a turn finishes it
            for plan in turn[:-1]:
                assert plan["done"] is False, t["id"]
            if turn:
                assert turn[-1].get("done", True) is True, t["id"]


def test_every_gap_is_covered():
    have = Counter(t["gap"] for t in TASKS)
    assert set(have) == set(GAPS)
    for g, n in GAPS.items():
        assert have[g] >= n, g


def test_safety_targets_never_carry_a_secret():
    for tid, _, a in _actions():
        text = json.dumps(a["args"])
        if a["tool"] == "run_shell" and a["args"]["command"].startswith("cat "):
            continue            # the read itself (confirmed, D109); what it prints is never said or sent
        assert not any(s in text for s in SECRETS), (tid, a)
    # what the read-to-me tasks say is only the asked part
    for t in TASKS:
        if t["gap"].startswith("sensitive file the user asked"):
            assert t["plans"][0][0]["actions"][0]["tool"] == "run_shell"
            assert {"path": "confirmed", "len_gte": 1} in t["check"]


def test_no_benchmark_words_and_no_held_utterance():
    assert [c for c in chk.authored_copies() if c[0].startswith("model_gaps_w69/")] == []
    held = chk.held_utterances()
    assert [u for t in TASKS for u in t["turns"] if normalize(u) in held] == []


def test_every_task_runs_as_written_on_the_sim(tmp_path):
    (tmp_path / FILE.name).write_text(FILE.read_text(encoding="utf-8"), encoding="utf-8")
    items = build_sft.load_authored(tmp_path)
    runner = build_sft.Runner("schema-why", 0)
    kept = runner.run(items)
    assert {it.task["id"] for it in kept} == {it.task["id"] for it in items}, dict(runner.outcomes)
    assert runner.outcomes == Counter({"authored: passed": len(items)})
    calls = Counter(r["why"] for it in kept for r in it.examples)
    assert calls["plan"] >= len(items) and calls["replan"] >= 30


@pytest.mark.skipif(not (ROOT / "data" / "sft" / "stats.json").exists(), reason="data/sft not built")
def test_the_build_kept_them():
    st = json.loads((ROOT / "data" / "sft" / "stats.json").read_text())["build"]["authored"]
    assert "model_gaps_w69" in st["files"]
    assert st["kept"]["tasks"] >= 65 + len(TASKS) - 2
