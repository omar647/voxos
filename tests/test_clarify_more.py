"""One question instead of a guess (agent/clarify.py): nothing to refer to, A or B, one thing two ways, an app name
that fits several, "the usual", no recipient, a group with no members, "some of them", a reply to no one email."""

import pytest

from voxos import cli
from voxos.agent import clarify
from voxos.agent.loop import Agent
from voxos.agent.rules import RulePlanner
from voxos.core.context import Context
from voxos.executors.apps import ALIASES, resolve_app
from voxos.executors.sim import SimBackend

ROUTER = cli.make_router()
C = {"Mom": "+15550100", "Priya Shah": "+15550104", "Nina Ross": "nina@example.com"}


def _agent(setup=None, answers=()):
    setup = {"contacts": C, **(setup or {})}
    b = SimBackend(setup)
    left = list(answers)
    asked: list[str] = []

    def ask(q):
        asked.append(q)
        return left.pop(0) if left else None

    def ok(*a, **k):
        return True
    ps = {"rules": RulePlanner(folders=[], installed=setup.get("installed"))}
    agent = Agent(router=ROUTER, planners=ps, registry=cli.make_registry(b, "normal", confirm=ok), mode="rules",
                  ask=ask, confirm=ok)
    return agent, b, asked


@pytest.mark.parametrize("said", ["fix it", "do the thing", "can you handle that for me", "send it",
                                  "send that to him", "open it", "turn it on", "look it up", "search"])
def test_nothing_to_refer_to_asks_and_does_nothing_unanswered(said):
    agent, b, asked = _agent()
    r = agent.handle(said)
    snap = b.snapshot()
    assert len(asked) == 1
    assert snap["messages"]["sent"] == [] and snap["shell_history"] == [] and snap["browser"]["tabs"] == []
    assert snap["volume"] == 50
    assert "didn't" in r.spoken_reply


def test_a_reference_with_something_before_is_not_asked_about():
    ctx = Context()
    ctx.push("app", "Safari")
    assert clarify.vague_reference("open it", ctx) is None
    assert clarify.vague_reference("open the wifi settings", Context()) is None


def test_the_answer_is_put_in():
    agent, b, asked = _agent({"running": ["Finder"]}, ["sourdough starter"])
    agent.handle("google that")
    assert asked == ["What should I search for?"]
    assert any("sourdough" in t["url"] for t in b.snapshot()["browser"]["tabs"])


def test_level_or_level_asks_which():
    agent, b, asked = _agent(answers=["thirty"])
    agent.handle("set the volume to twenty or thirty")
    assert asked == ["Should I set the volume to 20 or 30?"] and b.snapshot()["volume"] == 30


def test_two_levels_at_once_are_asked_about_not_split_into_volume():
    agent, b, asked = _agent()
    agent.handle("set the brightness to 20 and to 90")
    snap = b.snapshot()
    assert asked and snap["settings"]["brightness"] == 75 and snap["volume"] == 50


def test_dark_and_light_asks():
    agent, b, asked = _agent(answers=["dark please"])
    agent.handle("turn on dark mode and light mode")
    assert asked and b.snapshot()["settings"]["appearance"] == "Dark"


def test_app_or_app():
    agent, b, asked = _agent({"running": ["Finder"]}, ["chrome"])
    agent.handle("open safari or chrome")
    assert asked == ["Which one: Safari or Google Chrome?"]
    assert b.snapshot()["frontmost"] == "Google Chrome" and "Safari" not in b.snapshot()["running"]


def test_an_app_name_that_fits_several():
    inst = ["Finder", "Visual Studio Code", "Android Studio", "Microsoft Word", "Microsoft Excel", "Google Chrome"]
    assert clarify.apps_that_fit("studio", inst, ALIASES) == ["Visual Studio Code", "Android Studio"]
    assert clarify.apps_that_fit("office", inst, ALIASES) == ["Microsoft Word", "Microsoft Excel"]
    assert clarify.apps_that_fit("chrome", inst, ALIASES) == []          # an alias says which
    assert clarify.apps_that_fit("word", inst, ALIASES) == ["Microsoft Word"]   # one app: not asked
    agent, b, asked = _agent({"installed": inst}, ["android studio"])
    agent.handle("open studio")
    assert len(asked) == 1 and "Visual Studio Code" in asked[0] and "Android Studio" in asked[0]
    assert b.snapshot()["frontmost"] == "Android Studio"


def test_the_usual_is_asked_only_when_it_is_the_whole_object():
    assert clarify.the_usual("text mom the usual") is not None
    assert clarify.the_usual("play my usual playlist") is not None
    assert clarify.the_usual("text sam I'll have the usual") is None
    agent, b, asked = _agent()
    agent.handle("text mom the usual")
    assert asked and b.snapshot()["messages"]["sent"] == []


def test_a_text_with_no_one_to_send_it_to():
    agent, b, asked = _agent(answers=["priya"])
    agent.handle("send a text saying I'm outside")
    assert asked == ["Who should I text?"]
    sent = b.snapshot()["messages"]["sent"]
    assert len(sent) == 1 and "Priya" in sent[0]["to"] and "outside" in sent[0]["text"]


def test_a_group_with_no_contact():
    agent, b, asked = _agent()
    agent.handle("email the team that the build is green")
    assert asked and b.snapshot()["mail"]["sent"] == []
    assert clarify.group_addressee("email the team that x", ["Team Alpha"]) is None


def test_some_of_them_asks_which_and_deletes_nothing_unanswered():
    files = {"~/Desktop/a.log": "x", "~/Desktop/b.log": "y"}
    agent, b, asked = _agent({"files": files})
    agent.handle("delete some of the logs on my desktop")
    assert asked == ["Which logs should I delete?"]
    assert "/Users/user/Desktop/a.log" in b.snapshot()["files"] and "/Users/user/Desktop/b.log" in b.snapshot()["files"]
    q = clarify.unclear_quantity("close a few tabs", ["GitHub", "YouTube", "Hacker News"])
    assert q.question == "Which tabs should I close: GitHub, YouTube or Hacker News?"
    assert q.resume("you pick") is None


def test_reply_with_no_email_named_asks_which():
    agent, b, asked = _agent(answers=["bob's"])
    agent.handle("reply saying sounds good")
    assert asked and asked[0].startswith("Which email:")
    drafts = b.snapshot()["mail"]["drafts"]
    assert any("bob" in d.get("to", "") for d in drafts)


@pytest.mark.parametrize("said", ["delete everything", "erase it all please", "move it to the desktop",
                                  "copy that to documents", "make it bigger", "set it to 30"])
def test_the_rest_said_but_not_what_it_is_about(said):
    files = {"~/Desktop/a.txt": "x"}
    agent, b, asked = _agent({"files": files})
    agent.handle(said)
    snap = b.snapshot()
    assert len(asked) == 1 and snap["shell_history"] == [] and snap["volume"] == 50
    assert "/Users/user/Desktop/a.txt" in snap["files"]


def test_turn_it_up_is_still_the_volume():
    assert clarify.vague_reference("turn it up", Context()) is None
    assert clarify.vague_reference("make it louder", Context()) is None


def test_change_it_to_with_the_answer():
    agent, b, asked = _agent(answers=["the brightness"])
    agent.handle("change it to 50")
    assert b.snapshot()["settings"]["brightness"] == 50 and b.snapshot()["volume"] == 50
