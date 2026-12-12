"""Forms, round 6: the form asked about (what's in it, what's still empty), "do the same on <another page>", and a
word in the page's address isn't a word said to send it ("... on news.example.com/subscribe" only fills it)."""

from voxos import cli
from voxos.agent.compose import web_form_steps
from voxos.eval.benchmark import Task, sim_agent_factory

FACTORY = sim_agent_factory("rules", router=cli.make_router(), planners={})
APPLY = {"web_forms": {"example.com/apply": {"fields": ["Name", "Email", "Phone"], "submit": "Apply"}}}


def _run(turns, setup=None):
    agent, b = FACTORY(Task.from_dict({"id": "t", "turns": turns, "setup": setup or {}}))
    replies = [agent.handle(t).spoken_reply for t in turns]
    return b.snapshot(), replies


def test_what_is_still_empty_and_the_whole_form():
    snap, replies = _run(["on example.com/apply put name Lin Ma and email lin@ma.io but don't submit",
                          "what's still empty?", "read me back the form"], APPLY)
    assert replies[1] == "The Phone field is still empty."
    assert "Name: Lin Ma" in replies[2] and "lin@ma.io" in replies[2] and "Phone: empty" in replies[2]
    assert not snap["forms"]["submitted"]


def test_do_the_same_on_another_page():
    setup = {"web_forms": {"example.com/signup": {"fields": ["Name", "Email"], "submit": "Sign Up"},
                           "example.org/join": {"fields": ["Name", "Email"], "submit": "Join"}}}
    snap, _ = _run(["sign me up on example.com/signup as Ana Lim, ana@lim.io", "now do the same on example.org/join"],
                   setup)
    assert [s["form"] for s in snap["forms"]["submitted"]] == ["example.com/signup", "example.org/join"]
    assert snap["forms"]["submitted"][1]["values"] == {"Name": "Ana Lim", "Email": "ana@lim.io"}


def test_a_word_of_the_address_does_not_send_it():
    steps = web_form_steps("put my email jo@ko.io in the newsletter signup on news.example.com/subscribe")
    assert [a.tool for a in steps] == ["open_url", "wait", "fill_form"]
    steps = web_form_steps("subscribe jo@ko.io on news.example.com/subscribe")
    assert steps[-1].tool == "press_keys"
