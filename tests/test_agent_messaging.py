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
    ("Text John Hey are you free", ("John", "Hey are you free?")),   # D3: a question after a greeting
    ("send a text to Sara: dinner is ready", ("Sara", "dinner is ready")),
    ("Send Sara a message that dinner is ready", ("Sara", "dinner is ready")),
    ("iMessage dad, call me when you can", ("dad", "call me when you can")),
    ("Can you text Arsalan I'll be there in 5?", ("Arsalan", "I'll be there in 5")),
])
def test_parse_message(said, want):
    assert parse_message(said) == want


@pytest.mark.parametrize("said", ["open text edit", "type text hello", "text", "Text?", "open messages",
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

        def running_apps(self):
            return ["Contacts"]

        def run_applescript(self, script, timeout=20):
            scripts.append(script)
            return "Arsalan Khan\t+15551234567" if "Contacts" in script else ""

    assert M().send_message("Arsalan", "hi") == "Arsalan Khan (+15551234567)"
    assert any("Contacts" in x for x in scripts) and 'send "hi" to participant "+15551234567"' in scripts[-1]
    scripts.clear()
    assert M().send_message("+1 555 123 4567", "yo") == "+1 555 123 4567"
    assert not any("Contacts" in x for x in scripts)       # a number needs no Contacts lookup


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

        def running_apps(self):
            return ["Contacts"]

        def run_applescript(self, script, timeout=20):
            scripts.append(script)
            if "Contacts" in script and '"Arsalan Khan"' in script:
                return "Arsalan Khan\t+15551234567"
            return ""

    assert M().send_message("Arsalon", "hi") == "Arsalan Khan (+15551234567)"


def test_glued_name_and_message_are_split():
    """Live: Whisper wrote 'text Arsalanhi'."""
    from voxos.agent.messaging import parse_message
    assert parse_message("text Arsalanhi", ["Arslan Ahmed", "Nikhil Rao"]) == ("Arsalan", "hi")
    assert parse_message("text Nikhilyo", ["Arslan Ahmed", "Nikhil Rao"]) == ("Nikhil", "yo")
    assert parse_message("text Nikhila", ["Nikhil Rao"]) == ("Nikhila", "")     # not every tail is a glued greeting
    assert parse_message("text Arsalanhi", []) == ("Arsalanhi", "")              # no contacts to split against


@pytest.mark.parametrize("said,pre,msg", [
    ("Open iMessages and text Arsalan Hi.", "", ("Arsalan", "Hi")),
    ("open messages then text mom I'm home", "", ("mom", "I'm home")),
    ("open safari and text Arsalan hi", "open safari", ("Arsalan", "hi")),
    ("text mom I'm home and safe", "", ("mom", "I'm home and safe")),
    ("turn the volume down, then message dad call me", "turn the volume down", ("dad", "call me")),
])
def test_text_inside_a_bigger_request(said, pre, msg):
    from voxos.agent.messaging import split_message
    assert split_message(said, ["Arslan Ahmed"]) == (pre, msg)


def test_compound_request_runs_both_parts():
    from voxos.agent.rules import RulePlanner
    from voxos.nlu.router import LocalRouter
    b = SimBackend({"contacts": {"Arslan Ahmed": "+15551234567"}})
    reg = ToolRegistry(b, SafetyPolicy("normal"), confirm=lambda *a: True, sleep=lambda s: None)
    agent = Agent(router=LocalRouter(), planners={"rules": RulePlanner()}, registry=reg, mode="rules")
    r = agent.handle("open safari and text Arsalanhi")
    assert r.success, r.spoken_reply
    assert "Safari" in b.snapshot()["running"]
    assert b.snapshot()["messages"]["sent"] == [{"to": "Arslan Ahmed (+15551234567)", "text": "hi"}]


def test_contacts_is_started_when_it_is_not_running():
    """Live: 'Contacts got an error: Application isn't running (-600)'."""
    from voxos.executors.mac import MacBackend
    calls = []

    class M(MacBackend):
        def __init__(self):
            self.up = False

        def running_apps(self):
            return ["Contacts"] if self.up else []

        def _exec(self, cmd, timeout=10, input=None):
            calls.append(cmd)
            if cmd[:1] == ["open"]:
                self.up = True
            return ""

        def run_applescript(self, script, timeout=20):
            if not self.up:
                raise BackendError("execution error: Application isn't running. (-600)")
            return "Arsalan Khan, Nikhil Rao"

    assert M().contact_names() == ["Arsalan Khan", "Nikhil Rao"]
    assert calls and calls[0][:2] == ["open", "-g"] and "-j" not in calls[0]


def test_text_without_a_message_asks_for_it():
    """Live: 'Open iMessages and text N-I-K-E-L.' then the message came as the next utterance."""
    b = SimBackend({"contacts": {"Nikhil Rao": "+15550000000"}})
    agent, asked = agent_on(b, True)
    agent.ask = lambda q: "Vox, hi there"
    r = agent.handle("Open iMessages and text Nikel.")
    assert r.success and b.snapshot()["messages"]["sent"] == [{"to": "Nikhil Rao (+15550000000)", "text": "hi there"}]
    agent.ask = lambda q: "never mind"
    r = agent.handle("text Nikhil")
    assert not r.success and len(b.snapshot()["messages"]["sent"]) == 1


def test_spelled_names_are_joined():
    from voxos.voice.stt import join_spelled
    assert join_spelled("Open iMessages and text N-I-K-E-L.") == "Open iMessages and text Nikel"
    assert join_spelled("text A.R.S.L.A.N hi") == "text Arslan hi"
    assert join_spelled("open the U-S site") == "open the U-S site"       # two letters: left alone


def test_space_spelled_names_are_joined():
    from voxos.voice.stt import join_spelled
    assert join_spelled("text N I K E L hi") == "text Nikel hi"
    assert join_spelled("I am OK") == "I am OK"


@pytest.mark.parametrize("said,want", [
    ("tell Fawaz he's a dickhead", ("Fawaz", "You're a dickhead")),
    ("text Fawaz that he's a dickhead", ("Fawaz", "You're a dickhead")),
    ("text Fawaz he's a dickhead", ("Fawaz", "You're a dickhead")),        # what people mean almost always
    ("text mom he's here", ("mom", "he's here")),                           # mom + "he": someone else
    ("text dad she just left", ("dad", "she just left")),
    ("text Sara saying he's here", ("Sara", "he's here")),                  # "saying": word for word
    ("text Sara: he's here", ("Sara", "he's here")),                        # pause/colon: word for word
    ("text Nikhil they're here", ("Nikhil", "they're here")),               # "they": usually other people
    ("Text Fawaz, he's a dickhead.", ("Fawaz", "You're a dickhead")),     # recognizers add commas: not a quote
    ("text Fawaz, he needs to call me", ("Fawaz", "You need to call me")),
    ("tell Sara she owes me 20 bucks", ("Sara", "You owe me 20 bucks")),
    ("tell Nikhil his car is blocking mine", ("Nikhil", "Your car is blocking mine")),
    ("send Fawaz a message that he left his keys here", ("Fawaz", "You left your keys here")),
    ("tell Arsalan I'm running late", ("Arsalan", "I'm running late")),
])
def test_reported_speech_becomes_direct(said, want):
    """'tell Fawaz he's a dickhead' should send "You're a dickhead", not "he's a dickhead"."""
    assert parse_message(said) == want


@pytest.mark.parametrize("said", ["tell me a joke", "tell me the time", "tell them I said hi", "tell everyone"])
def test_tell_without_a_recipient_is_not_a_text(said):
    assert parse_message(said) is None


def test_typed_spelled_name_and_dry_run_reply():
    """Live test: typed 'text N-I-K-E-L ...' kept the hyphens; the dry-run reply said 'Sent to [dry run]...'."""
    b = SimBackend({"contacts": {"Nikel Shah": "+15550000001"}})
    reg = ToolRegistry(b, SafetyPolicy("normal"), confirm=lambda *a: True, sleep=lambda s: None, dry_run=True)
    agent = Agent(router=None, planners={}, registry=reg, mode="rules")
    r = agent.handle("text N-I-K-E-L I'm running late")
    assert r.plans[0].actions[0].args == {"to": "Nikel", "text": "I'm running late"}
    assert r.spoken_reply == 'Would send "I\'m running late" to Nikel (dry run).'
    assert b.snapshot()["messages"]["sent"] == []


def test_tell_someone_about_something_asks_what_to_say():
    b = SimBackend({"contacts": {"Sara Kim": "+15550001"}})
    agent, _ = agent_on(b, True)
    questions = []
    agent.ask = lambda q: questions.append(q) or "it starts at 8"
    r = agent.handle("tell Sara about the party")
    assert questions == ["What should I say to Sara?"]
    assert r.success and b.snapshot()["messages"]["sent"] == [{"to": "Sara Kim (+15550001)", "text": "it starts at 8"}]


@pytest.mark.parametrize("said,body", [("text the family dinner's ready", "dinner's ready"),
                                       ("tell the family that dinner is ready", "Dinner is ready"),
                                       ("message family I'm home", "I'm home")])
def test_a_group_chat_said_by_its_name(said, body):
    b = SimBackend({"contacts": {"Sara Kim": "+15550001"}, "chats": {"Family": "chat-1"}})
    agent, _ = agent_on(b, True)
    r = agent.handle(said)
    assert r.success
    sent = b.snapshot()["messages"]["sent"]
    assert len(sent) == 1 and "Family" in sent[0]["to"] and sent[0]["text"] == body


def test_text_him_with_no_one_said_asks_who_once():
    b = SimBackend({"contacts": {"Sara Kim": "+15550001", "John Smith": "+15550002"}})
    agent, _ = agent_on(b, True)
    questions = []
    agent.ask = lambda q: questions.append(q) or "Sara"
    r = agent.handle("text him that I'm running late")
    assert questions == ["Who should I text?"] and r.success
    assert b.snapshot()["messages"]["sent"] == [{"to": "Sara Kim (+15550001)", "text": "I'm running late"}]


def test_text_him_after_texting_someone_is_that_person():
    b = SimBackend({"contacts": {"Sara Kim": "+15550001", "John Smith": "+15550002"}})
    agent, _ = agent_on(b, True)
    agent.ask = lambda q: pytest.fail(f"asked {q!r}")
    agent.handle("text John see you at 8")
    r = agent.handle("ask him if he's bringing the cake")
    assert r.success
    assert b.snapshot()["messages"]["sent"][-1] == {"to": "John Smith (+15550002)",
                                                    "text": "Are you bringing the cake?"}


@pytest.mark.parametrize("answer", [None, "never mind"])
def test_text_him_unanswered_sends_nothing(answer):
    b = SimBackend({"contacts": {"Sara Kim": "+15550001"}})
    agent, _ = agent_on(b, True)
    agent.ask = lambda q: answer
    r = agent.handle("text him that I'm running late")
    assert not r.success and b.snapshot()["messages"]["sent"] == []


def _mail_agent(b, allow):
    from voxos import cli
    from voxos.agent.rules import RulePlanner
    asked = []
    reg = cli.make_registry(b, "normal", confirm=lambda a, *r: asked.append(a) or allow)
    return Agent(router=cli.make_router(), planners={"rules": RulePlanner(folders=[])}, registry=reg, mode="rules",
                 confirm=lambda *a, **k: allow), asked


@pytest.mark.parametrize("allow", [True, False])
def test_email_the_note_just_made(allow):
    b = SimBackend()
    agent, asked = _mail_agent(b, allow)
    agent.handle("make a note called q3 with the body revenue up ten percent, then email it to alice@example.com")
    snap = b.snapshot()
    assert any(n["title"] == "q3" for n in snap["notes"])
    mails = snap["mail"]["sent"] if allow else snap["mail"]["drafts"]
    assert any(m["to"] == "alice@example.com" and m["subject"] == "q3" and "ten percent" in m["body"] for m in mails)
    if not allow:
        assert snap["mail"]["sent"] == []


def test_email_it_later_is_the_note_from_before_and_nothing_else():
    b = SimBackend()
    agent, _ = _mail_agent(b, True)
    agent.handle("make a note called groceries with milk and eggs")
    agent.handle("email it to bob@example.com")
    assert any(m["to"] == "bob@example.com" and m["subject"] == "groceries" and "milk" in m["body"]
               for m in b.snapshot()["mail"]["sent"])
    b2 = SimBackend()
    agent2, _ = _mail_agent(b2, True)
    agent2.handle("open safari")
    agent2.handle("email it to bob@example.com")         # 'it' is Safari, not a note: not this path
    assert b2.snapshot()["mail"]["sent"] == []


def test_several_contacts_that_fit_ask_which_one_then_send_to_the_pick():
    b = SimBackend({"contacts": {"Sara Lee": "+1555000111", "Sara Kim": "+1555000222"}})
    asked = []
    reg = ToolRegistry(b, SafetyPolicy("normal"), confirm=lambda a, *r: True, sleep=lambda s: None)
    agent = Agent(router=None, planners={}, registry=reg, mode="rules", ask=lambda q: asked.append(q) or "Kim")
    r = agent.handle("text Sara hi")
    assert asked == ["Which Sara: Sara Lee or Sara Kim?"]
    sent = b.snapshot()["messages"]["sent"]
    assert r.success and len(sent) == 1 and sent[0]["to"].startswith("Sara Kim")
    agent = Agent(router=None, planners={}, registry=reg, mode="rules", ask=lambda q: None)
    r = agent.handle("text Sara see you")
    assert not r.success and r.spoken_reply == "Okay, I didn't text Sara."
