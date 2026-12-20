"""Worker 62 (D88 bug fix): "add the line X" wrote "the line X" (a file, a note, or typed where the cursor is).
SimBackend only, rules planner; nothing live."""

from voxos.agent.fileops import line_words
from voxos.agent.rules import note_add_steps
from voxos.eval.benchmark import Task, sim_agent_factory


def run(turns, setup=None, confirm="allow"):
    setup = dict(setup or {})
    task = Task(id="t", turns=list(turns), setup=setup, answers=[], confirm=confirm)
    agent, backend = sim_agent_factory("rules")(task)
    results = [agent.handle(t) for t in turns]
    return results, backend.snapshot()


# -- 3. "the line X" is X ----------------------------------------------------------------------------------------------
def test_line_words():
    assert line_words("the line hello") == "hello"
    assert line_words("a new line saying ship it") == "ship it"
    assert line_words("the lineup") == "the lineup"
    assert line_words("the line") == "the line"


def test_add_the_line_to_a_file_and_a_note():
    setup = {"files": {"~/todo.txt": "a\n"}, "notes": [{"title": "Groceries", "body": "eggs"}]}
    _, s = run(["append the line water plants to todo.txt"], setup)
    assert s["files"]["/Users/user/todo.txt"] == "a\nwater plants\n"
    _, s = run(["add the line oat milk to my groceries note"], setup)
    assert s["notes"][0]["body"].endswith("oat milk") and "line" not in s["notes"][0]["body"]
    assert note_add_steps("add the line rice to my groceries list", None)[0].args["text"] == "rice"


def test_add_the_line_typed_where_the_cursor_is():
    r, _ = run(["open todo.txt", "add the line call the vet"], {"files": {"~/todo.txt": "a\n"}})
    typed = [s.action.args["text"] for s in r[1].steps if s.action.tool == "type_text"]
    assert typed == ["call the vet"]
