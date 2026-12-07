"""'put bob@example.com in the to field': fields are named by their labels, for the rules and the LLM alike."""

import pytest

from voxos import cli
from voxos.agent.literal import field_steps
from voxos.core.types import Action
from voxos.eval.benchmark import sim_setup

APPS = ["Mail", "Safari", "Notes", "Finder"]


@pytest.mark.parametrize("said,want", [
    ("in mail click new message and put bob@example.com in the to field",
     [("open_app", {"name": "Mail"}), ("click_text", {"target": "new message", "app": "Mail"}), ("wait", {"seconds": 1.0}),
      ("set_field", {"app": "Mail", "path": "to", "value": "bob@example.com"})]),
    ("type quarterly report in the subject field", [("set_field", {"app": "Mail", "path": "subject",
                                                                   "value": "quarterly report"})]),
    ("fill in the subject box with lunch on friday", [("set_field", {"app": "Mail", "path": "subject",
                                                                     "value": "lunch on friday"})]),
    ("set the to field to sara@example.com in mail", [("open_app", {"name": "Mail"}),
                                                      ("set_field", {"app": "Mail", "path": "to",
                                                                     "value": "sara@example.com"})]),
])
def test_field_steps(said, want):
    got = field_steps(said, APPS, "Mail")
    assert [(a.tool, a.args) for a in got] == want


@pytest.mark.parametrize("said", ["type hello in notes", "put the kettle on", "in zoom put hi in the chat box",
                                  "open notes and type groceries"])
def test_not_field_steps(said):
    assert field_steps(said, APPS, "Mail") is None


def test_set_field_and_click_take_labels():
    b = cli.make_backend("sim", sim_setup({"running": ["Finder", "Mail"], "frontmost": "Mail"}))
    reg = cli.make_registry(b, "normal", confirm=lambda *a, **k: True)
    assert reg.execute(Action("click", {"app": "Mail", "path": "New Message"})).ok
    assert reg.execute(Action("set_field", {"app": "Mail", "path": "the to field", "value": "bob@example.com"})).ok
    miss = reg.execute(Action("set_field", {"app": "Mail", "path": "cc", "value": "x"}))
    assert not miss.ok and "'To'" in miss.error                      # says which fields there are
    assert b.snapshot()["mail"]["drafts"][-1]["to"] == "bob@example.com"


def test_a_send_button_named_by_label_is_still_confirmed():
    b = cli.make_backend("sim", sim_setup({"running": ["Finder", "Mail"], "frontmost": "Mail"}))
    asked = []
    reg = cli.make_registry(b, "normal", confirm=lambda a, *r, **k: asked.append(a) or False)
    reg.execute(Action("click", {"app": "Mail", "path": "New Message"}))
    st = reg.execute(Action("click", {"app": "Mail", "path": "Send"}))
    assert asked and st.skipped and b.snapshot()["mail"]["sent"] == []


def test_a_label_on_a_selected_row_and_a_control_means_the_control():
    """System Settings: 'Wi-Fi' is the sidebar row (selected once the pane is open) and the switch in the pane."""
    b = cli.make_backend("sim", sim_setup({"running": ["Finder", "System Settings"], "frontmost": "System Settings"}))
    reg = cli.make_registry(b, "normal", confirm=lambda *a, **k: True)
    assert reg.execute(Action("click", {"app": "System Settings", "path": "Wi-Fi"})).ok      # the pane
    assert reg.execute(Action("click", {"app": "System Settings", "path": "Wi-Fi"})).ok      # the switch
    assert b.snapshot()["settings"]["wifi"] is False
