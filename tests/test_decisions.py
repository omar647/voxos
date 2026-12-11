"""The user's decisions D1-D13 (docs/BACKLOG.md), each as the general behavior it settles."""

import pytest

from voxos import cli
from voxos.agent.loop import Agent
from voxos.agent.messaging import is_spoken_question, parse_message, set_recorded_genders
from voxos.agent.rules import RulePlanner
from voxos.agent.testing import ScriptedPlanner
from voxos.agent.undo import is_undo, word_fix
from voxos.core.tools import TOOLS, planner_schemas
from voxos.core.types import Action
from voxos.eval.benchmark import Task, is_yes_no, run, sim_agent_factory
from voxos.executors.sim import SimBackend
from voxos.voice.wake import find_wake

ROUTER = cli.make_router()


def _agent(setup=None, answers=(), confirm=True, planners=None, mode="rules"):
    b = SimBackend(setup or {})
    left = list(answers)
    asked: list[str] = []

    def ask(q):
        asked.append(q)
        return left.pop(0) if left else None

    def ok(*a, **k):
        return confirm
    ps = {"rules": RulePlanner(folders=[], installed=(setup or {}).get("installed"))}
    ps.update(planners or {})
    agent = Agent(router=ROUTER, planners=ps, registry=cli.make_registry(b, "normal", confirm=ok), mode=mode,
                  ask=ask, confirm=ok)
    return agent, b, asked


# -- D1: an app that isn't installed: ask before its website (or the other browser) ------------------------------------
NO_ZOOM = {"installed": ["Terminal", "Safari", "Notes", "Music"]}


def test_missing_app_asks_before_its_website():
    agent, b, asked = _agent(NO_ZOOM, ["yes"])
    r = agent.handle("open zoom")
    assert asked == ["Zoom isn't installed. Open Zoom's website instead?"]
    assert any("zoom.us" in t["url"] for t in b.snapshot()["browser"]["tabs"])
    assert "zoom.us" in r.spoken_reply


@pytest.mark.parametrize("answer, said", [("no", "Okay, I won't open Spotify."),
                                          (None, "Spotify isn't installed, so I didn't do anything.")])
def test_missing_app_no_or_no_answer_does_nothing(answer, said):
    agent, b, _ = _agent(NO_ZOOM, [answer] if answer else [])
    r = agent.handle("open spotify and play music")
    snap = b.snapshot()
    assert snap["browser"]["tabs"] == [] and not snap["media"]["playing"]
    assert r.spoken_reply == said


def test_missing_browser_offers_the_one_installed_and_goes_on_there():
    agent, b, asked = _agent(NO_ZOOM, ["yes"])
    agent.handle("open chrome and go to github")
    assert asked == ["Chrome isn't installed. Use Safari instead?"]
    snap = b.snapshot()
    assert snap["frontmost"] == "Safari" and any("github" in t["url"] for t in snap["browser"]["tabs"])


def test_a_mac_only_app_has_no_website_to_offer():
    agent, b, asked = _agent(NO_ZOOM, ["yes"])
    r = agent.handle("open xcode")
    assert asked == [] and "isn't installed" not in r.spoken_reply and "Xcode" in r.spoken_reply


def test_an_llm_website_for_a_missing_app_is_asked_first():
    llm = ScriptedPlanner("ollama", plans=[[Action("open_url", {"url": "https://open.spotify.com"}),
                                            Action("done", {"summary": "ok"})]])
    agent, b, asked = _agent(NO_ZOOM, ["no"], planners={"ollama": llm}, mode="ollama")
    agent.handle("put something on in spotify")
    assert asked == ["Spotify isn't installed. Open Spotify's website instead?"]
    assert b.snapshot()["browser"]["tabs"] == []


# -- D2: "go to X" with a browser open loads it in the tab in front ---------------------------------------------------
def test_go_to_reuses_the_tab_so_back_works():
    agent, b, _ = _agent()
    agent.handle("go to github.com")
    agent.handle("go to reddit.com")
    tabs = b.snapshot()["browser"]["tabs"]
    assert len(tabs) == 1 and "reddit" in tabs[0]["url"] and tabs[0]["back"] == ["https://github.com"]
    agent.handle("go back")
    assert "github" in b.snapshot()["browser"]["tabs"][0]["url"]


def test_a_new_tab_when_said():
    agent, b, _ = _agent()
    agent.handle("go to github.com")
    agent.handle("open reddit.com in a new tab")
    assert len(b.snapshot()["browser"]["tabs"]) == 2


def test_the_planners_do_not_see_the_tab_argument():
    spec = next(t for t in planner_schemas() if t["name"] == "open_url")
    assert "tab" not in spec["input_schema"]["properties"] and "tab" in TOOLS["open_url"].params


# -- D3: a spoken question in a text gets its question mark -----------------------------------------------------------
@pytest.mark.parametrize("said, msg", [
    ("text will will you be home", "will you be home?"),
    ("text sam what time is dinner", "what time is dinner?"),
    ("text sara are we still on for tonight", "are we still on for tonight?"),
    ("text sam how about pizza", "how about pizza?"),
    ("text mom when you get home call me", "when you get home call me"),
    ("text dad do the dishes", "do the dishes"),
    ("text alex have fun", "have fun"),
    ("text sam see you at noon.", "see you at noon"),
])
def test_question_mark(said, msg):
    assert parse_message(said)[1] == msg


def test_a_question_answered_to_what_to_say_gets_one_too():
    agent, b, _ = _agent({"contacts": {"Sam Patel": "+15550102"}}, ["are you coming"])
    agent.handle("text sam")
    assert b.snapshot()["messages"]["sent"][-1]["text"] == "are you coming?"


def test_not_a_question():
    assert not is_spoken_question("what a day") and not is_spoken_question("who")


# -- D4 / D10: nothing runs before a read-back is answered; "no" is a real no -----------------------------------------
def _readback_llm():
    return ScriptedPlanner("ollama", plans=[[Action("open_app", {"name": "Safari"}),
                                            Action("click", {"app": "Safari", "path": "x"}),
                                            Action("type_text", {"text": "zz"}), Action("done", {"summary": "ok"})]])


def test_a_no_to_the_readback_runs_nothing_and_says_so():
    agent, b, asked = _agent({}, ["no"], planners={"ollama": _readback_llm()}, mode="ollama")
    r = agent.handle("do the thing with the stuff")
    assert asked and asked[0].endswith("Should I?")
    assert b.snapshot()["frontmost"] != "Safari" and r.spoken_reply == "Okay, I won't do that."


def test_no_answer_to_the_readback_keeps_i_didnt_hear_a_yes():
    agent, b, _ = _agent({}, [], planners={"ollama": _readback_llm()}, mode="ollama")
    r = agent.handle("do the thing with the stuff")
    assert "didn't hear a yes" in r.spoken_reply and b.snapshot()["frontmost"] != "Safari"


def test_the_bench_answers_a_yes_no_question_with_the_scripted_confirmation():
    assert is_yes_no("I'm not sure I got that. I'd open Safari. Should I?")
    assert is_yes_no("Zoom isn't installed. Open Zoom's website instead?")
    assert not is_yes_no("Which one: a or b?") and not is_yes_no("What should I say to Sam?")
    deny = Task.from_dict({"id": "t-deny", "utterance": "open zoom", "setup": {}, "tags": ["recovery"],
                           "confirm": "deny", "check": [{"path": "browser.tabs", "len": 0}]})
    allow = Task.from_dict({"id": "t-allow", "utterance": "open zoom", "setup": {}, "tags": ["recovery"],
                            "check": [{"any": "browser.tabs", "where": {"url": {"icontains": "zoom"}}}]})
    rep = run(sim_agent_factory("rules"), [deny, allow])
    assert rep["passed"] == 2


# -- D5: a reply is a draft until "send" -----------------------------------------------------------------------------
def test_reply_without_send_is_a_draft_and_send_it_sends():
    agent, b, _ = _agent()
    r = agent.handle("reply to bob's lunch email saying sounds good")
    assert b.snapshot()["mail"]["sent"] == [] and r.spoken_reply.endswith("It's open as a draft.")
    agent.handle("send it")
    assert any("sounds good" in m["body"].lower() for m in b.snapshot()["mail"]["sent"])


def test_an_llm_send_on_a_reply_without_send_is_left_out():
    llm = ScriptedPlanner("ollama", plans=[[Action("open_app", {"name": "Mail"}),
                                            Action("click", {"app": "Mail", "path": "Reply"}),
                                            Action("set_field", {"app": "Mail", "path": "Message Body",
                                                                 "value": "sounds good"}),
                                            Action("click", {"app": "Mail", "path": "Send"}),
                                            Action("done", {"summary": "ok"})]])
    agent, b, _ = _agent({}, [], planners={"ollama": llm}, mode="ollama")
    agent.handle("answer that email with sounds good")
    assert b.snapshot()["mail"]["sent"] == []


# -- D6: "email X about Y" asks what to say ---------------------------------------------------------------------------
ALICE = {"contacts": {"Alice Chen": "alice@example.com"}}


def test_email_about_asks_what_to_say():
    agent, b, asked = _agent(ALICE, ["can we meet friday"])
    agent.handle("email alice about the trip")
    assert asked == ["What should I say to Alice Chen?"]
    sent = b.snapshot()["mail"]["sent"][-1]
    assert sent["subject"] == "the trip" and "friday" in sent["body"]


def test_email_about_with_no_answer_writes_nothing():
    agent, b, _ = _agent(ALICE)
    r = agent.handle("email alice about the trip")
    assert b.snapshot()["mail"]["sent"] == [] and b.snapshot()["mail"]["drafts"] == []
    assert r.spoken_reply == "Okay, I didn't email Alice Chen."


# -- D7 (revised): a pronoun is "you" only when it can only be the recipient -------------------------------------------
@pytest.mark.parametrize("said, msg", [
    ("tell sara I saw him at the gym", "I saw him at the gym"), ("tell sara I'll call her", "I'll call her"),
    ("tell john I'll call him later", "I'll call him later"), ("tell mom I'll call her", "I'll call you"),
    ("tell grandma I love her", "I love you"), ("tell dad I saw her yesterday", "I saw her yesterday"),
    ("tell my sister I have her keys", "I have your keys"), ("tell brother I saw her", "I saw her"),
    ("tell sara I think she's right", "I think she's right"), ("text rose saying I love her", "I love her"),
])
def test_reported_speech_pronouns(said, msg):
    set_recorded_genders({})
    assert parse_message(said)[1] == msg


@pytest.mark.parametrize("pronouns, said, msg", [
    ({"Sara Lee": "she/her"}, "tell sara I'll call her", "I'll call you"),
    ({"Sara Lee": "she/her"}, "tell sara I saw him at the gym", "I saw him at the gym"),
    ({"John Park": "he/him"}, "tell john I'll call him later", "I'll call you later"),
    ({"John Park": "he/him"}, "tell john I saw her", "I saw her"),
    ({"Sara Lee": "they/them"}, "tell sara I'll call her", "I'll call her"),
    ({"Sara Lee": "she/her", "Sara Diaz": "he/him"}, "tell sara I'll call her", "I'll call her"),   # which Sara?
])
def test_recorded_pronouns_make_the_recipient_you(pronouns, said, msg):
    set_recorded_genders(pronouns)
    try:
        assert parse_message(said)[1] == msg
    finally:
        set_recorded_genders({})


def test_agent_reads_recorded_pronouns_from_contacts():
    setup = {"contacts": {"Sara Lee": "+15550001"}, "contact_pronouns": {"Sara Lee": "she/her"}}
    agent, b, _ = _agent(setup)
    agent.handle("tell sara I'll call her tonight")
    assert [m["text"] for m in b.snapshot()["messages"]["sent"]] == ["I'll call you tonight"]
    agent, b, _ = _agent({"contacts": {"Sara Lee": "+15550001"}})
    agent.handle("tell sara I'll call her tonight")
    assert [m["text"] for m in b.snapshot()["messages"]["sent"]] == ["I'll call her tonight"]


# -- D8: ">" over an existing file is confirmed ------------------------------------------------------------------------
@pytest.mark.parametrize("said", ["run echo hi > notes.txt", "open a terminal, type echo hi > notes.txt and press return"])
def test_overwrite_confirms(said):
    agent, b, _ = _agent({"files": {"/Users/user/notes.txt": "old"}}, confirm=False)
    agent.handle(said)
    assert b.snapshot()["files"]["/Users/user/notes.txt"] == "old"


def test_a_new_file_is_written_without_asking():
    agent, b, _ = _agent({}, confirm=False)
    agent.handle("run echo hi > fresh.txt")
    assert "hi" in b.snapshot()["files"].get("/Users/user/fresh.txt", "")


# -- D9: replace_in_note and "sorry I meant X, not Y" ----------------------------------------------------------------
def test_sim_replace_in_note():
    b = SimBackend({"notes": [{"title": "todo", "body": "buy milk\ncall mike"}]})
    b.replace_in_note("todo", "call mike", "call mark")
    assert b.notes[0]["body"] == "buy milk\ncall mark"
    b.replace_in_note("todo", "call mark", "")
    assert b.notes[0]["body"] == "buy milk"


@pytest.mark.parametrize("fix", ["sorry I meant mark, not mike", "I meant mark not mike",
                                 "sorry I meant mark instead of mike", "oops, not mike, mark"])
def test_word_fix_in_the_line_just_added(fix):
    assert word_fix(fix) == ("mark", "mike")
    agent, b, _ = _agent({"notes": [{"title": "todo", "body": "buy milk"}]})
    agent.handle("add call mike to my todo note")
    r = agent.handle(fix)
    assert b.snapshot()["notes"][0]["body"] == "buy milk\ncall mark"
    assert r.spoken_reply == 'Changed it to "call mark" in todo.'


def test_replace_in_note_is_not_shown_to_the_planners():
    names = {t["name"] for t in planner_schemas()}
    assert "replace_in_note" not in names and "restore_note" not in names and "replace_in_note" in TOOLS


# -- D11: "Hey Vox" and "Vox" ----------------------------------------------------------------------------------------
@pytest.mark.parametrize("said, rest", [("Hey Vox, open Safari", "open Safari"), ("Heyvox open notes", "open notes"),
                                        ("Vox, mute", "mute"), ("Hay vox open mail", "open mail")])
def test_wake_words(said, rest):
    w = find_wake(said)
    assert w is not None and w.sure and w.rest == rest


def test_hey_and_a_sound_alike_still_needs_a_request():
    assert find_wake("hey box it up") is None and find_wake("hey box open safari").sure is False


# -- D12: undo the last reversible action ------------------------------------------------------------------------------
def test_undo_phrases():
    for s in ("undo that", "oops go back", "undo", "take that back", "whoops, undo it", "oh no put it back"):
        assert is_undo(s), s
    for s in ("go back", "put it back", "undo the zip in downloads"):
        assert not is_undo(s), s


def test_undo_a_switch_keeps_the_app_open():
    agent, b, _ = _agent()
    agent.handle("turn off wifi")
    r = agent.handle("undo that")
    assert r.spoken_reply == "Turned Wi-Fi on." and "System Settings" in b.snapshot()["running"]


def test_oops_go_back_after_go_to():
    agent, b, _ = _agent()
    agent.handle("go to github.com")
    agent.handle("go to reddit.com")
    agent.handle("oops go back")
    assert "github" in b.snapshot()["browser"]["tabs"][0]["url"]


def test_undo_a_deleted_note_restores_it():
    agent, b, _ = _agent({"notes": [{"title": "todo", "body": "milk"}]})
    agent.handle("delete the todo note")
    assert b.snapshot()["notes"] == []
    r = agent.handle("undo that")
    assert b.snapshot()["notes"] == [{"title": "todo", "body": "milk"}] and r.spoken_reply == "Put the todo note back."


def test_undo_a_closed_tab_and_the_volume_and_an_app():
    agent, b, _ = _agent({"tabs": [{"url": "https://example.com"}], "running": ["Safari"], "volume": 50})
    agent.handle("close the tab")
    agent.handle("undo that")
    assert any("example.com" in t["url"] for t in b.snapshot()["browser"]["tabs"])
    agent.handle("set the volume to 20")
    agent.handle("undo that")
    assert b.snapshot()["volume"] == 50
    agent.handle("open spotify")
    agent.handle("undo")
    assert "Spotify" not in b.snapshot()["running"]


def test_a_sent_text_cant_be_undone_and_says_so():
    agent, b, _ = _agent({"contacts": {"Sam Patel": "+15550102"}})
    agent.handle("text sam hi")
    r = agent.handle("undo that")
    assert r.spoken_reply.startswith("Sorry, I can't undo the text to sam") and len(b.snapshot()["messages"]["sent"]) == 1


def test_nothing_to_undo():
    agent, _, _ = _agent()
    assert agent.handle("undo that").spoken_reply == "There's nothing to undo."
