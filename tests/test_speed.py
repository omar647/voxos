"""Latency work (worker 28): the spoken acknowledgement while the model plans, and what the profiling records."""

from voxos import cli
from voxos.agent.loop import Agent
from voxos.agent.testing import ScriptedPlanner
from voxos.core.types import Action
from voxos.executors.sim import SimBackend
from voxos.voice.session import VoiceSession
from voxos.voice.tts import FakeTTS


def _agent(planner, events):
    b = SimBackend({})
    reg = cli.make_registry(b, "normal", confirm=lambda *a, **k: True)
    return Agent(router=None, planners={planner.name: planner}, registry=reg, mode=planner.name,
                 on_event=lambda k, p: events.append(k))


def test_a_turn_that_waits_on_the_model_emits_thinking_once():
    events: list[str] = []
    llm = ScriptedPlanner("ollama", plans=[[Action("read_ui", {"app": "Finder"})]],
                          replans=[[Action("read_ui", {"app": "Notes"})], None])
    _agent(llm, events).handle("look at finder then notes")
    assert events.count("thinking") == 1
    assert events.index("thinking") < events.index("plan")


def test_a_rules_turn_emits_no_thinking():
    events: list[str] = []
    from voxos.agent.rules import RulePlanner
    b = SimBackend({})
    reg = cli.make_registry(b, "normal", confirm=lambda *a, **k: True)
    agent = Agent(router=None, planners={"rules": RulePlanner()}, registry=reg, mode="rules",
                  on_event=lambda k, p: events.append(k))
    agent.handle("open safari")
    assert "thinking" not in events


def test_the_replan_records_why_it_was_asked():
    events: list[str] = []
    llm = ScriptedPlanner("ollama", plans=[[Action("read_ui", {"app": "Finder"})]], replans=[None])
    _agent(llm, events).handle("look at finder")
    assert llm.replan_cause == "saw read_ui"


class _Agent:
    busy = False


def test_acknowledge_speaks_once_and_not_over_speech_or_a_question():
    tts = FakeTTS(seconds_per_utterance=0.0)
    s = VoiceSession(_Agent(), stt=None, tts=tts)
    s.acknowledge()
    assert tts.spoken == ["On it."]
    s._asking.set()
    s.acknowledge()
    assert tts.spoken == ["On it."]         # a question is waiting for its answer: no "On it." over it
    s._asking.clear()
    tts2 = FakeTTS(seconds_per_utterance=60.0)
    s2 = VoiceSession(_Agent(), stt=None, tts=tts2)
    tts2.speak("Opened Safari.")
    s2.acknowledge()
    assert tts2.spoken == ["Opened Safari."]


def test_a_tab_that_isnt_open_is_said_and_not_planned_again():
    events: list[str] = []
    llm = ScriptedPlanner("ollama", plans=[[Action("close_tab", {"query": "reddit"}),
                                            Action("set_volume", {"level": 30})]],
                          replans=[[Action("close_tab", {"query": "reddit.com"})], None])
    b = SimBackend({})
    b.open_url("github.com")
    reg = cli.make_registry(b, "normal", confirm=lambda *a, **k: True)
    agent = Agent(router=None, planners={"ollama": llm}, registry=reg, mode="ollama",
                  on_event=lambda k, p: events.append(k))
    tr = agent.handle("close the reddit tab and set the volume to 30")
    assert llm.replan_calls == []
    assert b.volume == 30
    assert "reddit" in tr.spoken_reply.lower()


def test_switch_tab_naming_an_app_brings_that_app_forward():
    llm = ScriptedPlanner("ollama", plans=[[Action("switch_tab", {"query": "Mail"})]], replans=[None])
    b = SimBackend({"running": ["Finder", "Mail", "Safari"], "frontmost": "Safari"})
    reg = cli.make_registry(b, "normal", confirm=lambda *a, **k: True)
    agent = Agent(router=None, planners={"ollama": llm}, registry=reg, mode="ollama")
    agent.handle("go over to mail")
    assert b.frontmost == "Mail"
    assert llm.replan_calls == []


def test_one_volume_keeps_what_the_words_say():
    from voxos.agent.prompting import one_volume
    both = [Action("set_volume", {"level": 30, "delta": 10})]
    assert one_volume("set the volume to 30", both)[0].args == {"level": 30}
    assert one_volume("turn it up a bit", both)[0].args == {"delta": 10}
    assert one_volume("volume", [Action("set_volume", {"level": 30, "delta": 0})])[0].args == {"level": 30}
    assert one_volume("volume please", both)[0].args == {"level": 30, "delta": 10}     # neither said: left


def test_a_mismatch_the_words_settle_is_repaired_without_asking_again():
    from voxos.agent.prompting import repairable
    assert repairable("set brightness to 30", [Action("set_volume", {"level": 30})])
    assert repairable("go back to the first tab", [Action("browser_nav", {"action": "back"})])
    # two tabs named: which one Back meant isn't plain from the words, so the model is asked
    assert not repairable("close the youtube tab and go back to the first tab",
                          [Action("browser_nav", {"action": "back"})])
    assert not repairable("make it brighter", [Action("set_volume", {"delta": 10})])

