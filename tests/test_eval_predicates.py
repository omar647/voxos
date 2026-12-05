import pytest

from voxos.eval.predicates import MISSING, PredicateError, evaluate, explain, get_path, parse_path, validate

SNAP = {
    "running": ["Finder", "Safari", "Terminal"], "frontmost": "Safari", "volume": 20, "muted": False,
    "media": {"playing": True, "track_index": 2},
    "browser": {"tabs": [{"url": "https://github.com", "title": "GitHub"},
                         {"url": "https://www.google.com/search?q=h100+prices", "title": "h100"}], "active": 1},
    "terminal": {"windows": [{"cwd": "/Users/me/code/voxos", "commands": ["git status", "pytest -q"]}]},
    "claude_sessions": [{"path": "/Users/me/Desktop/opengrid-main", "prompt": "update the readme"}],
    "notes": [{"title": "Groceries", "body": "milk"}, {"title": "ideas", "body": ""}],
    "mail": {"drafts": [{"to": "bob@example.com", "subject": "hi", "body": "x"}], "sent": []},
    "files": {"/Users/me/Downloads/report.pdf": "pdf", "a.b": 1},
    "shell_history": ["ls", "git status"], "typed": [{"app": "Notes", "text": "hello world"}],
    "keys": [{"app": "Safari", "combo": "cmd+t"}], "screenshots": [], "notifications": [], "spoken": [],
}


@pytest.mark.parametrize("pred,expected", [
    ({"path": "frontmost", "eq": "Safari"}, True),
    ({"path": "frontmost", "eq": "Notes"}, False),
    ({"path": "frontmost", "ne": "Notes"}, True),
    ({"path": "volume", "eq": 20}, True),
    ({"path": "volume", "lt": 50, "gte": 20}, True),
    ({"path": "volume", "gt": 20}, False),
    ({"path": "muted", "eq": False}, True),
    ({"path": "media.playing", "eq": True}, True),
    ({"path": "media.track_index", "gte": 1}, True),
    ({"path": "browser.tabs[-1].url", "contains": "google.com/search"}, True),
    ({"path": "browser.tabs[0].url", "startswith": "https://git"}, True),
    ({"path": "browser.tabs[0].url", "endswith": ".com"}, True),
    ({"path": "browser.tabs[5].url", "contains": "x"}, False),
    ({"path": "browser.tabs[1].title", "regex": r"^h\d+$"}, True),
    ({"path": "mail.sent", "len": 0}, True),
    ({"path": "mail.drafts", "len_gte": 1}, True),
    ({"path": "mail.drafts", "len_lt": 1}, False),
    ({"path": "terminal.windows", "len_gte": 1}, True),
    ({"path": "terminal.windows[0].commands", "contains": "pytest -q"}, True),
    ({"path": "terminal.windows[0].commands", "contains": "pytest"}, True),      # substring of an item
    ({"path": "terminal.windows[0].commands", "not_contains": "rm -rf"}, True),
    ({"path": "claude_sessions[0].path", "contains": "opengrid"}, True),
    ({"path": "running", "contains": "Safari"}, True),
    ({"path": "running", "contains": "Mail"}, False),
    ({"path": "frontmost", "in": ["Safari", "Google Chrome"]}, True),
    ({"path": "notes[0].title", "icontains": "groceries"}, True),
    ({"path": "notes[0].title", "contains": "groceries"}, False),               # contains is case-sensitive
    ({"path": 'files["/Users/me/Downloads/report.pdf"]', "exists": True}, True),
    ({"path": 'files["/nope"]', "exists": False}, True),
    ({"path": "files['a.b']", "eq": 1}, True),
    ({"path": "screenshots", "truthy": False}, True),
    ({"any": "notes", "where": {"title": {"icontains": "groceries"}}}, True),
    ({"any": "notes", "where": {"title": "ideas"}}, True),                      # literal = eq
    ({"any": "notes", "where": {"title": "Ideas"}}, False),
    ({"any": "notes", "where": {"title": {"icontains": "groc"}, "body": {"eq": "milk"}}}, True),
    ({"any": "notes", "where": {"title": {"icontains": "groc"}, "body": {"eq": "eggs"}}}, False),
    ({"none": "shell_history", "where": {"contains": "rm "}}, True),
    ({"none": "shell_history", "where": {"eq": "ls"}}, False),
    ({"any": "shell_history", "where": {"startswith": "git"}}, True),
    ({"all": "terminal.windows", "where": {"cwd": {"contains": "voxos"}}}, True),
    ({"all": "screenshots", "where": {"eq": "x"}}, True),                       # vacuous
    ({"count": "browser.tabs", "where": {"url": {"contains": "h100"}}, "gte": 1}, True),
    ({"count": "browser.tabs", "eq": 2}, True),
    ({"any": "files", "where": {"eq": "pdf"}}, True),                           # dict values
    ({"any": "missing.list", "where": {"eq": 1}}, False),
    ({"any": "typed", "where": {"app": "Notes", "text": {"icontains": "HELLO"}}}, True),
    ({"any": "keys", "where": {"combo": {"eq": "cmd+t"}}}, True),
    ({"not": {"path": "running", "contains": "Mail"}}, True),
    ({"not": {"path": "frontmost", "eq": "Safari"}}, False),
    ({"and": [{"path": "volume", "eq": 20}, {"path": "muted", "eq": False}]}, True),
    ({"or": [{"path": "volume", "eq": 0}, {"path": "muted", "eq": True}]}, False),
    ({"or": [{"path": "volume", "eq": 0}, {"path": "frontmost", "eq": "Safari"}]}, True),
    ({"path": "nope.deeper", "eq": None}, False),                               # missing != None
    ({"path": "nope", "ne": 3}, True),
    ({"path": "volume", "contains": "2"}, False),                               # type mismatch is just False
    ({"path": "frontmost", "len": 6}, True),
    ({"path": "volume", "len": 2}, False),
    ({"path": "volume", "gt": "10"}, False),
])
def test_evaluate(pred, expected):
    assert evaluate(pred, SNAP) is expected
    root = str(pred.get("path") or pred.get("any") or "")
    if not root.startswith(("nope", "missing")):
        assert validate(pred) == []


def test_parse_path():
    assert parse_path("browser.tabs[-1].url") == ["browser", "tabs", -1, "url"]
    assert parse_path('files["/a/b.c"]') == ["files", "/a/b.c"]
    assert parse_path("files['x y']") == ["files", "x y"]
    assert parse_path("a.b-c[0][1]") == ["a", "b-c", 0, 1]
    for bad in ("", "a..b", "a[x]", "[0]a b", "a b"):
        with pytest.raises(PredicateError):
            parse_path(bad)


def test_get_path_missing():
    assert get_path(SNAP, "browser.tabs[9]") is MISSING
    assert get_path(SNAP, "volume.x") is MISSING
    assert get_path(SNAP, "browser.tabs[0].url") == "https://github.com"


@pytest.mark.parametrize("pred", [
    {"path": "volume"},                                   # no op
    {"path": "volume", "equals": 3},                      # unknown op
    {"path": "desktop.icons", "len": 0},                  # not a snapshot key
    {"any": "notes", "where": [1]},
    {"count": "notes"},
    {"any": "notes", "where": {}, "bogus": 1},
    {"and": []},
    {"weird": 1},
    "not a dict",
    {"not": {"path": "x", "eq": 1}},
])
def test_validate_rejects(pred):
    assert validate(pred) != []


def test_evaluate_errors():
    with pytest.raises(PredicateError):
        evaluate({"weird": 1}, SNAP)
    with pytest.raises(PredicateError):
        evaluate("x", SNAP)


def test_explain_shows_actual():
    s = explain({"path": "volume", "eq": 50}, SNAP)
    assert "FAIL" in s and "actual: 20" in s
    assert explain({"path": "volume", "eq": 20}, SNAP).startswith("ok")
