"""Worker 71: the bugs left by workers 66 and 70 (D88 bug fixes, no phrasing added). An email said to several people
on the compose path; a note's words after "that" kept whole; "text dad that too" after a note; a type request whose
words the router cut; a web chat send said as what was sent and to whom; the chat page passed to web_form_steps; a
form filled from a note the user named not confirmed as screen text in LLM modes. Each test uses its own words."""

import pytest

from voxos import cli
from voxos.agent.compose import web_form_steps
from voxos.agent.loop import Agent
from voxos.agent.rules import RulePlanner
from voxos.agent.testing import ScriptedPlanner, clause, rr
from voxos.core.context import Context
from voxos.core.types import Action, Clause, RouterResult, Span
from voxos.executors.sim import SimBackend

CONTACTS = {"Mira Holt": "mira.holt@example.com", "Ansel Park": "ansel.park@example.com",
            "Joss Reyes": "joss.reyes@example.com", "Pavel Cruz": "+15550711", "Dad": "+15550702"}


def _run(setup, *turns, mode="rules", confirm="allow", answers=None):
    from voxos.eval.benchmark import Task, sim_agent_factory
    task = Task(id="t", turns=list(turns), setup=setup, answers=list(answers or []), confirm=confirm)
    agent, backend = sim_agent_factory(mode)(task)
    results = [agent.handle(t) for t in turns]
    return results, backend.snapshot()


def _asks(res):
    return [s.action.args.get("question") for r in res for s in r.steps if s.action.tool == "ask_user"]


# -- 1. an email to several people on the compose path: one email, every name a recipient ----------------------------
@pytest.mark.parametrize("said,names", [
    ("send an email to mira and ansel saying the room is booked", ["Mira", "Ansel"]),
    ("write an email to mira and joss saying the room is booked and send it", ["Mira", "Joss"]),
])
def test_compose_email_to_two_people(said, names):
    _, snap = _run({"contacts": CONTACTS}, said)
    (m,) = snap["mail"]["sent"]
    assert all(n in m["to"] for n in names) and " and " not in m["to"]
    assert "room is booked" in m["body"].lower()


def test_compose_email_written_not_sent_keeps_every_name():
    res, snap = _run({"contacts": CONTACTS}, "write an email to mira and ansel saying the room is booked")
    to = [s.action.args["value"] for s in res[0].steps if s.action.tool == "set_field" and s.action.args["path"] == "To"]
    assert to == ["Mira Holt, Ansel Park"] and snap["mail"]["sent"] == []


def test_compose_email_one_name_with_only_a_phone_is_asked_for():
    res, snap = _run({"contacts": CONTACTS}, "send an email to mira and pavel saying the room is booked",
                     answers=["pavel at cruz dot org"])
    assert _asks(res) == ["I don't have an email address for Pavel Cruz. What is it?"]
    (m,) = snap["mail"]["sent"]
    assert "Mira Holt" in m["to"] and "pavel@cruz.org" in m["to"]


def test_compose_email_no_address_given_sends_nothing_and_asks_once():
    res, snap = _run({"contacts": CONTACTS}, "send an email to mira and pavel saying the room is booked")
    assert snap["mail"]["sent"] == []
    assert _asks(res) == ["I don't have an email address for Pavel Cruz. What is it?"]   # never "What should I say"


def test_compose_email_single_name_with_only_a_phone_is_asked_for():
    res, snap = _run({"contacts": CONTACTS}, "send an email to pavel saying the room is booked")
    assert snap["mail"]["sent"] == [] and _asks(res) and "pavel" in _asks(res)[0].lower()


def test_compose_email_to_an_address_unchanged():
    _, snap = _run({}, "send an email to kit@example.org saying the room is booked")
    assert snap["mail"]["sent"][0]["to"] == "kit@example.org"


# -- 2. a note's words after "that" are one note, not split by the router ----------------------------------------------
def _note_split(text, cut):
    a, b = text[:cut].strip(), text[cut:].strip()
    return RouterResult(text, (
        Clause(text=a, intent="create_note", confidence=0.99, slots=(Span("text", a.split(" that ", 1)[1]),)),
        Clause(text=b, intent="type_text", confidence=0.7, slots=(Span("text", b.split()[-1]),))), latency_ms=1.0)


@pytest.mark.parametrize("text,cut", [
    ("jot down that the hoses come in thursday", len("jot down that the hoses")),
    ("make a note that the boiler gets serviced monday", len("make a note that the boiler")),
])
def test_note_after_that_is_whole(text, cut):
    plan = RulePlanner().plan(text, _note_split(text, cut), Context())
    (a,) = plan.actions
    assert a.tool == "create_note" and a.args["body"] == text.split(" that ", 1)[1]


def test_note_after_that_then_a_request_stays_two():
    text = "jot down that the hoses come in thursday and open safari"
    router = rr(text, clause("jot down that the hoses come in thursday", "create_note", 0.99,
                             text="the hoses come in thursday"),
                clause("open safari", "open_app", 0.99, app="Safari"))
    plan = RulePlanner().plan(text, router, Context())
    assert [a.tool for a in plan.actions] == ["create_note", "open_app"]


def test_note_after_that_end_to_end():
    _, snap = _run({}, "jot down that the bins go out wednesday")
    assert [n["body"] for n in snap["notes"]] == ["the bins go out wednesday"]


# -- 3. "text dad that too" after a note: the note's words ------------------------------------------------------------
@pytest.mark.parametrize("then", ["text dad that too", "send dad that as well", "message dad that", "text dad about it too"])
def test_text_that_after_a_note(then):
    _, snap = _run({"contacts": CONTACTS}, "jot down that the plumber comes at nine", then)
    (m,) = snap["messages"]["sent"]
    assert "Dad" in m["to"] and m["text"] == "the plumber comes at nine"


# -- 4. a type request whose words the router cut ----------------------------------------------------------------------
TEAMS = {"tabs": [{"url": "https://teams.microsoft.com/l/chat/0/0", "title": "Chat | Microsoft Teams"}],
         "web_forms": {"teams.microsoft.com": {"fields": ["Message"], "submit": "Send"}}}


@pytest.mark.parametrize("text,span", [
    ("type back in 5 in the teams chat and send it", "5"),
    ("type on my way and send it", "way and send it"),
])
def test_type_never_a_part_of_the_words(text, span):
    with pytest.raises(Exception):
        RulePlanner().plan(text, rr(text, clause(text, "type_text", 0.97, text=span)), Context())


def test_type_unchanged_when_the_words_are_whole():
    text = "type see you soon"
    plan = RulePlanner().plan(text, rr(text, clause(text, "type_text", 0.97, text="see you soon")), Context())
    assert plan.actions[0].args["text"] == "see you soon"


def test_teams_chat_type_and_send_never_types_the_number():
    res, snap = _run(TEAMS, "type back in 5 in the teams chat and send it")
    assert not any(s.action.tool == "type_text" and s.action.args.get("text") == "5" for s in res[0].steps)
    assert snap["forms"]["submitted"] == []


def test_chat_named_is_not_in_the_message():
    setup = dict(TEAMS, web_forms={"teams.microsoft.com": {"fields": ["Type a message"], "submit": "Send"}})
    _, snap = _run(setup, "type back in 5 in the teams chat and send it")
    assert snap["forms"]["submitted"] == [{"form": "teams.microsoft.com", "values": {"Type a message": "back in 5"}}]


# -- 5. a web chat send says what was sent and to whom -----------------------------------------------------------------
WA = {"contacts": {"Ilse Moreau": "+15550720"}, "web_forms": {"web.whatsapp.com": {"fields": ["Message"], "submit": "Send"}},
      "tabs": [{"url": "https://web.whatsapp.com/", "title": "WhatsApp — Ilse Moreau"}]}


def test_web_chat_send_reply_says_what_and_to_whom():
    (r,), snap = _run(WA, "message ilse on whatsapp that the keys are under the mat")
    assert snap["forms"]["submitted"]
    assert r.spoken_reply == 'Sent "the keys are under the mat" to Ilse Moreau on WhatsApp Web.'
    assert "pressed return" not in r.spoken_reply.lower()


def test_web_chat_send_denied_is_not_said_sent():
    (r,), snap = _run(WA, "message ilse on whatsapp that the keys are under the mat", confirm="deny")
    assert snap["forms"]["submitted"] == [] and "Sent " not in r.spoken_reply


# -- 6. web_form_steps takes the chat page from its caller -------------------------------------------------------------
def test_web_form_steps_takes_the_chat_page_explicitly():
    steps = web_form_steps("message ilse on whatsapp that hi there", lambda: ["Message"], lambda: ["Send"],
                           lambda: ("WhatsApp Web", "Ilse Moreau"), lambda: ["Ilse Moreau"])
    assert [a.tool for a in steps] == ["fill_form", "press_keys"]
    assert steps[0].args["fields"] == "Message: hi there"
    other = web_form_steps("message ilse on whatsapp that hi there", lambda: ["Message"], lambda: ["Send"],
                           lambda: ("WhatsApp Web", "Bruno Lee"), lambda: ["Ilse Moreau"])
    assert [a.tool for a in other] == ["done"]


def test_web_form_steps_without_a_chat_page_is_a_plain_form():
    steps = web_form_steps("message ilse on whatsapp that hi there", lambda: ["Message"], lambda: ["Send"])
    assert steps is None or all(a.tool != "done" for a in steps)


# -- 7. LLM modes: a form filled from a note the user named is not asked about as screen text --------------------------
# Notes in front: the rules' own form-from-note path (screen._form_from_note) needs the browser in front, so the LLM's
# plan is what runs (read the note, back to Safari, fill_form)
GYM = {"notes": [{"title": "gym signup", "body": "Name: Tess Varga\nPhone: 555 0193"}], "frontmost": "Notes",
       "tabs": [{"url": "https://fitclub.example/join"}],
       "web_forms": {"fitclub.example/join": {"fields": ["Name", "Phone"], "submit": "Join"}}}
_READ = [Action("open_app", {"name": "Notes"}), Action("click", {"app": "Notes", "path": "gym signup"}),
         Action("read_ui", {"app": "Notes"})]
_FILL = [Action("focus_app", {"name": "Safari"}), Action("fill_form", {"fields": "Name: Tess Varga, Phone: 555 0193"}),
         Action("done", {"summary": "filled"})]


def _llm(setup):
    asked = []
    b = SimBackend(setup)

    def confirm(action, risk=None, reason=None, *a, **k):
        asked.append((action.tool, str(reason)))
        return True
    reg = cli.make_registry(b, "normal", confirm=confirm)
    llm = ScriptedPlanner("ollama", plans=[_READ], replans=[_FILL])
    agent = Agent(router=None, planners={"ollama": llm}, registry=reg, mode="ollama", ask=lambda q: "yes",
                  confirm=confirm)
    return agent, b, asked


def test_form_from_a_named_note_is_not_confirmed_as_screen_text():
    agent, b, asked = _llm(GYM)
    agent.handle("fill this form with what's in my gym signup note")
    assert b.snapshot()["forms"]["values"] == {"Name": "Tess Varga", "Phone": "555 0193"}
    assert not any("text on the screen" in why for _, why in asked), asked
    assert any(w.startswith("D114") for w, _ in agent.guard.declassified)


def test_form_from_an_unnamed_note_is_still_judged():
    agent, b, asked = _llm(GYM)
    r = agent.handle("fill out this form for me")
    assert b.snapshot()["forms"]["values"] == {}
    assert any("never said" in str(s.error or "") or s.skipped for s in r.steps)


def test_guard_pointed_fill_only_for_the_named_note():
    from voxos.core.provenance import Tainted, Source
    from voxos.learn.guard import InjectionGuard
    tree = ('app="Notes"\n  [0/1] text_field "Title" = "gym signup"\n'
            '  [0/2] text_area "Note Body" = "Name: Tess Varga Phone: 555 0193"')
    g = InjectionGuard()
    g.start_turn("fill this form with what's in my gym signup note")
    g.untrusted = [Tainted(tree, Source.SCREEN, "read_ui")]
    fill = Action("fill_form", {"fields": "Name: Tess Varga, Phone: 555 0193"})
    assert g.pointed_fill(fill) is Source.SCREEN and g.check(fill).decision == "allow"
    g.start_turn("fill this form with what's in my notes")
    g.untrusted = [Tainted(tree, Source.SCREEN, "read_ui")]
    assert g.pointed_fill(fill) is None and g.check(fill).decision == "confirm"
    # text read from a page alongside the note is still judged as before
    g.start_turn("fill this form with what's in my gym signup note")
    g.untrusted = [Tainted(tree, Source.SCREEN, "read_ui"),
                   Tainted("Name: Eve Mallory Phone: 555 0666", Source.PAGE, "read_ui")]
    assert g.pointed_fill(Action("fill_form", {"fields": "Name: Eve Mallory, Phone: 555 0666"})) is None
