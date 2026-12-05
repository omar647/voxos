"""LiveRecorder logic with a fake AX adapter: clicks become control locators, typing becomes one settled value,
password fields and excluded apps leave no trace."""

import json

import pytest

from voxos.learn.demo import Recorder
from voxos.learn.mac_recorder import MOD_FLAGS, ElementInfo, LiveRecorder, chain_tree, combo_name


class El:
    def __init__(self, role, label="", value="", parent=None):
        self.info = ElementInfo(role, label, value)
        self.parent = parent


class FakeAX:
    def __init__(self):
        self.app = El("application", "Pages")
        self.win = El("window", "Untitled", parent=self.app)
        self.bar = El("toolbar", "Toolbar", parent=self.win)
        self.export = El("button", "Export", parent=self.bar)
        self.name = El("text_field", "Name", parent=self.win)
        self.pw = El("secure_text_field", "Password", parent=self.win)
        self.at = {(10, 10): self.export, (20, 20): self.name, (30, 30): self.pw}
        self.focus = None

    def element_at(self, x, y):
        return self.at.get((x, y))

    def focused(self):
        return self.focus

    def parent(self, el):
        return el.parent

    def info(self, el):
        return el.info


def make(app="Pages", exclude=()):
    clock = [0.0]
    ax = FakeAX()
    lr = LiveRecorder(Recorder("watch me, this is how I export a report", exclude_apps=exclude), adapter=ax,
                      frontmost=lambda: app, clock=lambda: clock[0])
    return lr, ax, clock


def test_chain_tree_builds_ancestors():
    ax = FakeAX()
    tree, path = chain_tree(ax, ax.export, "Pages")
    assert path == "0/0/0"
    assert [(n.role, n.label) for n in tree.walk()] == [("application", "Pages"), ("window", "Untitled"),
                                                         ("toolbar", "Toolbar"), ("button", "Export")]


def test_click_records_control_with_ancestors():
    lr, ax, _ = make()
    lr.handle_click(10, 10)
    lr.handle_click(99, 99)   # nothing there
    s = lr.stop()
    assert [st.kind for st in s.steps] == ["open_app", "click"]
    loc = s.steps[1].locator
    assert (loc.role, loc.label, loc.ancestors) == ("button", "Export", (("window", "Untitled"), ("toolbar", "Toolbar")))


def test_typing_is_one_value_read_on_focus_change():
    lr, ax, clock = make()
    ax.focus = ax.name
    for ch in "q3 report":
        lr.handle_key(0, 0, ch)
    ax.name.info = ElementInfo("text_field", "Name", "q3 report")
    lr.handle_click(10, 10)   # clicking elsewhere flushes the field first
    s = lr.stop()
    assert [(st.kind, st.value) for st in s.steps] == [("open_app", ""), ("set_field", "q3 report"), ("click", "")]


def test_idle_flush():
    lr, ax, clock = make()
    ax.focus = ax.name
    lr.handle_key(0, 0, "x")
    ax.name.info = ElementInfo("text_field", "Name", "x")
    clock[0] = 1.0
    lr.tick()
    assert all(s.kind != "set_field" for s in lr.rec.steps)
    clock[0] = 2.0
    lr.tick()
    assert lr.rec.steps[-1].kind == "set_field" and lr.rec.steps[-1].value == "x"


def test_password_never_recorded():
    lr, ax, _ = make()
    ax.focus = ax.pw
    ax.pw.info = ElementInfo("secure_text_field", "Password", "")
    for ch in "hunter2":
        lr.handle_key(0, 0, ch)
    lr.handle_click(30, 30)
    s = lr.stop()
    blob = json.dumps(s.to_dict())
    assert "hunter2" not in blob and "Password" not in blob
    assert lr.rec.dropped["secure_field"] >= 7


def test_shortcuts_are_steps_plain_keys_are_not():
    lr, ax, _ = make()
    lr.handle_key(1, MOD_FLAGS["cmd"], "s")
    lr.handle_key(36, 0, "\r")
    lr.handle_key(0, 0, "a")   # no focused element: ignored
    s = lr.stop()
    assert [st.value for st in s.steps if st.kind == "keys"] == ["cmd+s", "return"]


def test_excluded_app_records_nothing():
    lr, ax, _ = make(app="Messages", exclude=("Messages",))
    lr.handle_click(10, 10)
    lr.handle_key(1, MOD_FLAGS["cmd"], "s")
    assert lr.stop().steps == []


@pytest.mark.parametrize("code,flags,char,out", [
    (1, MOD_FLAGS["cmd"], "S", "cmd+s"),
    (1, MOD_FLAGS["cmd"] | MOD_FLAGS["shift"], "S", "cmd+shift+s"),
    (36, 0, "", "return"),
    (48, MOD_FLAGS["shift"], "", "shift+tab"),
    (0, 0, "a", None),
    (0, MOD_FLAGS["shift"], "A", None),
])
def test_combo_name(code, flags, char, out):
    assert combo_name(code, flags, char) == out


@pytest.mark.mac
def test_real_adapter_reads_focused_element():
    from voxos.learn.mac_recorder import AXAdapter
    ax = AXAdapter()
    el = ax.focused()
    if el is not None:
        assert isinstance(ax.info(el).role, str)
