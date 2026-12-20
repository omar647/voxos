"""SFT data builder (scripts/build_sft.py), its eval (scripts/eval_sft.py) and the training script's offline parts."""

import hashlib
import json
import random
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_sft  # noqa: E402
import eval_sft  # noqa: E402
import train_sft  # noqa: E402
import teach_sft  # noqa: E402
from voxos.agent.ollama import OllamaPlanner, compact_system_prompt, system_prompt  # noqa: E402

TASKS = [
    {"id": "t-safari", "utterance": "open safari", "setup": {}, "check": [{"path": "frontmost", "eq": "Safari"}],
     "tags": ["simple"]},
    {"id": "t-vol", "utterance": "set the volume to 30", "setup": {}, "check": [{"path": "volume", "eq": 30}],
     "tags": ["simple"]},
    {"id": "t-follow", "turns": ["open slack", "now open notes"], "setup": {},
     "check": [{"path": "frontmost", "eq": "Notes"}], "tags": ["reference"]},
    {"id": "t-wrong", "utterance": "open safari", "setup": {}, "check": [{"path": "frontmost", "eq": "Mail"}],
     "tags": ["simple"]},
]


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    d = tmp_path_factory.mktemp("sft")
    f = d / "benchmark_t.jsonl"
    f.write_text("".join(json.dumps(t) + "\n" for t in TASKS))
    out = d / "out"
    assert build_sft.main(["--files", str(f), "--out", str(out), "--kinds", "polite,numbers", "--compositions", "2",
                           "--valid-frac", "0.5", "--examples", "3", "--teacher", "", "--hard-tasks", ""]) == 0
    return out


def _rows(p):
    return [json.loads(x) for x in Path(p).read_text().splitlines() if x.strip()]


def test_examples_are_the_real_prompt_and_pass_only(built):
    rows = _rows(built / "train.jsonl") + _rows(built / "valid.jsonl")
    metas = _rows(built / "train_meta.jsonl") + _rows(built / "valid_meta.jsonl")
    assert rows and len(rows) == len(metas)
    for r in rows:
        roles = [m["role"] for m in r["messages"]]
        assert roles == ["system", "user", "assistant"]
        assert set(r) == {"messages"}                      # plain chat format (mlx-lm / TRL)
        assert r["messages"][0]["content"] == compact_system_prompt(None, no_why=True)   # the main variant
        assert '"why"' not in r["messages"][0]["content"]                                  # schema-why
        plan = json.loads(r["messages"][2]["content"])
        assert set(plan) == {"actions", "done"}
    tasks = {m["task"].split("~")[0].split("+")[0] for m in metas}
    assert "benchmark_t/t-wrong" not in tasks              # its checks fail: never a target
    assert any(m["turn"] == 2 for m in metas)              # a follow-up turn, with what came before in its context
    second = next(r for r, m in zip(rows, metas) if m["task"] == "benchmark_t/t-follow" and m["turn"] == 2)
    assert "open slack" in second["messages"][1]["content"]
    vol = next(r for r, m in zip(rows, metas) if m["task"] == "benchmark_t/t-vol")
    assert json.loads(vol["messages"][2]["content"])["actions"][0]["tool"] == "set_volume"


def test_system_prompt_matches_the_planner(built):
    long = _rows(built / "long" / "train.jsonl") + _rows(built / "long" / "valid.jsonl")
    main = _rows(built / "train.jsonl") + _rows(built / "valid.jsonl")
    assert len(long) == len(main)
    for lo, co in zip(long, main):
        assert lo["messages"][0]["content"] == system_prompt(None, no_why=True)     # the default prompt, k=0
        assert lo["messages"][1:] == co["messages"][1:]     # the same user message and answer in both variants
    stats = json.loads((built / "stats.json").read_text())
    assert stats["variant"] == "compact" and "long" in stats["variants"]
    assert stats["default_system_prompt_sha256"] == \
        hashlib.sha256(system_prompt(None, no_why=True).encode()).hexdigest()[:16]
    assert stats["train"]["tokens_total"]["p50"] < stats["variants"]["long"]["train"]["tokens_total"]["p50"] - 2000


def test_compact_prompt_through_the_planner():
    seen = []

    def handler(request):
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen2.5:7b"}]})
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"message": {"content": '{"actions": [], "done": true}'}})
    for prompt, want in (("compact", compact_system_prompt(None, no_why=True)),
                         ("default", system_prompt(None, no_why=True))):
        p = OllamaPlanner(client=httpx.Client(transport=httpx.MockTransport(handler)), output_format="schema-why",
                          prompt=prompt)
        p._last_answer = p._clock()
        p.plan("open safari", None, None, None)
        assert seen[-1]["messages"][0]["content"] == want
    assert OllamaPlanner().prompt == "default"
    with pytest.raises(ValueError):
        OllamaPlanner(prompt="tiny")
    c = compact_system_prompt(None)
    assert "set_volume(level?: int, delta?: int, muted?: bool)" in c and '"why"' in c
    assert len(c) < len(system_prompt(None)) / 5


def test_k3_variant_and_stats(built):
    k3 = _rows(built / "k3" / "train.jsonl") + _rows(built / "k3" / "valid.jsonl")
    plain = _rows(built / "train.jsonl") + _rows(built / "valid.jsonl")
    assert len(k3) == len(plain)
    stats = json.loads((built / "stats.json").read_text())
    assert stats["examples"]["train"] + stats["examples"]["valid"] == len(plain)
    for split in ("train", "valid"):
        if stats["examples"][split]:
            assert stats[split]["tokens_total"]["p50"] > 500
            assert stats[split]["by_tool"]
    vt = _rows(built / "valid_tasks.jsonl")
    assert all("check" in t and "source" in t for t in vt)


def test_split_never_straddles_a_family(built):
    metas = {"train": _rows(built / "train_meta.jsonl"), "valid": _rows(built / "valid_meta.jsonl")}
    fam = {s: {m["family"] for m in ms} for s, ms in metas.items()}
    assert not fam["train"] & fam["valid"]


def test_families_join_paraphrases():
    a = build_sft.Item({"id": "a", "turns": ["open safari"], "check": [{"x": 1}]}, "benchmark", "a")
    b = build_sft.Item({"id": "b", "turns": ["bring up safari please"], "check": [{"x": 1}]}, "benchmark", "b")
    c = build_sft.Item({"id": "c", "turns": ["mute"], "check": [{"y": 1}]}, "benchmark", "c")
    fam = build_sft.families([a, b, c])
    assert fam["a"] == fam["b"] != fam["c"]


def test_variants_keep_the_task_consistent():
    rng = random.Random(1)
    t = {"id": "x", "turns": ["text alex that I'm running late"], "setup": {"contacts": {"Alex Rivera": "+1415"}},
         "check": [{"any": "messages", "where": {"to": {"contains": "Alex"}}}], "tags": ["simple"]}
    v = build_sft.v_contact(t, rng)
    new = v["turns"][0].split()[1]
    assert new != "alex" and new.capitalize() in json.dumps(v["setup"]) and new.capitalize() in json.dumps(v["check"])
    assert build_sft.v_numbers({"turns": ["set the volume to 30"]} | {"id": "y"}, rng)["turns"] == \
        ["set the volume to thirty"]
    assert build_sft.v_asr({"id": "z", "turns": ["Open Safari, please."]}, rng)["turns"] == ["open safari please"]
    assert build_sft.v_asr({"id": "q", "turns": ["add 'buy milk' to my list"]}, rng) is None   # quoted: unchanged


def test_locked_paths_are_refused():
    with pytest.raises(SystemExit):
        build_sft._safe(Path.home() / ".voxos" / "locked" / "val3.jsonl")
    assert all("locked" not in p.name for p in build_sft.dev_files())


def test_teacher_never_calls_a_model():
    t = build_sft.Teacher()
    with pytest.raises(RuntimeError):
        t.client.get("http://localhost:11434/api/tags")


def test_eval_exact_and_exec_with_a_fake_endpoint(built, tmp_path):
    rows = _rows(built / "train.jsonl")
    allrows = rows + _rows(built / "valid.jsonl")
    answers = {r["messages"][1]["content"]: r["messages"][2]["content"] for r in allrows}
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(request.url.path)
        user = body["messages"][1]["content"]
        content = answers.get(user, '{"actions": [], "done": true}')
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}], "usage": {}})
    client = httpx.Client(transport=httpx.MockTransport(handler))
    p = eval_sft.make_planner("openai", "http://fake", "m", "schema-why", 0, 5.0, client=client)
    ex = eval_sft.exact_eval(p, built / "train.jsonl")
    assert ex["n"] == len(rows) and ex["exact"] == ex["n"]
    assert set(seen) == {"/v1/chat/completions"}
    tasks = tmp_path / "tasks.jsonl"
    tasks.write_text(json.dumps({**TASKS[0], "source": "benchmark_t"}) + "\n")
    ev = eval_sft.exec_eval(p, tasks)
    assert ev["model_calls"] >= 1
    assert ev["n"] == 1 and ev["passed"] == 1


def test_canon_ignores_why_and_order_of_keys():
    a = '{"actions": [{"tool": "open_app", "args": {"name": "Safari"}, "why": "x"}], "done": true}'
    b = '{"done": true, "actions": [{"args": {"name": "Safari"}, "tool": "open_app"}]}'
    assert eval_sft.canon(a) == eval_sft.canon(b)
    assert eval_sft.canon("not json") is None


def test_train_script_offline_parts(tmp_path):
    rows = [{"messages": [{"role": "system", "content": "s"}, {"role": "user", "content": "u"},
                          {"role": "assistant", "content": "{}"}]}]
    p = tmp_path / "train.jsonl"
    p.write_text(json.dumps(rows[0]) + "\n")
    assert train_sft.read_jsonl(p) == rows
    pc = train_sft.as_prompt_completion(rows)[0]
    assert [m["role"] for m in pc["prompt"]] == ["system", "user"] and pc["completion"][0]["role"] == "assistant"
    assert train_sft.full_precision("unsloth/qwen2.5-1.5b-instruct-unsloth-bnb-4bit") == "Qwen/Qwen2.5-1.5B-Instruct"
    assert train_sft.full_precision("unsloth/Qwen2.5-3B-Instruct") == "Qwen/Qwen2.5-3B-Instruct"
    g = tmp_path / "voxos-planner-q8_0.gguf"
    mf = train_sft.write_modelfile(g).read_text()
    assert mf.startswith("FROM ./voxos-planner-q8_0.gguf") and "{{ .Role }}" in mf and "<|im_end|>" in mf
    (tmp_path / "checkpoints" / "checkpoint-100").mkdir(parents=True)
    (tmp_path / "checkpoints" / "checkpoint-1200").mkdir()
    assert train_sft.last_checkpoint(tmp_path).endswith("checkpoint-1200")


# -- the 7B teacher's runs (scripts/teach_sft.py) merged into the data ----------------------------------------------

def _teacher_line(task, source, base, target, user, kind="base", passed=True, repeats=False, calls=1):
    rec = {"why": "plan", "turn": 1, "user_plain": user, "system_long": system_prompt(None, no_why=True),
           "system_compact": compact_system_prompt(None, no_why=True), "target": target, "recovery": False,
           "repeats": repeats, "messages_sent": [{"role": "system", "content": system_prompt(None)},
                                                 {"role": "user", "content": "EXAMPLES\n" + user}]}
    return {"id": task["id"], "base": base, "source": source, "kind": kind, "sample": 0, "passed": passed,
            "model_calls": calls, "records": [rec] if passed else [], "task": task}


def test_teacher_runs_become_hard_examples(tmp_path):
    f = tmp_path / "benchmark_t.jsonl"
    f.write_text("".join(json.dumps(t) + "\n" for t in TASKS[:2]))
    hard_task = {"id": "benchmark_h/h-mail", "turns": ["email sam the report"], "setup": {},
                 "check": [{"path": "frontmost", "eq": "Mail"}], "tags": ["form"]}
    unasked = {"id": "benchmark_h/h-rules", "turns": ["do a thing"], "setup": {}, "check": [{"x": 2}], "tags": []}
    target = {"actions": [{"tool": "open_app", "args": {"name": "Mail"}}], "done": True}
    hard = tmp_path / "hard.jsonl"
    hard.write_text("".join(json.dumps({"id": t["id"], "source": "benchmark_h", "base": t["id"], "kind": "base",
                                        "task": t}) + "\n" for t in (hard_task, unasked)))
    runs = tmp_path / "runs.jsonl"
    runs.write_text(json.dumps(_teacher_line(hard_task, "benchmark_h", hard_task["id"], target, "USER-H")) + "\n" +
                    json.dumps(_teacher_line(unasked, "benchmark_h", unasked["id"], target, "U", passed=False,
                                             calls=0)) + "\n" + "{cut off")
    out = tmp_path / "out"
    assert build_sft.main(["--files", str(f), "--out", str(out), "--kinds", "polite", "--compositions", "0",
                           "--teacher", str(runs), "--hard-tasks", str(hard), "--hard-valid-frac", "1.0",
                           "--examples", "3", "--no-replay"]) == 0      # as recorded (the replay: test_worker60)
    rows = _rows(out / "valid.jsonl")
    metas = _rows(out / "valid_meta.jsonl")
    got = [(r, m) for r, m in zip(rows, metas) if m["teacher"] == "qwen2.5:7b"]
    assert len(got) == 1
    r, m = got[0]
    assert m["hard"] and m["task"] == "benchmark_h/h-mail"
    assert r["messages"][0]["content"] == compact_system_prompt(None, no_why=True)
    assert r["messages"][1]["content"] == "USER-H"                       # no examples block in the compact input
    assert json.loads(r["messages"][2]["content"]) == target
    k3 = [x for x in _rows(out / "k3" / "valid.jsonl") if x["messages"][1]["content"].startswith("EXAMPLES")]
    assert k3 and k3[0]["messages"][0]["content"] == system_prompt(None, no_why=True)
    hard_valid = _rows(out / "valid_hard_tasks.jsonl")
    assert [t["id"] for t in hard_valid] == ["benchmark_h/h-mail"]      # the never-asked one is no model case
    assert hard_valid[0]["teacher_solved"] is True
    stats = json.loads((out / "stats.json").read_text())
    assert stats["valid"]["by_teacher"]["qwen2.5:7b"] == 1 and stats["valid_hard_tasks"] == 1
    assert stats["teacher"]["tasks_tried"] == 2


def test_teacher_plan_target_and_sampling():
    from voxos.core.types import Action, Plan
    p = Plan(actions=[Action("open_app", {"name": "Mail"}, why="w"),
                      Action("done", {"summary": ""}, why=teach_sft.DONE_MARK)], source="ollama", utterance="x")
    assert teach_sft.plan_target(p) == {"actions": [{"tool": "open_app", "args": {"name": "Mail"}}], "done": True}
    assert teach_sft.plan_target(None) == {"actions": [], "done": True}
    q = Plan(actions=[Action("done", {"summary": "Nothing to open."}, why="m")], source="ollama", utterance="x")
    assert teach_sft.plan_target(q)["actions"] == [{"tool": "done", "args": {"summary": "Nothing to open."}}]
    bodies = []

    def handler(request):
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen2.5:7b"}]})
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"message": {"content": '{"actions": [{"tool": "open_app", "args": '
                                                                 '{"name": "Mail"}, "why": "w"}], "done": true}'}})
    rec = teach_sft.Recorder(k=0)
    rec.client = httpx.Client(transport=httpx.MockTransport(handler))
    rec._last_answer = rec._clock()
    rec.start_task()
    rec.sampling = {"temperature": 0.7, "seed": 1001}
    rec.plan("open mail", None, None, None)
    assert bodies[-1]["options"]["temperature"] == 0.7 and bodies[-1]["options"]["seed"] == 1001
    assert bodies[-1]["messages"][0]["content"] == system_prompt(None)     # the teacher: production prompt
    r = rec.records[-1]
    assert r["why"] == "plan" and r["target"]["actions"][0]["tool"] == "open_app" and not r["repeats"]
    assert r["system_compact"] == compact_system_prompt(None, no_why=True)
    assert "Request: \"open mail\"" in r["user_plain"]


def test_eval_compare_with_a_saved_baseline(tmp_path):
    tasks = tmp_path / "hard.jsonl"
    tasks.write_text("".join(json.dumps({**t, "source": "benchmark_t"}) + "\n" for t in TASKS[:2]))

    def handler(request):
        user = json.loads(request.content)["messages"][1]["content"]
        content = '{"actions": [{"tool": "open_app", "args": {"name": "Safari"}}], "done": true}' \
            if "safari" in user else '{"actions": [], "done": true}'
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}], "usage": {}})
    cand = eval_sft.make_planner("openai", "http://fake", "m", "schema-why", 0, 5.0,
                                 client=httpx.Client(transport=httpx.MockTransport(handler)))
    base_json = tmp_path / "base.json"
    base = {"n": 2, "passed": 1, "pass_rate": .5, "per_tag": {}, "model_calls": 1, "tasks_file": str(tasks),
            "results": {"t-safari": False, "t-vol": True}, "turn_latency_ms": {"mean": 1, "p50": 1, "p95": 1},
            "model_turn_latency_ms": {"mean": 1, "p50": 1, "p95": 1}, "call_ms": {"mean": 1, "p50": 1, "p95": 1}}
    base_json.write_text(json.dumps({"baseline": base}))
    rep = eval_sft.compare(cand, tasks, base_json, "http://fake", unload_after=False)
    assert rep["baseline"]["passed"] == 1                   # reused, not run again
    assert set(rep["candidate"]["results"]) == {"t-safari", "t-vol"}
    assert rep["candidate"]["results"]["t-safari"] is True
    assert "t-safari" in rep["only_candidate"]
    eval_sft.print_compare(rep, "m")


def test_valid_only_sets_are_never_trained_on(tmp_path):
    """Every task of a --valid-only dev set (the current blind set) is valid, its variants too, and a task of another
    set said in the same words joins it there; one only sharing its checks stays where its family's hash puts it."""
    f = tmp_path / "benchmark_t.jsonl"
    f.write_text("".join(json.dumps(t) + "\n" for t in TASKS))
    blind = tmp_path / "benchmark_blindx.jsonl"
    blind.write_text(json.dumps({"id": "bx-vol", "utterance": "set the volume to 30", "setup": {},
                                 "check": [{"path": "volume", "eq": 30}], "tags": ["simple"]}) + "\n" +
                     json.dumps({"id": "bx-safari", "utterance": "bring up safari", "setup": {},
                                 "check": [{"path": "frontmost", "eq": "Safari"}], "tags": ["simple"]}) + "\n" +
                     json.dumps({"id": "bx-mute", "utterance": "mute the sound", "setup": {},
                                 "check": [{"path": "muted", "eq": True}], "tags": ["simple"]}) + "\n")
    out = tmp_path / "out"
    assert build_sft.main(["--files", str(f), str(blind), "--out", str(out), "--kinds", "polite", "--compositions",
                           "0", "--valid-frac", "0", "--no-long", "--teacher", "", "--hard-tasks", "",
                           "--valid-only", "benchmark_blindx"]) == 0
    train = {m["task"].split("~")[0] for m in _rows(out / "train_meta.jsonl")}
    valid = {m["task"].split("~")[0] for m in _rows(out / "valid_meta.jsonl")}
    assert not any(t.startswith("benchmark_blindx/") for t in train)
    assert "benchmark_blindx/bx-safari" in valid
    assert "benchmark_t/t-vol" in valid and "benchmark_t/t-vol" not in train          # the same words: held out
    assert "benchmark_t/t-safari" in train          # same checks as bx-safari, other words: not held out (valid-frac 0)
    st = json.loads((out / "stats.json").read_text())["build"]["valid_only"]
    assert st["files"] == ["benchmark_blindx"] and st["examples_in_train"] == 0
