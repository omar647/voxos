"""Worker 74: (1) plain `voxos doctor` prints doctor.report's checks (the ones `doctor --json` writes) and exits 1
only when a required check fails; (2) the rules planner knows the apps on this Mac (cli.make_agent and the real-Mac
kit passed none, so "what's on the screen in calculator" escalated as "'Calculator' isn't an app"), and the kit's
simulated Calculator / Dictionary windows have text in their accessibility trees, as on the Mac.

Every doctor probe is a fake; MacBackend is made to explode if anything constructs it."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

from voxos import cli, doctor
from voxos.agent.rules import Escalate, RulePlanner
from voxos.core.context import Context

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("real_mac_bench_w74", ROOT / "scripts" / "real_mac_bench.py")
rmb = importlib.util.module_from_spec(_spec)
sys.modules["real_mac_bench_w74"] = rmb
_spec.loader.exec_module(rmb)

DIGEST = "a" * 64


@pytest.fixture(autouse=True)
def no_mac(monkeypatch):
    import voxos.executors.mac as mac

    def boom(*a, **k):
        raise AssertionError("MacBackend must never be constructed in these tests")
    monkeypatch.setattr(mac.MacBackend, "__init__", boom)
    monkeypatch.setattr(rmb.MacProbe, "__init__", boom)


def probes(tmp_path: Path, **kw) -> doctor.Probes:
    install = tmp_path / "voxos"
    (install / "models" / "router").mkdir(parents=True, exist_ok=True)
    (install / "models" / "router" / "model.bin").write_text("x")
    home = tmp_path / "home"
    (home / ".voxos").mkdir(parents=True, exist_ok=True)
    (home / ".voxos" / "planner.json").write_text(json.dumps({"current": {"model": "qwen2.5:7b", "digest": DIGEST},
                                                              "history": []}))
    (tmp_path / "vosk" / "am").mkdir(parents=True, exist_ok=True)
    base = dict(accessibility=lambda: "granted", screen_recording=lambda: "granted", microphone=lambda: "granted",
                input_device=lambda: "MacBook Pro Microphone", ollama_tags=lambda: {"qwen2.5:7b": DIGEST},
                find_spec=lambda name: True, which=lambda n: "/usr/bin/say",
                api_key=lambda: ("Claude API key", False, "not set"),
                env={"HOME": str(home), "VOXOS_VOSK_MODEL": str(tmp_path / "vosk")}, install=install, cwd=install)
    base.update(kw)
    return doctor.Probes(**base)


def run(monkeypatch, capsys, pr, *flags):
    monkeypatch.setattr(cli, "doctor_probes", lambda args=None: pr)
    code = cli.main(["doctor", *flags])
    return code, capsys.readouterr().out


def lines_by_title(out: str) -> dict:
    got = {}
    for ln in out.splitlines():
        if ":" in ln and ln[:4].strip() in ("ok", "warn", "FAIL"):
            got[ln[5:].split(":")[0]] = ln[:4].strip()
    return got


# ------------------------------------------------------------------------------------------------ doctor
def test_only_the_optional_key_missing_warns_and_exits_0(monkeypatch, capsys, tmp_path):
    code, out = run(monkeypatch, capsys, probes(tmp_path))
    assert code == 0
    assert "warn Claude API key: not set" in out and "FAIL" not in out
    assert "all required checks pass; 1 optional warning" in out


def test_a_required_check_fails_exit_1(monkeypatch, capsys, tmp_path):
    code, out = run(monkeypatch, capsys, probes(tmp_path, input_device=lambda: None))
    assert code == 1
    assert lines_by_title(out)["Microphone input"] == "FAIL" and "1 required check failed" in out


def test_plain_doctor_checks_the_pin_and_screen_recording(monkeypatch, capsys, tmp_path):
    pr = probes(tmp_path, ollama_tags=lambda: {"qwen2.5:7b": "c" * 64}, screen_recording=lambda: "denied")
    code, out = run(monkeypatch, capsys, pr)
    by = lines_by_title(out)
    assert by["Planner model"] == "warn" and "isn't the pinned model" in out and "pinned aaaaaaaaaaaa" in out
    assert by["Screen Recording permission"] == "warn"
    assert code == 0                                        # both optional
    code, out = run(monkeypatch, capsys, probes(tmp_path / "b"))
    assert "Planner model: qwen2.5:7b installed, digest matches the pin" in out


@pytest.mark.parametrize("kw", [{}, {"input_device": lambda: None}, {"accessibility": lambda: "denied"},
                                {"ollama_tags": lambda: None}, {"microphone": lambda: "not_determined"},
                                {"find_spec": lambda n: False}, {"which": lambda n: None},
                                {"api_key": lambda: ("Claude API key", True, "from the Keychain")}])
def test_plain_and_json_agree(monkeypatch, capsys, tmp_path, kw):
    pr = probes(tmp_path, **kw)
    code_json, out_json = run(monkeypatch, capsys, pr, "--json")
    code_text, out_text = run(monkeypatch, capsys, pr)
    rep = json.loads(out_json)
    assert code_json == code_text == (0 if rep["ok"] else 1)
    want = {c["title"]: ("ok" if c["ok"] else "FAIL" if c["required"] else "warn") for c in rep["checks"]}
    assert lines_by_title(out_text) == want


def test_plain_doctor_runs_nothing(monkeypatch, capsys, tmp_path):
    def boom(*a, **k):
        raise AssertionError("doctor ran a process (osascript, a prompt)")
    monkeypatch.setattr(subprocess, "run", boom)
    monkeypatch.setattr(subprocess, "Popen", boom)
    code, out = run(monkeypatch, capsys, probes(tmp_path))
    assert code == 0 and "Accessibility permission: granted" in out


def test_real_probes_are_the_read_only_ones():
    pr = cli.doctor_probes(None)
    assert pr.accessibility is doctor._accessibility and pr.screen_recording is doctor._screen_recording
    assert pr.microphone is doctor._microphone and pr.api_key is not None
    assert not hasattr(cli, "doctor_checks")                # the second, disagreeing list is gone


def test_unknown_permission_is_reported_not_asked(monkeypatch, capsys, tmp_path):
    def raises():
        raise RuntimeError("no pyobjc")
    code, out = run(monkeypatch, capsys, probes(tmp_path, screen_recording=raises, accessibility=raises))
    assert "Accessibility permission: couldn't be read" in out and code == 1
    assert lines_by_title(out)["Screen Recording permission"] == "warn"


# ------------------------------------------------------------------------------------------------ installed apps
def _router():
    return cli.make_router()


def _plan(rp, text):
    r = _router()
    try:
        return [(a.tool, a.args) for a in rp.plan(text, r.parse(text), Context()).actions]
    except Escalate as e:
        return f"escalate: {e}"


def test_rules_installed_callable_is_lazy_and_asked_once():
    calls = []

    def apps():
        calls.append(1)
        return ["Calculator", "Dictionary", "Finder"]
    rp = RulePlanner(folders=[], installed=apps)
    assert calls == []
    assert rp.installed == ["Calculator", "Dictionary", "Finder"] and rp.installed and calls == [1]
    rp.installed = ["Notes"]
    assert rp.installed == ["Notes"]
    bad = RulePlanner(folders=[], installed=lambda: (_ for _ in ()).throw(OSError("no")))
    assert bad.installed is None                            # unreadable: only DEFAULT_APPS, as before
    assert RulePlanner(folders=[], installed=["Safari"]).installed == ["Safari"]
    assert RulePlanner(folders=[]).installed is None


def test_read_screen_of_an_installed_app():
    known = RulePlanner(folders=[], installed=lambda: ["Calculator", "Dictionary", "Finder"])
    assert _plan(known, "what's on the screen in calculator") == [("read_ui", {"app": "Calculator"})]
    assert _plan(known, "read the dictionary window") == [("read_ui", {"app": "Dictionary"})]
    assert "isn't an app" in _plan(RulePlanner(folders=[]), "what's on the screen in calculator")


def test_make_agent_passes_the_backends_apps():
    import argparse
    args = argparse.Namespace(backend="sim", planner="rules", policy="normal", dry_run=False, max_steps=10,
                              no_log=True, log_dir="logs/sessions", command="text", no_retrain=True)
    agent, _ = cli.make_agent(args, confirm=lambda *a, **k: True)
    rp = agent.planners["rules"]
    assert rp.installed == agent.registry.backend.installed_apps()


# ------------------------------------------------------------------------------------------------ the real-Mac kit
def test_kit_dry_run_reads_calculator_and_dictionary_like_the_mac(tmp_path):
    out = tmp_path / "out"
    code = rmb.main(["--planner", "rules", "--ids", "read-calculator", "read-dictionary", "app-open-calculator",
                     "--out", str(out)], input_fn=lambda q: "no")
    assert code == 0
    by = {r["id"]: r for r in json.loads((out / "results.json").read_text())["results"]}
    for tid, app in (("read-calculator", "Calculator"), ("read-dictionary", "Dictionary")):
        assert by[tid]["status"] == "pass", by[tid]
        acts = by[tid]["turns"][0]["actions"]
        # read_ui, as on the Mac (the sim's empty tree made it look, the canvas-app path)
        assert [a["tool"] for a in acts] == ["read_ui"] and acts[0]["args"] == {"app": app}
    assert by["app-open-calculator"]["status"] == "pass"


def test_kit_rules_planner_keeps_the_apps():
    setup = rmb.sim_setup()
    assert {"Calculator", "Dictionary", "Font Book"} <= set(setup["installed"])
    assert setup["app_text"]["Calculator"] and setup["app_text"]["Dictionary"]
