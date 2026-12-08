"""Follow-ups made explicit from the conversation (agent/followup.py), and the compose window filled field by field
(Agent._window_form_steps). Several paraphrases per rule, none taken from a benchmark."""

import pytest

from voxos.agent.followup import followup, strip_lead
from voxos.core.context import Context
from voxos.core.types import Action

CONTACTS = ["Mom", "Dad", "Priya Shah", "Marcus Chen", "Leila Haddad"]


def ctx_after(*actions):
    c = Context()
    for a in actions:
        c.observe(a)
    c.last_actions = list(actions)
    return c


NOTE = ctx_after(Action("create_note", {"title": "packing list"}))
ADDED = ctx_after(Action("add_to_note", {"title": "packing list", "text": "sunscreen"}))


@pytest.mark.parametrize("said,want", [
    ("add sunscreen to it", "add sunscreen to the packing list note"),
    ("put a scarf in there for mom", "add a scarf for mom to the packing list note"),
    ("throw snacks in there", "add snacks to the packing list note"),
    ("write take out trash in it", "add take out trash to the packing list note"),
    ("ok jot down passport on that list", "add passport to the packing list note"),
    ("stick a towel into this note", "add a towel to the packing list note"),
    ("add in there a charger", "add a charger to the packing list note"),
])
def test_add_to_the_note_referred_to(said, want):
    assert followup(said, NOTE, CONTACTS) == want


@pytest.mark.parametrize("said,item", [
    ("and a phone charger", "a phone charger"),
    ("also socks", "socks"),
    ("vacuum too", "vacuum"),
    ("plus a hat", "a hat"),
    ("add lunges as well", "lunges"),
    ("add squats", "squats"),
])
def test_one_more_for_the_note(said, item):
    assert followup(said, ADDED, CONTACTS) == f"add {item} to the packing list note"


@pytest.mark.parametrize("said", ["and open mail", "also mute", "and dad", "plus set the volume to 20"])
def test_a_request_or_a_person_is_not_one_more_item(said):
    got = followup(said, ADDED, CONTACTS)
    assert got is None or "packing list" not in got


@pytest.mark.parametrize("said,new", [
    ("now rename it to christmas", "christmas"),
    ("ok now rename it to reading list", "reading list"),
    ("call it trip stuff instead", "trip stuff"),
    ("change its name to trip stuff", "trip stuff"),
    ("change the title to trip stuff", "trip stuff"),
    ("retitle that as trip stuff", "trip stuff"),
])
def test_rename_the_note_referred_to(said, new):
    assert followup(said, NOTE, CONTACTS) == f"rename the packing list note to {new}"


@pytest.mark.parametrize("said", [
    "text its name to marcus", "send the title of it to marcus", "text marcus its name",
    "message marcus the name of the note", "send the note's title to marcus",
])
def test_send_the_note_title(said):
    assert followup(said, NOTE, CONTACTS) == "text marcus packing list"


SEARCHED = ctx_after(Action("web_search", {"query": "tacos near me"}))


@pytest.mark.parametrize("said,q", [
    ("now do the same for ramen", "ramen"),
    ("same thing but for ramen", "ramen"),
    ("try ramen", "ramen"),
    ("what about ramen?", "ramen"),
    ("how about ramen", "ramen"),
    ("and ramen", "ramen"),
    ("search ramen instead", "ramen"),
])
def test_the_same_search_for_something_else(said, q):
    assert followup(said, SEARCHED, CONTACTS) == f"search for {q}"


APPS = ctx_after(Action("open_app", {"name": "Messages"}))
APPS.entities = []
for name in ("Spotify", "Messages"):
    APPS.observe(Action("open_app", {"name": name}))


@pytest.mark.parametrize("said,want", [
    ("quit the first one", "quit Spotify"),
    ("close the first app", "close Spotify"),
    ("kill the second one", "quit Messages"),
    ("switch to the first one", "switch to Spotify"),
    ("quit the other one", "quit Spotify"),
    ("go back to the first app i opened", "go back to Spotify"),
])
def test_apps_by_the_order_they_were_opened(said, want):
    assert followup(said, APPS, CONTACTS) == want


def test_the_first_one_after_pages_is_not_an_app():
    c = ctx_after(Action("open_url", {"url": "https://github.com"}))
    assert followup("close the first one", c, CONTACTS) is None


PAGE = ctx_after(Action("open_url", {"url": "https://claude.ai"}))


@pytest.mark.parametrize("said,b", [
    ("open the same page in chrome", "chrome"),
    ("now open that same page in chrome", "chrome"),
    ("open it in firefox", "firefox"),
    ("pull up that link in google chrome", "google chrome"),
    ("load this site in arc too", "arc"),
])
def test_the_same_page_in_another_browser(said, b):
    assert followup(said, PAGE, CONTACTS) == f"open claude.ai in {b}"


TEXTED = ctx_after(Action("send_message", {"to": "Priya", "text": "game at 7"}))


@pytest.mark.parametrize("said", ["send that to marcus too", "text it to marcus", "forward that to marcus",
                                  "send the message to marcus as well", "and send this to marcus"])
def test_the_same_message_to_someone_else(said):
    assert followup(said, TEXTED, CONTACTS) == "send the same to marcus"


def test_no_context_no_followup():
    assert followup("add sunscreen to it", Context(), CONTACTS) is None
    assert followup("try ramen", Context(), CONTACTS) is None
    assert strip_lead("ok so now open mail") == "open mail"


@pytest.mark.parametrize("turns", [
    ["start an email to nina@example.com", "make the subject dinner", "and the body is see you at eight", "ok send it"],
    ["write an email to nina@example.com", "subject: dinner", "say see you at eight", "send"],
    ["new email to nina@example.com", "the subject is dinner", "body: see you at eight", "send it"],
    ["start an email to nina@example.com", "set the subject to dinner and the body to see you at eight", "send it now"],
    ["email nina@example.com", "subject dinner", "write see you at eight", "go ahead and send it"],
])
def test_a_compose_window_filled_field_by_field(turns):
    from voxos import cli
    from voxos.agent.loop import Agent
    from voxos.agent.rules import RulePlanner
    from voxos.executors.sim import SimBackend
    b = SimBackend({})
    agent = Agent(router=cli.make_router(), planners={"rules": RulePlanner(folders=[])},
                  registry=cli.make_registry(b, "normal", confirm=lambda *a, **k: True), mode="rules",
                  confirm=lambda *a, **k: True)
    for t in turns:
        agent.handle(t)
    sent = b.snapshot()["mail"]["sent"]
    assert sent and "dinner" in sent[-1]["subject"].lower() and "eight" in sent[-1]["body"].lower(), (turns, sent)


def _rules_agent(setup=None):
    from voxos import cli
    from voxos.agent.loop import Agent
    from voxos.agent.rules import RulePlanner
    from voxos.executors.sim import SimBackend
    b = SimBackend(setup or {})
    agent = Agent(router=cli.make_router(), planners={"rules": RulePlanner(folders=[])},
                  registry=cli.make_registry(b, "normal", confirm=lambda *a, **k: True), mode="rules",
                  confirm=lambda *a, **k: True)
    return agent, b


@pytest.mark.parametrize("said", [
    "make a note called errands and then add milk to it",
    "create a note named errands, then put milk in it",
    "start a note called errands, then throw milk in there",
    "new note called errands then add milk to that note",
    "make a note called errands, and then jot down milk on it",
])
def test_a_chain_whose_parts_refer_back(said):
    agent, b = _rules_agent()
    agent.handle(said)
    notes = [n for n in b.snapshot()["notes"] if "errands" in n["title"].lower()]
    assert len(notes) == 1 and "milk" in notes[0]["body"].lower(), (said, b.snapshot()["notes"])


@pytest.mark.parametrize("said,gone,kept", [
    ("open notes, then open mail, then quit the first one", "Notes", "Mail"),
    ("open spotify, then open notes, then close the first app", "Spotify", "Notes"),
    ("launch mail, then open spotify, then quit the second one", "Spotify", "Mail"),
    ("open notes, then open spotify and then quit the other one", "Notes", "Spotify"),
    ("open mail then open notes then kill the first one", "Mail", "Notes"),
])
def test_a_chain_with_apps_by_order(said, gone, kept):
    agent, b = _rules_agent()
    agent.handle(said)
    running = b.snapshot()["running"]
    assert gone not in running and kept in running, (said, running)
