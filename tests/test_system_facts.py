"""A fact about the computer asked for ("what's my username"): the read-only command that prints it, and the reply
says what it printed. Paraphrases of my own, none taken from a benchmark."""

import pytest

from voxos.agent.literal import system_fact_steps
from voxos.eval.benchmark import Task, sim_agent_factory


@pytest.mark.parametrize("said,cmd", [
    ("what's my username", "whoami"),
    ("whats my user name on this mac", "whoami"),
    ("um what is my login name", "whoami"),
    ("tell me my account name", "whoami"),
    ("what's this mac's name", "hostname"),
    ("what is the computer name", "hostname"),
    ("what's my hostname?", "hostname"),
    ("what's my home folder", "echo $HOME"),
    ("what is my shell", "echo $SHELL"),
    ("what's my macos version", "sw_vers -productVersion"),
    ("what's the version of macos on this computer", "sw_vers -productVersion"),
])
def test_a_fact_about_the_computer_is_its_command(said, cmd):
    steps = system_fact_steps(said)
    assert [(a.tool, a.args) for a in steps] == [("run_shell", {"command": cmd})]


@pytest.mark.parametrize("said", ["what's my name", "what is my password", "what's my ip address and open safari",
                                  "what's the weather", "what's my latest email", "what is on my screen"])
def test_other_questions_are_not_a_fact_lookup(said):
    assert system_fact_steps(said) is None


def test_the_reply_says_what_it_printed():
    agent, _ = sim_agent_factory("rules")(Task(id="t", turns=["whats my username on this thing"]))
    tr = agent.handle("whats my username on this thing")
    assert [s.action.tool for s in tr.steps] == ["run_shell"]
    assert tr.spoken_reply.lower().rstrip(".").endswith("whoami: user")
