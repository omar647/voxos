"""Worker 59: the CLI hooks the macOS app uses (macos-app/README.md hooks 6 and 7, docs/CLI_JSON.md):
`voxos doctor --json` and `voxos policy --json`. Every doctor probe is a fake: nothing here asks for a permission,
opens the microphone or talks to Ollama."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from voxos import cli, doctor
from voxos.core.tools import TOOLS
from voxos.executors.capabilities import TOOL_CAPABILITY
from voxos.executors.policy_info import describe

DIGEST = "a" * 64


def _boom():
    raise AssertionError("a real probe ran")


def fake_probes(tmp_path: Path, **kw) -> doctor.Probes:
    install = tmp_path / "voxos"
    (install / "models" / "router").mkdir(parents=True)
    (install / "models" / "router" / "model.bin").write_text("x")
    home = tmp_path / "home"
    home.mkdir()
    base = dict(accessibility=lambda: "granted", screen_recording=lambda: "denied", microphone=lambda: "granted",
                input_device=lambda: "MacBook Pro Microphone",
                ollama_tags=lambda: {"qwen2.5:7b": DIGEST},
                find_spec=lambda name: name == "mlx_whisper", which=lambda n: "/usr/bin/say",
                api_key=lambda: ("Claude API key", False, "not set"),
                env={"HOME": str(home)}, install=install, cwd=install)
    base.update(kw)
    return doctor.Probes(**base)


def by_id(rep: dict) -> dict:
    return {c["id"]: c for c in rep["checks"]}


def test_doctor_report_shape_and_required(tmp_path):
    rep = doctor.report(fake_probes(tmp_path))
    assert rep["v"] == 1 and rep["schema"] == "voxos.doctor"
    json.dumps(rep)                                            # serialisable as is
    for c in rep["checks"]:
        assert set(c) == {"id", "title", "kind", "ok", "required", "detail", "fix"}
        assert c["kind"] in ("permission", "audio", "service", "model", "config", "component")
        assert (c["fix"] is None) == c["ok"] or c["id"] in ("say", "vosk")
    ids = by_id(rep)
    assert list(ids) == ["accessibility", "microphone", "screen_recording", "input_device", "ollama",
                         "planner_model", "api_key", "router_model", "mlx_whisper", "vosk", "say"]
    # screen recording, vosk, the key are optional: the report is still ok
    assert rep["ok"] is True
    assert ids["screen_recording"]["ok"] is False and ids["screen_recording"]["required"] is False
    assert rep["permissions"] == {"accessibility": "granted", "microphone": "granted",
                                  "screen_recording": "denied", "automation": "unknown"}
    assert rep["input_device"] == "MacBook Pro Microphone"
    assert rep["ollama"] == {"reachable": True, "host": "http://localhost:11434", "models": ["qwen2.5:7b"]}
    p = rep["planner"]
    assert p["model"] == "qwen2.5:7b" and p["source"] == "defaults" and p["pinned"] is False
    assert p["installed"] is True and p["digest"] is None and p["digest_ok"] is None


def test_doctor_required_failures(tmp_path):
    rep = doctor.report(fake_probes(tmp_path, microphone=lambda: "not_determined", input_device=lambda: None))
    ids = by_id(rep)
    assert rep["ok"] is False
    assert ids["microphone"]["detail"] == "not asked yet" and "Microphone" in ids["microphone"]["fix"]
    assert ids["input_device"]["ok"] is False


def test_doctor_probe_errors_become_failed_checks(tmp_path):
    def raises():
        raise RuntimeError("PortAudio not initialized")
    rep = doctor.report(fake_probes(tmp_path, accessibility=raises, input_device=raises,
                                    microphone=lambda: "weird", ollama_tags=raises))
    ids = by_id(rep)
    assert rep["permissions"]["accessibility"] == "unknown" and rep["permissions"]["microphone"] == "unknown"
    assert "PortAudio" in ids["input_device"]["detail"]
    assert rep["ollama"]["reachable"] is False and ids["ollama"]["required"] is False
    assert ids["planner_model"]["ok"] is False and "isn't answering" in ids["planner_model"]["detail"]


def _pin(home: Path, model="voxos-planner", digest=DIGEST) -> Path:
    from voxos.agent import model_pin as mp
    path = home / ".voxos" / "planner.json"
    mp.promote(mp.PlannerPin(model=model, digest=digest, prompt="compact", output_format="schema-why",
                             examples=0), path)
    return path


def test_doctor_planner_pin_matches(tmp_path):
    pr = fake_probes(tmp_path, ollama_tags=lambda: {"voxos-planner:latest": DIGEST, "qwen2.5:7b": "b" * 64})
    _pin(Path(pr.env["HOME"]))
    rep = doctor.report(pr)
    p = rep["planner"]
    assert p["source"] == "pin" and p["pinned"] and p["model"] == "voxos-planner"
    assert p["digest"] == DIGEST and p["installed_digest"] == DIGEST and p["digest_ok"] is True
    assert p["prompt"] == "compact" and p["output_format"] == "schema-why" and p["examples"] == 0
    assert p["pin_file"].endswith(".voxos/planner.json")
    assert by_id(rep)["planner_model"]["ok"] is True
    assert rep["paths"]["planner_pin"]["exists"] is True


def test_doctor_planner_digest_mismatch_and_missing(tmp_path):
    pr = fake_probes(tmp_path, ollama_tags=lambda: {"voxos-planner:latest": "c" * 64})
    _pin(Path(pr.env["HOME"]))
    rep = doctor.report(pr)
    c = by_id(rep)["planner_model"]
    assert rep["planner"]["digest_ok"] is False and c["ok"] is False
    assert "isn't the pinned model" in c["detail"] and "voxos model check" in c["fix"]
    assert "ollama pull" not in c["fix"]                      # a pinned model is never "pulled" by advice
    rep = doctor.report(fake_probes(tmp_path / "b", ollama_tags=lambda: {}))
    c = by_id(rep)["planner_model"]
    assert rep["ollama"]["reachable"] is True and c["ok"] is False
    assert c["fix"] == "ollama pull qwen2.5:7b"


def test_doctor_env_model_overrides_pin(tmp_path):
    pr = fake_probes(tmp_path)
    _pin(Path(pr.env["HOME"]))
    pr.env["VOXOS_OLLAMA_MODEL"] = "qwen2.5:7b"
    p = doctor.report(pr)["planner"]
    assert p["source"] == "env" and p["model"] == "qwen2.5:7b" and p["digest"] is None


def test_doctor_paths(tmp_path):
    pr = fake_probes(tmp_path)
    pr.env["VOXOS_AUDIT_DIR"] = str(tmp_path / "audit")
    rep = doctor.report(pr)
    paths = rep["paths"]
    home = Path(pr.env["HOME"]) / ".voxos"
    for k in ("install", "voxos_home", "config", "planner_pin", "router_model", "vosk_model", "sessions", "audit",
              "context", "skills", "mic_test"):
        assert set(paths[k]) == {"path", "exists"}
    assert paths["install"]["exists"] and paths["router_model"]["exists"]
    assert paths["sessions"]["path"] == str(pr.install / "logs" / "sessions")
    assert paths["audit"]["path"] == str(tmp_path / "audit")
    assert paths["skills"]["path"] == str(home / "skills")
    assert not any("locked" in v["path"] for v in paths.values())


def test_cli_doctor_json(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "doctor_probes", lambda args=None: fake_probes(tmp_path))
    code = cli.main(["doctor", "--json"])
    out = capsys.readouterr().out
    lines = out.strip().splitlines()
    assert len(lines) == 1                                     # one object, one line, nothing else on stdout
    rep = json.loads(lines[0])
    assert code == 0 and rep["schema"] == "voxos.doctor"
    monkeypatch.setattr(cli, "doctor_probes",
                        lambda args=None: fake_probes(tmp_path / "x", input_device=lambda: None))
    assert cli.main(["doctor", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False


def test_cli_doctor_text_uses_the_report(monkeypatch, capsys, tmp_path):
    # worker 74: plain doctor prints doctor.report's checks (it had its own list); the optional key only warns
    monkeypatch.setattr(cli, "doctor_probes", lambda args=None: fake_probes(tmp_path))
    assert cli.main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert "Ollama: answering" in out and "warn Claude API key: not set" in out and "FAIL" not in out


# ------------------------------------------------------------------------------------------------ policy
def test_policy_describe_normal():
    d = describe("normal")
    assert d["v"] == 1 and d["schema"] == "voxos.policy" and d["mode"] == "normal"
    assert d["confirm"] == {"safe": False, "moderate": False, "dangerous": True, "blocked": False}
    assert d["confirm_from"] == "dangerous"
    assert d["capabilities"]["granted"] == ["read", "local", "external", "code"]
    assert d["capabilities"]["all_granted"] is True
    assert [t["tool"] for t in d["tools"]] == list(TOOLS)
    for t in d["tools"]:
        assert t["capability"] == TOOL_CAPABILITY[t["tool"]].value
        assert t["base_risk"] == TOOLS[t["tool"]].risk.name.lower()
        assert t["granted"] is True
    send = next(t for t in d["tools"] if t["tool"] == "send_message")
    assert send["confirmed_at_base"] is True
    assert next(t for t in d["tools"] if t["tool"] == "open_app")["confirmed_at_base"] is False
    assert all(r["applies"] for r in d["rules"])
    assert {r["decision"] for r in d["rules"]} <= {"confirm", "block", "refuse", "record"}
    assert any("40" in r["text"] for r in d["rules"] if r["id"] == "rate_limit")
    json.dumps(d)


def test_policy_modes_follow_safety_policy():
    s, y = describe("strict"), describe("yolo")
    assert s["confirm_from"] == "moderate" and s["confirm"]["moderate"] is True
    assert y["confirm_from"] is None and not any(y["confirm"].values())
    assert not next(r for r in y["rules"] if r["id"] == "dangerous_confirmed")["applies"]
    assert next(r for r in y["rules"] if r["id"] == "blocked_never_run")["applies"]
    assert [m["mode"] for m in s["modes"]] == ["strict", "normal", "yolo"]


def test_policy_capabilities():
    d = describe("normal", "read,local")
    assert d["capabilities"]["granted"] == ["read", "local"] and not d["capabilities"]["all_granted"]
    off = {t["tool"] for t in d["tools"] if not t["granted"]}
    assert {"send_message", "open_url", "run_shell", "applescript"} <= off
    assert "open_app" not in off
    with pytest.raises(ValueError):
        describe("normal", "bogus")
    with pytest.raises(ValueError):
        describe("reckless")


def test_cli_policy_json(capsys):
    assert cli.main(["policy", "--json"]) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["mode"] == "normal"
    assert cli.main(["policy", "--json", "--policy", "strict", "--capabilities", "read"]) == 0
    d = json.loads(capsys.readouterr().out)
    assert d["mode"] == "strict" and d["capabilities"]["granted"] == ["read"]
    assert cli.main(["policy", "--capabilities", "bogus"]) == 2
    assert cli.main(["policy"]) == 0
    assert "policy: normal" in capsys.readouterr().out


def test_docs_list_every_key():
    """docs/CLI_JSON.md names every top-level key of both objects and every check id."""
    doc = (Path(__file__).resolve().parents[1] / "docs" / "CLI_JSON.md").read_text()
    for k in describe("normal"):
        assert f"`{k}`" in doc, k
    for k in ("v", "schema", "ok", "voxos", "python", "checks", "permissions", "input_device", "planner", "ollama",
              "paths"):
        assert f"`{k}`" in doc, k
    for cid in ("accessibility", "microphone", "screen_recording", "input_device", "ollama", "planner_model",
                "api_key", "router_model", "mlx_whisper", "vosk", "say"):
        assert f"`{cid}`" in doc, cid
