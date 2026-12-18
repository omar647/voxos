"""Model-update reliability (docs/SECURITY.md): the planner pinned by digest, checked before use, switched only
through the gate, rolled back in one command. Ollama is mocked: no model is pulled, created, deleted or loaded."""

import importlib.util
import json
from pathlib import Path

import httpx
import pytest

from voxos import cli
from voxos.agent import model_pin as mp
from voxos.agent.ollama import OllamaPlanner

D7B = "845dbda0ea48ed749caafd9e6037047aa19acfcfd82e704d7ca97d631a0b697e"
DNEW = "aaaabbbbccccddddeeeeffff00001111222233334444555566667777888899990"


@pytest.fixture
def pin(tmp_path, monkeypatch):
    p = tmp_path / "planner.json"
    monkeypatch.setenv("VOXOS_PLANNER_PIN", str(p))
    for k in ("VOXOS_OLLAMA_MODEL", "VOXOS_PROMPT", "VOXOS_OLLAMA_FORMAT", "VOXOS_PLAN_EXAMPLES"):
        monkeypatch.delenv(k, raising=False)
    return p


def _ollama(models: dict[str, str], plan: str | None = '{"actions": [{"tool": "open_app", "args": {"name": "Safari"}}]}'):
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req.url.path)
        if req.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": n, "digest": d} for n, d in models.items()]})
        if req.url.path == "/api/ps":
            return httpx.Response(200, json={"models": [{"name": n} for n in models]})
        if req.url.path == "/api/generate":
            return httpx.Response(200, json={})
        if req.url.path == "/api/chat":
            if plan is None:
                return httpx.Response(500, json={"error": "boom"})
            return httpx.Response(200, json={"message": {"content": plan}, "eval_count": 5, "prompt_eval_count": 9})
        return httpx.Response(404)
    return httpx.Client(transport=httpx.MockTransport(handler)), calls


# ------------------------------------------------------------------------------------------------ settings and pins
def test_defaults_without_a_pin(pin):
    s = mp.planner_settings()
    assert s == {"model": "qwen2.5:7b", "prompt": "default", "output_format": "schema", "examples": 3, "digest": None}
    assert cli.make_llm_planners("ollama")["ollama"].model == "qwen2.5:7b"


def test_the_pin_is_used_and_env_still_overrides(pin):
    mp.promote(mp.PlannerPin("voxos-planner", DNEW, "compact", "schema-why", 0))
    s = mp.planner_settings()
    assert (s["model"], s["digest"], s["prompt"], s["output_format"], s["examples"]) == \
        ("voxos-planner", DNEW, "compact", "schema-why", 0)
    p = cli.make_llm_planners("ollama")["ollama"]
    assert p.model == "voxos-planner" and p.digest == DNEW and p.prompt == "compact" and p.n_examples == 0
    s = mp.planner_settings(env={"VOXOS_OLLAMA_MODEL": "qwen2.5:7b"})
    assert s["model"] == "qwen2.5:7b" and s["digest"] is None        # another model: the pin's digest doesn't apply
    assert oct(pin.stat().st_mode & 0o777) == "0o600"


def test_rollback_restores_the_previous_pin(pin):
    mp.promote(mp.PlannerPin("qwen2.5:7b", D7B))
    mp.promote(mp.PlannerPin("voxos-planner", DNEW, "compact", "schema-why", 0))
    back = mp.rollback()
    assert back.model == "qwen2.5:7b" and mp.current().digest == D7B
    back = mp.rollback()                 # no history left: the defaults
    assert back.model == "qwen2.5:7b" and mp.current() is None
    assert mp.rollback() is None


def test_cli_model_rollback_is_one_command(pin, capsys):
    mp.promote(mp.PlannerPin("qwen2.5:7b", D7B))
    mp.promote(mp.PlannerPin("voxos-planner", DNEW))
    assert cli.main(["model", "rollback"]) == 0
    assert "rolled back to qwen2.5:7b" in capsys.readouterr().out
    assert cli.main(["model", "status"]) == 0
    assert json.loads(capsys.readouterr().out)["in_use"]["model"] == "qwen2.5:7b"


# ------------------------------------------------------------------------------------------------ digest and probe
def test_available_checks_the_pinned_digest():
    client, _ = _ollama({"voxos-planner:latest": DNEW})
    assert OllamaPlanner("voxos-planner", client=client, digest=DNEW).available()
    client, _ = _ollama({"voxos-planner:latest": D7B})            # same name, other weights
    assert not OllamaPlanner("voxos-planner", client=client, digest=DNEW).available()
    client, _ = _ollama({"qwen2.5:7b": D7B})
    assert OllamaPlanner("qwen2.5:7b", client=client).available()  # no pin: the name is enough, as before


def test_same_digest_forms():
    assert mp.same_digest(D7B, "sha256:" + D7B) and mp.same_digest(D7B[:12], D7B)
    assert not mp.same_digest(D7B, DNEW) and not mp.same_digest(None, D7B) and not mp.same_digest("abc", "abc")


def test_verify_ok_with_a_valid_plan():
    client, calls = _ollama({"qwen2.5:7b": D7B})
    res = mp.verify_planner(OllamaPlanner("qwen2.5:7b", client=client), D7B)
    assert res.ok and "open_app" in res.reason and "/api/chat" in calls
    assert mp.verify_planner(OllamaPlanner("qwen2.5:7b", client=client), D7B, probe=False).ok


@pytest.mark.parametrize("models,plan,digest,why", [
    ({}, None, None, "isn't answering"),
    ({"qwen2.5:7b": D7B}, None, None, "isn't installed"),
    ({"voxos-planner": D7B}, None, DNEW, "isn't the pinned model"),
    ({"voxos-planner": DNEW}, "not json at all", None, "could not parse"),
    ({"voxos-planner": DNEW}, '{"actions": [{"tool": "format_disk", "args": {}}]}', None, "no valid plan"),
    ({"voxos-planner": DNEW}, None, DNEW, "didn't answer"),
])
def test_verify_fails_clearly(models, plan, digest, why):
    client, _ = _ollama(models, plan)
    p = OllamaPlanner("voxos-planner", client=client, timeout=1.0)
    p._sleep = lambda s: None
    res = mp.verify_planner(p, digest)
    assert not res.ok and why in res.reason, res.reason


def test_failed_check_falls_back_to_the_rules(capsys):
    client, _ = _ollama({"voxos-planner": D7B})
    planners = {"ollama": OllamaPlanner("voxos-planner", client=client, digest=DNEW)}
    assert cli.check_planner(planners) is False
    assert "ollama" not in planners
    assert "Using the rules planner" in capsys.readouterr().err


# ------------------------------------------------------------------------------------------------ the gate
def _gate():
    spec = importlib.util.spec_from_file_location("model_gate", Path(__file__).parents[1] / "scripts" / "model_gate.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _runner(scores: dict[str, dict[str, dict]]):
    """scores[model][set] = {task: passed}"""
    seen = []

    def run(set_file, env):
        name = Path(set_file).stem
        seen.append((env["VOXOS_OLLAMA_MODEL"], name))
        tasks = scores[env["VOXOS_OLLAMA_MODEL"]][name]
        return {"passed": sum(tasks.values()), "n": len(tasks), "tasks": tasks}
    return run, seen


def test_gate_refuses_a_drop_and_keeps_the_default(pin, capsys):
    g = _gate()
    run, _ = _runner({"qwen2.5:7b": {"a": {"t1": True, "t2": True}, "b": {"u1": True}},
                      "voxos-planner": {"a": {"t1": True, "t2": False}, "b": {"u1": True}}})
    rc = g.main(["--candidate", "voxos-planner", "--sets", "a", "b", "--promote"], runner=run,
                tags={"voxos-planner:latest": DNEW, "qwen2.5:7b": D7B})
    out = capsys.readouterr().out
    assert rc == 1 and "REFUSED" in out and "lost: t2" in out
    assert mp.current() is None and mp.planner_settings()["model"] == "qwen2.5:7b"


def test_gate_promotes_with_digest_and_scores_then_rollback(pin, capsys):
    g = _gate()
    run, seen = _runner({"qwen2.5:7b": {"a": {"t1": True, "t2": False}},
                         "voxos-planner": {"a": {"t1": True, "t2": True}}})
    rc = g.main(["--candidate", "voxos-planner", "--prompt", "compact", "--format", "schema-why", "--examples", "0",
                 "--sets", "a", "--promote"], runner=run, tags={"voxos-planner:latest": DNEW})
    assert rc == 0 and "PROMOTED" in capsys.readouterr().out
    cur = mp.current()
    assert (cur.model, cur.digest, cur.prompt, cur.examples, cur.scores["a"]["passed"]) == \
        ("voxos-planner", DNEW, "compact", 0, 2)
    assert ("qwen2.5:7b", "a") in seen          # no stored baseline: the current planner was run
    # the next candidate is held to the stored scores (no re-run of the current planner)
    run2, seen2 = _runner({"other": {"a": {"t1": True, "t2": False}}})
    assert g.main(["--candidate", "other", "--sets", "a", "--promote"], runner=run2, tags={"other": D7B}) == 1
    assert seen2 == [("other", "a")] and mp.current().model == "voxos-planner"
    assert cli.main(["model", "rollback"]) == 0 and mp.current() is None


def test_gate_refuses_a_model_that_isnt_installed(pin, capsys):
    g = _gate()
    run, seen = _runner({})
    assert g.main(["--candidate", "voxos-planner", "--sets", "a"], runner=run, tags={"qwen2.5:7b": D7B}) == 2
    assert seen == [] and "never pulls" in capsys.readouterr().out


def test_gate_baseline_only_stores_scores(pin):
    g = _gate()
    run, _ = _runner({"qwen2.5:7b": {"a": {"t1": True}}})
    assert g.main(["--baseline-only", "--sets", "a"], runner=run, tags={"qwen2.5:7b": D7B}) == 0
    cur = mp.current()
    assert cur.model == "qwen2.5:7b" and cur.digest == D7B and cur.scores["a"]["passed"] == 1


def test_judge_without_baseline_refuses():
    g = _gate()
    ok, lines = g.judge({"a": {"passed": 5, "n": 5, "tasks": {}}}, {})
    assert not ok and "no baseline" in lines[0]
