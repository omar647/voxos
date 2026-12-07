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


def test_an_unnamed_project_is_asked_for():
    from voxos.agent.testing import ScriptedPlanner
    from voxos.core.context import Context
    from voxos.core.types import Action
    b = SimBackend()
    folders = ["/Users/user/code/website", "/Users/user/code/voxos"]
    b.dirs.update(["/Users/user/code", *folders])
    llm = ScriptedPlanner("ollama", plans=[[Action("new_terminal", {"cwd": folders[1]})]],
                          replans=[[Action("ask_user", {"question": "Which project?"})],
                                   [Action("new_terminal", {"cwd": folders[0]}), Action("done", {"summary": "ok"})]])
    agent = Agent(router=None, planners={"ollama": llm}, registry=cli.make_registry(b, "normal"),
                  context=Context(known_folders=folders), mode="ollama", ask=lambda q: "the website one")
    agent.handle("open my project in a terminal")
    assert "ask_user" in llm.replan_calls[0][0].error
    assert any(w["cwd"] == folders[0] for w in b.snapshot()["terminal"]["windows"])
    assert not any(w["cwd"] == folders[1] for w in b.snapshot()["terminal"]["windows"])


def test_open_the_second_one_after_a_find():
    agent, b = _agent({"files": {"~/Documents/thesis/chapter1.md": "1", "~/Documents/thesis/chapter2.md": "2"}})
    agent.context.observe(Action := __import__("voxos.core.types", fromlist=["Action"]).Action(
        "find_files", {"query": "thesis chapters"}), True,
        ["/Users/user/Documents/thesis/chapter1.md", "/Users/user/Documents/thesis/chapter2.md"])
    agent.handle("open the second one")
    assert b.snapshot()["opened"] == ["/Users/user/Documents/thesis/chapter2.md"]


def test_a_plan_that_asks_first_is_not_read_back():
    from voxos.agent.testing import ScriptedPlanner
    from voxos.core.types import Action
    b = SimBackend({"contacts": {"Sara Kim": "+15550001", "John Smith": "+15550002"}})
    llm = ScriptedPlanner("ollama", plans=[[Action("ask_user", {"question": "Who?"}),
                                            Action("send_message", {"to": "Sara", "text": "running late"}),
                                            Action("click", {"app": "Messages", "path": "Send"})]], replans=[None])
    asked = []
    agent = Agent(router=None, planners={"ollama": llm}, registry=cli.make_registry(b, "normal"), mode="ollama",
                  ask=lambda q: asked.append(q) or "Sara")
    agent.handle("let whoever is free know I'm running late")     # reaches the LLM ('text him' is asked earlier)
    assert asked == ["Who?"]


def test_a_folder_isnt_named_by_a_word_said_for_something_else():
    """Live in the hard set: 'open my project in a terminal' opened opengrid-terminal ('terminal' was said)."""
    from voxos.agent.testing import ScriptedPlanner
    from voxos.core.context import Context
    from voxos.core.types import Action
    b = SimBackend()
    folders = ["/Users/user/code/website", "/Users/user/Desktop/opengrid-main/opengrid-terminal"]
    b.dirs.update(["/Users/user/code", "/Users/user/Desktop/opengrid-main", *folders])
    llm = ScriptedPlanner("ollama", plans=[[Action("new_terminal", {"cwd": folders[1]})]], replans=[None])
    agent = Agent(router=None, planners={"ollama": llm}, registry=cli.make_registry(b, "normal"),
                  context=Context(known_folders=folders), mode="ollama", ask=lambda q: None)
    agent.handle("open my project in a terminal")
    assert "ask_user" in llm.replan_calls[0][0].error
    # named by its own word, it opens
    llm2 = ScriptedPlanner("ollama", plans=[[Action("new_terminal", {"cwd": folders[1]}), Action("done", {})]])
    agent2 = Agent(router=None, planners={"ollama": llm2}, registry=cli.make_registry(b, "normal"),
                   context=Context(known_folders=folders), mode="ollama")
    agent2.handle("open my opengrid project in a terminal")
    assert any(w["cwd"] == folders[1] for w in b.snapshot()["terminal"]["windows"])


def test_find_by_words_keeps_short_words_with_digits():
    b = SimBackend({"files": {"~/Documents/report-q3.pdf": "3", "~/Documents/report-q4.pdf": "4"}})
    reg = cli.make_registry(b, "normal")
    from voxos.core.types import Action
    step = reg.execute(Action("find_files", {"query": "q4 report"}))
    assert step.ok and step.output == ["/Users/user/Documents/report-q4.pdf"]


def test_a_known_folder_with_a_made_up_parent_is_the_known_one():
    """Live in the hard set: the answer 'the website one' -> new_terminal in /Users/user/Desktop/opengrid-main/website
    (no such folder); the known folder named website is /Users/user/code/website."""
    from voxos.agent.testing import ScriptedPlanner
    from voxos.core.context import Context
    from voxos.core.types import Action
    b = SimBackend()
    folders = ["/Users/user/code/website", "/Users/user/Desktop/opengrid-main"]
    b.dirs.update(["/Users/user/code", "/Users/user/Desktop", *folders])
    llm = ScriptedPlanner("ollama", plans=[[Action("new_terminal", {"cwd": "/Users/user/Desktop/opengrid-main/website"}),
                                            Action("done", {})]])
    agent = Agent(router=None, planners={"ollama": llm}, registry=cli.make_registry(b, "normal"),
                  context=Context(known_folders=folders), mode="ollama")
    agent.handle("open the website project in a terminal")
    assert [w["cwd"] for w in b.snapshot()["terminal"]["windows"]] == ["/Users/user/code/website"]
