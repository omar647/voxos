from voxos.core.types import Action
from voxos.executors.sim import SimBackend
from voxos.learn.verify import Verifier


def run(b, action, do=True):
    v = Verifier(b, sleep=lambda s: None)
    snap = v.before(action)
    if do:
        {"open_app": lambda: b.open_app(action.args["name"]),
         "quit_app": lambda: b.quit_app(action.args["name"]),
         "set_volume": lambda: b.set_volume(action.args.get("level", b.get_volume() + action.args.get("delta", 0))),
         "set_field": lambda: b.set_value(action.args["app"], action.args["path"], action.args["value"]),
         "click": lambda: b.press(action.args["app"], action.args["path"]),
         "open_url": lambda: b.open_url(action.args["url"])}.get(action.tool, lambda: None)()
    return v.after(action, snap)


def test_open_app_checked_and_alias():
    b = SimBackend()
    assert run(b, Action("open_app", {"name": "chrome"})).ok is True
    c = run(SimBackend(), Action("open_app", {"name": "Safari"}), do=False)
    assert c.ok is False and "not Safari" in c.reason


def test_quit_and_volume():
    b = SimBackend({"running": ["Finder", "Notes"]})
    assert run(b, Action("quit_app", {"name": "Notes"})).ok is True
    b = SimBackend({"volume": 50})
    assert run(b, Action("set_volume", {"delta": -10})).ok is True and b.get_volume() == 40
    assert run(b, Action("set_volume", {"level": 80}), do=False).ok is False


def test_set_field_and_click():
    b = SimBackend({"running": ["Finder"]})
    b.open_app("Mail")
    new = next(n.path for n in b.ui_tree("Mail").walk() if n.label == "New Message")
    assert run(b, Action("click", {"app": "Mail", "path": new})).ok is True
    to = next(n.path for n in b.ui_tree("Mail").walk() if n.label == "To")
    assert run(b, Action("set_field", {"app": "Mail", "path": to, "value": "a@b.com"})).ok is True
    c = run(b, Action("click", {"app": "Mail", "path": to}), do=False)
    assert c.ok is None and "no visible change" in c.reason   # a miss is "can't tell", not a hard failure


def test_url_needs_browser_in_front():
    b = SimBackend()
    assert run(b, Action("open_url", {"url": "https://example.com"})).ok is True


def test_retries_before_failing():
    sleeps = []
    b = SimBackend()
    v = Verifier(b, sleep=sleeps.append, attempts=3)
    a = Action("open_app", {"name": "Notes"})
    assert v.after(a, v.before(a)).ok is False and len(sleeps) == 2


def test_unknown_tools_are_cant_tell():
    assert run(SimBackend(), Action("say", {"text": "hi"})).ok is None
