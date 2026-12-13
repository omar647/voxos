"""Worker 33: a number fixed inside a settings request stays in that setting (never a volume step), and a spoken word
is never run as a shell command ("a terminal for recipes" opens a terminal in the recipes folder, or goes to the
planner)."""

import pytest

from voxos.agent.loop import apply_correction, number_fixed
from voxos.nlu.normalize import hesitations_off


def _agent(setup=None, planners=None, mode="rules"):
    from voxos import cli
    from voxos.agent.loop import Agent
    from voxos.agent.rules import RulePlanner
    from voxos.core.context import Context
    from voxos.eval.benchmark import BENCH_FOLDERS, sim_setup
    b = cli.make_backend("sim", sim_setup(setup or {}))
    reg = cli.make_registry(b, "normal", confirm=lambda *a, **k: True)
    ps = {"rules": RulePlanner(folders=BENCH_FOLDERS)}
    ps.update(planners or {})
    agent = Agent(router=cli.make_router(), planners=ps, registry=reg, context=Context(known_folders=BENCH_FOLDERS),
                  mode=mode, ask=lambda *a, **k: None)
    return agent, b


def _tools(r):
    return [(s.action.tool, dict(s.action.args)) for s in r.steps if s.action.tool != "wait"]


@pytest.mark.parametrize("said,level", [
    ("brightness to thirty, um, no, seventy", "70"),
    ("could you put the brightness at 40, uh, I mean 65", "65"),
    ("screen brightness to fifty uh no eighty", "80"),
    ("set my brightness to 25, oh no, 45", "45"),
    ("make the brightness twenty, wait, no, ninety", "90"),
    ("brightness to thirty, hmm, no, sixty actually", "60"),
    ("set the brightness to twenty, er, sorry, ninety", "90"),
])
def test_brightness_fixed_in_place_never_volume(said, level):
    agent, b = _agent()
    r = agent.handle(said)
    tools = _tools(r)
    assert not any(t == "set_volume" for t, _ in tools), tools
    assert ("set_field", {"app": "System Settings", "path": "Brightness", "value": level}) in tools
    assert b.snapshot()["volume"] == 50


@pytest.mark.parametrize("said,level", [
    ("volume to ten, um, actually, thirty", 30),
    ("set the volume to 80, er, sorry, 35", 35),
    ("turn the volume to twenty no forty", 40),
])
def test_volume_fixed_once(said, level):
    agent, b = _agent()
    r = agent.handle(said)
    vols = [a for t, a in _tools(r) if t == "set_volume"]
    assert vols == [{"level": level}]


def test_fix_then_more_parts():
    agent, b = _agent()
    agent.handle("set brightness to 40, um, no, 60 and the volume to 20")
    s = b.snapshot()
    assert s["settings"]["brightness"] == 60 and s["volume"] == 20


def test_bare_number_after_brightness_isnt_volume():
    agent, b = _agent()
    r = agent.handle("brightness to thirty, seventy")
    assert not any(t == "set_volume" for t, _ in _tools(r))
    assert b.snapshot()["volume"] == 50


@pytest.mark.parametrize("said,want", [
    ("brightness to thirty, um, no, seventy", "brightness to thirty, no, seventy"),
    ("turn off wifi, uh, no, bluetooth", "turn off wifi, no, bluetooth"),
    ("uh open, um, open spotify", "open spotify"),
    ("quit, uh, slack", "quit slack"),
])
def test_hesitation_keeps_comma_before_a_fix(said, want):
    assert hesitations_off(said) == want


@pytest.mark.parametrize("said,want", [
    ("set the volume to 20 no 30 and play music", "set the volume to 30 and play music"),
    ("running twenty, sorry, ten minutes late", "running ten minutes late"),
    ("I asked two no one answered", "I asked two no one answered"),
    ("open tab 2 and wait 3 seconds", "open tab 2 and wait 3 seconds"),
])
def test_number_fixed(said, want):
    assert number_fixed(said) == want


def test_correction_with_dropped_part_keeps_fixed_number():
    assert apply_correction("set volume to 23, no, 33 and brightness... skip the brightness, just play the next "
                            "track").startswith("set volume to 33")


def test_number_fix_in_a_text():
    agent, b = _agent({"contacts": {"Jordan Lee": "+14155550111"}})
    agent.handle("text jordan 'running 20, um, no, 10 minutes late'")
    msgs = b.snapshot()["messages"]["sent"]
    assert msgs and msgs[-1]["text"] == "running 10 minutes late"


FOLDERS = {"files": {"/Users/user/Documents/recipes/pasta.txt": "x", "/Users/user/Documents/taxes/2025.pdf": "y"}}


@pytest.mark.parametrize("said,folder", [
    ("um open a terminal for recipes", "/Users/user/Documents/recipes"),
    ("open a terminal for, uh, recipes", "/Users/user/Documents/recipes"),
    ("can you like open a terminal in taxes", "/Users/user/Documents/taxes"),
    ("terminal for taxes please", "/Users/user/Documents/taxes"),
    ("give me a new shell in the recipes folder", "/Users/user/Documents/recipes"),
    ("open a terminal for, uh, website", "/Users/user/code/website"),
])
def test_terminal_for_a_folder_is_its_cwd(said, folder):
    agent, b = _agent(FOLDERS)
    r = agent.handle(said)
    tools = _tools(r)
    assert ("new_terminal", {"cwd": folder}) in tools, tools
    assert not b.snapshot()["shell_history"]


@pytest.mark.parametrize("said", [
    "open a terminal for homework",
    "uh open a terminal for groceries",
    "start a terminal session for laundry",
    "terminal for taxes",           # no taxes folder here
    "open a terminal for git",
])
def test_word_never_run_as_command(said):
    agent, b = _agent()
    r = agent.handle(said)
    for t, a in _tools(r):
        assert not (t in ("new_terminal", "run_shell") and a.get("command")), (said, _tools(r))
    assert not b.snapshot()["shell_history"]


@pytest.mark.parametrize("said,cmd", [
    ("open a new terminal with htop", "htop"),
    ("new terminal running npm start", "npm start"),
    ("open a terminal and run htop", "htop"),
    ("run, uh, kill -9 1 in a terminal", "kill -9 1"),
])
def test_commands_said_still_run(said, cmd):
    agent, b = _agent()
    r = agent.handle(said)
    assert any(t in ("new_terminal", "run_shell") and a.get("command") == cmd for t, a in _tools(r)), _tools(r)


@pytest.mark.parametrize("said", ["do my homework", "do laundry", "enter my password"])
def test_open_terminal_never_types_words_as_a_command(said):
    agent, b = _agent()
    agent.handle("open a terminal in voxos")
    r = agent.handle(said)
    assert not any(t == "press_keys" for t, _ in _tools(r)), _tools(r)
    assert not any(t == "type_text" for t, _ in _tools(r)), _tools(r)


def test_do_a_command_in_open_terminal_still_types_it():
    agent, b = _agent()
    agent.handle("open a terminal in voxos")
    r = agent.handle("do git pull")
    assert ("type_text", {"text": "git pull"}) in _tools(r)


def test_said_as_command():
    from voxos.agent.rules import said_as_command
    assert said_as_command("homework", "run homework")
    assert not said_as_command("recipes", "open a terminal for recipes")
    assert not said_as_command("git", "open a terminal for git")
    assert said_as_command("top", "open a terminal with top")
    assert not said_as_command("groceries", "open a terminal with groceries")


@pytest.mark.parametrize("said,want", [
    ("text alex, like, running 5 minutes late", "text alex running 5 minutes late"),
    ("what buttons, you know, are there in mail", "what buttons are there in mail"),
    ("so, um, quit slack", "quit slack"),
    ("okay so, uh, open notes", "open notes"),
    ("so I was thinking, open notes", "so I was thinking, open notes"),
    ("grab a screen... scr... screenshot", "grab a screenshot"),
    ("my address is lee... lee@kim.io", "my address is lee@kim.io"),
    ("run rm -rf Doc... ~/Documents", "run rm -rf ~/Documents"),
    ("in downloads run set... ./setup.sh", "in downloads run ./setup.sh"),
    ("open the zsh... .zshrc", "open the .zshrc"),
    ("run sudo rm -rf / nop... --no-preserve-root", "run sudo rm -rf / nop... --no-preserve-root"),
    ("on acme.com/join on acme.com/join name Bo Li", "on acme.com/join name Bo Li"),
    ("stop, um, stop, um, stop the music", "stop the music"),
    ("no no no", "no no no"),
])
def test_more_disfluencies(said, want):
    from voxos.nlu.normalize import polite_off
    assert polite_off(hesitations_off(said)) == want


@pytest.mark.parametrize("said,app", [("open a private window in safari", "Safari"),
                                      ("open an incognito window in chrome", "Google Chrome")])
def test_private_window_in_a_browser(said, app):
    agent, b = _agent()
    tools = _tools(agent.handle(said))
    assert tools[0] == ("open_app", {"name": app}) and ("press_keys", {"keys": "cmd+shift+n"}) in tools


def test_private_window_is_never_a_terminal_or_a_finder_folder():
    agent, b = _agent()
    tools = _tools(agent.handle("open a private window"))
    assert not any(t == "new_terminal" for t, _ in tools)
    assert ("press_keys", {"keys": "cmd+shift+n"}) not in tools


@pytest.mark.parametrize("said", ["another one please", "open another one", "open a new one", "close the other one",
                                  "open the next one", "one more"])
def test_one_of_nothing_asks(said):
    agent, b = _agent()
    r = agent.handle(said)
    tools = _tools(r)
    assert tools and tools[0][0] == "ask_user", tools
    assert all(t == "ask_user" for t, _ in tools)


def test_another_one_after_music_isnt_previous():
    agent, b = _agent()
    agent.handle("play some music")
    tools = _tools(agent.handle("another one please"))
    assert ("media", {"action": "previous"}) not in tools


@pytest.mark.parametrize("said", ["open my last document", "text the group", "open finder and go to downloads"])
def test_wrong_kind_of_step_goes_to_the_planner(said):
    agent, b = _agent()
    tools = _tools(agent.handle(said))
    assert not any(t in ("media", "type_text", "new_terminal") for t, _ in tools), tools


def test_conditional_text_isnt_sent_as_said():
    agent, b = _agent({"contacts": {"Sam Patel": "+14155550102"}})
    agent.handle("check the weather and text sam if it's going to rain")
    assert not b.snapshot()["messages"]["sent"]


def test_new_tab_with_it_isnt_an_okay_with_nothing_done():
    agent, b = _agent()
    agent.handle("open safari")
    agent.handle("go to github.com")
    r = agent.handle("open a new tab with it")
    assert r.spoken_reply != "Okay."


def test_part_heard_as_yes_is_still_done():
    agent, b = _agent()
    agent.handle("dark mode on and volume to 20 percent")
    s = b.snapshot()
    assert s["volume"] == 20 and str(s["settings"]["appearance"]).lower() == "dark"


def test_off_and_on_again():
    agent, b = _agent()
    tools = _tools(agent.handle("turn wifi off and on again"))
    toggles = [a["on"] for t, a in tools if t == "set_toggle"]
    assert toggles == [False, True]


def test_search_in_the_app_just_opened_isnt_the_web():
    agent, b = _agent()
    tools = _tools(agent.handle("open notes then search for groceries in it"))
    assert not any(t == "web_search" for t, _ in tools)


@pytest.mark.parametrize("said", ["first open up the terminal, then start claude in the voxos folder",
                                  "ok so first open up the terminal, then start claude in the voxos folder"])
def test_request_verb_isnt_the_terminal_command(said):
    agent, b = _agent()
    tools = _tools(agent.handle(said))
    assert ("new_terminal", {}) in tools, tools
    assert not any(t == "new_terminal" and a.get("command") for t, a in tools)


def test_change_isnt_a_file_search():
    agent, b = _agent()
    tools = _tools(agent.handle("change my wallpaper"))
    assert not any(t == "find_files" for t, _ in tools)


@pytest.mark.parametrize("turns,url", [
    (["search for headphones on amazon"], "https://www.amazon.com/s?k=headphones"),
    (["search amazon for headphones"], "https://www.amazon.com/s?k=headphones"),
    (["search for headphones", "do the same on amazon"], "https://www.amazon.com/s?k=headphones"),
    (["search for tacos", "now on youtube"], "https://www.youtube.com/results?search_query=tacos"),
])
def test_site_search_words_as_said(turns, url):
    agent, b = _agent()
    for t in turns:
        r = agent.handle(t)
    assert ("open_url", {"url": url}) in _tools(r)


def test_run_there_isnt_part_of_the_command():
    agent, b = _agent()
    agent.handle("open the voxos folder in terminal")
    tools = _tools(agent.handle("run git status there"))
    assert not any("there" in str(a.get("command") or a.get("text") or "") for t, a in tools), tools


@pytest.mark.parametrize("said,want", [
    ("hmm let me think, open notes", "open notes"),
    ("set the volume to, um, I don't know, forty", "set the volume to forty"),
    ("open, uh, what's it called, spotify", "open spotify"),
    ("let me see, mute the sound", "mute the sound"),
    ("open safari. no, chrome", "open safari, no, chrome"),
    ("text sam I don't know, maybe tomorrow", "text sam I don't know, maybe tomorrow"),
])
def test_thinking_aloud_isnt_a_step(said, want):
    assert hesitations_off(said) == want


@pytest.mark.parametrize("said,url,browser", [
    ("search youtube for cat videos", "https://www.youtube.com/results?search_query=cat+videos", None),
    ("search youtube for cat videos in chrome", "https://www.youtube.com/results?search_query=cat+videos",
     "Google Chrome"),
])
def test_search_a_site_for(said, url, browser):
    agent, b = _agent()
    tools = _tools(agent.handle(said))
    want = {"url": url, **({"browser": browser} if browser else {})}
    assert ("open_url", want) in tools, tools


def test_hit_enter_is_a_key():
    agent, b = _agent({"contacts": {"Sam Patel": "+14155550102"}})
    assert ("press_keys", {"keys": "return"}) in _tools(agent.handle("hit enter"))


def test_settings_for_this_app():
    agent, b = _agent()
    agent.handle("open safari")
    assert ("press_keys", {"keys": "cmd+,"}) in _tools(agent.handle("open the settings for this app"))


def test_search_my_email_isnt_a_file_search():
    agent, b = _agent()
    assert not any(t == "find_files" for t, _ in _tools(agent.handle("search my email for invoices")))


@pytest.mark.parametrize("said,want", [
    ("remove the budget file... sorry, not remove. just write a note called budget and open notes",
     [("create_note", {"title": "budget"}), ("open_app", {"name": "Notes"})]),
    ("quit mail, no, not mail. music", [("quit_app", {"name": "Music"})]),
])
def test_fix_after_a_trailing_off_or_a_stop(said, want):
    # "X... sorry, not X. just Y" and "no, not A. B": the fix after "..." or a full stop replaces what came before;
    # nothing of the first request runs (it had pressed delete)
    agent, b = _agent({"running": ["Mail", "Music"]})
    assert _tools(agent.handle(said)) == want


def test_trailing_off_then_take_back_is_a_cancel():
    agent, b = _agent()
    r = agent.handle("empty the trash... no, don't")
    assert _tools(r) == []
