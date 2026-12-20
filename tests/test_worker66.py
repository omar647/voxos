"""Worker 66: bugs in existing rules worker 64 found in blind7 (D88 bug fixes, D111). Each test uses its own words,
not the benchmark's."""

import pytest

from voxos.agent.conditional import condition_said
from voxos.agent.loop import Agent
from voxos.agent.mail import new_email_steps
from voxos.agent.rules import RulePlanner
from voxos.agent.terminal import known_folder
from voxos.agent.testing import ScriptedPlanner, clause, rr
from voxos.core.context import Context
from voxos.core.types import Action

CONTACTS = {"Ravi Shah": "+15550407", "Owen Price": "+15550411", "Mom": "+15550401",
            "Ingrid Larsen": "ingrid.larsen@example.com", "Ruth Adler": "ruth.adler@example.com",
            "Yuki Tanaka": "yuki.tanaka@example.com", "Theo Grant": "+15550416"}


def _run(setup, *turns, mode="rules", planners=None):
    from voxos.eval.benchmark import Task, sim_agent_factory
    task = Task(id="t", turns=list(turns), setup=setup, answers=[], confirm="allow")
    agent, backend = sim_agent_factory(mode, planners=planners)(task)
    results = [agent.handle(t) for t in turns]
    return results, backend.snapshot()


# -- (1) a note, then "text X about it": the note's words are the message ----------------------------------------------
@pytest.mark.parametrize("said,who,words", [
    ("write down that the dentist moved to friday and text ravi about it", "Ravi", "dentist moved to friday"),
    ("make a note saying the boiler is fixed, then message owen about it too", "Owen", "boiler is fixed"),
    ("jot down that the vet is at noon and tell mom about it", "Mom", "vet is at noon"),
])
def test_text_about_the_note_just_made(said, who, words):
    _, snap = _run({"contacts": CONTACTS}, said)
    sent = snap["messages"]["sent"]
    assert len(sent) == 1 and who in sent[0]["to"] and words in sent[0]["text"]
    assert "about it" not in sent[0]["text"]
    assert any(words in (n["body"] or "") for n in snap["notes"])


# -- (2) a note whose router title is only "to": the words after it are the note --------------------------------------
@pytest.mark.parametrize("word", ["to", "about", "for"])
def test_note_title_that_is_only_a_joining_word(word):
    text = f"make a note {word} water the ferns"
    plan = RulePlanner().plan(text, rr(text, clause(text, "create_note", 0.95, title=word)), Context())
    (a,) = plan.actions
    assert a.tool == "create_note" and a.args["body"] == "water the ferns" and a.args["title"] != word


def test_note_with_a_real_title_unchanged():
    text = "make a note called groceries"
    plan = RulePlanner().plan(text, rr(text, clause(text, "create_note", 0.95, title="groceries")), Context())
    assert plan.actions[0].args["title"] == "groceries"


# -- (3) an email to two or three people: every name is a recipient, none is the body ----------------------------------
def _addr(name):
    n = name.strip().lower()
    hits = [c for c in CONTACTS if c.lower() == n or n in c.lower().split()]
    return hits[0] if len(hits) == 1 else None


@pytest.mark.parametrize("said,to,body", [
    ("email ingrid and ruth saying the slides are up", "Ingrid Larsen, Ruth Adler", "The slides are up"),
    ("email yuki, ingrid and ruth that the offsite is cancelled", "Yuki Tanaka, Ingrid Larsen, Ruth Adler",
     "The offsite is cancelled"),
    ("email ruth adler and yuki tanaka that the lease is signed", "Ruth Adler, Yuki Tanaka", "The lease is signed"),
    # "and" before a verb is the body's, not a name
    ("email ruth and tell her the lease is signed", "Ruth Adler", "The lease is signed"),
])
def test_email_to_several_people(said, to, body):
    steps = new_email_steps(said, _addr)
    got = {a.args["path"]: a.args["value"] for a in steps if a.tool == "set_field"}
    assert got["To"] == to and got["Message Body"] == body


def test_email_to_two_people_end_to_end():
    _, snap = _run({"contacts": CONTACTS}, "email ingrid and yuki that the train is late")
    (m,) = snap["mail"]["sent"]
    assert "Ingrid" in m["to"] and "Yuki" in m["to"] and m["body"] == "The train is late"


def test_email_to_two_where_one_has_no_address_sends_nothing_unasked():
    # Theo has only a phone number: Mail can't reach him, and no address was given when asked
    _, snap = _run({"contacts": CONTACTS}, "email ruth and theo that the lease is signed")
    assert snap["mail"]["sent"] == []


# -- (4) a condition VoxOS can't check: nothing of the request is done unconditionally ---------------------------------
@pytest.mark.parametrize("said,cond", [
    ("launch music and if it's too loud turn it down to twenty", "it's too loud"),
    ("turn the volume up if it's really quiet", "it's really quiet"),
    ("open safari, then if it is raining open the weather", "it is raining"),
    ("mute the sound unless someone is on a call", "someone is on a call"),
])
def test_condition_said(said, cond):
    assert condition_said(said) == cond


@pytest.mark.parametrize("said", [
    "open notes if you can",
    "could you, if it isn't too much bother, lock the screen",
    "open the calendar if it's no trouble",
    "text ravi that if it rains we stay in",
    "ask mom if she is home",
    "check if spotify is running",
    "search for what to do if the power goes out",
    "make a note: if it rains bring the umbrella",
    "set the volume to 30",
])
def test_not_a_condition(said):
    assert condition_said(said) is None


def test_rules_do_nothing_of_an_unchecked_condition():
    (r,), snap = _run({"volume": 15}, "launch music and if it's too loud turn it down to twenty")
    assert not r.steps and snap["volume"] == 15 and "Music" not in snap["running"]
    assert "can't check whether it's too loud" in r.spoken_reply


def test_unchecked_condition_goes_to_the_llm_planner_not_the_rules():
    llm = ScriptedPlanner("ollama", plans=[[Action("open_app", {"name": "Music"}), Action("done", {"summary": "ok"})]])
    (r,), snap = _run({"volume": 15}, "launch music and if it's too loud turn it down to twenty", mode="auto",
                      planners={"ollama": llm})
    assert llm.plan_calls and all(p.source != "rules" for p in r.plans)
    assert snap["volume"] == 15


def test_checkable_condition_still_checked():
    (r,), snap = _run({"volume": 15}, "if the volume is under 25 set it to 40")
    assert snap["volume"] == 40


def test_polite_if_still_done_by_the_rules():
    (r,), snap = _run({}, "open notes if you can")
    assert "Notes" in snap["running"]


def test_flag_does_not_outlive_its_turn():
    from voxos.eval.benchmark import Task, sim_agent_factory
    task = Task(id="t", turns=[], setup={"volume": 15}, answers=[], confirm="allow")
    agent, backend = sim_agent_factory("rules")(task)
    agent.handle("open music and if it's dark turn it up")
    agent.handle("open notes")
    assert "Notes" in backend.snapshot()["running"]


# -- (5) a folder said by the first word of its name is not dropped ----------------------------------------------------
def test_folder_by_first_word_of_its_name():
    fs = ["/u/code/atlas-web", "/u/code/atlas-web/atlas-docs", "/u/code/zephyr"]
    assert known_folder("atlas", fs) == "/u/code/atlas-web"
    assert known_folder("my atlas folder", fs) == "/u/code/atlas-web"
    # two unrelated folders start with it: not guessed
    assert known_folder("atlas", ["/u/code/atlas-web", "/u/work/atlas-api"]) is None
    # never a part in the middle, nor a short word
    assert known_folder("web", fs) is None
    assert known_folder("a terminal", fs) is None


@pytest.mark.parametrize("said,cmd", [
    ("start a terminal inside opengrid", None),
    ("run git log in opengrid", "git log"),
    ("in opengrid, run ls", "ls"),
])
def test_opengrid_by_first_word(said, cmd):
    (r,), snap = _run({}, said)
    acts = [a for p in r.plans for a in p.actions if a.tool in ("new_terminal", "run_shell")]
    assert acts and acts[0].args.get("cwd") == "/Users/user/Desktop/opengrid-main"
    if cmd:
        assert acts[0].args.get("command") == cmd
