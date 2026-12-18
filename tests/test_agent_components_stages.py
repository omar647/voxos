"""The agent's parts as components: the clause splitter on a stub (no Agent), the two stages a turn starts with
(Agent._rewrite_said, Agent._shortcut) called on their own, and how loop.Agent is put together."""
import ast
import inspect

import pytest

import voxos.agent.loop as loop
from voxos.agent.loop import Agent, CancelToken
from voxos.agent.rules import RulePlanner
from voxos.agent.testing import FakeBackend, FakeRegistry, FakeRouter, clause, rr
from voxos.agent.turn.clauses import ClauseSplitMixin
from voxos.core.context import Context
from voxos.core.types import Clause, Span, Transcript

FOLDERS = ["/Users/me/code/voxos"]


class Splitter(ClauseSplitMixin):
    """Just what the clause splitter reads from the agent: the router and the installed apps."""

    def __init__(self, router):
        self.router = router

    def _installed(self):
        return ["Safari", "Spotify", "Notes"]


# -- clauses ----------------------------------------------------------------------------------------------------------
def test_words_after_an_app_that_are_a_request_of_their_own():
    r = FakeRouter().add("play music and turn it up", clause("play music", "media_play"),
                         clause("turn it up", "volume_up"))
    said = "open spotify play music and turn it up"
    out = Splitter(r)._split_run_on(rr(said, Clause(said, "open_app", 0.95, (Span("app", "spotify", 5, 12),))))
    assert [(c.text, c.intent) for c in out.clauses] == [("open spotify", "open_app"), ("play music", "media_play"),
                                                         ("turn it up", "volume_up")]


def test_nothing_to_split():
    assert Splitter(FakeRouter())._split_run_on(None) is None
    one = rr("open safari", clause("open safari", "open_app", 0.95, app="safari"))
    assert Splitter(FakeRouter())._split_run_on(one) is one


def test_a_note_ends_where_a_request_after_a_comma_starts():
    r = FakeRouter().add("email it to alice@example.com", clause("email it to alice@example.com", "send_email"))
    c = Clause("make a note called q3 with the body revenue up, email it to alice@example.com", "create_note", 0.95,
               (Span("title", "q3", 20, 22),))
    out = Splitter(r)._note_run_on(c)
    assert [(x.text, x.intent) for x in out] == [("make a note called q3 with the body revenue up", "create_note"),
                                                 ("email it to alice@example.com", "send_email")]
    assert Splitter(FakeRouter())._note_run_on(Clause("make a note saying hi", "create_note", 0.95, ())) is None


def test_a_part_with_no_verb_takes_the_verb_before_it():
    r = FakeRouter().add("go to the github homepage", clause("go to the github homepage", "open_url", url="github.com"))
    parts = [clause("go to wikipedia", "open_url", url="wikipedia.org"), clause("then the github homepage", "complex", 0.5)]
    out, changed = Splitter(r)._verb_said_once(parts)
    assert changed and [(c.text, c.intent) for c in out] == [("go to wikipedia", "open_url"),
                                                             ("go to the github homepage", "open_url")]


# -- the stages of a turn -------------------------------------------------------------------------------------------
@pytest.fixture
def agent():
    return Agent(router=FakeRouter(), planners={"rules": RulePlanner(folders=FOLDERS)},
                 registry=FakeRegistry(FakeBackend()), context=Context(known_folders=FOLDERS))


def timings():
    return {"router_ms": 0.0, "plan_ms": 0.0, "exec_ms": 0.0}


@pytest.mark.parametrize("said,meant", [
    ("open safari er chrome", "open chrome"),
    ("set the um the volume to uh sixty", "set the volume to sixty"),
    ("close safari close slack", "close safari, and close slack"),
    ("open slack but first mute", "mute, then open slack"),
    ("brightness to thirty, no, seventy", "brightness to seventy"),
])
def test_rewrite_said(agent, said, meant):
    assert agent._rewrite_said(Transcript(said), said, 0.0, CancelToken(), timings()) == (meant, None)


def test_rewrite_said_can_end_the_turn(agent):
    said = "don't delete the groceries note"
    text, result = agent._rewrite_said(Transcript(said), said, 0.0, CancelToken(), timings())
    assert result is not None and result.spoken_reply == "Okay, I won't delete the groceries note." and not result.steps


def test_shortcut_passes_a_plain_request_on(agent):
    assert agent._shortcut(Transcript("open safari"), "open safari", 0.0, CancelToken(), timings()) == \
        ("open safari", None, None)


def test_shortcut_literal_steps_and_a_turn_ended(agent):
    said = "what's 15 percent of 80"
    text, literal, result = agent._shortcut(Transcript(said), said, 0.0, CancelToken(), timings())
    assert result is None and [(a.tool, a.args) for a in literal] == [("done", {"summary": "15% of 80 is 12."})]
    text, literal, result = agent._shortcut(Transcript("go back"), "go back", 0.0, CancelToken(), timings())
    assert literal is None and result.spoken_reply == "There's nothing to go back to yet."


# -- how Agent is put together ----------------------------------------------------------------------------------------
def test_no_member_is_defined_in_two_parts():
    seen = {}
    for cls in Agent.__mro__[:-1]:
        for name in vars(cls):
            if name.startswith("__"):
                continue
            assert name not in seen, f"{name} is in both {seen[name]} and {cls.__name__}"
            seen[name] = cls.__name__


def test_the_loop_module_stays_small():
    src = inspect.getsource(loop)
    assert len(src.splitlines()) < 1500
    assert [n.name for n in ast.parse(src).body if isinstance(n, ast.ClassDef)] == ["Agent"]


@pytest.mark.parametrize("name", [
    "Agent", "CancelToken", "LLM_DOWN_NOTE", "MODES", "LLM_ORDER", "apply_correction", "number_fixed", "drop_part",
    "who_said_again", "pick_option", "option_names", "is_cancel_phrase", "verb_for_each", "read_then_act",
    "readme_commands", "handover_steps", "thing_it", "terminal_cd", "site_then_play", "first_said_last",
    "each_its_own", "apps_one_by_one", "app_named_first", "app_after_er", "_refer_split", "_place_swapped",
    "_number_said", "_head_swapped", "_TWO_EMAILS", "_THERE_NAMED", "_READ_REF", "_EMBEDDED_Q", "_DIALOG",
])
def test_old_import_paths_still_work(name):
    assert hasattr(loop, name)
