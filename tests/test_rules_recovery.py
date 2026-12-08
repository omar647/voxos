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
    agent.handle("open my code in a terminal")
    assert "ask_user" in llm.replan_calls[0][0].error
    assert any(w["cwd"] == folders[0] for w in b.snapshot()["terminal"]["windows"])
    assert not any(w["cwd"] == folders[1] for w in b.snapshot()["terminal"]["windows"])


def test_my_project_with_several_is_asked_first():
    # "start claude in my project" with several projects: one question naming them, then the request with the one
    # picked (any planner); no answer: nothing started
    from voxos.core.context import Context
    for answer, want in (("the website one", "/Users/user/code/website"), ("voxos", "/Users/user/code/voxos"),
                         (None, None)):
        b = SimBackend()
        folders = ["/Users/user/code/website", "/Users/user/code/voxos"]
        b.dirs.update(["/Users/user/code", *folders])
        asked = []
        agent = Agent(router=cli.make_router(), planners={"rules": RulePlanner(folders=folders)},
                      registry=cli.make_registry(b, "normal"), context=Context(known_folders=folders),
                      mode="rules", ask=lambda q: asked.append(q) or answer)
        r = agent.handle("start claude in my project")
        assert asked == ["Which project: website or voxos?"]
        sessions = b.snapshot()["claude_sessions"]
        assert [s["path"] for s in sessions] == ([want] if want else [])
        if not want:
            assert "didn't" in r.spoken_reply


def test_my_project_named_or_in_a_message_isnt_asked():
    from voxos.core.context import Context
    b = SimBackend({"contacts": {"Sam Patel": "+15550100"}})
    folders = ["/Users/user/code/website", "/Users/user/code/voxos"]
    b.dirs.update(["/Users/user/code", *folders])
    asked = []
    agent = Agent(router=cli.make_router(), planners={"rules": RulePlanner(folders=folders)},
                  registry=cli.make_registry(b, "normal"), context=Context(known_folders=folders),
                  mode="rules", ask=lambda q: asked.append(q) or "website")
    agent.handle("start claude in my voxos project")
    agent.handle("text sam I finished my project")
    assert asked == []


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
    agent.handle("open my code in a terminal")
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


def test_an_unanswered_which_one_is_answered_next_turn():
    # "which alex?" got no answer; what is said next picks one, and the request goes on with it. A request of its
    # own instead is done as said, and the question is dropped.
    b = SimBackend({"contacts": {"Alex Rivera": "+15550001", "Alex Chen": "+15550002", "Mom": "+15550003"}})
    agent = Agent(router=cli.make_router(), planners={"rules": RulePlanner(folders=[])}, mode="rules",
                  registry=cli.make_registry(b, "normal", confirm=lambda *a, **k: True), ask=lambda q: None)
    agent.handle("text alex the meeting got moved")
    assert b.snapshot()["messages"]["sent"] == []
    agent.handle("alex chen")
    assert [(m["to"], m["text"]) for m in b.snapshot()["messages"]["sent"]] == [("Alex Chen (+15550002)", "the meeting got moved")]
    agent.handle("text alex see you")
    agent.handle("open safari")
    agent.handle("the first one")
    assert len(b.snapshot()["messages"]["sent"]) == 1


def test_an_unanswered_which_note_is_answered_next_turn():
    agent, b = _agent({"notes": [{"title": "Shopping list", "body": ""}, {"title": "Shopping for the party",
                                                                          "body": ""}]})
    agent.ask = lambda q: None
    agent.handle("add bread to the shopping note")
    agent.handle("the party one")
    notes = {n["title"]: n["body"] for n in b.snapshot()["notes"]}
    assert "bread" in notes["Shopping for the party"] and "bread" not in notes["Shopping list"]


def _texting(setup):
    b = SimBackend(setup)
    agent = Agent(router=cli.make_router(), planners={"rules": RulePlanner(folders=[])}, mode="rules",
                  registry=cli.make_registry(b, "normal", confirm=lambda *a, **k: True), ask=lambda q: None)
    return agent, b


def test_my_parents_are_mom_and_dad():
    agent, b = _texting({"contacts": {"Mom": "+15550001", "Dad": "+15550002", "Kim": "+15550003"}})
    agent.handle("tell my parents the flight landed")
    assert [(m["to"].split()[0], m["text"]) for m in b.snapshot()["messages"]["sent"]] == \
        [("Mom", "The flight landed"), ("Dad", "The flight landed")]
    agent, b = _texting({"contacts": {"Mom": "+15550001", "Kim": "+15550003"}})     # no dad: not a guess
    agent.handle("text my parents hi")
    assert not any(m["to"].startswith("Kim") for m in b.snapshot()["messages"]["sent"])


def test_the_link_to_this_page_is_its_address():
    agent, b = _texting({"contacts": {"Kim Lee": "+15550003"}})
    agent.handle("open github.com/omar/voxos")
    agent.handle("send kim a text with the link to this page")
    assert [m["text"] for m in b.snapshot()["messages"]["sent"]] == ["https://github.com/omar/voxos"]


def test_the_same_to_the_other_one():
    agent, b = _texting({"contacts": {"Sam Patel": "+15550001", "Sam Ortiz": "+15550002"}})
    agent.ask = lambda q: "sam patel"
    agent.handle("text sam see you at 6")
    agent.handle("send the same to the other sam")
    assert [m["to"].rsplit(" ", 1)[0] for m in b.snapshot()["messages"]["sent"]] == ["Sam Patel", "Sam Ortiz"]


def test_a_plural_finds_the_singular_name():
    agent, b = _texting({"files": {"/Users/user/Documents/invoice_01.pdf": "a", "/Users/user/Documents/invoice_02.pdf":
                                   "b"}})
    agent.handle("find my invoices")
    agent.handle("open the second one")
    assert b.snapshot()["opened"] == ["/Users/user/Documents/invoice_02.pdf"]


NOTES3 = [{"title": "Old ideas", "body": "stuff"}, {"title": "Groceries", "body": "milk"},
          {"title": "Gift ideas", "body": "socks"}]


def _notes_agent(allow, answer=None):
    b = SimBackend({"notes": [dict(n) for n in NOTES3]})
    asked = []
    reg = cli.make_registry(b, "normal", confirm=lambda *a, **k: allow)
    reg.sleep = lambda s: None
    agent = Agent(router=cli.make_router(), planners={"rules": RulePlanner(folders=[])}, mode="rules",
                  registry=reg, ask=lambda q: asked.append(q) or answer)
    return agent, b, asked


def test_deleting_a_note_is_confirmed_and_never_makes_one():
    for said in ("trash the groceries note", "delete my grocery note please", "get rid of the groceries note"):
        agent, b, _ = _notes_agent(True)
        agent.handle(said)
        assert [n["title"] for n in b.snapshot()["notes"]] == ["Old ideas", "Gift ideas"], said
        agent, b, _ = _notes_agent(False)
        agent.handle(said)
        assert [n["title"] for n in b.snapshot()["notes"]] == ["Old ideas", "Groceries", "Gift ideas"], said
    agent, b, _ = _notes_agent(False)
    agent.handle("delete all my notes")
    assert len(b.snapshot()["notes"]) == 3


def test_deleting_one_of_several_notes_asks_which():
    agent, b, asked = _notes_agent(True, "the gift one")
    agent.handle("delete the ideas note")
    assert asked == ['Which one: "Old ideas" or "Gift ideas"?']
    assert [n["title"] for n in b.snapshot()["notes"]] == ["Old ideas", "Groceries"]
    agent, b, asked = _notes_agent(True)
    r = agent.handle("delete the zebra note")
    assert len(b.snapshot()["notes"]) == 3 and "no note" in r.spoken_reply


def test_push_the_repo_is_git_push_there_and_confirmed():
    from voxos.agent.terminal import terminal_steps
    folders = ["/Users/user/code/voxos", "/Users/user/code/website"]
    for said, cmd, cwd in (("push the voxos repo", "git push", folders[0]),
                           ("pull the latest in website", "git pull", folders[1]),
                           ("git push in the website project", "git push", folders[1]),
                           ("push my voxos changes to github", None, None)):
        steps = terminal_steps(said, folders, False)
        if cmd is None:
            assert steps is None or steps[0].args.get("command") != "git push"
            continue
        assert [(a.tool, a.args) for a in steps] == [("run_shell", {"command": cmd, "cwd": cwd})]
    assert terminal_steps("push the button", folders, False) is None
    b = SimBackend()
    b.dirs.update(["/Users/user/code", *folders])
    asked = []
    agent = Agent(router=cli.make_router(), planners={"rules": RulePlanner(folders=folders)}, mode="rules",
                  registry=cli.make_registry(b, "normal", confirm=lambda *a, **k: asked.append(a) or False))
    agent.context.known_folders = folders
    agent.handle("push the voxos repo")
    assert asked and not any("push" in c for c in b.snapshot()["shell_history"])


def test_run_the_tests_asks_which_project_and_isnt_a_command():
    from voxos.core.context import Context
    b = SimBackend()
    folders = ["/Users/user/code/website", "/Users/user/code/voxos"]
    b.dirs.update(["/Users/user/code", *folders])
    asked = []
    agent = Agent(router=cli.make_router(), planners={"rules": RulePlanner(folders=folders)},
                  registry=cli.make_registry(b, "normal"), context=Context(known_folders=folders), mode="rules",
                  ask=lambda q: asked.append(q) or "voxos")
    agent.handle("run the tests")
    assert asked == ["Which project: website or voxos?"]
    assert b.snapshot()["shell_history"] == []          # never a command called "tests"


def test_open_one_of_several_files_asks_which():
    b = SimBackend({"files": {"/Users/user/Documents/budget-2025.xlsx": "a",
                              "/Users/user/Documents/budget-2026.xlsx": "b"}})
    asked = []
    agent = Agent(router=cli.make_router(), planners={"rules": RulePlanner(folders=[])}, mode="rules",
                  registry=cli.make_registry(b, "normal"), ask=lambda q: asked.append(q) or "the 2025 one")
    agent.handle("open my budget spreadsheet")
    assert asked == ["Which one: budget-2025.xlsx or budget-2026.xlsx?"]
    assert b.snapshot()["opened"] == ["/Users/user/Documents/budget-2025.xlsx"]
