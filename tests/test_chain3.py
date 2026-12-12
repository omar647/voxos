"""Worker 29: chains, disfluencies, UI words and dictation that the rules got wrong without asking a model.

A part taken back mid-sentence, a remark about the speaker before the request, a verb said once for several parts,
a folder said once for a whole chain, a note after a colon, "in the same tab" / "in a new tab", counts, folders by
name, reported speech after "that", an email body after "and say"."""

import pytest

from voxos import cli
from voxos.agent.compose import compose_steps  # noqa: F401  (imported so a syntax error shows here too)
from voxos.agent.loop import Agent, drop_part, verb_for_each
from voxos.agent.messaging import parse_message, same_message
from voxos.agent.rules import RulePlanner, _how_many, colon_note, rename_named_steps
from voxos.eval.benchmark import BENCH_FOLDERS, sim_setup
from voxos.nlu.normalize import browser_page, polite_off

ROUTER = cli.make_router()
CONTACTS = {"Mom": "+14155550100", "Dad": "+14155550106", "Sam Patel": "+14155550102", "Alex Rivera": "+14155550101",
            "Sara Diaz": "+14155550108", "Nina Okafor": "nina@example.com", "Jordan Lee": "+14155550105"}


def run(said, setup=None):
    b = cli.make_backend("sim", sim_setup(setup or {}))
    reg = cli.make_registry(b, "normal", confirm=lambda *a, **k: True)
    agent = Agent(router=ROUTER, planners={"rules": RulePlanner(folders=BENCH_FOLDERS)}, registry=reg, mode="rules")
    turns = said if isinstance(said, list) else [said]
    steps = []
    for t in turns:
        steps = [(s.action.tool, s.action.args) for s in agent.handle(t).steps if s.action.tool != "wait"]
    return steps, b.snapshot()


@pytest.mark.parametrize("said,want", [
    ("set volume to 33 and brightness... skip the brightness, just play the next track",
     "set volume to 33 and play the next track"),
    ("open notes and slack and calendar, forget the slack, and turn the brightness to 60",
     "open notes and calendar and turn the brightness to 60"),
    ("open safari, quit music and go to github... actually just open notes", "open notes"),
    ("play music and skip the intro", "play music and skip the intro"),       # "intro" wasn't said before
    ("open youtube and skip the ad", "open youtube and skip the ad"),
])
def test_drop_part(said, want):
    assert drop_part(said) == want


@pytest.mark.parametrize("said,want", [
    ("go to reddit, then hacker news, then wikipedia",
     "go to reddit, then go to hacker news, then go to wikipedia"),
    ("quit slack, and then spotify", "quit slack, then quit spotify"),
    ("open notes then type hello", "open notes then type hello"),             # has its own verb
    ("text sam hi, then alex", "text sam hi, then alex"),                     # a message isn't repeated this way
    ("open safari then close it", "open safari then close it"),
])
def test_verb_for_each(said, want):
    assert verb_for_each(said) == want


@pytest.mark.parametrize("said,want", [
    ("im going to sleep turn the volume down and put it in dark mode", "turn the volume down and put it in dark mode"),
    ("i'm about to present: mute, quit slack and messages", "mute, quit slack and messages"),
    ("we're about to start the call: quit spotify and mute", "quit spotify and mute"),
    ("its so bright turn on dark mode", "turn on dark mode"),
    ("i'm out of oat milk, add it to my groceries note", "add oat milk to my groceries note"),
    ("im going to open safari", "im going to open safari"),
    ("i am going to be late", "i am going to be late"),
    ("i'm home", "i'm home"),
])
def test_remark_before_the_request(said, want):
    assert polite_off(said) == want


@pytest.mark.parametrize("said,want", [
    ("new note: app idea, a dog walking app for cats", ("app idea", "a dog walking app for cats")),
    ("oh oh new note: app idea, a dog walking app for cats", ("app idea", "a dog walking app for cats")),
    ("new note called recipe: two eggs, one cup of flour", ("recipe", "two eggs, one cup of flour")),
    ("uh new note - gift ideas, a scarf for mom", ("gift ideas", "a scarf for mom")),
    ("quick note: call the bank tomorrow", ("call the bank tomorrow", "call the bank tomorrow")),
    ("new note: milk, then text sam", None),
    ("make a note called x", None),
])
def test_colon_note(said, want):
    assert colon_note(said) == want


def test_counts():
    assert _how_many("open two more terminal windows", r"(?:terminal\s+)?(?:windows|terminals|shells)") == 2
    assert _how_many("open three new tabs", r"tabs") == 3
    assert _how_many("open a terminal", r"(?:terminal\s+)?(?:windows|terminals|shells)") == 1


def test_rename_named():
    a = rename_named_steps("rename my note 'untitled' to meeting notes and add 'ship v2 friday' to it")
    assert [(x.tool, x.args) for x in a] == [("rename_note", {"title": "untitled", "new_title": "meeting notes"}),
                                             ("add_to_note", {"title": "meeting notes", "text": "ship v2 friday"})]
    a = rename_named_steps("rename note a to alpha and note b to beta")
    assert [x.args for x in a] == [{"title": "a", "new_title": "alpha"}, {"title": "b", "new_title": "beta"}]
    assert rename_named_steps("rename note a to alpha, then open safari") is None


def test_tab_words():
    assert browser_page("now go to wikipedia.org in this same tab") == "now go to wikipedia.org"
    assert browser_page("in a new tab search for llama facts") == "search for llama facts"
    assert browser_page("search for llama facts in a new tab") == "search for llama facts"
    assert browser_page("open a new tab and search for llama facts") == "search for llama facts"


def test_same_and_that():
    assert same_message("then text mom the same", ("dad", "i'll visit sunday")) == ("mom", "i'll visit sunday")
    assert same_message("message jordan the same thing too", ("priya", "x")) == ("jordan", "x")
    assert parse_message("shoot mom a message that I'll call her tonight")[1] == "I'll call you tonight"
    # D7: no gender recorded for Sara, so "her" stays as said
    assert parse_message("text sara that I'll call her later")[1] == "I'll call her later"


def test_chain_end_to_end():
    steps, snap = run("turn the volume down and put it in dark mode", {"volume": 50})
    assert snap["volume"] < 50 and snap["settings"]["appearance"] == "Dark"
    steps, snap = run("for the website project: open a terminal there, run npm test, then start claude to write "
                      "release notes")
    assert all(a.get("cwd", "").endswith("website") for t, a in steps if t in ("new_terminal", "run_shell"))
    assert any(t == "start_claude" and a.get("path", "").endswith("website") for t, a in steps)
    steps, snap = run("run git status and git log in the dotfiles folder")
    assert [a.get("cwd", "").rsplit("/", 1)[-1] for t, a in steps if t == "run_shell"] == ["dotfiles", "dotfiles"]
    steps, snap = run("start claude in the dotfiles folder to tidy the zshrc")
    assert any(t == "start_claude" and a.get("path", "").endswith("dotfiles") for t, a in steps)


def test_ui_end_to_end():
    _, snap = run(["go to github.com", "go to apple.com in the same tab"])
    assert any("apple.com" in t["url"] and any("github" in b for b in t["back"]) for t in snap["browser"]["tabs"])
    _, snap = run("open three new terminal windows")
    assert len(snap["terminal"]["windows"]) >= 3
    steps, _ = run("open the slides folder in my documents", {"files": {"/Users/user/Documents/slides/deck.key": "k"}})
    assert steps == [("open_file", {"path": "/Users/user/Documents/slides"})]
    steps, _ = run("open chrome put on youtube music")
    assert steps == [("open_app", {"name": "Google Chrome"}), ("open_url", {"url": "https://music.youtube.com"})]
    steps, _ = run("open the python docs")
    assert steps == [("open_url", {"url": "https://docs.python.org/3/"})]
    steps, _ = run("launch v s code for me")
    assert steps == [("open_app", {"name": "Visual Studio Code"})]
    steps, snap = run("open a fresh blank note")
    assert len(snap["notes"]) == 1 and snap["frontmost"] == "Notes"
    steps, _ = run("open visual studio code please and thank you")
    assert steps == [("open_app", {"name": "Visual Studio Code"})]


def test_dictation_end_to_end():
    _, snap = run("email nina@example.com with the subject slides and say they're attached, then text her to check "
                  "her email", {"contacts": CONTACTS})
    assert snap["mail"]["sent"][0]["body"] == "They're attached"
    assert any("Nina" in m["to"] and "email" in m["text"] for m in snap["messages"]["sent"])
    _, snap = run("in voxos run echo hello into a file called hello.txt")
    assert snap["files"]["/Users/user/code/voxos/hello.txt"].strip() == "hello"


@pytest.mark.parametrize("said,want", [
    ("ping sam that I'm running late", ("sam", "I'm running late")),
    ("dm jordan see you at 8", ("jordan", "see you at 8")),
    ("hit up alex and say the game is on", ("alex", "the game is on")),
    ("text sam I'm at the gym no wait at the library", ("sam", "I'm at the library")),
    ("tell mom I'll be there at 6 no wait 7", ("mom", "I'll be there at 7")),
    ("text alex meet at the cafe, scratch that, meet at my place", ("alex", "meet at my place")),
])
def test_other_ways_to_text(said, want):
    assert parse_message(said, list(CONTACTS)) == want


def test_ping_a_host_is_not_a_text():
    assert parse_message("ping google.com", list(CONTACTS)) is None


def test_window_words():
    steps, snap = run(["open safari", "make it full screen"])
    assert steps == [("press_keys", {"keys": "ctrl+cmd+f"})]
    steps, _ = run("make notes full screen")
    assert steps == [("open_app", {"name": "Notes"}), ("press_keys", {"keys": "ctrl+cmd+f"})]
    steps, _ = run(["open slack and notes", "hide slack"])
    assert steps == [("focus_app", {"name": "Slack"}), ("press_keys", {"keys": "cmd+h"})]
    steps, snap = run("type buy milk in notes")
    assert snap["frontmost"] == "Notes" and snap["typed"][-1] == {"app": "Notes", "text": "buy milk"}
    steps, _ = run("make it bigger")          # nothing referred to: asked, not zoomed (worker 27)
    assert ("press_keys", {"keys": "cmd+="}) not in steps


def test_counts_said():
    b = cli.make_backend("sim", sim_setup({"notes": [{"title": "a", "body": ""}, {"title": "b", "body": ""}]}))
    reg = cli.make_registry(b, "normal", confirm=lambda *a, **k: True)
    agent = Agent(router=ROUTER, planners={"rules": RulePlanner(folders=BENCH_FOLDERS)}, registry=reg, mode="rules")
    assert agent.handle("how many notes do I have").spoken_reply == "You have 2 notes."
    agent.handle("open apple.com and youtube.com")
    assert agent.handle("how many tabs are open").spoken_reply == "You have 2 tabs open."


def test_missing_app_rest_still_done():
    steps, snap = run("open keynote and then set the volume to 30")
    assert snap["volume"] == 30
    _, snap = run("check my mail")
    assert snap["frontmost"] == "Mail"


def test_order_and_merged_parts():
    from voxos.agent.loop import first_said_last
    assert first_said_last("open slack but first mute") == "mute, then open slack"
    assert first_said_last("quit spotify, but before that turn the volume down") == \
        "turn the volume down, then quit spotify"
    assert first_said_last("tell mom to call me but first check the mail") == \
        "tell mom to call me but first check the mail"
    _, snap = run("turn wifi off, bluetooth off and brightness to 30", {"volume": 50})
    assert snap["settings"]["wifi"] is False and snap["settings"]["bluetooth"] is False
    assert snap["settings"]["brightness"] == 30 and snap["volume"] == 50
    steps, _ = run("open terminal, cd into voxos, and run git status")
    assert steps == [("new_terminal", {"cwd": "/Users/user/code/voxos", "command": "git status"})]
    steps, _ = run(["go to github.com", "go to apple.com and then go back"])
    assert ("media", {"action": "previous"}) not in steps and ("browser_nav", {"action": "back"}) in steps
    _, snap = run("ok let's do dark mode")
    assert snap["settings"]["appearance"] == "Dark"


def test_note_dictation():
    assert colon_note("take a note: buy stamps") == ("buy stamps", "buy stamps")
    steps, _ = run("make a note called todo with buy milk comma call bob period")
    assert steps == [("create_note", {"title": "todo", "body": "buy milk, call bob."})]
    steps, _ = run("start a new note named ideas saying a robot that folds laundry question mark")
    assert steps == [("create_note", {"title": "ideas", "body": "a robot that folds laundry?"})]


def test_scroll_select_and_app_fix():
    steps, snap = run(["go to github.com", "scroll down"], {"volume": 50})
    assert steps == [("press_keys", {"keys": "pagedown"})] and snap["volume"] == 50
    steps, _ = run("select all and copy")
    assert steps == [("press_keys", {"keys": "cmd+a"}), ("press_keys", {"keys": "cmd+c"})]
    steps, _ = run("open spotify no wait apple music")
    assert steps == [("open_app", {"name": "Music"})]
    steps, _ = run("quit all my apps except slack", {"running": ["Finder", "Slack", "Notes"]})
    assert not any(t == "quit_app" and "Except" in a.get("name", "") for t, a in steps)
