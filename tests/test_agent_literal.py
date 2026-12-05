"""Do what was said, step by step: 'open X (in <browser>) and ask/type Y'. No app- or site-specific shortcuts."""

import pytest

from voxos.agent.literal import literal_steps
from voxos.agent.loop import Agent
from voxos.agent.rules import SITES
from voxos.executors.registry import ToolRegistry
from voxos.executors.safety import SafetyPolicy
from voxos.executors.sim import SimBackend

INSTALLED = ["Notes", "Safari", "Google Chrome", "Claude", "Messages", "Terminal"]


def steps(text):
    s = literal_steps(text, INSTALLED, SITES)
    return [(a.tool, a.args) for a in s] if s else None


def test_chatgpt_in_chrome_is_typed_and_sent_like_a_person_would():
    assert steps("open chatgpt on chrome and ask it hi hows opengrid doing") == [
        ("open_url", {"url": "https://chatgpt.com", "browser": "Google Chrome"}), ("wait", {"seconds": 3.0}),
        ("type_text", {"text": "hi hows opengrid doing"}), ("press_keys", {"keys": "return"})]


@pytest.mark.parametrize("said,first,submit", [
    ("open notes and type groceries", ("open_app", {"name": "Notes"}), False),          # "type" only types
    ("open claude and tell it good morning", ("open_app", {"name": "Claude"}), True),   # the installed app
    ("open claude in safari and ask it what is mcp", ("open_url", {"url": "https://claude.ai", "browser": "Safari"}), True),
    ("open perplexity and ask b200 prices", ("open_url", {"url": "https://www.perplexity.ai"}), True),
    ("go to example.org in chrome and write hello", ("open_url", {"url": "example.org", "browser": "Google Chrome"}), False),
])
def test_any_app_or_site(said, first, submit):
    got = steps(said)
    assert got[0] == first and got[2][0] == "type_text" and (got[-1] == ("press_keys", {"keys": "return"})) == submit


@pytest.mark.parametrize("said", ["open safari", "open notes", "open the pod bay doors and ask hal",
                                  "open youtube in chrome and search for lofi"])
def test_other_shapes_are_left_to_the_planners(said):
    assert steps(said) is None


def test_agent_runs_the_literal_steps_and_never_starts_claude_code():
    """Live: 'open chatgpt on chrome and ask it ...' made the local LLM start a Claude Code session in a folder."""
    b = SimBackend()
    reg = ToolRegistry(b, SafetyPolicy("normal"), confirm=lambda *a: True, sleep=lambda s: None)
    r = Agent(router=None, planners={}, registry=reg, mode="rules").handle(
        "open chatgpt on chrome and ask it hi hows opengrid doing")
    snap = b.snapshot()
    assert r.success and snap["claude_sessions"] == []
    assert any("chatgpt.com" in t["url"] for t in snap["browser"]["tabs"]) and "Google Chrome" in snap["running"]
    assert any("hi hows opengrid doing" in t["text"] for t in snap["typed"])
    assert snap["keys"][-1]["combo"] == "return"


def test_text_goes_to_a_messages_group_chat_first():
    """Live: 'send pariti a text ...' — Pariti is a group chat in Messages, not a contact."""
    b = SimBackend({"chats": {"Pariti": "any;+;chat1"}, "contacts": {"Parit Shah": "+15550000009"}})
    reg = ToolRegistry(b, SafetyPolicy("normal"), confirm=lambda *a: True, sleep=lambda s: None)
    r = Agent(router=None, planners={}, registry=reg, mode="rules").handle("send pariti a text saying yo wasup - vox")
    assert r.success and b.snapshot()["messages"]["sent"] == [{"to": "Pariti (group chat)", "text": "yo wasup - vox"}]


def test_mac_sends_to_the_group_chat_by_id():
    from voxos.executors.mac import MacBackend
    scripts = []

    class M(MacBackend):
        def __init__(self):
            pass

        def running_apps(self):
            return ["Messages", "Contacts"]

        def run_applescript(self, script, timeout=20):
            scripts.append(script)
            if "repeat with c in chats" in script:
                return "any;+;chat850\tPariti\nany;+;chat9\tFamily"
            return ""

    assert M().send_message("pariti", "yo wasup - vox") == "Pariti (group chat)"
    assert 'send "yo wasup - vox" to chat id "any;+;chat850"' in scripts[-1]
    assert not any("Contacts" in s for s in scripts)          # nobody opens Contacts to text a group


@pytest.mark.parametrize("said", ["open a terminal in my website folder and run npm run dev",
                                  "open a terminal in my voxos folder", "open the terminal in the opengrid repo"])
def test_folders_and_chained_commands_are_not_click_targets(said):
    """Benchmark regressions: these are terminals in folders, not things to click on a page."""
    from voxos.agent.literal import click_steps
    assert click_steps(said, INSTALLED, SITES) is None


def test_click_chain_on_a_site():
    from voxos.agent.literal import click_steps
    got = [(a.tool, a.args) for a in click_steps("open markets then h100 index tab on opengrid terminal site",
                                                  INSTALLED, SITES)]
    assert got == [("switch_tab", {"query": "opengrid terminal"}), ("click_text", {"target": "markets"}),
                   ("wait", {"seconds": 1.5}), ("click_text", {"target": "h100 index"})]
