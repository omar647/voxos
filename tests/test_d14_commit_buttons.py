"""Decision D14: a web page's button that submits personal data or commits the user (Sign up, Register, Join, Book,
Reserve, Apply, Subscribe, Pay, Buy, Checkout, Donate, Confirm, Submit, Send, Place order) is confirmed before it is
pressed, unless the user's own words in this request named that action. Submit / Send / Pay / Buy / Checkout / Place
order / Donate / Confirm / Subscribe stay confirmed even when said (as before D14; see docs/BACKLOG.md worker 26)."""

import pytest

from voxos import cli
from voxos.agent.loop import Agent
from voxos.agent.rules import RulePlanner
from voxos.core.types import Action, Risk
from voxos.executors.safety import SafetyPolicy, label_risk, user_named
from voxos.executors.sim import SimBackend

ROUTER = cli.make_router()


@pytest.mark.parametrize("label", ["Sign up", "Sign Up", "Register", "Join", "Book now", "Reserve", "Apply",
                                   "Subscribe", "Pay $240", "Buy now", "Checkout", "Donate", "Confirm", "Submit",
                                   "Send", "Place order", "RSVP"])
def test_commit_buttons_are_confirmed_when_not_named(label):
    assert label_risk(label, "button", "fill in the form with my name Al Roy")[0] == Risk.DANGEROUS
    assert label_risk(label, "button")[0] == Risk.DANGEROUS          # words unknown: confirmed


@pytest.mark.parametrize("label, said", [
    ("Sign up", "sign me up for the newsletter on example.com and submit it"),
    ("Sign up", "fill it in with Al Roy and press sign up"),
    ("Join", "join the waitlist on example.com/join as Maya Patel"),
    ("Register", "register me for the workshop as Sam Hill"),
    ("Book now", "book a table for two on example.com tonight"),
    ("Reserve", "book a table for two on example.com tonight"),
    ("Apply", "ok submit it"),
    ("Apply", "apply for the job with my name Leo Grant"),
])
def test_named_sign_up_kind_is_pressed_without_asking(label, said):
    assert user_named(label, said)
    assert label_risk(label, "button", said) is None


@pytest.mark.parametrize("label, said", [
    ("Sign up", "fill in the sign up form with Al Roy"),          # the form named, not the action
    ("Sign up", "sign me up but don't submit it yet"),
    ("Join", "put my name in, I'll submit it myself"),
    ("Register", "open the registration page"),
    ("Book now", "open the book page"),
])
def test_not_named(label, said):
    assert not user_named(label, said)
    assert label_risk(label, "button", said)[0] == Risk.DANGEROUS


@pytest.mark.parametrize("label, said", [
    ("Submit", "submit the request form with name Al Roy"),
    ("Send", "and submit it"),
    ("Pay $240", "pay it with card number 4111"),
    ("Place order", "place the order"),
    ("Subscribe", "subscribe me with mo@example.com"),
])
def test_already_confirmed_buttons_stay_confirmed_when_said(label, said):
    assert label_risk(label, "button", said)[0] == Risk.DANGEROUS


def test_money_button_needs_money_words():
    assert not user_named("Pay $240", "sign me up and submit it")
    assert user_named("Pay $240", "and press pay")


def test_apps_own_buttons_are_not_d14():
    pol = SafetyPolicy("normal")
    # "Apply" in System Settings, "Join" in a call app: not a web form with your details
    assert pol.assess(Action("click_text", {"target": "Apply"}), {"label": "Apply", "app": "System Settings"})[0] \
        < Risk.DANGEROUS
    assert pol.assess(Action("click_text", {"target": "Join"}), {"label": "Join", "app": "zoom.us"})[0] \
        < Risk.DANGEROUS
    assert pol.assess(Action("click_text", {"target": "Join"}), {"label": "Join", "app": "Safari"})[0] \
        == Risk.DANGEROUS
    assert pol.assess(Action("click_text", {"target": "Join"}),
                      {"label": "Join", "app": "Safari", "said": "join the list as Maya"})[0] < Risk.DANGEROUS
    # Mail's Send is confirmed as before, whatever was said
    assert pol.assess(Action("click_text", {"target": "Send"}),
                      {"label": "Send", "app": "Mail", "said": "send it"})[0] == Risk.DANGEROUS


def _agent(setup, confirms):
    b = SimBackend(setup)
    asked = []

    def confirm(action, risk, reason):
        asked.append(reason)
        return confirms
    agent = Agent(router=ROUTER, planners={"rules": RulePlanner(folders=[])},
                  registry=cli.make_registry(b, "normal", confirm=confirm), mode="rules", ask=lambda q: None,
                  confirm=confirm)
    return agent, b, asked


FORM = {"web_forms": {"example.com/join": {"fields": ["Name", "Email"], "submit": "Join"}}}


def test_named_join_submits_without_a_question():
    agent, b, asked = _agent(FORM, confirms=False)
    agent.handle("sign me up on example.com/join as Maya Patel, maya@patel.io")
    assert [f["form"] for f in b.snapshot()["forms"]["submitted"]] == ["example.com/join"]
    assert asked == []


def test_unnamed_join_is_confirmed_and_a_no_leaves_it():
    agent, b, asked = _agent(FORM, confirms=False)
    agent.handle("open example.com/join")
    agent.handle("put Maya Patel in the name field and maya@patel.io in the email field")
    agent.handle("press return")
    assert b.snapshot()["forms"]["submitted"] == []
    assert any("Join" in r for r in asked)
