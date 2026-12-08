"""Requests said with talk around them, and corrections said mid-request: the request as finally meant. Paraphrases
of my own, none taken from a benchmark."""

import pytest

from voxos.agent.loop import apply_correction
from voxos.nlu.normalize import polite_off


@pytest.mark.parametrize("said,meant", [
    ("yo text kim are you up", "text kim are you up"),
    ("uh can you message leo that the build is green", "message leo that the build is green"),
    ("um okay could you please open notes", "open notes"),
    ("would you mind closing slack for me", "close slack"),
    ("do you mind putting the volume at 20", "put the volume at 20"),
    ("could you mind muting it please", "mute it"),
    ("hey what's the weather", "what's the weather"),
    ("i need you to open finder", "open finder"),
])
def test_talk_before_a_request_is_left_out(said, meant):
    assert polite_off(said) == meant


@pytest.mark.parametrize("said", ["um the second one", "okay", "please", "would you mind if I ask", "yo"])
def test_talk_alone_stays_as_said(said):
    assert polite_off(said) == said


@pytest.mark.parametrize("said,meant", [
    ("open xcode actually no make it finder", "open finder"),
    ("launch mail, actually no, rather messages", "launch messages"),
    ("quit chrome actually no make it safari", "quit safari"),
    ("set the brightness to 40 actually no make it 60", "set the brightness to 60"),
    ("open notes no actually open music", "open music"),
])
def test_the_last_correction_is_what_is_done(said, meant):
    assert apply_correction(said) == meant


def test_said_politely_it_is_done():
    from voxos.eval.benchmark import Task, run, sim_agent_factory
    t = Task("p", ["would you mind closing spotify for me"], setup={"running": ["Finder", "Spotify"]},
             check=[{"path": "running", "not_contains": "Spotify"}], tags=["simple"])
    assert run(sim_agent_factory("rules"), [t])["results"][0]["passed"]
