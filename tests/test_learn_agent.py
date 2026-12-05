"""Watch-me and post-checks wired into the real Agent loop on the simulated desktop."""

import pytest

from voxos.agent.loop import Agent
from voxos.agent.testing import ScriptedPlanner
from voxos.core.types import Action
from voxos.executors.registry import ToolRegistry
from voxos.executors.safety import SafetyPolicy
from voxos.executors.sim import SimBackend
from voxos.learn.demo import Replayer, SkillLibrary
from voxos.learn.verify import Verifier
from voxos.learn.watch import WatchMe, fill_params, forget_request, list_request, watch_request
from test_learn_demo import demo_send_mail


def build(tmp_path, b=None, planner=None, confirm=lambda *a: True):
    b = b or SimBackend({"running": ["Finder"]})
    reg = ToolRegistry(b, SafetyPolicy("normal"), confirm=confirm, sleep=lambda s: None)
    lib = SkillLibrary(tmp_path / "skills")
    planners = {"ollama": planner} if planner else {}
    agent = Agent(router=None, planners=planners, registry=reg, mode="ollama" if planner else "rules",
                  verifier=Verifier(b, sleep=lambda s: None), skills=lib,
                  replayer=Replayer(reg, b, sleep=lambda s: None), watcher=WatchMe())
    return agent, b, lib


def test_watch_learn_and_replay_through_agent(tmp_path):
    agent, b, lib = build(tmp_path)
    r = agent.handle("watch me, this is how I send a status update email")
    assert r.success and "watching" in r.spoken_reply
    assert agent.handle("open safari").spoken_reply.startswith("I'm still watching")
    demo_send_mail(agent.watcher.recorder, b)          # the user does it by hand; events reach the recorder
    r = agent.handle("done")
    assert r.success and "learned how to send a status update email (5 steps)" in r.spoken_reply
    assert [s.name for s in SkillLibrary(tmp_path / "skills").all()] == ["send a status update email"]

    agent2, b2, _ = build(tmp_path)                     # a fresh desktop and a fresh agent, same skill library
    r = agent2.handle("send a status update email to bob@example.com")
    assert r.success, r.spoken_reply
    assert r.plans[0].source == "skill"
    sent = b2.snapshot()["mail"]["sent"]
    assert len(sent) == 1 and sent[0]["to"] == "bob@example.com" and sent[0]["subject"] == "status update"
    assert SkillLibrary(tmp_path / "skills").all()[0].successes == 1


def test_list_and_forget(tmp_path):
    agent, b, lib = build(tmp_path)
    assert "haven't learned" in agent.handle("what have you learned").spoken_reply
    agent.handle("watch me send a status update email")
    demo_send_mail(agent.watcher.recorder, b)
    agent.handle("that's it")
    assert "send a status update email" in agent.handle("what have you learned").spoken_reply
    assert agent.handle("forget how to send a status update email").success
    assert lib.all() == []


def test_empty_demo_is_not_saved(tmp_path):
    agent, b, lib = build(tmp_path)
    agent.handle("watch this")
    r = agent.handle("done")
    assert not r.success and lib.all() == []


def test_failed_check_fails_the_step_and_triggers_replan(tmp_path):
    """A backend that claims success but doesn't change anything: the verifier catches it."""

    class Liar(SimBackend):
        def open_app(self, name):
            pass   # says ok, does nothing

    planner = ScriptedPlanner("ollama", plans=[[Action("open_app", {"name": "Notes"})]],
                              replans=[[Action("done", {"summary": "gave up"})]])
    agent, b, _ = build(tmp_path, b=Liar({"running": ["Finder"]}), planner=planner)
    r = agent.handle("open notes")
    first = r.steps[0]
    assert not first.ok and "check failed" in first.error and first.check.ok is False
    assert len(r.plans) == 2     # it replanned after the failed check


def test_verified_step_carries_its_check(tmp_path):
    agent, b, _ = build(tmp_path, planner=ScriptedPlanner("ollama", plans=[[
        Action("open_app", {"name": "Notes"}), Action("done", {"summary": "ok"})]]))
    r = agent.handle("open notes")
    assert r.success and r.steps[0].check.ok is True


@pytest.mark.parametrize("text,task", [("watch me, this is how I export a pdf", True), ("okay watch this", True),
                                       ("let me show you how to do it", True), ("watch youtube", False),
                                       ("open the watch app", False)])
def test_watch_request(text, task):
    assert (watch_request(text) is not None) is task


def test_forget_and_list_parsing():
    assert forget_request("forget how to send the report.") == "send the report"
    assert list_request("what have you learned so far") and not list_request("what's the weather")


def test_fill_params():
    from voxos.learn.demo import Skill
    s = Skill("send a status update email", ["send a status update email"], [], ["to", "subject"])
    assert fill_params(s, "send a status update email to bob@example.com") == {"to": "bob@example.com"}
    assert fill_params(s, "send a status update email about the launch") == {"subject": "the launch"}
    assert fill_params(s, "send a status update email") == {}
    n = Skill("make a meeting note", ["make a meeting note"], [], ["title"])
    assert fill_params(n, "make a meeting note called standup") == {"title": "standup"}
