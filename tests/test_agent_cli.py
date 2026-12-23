import json

import pytest

from voxos import cli
from voxos.agent.testing import FakeBackend, FakeRegistry, FakeRouter, clause


@pytest.fixture
def fakes(monkeypatch, tmp_path):
    made = {}
    router = FakeRouter().add("open safari", clause("open safari", "open_app", 0.99, app="safari"))

    def make_backend(name, setup=None):
        made["backend_name"] = name
        made["backend"] = FakeBackend(setup)
        return made["backend"]

    def make_registry(backend, policy, confirm=None, dry_run=False, **kw):
        made.update(policy=policy, dry_run=dry_run, confirm=confirm)
        return FakeRegistry(backend, confirm=confirm)

    monkeypatch.setattr(cli, "make_backend", make_backend)
    monkeypatch.setattr(cli, "make_registry", make_registry)
    monkeypatch.setattr(cli, "make_router", lambda: router)
    monkeypatch.setattr(cli, "make_llm_planners", lambda mode, **kw: {})
    monkeypatch.setattr("voxos.agent.rules.discover_folders", lambda *a, **k: ["/Users/me/code/voxos"])
    monkeypatch.chdir(tmp_path)
    return made


def test_parser_defaults_and_flags():
    a = cli.build_parser().parse_args(["say", "open", "safari"])
    assert (a.backend, a.planner, a.policy, a.dry_run) == ("sim", "auto", "normal", False)
    assert a.utterance == ["open", "safari"]
    a = cli.build_parser().parse_args(["text", "--backend", "mac", "--planner", "claude", "--policy", "strict",
                                       "--dry-run"])
    assert (a.backend, a.planner, a.policy, a.dry_run) == ("mac", "claude", "strict", True)
    a = cli.build_parser().parse_args(["bench", "--planner", "ollama", "--tags", "safety", "ui", "--limit", "3"])
    assert a.tags == ["safety", "ui"] and a.limit == 3
    a = cli.build_parser().parse_args(["listen", "--ptt"])
    assert a.ptt
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["say", "--planner", "gpt", "x"])
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args([])


def test_say_rules_on_sim(fakes, capsys, tmp_path):
    rc = cli.main(["say", "--backend", "sim", "--planner", "rules", "--policy", "strict", "open", "safari"])
    out = capsys.readouterr().out
    assert rc == 0
    assert fakes["backend_name"] == "sim" and fakes["policy"] == "strict"
    assert fakes["backend"].frontmost == "Safari"
    assert "open_app" in out and "Opened Safari." in out
    log = list((tmp_path / "logs" / "sessions").glob("*.jsonl"))
    assert len(log) == 1 and json.loads(log[0].read_text())["plan_source"] == "rules"


def test_say_failure_exit_code_and_no_log(fakes, capsys, tmp_path):
    rc = cli.main(["say", "--planner", "rules", "--no-log", "do", "something", "complex"])
    assert rc == 1 and "LLM" in capsys.readouterr().out
    assert not (tmp_path / "logs").exists()


def test_say_snapshot_and_dry_run(fakes, capsys):
    cli.main(["say", "--planner", "rules", "--dry-run", "--no-log", "--snapshot", "open", "safari"])
    assert fakes["dry_run"] is True
    assert '"frontmost": "Safari"' in capsys.readouterr().out


def test_say_non_interactive_declines(fakes):
    cli.main(["say", "--planner", "rules", "--no-log", "open", "safari"])
    assert fakes["confirm"]("x") is False        # stdin is not a tty under pytest


def test_text_repl(fakes, monkeypatch, capsys):
    lines = iter(["open safari", "", "exit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(lines))
    assert cli.main(["text", "--planner", "rules", "--no-log"]) == 0
    assert "Opened Safari." in capsys.readouterr().out


def test_bench_command_with_fakes(fakes, monkeypatch, tmp_path, capsys):
    from voxos.eval import benchmark as bm
    monkeypatch.setattr(bm, "sim_agent_factory", lambda planner, policy, **kw: _factory)
    res = tmp_path / "RESULTS.md"
    rc = cli.main(["bench", "--planner", "rules", "--ids", "simple-open-safari", "simple-open-notes-missing",
                   "--results", str(res), "--json", str(tmp_path / "r.json")])
    assert rc == 0
    assert "pass simple-open-safari" in capsys.readouterr().out
    assert "<!-- bench:rules -->" in res.read_text()
    assert json.loads((tmp_path / "r.json").read_text())["n"] == 1


def _factory(task):
    from voxos.agent.loop import Agent
    b = FakeBackend(task.setup)
    r = FakeRouter().add("open safari", clause("open safari", "open_app", 0.99, app="safari"))
    return Agent(router=r, registry=FakeRegistry(b), mode="rules"), b


def test_lazy_factories_fail_cleanly_when_components_missing(monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "voxos.nlu.router", None)       # simulate "not written yet"
    assert cli.make_router() is None
    monkeypatch.setitem(sys.modules, "voxos.executors.sim", None)
    with pytest.raises(ImportError):
        cli.make_backend("sim")
    with pytest.raises(ValueError):
        cli.make_backend("vm")


def test_make_llm_planners_without_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    ps = cli.make_llm_planners("auto")
    assert "claude" not in ps and ps["ollama"].model == "qwen2.5:7b"
    assert cli.make_llm_planners("rules") == {}


def test_doctor_lines_structure(monkeypatch, tmp_path):
    # plain doctor's lines come from doctor.report (worker 74); the old doctor_checks list is gone
    from voxos import doctor
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))          # no ~/.voxos/config.json: no Keychain lookup
    pr = doctor.Probes(accessibility=lambda: "granted", screen_recording=lambda: "granted",
                       microphone=lambda: "granted", input_device=lambda: "Mic", ollama_tags=lambda: None,
                       find_spec=lambda n: True, which=lambda n: "/usr/bin/say",
                       api_key=lambda: cli.api_key_check(None, env={}, config={}),
                       env={"HOME": str(tmp_path)}, install=tmp_path, cwd=tmp_path)
    lines = cli.doctor_lines(doctor.report(pr))
    names = [t.split(":")[0] for _, t in lines]
    for want in ("Accessibility permission", "Microphone permission", "Microphone input", "Ollama",
                 "Planner model", "Claude API key", "Router model", "Screen Recording permission"):
        assert want in names
    assert dict((t.split(":")[0], st) for st, t in lines)["Claude API key"] == "warn"


def test_color_helper():
    assert cli.c("x", "red", on=False) == "x"
    assert cli.c("x", "red", on=True) == "\033[31mx\033[0m"
