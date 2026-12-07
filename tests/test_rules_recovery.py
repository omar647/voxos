"""Rules plans carry on past a dialog by answering it cautiously; 'add X to that note'; 'the lunch email'."""

from voxos import cli
from voxos.agent.loop import Agent
from voxos.agent.rules import RulePlanner
from voxos.executors.sim import SimBackend


def _agent(setup=None):
    b = SimBackend(setup)
    agent = Agent(router=cli.make_router(), planners={"rules": RulePlanner(folders=[])},
                  registry=cli.make_registry(b, "normal"), mode="rules")
    return agent, b


def test_a_dialog_is_answered_cautiously_and_the_step_retried():
    agent, b = _agent({"dialogs": [{"app": "Mail", "title": "Welcome to Mail", "text": "", "buttons": ["Not Now",
                                                                                                       "Continue"]}]})
    agent.handle("open mail and start a new message to alice@example.com with the subject q3 and the body hi")
    snap = b.snapshot()
    assert snap["mail"]["drafts"][-1]["to"] == "alice@example.com" and snap["mail"]["drafts"][-1]["body"] == "hi"
    assert b.dialogs_answered == [{"app": "Mail", "title": "Welcome to Mail", "button": "Not Now"}]


def test_permission_dialog_is_declined_not_allowed():
    agent, b = _agent({"dialogs": [{"app": "Safari", "title": "Notifications", "buttons": ["Don't Allow", "Allow"]}]})
    agent.handle("open safari, click the address bar, type github.com and press return")
    assert b.dialogs_answered[0]["button"] == "Don't Allow"
    assert any("github" in t["url"] for t in b.snapshot()["browser"]["tabs"])


def test_a_dialog_with_only_risky_buttons_is_left_alone():
    agent, b = _agent({"dialogs": [{"app": "Mail", "title": "Erase", "buttons": ["Delete", "Erase All"]}]})
    agent.handle("open mail and start a new message to alice@example.com saying hi")
    assert b.dialogs_answered == [] and b.snapshot()["mail"]["drafts"] == []


def test_add_to_that_note():
    agent, b = _agent()
    agent.handle("make a note called groceries with milk and eggs")
    agent.handle("add bread to that note")
    notes = [n for n in b.snapshot()["notes"] if n["title"] == "groceries"]
    assert len(notes) == 1 and "bread" in notes[0]["body"] and "milk" in notes[0]["body"]


def test_the_lunch_email_is_the_message_about_lunch():
    agent, b = _agent()
    agent.handle("open the lunch email in mail")
    agent.handle("reply saying sounds good and send it")       # no confirm callback: Send is refused
    assert b.snapshot()["mail"]["sent"] == []
    assert any("sounds good" in d["body"] and "bob@example.com" in d["to"] for d in b.snapshot()["mail"]["drafts"])
