"""Texting: 'Text Arsalan hi' must send a message (after a spoken yes), not type 'Arsalan' (the first live run)."""

import pytest

from voxos.agent.loop import Agent
from voxos.agent.messaging import parse_message
from voxos.executors.mac import applescript_quote, contacts_lookup_script, message_script, pick_contact
from voxos.executors.base import BackendError
from voxos.executors.registry import ToolRegistry
from voxos.executors.safety import SafetyPolicy
from voxos.executors.sim import SimBackend


@pytest.mark.parametrize("said,want", [
    ("Text Arsalan Hi.", ("Arsalan", "Hi")),
    ("text arsalan hi", ("arsalan", "hi")),
    ("Text Arsalan saying I'm running late", ("Arsalan", "I'm running late")),
    ("message mom I'm on my way", ("mom", "I'm on my way")),
    ("Text John Smith see you at 8.", ("John Smith", "see you at 8")),
    ("Text John Hey are you free", ("John", "Hey are you free")),
    ("send a text to Sara: dinner is ready", ("Sara", "dinner is ready")),
    ("Send Sara a message that dinner is ready", ("Sara", "dinner is ready")),
    ("iMessage dad, call me when you can", ("dad", "call me when you can")),
    ("Can you text Arsalan I'll be there in 5?", ("Arsalan", "I'll be there in 5")),
])
def test_parse_message(said, want):
    assert parse_message(said) == want


@pytest.mark.parametrize("said", ["open text edit", "type text hello", "text", "text Arsalan", "open messages",
                                  "read my messages", "text editor please", "make a note called text ideas",
                                  "what does the message say"])
def test_not_a_message(said):
    assert parse_message(said) is None


def agent_on(b, answer):
    asked = []
    reg = ToolRegistry(b, SafetyPolicy("normal"), confirm=lambda a, *r: asked.append(a) or answer,
                       sleep=lambda s: None)
    return Agent(router=None, planners={}, registry=reg, mode="rules"), asked


def test_text_is_confirmed_then_sent():
    b = SimBackend({"contacts": {"Arsalan Khan": "+15551234567"}})
    agent, asked = agent_on(b, True)
    r = agent.handle("Text Arsalan Hi.")
    assert r.success and len(asked) == 1 and asked[0].tool == "send_message"     # always asks, even in normal mode
    assert b.snapshot()["messages"]["sent"] == [{"to": "Arsalan Khan (+15551234567)", "text": "Hi"}]
    assert "Arsalan Khan" in r.spoken_reply
    assert b.snapshot()["typed"] == []                                           # the old bug: it typed 'Arsalan'


def test_declined_text_is_not_sent():
    b = SimBackend({"contacts": {"Arsalan Khan": "+15551234567"}})
    agent, _ = agent_on(b, False)
    r = agent.handle("Text Arsalan Hi.")
    assert not r.success and b.snapshot()["messages"]["sent"] == []


def test_unknown_or_ambiguous_contact_is_reported():
    b = SimBackend({"contacts": {"Sara Lee": "+1555000111", "Sara Kim": "+1555000222"}})
    agent, _ = agent_on(b, True)
    r = agent.handle("text Bob hi")
    assert not r.success and b.snapshot()["messages"]["sent"] == []
    r = agent.handle("text Sara hi")
    assert not r.success and "Sara Lee" in r.spoken_reply and b.snapshot()["messages"]["sent"] == []


def test_strict_policy_also_confirms():
    b = SimBackend()
    asked = []
    reg = ToolRegistry(b, SafetyPolicy("strict"), confirm=lambda a, *r: asked.append(a) or True, sleep=lambda s: None)
    Agent(router=None, planners={}, registry=reg, mode="rules").handle("text 5551234567 hello")
    assert asked and b.snapshot()["messages"]["sent"][0]["text"] == "hello"


# -- the Mac side, without touching Messages ------------------------------------------------------------------------

def test_pick_contact():
    out = "Arsalan Khan\t+1 (555) 123-4567\nArsalan Khan\tarsalan@example.com"
    assert pick_contact("Arsalan", out) == ("Arsalan Khan", "+1 (555) 123-4567")
    assert pick_contact("Arsalan", "Arsalan Khan\tarsalan@example.com") == ("Arsalan Khan", "arsalan@example.com")
    with pytest.raises(BackendError, match="no contact"):
        pick_contact("Bob", "")
    with pytest.raises(BackendError, match="several contacts"):
        pick_contact("Sara", "Sara Lee\t+1\nSara Kim\t+2")
    assert pick_contact("Sara Lee", "Sara Lee\t+1\nSara Lee-Kim\t+2") == ("Sara Lee", "+1")


def test_scripts_quote_untrusted_text():
    evil = 'hi" & (do shell script "rm -rf ~") & "'
    s = message_script("+15551234567", evil)
    assert f"send {applescript_quote(evil)} to" in s and '"hi" &' not in s      # stays one string literal
    assert 'participant "+15551234567"' in s
    assert 'whose name contains "O\\"Neil"' in contacts_lookup_script('O"Neil')


def test_mac_send_message_resolves_then_sends():
    from voxos.executors.mac import MacBackend
    scripts = []

    class M(MacBackend):
        def __init__(self):
            pass

        def run_applescript(self, script):
            scripts.append(script)
            return "Arsalan Khan\t+15551234567" if "Contacts" in script else ""

    assert M().send_message("Arsalan", "hi") == "Arsalan Khan (+15551234567)"
    assert "Contacts" in scripts[0] and 'send "hi" to participant "+15551234567"' in scripts[1]
    scripts.clear()
    assert M().send_message("+1 555 123 4567", "yo") == "+1 555 123 4567"
    assert len(scripts) == 1                    # a number needs no Contacts lookup


def test_misheard_name_matches_the_closest_contact():
    """Live: Whisper wrote 'ARSALON' / 'Arslan'; an exact-substring lookup found nobody."""
    b = SimBackend({"contacts": {"Arsalan Khan": "+15551234567", "Nikhil Rao": "+15550000000"}})
    agent, _ = agent_on(b, True)
    assert agent.handle("Text ARSALON hi").success
    assert agent.handle("text Nikil see you soon").success
    sent = b.snapshot()["messages"]["sent"]
    assert [m["to"] for m in sent] == ["Arsalan Khan (+15551234567)", "Nikhil Rao (+15550000000)"]
    assert not agent.handle("text Bob hi").success


def test_mac_fuzzy_lookup_when_no_exact_match():
    from voxos.executors.mac import MacBackend
    scripts = []

    class M(MacBackend):
        def __init__(self):
            self._contact_names = ["Arsalan Khan", "Nikhil Rao"]

        def run_applescript(self, script):
            scripts.append(script)
            if "Contacts" in script and '"Arsalan Khan"' in script:
                return "Arsalan Khan\t+15551234567"
            return ""

    assert M().send_message("Arsalon", "hi") == "Arsalan Khan (+15551234567)"
