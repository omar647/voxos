"""References, round 5: follow-ups about what was just listed, read or open: "how many were there", "what was the
second one", "who sent that", "read it again", "copy that", "save that as a note", "text it to sam", "search for it
on youtube", "open the folder it's in", "close the other tabs" / "everything except youtube", and the inbox listed
("check my email") then "open the second one" / "who's the first one from"."""

import pytest

from voxos import cli
from voxos.eval.benchmark import Task, sim_agent_factory

FACTORY = sim_agent_factory("rules", router=cli.make_router(), planners={})
DL = {"files": {"/Users/user/Downloads/notes.txt": "n", "/Users/user/Downloads/photo.jpg": "p",
                "/Users/user/Downloads/tax_2025.pdf": "t"}}
C = {"contacts": {"Sam Lee": "+15550106"}}


def _run(turns, setup=None):
    agent, b = FACTORY(Task.from_dict({"id": "t", "turns": turns, "setup": setup or {}}))
    replies = [agent.handle(t).spoken_reply for t in turns]
    return b.snapshot(), replies


def test_about_the_list():
    _, replies = _run(["what's in my downloads", "how many were there", "what was the second one"], DL)
    assert replies[1] == "There were 3." and "photo.jpg" in replies[2]


def test_how_many_needs_a_list_just_made():
    _, replies = _run(["what's in my downloads", "open safari", "how many were there"], DL)
    assert "3" not in (replies[2] or "")


def test_about_what_was_read():
    snap, replies = _run(["read me bob's email", "who sent that", "read it again", "copy that"])
    assert "bob@example.com" in replies[1] and "noon" in replies[2] and "noon" in snap["clipboard"]


def test_save_and_text_what_was_read():
    snap, _ = _run(["read me bob's email", "save that as a note", "text it to sam"], C)
    assert any("noon" in n["body"] and n["title"] == "Lunch?" for n in snap["notes"])
    assert any("Sam" in m["to"] and "noon" in m["text"] for m in snap["messages"]["sent"])


def test_search_for_it_elsewhere():
    snap, _ = _run(["search for sourdough starter", "search for it on youtube"])
    assert any("youtube.com" in t["url"] and "sourdough" in t["url"] for t in snap["browser"]["tabs"])


def test_the_folder_it_is_in():
    snap, _ = _run(["create a file called a.txt on my desktop", "open the folder it's in"])
    assert snap["frontmost"] == "Finder"


@pytest.mark.parametrize("said, kept", [("close the other tabs", "wikipedia"),
                                        ("close everything except youtube", "youtube")])
def test_close_the_other_tabs(said, kept):
    snap, _ = _run(["open github.com", "open youtube.com", "open wikipedia.org", said])
    assert [kept in t["url"] for t in snap["browser"]["tabs"]] == [True]


def test_the_inbox_then_one_of_it():
    _, replies = _run(["check my email", "who's the first one from", "open the second one"])
    assert replies[0].startswith("You have 3 emails") and "alice" in replies[1] and "merged" in replies[2]


def test_the_second_one_after_something_else_is_not_an_email():
    snap, replies = _run(["check my email", "open safari", "open the second one"])
    assert "merged" not in (replies[2] or "")
