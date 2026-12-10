"""Literal steps: what was said, in order, where it was said ("open youtube and search for X" searches YouTube)."""

import pytest

from voxos import cli
from voxos.agent.loop import Agent
from voxos.agent.rules import RulePlanner
from voxos.eval.benchmark import BENCH_FOLDERS, sim_setup

ROUTER = cli.make_router()


def plan(said):
    b = cli.make_backend("sim", sim_setup({}))
    reg = cli.make_registry(b, "normal", confirm=lambda *a, **k: True)
    r = Agent(router=ROUTER, planners={"rules": RulePlanner(folders=BENCH_FOLDERS)}, registry=reg,
              mode="rules").handle(said)
    return [(s.action.tool, s.action.args) for s in r.steps if s.action.tool != "wait"]


@pytest.mark.parametrize("said,want", [
    ("open youtube and search for lofi beats",
     [("open_url", {"url": "https://www.youtube.com/results?search_query=lofi+beats"})]),
    ("search youtube for lofi beats", [("open_url", {"url": "https://www.youtube.com/results?search_query=lofi+beats"})]),
    ("look up usb c cables on amazon", [("open_url", {"url": "https://www.amazon.com/s?k=usb+c+cables"})]),
    ("go to reddit and search for mechanical keyboards",
     [("open_url", {"url": "https://www.reddit.com/search/?q=mechanical+keyboards"})]),
    ("search for things to do in paris", [("web_search", {"query": "things to do in paris"})]),
    ("open chrome and search for rust docs", [("open_app", {"name": "Google Chrome"}),
                                              ("web_search", {"query": "rust docs"})]),
    ("open safari, go to github and click sign in", [("open_app", {"name": "Safari"}),
                                                     ("open_url", {"url": "https://github.com", "tab": "current"}),
                                                     ("click_text", {"target": "sign in"})]),
    ("in notes type buy milk", [("open_app", {"name": "Notes"}), ("type_text", {"text": "buy milk"})]),
    ("in notes, press cmd n", [("open_app", {"name": "Notes"}), ("press_keys", {"keys": "cmd+n"})]),
    ("in safari open github.com", [("open_url", {"url": "https://github.com", "browser": "Safari"})]),
    ("open notes then safari then mail", [("open_app", {"name": "Notes"}), ("open_app", {"name": "Safari"}),
                                          ("open_app", {"name": "Mail"})]),
    ("open notes and type hello world", [("open_app", {"name": "Notes"}), ("type_text", {"text": "hello world"})]),
])
def test_literal(said, want):
    assert plan(said) == want


def test_a_literal_step_that_fails_goes_to_the_llm_to_recover():
    """'open notes and type buy milk' with a dialog up: the literal steps fail at the typing, and the LLM planner
    gets the failure to recover from (it answers the dialog and finishes)."""
    from voxos.agent.loop import Agent
    from voxos.agent.testing import ScriptedPlanner
    from voxos.core.types import Action
    from voxos.executors.registry import ToolRegistry
    from voxos.executors.safety import SafetyPolicy
    from voxos.executors.sim import SimBackend
    b = SimBackend({"notes": ["todo"], "dialogs": [{"app": "Notes", "title": "What's New", "buttons": ["Continue"]}]})
    reg = ToolRegistry(b, SafetyPolicy("normal"), confirm=lambda *a: True, sleep=lambda s: None)
    llm = ScriptedPlanner("ollama", replans=[[Action("click", {"app": "Notes", "path": "Continue"}),
                                              Action("type_text", {"text": "buy milk"}),
                                              Action("done", {"summary": "ok"})]])
    r = Agent(router=None, planners={"ollama": llm}, registry=reg, mode="ollama").handle(
        "open notes and type buy milk")
    assert llm.replan_calls and any(not s.ok for s in llm.replan_calls[0])
    assert r.plans[0].notes == "literal" and r.success
    assert any("buy milk" in n["body"] for n in b.snapshot()["notes"])


@pytest.mark.parametrize("said", ["go to example.com and tell me what it says", "open my project in a terminal",
                                  "open my resume in preview"])
def test_not_literal_steps(said):
    from voxos.agent.literal import click_steps, literal_steps
    from voxos.agent.rules import SITES
    from voxos.executors.sim import DEFAULT_INSTALLED
    assert literal_steps(said, DEFAULT_INSTALLED, SITES) is None and click_steps(said, DEFAULT_INSTALLED, SITES) is None


def test_in_an_app_that_isnt_running_opens_it():
    from voxos.agent.literal import click_steps
    from voxos.agent.rules import SITES
    from voxos.executors.sim import DEFAULT_INSTALLED
    steps = click_steps("open the lunch email in mail", DEFAULT_INSTALLED, SITES)
    assert [(a.tool, a.args) for a in steps][0] == ("open_app", {"name": "Mail"})
