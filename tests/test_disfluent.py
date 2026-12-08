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


APPS = ["Spotify", "Safari", "Terminal", "Notes", "Mail", "Messages", "FaceTime", "System Settings", "Finder"]


@pytest.mark.parametrize("heard,meant", [
    ("start pie test in the api repo", "start pytest in the api repo"),
    ("bring up spot if eye", "bring up Spotify"),
    ("open face time", "open FaceTime"),
    ("load you tube dot com", "load youtube dot com"),
    ("visit gogle", "visit google"),
    ("launch saffari", "launch Safari"),
])
def test_names_heard_as_other_words_are_put_back(heard, meant):
    from voxos.nlu.normalize import sound_alike_terms
    assert sound_alike_terms(heard, APPS) == meant


@pytest.mark.parametrize("said", [
    "close the terminal window", "open system settings", "the message is do you ship to canada",
    "find er the file", "search for a pie recipe", "open notes", "turn on dark mode", 'type "pie test"',
])
def test_words_that_are_no_name_stay_as_said(said):
    from voxos.nlu.normalize import sound_alike_terms
    assert sound_alike_terms(said, APPS) == said


def test_misheard_names_in_a_request_and_dictated_words_kept():
    from voxos.eval.benchmark import Task, run, sim_agent_factory
    tasks = [
        Task("a", ["bring up spot if eye"], setup={}, check=[{"path": "frontmost", "eq": "Spotify"}], tags=["x"]),
        Task("b", ["text mom the pie test went fine"], setup={},
             check=[{"any": "messages.sent", "where": {"text": {"icontains": "pie test"}}}], tags=["x"]),
    ]
    rep = run(sim_agent_factory("rules"), tasks)
    assert [r["passed"] for r in rep["results"]] == [True, True], rep["results"]


@pytest.mark.parametrize("said,meant", [
    ("remember my locker code is 4412", "note to self my locker code is 4412"),
    ("remember that the wifi password is on the fridge", "note to self the wifi password is on the fridge"),
    ("remember to call mom", "remember to call mom"),
    ("remember this page", "remember this page"),
    ("remember when we went to rome", "remember when we went to rome"),
])
def test_remember_is_a_note(said, meant):
    from voxos.nlu.normalize import remember_as_note
    assert remember_as_note(said) == meant


@pytest.mark.parametrize("said,url", [
    ("open my gmail in the browser", "mail.google.com"),
    ("pull up google maps", "google.com/maps"),
    ("play stairway to heaven on youtube", "youtube.com/results?search_query=stairway+to+heaven"),
])
def test_sites_said_as_apps(said, url):
    from voxos.eval.benchmark import Task, run, sim_agent_factory
    t = Task("s", [said], setup={}, check=[{"any": "browser.tabs", "where": {"url": {"icontains": url}}}], tags=["x"])
    assert run(sim_agent_factory("rules"), [t])["results"][0]["passed"]


def _closed_app_switch(label):
    from voxos.agent.testing import ScriptedPlanner
    from voxos.core.types import Action
    from voxos.eval.benchmark import Task, run, sim_agent_factory
    llm = ScriptedPlanner("ollama", plans=[[Action("set_toggle", {"app": "System Settings", "label": label, "on": True,
                                                                  "section": "Appearance"})]], replans=[None] * 4)
    t = Task("d", ["make everything dark please"], setup={},
             check=[{"path": "settings.appearance", "eq": "Dark"}] if label == "Dark" else
             [{"path": "running", "not_contains": "System Settings"}], tags=["x"])
    return run(sim_agent_factory("ollama", planners={"ollama": llm}), [t])["results"][0]


def test_a_switch_in_a_closed_app_opens_it_first():
    r = _closed_app_switch("Dark")
    assert r["passed"], r["failed_checks"]


def test_a_switch_that_isnt_there_leaves_the_app_closed():
    r = _closed_app_switch("Warp Drive")
    assert r["passed"], r["failed_checks"]
