"""Corrections and follow-ups said the way people say them (worker 21): "..., actually make that X", "... no make
it fifty", "X, no, Y", a fixed email address, "make that rome instead" on its own, numbers in words for the
brightness, a request the router heard as a yes, "turn it back on". Phrasings of my own, none from a benchmark."""

import pytest

from voxos.agent.loop import apply_correction
from voxos.agent.settings import brightness_steps
from voxos.eval.benchmark import Task, run, sim_agent_factory


@pytest.mark.parametrize("said,meant", [
    ("look up tacos near me, actually make that burritos near me", "look up burritos near me"),
    ("set the brightness to twenty no make it sixty", "set the brightness to sixty"),
    ("turn on bluetooth, no, wifi", "turn on wifi"),
    ("quit slack, no, spotify", "quit spotify"),
    ("email it to kim@a.io, no wait kim@b.io, with the subject hi", "email it to kim@b.io, with the subject hi"),
    ("set volume to ninety wait no nineteen", "set volume to nineteen"),
])
def test_what_was_meant(said, meant):
    assert apply_correction(said) == meant


def test_words_that_only_look_like_a_correction_stay():
    for said in ("text mom no worries", "tell sam no, I can't make it", "no thanks"):
        assert apply_correction(said) == said


def test_brightness_said_in_words():
    for said, level in (("brightness to forty", "40"), ("set the screen brightness to sixty five percent", "65"),
                        ("brightness thirty", "30")):
        steps = brightness_steps(said)
        assert steps and steps[-1].args["value"] == level, said


def _run(turns, check, setup=None):
    t = Task("c", list(turns), setup=setup or {}, check=check, tags=["disfluent"])
    return run(sim_agent_factory("rules"), [t])["results"][0]


def test_a_fix_said_on_its_own_after_a_search():
    r = _run(["search for hotels in lisbon", "make that porto instead"],
             [{"any": "browser.tabs", "where": {"url": {"regex": "(?i)(search|q=).*porto"}}}])
    assert r["passed"], [t["calls"] for t in r["turns"]]


def test_a_request_heard_as_a_yes_is_done():
    r = _run(["go with dark mode"], [{"path": "settings.appearance", "eq": "Dark"}])
    assert r["passed"], r["turns"][0]


def test_a_switch_turned_back():
    r = _run(["turn off bluetooth", "ok turn it back on"],
             [{"path": "settings.bluetooth", "eq": True}, {"path": "settings.wifi", "eq": True},
              {"path": "frontmost", "eq": "System Settings"}])
    assert r["passed"], [t["calls"] for t in r["turns"]]


def test_an_email_about_something_is_never_a_note():
    r = _run(["email quinn about the recital"], [{"path": "notes", "len": 0}], {"contacts": {"Mom": "+15550100"}})
    assert r["passed"] and not any(c["tool"] == "create_note" for c in r["turns"][0]["calls"]), r["turns"][0]


@pytest.mark.parametrize("said,meant", [
    ("put the um the brightness to uh forty", "put the brightness to forty"),
    ("quit the quit the music app", "quit the music app"),
    ("look up look up train times", "look up train times"),
    ("close close slack", "close slack"),
    ("uhh, open notes", "open notes"),
])
def test_hesitations_and_restarts_off(said, meant):
    from voxos.nlu.normalize import hesitations_off
    assert hesitations_off(said) == meant


def test_words_said_twice_on_purpose_stay():
    from voxos.nlu.normalize import hesitations_off
    for said in ("text mom bye bye", "tell sam that that works", "text jo ha ha", "umbrella stand", "no no no"):
        assert hesitations_off(said) == said
