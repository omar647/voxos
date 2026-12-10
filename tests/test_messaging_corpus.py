"""Messaging phrasing corpus: what a person says to VoxOS -> who gets the text and what it says.

The message is what a person would actually send: "ask Will if he's coming" sends "Are you coming?" to Will, not
"if he's coming"; "tell Mark I said hi" sends "Hi". Every message still goes through confirmation (send_message is
DANGEROUS); see test_agent_messaging.py for that.
"""

import pytest

from voxos.agent.messaging import parse_message, recipients, split_message

CONTACTS = ["Will Turner", "Mark Lee", "Rose Diaz", "Hunter Shaw", "Arsalan Khan", "Sara Kim", "John Smith"]

CORPUS = [
    # -- ask X if/whether ... -> a direct question to X
    ("ask Will if he's coming", ("Will", "Are you coming?")),
    ("Ask John if he's coming tonight.", ("John", "Are you coming tonight?")),
    ("ask Sara whether she wants pizza", ("Sara", "Do you want pizza?")),
    ("ask mom if she can pick me up", ("mom", "Can you pick me up?")),
    ("ask dad if he has my charger", ("dad", "Do you have my charger?")),
    ("ask Rose if she is free tomorrow", ("Rose", "Are you free tomorrow?")),
    ("ask Hunter if he finished the report", ("Hunter", "Have you finished the report?")),
    ("ask Mark if he left already", ("Mark", "Did you leave already?")),
    ("ask Sara if she's home yet", ("Sara", "Are you home yet?")),
    ("ask John if he wants to get lunch", ("John", "Do you want to get lunch?")),
    ("ask John if he'll be there", ("John", "Will you be there?")),
    ("ask Will if I left my jacket at his place", ("Will", "Did I leave my jacket at his place?")),  # first person: as said
    ("ask Sara if the meeting is still on", ("Sara", "Is the meeting still on?")),
    ("ask Will if we're still on for tonight", ("Will", "Are we still on for tonight?")),
    ("ask Rose if they're coming", ("Rose", "Are they coming?")),
    ("ask mom where she is", ("mom", "Where are you?")),
    ("ask John what time he's coming", ("John", "What time are you coming?")),
    ("ask Sara when she gets off work", ("Sara", "When do you get off work?")),
    ("ask Mark where the keys are", ("Mark", "Where are the keys?")),
    ("ask Hunter what time the game is", ("Hunter", "What time is the game?")),
    ("ask John are you coming", ("John", "Are you coming?")),
    ("ask John is he coming", ("John", "Are you coming?")),
    ("ask Sara: are you coming?", ("Sara", "Are you coming?")),
    ("ask Will to call me", ("Will", "Can you call me?")),
    ("ask dad to pick up milk on his way home", ("dad", "Can you pick up milk on your way home?")),
    ("ask will if hes coming", ("will", "Are you coming?")),                 # no apostrophe from the recognizer
    ("ask John how the meeting went", ("John", "How did the meeting go?")),
    ("ask Will when the game starts", ("Will", "When does the game start?")),
    ("ask John who is coming", ("John", "Who is coming?")),
    ("ask John about dinner", ("John", "What about dinner?")),
    ("ask Mark if he had fun", ("Mark", "Did you have fun?")),
    # -- tell X I said hi / greetings
    ("tell Mark I said hi", ("Mark", "Hi")),
    ("tell Rose I say hello", ("Rose", "Hello")),
    ("tell Will that I said thanks", ("Will", "Thanks")),
    ("tell Arsalan hi from me", ("Arsalan", "Hi")),
    ("tell mom good night", ("mom", "Good night")),
    ("tell Sara happy birthday", ("Sara", "Happy birthday")),
    ("say hi to Hunter", ("Hunter", "Hi")),
    ("say hello to mom for me", ("mom", "Hello")),
    ("say good morning to Rose", ("Rose", "Good morning")),
    ("wish John a happy birthday", ("John", "Happy birthday")),
    ("wish Mark good luck", ("Mark", "Good luck")),
    ("tell Mark I said I'm running late", ("Mark", "I'm running late")),
    # -- let X know ...
    ("let Will know I'm running late", ("Will", "I'm running late")),
    ("let mom know that I got home", ("mom", "I got home")),
    ("Let John know I'll be there in 10 minutes.", ("John", "I'll be there in 10 minutes")),
    ("let Sara know she left her keys here", ("Sara", "You left your keys here")),
    ("can you let Hunter know the meeting moved to 3", ("Hunter", "The meeting moved to 3")),
    # -- tell X to ... / remind X to ...
    ("tell John to call me", ("John", "Can you call me?")),
    ("tell dad to take his pills", ("dad", "Can you take your pills?")),
    ("text Will to call me back", ("Will", "Can you call me back?")),
    ("remind Will to bring the charger", ("Will", "Don't forget to bring the charger")),
    ("remind dad to take his pills", ("dad", "Don't forget to take your pills")),
    ("remind mom to call her sister", ("mom", "Don't forget to call your sister")),
    ("remind Sara that the party is at 8", ("Sara", "Reminder: the party is at 8")),
    ("remind Mark about the meeting", ("Mark", "Don't forget about the meeting")),
    # -- quoted vs reported speech
    ("text Will saying he's late", ("Will", "he's late")),
    ("text Will: he's late", ("Will", "he's late")),
    ("text Will that he's late", ("Will", "You're late")),
    ("tell Will he's late", ("Will", "You're late")),
    ("text Rose saying I love her", ("Rose", "I love her")),
    ("tell Rose I love her", ("Rose", "I love you")),                        # reported speech: the recipient is "you" (D7)
    ("tell John I'll call him later", ("John", "I'll call you later")),
    ("tell Sara I have her keys", ("Sara", "I have your keys")),
    ("tell Sara I saw him at the gym", ("Sara", "I saw you at the gym")),
    ("tell John I saw her", ("John", "I saw you")),
    ("text Arsalan I miss him", ("Arsalan", "I miss him")),
    ("tell Will we met her yesterday", ("Will", "We met you yesterday")),
    ("tell Mark he left his keys", ("Mark", "You left your keys")),        # about the recipient: "his" is theirs
    ("tell Mark that he left his keys at my place", ("Mark", "You left your keys at my place")),
    ("ask Will if he left his jacket here", ("Will", "Did you leave your jacket here?")),
    ("ask Sara if I can borrow his car", ("Sara", "Can I borrow his car?")),
    ("remind Sara that I need his car back", ("Sara", "Reminder: I need his car back")),
    ("tell mom she should call her sister", ("mom", "You should call your sister")),
    ("tell dad I saw her yesterday", ("dad", "I saw her yesterday")),         # dad + "her": someone else
    ("tell mom I miss him", ("mom", "I miss him")),
    ("send Mark a text saying see you soon", ("Mark", "see you soon")),
    ("shoot Rose a text saying on my way", ("Rose", "on my way")),
    ("send a message to Hunter saying the game starts at 7", ("Hunter", "the game starts at 7")),
    ("reply to Sara sounds good", ("Sara", "sounds good")),
    ("text my mom I'm home", ("mom", "I'm home")),
    ("tell my brother I said hi", ("brother", "Hi")),
    ("tell John he should call her", ("John", "You should call her")),     # "he" is John, so "her" is not
    ("text John I know that you're busy", ("John", "I know that you're busy")),
    # -- names that are also words
    ("text Will I'm outside", ("Will", "I'm outside")),
    ("text Mark see you at 5", ("Mark", "see you at 5")),
    ("text Rose happy birthday", ("Rose", "happy birthday")),
    ("text Hunter are you up", ("Hunter", "are you up?")),
    ("message Will Turner I'm here", ("Will Turner", "I'm here")),
    ("text John Will you be home", ("John", "Will you be home?")),
    ("text Will will you be home", ("Will", "will you be home?")),
    ("tell Will I'm on my way", ("Will", "I'm on my way")),
    # -- group chats
    ("text the family group chat I'm home", ("family", "I'm home")),
    ("message the Pariti group saying dinner at 8", ("Pariti", "dinner at 8")),
    ("text my soccer group chat game's cancelled", ("soccer", "game's cancelled")),
    ("send a message to the book club chat: see you Thursday", ("book club", "see you Thursday")),
    # -- third parties stay third parties
    ("text mom he's here", ("mom", "he's here")),
    ("text dad she just left", ("dad", "she just left")),
    ("text Sara they're here", ("Sara", "they're here")),
    ("tell mom Will says hi", ("mom", "Will says hi")),
    ("let dad know he can pick her up at 5", ("dad", "You can pick her up at 5")),
    # -- "text X and ask him ..." is one message
    ("text John and ask him if he's coming", ("John", "Are you coming?")),
    ("message Rose and tell her I'm running late", ("Rose", "I'm running late")),
    # -- ask X for Y -> asking for it
    ("ask Will for the wifi password", ("Will", "Can I get the wifi password?")),
    ("ask mom for her recipe", ("mom", "Can I get your recipe?")),
    ("ask John for a ride", ("John", "Can I get a ride?")),
    # -- noun subjects with a regular past tense: its own participle
    ("ask Sara if the package arrived", ("Sara", "Has the package arrived?")),
    ("ask Mark if the store opened", ("Mark", "Has the store opened?")),
    ("ask dad if the plumber called", ("dad", "Has the plumber called?")),
    ("ask John if the kids finished dinner", ("John", "Have the kids finished dinner?")),
    ("ask Rose if her flight landed", ("Rose", "Has your flight landed?")),
    ("ask John if his car got fixed", ("John", "Did your car get fixed?")),
    ("ask dad if her flight landed", ("dad", "Has her flight landed?")),        # dad isn't "her"
    # -- tell X about Y: the words weren't said, so the agent asks what to say
    ("tell Sara about the party", ("Sara", "")),
    ("let John know about the delay", ("John", "")),
]


@pytest.mark.parametrize("said,want", CORPUS, ids=[c[0] for c in CORPUS])
def test_corpus(said, want):
    assert parse_message(said, CONTACTS) == want


TWO = [
    ("text mom and dad I'm home", ["mom", "dad"], "I'm home"),
    ("text Will and Mark saying dinner's ready", ["Will", "Mark"], "dinner's ready"),
    ("tell Rose and Hunter I said hi", ["Rose", "Hunter"], "Hi"),
    ("text John, Sara and Mark see you at 8", ["John", "Sara", "Mark"], "see you at 8"),
    ("let Will and Sara know I'm running late", ["Will", "Sara"], "I'm running late"),
]


@pytest.mark.parametrize("said,who,text", TWO, ids=[t[0] for t in TWO])
def test_several_recipients(said, who, text):
    to, body = parse_message(said, CONTACTS)
    assert recipients(to) == who and body == text


@pytest.mark.parametrize("said,want", [
    ("text mom I'm home and safe", ("mom", "I'm home and safe")),            # "and" inside the message
    ("text John and I will be late", ("John", "and I will be late")),
])
def test_and_inside_the_message_is_not_a_recipient(said, want):
    to, body = parse_message(said, CONTACTS)
    assert recipients(to) == [want[0]]


NOT_MESSAGES = [
    "remind me to call mom", "remind me at 5 to stretch", "ask me later", "tell me a joke", "say hello",
    "say something", "let me know when it's done", "let's go", "wish me luck", "ask google how tall everest is",
    "ask claude to fix the tests", "tell siri to stop", "text edit", "open messages", "read my messages",
    "let them know", "say hi", "reply to the latest email and say yes",
    "start claude in the voxos folder and ask it to fix the failing tests",
    "read the screen in safari and tell me what it says",
]


@pytest.mark.parametrize("said", NOT_MESSAGES)
def test_not_a_message(said):
    assert parse_message(said, CONTACTS) is None and split_message(said, CONTACTS) is None


def test_inside_a_bigger_request():
    assert split_message("open safari and ask Will if he's coming", CONTACTS) == (
        "open safari", ("Will", "Are you coming?"))
    assert split_message("turn it down then remind dad to call me", CONTACTS) == (
        "turn it down", ("dad", "Don't forget to call me"))


def test_several_recipients_each_confirmed():
    from voxos.agent.loop import Agent
    from voxos.executors.registry import ToolRegistry
    from voxos.executors.safety import SafetyPolicy
    from voxos.executors.sim import SimBackend
    b = SimBackend({"contacts": {"Will Turner": "+1", "Mark Lee": "+2"}})
    asked = []
    reg = ToolRegistry(b, SafetyPolicy("normal"), confirm=lambda a, *r: asked.append(a) or True, sleep=lambda s: None)
    r = Agent(router=None, planners={}, registry=reg, mode="rules").handle("tell Will and Mark I said hi")
    assert r.success, r.spoken_reply
    assert [a.tool for a in asked] == ["send_message", "send_message"]       # each one confirmed
    assert b.snapshot()["messages"]["sent"] == [{"to": "Will Turner (+1)", "text": "Hi"},
                                                {"to": "Mark Lee (+2)", "text": "Hi"}]


def test_declining_one_recipient_still_asks_about_the_next():
    from voxos.agent.loop import Agent
    from voxos.executors.registry import ToolRegistry
    from voxos.executors.safety import SafetyPolicy
    from voxos.executors.sim import SimBackend
    b = SimBackend({"contacts": {"Will Turner": "+1", "Mark Lee": "+2"}})
    answers = iter([False, True])
    reg = ToolRegistry(b, SafetyPolicy("normal"), confirm=lambda a, *r: next(answers), sleep=lambda s: None)
    r = Agent(router=None, planners={}, registry=reg, mode="rules").handle("text Will and Mark hi")
    assert b.snapshot()["messages"]["sent"] == [{"to": "Mark Lee (+2)", "text": "hi"}]
    assert not r.success


@pytest.mark.parametrize("said,want", [
    ("text Sara I'm on my way and then turn the volume down", ("text Sara I'm on my way", "turn the volume down")),
    ("tell Will I'm home, then open slack", ("tell Will I'm home", "open slack")),
    ("text mom happy birthday and then take a screenshot", ("text mom happy birthday", "take a screenshot")),
    ("text John see you soon then search for tacos near me", ("text John see you soon", "search for tacos near me")),
    ("text mom I'm home and then mute", ("text mom I'm home", "mute")),
])
def test_a_request_after_the_message(said, want):
    from voxos.agent.messaging import trailing_request
    assert trailing_request(said, ["Slack", "Safari"]) == want


@pytest.mark.parametrize("said", [
    "text mom I'm home and then I'll call you", "tell John to come over and then call me",
    "text Sara I'll stop by and then open the door for you", "text mom I'm home and turn the volume down",
    "text Will we ate and then played music",
])
def test_the_message_goes_on(said):
    from voxos.agent.messaging import trailing_request
    assert trailing_request(said, ["Slack", "Safari"]) is None


def test_message_then_a_request_runs_both():
    from voxos.agent.loop import Agent
    from voxos.executors.registry import ToolRegistry
    from voxos.executors.safety import SafetyPolicy
    from voxos.executors.sim import SimBackend
    from voxos.agent.rules import RulePlanner
    b = SimBackend({"contacts": {"Sara Kim": "+1"}, "volume": 50})
    reg = ToolRegistry(b, SafetyPolicy("normal"), confirm=lambda a, *r: True, sleep=lambda s: None)
    from voxos import cli
    agent = Agent(router=cli.make_router(), planners={"rules": RulePlanner()}, registry=reg, mode="rules")
    r = agent.handle("text Sara I'm on my way and then turn the volume down")
    assert b.snapshot()["messages"]["sent"] == [{"to": "Sara Kim (+1)", "text": "I'm on my way"}]
    assert b.snapshot()["volume"] < 50 and r.success


@pytest.mark.parametrize("said,want", [
    ("text Siobhan I'm home comma see you soon", ("Siobhan", "I'm home, see you soon")),
    ("text Will are you free tomorrow question mark", ("Will", "are you free tomorrow?")),
    ("text Mark thanks for dinner exclamation point", ("Mark", "thanks for dinner!")),
    ("text Rose I'm on my way period", ("Rose", "I'm on my way.")),
    ("text Rose the period ends Friday", ("Rose", "the period ends Friday")),
    ("text Rose see you at 5, comma, okay", ("Rose", "see you at 5, okay")),
])
def test_spoken_punctuation_in_dictated_text(said, want):
    assert parse_message(said, CONTACTS + ["Siobhan Byrne"]) == want


@pytest.mark.parametrize("heard,who", [("Arcelon", "Arsalan Khan"), ("Nick Hiller", "Nikhila Rao"),
                                       ("Fawas", "Fawaz Haddad")])
def test_misheard_contact_names_sound_alike(heard, who):
    from voxos.executors.mac import closest_names
    assert closest_names(heard, ["Arsalan Khan", "Nikhila Rao", "Fawaz Haddad", "Mark Lee", "Mike Ross"]) == [who]


def test_unrelated_names_do_not_sound_alike():
    from voxos.executors.mac import closest_names
    assert closest_names("Sara", ["Arsalan Khan", "Siobhan Byrne"]) == []
    assert closest_names("Mike", ["Mark Lee"]) == []


def test_a_name_split_in_two_by_the_recognizer_is_joined_back():
    from voxos.agent.loop import Agent
    from voxos.executors.registry import ToolRegistry
    from voxos.executors.safety import SafetyPolicy
    from voxos.executors.sim import SimBackend
    b = SimBackend({"contacts": {"Arsalan Khan": "+1", "Mark Lee": "+2"}})
    reg = ToolRegistry(b, SafetyPolicy("normal"), confirm=lambda a, *r: True, sleep=lambda s: None)
    agent = Agent(router=None, planners={}, registry=reg, mode="rules")
    agent.handle("Text Arcel and I'll be there in 10 minutes.")
    agent.handle("text Mark and I will be late")                # a real contact: "and" stays in the message
    assert b.snapshot()["messages"]["sent"] == [{"to": "Arsalan Khan (+1)", "text": "I'll be there in 10 minutes"},
                                                {"to": "Mark Lee (+2)", "text": "and I will be late"}]
