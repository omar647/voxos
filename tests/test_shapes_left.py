"""Shapes left from BACKLOG (worker 22): "like" / "so" as fillers, a remark before "can you ...", two apps said
together, "go to X in a new tab", "switch back to the first one" after pages, "quit both of them" over two turns,
"..., then send it" after a form's last field, an address ending in ".in". Phrasings of my own."""

import pytest

from voxos.eval.benchmark import Task, run, sim_agent_factory
from voxos.nlu.normalize import browser_page, hesitations_off, polite_off


@pytest.mark.parametrize("said,meant", [
    ("so open the calculator", "open the calculator"),
    ("could you like mute the sound", "mute the sound"),
    ("open a terminal in like the website folder", "open a terminal in the website folder"),
    ("ugh this is too loud can you turn it down", "turn it down"),
    ("text sam can you pick me up", "text sam can you pick me up"),
    ("tell mom i'm tired can you call me", "tell mom i'm tired can you call me"),
    ("i like this song", "i like this song"),
])
def test_fillers_and_remarks(said, meant):
    assert polite_off(hesitations_off(said)) == meant


def test_go_to_a_page_in_a_new_tab_opens_it():
    assert browser_page("go to example.org in a new tab") == "open example.org"


def _run(turns, check, setup=None):
    t = Task("s", list(turns), setup=setup or {}, check=check, tags=["reference"])
    return run(sim_agent_factory("rules"), [t])["results"][0]


CASES = [
    (["open calendar and um and music"], [{"path": "running", "contains": "Calendar"},
                                          {"path": "running", "contains": "Music"}], {}),
    (["launch slack and notes too"], [{"path": "running", "contains": "Slack"},
                                      {"path": "running", "contains": "Notes"}], {}),
    (["go to apple.com", "go to github.com in a new tab", "switch back to the first one"],
     [{"path": "browser.active", "eq": 0}, {"count": "browser.tabs", "gte": 2}], {}),
    (["open notes", "now calendar", "close both of them"],
     [{"path": "running", "not_contains": "Notes"}, {"path": "running", "not_contains": "Calendar"}], {}),
    (["go to example.com/contact", "name is Ravi Iyer, email ravi@iyer.in", "message: are you open sunday, then submit it"],
     [{"any": "forms.submitted", "where": {"values[\"Email\"]": {"eq": "ravi@iyer.in"},
                                           "values[\"Message\"]": {"eq": "are you open sunday"}}}],
     {"web_forms": {"example.com/contact": {"fields": ["Name", "Email", "Message"], "submit": "Send"}}}),
]


@pytest.mark.parametrize("turns,check,setup", CASES, ids=[c[0][-1] for c in CASES])
def test_shape(turns, check, setup):
    r = _run(turns, check, setup)
    assert r["passed"], (r["failed_checks"], [(t["utterance"], t["calls"]) for t in r["turns"]])


# -- an email to someone who isn't in the contacts -------------------------------------------------------------------
def test_an_email_to_a_name_not_in_the_contacts_asks_for_the_address():
    t = Task("e", ["email quinn saying the keys are at the desk"], setup={"contacts": {"Bob Smith": "bob@example.com"}},
             check=[{"path": "asked", "len_gte": 1},
                    {"any": "mail.sent", "where": {"to": {"icontains": "quinn@example.org"}}}],
             answers=["it's quinn@example.org"])
    r = run(sim_agent_factory("rules"), [t])["results"][0]
    assert r["passed"], (r["failed_checks"], r["turns"][0]["calls"])


def test_no_address_given_nothing_is_written_and_it_says_why():
    t = Task("e", ["email quinn about the keys"], setup={"contacts": {"Bob Smith": "bob@example.com"}},
             check=[{"path": "mail.sent", "len": 0}, {"path": "replies[-1]", "regex": "(?i)no contact called Quinn"}])
    r = run(sim_agent_factory("rules"), [t])["results"][0]
    assert r["passed"], (r["failed_checks"], r["turns"][0]["reply"])


def test_a_contact_is_emailed_as_before():
    t = Task("e", ["email bob saying the keys are at the desk"], setup={"contacts": {"Bob Smith": "bob@example.com"}},
             check=[{"path": "asked", "len": 0}])
    r = run(sim_agent_factory("rules"), [t])["results"][0]
    assert r["passed"], r["turns"][0]["calls"]
