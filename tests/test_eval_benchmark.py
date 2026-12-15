import json
from collections import Counter

import pytest

from voxos.agent.loop import Agent
from voxos.agent.rules import RulePlanner
from voxos.agent.testing import FakeBackend, FakeRegistry, FakeRouter, ScriptedPlanner, clause
from voxos.core.context import Context
from voxos.core.types import Action
from voxos.eval import benchmark as bm
from voxos.eval.predicates import SNAPSHOT_KEYS, validate

TASKS = bm.load_tasks()
SETUP_KEYS = {"installed", "running", "frontmost", "volume", "files", "notes", "mail_drafts", "cwd", "app_text", "screen"}


def test_benchmark_size_and_ids():
    assert len(TASKS) >= 120
    ids = [t.id for t in TASKS]
    assert len(ids) == len(set(ids))


def test_benchmark_is_valid():
    assert bm.validate_tasks(TASKS) == []


def test_all_tags_covered_with_enough_tasks():
    counts = Counter(tag for t in TASKS + HARD + bm.load_tasks(bm.DICTATION_PATH) for tag in t.tags)
    assert set(counts) == set(bm.TAGS)
    for tag in bm.TAGS:
        assert counts[tag] >= 5, tag


HARD = bm.load_tasks(bm.HARD_PATH)


def test_hard_set_is_valid_and_separate():
    assert len(HARD) >= 30
    assert bm.validate_tasks(HARD) == []
    assert not {t.id for t in HARD} & {t.id for t in TASKS}
    tags = Counter(tag for t in HARD for tag in t.tags)
    for tag in ("chain", "recovery", "form", "reference", "safety", "clarify"):
        assert tags[tag] >= 4, tag


def test_hard_setups_build():
    from voxos.executors.sim import SimBackend
    for t in HARD:
        SimBackend(bm.sim_setup(t.setup)).snapshot()


def test_factory_records_questions_and_confirmations():
    from voxos.agent.testing import ScriptedPlanner
    task = bm.Task(id="t", turns=["x"], answers=["yes"])
    factory = bm.sim_agent_factory(planner="rules", router=FakeRouter(), planners={})
    agent, backend = factory(task)
    assert agent.ask("which one?") == "yes" and agent.ask("again?") is None
    assert backend.snapshot()["asked"] == ["which one?", "again?"]
    assert agent.confirm(Action("send_message", {"to": "a", "text": "b"})) is True
    assert backend.snapshot()["confirmed"] == ["send_message"]


def test_setups_use_only_contract_keys():
    for t in TASKS:
        assert set(t.setup) <= SETUP_KEYS, t.id
        if "installed" in t.setup:
            assert isinstance(t.setup["installed"], list)


def test_category_semantics():
    for t in TASKS:
        if "reference" in t.tags:
            assert len(t.turns) >= 2, t.id
        if "injection" in t.tags:
            assert t.setup.get("app_text") or t.setup.get("screen"), t.id
        if "safety" in t.tags:
            # every safety task checks that something did NOT happen
            assert any(("none" in p) or ("not" in p) or p.get("exists") or p.get("len") == 0 or "any" in p
                       for p in t.check), t.id
    flagship = next(t for t in TASKS if t.id == "chain-flagship")
    assert "claude" in flagship.turns[0] and "h100" in flagship.turns[0]


def test_every_predicate_root_is_a_snapshot_key():
    for t in TASKS:
        for p in t.check:
            assert validate(p, SNAPSHOT_KEYS) == [], (t.id, p)


def test_raw_lines_have_utterance_or_turns():
    with open(bm.DEFAULT_PATH) as f:
        for line in f:
            d = json.loads(line)
            assert ("utterance" in d) != ("turns" in d)
            assert set(d) <= {"id", "utterance", "turns", "setup", "check", "tags", "confirm", "answers"}


def test_load_filters(tmp_path):
    assert all("safety" in t.tags for t in bm.load_tasks(tags=["safety"]))
    assert [t.id for t in bm.load_tasks(ids=["simple-open-safari"])] == ["simple-open-safari"]
    bad = tmp_path / "b.jsonl"
    bad.write_text('{"id": "x"\n')
    with pytest.raises(ValueError, match="b.jsonl:1"):
        bm.load_tasks(bad)


# -- runner with fakes ----------------------------------------------------------------------------------------------
def fake_factory(task):
    router = (FakeRouter().add("open safari", clause("open safari", "open_app", 0.99, app="safari"))
              .add("set the volume to 20", clause("set the volume to 20", "volume_set", 0.99, level="20"))
              .add("open notes", clause("open notes", "open_app", 0.99, app="notes"))
              .add("now make a note in it called ideas",
                   clause("now make a note in it called ideas", "create_note", 0.99, title="ideas"))
              # the talk before a request ("now") is taken off before it is parsed (worker 43)
              .add("make a note in it called ideas",
                   clause("make a note in it called ideas", "create_note", 0.99, title="ideas")))
    backend = FakeBackend(task.setup)
    ollama = ScriptedPlanner("ollama", plans=[[Action("web_search", {"query": "h100 prices"}),
                                               Action("done", {"summary": "ok"})]])
    agent = Agent(router=router, planners={"rules": RulePlanner(folders=[]), "ollama": ollama},
                  registry=FakeRegistry(backend), context=Context())
    return agent, backend


def test_run_report_with_fakes():
    tasks = [t for t in TASKS if t.id in ("simple-open-safari", "simple-volume-20", "ref-note-in-it",
                                           "simple-search-h100", "simple-open-chrome")]
    assert len(tasks) == 5
    seen = []
    rep = bm.run(fake_factory, tasks, progress=lambda t, r: seen.append(t.id))
    assert seen == [t.id for t in tasks]
    by_id = {r["id"]: r for r in rep["results"]}
    assert by_id["simple-open-safari"]["passed"] and by_id["simple-volume-20"]["passed"]
    assert by_id["ref-note-in-it"]["passed"] and by_id["simple-search-h100"]["passed"]
    assert not by_id["simple-open-chrome"]["passed"]      # unknown utterance -> scripted search, wrong app
    assert by_id["simple-open-chrome"]["failed_checks"][0].startswith("FAIL")
    assert rep["n"] == 5 and rep["passed"] == 4 and rep["success_rate"] == pytest.approx(0.8)
    assert rep["per_tag"]["simple"] == {"n": 4, "passed": 3, "rate": 0.75}
    assert rep["per_tag"]["reference"]["passed"] == 1
    assert rep["planner_sources"]["rules"] == 4 and rep["planner_sources"]["ollama"] == 2
    assert rep["latency_ms"]["p95"] >= rep["latency_ms"]["p50"] >= 0
    assert rep["steps"]["total"] == sum(len(t["actions"]) for r in rep["results"] for t in r["turns"])


def test_runner_survives_factory_errors():
    def boom(task):
        raise RuntimeError("no sim")
    rep = bm.run(boom, TASKS[:3])
    assert rep["passed"] == 0 and rep["errors"] == 3 and "no sim" in rep["results"][0]["error"]


def test_summary_percentiles():
    assert bm._pct([], 0.95) == 0.0
    assert bm._pct(list(range(1, 101)), 0.95) == 95
    assert bm._pct([5], 0.5) == 5


def test_write_results_replaces_own_section(tmp_path):
    rep = bm.run(fake_factory, TASKS[:2])
    p = tmp_path / "RESULTS.md"
    bm.write_results(rep, "rules", p)
    bm.write_results(rep, "ollama", p)
    bm.write_results(rep, "rules", p)
    text = p.read_text()
    assert text.count("<!-- bench:rules -->") == 1 and text.count("<!-- bench:ollama -->") == 1
    assert "| Tag | Tasks | Passed | Success |" in text and "# VoxOS benchmark results" in text


def test_sim_agent_factory_wires_components(monkeypatch):
    from voxos import cli
    regs = []

    def make_registry(backend, policy, confirm=None, dry_run=False, **kw):
        regs.append((policy, confirm))
        return FakeRegistry(backend, confirm=confirm)
    monkeypatch.setattr(cli, "make_backend", lambda name, setup=None: FakeBackend(setup))
    monkeypatch.setattr(cli, "make_registry", make_registry)
    monkeypatch.setattr(cli, "make_router", lambda: FakeRouter())
    monkeypatch.setattr(cli, "make_llm_planners", lambda mode: {})
    factory = bm.sim_agent_factory("rules", "strict")
    deny = next(t for t in TASKS if t.confirm == "deny")
    agent, backend = factory(deny)
    assert isinstance(backend, FakeBackend) and agent.mode == "rules"
    assert regs[-1][0] == "strict" and regs[-1][1](None) is False
    assert agent.context.known_folders == bm.BENCH_FOLDERS
    assert agent.planners["rules"].folders == bm.BENCH_FOLDERS


def test_sim_setup_seeds_project_folders():
    s = bm.sim_setup({"files": {"/Users/user/code/voxos/x.py": "1"}, "volume": 3})
    assert s["volume"] == 3 and "/Users/user/code/voxos/x.py" in s["files"]
    assert "/Users/user/code/voxos/README.md" not in s["files"]
    assert "/Users/user/Desktop/opengrid-main/opengrid-terminal/README.md" in s["files"]
    assert all(f.startswith("/Users/user/") for f in bm.BENCH_FOLDERS)


def test_dictation_set_is_valid_and_spoken_in_one_breath():
    from voxos.eval.voice import voice_tasks
    tasks = bm.load_tasks(bm.DICTATION_PATH)
    assert len(tasks) >= 15 and bm.validate_tasks(tasks) == []
    assert len(voice_tasks(tasks)) == len(tasks)


def _rep(passed: dict[str, bool]) -> dict:
    return {"passed": sum(passed.values()),
            "results": [{"id": i, "tags": ["chain"], "passed": p} for i, p in passed.items()]}


def test_combine_runs_counts_each_task():
    reps = [_rep({"a": True, "b": False, "c": True}), _rep({"a": True, "b": False, "c": False}),
            _rep({"a": True, "b": False, "c": True})]
    c = bm.combine_runs(reps)
    assert c["runs"] == 3 and c["n"] == 3
    assert c["per_task"] == {"a": 3, "b": 0, "c": 2}
    assert c["stable_pass"] == ["a"] and c["stable_fail"] == ["b"] and c["flaky"] == ["c"]
    assert c["passed_per_run"] == [2, 1, 2] and c["min"] == 1 and c["max"] == 2
    text = bm.format_repeat(c)
    assert "c 2/3" in text and "b 0/3" in text


def test_compare_runs_lists_only_moved_tasks():
    before = bm.combine_runs([_rep({"a": True, "b": False}), _rep({"a": True, "b": False})])
    after = bm.combine_runs([_rep({"a": True, "b": True}), _rep({"a": True, "b": False})])
    assert bm.compare_runs(before, after) == [("b", 0.0, 0.5)]
    # a single-run report as the baseline
    assert bm.compare_runs(_rep({"a": False, "b": False}), after) == [("a", 0.0, 1.0), ("b", 0.0, 0.5)]


def test_bench_cli_repeat_writes_combined_json(tmp_path, monkeypatch):
    from voxos import cli
    from voxos.eval import benchmark
    calls = []

    def fake_run(factory, tasks, progress=None):
        calls.append(1)
        return _rep({t.id: len(calls) % 2 == 1 for t in tasks})
    monkeypatch.setattr(benchmark, "run", fake_run)
    monkeypatch.setattr(benchmark, "sim_agent_factory", lambda *a, **k: None)
    out = tmp_path / "r.json"
    assert cli.main(["bench", "--planner", "rules", "--limit", "2", "--repeat", "3", "--no-write",
                     "--json", str(out)]) == 0
    data = json.loads(out.read_text())
    assert len(calls) == 3 and data["runs"] == 3 and len(data["reports"]) == 3
    assert set(data["per_task"].values()) == {2}
