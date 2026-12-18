import os
import json
import time
from datetime import datetime

from voxos.core.types import Action, Risk
from voxos.executors.audit import AuditLog, read_audit


def test_roundtrip(tmp_path):
    log = AuditLog(tmp_path / "audit")
    a = Action("run_shell", {"command": "ls"}, why="look around", id="abc12345")
    e = log.record(a, Risk.SAFE, "read-only", "allow", True, None, 1.23456)
    got = log.read()
    assert got == [e]
    assert got[0] == {"ts": e["ts"], "action": {"id": "abc12345", "tool": "run_shell", "args": {"command": "ls"},
                                                 "why": "look around"},
                      "risk": "SAFE", "reason": "read-only", "decision": "allow", "ok": True, "error": None,
                      "duration_ms": 1.235}


def test_file_per_day_and_append_only(tmp_path):
    t = [datetime(2026, 1, 15, 23, 59).timestamp()]
    log = AuditLog(tmp_path, clock=lambda: t[0])
    log.record(Action("say", {"text": "a"}), Risk.SAFE, "", "allow", True)
    log.record(Action("say", {"text": "b"}), Risk.SAFE, "", "allow", True)
    t[0] += 120
    log.record(Action("say", {"text": "c"}), Risk.DANGEROUS, "x", "declined", False, "user declined")
    names = sorted(p.name for p in tmp_path.iterdir())
    assert names == ["2026-01-15.jsonl", "2026-01-16.jsonl"]
    assert len((tmp_path / "2026-01-15.jsonl").read_text().splitlines()) == 2
    assert [e["action"]["args"]["text"] for e in log.read()] == ["a", "b", "c"]
    assert [e["action"]["args"]["text"] for e in log.read("2026-01-16")] == ["c"]
    assert log.tail(1)[0]["decision"] == "declined"
    # a second logger appends rather than truncating
    AuditLog(tmp_path, clock=lambda: t[0]).record(Action("done", {"summary": "s"}), Risk.SAFE, "", "allow", True)
    assert len(read_audit(tmp_path)) == 4


def test_reader_tolerates_torn_lines_and_missing_dir(tmp_path):
    log = AuditLog(tmp_path)
    log.record(Action("say", {"text": "ok"}), Risk.SAFE, "", "allow", True)
    with open(log.path_for(), "a") as f:
        f.write('{"ts": 1, "broken\n\n')
    assert len(log.read()) == 1
    assert AuditLog(tmp_path / "nope").read() == []


def test_redaction_and_unjsonable_args(tmp_path):
    log = AuditLog(tmp_path)
    log.record(Action("type_text", {"text": "hunter2", "obj": object()}), Risk.BLOCKED, "pw", "blocked", False,
               redact=("text",))
    raw = log.path_for()
    content = open(raw).read()
    assert "hunter2" not in content and "[redacted]" in content
    json.loads(content.splitlines()[0])


def test_risk_none_for_invalid(tmp_path):
    log = AuditLog(tmp_path)
    e = log.record(Action("nope"), None, "invalid arguments", "invalid", False, "unknown tool")
    assert e["risk"] is None and log.read()[0]["error"] == "unknown tool"


def test_default_directory_is_logs_audit(monkeypatch):
    monkeypatch.delenv("VOXOS_AUDIT_DIR", raising=False)
    assert AuditLog().directory == "logs/audit"
    assert AuditLog(clock=time.time).path_for(datetime(2026, 3, 1, 12).timestamp()).endswith("logs/audit/2026-03-01.jsonl")


def test_audit_dir_env_overrides_default(monkeypatch, tmp_path):
    monkeypatch.setenv("VOXOS_AUDIT_DIR", str(tmp_path / "a"))
    assert AuditLog().directory == str(tmp_path / "a")
    AuditLog().record(Action("open_app", {"name": "Safari"}), None, "x", "allow", True)
    assert list((tmp_path / "a").glob("*.jsonl"))
    from voxos.core.retention import default_stores
    assert next(s for s in default_stores({}) if s.name == "audit").path == str(tmp_path / "a")


def test_suite_never_writes_the_real_audit_log():
    """conftest points VOXOS_AUDIT_DIR at a temp folder: cli.make_registry's log lands there, not in logs/audit."""
    from voxos import cli
    assert os.environ.get("VOXOS_AUDIT_DIR")
    reg = cli.make_registry(cli.make_backend("sim"))
    assert os.path.abspath(reg.audit.directory) != os.path.abspath("logs/audit")
    assert os.environ["VOXOS_AUDIT_DIR"] == reg.audit.directory
