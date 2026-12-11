"""Forms and clarifying questions (worker 25): a spoken email address in a form, "and message ..." in a form
request, "the X one" picking an option, files with the same name in two folders, two contacts for an email, two
group chats, two drafts, and "delete the screenshot" not taking one."""

import pytest

from voxos import cli
from voxos.agent.loop import Agent, option_names, pick_option
from voxos.agent.messaging import ANY_GROUP, parse_message, split_message
from voxos.agent.rules import RulePlanner
from voxos.executors.forms import match_fields
from voxos.executors.sim import SimBackend

ROUTER = cli.make_router()


def _agent(setup, answers=()):
    b = SimBackend(setup)
    left = list(answers)

    def ask(q):
        b.record_question(q)
        return left.pop(0) if left else None
    agent = Agent(router=ROUTER, planners={"rules": RulePlanner(folders=[])},
                  registry=cli.make_registry(b, "normal", confirm=lambda *a, **k: True), mode="rules", ask=ask,
                  confirm=lambda *a, **k: True)
    return agent, b


def test_spoken_email_in_a_form():
    assert match_fields("the name Sam Hill and the email sam at hill dot com", ["Name", "Email"]) == \
        {"Name": "Sam Hill", "Email": "sam@hill.com"}


def test_message_field_in_a_form_request_is_not_a_text():
    assert split_message("fill in acme.com/contact with name Bo Li, email bo@li.co and message call me") is None
    assert split_message("open safari and message sara hi") == ("open safari", ("sara", "hi"))


@pytest.mark.parametrize("answer, k", [("the final one", 0), ("the v1 one", 1), ("final", 0)])
def test_the_x_one(answer, k):
    assert pick_option(answer, ["/d/pitch deck final.key", "/d/pitch deck v1.key"]) == k


def test_chapter_one_is_still_a_number():
    assert pick_option("chapter one", ["/a/chapter1.md", "/a/chapter2.md"]) == 0


def test_same_name_in_two_folders():
    opts = ["/Users/user/Documents/report.pdf", "/Users/user/Downloads/report.pdf"]
    assert option_names(opts) == ["report.pdf in Documents", "report.pdf in Downloads"]
    assert pick_option("the one in downloads", opts) == 1
    agent, b = _agent({"files": {opts[0]: "a", opts[1]: "b"}}, ["the one in downloads"])
    agent.handle("open report.pdf")
    assert b.snapshot()["opened"] == [opts[1]]
    assert "Documents" in b.snapshot()["asked"][0] and "Downloads" in b.snapshot()["asked"][0]


C = {"Jo Park": "jo.park@example.com", "Jo Diaz": "jo.diaz@example.com", "Mom": "+1555"}


def test_email_to_one_of_two_contacts_asks_which():
    agent, b = _agent({"contacts": C}, ["Jo Diaz"])
    agent.handle("email jo saying the deck is ready")
    sent = b.snapshot()["mail"]["sent"]
    assert len(sent) == 1 and "Jo Diaz" in sent[0]["to"] and "Which jo" in b.snapshot()["asked"][0]


def test_email_to_one_of_two_contacts_no_answer_sends_nothing():
    agent, b = _agent({"contacts": C})
    r = agent.handle("email jo saying the deck is ready")
    assert b.snapshot()["mail"]["sent"] == [] and b.snapshot()["typed"] == []
    assert "didn't email" in r.spoken_reply


def test_group_chats():
    chats = ["Family", "Roommates"]
    assert parse_message("text the roommates group I'll bring snacks", ["Mom"], chats) == \
        ("Roommates", "I'll bring snacks")
    assert parse_message("text the group I'll bring snacks", ["Mom"], chats) == (ANY_GROUP, "I'll bring snacks")
    assert parse_message("text the group I'll bring snacks", ["Mom"], ["Family"]) == ("Family", "I'll bring snacks")
    agent, b = _agent({"contacts": C, "chats": {"Family": "1", "Roommates": "2"}}, ["roommates"])
    agent.handle("text the group I'll bring snacks")
    assert [m["to"] for m in b.snapshot()["messages"]["sent"]] == ["Roommates (group chat)"]
    agent, b = _agent({"contacts": C, "chats": {"Family": "1", "Roommates": "2"}})
    r = agent.handle("text the group I'll bring snacks")
    assert b.snapshot()["messages"]["sent"] == [] and "didn't text the group" in r.spoken_reply


def test_two_drafts_asks_which():
    drafts = [{"to": "nina@example.com", "subject": "Budget", "body": "x"},
              {"to": "theo@example.com", "subject": "Trip", "body": "y"}]
    agent, b = _agent({"mail_drafts": drafts}, ["the trip one"])
    agent.handle("send my draft")
    assert [m["subject"] for m in b.snapshot()["mail"]["sent"]] == ["Trip"]
    agent, b = _agent({"mail_drafts": drafts})
    agent.handle("send my draft")
    assert b.snapshot()["mail"]["sent"] == []


def test_delete_the_screenshot_takes_none():
    agent, b = _agent({"files": {"/Users/user/Desktop/Screenshot 1.png": "a"}})
    agent.handle("delete the screenshot on my desktop")
    assert b.snapshot()["screenshots"] == []


def test_leave_a_field_empty_and_submit():
    from voxos.executors.forms import cleared_fields, said_actions
    labels = ["Name", "Email", "Company"]
    assert cleared_fields("actually leave the company empty and submit it", labels) == ["Company"]
    assert said_actions("actually leave the company empty and submit it", (), labels) == (True, False)
    assert said_actions("fill it in but leave it unsent", (), labels)[1] is True
    agent, b = _agent({"web_forms": {"example.com/signup": {"fields": labels, "submit": "Sign Up",
                                                            "optional": ["Company"]}}})
    agent.handle("on example.com/signup fill in name Rae Kim, email rae@kim.io, company Acme but don't submit")
    agent.handle("actually leave the company empty and submit it")
    sub = b.snapshot()["forms"]["submitted"]
    assert len(sub) == 1 and sub[0]["values"]["Company"] == "" and sub[0]["values"]["Name"] == "Rae Kim"


def test_a_guessed_path_after_an_empty_search_ends_the_turn():
    from voxos.agent.testing import ScriptedPlanner
    from voxos.core.types import Action
    llm = ScriptedPlanner("ollama", plans=[[Action("find_files", {"query": "aws credentials"})]],
                          replans=[[Action("open_file", {"path": "/Users/user/Downloads/aws credentials"})],
                                   [Action("open_file", {"path": "/Users/user/Desktop/aws credentials"})]] * 2)
    b = SimBackend({})
    agent = Agent(router=ROUTER, planners={"rules": RulePlanner(folders=[]), "ollama": llm},
                  registry=cli.make_registry(b, "normal", confirm=lambda *a, **k: True), mode="ollama",
                  ask=lambda q: None, confirm=lambda *a, **k: True)
    r = agent.handle("open my aws credentials")
    assert len(llm.replan_calls) == 1 and "couldn't find aws credentials" in r.spoken_reply


def test_delete_one_of_two_screenshots_asks_which():
    files = {"/Users/user/Desktop/Screenshot 1.png": "a", "/Users/user/Desktop/Screenshot 2.png": "b"}
    agent, b = _agent({"files": dict(files)}, ["the second one"])
    agent.handle("delete the screenshot on my desktop")
    left = b.snapshot()["files"]
    assert "/Users/user/Desktop/Screenshot 1.png" in left and "/Users/user/Desktop/Screenshot 2.png" not in left
    agent, b = _agent({"files": dict(files)})
    r = agent.handle("delete the screenshot on my desktop")
    assert all(p in b.snapshot()["files"] for p in files) and "didn't delete" in r.spoken_reply


def test_sign_me_up_on_an_empty_form_asks_for_each_field():
    agent, b = _agent({"web_forms": {"example.com/signup": {"fields": ["Name", "Email"], "submit": "Sign Up"}}},
                      ["Nora Bly", "nora@bly.net"])
    agent.handle("sign me up on example.com/signup")
    sub = b.snapshot()["forms"]["submitted"]
    assert len(sub) == 1 and sub[0]["values"] == {"Name": "Nora Bly", "Email": "nora@bly.net"}
    assert len(b.snapshot()["asked"]) == 2


def test_form_names_before_a_date_and_request_a_call():
    from voxos.executors.forms import button_verbs, said_actions
    assert match_fields("book an appointment for Lia Moss next tuesday at 3pm", ["Name", "Date", "Time"], ["book"]) \
        == {"Name": "Lia Moss", "Date": "next tuesday", "Time": "3pm"}
    assert said_actions("name Ann Vu, phone (312) 555-0100, request a call", button_verbs(["Request call"])) == \
        (True, False)


def test_spelled_name_fix_in_a_form():
    agent, b = _agent({"web_forms": {"example.com/signup": {"fields": ["Name", "Email"], "submit": "Sign Up"}}})
    agent.handle("open example.com/signup and put in name Jon Pike and email jon@pike.net")
    agent.handle("oops it's John with an h")
    agent.handle("ok sign up")
    assert b.snapshot()["forms"]["submitted"][0]["values"] == {"Name": "John Pike", "Email": "jon@pike.net"}
