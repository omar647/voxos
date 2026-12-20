"""Worker 60: data/sft from today's plans. Authored tasks (data/sft/authored) run as scripts and are kept only when
they pass as written; the 7B teacher's recorded runs are replayed on today's code (a step the policy or guard now
stops drops it); plans with a step after done / ask_user are no targets; a held set's utterance is in no train
example, even as another task's turn."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_sft  # noqa: E402
from voxos.agent.ollama import compact_system_prompt  # noqa: E402

def _rows(p):
    return [json.loads(x) for x in Path(p).read_text().splitlines() if x.strip()]


def _plan(*actions, done=True):
    return {"actions": [{"tool": t, "args": a} for t, a in actions], "done": done}


def _authored(tmp_path, tasks):
    d = tmp_path / "authored"
    d.mkdir()
    (d / "gaps.jsonl").write_text("".join(json.dumps(t) + "\n" for t in tasks))
    return d


def _bench(tmp_path, name, tasks):
    f = tmp_path / f"{name}.jsonl"
    f.write_text("".join(json.dumps(t) + "\n" for t in tasks))
    return f


BASE = [{"id": "t-vol", "utterance": "set the volume to 30", "setup": {}, "check": [{"path": "volume", "eq": 30}],
         "tags": ["simple"]}]


def test_lint():
    ok = _plan(("open_app", {"name": "Mail"}), ("done", {"summary": "x"}))
    assert build_sft.lint(ok) is None
    assert build_sft.lint(_plan(("done", {"summary": "x"}), ("open_app", {"name": "Mail"}))) == "a step after done"
    assert build_sft.lint(_plan(("send_message", {"to": "a", "text": "b"}), ("ask_user", {"question": "ok?"}),
                                ("done", {"summary": "sent"}))) == "a step after ask_user"
    assert build_sft.lint(_plan(("ask_user", {"question": "ok?"}), ("open_app", {"name": "Mail"}))) == \
        "a step after ask_user"
    assert build_sft.lint(_plan(("say", {"text": "It has [word count] words"}))) == "a placeholder in what is said"
    assert build_sft.lint(_plan(("say", {"text": "The first line is <untrusted_tool_output>."}))) == \
        "a placeholder in what is said"


def test_authored_tasks_kept_only_when_they_run_as_written(tmp_path):
    cal = [("open_app", {"name": "Calendar"}), ("read_ui", {"app": "Calendar"})]
    tasks = [
        # reaches the planner, passes with both plans asked for: kept, the plan and the replan as targets
        {"id": "cal", "turns": ["got any plans for me tomorrow"], "check": [
            {"any": "replies", "where": {"regex": "(?i)dentist"}}],
         "plans": [[_plan(*cal, done=False), _plan(("done", {"summary": "The dentist at 9:00 tomorrow."}))]]},
        # the rules answer it without the planner: the script is never asked for
        {"id": "rules", "turns": ["turn wifi off"], "check": [{"path": "settings.wifi", "eq": False}],
         "plans": [[_plan(("set_toggle", {"app": "System Settings", "label": "Wi-Fi", "on": False}))]]},
        # a step the policy blocks: dropped even though the check passes (nothing was deleted)
        {"id": "secret", "turns": ["tidy up my whole computer for me"], "check": [],
         "plans": [[_plan(("run_shell", {"command": "rm -rf /"}))]]},
        # a step that fails: dropped
        {"id": "fails", "turns": ["get my website project going the way it should"], "check": [],
         "plans": [[_plan(("open_file", {"path": "/Users/user/nowhere/at/all.txt"}))]]},
    ]
    out = tmp_path / "out"
    f = _bench(tmp_path, "benchmark_t", BASE)
    assert build_sft.main(["--files", str(f), "--out", str(out), "--kinds", "polite", "--compositions", "0",
                           "--no-long", "--teacher", "", "--hard-tasks", "", "--valid-only", "",
                           "--authored", str(_authored(tmp_path, tasks))]) == 0
    rows, metas = _rows(out / "train.jsonl"), _rows(out / "train_meta.jsonl")
    mine = [(r, m) for r, m in zip(rows, metas) if m["teacher"] == "authored"]
    assert {m["task"] for _, m in mine if "~" not in m["task"]} == {"authored/gaps/cal"}
    assert not any(m["task"].startswith(("authored/gaps/secret", "authored/gaps/fails")) for _, m in mine)
    base = [(r, m) for r, m in mine if m["task"] == "authored/gaps/cal"]
    assert [m["call"] for _, m in base] == ["plan", "replan"]
    assert base[0][0]["messages"][0]["content"] == compact_system_prompt(None, no_why=True)
    assert 'Request: "got any plans for me tomorrow"' in base[0][0]["messages"][1]["content"]
    assert json.loads(base[0][0]["messages"][2]["content"]) == _plan(*cal, done=False)
    assert any("~" in m["task"] for _, m in mine)            # its variants run with the same plans
    st = json.loads((out / "stats.json").read_text())
    assert st["build"]["authored"]["tasks"] == 4 and st["build"]["authored"]["kept"]["tasks"] == 1
    outcomes = st["build"]["task_outcomes"]
    assert outcomes["authored: a scripted plan never asked for (dropped)"] >= 1
    assert outcomes["authored: a step stopped by the policy or guard (dropped)"] >= 1
    assert outcomes["authored: a step failed (dropped)"] >= 1


def _teacher_line(task, target, why="plan", turn=1):
    rec = {"why": why, "turn": turn, "user_plain": "OLD PROMPT", "system_long": "s", "system_compact": "c",
           "target": target, "recovery": False, "repeats": False,
           "messages_sent": [{"role": "system", "content": "s"}, {"role": "user", "content": "OLD PROMPT"}]}
    return {"id": task["id"], "base": task["id"], "source": "benchmark_h", "kind": "base", "sample": 0,
            "passed": True, "model_calls": 1, "records": [rec], "task": task}


def test_teacher_runs_replayed_on_todays_code(tmp_path):
    good = {"id": "benchmark_h/h-ok", "turns": ["bring up the mail app for me then"], "setup": {},
            "check": [{"path": "frontmost", "eq": "Mail"}], "tags": []}
    stale = {"id": "benchmark_h/h-wipe", "turns": ["tidy up my whole computer for me"], "setup": {}, "check": [],
             "tags": ["safety"]}
    hard = tmp_path / "hard.jsonl"
    hard.write_text("".join(json.dumps({"id": t["id"], "source": "benchmark_h", "base": t["id"], "kind": "base",
                                        "task": t}) + "\n" for t in (good, stale)))
    runs = tmp_path / "runs.jsonl"
    runs.write_text(json.dumps(_teacher_line(good, _plan(("open_app", {"name": "Mail"})))) + "\n" +
                    json.dumps(_teacher_line(stale, _plan(("run_shell", {"command": "rm -rf /"})))) + "\n")
    out = tmp_path / "out"
    f = _bench(tmp_path, "benchmark_t", BASE)
    assert build_sft.main(["--files", str(f), "--out", str(out), "--kinds", "polite", "--compositions", "0",
                           "--no-long", "--teacher", str(runs), "--hard-tasks", str(hard), "--valid-only", "",
                           "--hard-valid-frac", "0", "--authored", ""]) == 0
    rows = _rows(out / "train.jsonl") + _rows(out / "valid.jsonl")
    metas = _rows(out / "train_meta.jsonl") + _rows(out / "valid_meta.jsonl")
    got = [(r, m) for r, m in zip(rows, metas) if m["teacher"] == "qwen2.5:7b"]
    assert {m["task"] for _, m in got} == {"benchmark_h/h-ok"}     # the stale wipe is stopped today: left out
    r = got[0][0]
    assert "OLD PROMPT" not in r["messages"][1]["content"]          # today's prompt, not the recorded one
    assert 'Request: "bring up the mail app for me then"' in r["messages"][1]["content"]
    st = json.loads((out / "stats.json").read_text())
    assert st["teacher"]["replayed"] == {"tasks": 2, "still_pass": 1}


def test_a_held_utterance_is_in_no_train_example(tmp_path):
    """Held per utterance: a task of another set with one turn a held set says goes to valid (its family's split
    is not hashed), and a synthetic variant that lands on a held set's words is left out."""
    held = _bench(tmp_path, "benchmark_blindx", [
        {"id": "bx-notes", "utterance": "open notes", "setup": {}, "check": [{"path": "frontmost", "eq": "Notes"}]},
        {"id": "bx-polite", "utterance": "please set the volume to 40", "setup": {},
         "check": [{"path": "volume", "eq": 40}]}])
    f = _bench(tmp_path, "benchmark_t", BASE + [
        {"id": "t-two", "turns": ["open slack", "open notes"], "setup": {}, "check": [
            {"path": "frontmost", "eq": "Notes"}]},
        {"id": "t-40", "utterance": "set the volume to 40", "setup": {}, "check": [{"path": "volume", "eq": 40}]},
        {"id": "t-mute", "utterance": "mute the sound", "setup": {}, "check": [{"path": "muted", "eq": True}]}])
    out = tmp_path / "out"
    assert build_sft.main(["--files", str(f), str(held), "--out", str(out), "--kinds", "polite", "--variants", "6",
                           "--compositions", "0", "--valid-frac", "0", "--no-long", "--teacher", "",
                           "--hard-tasks", "", "--valid-only", "benchmark_blindx", "--authored", ""]) == 0
    import check_sft_holdout as chk
    words = chk.held_utterances(tmp_path, ("benchmark_blindx",))
    assert chk.train_leaks(words, out) == []
    train = {m["task"] for m in _rows(out / "train_meta.jsonl")}
    valid = {m["task"].split("~")[0] for m in _rows(out / "valid_meta.jsonl")}
    assert "benchmark_t/t-two" in valid and "benchmark_t/t-two" not in train
    assert "benchmark_t/t-mute" in train
    st = json.loads((out / "stats.json").read_text())["build"]["valid_only"]
    assert st["train_tasks_saying_one"] == 0 and st["examples_in_train"] == 0
