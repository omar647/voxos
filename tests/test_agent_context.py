import pytest

from voxos.core.context import Context, is_reference
from voxos.core.types import Action, Plan, StepResult, Transcript, TurnResult


def turn(text, *actions, ok=True, outputs=None):
    outputs = outputs or {}
    steps = [StepResult(a, ok, output=outputs.get(a.tool)) for a in actions]
    return TurnResult(Transcript(text), None, [Plan(list(actions), "rules", text)], steps, "", ok)


def ctx_with(*turns):
    c = Context(known_folders=["/Users/me/code/voxos"])
    for t in turns:
        c.update(t)
    return c


A = Action


@pytest.fixture
def ctx():
    return ctx_with(
        turn("open safari", A("open_app", {"name": "Safari"})),
        turn("go to github", A("open_url", {"url": "https://github.com"})),
        turn("open terminal in voxos", A("new_terminal", {"cwd": "/Users/me/code/voxos"})),
        turn("make a note called ideas", A("create_note", {"title": "ideas"})),
    )


@pytest.mark.parametrize("phrase,kind,expected", [
    ("it", None, "ideas"),                    # most recent referable entity: the note
    ("that", None, "ideas"),
    ("it", "app", "Notes"),
    ("that app", None, "Notes"),
    ("this app", None, "Notes"),
    ("the app", None, "Notes"),
    ("the other app", None, "Terminal"),
    ("the other one", "app", "Terminal"),
    ("the previous app", None, "Terminal"),
    ("the same folder", None, "/Users/me/code/voxos"),
    ("that folder", None, "/Users/me/code/voxos"),
    ("in the same folder", None, "/Users/me/code/voxos"),
    ("there", None, "/Users/me/code/voxos"),
    ("here", None, "/Users/me/code/voxos"),
    ("that project", None, "/Users/me/code/voxos"),
    ("that link", None, "https://github.com"),
    ("that page", None, "https://github.com"),
    ("the site", None, "https://github.com"),
    ("that note", None, "ideas"),
    ("in it", "note", "ideas"),
    ("that terminal", None, "/Users/me/code/voxos"),
    ("Notes", None, None),                    # a name, not a reference
    ("the opengrid folder", None, None),
    ("", None, None),
])
def test_resolve_table(ctx, phrase, kind, expected):
    assert ctx.resolve(phrase, kind=kind) == expected


def test_other_one_without_kind_uses_kind_of_latest():
    c = ctx_with(turn("a", A("open_app", {"name": "Safari"})), turn("b", A("open_app", {"name": "Notes"})))
    assert c.resolve("the other one") == "Safari"
    assert c.resolve("it") == "Notes"


def test_repush_moves_to_top():
    c = ctx_with(turn("a", A("open_app", {"name": "Safari"})), turn("b", A("open_app", {"name": "Notes"})),
                 turn("c", A("open_app", {"name": "Safari"})))
    assert c.last_app == "Safari"
    assert c.resolve("the other app") == "Notes"
    assert c.recent("app") == ["Safari", "Notes"]


def test_again_and_replay():
    c = ctx_with(turn("search for h100 prices", A("web_search", {"query": "h100 prices"})))
    assert c.is_repeat("do that again") and c.is_repeat("again") and c.is_repeat("one more time")
    assert not c.is_repeat("open safari again tomorrow")
    assert c.resolve("again") == "search for h100 prices"
    r = c.replay_actions()
    assert [(a.tool, a.args) for a in r] == [("web_search", {"query": "h100 prices"})]
    assert r[0].id != c.last_actions[0].id
    # a repeat turn does not overwrite what "again" means
    c.update(turn("do that again", A("web_search", {"query": "h100 prices"})))
    assert c.last_utterance == "search for h100 prices"


def test_failed_turn_not_replayed_and_failed_steps_not_learned():
    c = ctx_with(turn("open safari", A("open_app", {"name": "Safari"})))
    c.update(turn("open zoom", A("open_app", {"name": "zoom.us"}), ok=False))
    assert c.last_app == "Safari"
    assert c.last_actions[0].args == {"name": "Safari"}
    assert c.history[-1].success is False


def test_start_claude_sets_folder_terminal_and_app():
    c = ctx_with(turn("x", A("start_claude", {"path": "/p/opengrid", "prompt": "hi"})))
    assert c.last_folder == "/p/opengrid" and c.last_terminal == "/p/opengrid" and c.last_app == "Terminal"


def test_find_files_output_sets_file_and_folder():
    c = ctx_with(turn("find resume", A("find_files", {"query": "resume"}),
                      outputs={"find_files": ["/Users/me/Documents/resume.pdf", "/x/y"]}))
    assert c.last_file == "/Users/me/Documents/resume.pdf"
    assert c.resolve("that file") == "/Users/me/Documents/resume.pdf"
    assert c.resolve("the same folder") == "/Users/me/Documents"


def test_quit_clears_frontmost():
    c = ctx_with(turn("a", A("open_app", {"name": "Safari"})), turn("b", A("quit_app", {"name": "Safari"})))
    assert c.frontmost is None


def test_skipped_steps_ignored():
    c = Context()
    a = A("open_app", {"name": "Safari"})
    c.update(TurnResult(Transcript("x"), None, [], [StepResult(a, False, skipped=True)], "", False))
    assert c.last_app is None


def test_summary_compact_and_informative(ctx):
    s = ctx.summary()
    assert "Notes" in s and "github.com" in s and "/Users/me/code/voxos" in s and "ideas" in s
    assert "Recent turns" in s and "make a note called ideas" in s
    assert len(ctx.summary(max_chars=120)) <= 120
    assert Context().summary() == "No prior context."


def test_fork_is_independent(ctx):
    f = ctx.fork()
    f.push("app", "Mail")
    assert f.last_app == "Mail" and ctx.last_app == "Notes"


def test_entity_cap():
    c = Context(max_entities=5)
    for i in range(20):
        c.push("app", f"App{i}")
    assert len(c.entities) == 5 and c.last_app == "App19"


def test_is_reference():
    for p in ("it", "that one", "the other one", "there", "the same folder", "that app", "do that again"):
        assert is_reference(p), p
    for p in ("Safari", "opengrid", "my opengrid folder", "notes", None, ""):
        assert not is_reference(p), p


def test_folder_falls_back_to_terminal_cwd():
    c = Context()
    c.push("terminal", "/tmp/work")
    assert c.resolve("there") == "/tmp/work"


def test_last_files_found_are_listed_in_order():
    from voxos.core.context import Context
    from voxos.core.types import Action
    c = Context()
    c.observe(Action("find_files", {"query": "chapter"}), True, ["/u/thesis/chapter1.md", "/u/thesis/chapter2.md"])
    assert "Last files found (in order): 1. /u/thesis/chapter1.md; 2. /u/thesis/chapter2.md" in c.summary()
    c.observe(Action("run_shell", {"command": "ls /u/docs"}), True, {"exit_code": 0, "stdout": "a.pdf\nb.pdf\n"})
    assert c.last_list == ["/u/docs/a.pdf", "/u/docs/b.pdf"]
    c.observe(Action("run_shell", {"command": "ls", "cwd": "/u/x"}), True, {"exit_code": 0, "stdout": "z.txt\n"})
    assert c.last_list == ["/u/x/z.txt"]
    c.observe(Action("run_shell", {"command": "cat a.txt"}), True, {"exit_code": 0, "stdout": "hello\n"})
    assert c.last_list == ["/u/x/z.txt"]                      # only listings count
