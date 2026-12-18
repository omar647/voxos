"""Retention policy and `voxos privacy` (core/retention.py). ~/.voxos/locked is never touched."""

import os
import time

import pytest

from voxos import cli
from voxos.core import retention as R

DAY = 86400


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    (h / ".voxos" / "locked").mkdir(parents=True)
    (h / ".voxos" / "locked" / "hidden.jsonl").write_text("secret set\n")
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("VOXOS_AUDIT_DIR", raising=False)     # the stores relative to tmp_path, as in real use
    return h


def _file(p, age_days=0.0, size=10):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x" * size)
    t = time.time() - age_days * DAY
    os.utime(p, (t, t))
    return p


def _locked_intact(home):
    assert (home / ".voxos" / "locked" / "hidden.jsonl").read_text() == "secret set\n"


def test_prune_removes_old_files_and_keeps_new(home, tmp_path):
    old = _file(tmp_path / "logs" / "sessions" / "2026-10-01.jsonl", 40)
    new = _file(tmp_path / "logs" / "sessions" / "2026-12-17.jsonl", 1)
    ctx = _file(home / ".voxos" / "last_context.json", 2)
    gone = R.prune(R.default_stores(overrides={}))
    assert str(old) in gone and str(ctx) in gone and not old.exists() and new.exists()
    _locked_intact(home)


def test_size_cap_drops_oldest_first_but_never_the_newest(home, tmp_path):
    d = tmp_path / "logs" / "audit"
    a = _file(d / "a.jsonl", 3, 600_000)
    b = _file(d / "b.jsonl", 2, 600_000)
    c = _file(d / "c.jsonl", 1, 600_000)
    stores = R.default_stores(overrides={"audit": {"max_mb": 1}})
    R.prune(stores)
    assert not a.exists() and not b.exists() and c.exists()


def test_overrides_from_config(home):
    (home / ".voxos" / "config.json").write_text('{"retention": {"sessions": {"days": 7, "max_mb": null}}}')
    s = {x.name: x for x in R.default_stores()}
    assert s["sessions"].days == 7 and s["sessions"].max_mb is None and s["audit"].days == 30


def test_skills_are_kept_until_cleared(home):
    sk = _file(home / ".voxos" / "skills" / "morning.json", 400)
    R.prune(R.default_stores(overrides={}))
    assert sk.exists()
    R.clear(R.default_stores(overrides={}), ["skills"])
    assert not sk.exists()


def test_clear_all_never_touches_locked(home, tmp_path):
    _file(tmp_path / "logs" / "sessions" / "x.jsonl")
    _file(home / ".voxos" / "mic_test" / "01.wav")
    gone = R.clear(R.default_stores(overrides={}))
    assert len(gone) == 2
    _locked_intact(home)
    assert (home / ".voxos" / "config.json").exists() is False     # nothing made up either


def test_a_store_pointed_into_locked_is_refused(home):
    bad = R.Store("evil", "~/.voxos/locked", "x", 0)
    assert R.clear([bad], ["evil"]) == [] and R.prune([bad]) == [] and R.report([bad]) == []
    with pytest.raises(R.LockedPathError):
        R.check_not_locked(home / ".voxos" / "locked" / "hidden.jsonl")
    _locked_intact(home)


def test_a_link_into_locked_is_refused(home, tmp_path):
    d = tmp_path / "logs" / "sessions"
    d.mkdir(parents=True)
    os.symlink(home / ".voxos" / "locked" / "hidden.jsonl", d / "link.jsonl")
    os.symlink(home / ".voxos" / "locked", tmp_path / "logs" / "audit")
    R.clear(R.default_stores(overrides={}))
    R.prune(R.default_stores(overrides={"sessions": {"days": 0}}))
    _locked_intact(home)


def test_cli_show_prune_clear(home, tmp_path, capsys):
    f = _file(tmp_path / "logs" / "sessions" / "x.jsonl")
    assert cli.main(["privacy"]) == 0
    out = capsys.readouterr().out
    assert "sessions" in out and "kept 30 days" in out and "locked" in out
    assert cli.main(["privacy", "clear", "sessions"]) == 0      # no --yes: only lists
    assert f.exists() and "would remove 1" in capsys.readouterr().out
    assert cli.main(["privacy", "clear", "nope", "--yes"]) == 2
    assert cli.main(["privacy", "clear", "sessions", "--yes"]) == 0
    assert not f.exists()
    assert cli.main(["privacy", "prune"]) == 0
    _locked_intact(home)


def test_bench_registry_writes_no_audit(monkeypatch):
    from voxos.eval.benchmark import Task, sim_agent_factory
    monkeypatch.delenv("VOXOS_BENCH_AUDIT", raising=False)
    agent, _ = sim_agent_factory("rules", router=None, planners={})(Task(id="t", turns=["open safari"]))
    assert agent.registry.audit is None
