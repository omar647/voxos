"""Secrets never reach disk, and what VoxOS writes is readable by the user only (docs/SECURITY.md, Data retention)."""

import json
import os
import stat

from voxos.agent.session_log import SessionLog, turn_record
from voxos.core.context import Context
from voxos.core.privacy import append_private, has_secret, redact, redact_obj, write_private
from voxos.core.types import Action, Risk, StepResult, Transcript, TurnResult
from voxos.executors.audit import AuditLog


def _mode(p) -> int:
    return stat.S_IMODE(os.stat(p).st_mode)


# ------------------------------------------------------------------------------------------------ what is a secret
def test_password_after_its_label_is_redacted():
    assert redact("sign me in as omar with password hunter2") == "sign me in as omar with password [redacted]"
    assert redact("my password is hunter2 ok") == "my password is [redacted] ok"
    assert redact("text sam my wifi password, it's hunter22") == "text sam my wifi password, it's [redacted]"
    assert redact("pin: 4411") == "pin: [redacted]"


def test_words_after_password_that_are_not_one_stay():
    for s in ("the password is in the drawer", "change my password", "send my password to sam",
              "open the password manager"):
        assert redact(s) == s


def test_keys_and_tokens_by_shape():
    assert "sk-proj" not in redact("export OPENAI_API_KEY=sk-proj-abcdefghijklmnop1234")
    assert redact("ghp_abcdefghijklmnopqrstuvwxyz0123") == "[redacted:github token]"
    assert "AKIA" not in redact("key AKIAABCDEFGHIJKLMNOP here")
    assert "xoxb" not in redact("xoxb-1234567890-abcdef")
    assert redact("token=abcd1234efgh") == "token=[redacted]"
    assert "BEGIN" not in redact("-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----")
    assert redact("Authorization: Bearer abcdefghijklmnopqrstuvwxyz") == "Authorization: [redacted:token]"


def test_card_numbers_need_the_luhn_check():
    assert redact("my card is 4111 1111 1111 1111 ok") == "my card is [redacted:card] ok"
    assert redact("4111-1111-1111-1111") == "[redacted:card]"
    assert redact("order 12345678901234") == "order 12345678901234"     # not a card number
    assert redact("call 555-123-4567") == "call 555-123-4567"            # a phone number stays
    assert redact("ssn 123-45-6789") == "ssn [redacted:ssn]"


def test_plain_requests_are_unchanged():
    for s in ("open safari and go to github.com", "text sam I'm running 10 minutes late", "run pwd",
              "set the volume to 40", "the secret garden", "email nina@example.com about the token ring"):
        assert redact(s) == s
        assert not has_secret(s)


def test_redact_obj_walks_nested_values():
    v = redact_obj({"a": ["password hunter2", {"b": "fine"}], "n": 3})
    assert v == {"a": ["password [redacted]", {"b": "fine"}], "n": 3}


# ------------------------------------------------------------------------------------------------ private files
def test_append_private_makes_0600_in_0700(tmp_path):
    p = tmp_path / "logs" / "x.jsonl"
    append_private(p, "one\n")
    append_private(p, "two\n")
    assert p.read_text() == "one\ntwo\n"
    assert _mode(p) == 0o600
    assert _mode(p.parent) == 0o700


def test_append_private_tightens_an_old_world_readable_file(tmp_path):
    p = tmp_path / "old.jsonl"
    p.write_text("x\n")
    os.chmod(p, 0o644)
    append_private(p, "y\n")
    assert _mode(p) == 0o600


def test_write_private_is_atomic_and_0600(tmp_path):
    p = tmp_path / "d" / "c.json"
    write_private(p, "{}")
    write_private(p, '{"a": 1}')
    assert json.loads(p.read_text()) == {"a": 1}
    assert _mode(p) == 0o600
    assert [f.name for f in p.parent.iterdir()] == ["c.json"]      # no temp file left


# ------------------------------------------------------------------------------------------------ the writers
def test_audit_log_redacts_and_is_private(tmp_path):
    log = AuditLog(tmp_path / "audit", clock=lambda: 1_800_000_000.0)
    a = Action("type_text", {"text": "my password is hunter2"}, why="password hunter2")
    e = log.record(a, Risk.MODERATE, "typing", "allow", True, error="pin: 4411",
                   extra={"capability": "local", "provenance": None})
    assert e["action"]["args"]["text"] == "my password is [redacted]"
    assert e["action"]["why"] == "password [redacted]" and e["error"] == "pin: [redacted]"
    assert e["capability"] == "local" and "provenance" not in e
    path = log.path_for(1_800_000_000.0)
    assert "hunter2" not in open(path).read() and "4411" not in open(path).read()
    assert _mode(path) == 0o600 and _mode(os.path.dirname(path)) == 0o700


def _turn(text: str, actions: list[Action]) -> TurnResult:
    return TurnResult(Transcript(text), None, [], [StepResult(a, True) for a in actions], "ok", True, 1.0)


def test_session_line_redacts_utterance_and_actions(tmp_path):
    tr = _turn("sign me in as omar with password hunter2",
               [Action("fill_form", {"fields": "the user omar, the password hunter2"})])
    rec = turn_record(tr)
    assert "hunter2" not in json.dumps(rec)
    log = SessionLog(tmp_path / "sessions")
    log.write(tr)
    assert "hunter2" not in log.path().read_text()
    assert _mode(log.path()) == 0o600


def test_session_line_unchanged_without_secrets():
    tr = _turn("open safari", [Action("open_app", {"name": "Safari"})])
    rec = turn_record(tr)
    assert rec["utterance"] == "open safari" and rec["actions"] == [{"tool": "open_app", "args": {"name": "Safari"}}]


def test_saved_context_is_private_and_redacted(tmp_path):
    ctx = Context()
    ctx.last_utterance = "log in with password hunter2"
    p = tmp_path / ".voxos" / "last_context.json"
    ctx.save(p)
    assert "hunter2" not in p.read_text() and _mode(p) == 0o600


def test_skill_files_are_private(tmp_path):
    from voxos.learn.demo import Skill, SkillLibrary
    lib = SkillLibrary(tmp_path / "skills")
    p = lib.save(Skill(name="morning", triggers=["morning routine"], steps=[]))
    assert _mode(p) == 0o600
