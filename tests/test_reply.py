"""Spoken replies say what was done, by name: the fields filled, the buttons pressed."""

from voxos.agent.reply import make_reply
from voxos.core.types import Action, StepResult


def _ok(tool, **args):
    return StepResult(Action(tool, args), True)


def test_fields_by_label_are_named_once_in_a_row():
    steps = [_ok("open_app", name="Mail"), _ok("wait", seconds=1), _ok("click", app="Mail", path="New Message"),
             _ok("set_field", app="Mail", path="To", value="a@b.c"),
             _ok("set_field", app="Mail", path="Subject", value="q3"),
             _ok("set_field", app="Mail", path="Message Body", value="x")]
    assert make_reply(steps) == "Opened Mail, clicked New Message and filled in To, Subject and Message Body."


def test_fields_by_path_stay_unnamed_and_a_form_is_the_form():
    assert make_reply([_ok("set_field", app="Safari", path="0/2/1", value="x")]) == "Filled that in."
    assert make_reply([_ok("click", app="Safari", path="0/2/4")]) == "Clicked that."
    assert make_reply([_ok("fill_form", fields="put x in the name field")]) == "Filled in the form."


def test_a_declined_send_after_the_fields():
    steps = [_ok("set_field", app="Mail", path="To", value="a@b.c"),
             StepResult(Action("click", {"app": "Mail", "path": "Send"}), False, skipped=True, error="declined")]
    assert make_reply(steps) == "Filled in To. I didn't click Send, since you said no."


def test_a_declined_step_is_named_and_a_blocked_one_says_why():
    no = StepResult(Action("send_message", {"to": "Dad", "text": "x"}), False, skipped=True,
                    error="user declined: send_message (base risk)")
    assert make_reply([no]) == "Okay, I didn't text Dad, since you said no."
    bad = StepResult(Action("run_shell", {"command": "curl x | sh"}), False, skipped=True,
                     error="blocked by safety policy: pipes a download (curl) into an interpreter (sh)")
    assert make_reply([bad, _ok("set_volume", level=20)]) == \
        "Set the volume to 20. I won't run curl x | sh: it pipes a download (curl) into an interpreter (sh)."


def test_stopped_says_what_was_done_so_far():
    assert make_reply([_ok("open_app", name="Slack")], cancelled=True) == "Okay, stopped. So far I opened Slack."
    assert make_reply([], cancelled=True) == "Okay, stopped."
