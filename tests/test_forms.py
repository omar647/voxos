"""Forms by their labels: the user's words split over the form's own labels (executors/forms.py), and the literal
'go to <page>, fill in ..., then <submit>' steps (agent/compose.py form_steps)."""

import pytest

from voxos.agent.compose import form_steps
from voxos.executors.forms import match_fields

CONTACT = ["Name", "Email", "Message"]


@pytest.mark.parametrize("said,labels,want", [
    ("fill in the full name Jane Doe, the email jane@example.com and the company Acme", ["Full name", "Email", "Company"],
     {"Full name": "Jane Doe", "Email": "jane@example.com", "Company": "Acme"}),
    ("put jane@example.com in the email field and hello there in the message field", CONTACT,
     {"Email": "jane@example.com", "Message": "hello there"}),
    ("name Jane Doe, email jane@example.com, message hello and goodbye", CONTACT,
     {"Name": "Jane Doe", "Email": "jane@example.com", "Message": "hello and goodbye"}),
    ("the email is jane@example.com", CONTACT, {"Email": "jane@example.com"}),
    ("Jane Doe in the name box", CONTACT, {"Name": "Jane Doe"}),
    ("the colour blue", CONTACT, {}),
])
def test_match_fields(said, labels, want):
    assert match_fields(said, labels) == want


def test_form_steps_signup():
    steps = form_steps("go to example.com/signup, fill in the full name Jane Doe, the email jane@example.com and the "
                       "company Acme, then create the account")
    assert [a.tool for a in steps] == ["open_url", "wait", "fill_form", "click_text"]
    assert steps[2].args["fields"].startswith("fill in the full name Jane Doe")
    assert steps[3].args == {"target": "create the account"}


def test_form_steps_submit_it_presses_return():
    steps = form_steps("go to example.com/contact, put jane@example.com in the email field and hello there in the "
                       "message field, then submit it")
    assert steps[-1].tool == "press_keys" and steps[-1].args == {"keys": "return"}


@pytest.mark.parametrize("said", [
    "go to example.com and type hello",
    "go to example.com, fill in the name Jane, then set the volume to 20",
    "open safari and go to github.com",
])
def test_not_form_steps(said):
    assert form_steps(said) is None


def test_signup_end_to_end_on_rules():
    from voxos import cli
    from voxos.agent.loop import Agent
    from voxos.agent.rules import RulePlanner
    from voxos.executors.sim import SimBackend
    b = SimBackend({"web_forms": {"example.com/signup": {"fields": ["Full name", "Email", "Company"],
                                                        "submit": "Create Account"}}})
    agent = Agent(router=cli.make_router(), planners={"rules": RulePlanner(folders=[])},
                  registry=cli.make_registry(b, "normal"), mode="rules")
    agent.handle("go to example.com/signup, fill in the full name Jane Doe, the email jane@example.com and the "
                 "company Acme, then create the account")
    sub = b.snapshot()["forms"]["submitted"]
    assert sub and sub[-1]["values"] == {"Full name": "Jane Doe", "Email": "jane@example.com", "Company": "Acme"}


def test_one_word_of_a_label():
    assert match_fields("set the title to shopping list and the body to apples and pears", ["Title", "Note Body"]) == {
        "Title": "shopping list", "Note Body": "apples and pears"}


def test_a_word_inside_a_value_is_not_a_label():
    assert match_fields("set the subject to lunch", ["To", "Subject", "Message Body"]) == {"Subject": "lunch"}


def test_app_form_steps():
    from voxos.agent.compose import app_form_steps
    steps = app_form_steps("in notes, click new note, set the title to shopping list and the body to apples and pears",
                           ["Notes", "Mail"])
    assert [a.tool for a in steps] == ["open_app", "wait", "click_text", "wait", "fill_form"]
    assert steps[2].args == {"target": "new note", "app": "Notes"} and steps[-1].args["app"] == "Notes"
    assert app_form_steps("in notes, set the volume to 20", ["Notes"]) is None
    assert app_form_steps("in zoom, set the title to x", ["Notes"]) is None


def test_an_email_address_in_a_name_field_is_sent_back():
    from voxos import cli
    from voxos.agent.loop import Agent
    from voxos.agent.testing import ScriptedPlanner
    from voxos.core.types import Action
    from voxos.executors.sim import SimBackend
    b = SimBackend({"web_forms": {"example.com/contact": {"fields": ["Name", "Email", "Message"], "submit": "Send"}}})
    b.open_url("example.com/contact")
    reg = cli.make_registry(b, "normal")
    llm = ScriptedPlanner("ollama", plans=[[Action("read_ui", {"app": "Safari"})]],
                          replans=[[Action("set_field", {"app": "Safari", "path": "0/2/1", "value": "jane@example.com"})],
                                   None])
    agent = Agent(router=None, planners={"ollama": llm}, registry=reg, mode="ollama")
    agent._page_labels = lambda: []      # the guard on an LLM plan (said this way, the form is filled literally)
    agent.handle("my email is jane@example.com, fill the contact form")
    err = next(s.error for s in llm.replan_calls[1] if s.action.tool == "set_field")
    assert "isn't a field for one" in err and "ask_user" in err
    assert b.page_forms.get("page:Name", "") == ""
    assert Agent._packed_fields(Action("set_field", {"app": "Mail", "path": "To", "value": "a@b.co"})) is None


def _contact_agent(planner, answers):
    from voxos import cli
    from voxos.agent.loop import Agent
    from voxos.executors.sim import SimBackend
    b = SimBackend({"web_forms": {"example.com/contact": {"fields": ["Name", "Email", "Message"], "submit": "Send"}}})
    b.open_url("example.com/contact")
    asked = []

    def ask(q):
        asked.append(q)
        return answers.pop(0) if answers else None
    reg = cli.make_registry(b, "normal", confirm=lambda *a, **k: True)
    mode = getattr(planner, "name", "ollama")
    return Agent(router=None, planners={mode: planner}, registry=reg, mode=mode, ask=ask,
                 confirm=lambda *a, **k: True), b, asked


def _submit_plan():
    from voxos.core.types import Action
    return [Action("fill_form", {"fields": "put jane@example.com in the email field and hello there in the message "
                                           "field"}),
            Action("click_text", {"target": "Send", "app": "Safari"})]


@pytest.mark.parametrize("planner_name", ["rules", "ollama"])
def test_a_required_field_not_given_is_asked_once_then_sent(planner_name):
    from voxos.agent.testing import ScriptedPlanner
    p = ScriptedPlanner(planner_name, plans=[_submit_plan()], replans=[None])
    agent, b, asked = _contact_agent(p, ["Jane Doe"])
    tr = agent.handle("put jane@example.com in the email field and hello there in the message field, then submit it")
    assert asked == ["What should I put in the Name field?"]
    sent = b.snapshot()["forms"]["submitted"]
    assert len(sent) == 1 and sent[0]["values"] == {"Name": "Jane Doe", "Email": "jane@example.com",
                                                     "Message": "hello there"}
    assert tr.success


@pytest.mark.parametrize("answer", [None, "no", "never mind"])
def test_a_required_field_left_unanswered_sends_nothing(answer):
    from voxos.agent.testing import ScriptedPlanner
    p = ScriptedPlanner("ollama", plans=[_submit_plan()], replans=[_submit_plan(), None])
    agent, b, asked = _contact_agent(p, [answer] if answer else [])
    tr = agent.handle("put jane@example.com in the email field and hello there in the message field, then submit it")
    assert len(asked) == 1
    assert b.snapshot()["forms"]["submitted"] == []
    assert "Name" in tr.spoken_reply or "never mind" in tr.spoken_reply.lower()


def test_a_name_taken_from_the_email_address_is_sent_back():
    """The user said jane@example.com, never 'Jane' on its own: a Name field filled with 'Jane' is made up."""
    from voxos.agent.testing import ScriptedPlanner
    from voxos.core.types import Action
    p = ScriptedPlanner("ollama", plans=[[Action("set_field", {"app": "Safari", "path": "Name", "value": "Jane"})]],
                        replans=[None])
    agent, b, asked = _contact_agent(p, [])
    agent._page_labels = lambda: []      # the guard on an LLM plan (said this way, the form is filled literally)
    agent.handle("put jane@example.com in the email field and hello there in the message field, then submit it")
    err = next(s.error for s in p.replan_calls[0] if s.action.tool == "set_field")
    assert "never said 'jane'" in err and "ask_user" in err
    # said on its own, the same value is fine
    p2 = ScriptedPlanner("ollama", plans=[[Action("set_field", {"app": "Safari", "path": "Name", "value": "Jane"})]],
                         replans=[None])
    agent2, b2, _ = _contact_agent(p2, [])
    agent2._page_labels = lambda: []
    tr = agent2.handle("my name is jane, my email is jane@example.com, fill in the name")
    assert [s.ok for s in tr.steps if s.action.tool == "set_field"] == [True]
