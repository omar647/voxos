"""Clarify, round 5: "the link" / "the file" / "that song" with nothing said before, "go to the website", "send the
file to sam", "rename it" with no new name, "text mom or dad ...", and "close it" right after two apps were opened."""

import pytest

from voxos import cli
from voxos.agent import clarify
from voxos.eval.benchmark import Task, sim_agent_factory

FACTORY = sim_agent_factory("rules", router=cli.make_router(), planners={})
C = {"contacts": {"Mom": "+15550100", "Dad": "+15550101", "Sam Lee": "+15550106", "Ana Lim": "+15550107"}}


def _run(turns, setup=None, answers=()):
    agent, b = FACTORY(Task.from_dict({"id": "t", "turns": turns, "setup": setup or {}, "answers": list(answers)}))
    replies = [agent.handle(t).spoken_reply for t in turns]
    return b.snapshot(), replies


@pytest.mark.parametrize("said, asks", [("open the link", "What should I open?"),
                                        ("go to the website", "What should I open?"),
                                        ("play that song", "What should I play?"),
                                        ("send the file to sam", "What should I send, and to whom?")])
def test_a_thing_never_said(said, asks):
    q = clarify.vague_reference(said, None)
    assert q is not None and q.question == asks


def test_open_the_link_after_a_page_is_not_asked():
    snap, _ = _run(["open github.com", "open the link"])
    assert not snap["asked"]


def test_rename_it_asks_the_name():
    snap, _ = _run(["create a file called a.txt on my desktop", "rename it"], answers=["b.txt"])
    assert snap["asked"] and "/Users/user/Desktop/b.txt" in snap["files"]
    assert clarify.rename_bare("rename it", None) is None


def test_recipient_or():
    q = clarify.recipient_or("text mom or dad that I landed", ["Mom", "Dad"])
    assert q.question == "Who should I text: Mom or Dad?"
    assert q.resume("mom") == "text Mom that I landed" and q.resume("both") is None
    assert clarify.recipient_or("text mom or whoever that I landed", ["Mom", "Dad"]) is None
    snap, _ = _run(["text sam or ana that the door is open"], C, answers=["ana"])
    assert [m["to"] for m in snap["messages"]["sent"]] == ["Ana Lim (+15550107)"] or \
        all("Ana" in m["to"] for m in snap["messages"]["sent"])


def test_close_it_after_two_apps():
    snap, _ = _run(["open notes and safari", "close it"], answers=["notes"])
    assert snap["asked"] and "Notes" not in snap["running"] and "Safari" in snap["running"]
    snap, _ = _run(["open notes", "close it"])
    assert not snap["asked"] and "Notes" not in snap["running"]
