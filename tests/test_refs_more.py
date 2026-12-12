"""References, round 4: search results by place, tabs by side, a page / search / note had before, a listed file by
its kind or a word of its name, "do that again for X", "and in website too", an email by its sender, and questions
about what was just read or sent."""

import pytest

from voxos import cli
from voxos.eval.benchmark import Task, sim_agent_factory
from voxos.executors.tabs import tab_index, tab_position

ROUTER = cli.make_router()
DL = {"/Users/user/Downloads/notes.txt": "n", "/Users/user/Downloads/photo.jpg": "p",
      "/Users/user/Downloads/tax_2025.pdf": "t"}


FACTORY = sim_agent_factory("rules", router=ROUTER, planners={})


def _run(turns, setup=None):
    agent, b = FACTORY(Task.from_dict({"id": "t", "turns": turns, "setup": setup or {}}))
    replies = [agent.handle(t).spoken_reply for t in turns]
    return b.snapshot(), replies


def test_side_and_middle_positions():
    assert tab_position("the one on the left") == "1" and tab_position("right") == "-1"
    assert tab_index("middle", 3, 0) == 1
    with pytest.raises(Exception):
        tab_index("middle", 2, 0)


@pytest.mark.parametrize("said, gone, kept", [("close the one on the left", "github", "youtube"),
                                              ("close the right one", "youtube", "github")])
def test_tab_by_side(said, gone, kept):
    snap, _ = _run(["open github.com and youtube.com", said])
    urls = " ".join(t["url"] for t in snap["browser"]["tabs"])
    assert gone not in urls and kept in urls


@pytest.mark.parametrize("said, want", [("click the first link", "wikipedia.org/wiki/sourdough"),
                                        ("open the last result", "news.google.com")])
def test_search_result_by_place(said, want):
    snap, _ = _run(["search for sourdough", said])
    assert any(want in t["url"].lower() for t in snap["browser"]["tabs"])


def test_top_result_in_a_new_tab_keeps_the_results():
    snap, _ = _run(["search for pasta", "open the top result in a new tab"])
    urls = [t["url"] for t in snap["browser"]["tabs"]]
    assert len(urls) >= 2 and any("google.com/search" in u for u in urls) and any("wikipedia" in u for u in urls)


def test_back_to_the_first_page_and_note():
    snap, _ = _run(["open github.com", "open youtube.com", "go back to that first page"])
    assert "github" in snap["browser"]["tabs"][snap["browser"]["active"]]["url"]
    snap, _ = _run(["make a note called ideas", "open safari", "go back to that note"])
    assert snap["frontmost"] == "Notes"


@pytest.mark.parametrize("said, opened", [("open the one with tax in the name", "tax_2025.pdf"),
                                          ("open the photo", "photo.jpg"), ("open the bottom one", "tax_2025.pdf")])
def test_listed_file_by_kind_word_or_place(said, opened):
    snap, _ = _run(["what's in my downloads", said], {"files": DL})
    assert len(snap["opened"]) == 1 and snap["opened"][0].endswith(opened)


def test_delete_the_pdf_of_a_listing():
    snap, _ = _run(["what's in my downloads", "delete the pdf"], {"files": DL})
    assert "/Users/user/Downloads/tax_2025.pdf" not in snap["files"]
    assert "/Users/user/Downloads/photo.jpg" in snap["files"]


def test_again_for_another_switch_and_volume_back():
    snap, _ = _run(["turn off wifi", "do that again for bluetooth"])
    assert snap["settings"]["bluetooth"] is False
    snap, replies = _run(["set the volume to 20", "open music", "put the volume back how it was"], {"volume": 70})
    assert snap["volume"] == 70


def test_and_in_another_folder_too():
    snap, _ = _run(["open a terminal in voxos", "run git status there", "and in website too"])
    assert any("website" in w["cwd"] and "git status" in w["commands"] for w in snap["terminal"]["windows"])


def test_email_by_sender_and_what_it_said():
    _, replies = _run(["what did bob email me about"])
    assert "Lunch" in replies[-1] or "Tacos" in replies[-1]
    _, replies = _run(["read me bob's email", "what time did he say"])
    assert replies[-1] == "It says noon."


def test_what_did_i_just_send():
    _, replies = _run(["text mom I'm home", "what did I just send her"], {"contacts": {"Mom": "+15550100"}})
    assert replies[-1] == 'You texted Mom: "I\'m home".'


def test_another_file_and_the_first_one_made():
    snap, _ = _run(["create a file called a.txt on my desktop", "create one called b.txt too", "delete the first one"])
    assert "/Users/user/Desktop/a.txt" not in snap["files"] and "/Users/user/Desktop/b.txt" in snap["files"]


def test_a_thing_on_screen_by_where_it_is():
    from voxos.vision.ocr import TextBox
    from voxos.vision.screen import box_at_side, positional_target
    assert positional_target("the one at the bottom") == "bottom"
    assert positional_target("one bottom") == "bottom" and positional_target("the button at the top") == "top"
    assert positional_target("the red button at the top") is None      # it says more than where
    boxes = [TextBox("Accept", 1, 600, 200, 120, 40), TextBox("Decline", 1, 600, 700, 120, 40)]
    assert box_at_side(boxes, "bottom").text == "Decline" and box_at_side(boxes, "top").text == "Accept"
    assert box_at_side([TextBox("A", 1, 0, 100, 10, 10), TextBox("B", 1, 50, 105, 10, 10)], "top") is None
    screen = {"running": ["Finder", "Safari"], "frontmost": "Safari",
              "screen": [{"text": "Accept", "x": 600, "y": 200, "w": 120, "h": 40},
                         {"text": "Decline", "x": 600, "y": 700, "w": 120, "h": 40}]}
    snap, _ = _run(["click the one at the bottom"], screen)
    assert [c.get("target") for c in snap["clicks"]] == ["Decline"]
