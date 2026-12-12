"""Worker 29, second batch: a screenshot step that says no screenshot, and ", wait, ... instead" as a correction."""

from voxos.agent.loop import apply_correction
from tests.test_chain3 import run


def test_screenshot_clause_must_say_screenshot():
    # "and open it" is about the screenshot just taken: one screenshot, never two
    steps, _ = run("take a screenshot and open it")
    assert [t for t, _ in steps].count("screenshot") <= 1
    assert run("take a screenshot")[0] == [("screenshot", {})]
    assert run("grab a screenshot of my screen")[0] == [("screenshot", {})]


def test_wait_between_commas_is_a_fix():
    assert apply_correction("open calendar, wait, open notes instead") == "open notes"
    assert apply_correction("quit slack, wait, spotify") == "quit spotify"
    # a pause between steps is not a fix
    assert apply_correction("open safari, wait, then open notes") == "open safari, wait, then open notes"
    assert apply_correction("open calendar, wait a second, open notes") == "open calendar, wait a second, open notes"
    assert run("open calendar, wait, open notes instead")[0] == [("open_app", {"name": "Notes"})]
