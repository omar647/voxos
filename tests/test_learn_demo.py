"""Watch-me mode: record a demonstration on the simulated desktop, replay it on a fresh one, check the result."""

import json

import pytest

from voxos.core.types import Action
from voxos.executors.base import UINode
from voxos.executors.registry import ToolRegistry
from voxos.executors.safety import SafetyPolicy
from voxos.executors.sim import SimBackend
from voxos.learn.demo import (Locator, Recorder, Replayer, Skill, SkillLibrary, find, grounding_examples,
                              is_stop_phrase, locator_for, task_name)


def path_of(tree: UINode, role: str, label: str) -> str:
    return next(n.path for n in tree.walk() if n.role == role and n.label == label)


def demo_send_mail(rec: Recorder, b: SimBackend, to="alice@example.com", subject="status update"):
    """The user, by hand: open Mail, New Message, fill To and Subject, press Send. The recorder sees each event."""
    b.open_app("Mail")
    rec.on_app("Mail")
    t = b.ui_tree("Mail")
    p = path_of(t, "button", "New Message")
    rec.on_press("Mail", t, p)
    b.press("Mail", p)
    for label, value in (("To", to), ("Subject", subject)):
        t = b.ui_tree("Mail")
        p = path_of(t, "text_field", label)
        rec.on_press("Mail", t, p)           # clicking into the field: implied, not recorded
        b.set_value("Mail", p, value)
        rec.on_value("Mail", b.ui_tree("Mail"), p, value)
    t = b.ui_tree("Mail")
    p = path_of(t, "button", "Send")
    rec.on_press("Mail", t, p)
    b.press("Mail", p)


def recorded_skill():
    b = SimBackend({"running": ["Finder"]})
    rec = Recorder("watch me, this is how I send a status update email")
    demo_send_mail(rec, b)
    assert b.snapshot()["mail"]["sent"][0]["to"] == "alice@example.com"
    return rec.stop()


def registry(b, confirm=lambda *a: True):
    return ToolRegistry(b, SafetyPolicy("normal"), confirm=confirm, sleep=lambda s: None)


# ---------------------------------------------------------------------------------------------------- recording
def test_recorder_steps_and_naming():
    s = recorded_skill()
    assert s.name == "send a status update email"
    assert [st.kind for st in s.steps] == ["open_app", "click", "set_field", "set_field", "click"]
    assert s.steps[1].locator.label == "New Message" and s.steps[-1].locator.label == "Send"
    assert [st.value for st in s.steps if st.kind == "set_field"] == ["alice@example.com", "status update"]
    assert s.params == ["to", "subject"]


def test_typing_settles_into_one_step():
    b = SimBackend({"running": ["Finder", "Notes"]})
    b.open_app("Notes")
    b.press("Notes", path_of(b.ui_tree("Notes"), "button", "New Note"))
    rec = Recorder("make a note")
    t = b.ui_tree("Notes")
    field = next(n for n in t.walk() if n.role in ("text_field", "text_area"))
    for partial in ("g", "gro", "groceries"):
        rec.on_value("Notes", t, field.path, partial)
    sets = [s for s in rec.steps if s.kind == "set_field"]
    assert len(sets) == 1 and sets[0].value == "groceries"


def test_privacy_secure_fields_and_excluded_apps():
    tree = UINode("application", "Bank", children=[UINode("window", "Login", path="0", children=[
        UINode("text_field", "Username", path="0/0"), UINode("secure_text_field", "Password", path="0/1"),
        UINode("button", "Sign In", path="0/2")])])
    rec = Recorder("log in", exclude_apps=("Messages",))
    rec.on_value("Bank", tree, "0/1", "hunter2")
    rec.on_press("Bank", tree, "0/1")
    assert rec.dropped["secure_field"] == 2
    assert "hunter2" not in json.dumps(rec.stop().to_dict())
    rec2 = Recorder("text mom")
    rec2.on_app("Messages")
    rec2.on_keys("Messages", "return")
    assert rec2.steps == [] and rec2.dropped["excluded_app"] == 2


def test_recorder_inactive_after_stop_and_capped():
    rec = Recorder("x", max_steps=2)
    for app in ("Safari", "Notes", "Mail"):
        rec.on_app(app)
    assert len(rec.steps) == 2 and rec.dropped["overflow"] == 1
    rec.stop()
    rec.on_app("Finder")
    assert len(rec.steps) == 2


@pytest.mark.parametrize("spoken,name", [
    ("watch me, this is how I export a PDF from Pages", "export a pdf from pages"),
    ("ok so here's how to rename the build folder", "rename the build folder"),
    ("I'll show you how to clear my downloads.", "clear my downloads"),
    ("", "untitled skill"),
])
def test_task_name(spoken, name):
    assert task_name(spoken)[0] == name


@pytest.mark.parametrize("text,stop", [("done", True), ("ok I'm done", True), ("Stop watching.", True),
                                       ("that's it", True), ("open the done folder", False), ("abandon", False)])
def test_stop_phrases(text, stop):
    assert is_stop_phrase(text) is stop


# ---------------------------------------------------------------------------------------------------- locating
def test_locator_survives_layout_shift():
    s = recorded_skill()
    loc = s.steps[1].locator                      # "New Message", recorded at 0/0/1 with only the inbox open
    b = SimBackend({"running": ["Finder"]})
    b.open_app("Mail")
    b.press("Mail", path_of(b.ui_tree("Mail"), "button", "New Message"))   # a compose window now sits in front
    t = b.ui_tree("Mail")
    m = find(t, loc)
    assert m and m.node.label == "New Message" and m.node.path != "0/0/1" and m.node.path == "1/0/1"


def test_locator_tolerates_relabel_but_not_wrong_role():
    t = UINode("application", "App", children=[UINode("window", "Main", path="0", children=[
        UINode("button", "Export to PDF…", path="0/0"), UINode("menu_item", "Export to PDF", path="0/1")])])
    loc = Locator("button", "Export to PDF...", (("window", "Main"),))
    assert find(t, loc).node.path == "0/0"
    assert find(t, Locator("checkbox", "Export to PDF")) is None
    assert find(t, Locator("button", "Delete everything")) is None


def test_nth_disambiguates_twins():
    kids = [UINode("button", "Remove", path=f"0/{i}") for i in range(3)]
    t = UINode("application", "App", children=[UINode("window", "W", path="0", children=kids)])
    loc = locator_for(t, "0/2")
    assert loc.nth == 2 and find(t, loc).node.path == "0/2" and find(t, loc).margin == 0


def test_disabled_controls_rank_lower():
    t = UINode("application", "A", children=[UINode("window", "W", path="0", children=[
        UINode("button", "Save", path="0/0", enabled=False), UINode("button", "Save", path="0/1")])])
    assert find(t, Locator("button", "Save", (("window", "W"),))).node.path == "0/1"


# ---------------------------------------------------------------------------------------------------- replay
def test_replay_reproduces_the_task_on_a_fresh_desktop():
    s = recorded_skill()
    b = SimBackend({"running": ["Finder"]})
    rep = Replayer(registry(b), b, sleep=lambda s: None).run(s)
    assert rep.ok, rep.reason
    sent = b.snapshot()["mail"]["sent"]
    assert len(sent) == 1 and sent[0]["to"] == "alice@example.com" and sent[0]["subject"] == "status update"
    assert s.uses == s.successes == 1


def test_replay_with_new_params():
    s = recorded_skill()
    b = SimBackend({"running": ["Finder"]})
    rep = Replayer(registry(b), b, sleep=lambda s: None).run(s, {"to": "bob@example.com", "subject": "lunch"})
    assert rep.ok and b.snapshot()["mail"]["sent"][0]["to"] == "bob@example.com"


def test_replay_still_goes_through_safety():
    """Pressing Send is outward-facing: when the user declines, replay stops and nothing is sent."""
    s = recorded_skill()
    b = SimBackend({"running": ["Finder"]})
    asked = []
    rep = Replayer(registry(b, confirm=lambda a, r, why: asked.append(a.args) or False), b, sleep=lambda s: None).run(s)
    assert not rep.ok and rep.failed_at == len(s.steps) - 1 and asked
    assert b.snapshot()["mail"]["sent"] == []


def test_replay_fails_loudly_when_control_is_gone():
    s = recorded_skill()
    s.steps[1].locator = Locator("button", "Compose Something Else")
    b = SimBackend({"running": ["Finder"]})
    sleeps = []
    rep = Replayer(registry(b), b, sleep=sleeps.append, retries=2).run(s)
    assert not rep.ok and rep.failed_at == 1 and "could not find" in rep.reason and len(sleeps) == 3
    assert s.successes == 0


# ---------------------------------------------------------------------------------------------------- library + data
def test_library_roundtrip_and_match(tmp_path):
    lib = SkillLibrary(tmp_path)
    s = recorded_skill()
    lib.save(s)
    lib2 = SkillLibrary(tmp_path)
    assert [k.name for k in lib2.all()] == [s.name]
    again = lib2.all()[0]
    assert again.to_dict() == s.to_dict()
    hit = lib2.match("hey can you send a status update email")
    assert hit and hit[0].name == s.name
    assert lib2.match("open spotify and play jazz") is None
    assert lib2.delete(s.name) and SkillLibrary(tmp_path).all() == []


def test_library_ignores_corrupt_files(tmp_path):
    (tmp_path / "bad.json").write_text("{not json")
    (tmp_path / "partial.json").write_text(json.dumps({"name": "x"}))
    assert SkillLibrary(tmp_path).all() == []


def test_grounding_examples_from_demo():
    s = recorded_skill()
    b = SimBackend({"running": ["Finder"]})
    b.open_app("Mail")
    trees = {1: b.ui_tree("Mail")}
    rows = grounding_examples(s, trees)
    assert len(rows) == 1 and rows[0]["target"] == "0/0/1" and "New Message" in rows[0]["tree"]
    assert rows[0]["instruction"].startswith("click 'New Message'")
