"""Browser references: tabs by position ("the first one", "the other tab", "that tab"), Back / Forward / Reload, in the
rules path (agent/browser.py) and as a guard on LLM plans (closing one of several things never quits the app)."""

import pytest

from voxos import cli
from voxos.agent.browser import browser_steps
from voxos.agent.loop import Agent
from voxos.agent.testing import ScriptedPlanner
from voxos.core.context import Context
from voxos.core.types import Action
from voxos.executors.sim import SimBackend
from voxos.executors.tabs import tab_index, tab_position


def _browsing() -> Context:
    ctx = Context()
    ctx.observe(Action("open_url", {"url": "https://github.com"}))
    ctx.observe(Action("open_url", {"url": "https://youtube.com"}))
    return ctx


def _apps() -> Context:
    ctx = Context()
    ctx.observe(Action("open_app", {"name": "Notes"}))
    ctx.observe(Action("open_app", {"name": "Calendar"}))
    return ctx


@pytest.mark.parametrize("said,tool,args", [
    ("close the first one", "close_tab", {"query": "first"}),
    ("close the first tab", "close_tab", {"query": "first"}),
    ("now close the second one.", "close_tab", {"query": "second"}),
    ("close the other tab", "close_tab", {"query": "other"}),
    ("close the last tab in chrome", "close_tab", {"query": "last", "app": "Google Chrome"}),
    ("close that tab", "close_tab", {}),
    ("close this tab", "close_tab", {}),
    ("close tab two", "close_tab", {"query": "tab two"}),
    ("switch to the first tab", "switch_tab", {"query": "first"}),
    ("go to the second tab", "switch_tab", {"query": "second"}),
    ("go back to the other tab", "switch_tab", {"query": "other"}),
    ("switch to the next tab", "switch_tab", {"query": "next"}),
    ("switch to the github tab", "switch_tab", {"query": "github"}),
    ("go back", "browser_nav", {"action": "back"}),
    ("go back a page", "browser_nav", {"action": "back"}),
    ("go to the previous page", "browser_nav", {"action": "back"}),
    ("previous page", "browser_nav", {"action": "back"}),
    ("hit the back button", "browser_nav", {"action": "back"}),
    ("go forward", "browser_nav", {"action": "forward"}),
    ("reload the page", "browser_nav", {"action": "reload"}),
    ("refresh", "browser_nav", {"action": "reload"}),
    ("refresh the page in safari", "browser_nav", {"action": "reload", "app": "Safari"}),
    ("open the wikipedia result", "click_text", {"target": "wikipedia"}),
    ("close the youtube tab", "close_tab", {"query": "youtube"}),
])
def test_browser_clauses(said, tool, args):
    acts = browser_steps(said, _browsing())
    assert acts is not None and [(a.tool, a.args) for a in acts] == [(tool, args)]


@pytest.mark.parametrize("said", [
    "go back",                      # after apps: back to the app, not a page
    "close the other one",          # two apps: an app, not a tab
    "close the first one",
    "refresh",
    "open the wikipedia result",
])
def test_bare_references_need_the_browser_in_use(said):
    assert browser_steps(said, _apps()) is None


@pytest.mark.parametrize("said", [
    "go back to safari", "open youtube.com in a new tab", "close safari", "quit chrome", "open a new tab",
    "go to github.com", "go back to the other one", "close it", "back up my files",
])
def test_not_browser_clauses(said):
    assert browser_steps(said, _browsing()) is None


def test_joined_browser_steps_each_run():
    acts = browser_steps("switch to the second tab and reload it", _browsing())
    assert [(a.tool, a.args) for a in acts] == [("switch_tab", {"query": "second"}), ("browser_nav", {"action": "reload"})]
    assert browser_steps("switch to the second tab and open notes", _browsing()) is None
    assert browser_steps("close the tab", _browsing()) is None       # the current tab: the rules already do it


def test_page_words_are_the_browser_even_without_context():
    assert browser_steps("go to the previous page", Context())[0].args == {"action": "back"}
    assert browser_steps("reload the page", None)[0].args == {"action": "reload"}


@pytest.mark.parametrize("query,want", [
    ("first", "1"), ("the first tab", "1"), ("2nd", "2"), ("tab 3", "3"), ("tab two", "2"), ("last", "-1"),
    ("the last one", "-1"), ("second to last", "-2"), ("the other one", "other"), ("next tab", "next"),
    ("previous", "previous"), ("this tab", "current"), ("youtube", None), ("the github tab", None), ("", None),
    ("first github", None),
])
def test_tab_position(query, want):
    assert tab_position(query) == want


def test_tab_index():
    assert tab_index("1", 3, 2) == 0 and tab_index("-1", 3, 0) == 2 and tab_index("-2", 3, 0) == 1
    assert tab_index("other", 2, 0) == 1 and tab_index("other", 2, 1) == 0
    assert tab_index("next", 3, 2) == 0 and tab_index("previous", 3, 0) == 2 and tab_index("current", 3, 1) == 1
    for pos, n in (("other", 3), ("other", 1), ("4", 3), ("-4", 3), ("1", 0)):
        with pytest.raises(Exception):
            tab_index(pos, n, 0)


def _agent(plans, replans=()):
    b = SimBackend()
    reg = cli.make_registry(b, "normal")
    llm = ScriptedPlanner("ollama", plans=plans, replans=list(replans))
    return Agent(router=None, planners={"ollama": llm}, registry=reg, mode="ollama"), b, llm


def test_llm_quit_for_one_of_several_tabs_is_refused():
    """Live in the hard set: 'close the first one' after two tabs, and the 7B quit Safari."""
    agent, b, llm = _agent([[Action("quit_app", {"name": "Safari"})]],
                           [[Action("close_tab", {"query": "second"}), Action("done", {"summary": "ok"})]])
    b.open_url("https://github.com")
    b.open_url("https://youtube.com")
    agent.handle("close the second one")    # with nothing in the context it reaches the LLM
    assert "Safari" in b.snapshot()["running"]
    assert "close_tab" in llm.replan_calls[0][0].error
    assert [t["url"] for t in b.snapshot()["browser"]["tabs"]] == ["https://github.com"]


@pytest.mark.parametrize("said", ["quit safari and close the first tab", "quit the other one"])
def test_llm_quit_that_was_said_still_runs(said):
    agent, b, _ = _agent([[Action("quit_app", {"name": "Safari"}), Action("done", {"summary": "ok"})]])
    b.open_url("https://github.com")
    agent.handle(said)
    assert "Safari" not in b.snapshot()["running"]


def test_rules_never_quit_for_a_tab_reference():
    from voxos.agent.rules import Escalate, RulePlanner
    from voxos.agent.testing import clause
    with pytest.raises(Escalate):
        RulePlanner(folders=[]).clause_actions(clause("close the fourth one", "quit_app"), _apps())


def test_llm_browser_nav_that_was_not_said_is_sent_back():
    agent, b, llm = _agent([[Action("browser_nav", {"action": "forward"})]],
                           [[Action("switch_tab", {"query": "second"}), Action("done", {"summary": "ok"})]])
    for u in ("https://github.com", "https://youtube.com", "https://docs.python.org"):
        b.open_url(u)
    agent.handle("now I want the second tab")
    assert "switch_tab" in llm.replan_calls[0][0].error
    assert b.snapshot()["browser"]["active"] == 1


def test_llm_closing_a_tab_for_it_after_an_app_is_sent_back():
    """Live in the LLM-only bench: 'open safari' then 'close it', and the 7B closed 'the first tab'."""
    agent, b, llm = _agent([[Action("open_app", {"name": "Safari"}), Action("done", {"summary": "ok"})],
                            [Action("close_tab", {"query": "first"})]],
                           [[Action("quit_app", {"name": "Safari"}), Action("done", {"summary": "ok"})]])
    agent.handle("open safari")
    agent.handle("close it")
    err = llm.replan_calls[-1][0].error
    assert "didn't say a tab" in err and "quit_app" in err and "Safari" in err
    assert "Safari" not in b.snapshot()["running"]


@pytest.mark.parametrize("said", ["close that tab", "close the first one", "close youtube"])
def test_llm_closing_a_tab_that_was_said_runs(said):
    agent, b, _ = _agent([[Action("open_app", {"name": "Safari"}), Action("done", {"summary": "ok"})],
                          [Action("close_tab", {"query": "youtube" if "youtube" in said else "first"}),
                           Action("done", {"summary": "ok"})]])
    agent.handle("open safari")
    b.open_url("https://github.com")
    b.open_url("https://youtube.com")
    agent.handle(said)
    assert len(b.snapshot()["browser"]["tabs"]) == 1
