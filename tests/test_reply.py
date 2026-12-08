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


def test_a_failure_made_good_another_way_is_said_and_planner_hints_are_not():
    fail = StepResult(Action("open_app", {"name": "zoom"}), False, error="no app named 'zoom' is installed")
    assert make_reply([fail, _ok("open_url", url="https://zoom.us")]) == "Couldn't open zoom. Opened zoom.us."
    hint = StepResult(Action("set_field", {"app": "Safari", "path": "0/1", "value": "x"}), False,
                      error="set_field: Safari wasn't read this turn, so path '0/1' is a guess")
    assert make_reply([hint, _ok("read_ui", app="Safari"), _ok("set_field", app="Safari", path="0/2", value="x")]) \
        == "Read Safari and filled that in."
    no = StepResult(Action("click", {"app": "Safari", "path": "0/2/4"}), False, skipped=True,
                    error="user declined: presses button 'Send' (send is hard to undo)")
    assert make_reply([no]) == "Okay, I didn't click Send, since you said no."


def test_the_planners_summary_is_said_only_when_it_answers():
    assert make_reply([_ok("set_toggle", label="Bluetooth", on=True)], done_summary="Turned off Bluetooth.") == \
        "Turned Bluetooth on."
    assert make_reply([_ok("read_ui", app="Safari")], done_summary="It says hello.") == "It says hello."
    assert make_reply([], done_summary="Nothing to do.") == "Nothing to do."


def test_a_declined_plan_says_it_wont():
    no = StepResult(Action("done", {"summary": "declined plan"}), False, skipped=True, error="user declined the plan")
    assert make_reply([no], "Okay, I won't.") == "Okay, I won't do that, since you said no."
    found = _ok("find_files", query=".env")
    assert make_reply([found, no], "Okay, I won't.") == "Looked for .env. I won't do that, since you said no."
