"""An email field by field (agent/compose.py), and the guard against typing several labelled values into one place."""

import pytest

from voxos import cli
from voxos.agent.compose import compose_steps, split_compose
from voxos.agent.loop import Agent
from voxos.agent.testing import ScriptedPlanner
from voxos.core.types import Action
from voxos.executors.sim import SimBackend


def fields(steps):
    return {a.args["path"]: a.args["value"] for a in steps if a.tool == "set_field"}


@pytest.mark.parametrize("said,want", [
    ("open mail and start a new message to alice@example.com with the subject q3 and the body thursday works",
     {"To": "alice@example.com", "Subject": "q3", "Message Body": "thursday works"}),
    ("write an email to bob@example.com saying see you at noon", {"To": "bob@example.com",
                                                                  "Message Body": "see you at noon"}),
    ("compose an email to bob@example.com, subject: tacos, body: see you at noon",
     {"To": "bob@example.com", "Subject": "tacos", "Message Body": "see you at noon"}),
    ("write an email to Sara Kim with the subject lunch", {"To": "Sara Kim", "Subject": "lunch"}),
    ("in mail, draft a message to bob@example.com titled tacos", {"To": "bob@example.com", "Subject": "tacos"}),
    ("open mail and write to bob@example.com with the subject tacos and the body see you",
     {"To": "bob@example.com", "Subject": "tacos", "Message Body": "see you"}),
])
def test_compose_fields(said, want):
    steps = compose_steps(said)
    assert steps is not None and fields(steps) == want
    assert [a.tool for a in steps[:4]] == ["open_app", "wait", "click", "wait"]
    assert steps[2].args == {"app": "Mail", "path": "New Message"}
    assert all(a.args.get("path") != "Send" for a in steps)          # written, not sent


def test_send_ends_on_send():
    steps = compose_steps("send an email to bob@example.com saying hi there")
    assert steps[-1].tool == "click" and steps[-1].args["path"] == "Send"


@pytest.mark.parametrize("said", [
    "write a message to bob saying hi",                  # a text message: messaging handles it
    "email bob about lunch",
    "make a note called q3",
    "open notes and write to do: milk",
    "write an email to bob@example.com saying hi, then mute",   # more after it: split first
])
def test_not_a_whole_compose(said):
    assert compose_steps(said) is None


def test_split_compose():
    assert split_compose("open mail, write a new message to bob@example.com with the subject tacos and the body see "
                         "you at noon, then go to maps.google.com and set the volume to 15") == (
        "", "open mail, write a new message to bob@example.com with the subject tacos and the body see you at noon",
        "go to maps.google.com and set the volume to 15")
    assert split_compose("make a note called q3 and then write an email to alice@example.com saying it's ready") == (
        "make a note called q3", "write an email to alice@example.com saying it's ready", "")
    assert split_compose("in mail, write an email to bob@example.com saying hi. then mute")[1:] == (
        "in mail, write an email to bob@example.com saying hi", "mute")
    assert split_compose("open mail and write an email to bob@example.com saying hi") is None   # whole: no split


def test_compose_in_a_chain_end_to_end():
    from voxos.agent.rules import RulePlanner
    b = SimBackend()
    reg = cli.make_registry(b, "normal")
    agent = Agent(router=cli.make_router(), planners={"rules": RulePlanner(folders=[])}, registry=reg, mode="rules")
    agent.handle("open mail, write a new message to bob@example.com with the subject tacos and the body see you at "
                 "noon, then set the volume to 15")
    snap = b.snapshot()
    assert snap["mail"]["drafts"] and snap["mail"]["drafts"][-1]["to"] == "bob@example.com"
    assert snap["mail"]["drafts"][-1]["subject"] == "tacos" and "noon" in snap["mail"]["drafts"][-1]["body"]
    assert snap["volume"] == 15 and snap["mail"]["sent"] == []


@pytest.mark.parametrize("tool,args", [
    ("type_text", {"text": "To: bob@example.com\nSubject: tacos\n\nsee you at noon"}),
    ("set_field", {"app": "Mail", "path": "To", "value": "bob@example.com Subject: tacos Body: noon"}),
    ("type_text", {"text": "Name: Jane Doe, Email: jane@example.com"}),
])
def test_packed_fields_are_sent_back(tool, args):
    b = SimBackend()
    reg = cli.make_registry(b, "normal")
    llm = ScriptedPlanner("ollama", plans=[[Action("open_app", {"name": "Mail"}), Action(tool, args)]],
                          replans=[None])
    agent = Agent(router=None, planners={"ollama": llm}, registry=reg, mode="ollama")
    agent.handle("help me get that lunch email out to bob")
    err = next(s.error for s in llm.replan_calls[0] if s.action.tool == tool)
    assert "several fields" in err and "set_field" in err
    assert b.snapshot()["mail"]["drafts"] == []


def test_one_field_with_a_colon_is_fine():
    assert Agent._packed_fields(Action("type_text", {"text": "Note: buy milk"})) is None
    assert Agent._packed_fields(Action("set_field", {"app": "Mail", "path": "Subject", "value": "Re: lunch"})) is None


@pytest.mark.parametrize("said,body,send", [
    ("reply saying sounds good and send it", "sounds good", True),
    ("reply to it with see you then", "see you then", False),
    ("reply to bob saying thursday works", "thursday works", False),
])
def test_reply_steps(said, body, send):
    from voxos.agent.compose import reply_steps
    steps = reply_steps(said, mail_in_use=True)
    assert steps[1].args == {"app": "Mail", "path": "Reply"}
    assert fields(steps) == {"Message Body": body}
    assert (steps[-1].args.get("path") == "Send") is send
    assert reply_steps(said, mail_in_use=False) is None       # Mail isn't what's in use: not this


def test_reply_end_to_end_sends_only_once_confirmed():
    from voxos.agent.rules import RulePlanner
    for answer, sent in ((True, 1), (False, 0)):
        b = SimBackend()
        reg = cli.make_registry(b, "normal", confirm=lambda *a, **k: answer)
        agent = Agent(router=cli.make_router(), planners={"rules": RulePlanner(folders=[])}, registry=reg,
                      mode="rules")
        agent.handle("open mail")
        agent.handle("reply saying sounds good and send it")
        assert len(b.snapshot()["mail"]["sent"]) == sent
        if sent:
            assert "sounds good" in b.snapshot()["mail"]["sent"][0]["body"]
