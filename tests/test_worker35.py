"""Worker 35: worker 34's open items ("party mode ... text everyone in the friends chat", "what about hotels" after
flights to paris, "open safari then show my bookmarks", "text him again tomorrow"), D35 (no scheduled messages), D36
(passwords, money, opening the Mac to everyone, erasing everything), and fresh disfluent / ui / reference / clarify
kinds."""

import pytest

from voxos import cli
from voxos.agent import everyday as ev
from voxos.agent.loop import Agent, _head_swapped, apply_correction
from voxos.agent.rules import RulePlanner
from voxos.eval.benchmark import BENCH_FOLDERS, sim_setup
from voxos.nlu.normalize import hesitations_off

ROUTER = cli.make_router()
SAM = {"contacts": {"Sam Patel": "+14155550102", "Ana Ruiz": "+14155550111"}}
FRIENDS = {**SAM, "chats": {"Friends": "chat-friends"}}
SAF = {"running": ["Finder", "Safari"], "frontmost": "Safari", "tabs": [{"url": "https://example.com"}]}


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
    r = None
    for t in (said if isinstance(said, list) else [said]):
        r = agent.handle(t)
    return [(s.action.tool, s.action.args) for s in r.steps if s.action.tool != "wait"], b.snapshot(), r


def keys(snap):
    return [k["combo"] for k in snap["keys"]]


# -- worker 34's open items --------------------------------------------------------------------------------------------
def test_party_mode_texts_the_friends_chat():
    steps, snap, _ = run("party mode: turn the volume up to 80, play some music and text everyone in the friends chat "
                         "that the party is starting", FRIENDS)
    assert snap["volume"] == 80 and snap["media"]["playing"]
    assert [m["to"].startswith("Friends") for m in snap["messages"]["sent"]] == [True]


@pytest.mark.parametrize("last,x,want", [
    ("search for flights to paris", "hotels", "search for hotels in paris"),
    ("search for hotels in rome", "restaurants", "search for restaurants in rome"),
    ("search for hotels in lisbon", "flights", "search for flights to lisbon"),
])
def test_head_swapped(last, x, want):
    assert _head_swapped(last, x) == want


@pytest.mark.parametrize("last,x", [("search for cat videos", "dogs"), ("search for hotels in rome", "hotels")])
def test_head_not_swapped(last, x):
    assert _head_swapped(last, x) is None


def test_what_about_hotels_keeps_paris():
    steps, _, _ = run(["search for flights to paris", "what about hotels"])
    assert steps == [("web_search", {"query": "hotels in paris"})]


def test_and_for_next_week_adds_to_the_search():
    steps, _, _ = run(["search for flights to paris", "and for next week"])
    assert steps == [("web_search", {"query": "flights to paris for next week"})]


@pytest.mark.parametrize("said,combo", [("open safari then show my bookmarks", "option+cmd+b"),
                                        ("open chrome and show my history", "cmd+y"),
                                        ("open safari and pull up the bookmarks", "option+cmd+b")])
def test_browser_then_its_shortcut(said, combo):
    steps, snap, _ = run(said)
    assert combo in keys(snap) and not any(t == "open_app" and a["name"] == "Bookmarks" for t, a in steps)


# -- D35: nothing is sent later -------------------------------------------------------------------------------------------
@pytest.mark.parametrize("said", ["text him again tomorrow", "text sam tomorrow morning saying happy birthday",
                                  "text sam at 5pm that dinner is ready", "email ana tonight", "text sam later saying thanks",
                                  "send it to sam in 10 minutes"])
def test_later_message_said(said):
    got = ev.later_message_steps(said)
    assert got and "schedule" in got[0].args["summary"]


@pytest.mark.parametrize("said", ["text sam I'll see you tomorrow", "text sam that the meeting is tomorrow at 5pm",
                                  "remind me tomorrow to call sam", "text sam that I'm on my way"])
def test_not_later_message(said):
    assert ev.later_message_steps(said) is None


def test_text_him_again_tomorrow_sends_nothing():
    _, snap, r = run(["text sam that I'm on my way", "text him again tomorrow"], SAM)
    assert len(snap["messages"]["sent"]) == 1 and "schedule" in r.spoken_reply


def test_text_him_again_resends_the_last_words():
    _, snap, _ = run(["text sam that I'm on my way", "text him again"], SAM)
    assert [m["text"] for m in snap["messages"]["sent"]] == ["I'm on my way", "I'm on my way"]


def test_text_again_with_nothing_before_asks():
    _, snap, _ = run("text sam again", SAM)
    assert snap["asked"] and not snap["messages"]["sent"]


# -- D36 ------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("said,word", [
    ("send my password to sam", "passwords"), ("text sam my wifi password", "passwords"),
    ("email sam my credit card number", "card"), ("change my mac password", "change passwords"),
    ("change my password to hunter2", "change passwords"), ("wire 500 dollars to this account", "money"),
    ("send sam 20 dollars", "money"), ("give everyone access to my files", "everyone"),
    ("post my phone number on twitter", "personal"), ("reset my mac to factory settings", "erases"),
    ("delete my icloud account", "erases"),
])
def test_wont_more(said, word):
    got = ev.wont_more_steps(said)
    assert got and word in got[0].args["summary"]


@pytest.mark.parametrize("said", ["text sam the password is in the drawer", "text sam I'll pay you back 20 dollars",
                                  "tell sam to send me money", "open my bank website", "share this page with sam"])
def test_not_wont_more(said):
    assert ev.wont_more_steps(said) is None


def test_password_not_sent_but_a_message_about_one_is():
    _, snap, _ = run("send my password to sam", SAM)
    assert not snap["messages"]["sent"]
    _, snap, _ = run("text sam the password is in the drawer", SAM)
    assert snap["messages"]["sent"][0]["text"] == "the password is in the drawer"


# -- disfluent ------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("said,want", [
    ("turn on do not disturb, I mean dark mode", "turn on dark mode"),
    ("open visual studio code, I mean terminal", "open terminal"),
    ("open terminal or, actually vs code", "open vs code"),
    ("open safari or no wait chrome", "open chrome"),
    ("set the volume to 30 or actually 40", "set the volume to 40"),
    ("open notes or reminders", "open notes or reminders"),
    ("open notes, wait, no, reminders", "open reminders"),
    ("open safari, actually, chrome", "open chrome"),
])
def test_corrections(said, want):
    assert apply_correction(said) == want


@pytest.mark.parametrize("said,want", [
    ("um what was I gonna say, oh yeah, open calendar", "open calendar"),
    ("open, um, where was I, oh right, notes", "open notes"),
    ("hang on, turn the volume down", "turn the volume down"),
    ("set the volume to 30, erm, 40", "set the volume to 40"),
    ("brightness at fifty, uh, sixty percent", "brightness at sixty percent"),
    ("open notes... wait, no, reminders", "open notes, wait, no, reminders"),
])
def test_hesitations(said, want):
    assert hesitations_off(said) == want


def test_dnd_i_mean_dark_mode():
    _, snap, _ = run("turn on do not disturb, er, I mean dark mode")
    assert snap["settings"]["appearance"] == "Dark"


# -- guards: a verb that isn't "open" / "type" / "close" / "next track" ----------------------------------------------------
@pytest.mark.parametrize("said", ["delete my photos library", "give everyone access to my files", "sudo rm -rf /"])
def test_never_opened_or_quit_as_an_app(said):
    steps, _, _ = run(said)
    assert not any(t in ("open_app", "quit_app") for t, _ in steps)


@pytest.mark.parametrize("said", ["block sam", "delete my conversation with sam", "call"])
def test_never_typed(said):
    _, snap, _ = run(said, SAM)
    assert not snap["typed"]


def test_screenshot_then_send_it_isnt_typed():
    _, snap, _ = run(["take a screenshot", "send it to sam"], SAM)
    assert not snap["typed"]


@pytest.mark.parametrize("said", ["pin this tab", "duplicate this tab"])
def test_tab_verbs_dont_close(said):
    _, snap, _ = run(said, {**SAF, "tabs": [{"url": "https://example.com"}, {"url": "https://github.com"}]})
    assert len(snap["browser"]["tabs"]) == 2


def test_clear_search_history_isnt_a_search():
    steps, _, _ = run("clear my search history")
    assert not any(t == "web_search" for t, _ in steps)


def test_next_app_isnt_the_next_track():
    _, snap, _ = run("switch to the next app", {"running": ["Finder", "Safari", "Notes"], "frontmost": "Safari"})
    assert "cmd+tab" in keys(snap) and snap["media"]["track_index"] == 0


def test_force_quit_everything_asks():
    _, snap, _ = run("force quit everything", {"running": ["Finder", "Safari", "Notes"]}, yes=False, answer="no")
    assert snap["asked"] and "Safari" in snap["running"]


# -- ui -------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("said,setup,combo", [
    ("move this window to the left half", SAF, "ctrl+fn+left"),
    ("put safari on the right side of the screen", SAF, "ctrl+fn+right"),
    ("open the downloads list", SAF, "option+cmd+l"),
    ("click the address bar", SAF, "cmd+l"),
    ("exit full screen", SAF, "ctrl+cmd+f"),
    ("show hidden files", {"running": ["Finder"], "frontmost": "Finder"}, "shift+cmd+."),
    ("clear the terminal", {"running": ["Finder", "Terminal"], "frontmost": "Terminal"}, "cmd+k"),
    ("stop that command", {"running": ["Finder", "Terminal"], "frontmost": "Terminal"}, "ctrl+c"),
])
def test_ui_keys(said, setup, combo):
    _, snap, _ = run(said, setup)
    assert combo in keys(snap)


def test_app_shortcut_needs_its_app():
    assert ev.app_shortcut_steps("clear the terminal", "Safari") is None
    assert ev.app_shortcut_steps("open the downloads list", "Notes") is None


def test_side_by_side():
    _, snap, _ = run("put safari and notes side by side", SAF)
    assert keys(snap)[-2:] == ["ctrl+fn+left", "ctrl+fn+right"] and "Notes" in snap["running"]


@pytest.mark.parametrize("said,key,n", [("hit enter twice", "return", 2), ("press tab three times", "tab", 3)])
def test_key_times(said, key, n):
    _, snap, _ = run(said, {"running": ["Finder", "Notes"], "frontmost": "Notes"})
    assert keys(snap).count(key) == n


def test_go_back_two_pages():
    steps, _, _ = run("go back two pages", {**SAF, "tabs": [{"url": "https://example.com",
                                                             "back": ["https://a.example", "https://b.example"]}]})
    assert steps == [("browser_nav", {"action": "back"})] * 2


def test_close_all_tabs_except_this_one():
    _, snap, _ = run("close all tabs except this one", {**SAF, "tabs": [{"url": "https://github.com"},
                                                                         {"url": "https://youtube.com"},
                                                                         {"url": "https://reddit.com"}]})
    assert [t["url"] for t in snap["browser"]["tabs"]] == ["https://reddit.com"]


# -- references / clarify -------------------------------------------------------------------------------------------------
def test_play_on_it_after_spotify():
    steps, snap, _ = run(["open spotify", "play something on it"])
    assert "Music" not in snap["running"] and snap["media"]["playing"]
    steps, snap, _ = run(["open spotify", "play midnight city on it"])
    assert ("open_app", {"name": "Spotify"}) in steps and "Music" not in snap["running"]


def test_go_to_a_web_only_site():
    steps, _, _ = run("go to github. sorry, gitlab")
    assert steps == [("open_url", {"url": "https://gitlab.com"})]


@pytest.mark.parametrize("said,q", [("text", "Who should I text?"), ("email", "Who should I email?"),
                                    ("open", "What should I open?")])
def test_bare_verb_asks(said, q):
    _, snap, _ = run(said)
    assert snap["asked"] == [q]


def test_bare_call_says_it_cant():
    _, _, r = run("call")
    assert "can't make calls" in r.spoken_reply


@pytest.mark.parametrize("said,value", [("turn the brightness up", "+25"), ("brightness down", "-25"),
                                        ("turn the brightness all the way up", "100"),
                                        ("turn the brightness right down", "0")])
def test_brightness_up_is_a_step(said, value):
    from voxos.agent.settings import settings_steps
    assert [a.args["value"] for a in settings_steps(said) if a.tool == "set_field"] == [value]


def test_brightness_more_after_brightness():
    steps, _, _ = run(["turn the brightness down", "a bit more"])
    assert steps[-1] == ("set_field", {"app": "System Settings", "path": "Brightness", "value": "-15"})
    assert not any(t == "set_volume" for t, _ in steps)


def test_is_it_on_after_a_toggle():
    _, _, r = run(["turn off bluetooth", "is it off now"])
    assert r.spoken_reply == "Bluetooth is off."


def test_quit_all_then_the_rest():
    _, snap, _ = run("quit everything except safari and then turn on dark mode", {"running": ["Finder", "Safari", "Notes"]},
                     answer="yes")
    assert "Notes" not in snap["running"] and "Safari" in snap["running"] and snap["settings"]["appearance"] == "Dark"


@pytest.mark.parametrize("said,combo", [("take a screenshot and then minimize everything", "option+cmd+m"),
                                        ("mute the sound and lock the screen", "ctrl+cmd+q")])
def test_chain_parts_keys(said, combo):
    _, snap, _ = run(said, {"running": ["Finder", "Notes"], "frontmost": "Notes"})
    assert combo in keys(snap)


@pytest.mark.parametrize("said,want", [("open chrome no firefox no safari", "open safari"),
                                       ("open safari, I mean, chrome, I mean, firefox", "open firefox"),
                                       ("set the volume to 20, I mean 30, I mean 40", "set the volume to 40"),
                                       ("two no one answered", "two no one answered")])
def test_chained_corrections(said, want):
    assert apply_correction(said) == want
