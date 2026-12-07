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
    assert make_reply(steps) == "Filled in To. I didn't do the step you declined."
