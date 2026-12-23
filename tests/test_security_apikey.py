"""The Claude API key from a file or the Keychain (core/apikey.py). The Keychain is faked: no `security` call is
ever made here, and the code only ever builds a read-only find-generic-password command."""

from __future__ import annotations

import os
import subprocess
import types

import pytest

from voxos import cli
from voxos.core import apikey as K


def keyfile(tmp_path, text="sk-ant-test-123\n", mode=0o600, name="key"):
    p = tmp_path / name
    p.write_text(text)
    os.chmod(p, mode)
    return p


class Run:
    def __init__(self, out="sk-ant-kc-456\n", code=0):
        self.calls = []
        self.out, self.code = out, code

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        return types.SimpleNamespace(stdout=self.out, returncode=self.code)


def test_file_read_only_when_private(tmp_path):
    assert K.read_key_file(str(keyfile(tmp_path))) == ("sk-ant-test-123", "")
    k, why = K.read_key_file(str(keyfile(tmp_path, mode=0o644, name="open")))
    assert k is None and "readable by others" in why and "chmod 600" in why
    assert K.read_key_file(str(keyfile(tmp_path, text="\n", name="empty")))[1].endswith("is empty")
    assert "can't read" in K.read_key_file(str(tmp_path / "missing"))[1]
    assert "isn't a file" in K.read_key_file(str(tmp_path))[1]


def test_key_file_in_locked_is_refused(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".voxos" / "locked").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    k, why = K.read_key_file(str(home / ".voxos" / "locked" / "key"))
    assert k is None and "never touches" in why


def test_keychain_is_read_only():
    run = Run()
    assert K.read_keychain("voxos-anthropic:me", run) == ("sk-ant-kc-456", "")
    assert run.calls == [["/usr/bin/security", "find-generic-password", "-s", "voxos-anthropic", "-a", "me", "-w"]]
    assert K.keychain_command("svc") == ["/usr/bin/security", "find-generic-password", "-s", "svc", "-w"]
    for spec in ("a", "a:b", "x y:z"):
        cmd = K.keychain_command(spec)
        assert cmd[1] == "find-generic-password" and cmd[-1] == "-w"      # never add/delete/set
    k, why = K.read_keychain("svc", Run(out="", code=44))
    assert k is None and "no Keychain item" in why
    assert K.read_keychain(":acct", Run())[1] == "no Keychain service named"

    def boom(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 15)
    assert "failed" in K.read_keychain("svc", boom)[1]


def test_order_flags_then_environment_then_config(tmp_path):
    f = str(keyfile(tmp_path))
    run = Run()
    assert K.resolve_api_key(f, "svc", env={}, config={}, run=run).source == "file"
    assert run.calls == []
    r = K.resolve_api_key(None, "svc", env={"ANTHROPIC_API_KEY": "x"}, config={}, run=run)
    assert (r.key, r.source) == ("sk-ant-kc-456", "keychain")
    r = K.resolve_api_key(env={"ANTHROPIC_API_KEY": "x"}, config={"anthropic_api_key_file": f}, run=run)
    assert (r.key, r.source) == (None, "environment")        # the planner reads the env itself, as before
    r = K.resolve_api_key(env={}, config={"anthropic_api_key_file": f}, run=run)
    assert (r.key, r.source) == ("sk-ant-test-123", "config file")
    r = K.resolve_api_key(env={}, config={"anthropic_api_key_keychain": "svc"}, run=run)
    assert (r.key, r.source) == ("sk-ant-kc-456", "config keychain")
    r = K.resolve_api_key(env={}, config={}, run=run)
    assert (r.key, r.source, r.problem) == (None, "", "")


def test_a_bad_flag_falls_through_and_says_why(tmp_path):
    bad = str(keyfile(tmp_path, mode=0o644))
    r = K.resolve_api_key(bad, None, env={"ANTHROPIC_API_KEY": "x"}, config={})
    assert r.source == "environment" and "readable by others" in r.problem


def test_cli_passes_the_key_to_the_planner_not_the_environment(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    seen = {}

    class Planner:
        def __init__(self, api_key=None, **kw):
            seen["key"] = api_key
    monkeypatch.setattr("voxos.agent.claude.ClaudePlanner", Planner)
    args = cli.build_parser().parse_args(["say", "--planner", "claude", "--api-key-file", str(keyfile(tmp_path)), "x"])
    key = cli.api_key_for(args)
    assert key == "sk-ant-test-123" and "ANTHROPIC_API_KEY" not in os.environ
    ps = cli.make_llm_planners("claude", api_key=key)
    assert seen["key"] == "sk-ant-test-123" and isinstance(ps["claude"], Planner)
    args = cli.build_parser().parse_args(["say", "--api-key-file", str(tmp_path / "nope"), "x"])
    assert cli.api_key_for(args) is None
    assert "[api key: can't read the key file" in capsys.readouterr().err


def test_no_flags_no_config_changes_nothing(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))          # no ~/.voxos/config.json
    args = cli.build_parser().parse_args(["say", "x"])
    assert args.api_key_file is None and args.api_key_keychain is None
    assert cli.api_key_for(args) is None


@pytest.mark.parametrize("cmd", ["text", "say", "listen"])
def test_flags_on_every_session_command(cmd):
    extra = ["x"] if cmd == "say" else []
    a = cli.build_parser().parse_args([cmd, "--api-key-keychain", "svc:me", *extra])
    assert a.api_key_keychain == "svc:me"


def test_doctor_says_where_the_key_comes_from_never_the_key(tmp_path, monkeypatch):
    f = str(keyfile(tmp_path))
    run = Run()
    args = cli.build_parser().parse_args(["doctor", "--api-key-file", f])
    name, ok, detail = cli.api_key_check(args, env={}, config={}, run=run)
    assert (name, ok) == ("Claude API key", True) and f in detail and "sk-ant" not in detail and not run.calls
    args = cli.build_parser().parse_args(["doctor", "--api-key-keychain", "svc:me"])
    ok, detail = cli.api_key_check(args, env={}, config={}, run=run)[1:]
    assert ok and "Keychain (svc:me)" in detail and "sk-ant" not in detail
    assert run.calls == [[K.SECURITY, "find-generic-password", "-s", "svc", "-a", "me", "-w"]]
    ok, detail = cli.api_key_check(None, env={"ANTHROPIC_API_KEY": "sk-ant-env-789"}, config={}, run=run)[1:]
    assert ok and "environment (ANTHROPIC_API_KEY)" in detail and "sk-ant" not in detail
    ok, detail = cli.api_key_check(None, env={}, config={"anthropic_api_key_file": f}, run=run)[1:]
    assert ok and "config.json" in detail and "sk-ant" not in detail
    ok, detail = cli.api_key_check(None, env={}, config={"anthropic_api_key_keychain": "voxos-anthropic"},
                                   run=run)[1:]
    assert ok and "Keychain (voxos-anthropic)" in detail and "config.json" in detail and "sk-ant" not in detail
    ok, detail = cli.api_key_check(None, env={}, config={"anthropic_api_key_keychain": "x"}, run=Run(out="", code=44))[1:]
    assert not ok and "not set" in detail and "no Keychain item" in detail


def test_doctor_command_prints_the_source(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    f = str(keyfile(tmp_path))
    from voxos import doctor
    monkeypatch.setattr(cli, "doctor_probes", lambda args=None: doctor.Probes(
        accessibility=lambda: "granted", screen_recording=lambda: "granted", microphone=lambda: "granted",
        input_device=lambda: "Mic", ollama_tags=lambda: None, find_spec=lambda n: True, which=lambda n: "/usr/bin/say",
        api_key=lambda: cli.api_key_check(args, env={}, config={}), env={"HOME": str(tmp_path)}, install=tmp_path,
        cwd=tmp_path))
    args = cli.build_parser().parse_args(["doctor", "--api-key-file", f])
    cli.cmd_doctor(args)
    out = capsys.readouterr().out
    assert "Claude API key: from the key file" in out and "sk-ant" not in out
