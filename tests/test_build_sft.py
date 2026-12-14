"""SFT data builder (scripts/build_sft.py), its eval (scripts/eval_sft.py) and the training script's offline parts."""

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
from voxos.agent.ollama import system_prompt  # noqa: E402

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
                           "--valid-frac", "0.5", "--examples", "3"]) == 0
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
        assert r["messages"][0]["content"].startswith("You are VoxOS")
        assert '"why"' not in r["messages"][0]["content"].split("Example.")[1].split("Notes:")[0]   # schema-why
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
    r = _rows(built / "train.jsonl")[0]
    tools_part = r["messages"][0]["content"]
    assert tools_part == system_prompt(None, no_why=True) or tools_part.split("Tools:")[0] == \
        system_prompt(None, no_why=True).split("Tools:")[0]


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
