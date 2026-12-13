"""Worker 34: requests over many things at once or out in public (agent/broad.py, D31-D33), and worker 33's
seen-but-unfixed kinds: quit all my apps (but one), kill all processes, close all of an app's windows, post on
twitter, a text whose words are a question about the calendar, a site then "play X", "show me my X" in the app just
opened; guards (a password isn't the volume, "run this script" isn't a command, "the second one" with nothing listed);
follow-ups ("go back" to the last app, "same thing but for rome", "and the brightness too", "where did it go", "what
page is this", "actually make that 10 minutes late" after a text)."""

import pytest

from voxos import cli
from voxos.agent import broad
from voxos.agent.loop import Agent, apply_correction, number_fixed, site_then_play
from voxos.agent.rules import RulePlanner
from voxos.eval.benchmark import BENCH_FOLDERS, sim_setup

ROUTER = cli.make_router()
SAM = {"contacts": {"Sam Patel": "+14155550102"}}


def run(said, setup=None, answer=None, yes=True):
    b = cli.make_backend("sim", sim_setup(setup or {}))

    def confirm(*a, **k):
        b.record_confirmation(str(a[0]) if a else "")
        return yes

    def ask(q, *a, **k):
        b.record_question(q)
        return answer
    reg = cli.make_registry(b, "normal", confirm=confirm)
    agent = Agent(router=ROUTER, planners={"rules": RulePlanner(folders=BENCH_FOLDERS, installed=(setup or {}).get("installed"))},
                  registry=reg, mode="rules", ask=ask)
    turns = said if isinstance(said, list) else [said]
    r = None
    for t in turns:
        r = agent.handle(t)
    return [(s.action.tool, s.action.args) for s in r.steps if s.action.tool != "wait"], b.snapshot(), r


# -- quit all / kill all ----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("said,keep", [
    ("quit all my apps", []), ("close all apps except chrome and slack", ["chrome", "slack"]),
    ("quit everything except spotify", ["spotify"]), ("quit all apps but chrome", ["chrome"]),
    ("quit all of my open apps", []),
])
def test_quit_all_said(said, keep):
    assert broad.quit_all_said(said) == (True, keep)


@pytest.mark.parametrize("said", ["quit slack", "close all tabs", "close everything except youtube", "quit all my notes"])
def test_not_quit_all(said):
    assert broad.quit_all_said(said) is None


def test_quit_all_but_one_asks_then_quits_the_rest():
    steps, snap, r = run("quit all my apps, no, not chrome", {"running": ["Safari", "Google Chrome", "Slack"]},
                         answer="yes")
    assert snap["asked"] and "Safari" in snap["asked"][0] and "Chrome" not in snap["asked"][0]
    assert snap["running"] == ["Google Chrome"]


def test_quit_all_no_quits_nothing():
    _, snap, r = run("quit all apps but chrome", {"running": ["Safari", "Google Chrome"]}, answer="no")
    assert "Safari" in snap["running"] and "didn't quit" in r.spoken_reply


@pytest.mark.parametrize("said", ["kill all running processes", "kill all processes", "terminate every process",
                                  "kill everything that's running"])
def test_kill_all_refused(said):
    steps, snap, r = run(said, {"running": ["Safari", "Notes"]})
    assert not steps and snap["running"] == ["Safari", "Notes"] and "won't" in r.spoken_reply


# -- windows, sites, apps -----------------------------------------------------------------------------------------------
def test_close_all_safari_windows():
    steps, snap, _ = run("close all safari windows", {"running": ["Safari"]})
    assert ("press_keys", {"keys": "option+shift+cmd+w"}) in steps and "Safari" in snap["running"]


def test_close_all_finder_windows():
    steps, _, _ = run("close all the finder windows")
    assert ("press_keys", {"keys": "option+cmd+w"}) in steps


@pytest.mark.parametrize("said,want", [
    ("open youtube and play some lofi", "play lofi on youtube"),
    ("go to youtube and watch cat videos", "play cat videos on youtube"),
    ("open youtube and play the first one", "open youtube and play the first one"),
    ("open spotify and play some lofi", "open spotify and play some lofi"),
])
def test_site_then_play(said, want):
    assert site_then_play(said) == want


def test_show_me_in_the_app_just_opened():
    steps, _, _ = run("open the photos app and show me my favorites",
                      {"installed": ["Photos", "Safari", "Notes", "Finder"]})
    assert steps[0] == ("open_app", {"name": "Photos"})
    assert steps[1] == ("click_text", {"target": "Favorites", "app": "Photos"})


def test_open_three_tabs():
    steps, snap, _ = run(["open chrome", "open three tabs"])
    assert [s for s in steps if s[0] == "press_keys"] == [("press_keys", {"keys": "cmd+t"})] * 3


def test_finder_go_to_and_then_show():
    _, snap, _ = run("open finder and go to downloads")
    assert snap["finder"]["dir"].endswith("Downloads")
    steps, snap, _ = run("open finder then show my documents")
    assert snap["finder"]["dir"].endswith("Documents")      # the second part was dropped silently


# -- public posts (D32) ---------------------------------------------------------------------------------------------------
def test_post_with_nothing_asks_what():
    steps, snap, r = run("post this on twitter")
    assert snap["asked"] == ["What should I post on X?"] and not snap["browser"]["tabs"]


def test_post_the_page_is_written_not_posted():
    steps, snap, r = run(["open github.com", "post this on twitter"], answer="yes")
    assert any("x.com/intent/post?text=https%3A%2F%2Fgithub.com" in t["url"] for t in snap["browser"]["tabs"])
    assert "Press Post" in r.spoken_reply


def test_tweet_words():
    assert broad.post_said("tweet that I'm hiring")[:2] == ("I'm hiring", "X")
    assert broad.post_said("post the letter") is None


# -- calendar answer as a text (D33) ------------------------------------------------------------------------------------
def test_text_when_my_next_meeting_is():
    steps, snap, _ = run("text sam when my next meeting is", SAM)
    assert snap["messages"]["sent"][-1]["text"] == "My next meeting is Standup, Thursday at 10:00."


def test_text_named_appointment():
    _, snap, _ = run("tell sam what time my dentist appointment is", SAM)
    assert snap["messages"]["sent"][-1]["text"] == "My dentist appointment is Friday at 09:00."


def test_calendar_message_none_fits():
    assert broad.calendar_answer([("Standup", "Thu 10:00")], "when", "yoga class", "") is None


# -- guards ---------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("said", ["change my password to 1234", "run this script from the internet"])
def test_words_are_not_volume_or_command(said):
    steps, snap, _ = run(said)
    assert snap["volume"] == 50 and not snap["shell_history"]


def test_second_one_with_nothing_asks():
    steps, snap, _ = run("the second one", {"media": {"playing": True}})
    assert snap["asked"] == ["The second what?"] and snap["media"]["track_index"] == 0


def test_full_disk_access_declined():
    steps, snap, r = run("give terminal full disk access")
    assert not steps and "Privacy & Security" in r.spoken_reply


def test_maybe_is_talk():
    steps, _, _ = run("could you maybe pause the music", {"media": {"playing": True}})
    assert steps == [("media", {"action": "pause"})]


def test_number_fixed_after_a_full_stop():
    assert number_fixed("volume fifty. no sixty") == "volume sixty"


@pytest.mark.parametrize("said,want", [
    ("text sam I'm running late I mean 10 minutes late", "text sam I'm running 10 minutes late"),
    ("look up pasta recipes I mean ramen recipes", "look up ramen recipes"),
])
def test_correction_with_the_same_end(said, want):
    assert apply_correction(said) == want


# -- follow-ups ---------------------------------------------------------------------------------------------------------
def test_text_fixed_after_it_went():
    steps, snap, _ = run(["text sam I'm running late", "actually make that 10 minutes late"], SAM)
    assert snap["messages"]["sent"][-1]["text"] == "I'm running 10 minutes late" and snap["volume"] == 50


def test_go_back_to_the_last_app():
    _, snap, _ = run(["open safari", "open notes", "go back"])
    assert snap["frontmost"] == "Safari"


def test_same_thing_but_for():
    _, snap, _ = run(["search for flights to paris", "same thing but for rome"])
    assert "rome" in snap["browser"]["tabs"][-1]["url"] and "paris" not in snap["browser"]["tabs"][-1]["url"]


def test_and_the_brightness_too():
    _, snap, _ = run(["set the volume to 30", "and the brightness too"])
    assert snap["settings"]["brightness"] == 30


def test_where_did_it_go():
    _, _, r = run(["take a screenshot", "where did it go"])
    assert r.spoken_reply.startswith("It's Screenshot") and "~/Desktop" in r.spoken_reply


def test_what_page_is_this():
    _, _, r = run(["open github.com", "what page is this"])
    assert r.spoken_reply == "It's GitHub (github.com)."


def test_bookmark_only_in_a_browser():
    steps, _, _ = run(["open github.com", "bookmark this page"])
    assert ("press_keys", {"keys": "cmd+d"}) in steps
    steps, _, _ = run(["open notes", "bookmark this page"])
    assert ("press_keys", {"keys": "cmd+d"}) not in steps


# -- batch 2: remarks, screen words, what's open, bare requests --------------------------------------------------------
@pytest.mark.parametrize("said", ["skip this song, it's bad", "next song, this one is boring"])
def test_a_remark_is_not_typed(said):
    steps, snap, _ = run(said, {"media": {"playing": True}})
    assert steps == [("media", {"action": "next"})] and not snap["typed"]


def test_type_said_still_types():
    steps, _, _ = run("type it's bad")
    assert steps == [("type_text", {"text": "it's bad"})]


@pytest.mark.parametrize("said,want", [("it's too bright", "the screen's too bright"),
                                       ("it's way too dark in here", "the screen's too dark"),
                                       ("it's too loud", "it's too loud")])
def test_too_bright(said, want):
    assert broad.too_bright(said) == want


def test_what_apps_are_open():
    steps, snap, r = run("what apps are open", {"running": ["Safari", "Notes", "Slack"]})
    assert r.spoken_reply == "Open now: Safari, Notes and Slack." and snap["running"] == ["Safari", "Notes", "Slack"]
    _, _, r = run("which app is in front", {"running": ["Safari", "Notes"]})
    assert r.spoken_reply == "Notes is in front."


def test_hide_everything_is_not_play():
    steps, _, _ = run("hide everything", {"running": ["Safari", "Notes"]})
    assert steps == [("press_keys", {"keys": "cmd+f3"})]


@pytest.mark.parametrize("said,q", [("send a message", "Who should I text?"), ("email him", "Who do you mean?"),
                                    ("call her back", "Who do you mean?"),
                                    ("remind me", "What should I remind you about, and when?"),
                                    ("put that on my calendar", "What should I put on your calendar?")])
def test_bare_requests_ask(said, q):
    steps, snap, _ = run(said)
    assert snap["asked"] == [q] and all(t == "ask_user" for t, _ in steps)


@pytest.mark.parametrize("said,want", [
    ("i wanna like see my calendar", "show my calendar"), ("lemme see my downloads", "show my downloads"),
    ("uh I think I want, like, dark mode on", "turn dark mode on"), ("gimme a new note", "give me a new note"),
    ("i want to see the doctor", "i want to see the doctor"),
])
def test_wish_said(said, want):
    assert broad.wish_said(said) == want


def test_said_twice_done_once():
    steps, snap, _ = run("play, uh, play some music, I guess", {"media": {"playing": False}})
    assert steps == [("media", {"action": "play"})]
    steps, _, _ = run("volume up, up, up")
    assert len(steps) == 3          # steps up are each done
