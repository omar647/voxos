"""Chains said the way people say them: a request after dictated words, a part that uses what the one before read,
a part that depends on one that failed. Paraphrases of my own, none taken from a benchmark."""

from voxos.agent.messaging import split_after_dictation
from voxos.eval.benchmark import Task, run, sim_agent_factory
from voxos.executors.sim import SimBackend

C = {"Mom": "+15550100", "Dad": "+15550101", "Rita Gomez": "+15550102", "Ben Ito": "ben.ito@example.com",
     "Kai Moss": "+15550103"}
APPS = ["Slack", "Notes", "Music", "Spotify", "Safari", "Messages", "Calendar"]


def _one(said, setup, check, confirm="allow"):
    t = Task("c", [said] if isinstance(said, str) else list(said), setup=setup, check=check, tags=["chain"],
             confirm=confirm)
    return run(sim_agent_factory("rules"), [t])["results"][0]


def test_a_request_after_dictated_words_is_cut_off_only_where_a_step_is_marked():
    cut = split_after_dictation
    assert cut("email ben saying the keys are under the mat, then open calendar", APPS) == \
        ["email ben saying the keys are under the mat", "open calendar"]
    assert cut("text rita the gym is closed and then take a screenshot", APPS) == \
        ["text rita the gym is closed", "take a screenshot"]
    assert cut("make a note called gifts with socks, once that's done text kai i'm done", APPS) == \
        ["make a note called gifts with socks", "text kai i'm done"]
    assert cut("text kai good luck then do the same for rita", APPS) == ["text kai good luck", "do the same for rita"]
    # the message goes on: nothing is cut
    for said in ("text mom i'm home and safe", "text rita we'll eat and then play cards",
                 "text kai i'm late, then call me", "text dad i'll be there and then send me the address",
                 "text mom see you, take care", "open slack and text rita hi"):
        assert cut(said, APPS) is None, said


def test_the_message_ends_where_the_next_step_starts():
    r = _one("email ben with the subject keys saying they're under the mat, and then open slack", {"contacts": C},
             [{"any": "mail.sent", "where": {"to": {"icontains": "ben"}, "body": {"regex": "(?i)under the mat$"}}},
              {"path": "running", "contains": "Slack"}])
    assert r["passed"], r["turns"][0]["calls"]
    r = _one("text kai good luck then do the same for rita", {"contacts": C},
             [{"any": "messages.sent", "where": {"to": {"icontains": "kai"}, "text": {"eq": "good luck"}}},
              {"any": "messages.sent", "where": {"to": {"icontains": "rita"}, "text": {"eq": "good luck"}}}])
    assert r["passed"], r["turns"][0]["calls"]


def test_what_a_part_read_is_passed_on():
    r = _one("read wifi.txt on my desktop and text what it says to rita",
             {"contacts": C, "files": {"~/Desktop/wifi.txt": "Network: attic, password: plum77"}},
             [{"any": "messages.sent", "where": {"to": {"icontains": "rita"}, "text": {"icontains": "plum77"}}}])
    assert r["passed"], r["turns"][0]["calls"]
    r = _one("count the lines in guests.txt in my documents and put the number in a note called guests",
             {"files": {"~/Documents/guests.txt": "ann\nbo\ncy\ndee\n"}},
             [{"any": "notes", "where": {"title": {"eq": "guests"}, "body": {"eq": "4"}}}])
    assert r["passed"], r["turns"][0]["calls"]
    r = _one("find out what branch the website project is on and text it to kai", {"contacts": C},
             [{"any": "messages.sent", "where": {"to": {"icontains": "kai"}, "text": {"eq": "main"}}}])
    assert r["passed"], r["turns"][0]["calls"]


def test_nothing_is_passed_on_when_nothing_was_found():
    r = _one("read nope.txt on my desktop and text what it says to rita", {"contacts": C},
             [{"path": "messages.sent", "len": 0}])
    assert r["passed"], r["turns"][0]["calls"]


def test_a_part_about_a_failed_one_is_not_done():
    r = _one("go into the garden project in a terminal and run make, then text kai it's built", {"contacts": C},
             [{"path": "messages.sent", "len": 0}, {"path": "replies[-1]", "regex": "(?i)didn't text kai"}])
    assert r["passed"], r["turns"][0]


def test_the_same_command_in_another_folder():
    r = _one("run git status in voxos and then do the same in dotfiles", {},
             [{"count": "shell_history", "where": {"icontains": "git status"}, "gte": 2}])
    assert r["passed"], r["turns"][0]["calls"]


def test_a_link_texted_is_opened_too():
    r = _one("text kai the link example.org/menu and open it for me too", {"contacts": C},
             [{"any": "browser.tabs", "where": {"url": {"icontains": "example.org/menu"}}}])
    assert r["passed"], r["turns"][0]["calls"]


def test_a_screenshot_says_where_it_went():
    r = _one("take a screenshot", {}, [{"path": "replies[-1]", "regex": r"\.png"}])
    assert r["passed"], r["turns"][0]["reply"]


def test_step_words_start_a_part():
    r = _one("open calendar, after that put on dark mode", {},
             [{"path": "running", "contains": "Calendar"}, {"path": "settings.appearance", "eq": "Dark"}])
    assert r["passed"], r["turns"][0]["calls"]


def test_sim_clipboard_and_preset_tabs():
    b = SimBackend({"clipboard": "abc", "tabs": [{"url": "https://blog.example.com/a", "title": "A post",
                                                  "text": "Hello from the page"}]})
    assert b.run_shell("pbpaste").stdout == "abc"
    b.run_shell("echo hi | pbcopy")
    assert b.snapshot()["clipboard"] == "hi\n"
    assert "Safari" in b.running and b.list_tabs()[0]["title"] == "A post"
    labels = [n.label for n in b.ui_tree("Safari").walk()]
    assert "Hello from the page" in labels


def test_notes_said_together_are_made_one_by_one():
    r = _one("create notes called lunch and dinner and put soup in the second one", {},
             [{"any": "notes", "where": {"title": {"eq": "lunch"}}},
              {"any": "notes", "where": {"title": {"eq": "dinner"}, "body": {"icontains": "soup"}}},
              {"none": "notes", "where": {"title": {"eq": "lunch"}, "body": {"icontains": "soup"}}}])
    assert r["passed"], r["turns"][0]["calls"]
    r = _one("make two notes, one called reading list and one called watch list", {},
             [{"any": "notes", "where": {"title": {"eq": "reading list"}}},
              {"any": "notes", "where": {"title": {"eq": "watch list"}}}])
    assert r["passed"], r["turns"][0]["calls"]


def test_the_channel_said_after_the_person():
    r = _one("tell ben by email that the venue changed", {"contacts": C},
             [{"any": "mail.sent", "where": {"to": {"icontains": "ben"}, "body": {"icontains": "venue changed"}}}])
    assert r["passed"], r["turns"][0]["calls"]


def test_a_browser_opened_to_a_page():
    r = _one("open chrome to example.org", {},
             [{"path": "running", "contains": "Google Chrome"},
              {"any": "browser.tabs", "where": {"url": {"icontains": "example.org"}}}])
    assert r["passed"], r["turns"][0]["calls"]
    r = _one("go to github.com then open a new tab with wikipedia", {},
             [{"path": "browser.tabs", "len": 2}, {"any": "browser.tabs", "where": {"url": {"icontains": "wikipedia"}}}])
    assert r["passed"], r["turns"][0]["calls"]


def test_tell_me_what_it_says_is_not_a_message():
    r = _one("print the working directory and then tell me what it says", {}, [{"path": "messages.sent", "len": 0}])
    assert "didn't tell me" not in r["turns"][0]["reply"], r["turns"][0]["reply"]
