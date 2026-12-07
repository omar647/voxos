"""Several notes or emails fit what was said: one question naming them, then the action on the one picked."""

from __future__ import annotations

import pytest

from voxos.agent.compose import email_steps
from voxos.executors.named import email_labels, emails_that_fit, notes_that_fit

NOTES = [{"title": "Shopping list", "body": "milk"}, {"title": "Shopping for the party", "body": "hats"},
         {"title": "Ideas", "body": ""}]
INBOX = [{"from": "Sara Lee <sara@example.com>", "subject": "Lunch on Friday", "body": "Tacos?"},
         {"from": "Bob <bob@example.com>", "subject": "Lunch?", "body": "Noon?"},
         {"from": "Sara Lee <sara@example.com>", "subject": "Q3 report draft", "body": "Have a look"}]


def run(turns, answers=(), setup=None, check=(), planner="rules"):
    from voxos.eval.benchmark import Task, run as bench_run, sim_agent_factory
    t = Task("which", list(turns), setup=dict(setup or {}), check=list(check), tags=["reference"],
             answers=list(answers))
    r = bench_run(sim_agent_factory(planner), [t])["results"][0]
    assert r["passed"], r["failed_checks"]
    return r


def calls(r, turn=-1):
    return r["turns"][turn]["calls"]


# -- matching ---------------------------------------------------------------------------------------------------------
def test_notes_that_fit():
    titles = [n["title"] for n in NOTES]
    assert notes_that_fit("shopping", titles) == (None, ["Shopping list", "Shopping for the party"])
    assert notes_that_fit("ideas", titles) == ("Ideas", [])
    assert notes_that_fit("the party note", titles) == (None, ["Shopping for the party"])
    assert notes_that_fit("groceries", titles) == (None, [])


def test_emails_that_fit_and_their_labels():
    msgs = [{"id": str(i), **m} for i, m in enumerate(INBOX)]
    assert [m["id"] for m in emails_that_fit("sara", msgs)] == ["0", "2"]
    assert [m["id"] for m in emails_that_fit("from sara about lunch", msgs)] == ["0"]
    assert [m["id"] for m in emails_that_fit("lunch", msgs)] == ["0", "1"]
    assert [m["id"] for m in emails_that_fit("latest sara", msgs)] == ["0"]          # newest first
    assert [m["id"] for m in emails_that_fit("id:2", msgs)] == ["2"]
    assert email_labels([msgs[0], msgs[2]]) == ["Lunch on Friday", "Q3 report draft"]
    assert email_labels([msgs[0], msgs[1]]) == ["Lunch on Friday from Sara Lee", "Lunch? from Bob"]
    same = [{"id": "1", "from": "a", "subject": "Hi", "age": 7200}, {"id": "2", "from": "a", "subject": "Hi",
                                                                      "age": 90000}]
    assert email_labels(same) == ["Hi from a, 2 hours ago", "Hi from a, 1 day ago"]


@pytest.mark.parametrize("said,query,send", [
    ("reply to the email from sara saying sounds good", "sara", False),
    ("reply to sara's email saying ok and send it", "sara", True),
    ("please reply to the latest email from bob saying see you then", "latest bob", False),
])
def test_reply_to_an_email_said_by_its_sender(said, query, send):
    steps = email_steps(said)
    assert [a.tool for a in steps][:3] == ["open_app", "show_email", "click"]
    assert steps[1].args == {"query": query}
    assert (steps[-1].args.get("path") == "Send") == send


def test_open_an_email_said_by_its_sender_or_subject():
    assert [(a.tool, a.args) for a in email_steps("open the email from sara about lunch")] == [
        ("open_app", {"name": "Mail"}), ("show_email", {"query": "sara about lunch"})]
    assert email_steps("open the lunch email in mail") is None          # the click path, as before
    assert email_steps("reply saying ok") is None


# -- notes ------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("answer,title", [("the party one", "Shopping for the party"), ("the first", "Shopping list"),
                                          ("list", "Shopping list")])
def test_add_to_the_shopping_note_asks_which(answer, title):
    r = run(["add bread to the shopping note"], [answer], {"notes": NOTES},
            [{"any": "notes", "where": {"title": {"eq": title}, "body": {"contains": "bread"}}},
             {"count": "notes", "where": {"body": {"contains": "bread"}}, "eq": 1}])
    c = calls(r)
    assert [x["tool"] for x in c] == ["ask_user", "add_to_note"] and all(x["ok"] for x in c)
    assert c[0]["args"]["question"] == 'Which one: "Shopping list" or "Shopping for the party"?'
    assert c[1]["args"]["title"] == title


def test_no_answer_to_which_note_changes_nothing():
    r = run(["rename the shopping note to groceries"], [], {"notes": NOTES},
            [{"none": "notes", "where": {"title": {"icontains": "groceries"}}}])
    assert [x["tool"] for x in calls(r)] == ["ask_user"]
    assert r["turns"][-1]["reply"] == "Okay, I left the notes as they are."


def test_one_note_with_the_words_is_that_note_and_an_exact_title_is_never_asked_about():
    r = run(["add cake to the party note"], ["x"], {"notes": NOTES})
    c = calls(r)
    assert [x["tool"] for x in c] == ["add_to_note"] and c[0]["args"]["title"] == "Shopping for the party"
    r = run(["add bread to the shopping list note"], ["x"], {"notes": NOTES})
    assert [x["tool"] for x in calls(r)] == ["add_to_note"]


# -- mail -------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("answer,subject", [("the report", "Q3 report draft"), ("lunch", "Lunch on Friday"),
                                            ("the second one", "Q3 report draft")])
def test_reply_to_the_email_from_sara_asks_which(answer, subject):
    r = run(["reply to the email from sara saying sounds good and send it"], [answer], {"inbox": INBOX},
            [{"path": "mail.sent", "len": 1},
             {"any": "mail.sent", "where": {"subject": {"eq": "Re: " + subject}, "to": {"contains": "sara@example.com"},
                                            "body": {"contains": "sounds good"}}}])
    c = calls(r)
    assert [x["tool"] for x in c] == ["open_app", "ask_user", "show_email", "click", "wait", "set_field", "click"]
    assert c[1]["args"]["question"] == "Which one: Lunch on Friday or Q3 report draft?"


def test_no_answer_to_which_email_replies_to_none():
    r = run(["reply to the email from sara saying sounds good and send it"], [], {"inbox": INBOX},
            [{"path": "mail.sent", "len": 0}, {"path": "mail.drafts", "len": 0}])
    assert [x["tool"] for x in calls(r)] == ["open_app", "ask_user"]
    assert r["turns"][-1]["reply"] == "Opened Mail. I didn't pick any of the emails."


def test_one_email_that_fits_is_not_asked_about():
    r = run(["reply to the email from bob saying noon works"], ["x"], {"inbox": INBOX},
            [{"any": "mail.drafts", "where": {"to": {"contains": "bob@example.com"}, "body": {"contains": "noon works"}}}])
    assert "ask_user" not in [x["tool"] for x in calls(r)]


def test_open_the_email_from_sara_then_reply():
    r = run(["open the email from sara", "reply saying on it"], ["the q3 one"], {"inbox": INBOX},
            [{"any": "mail.drafts", "where": {"subject": {"eq": "Re: Q3 report draft"}, "body": {"contains": "on it"}}}])
    assert [x["tool"] for x in calls(r, 0)] == ["open_app", "ask_user", "show_email"]


def test_registry_show_email_refuses_several_and_names_them():
    from voxos.core.types import Action
    from voxos.executors.registry import ToolRegistry
    from voxos.executors.sim import SimBackend
    reg = ToolRegistry(SimBackend({"inbox": INBOX}))
    r = reg.execute(Action("show_email", {"query": "sara"}))
    assert not r.ok and "several emails match 'sara': Lunch on Friday; Q3 report draft" in r.error
    r = reg.execute(Action("show_email", {"query": "nobody"}))
    assert not r.ok and "no email" in r.error
    r = reg.execute(Action("show_email", {"query": "bob"}))
    assert r.ok and r.output == "showing Lunch? from Bob in Mail"
