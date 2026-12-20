"""Worker 62 (D88 bug fix): "share the link X on facebook" shared the words "the link X"; the link said is shared,
and "the link to this page" is the page in front. SimBackend only, rules planner; nothing live."""

from voxos.agent.broad import post_said
from voxos.eval.benchmark import Task, sim_agent_factory


def run(turns, setup=None, confirm="allow"):
    setup = dict(setup or {})
    task = Task(id="t", turns=list(turns), setup=setup, answers=[], confirm=confirm)
    agent, backend = sim_agent_factory("rules")(task)
    results = [agent.handle(t) for t in turns]
    return results, backend.snapshot()


# -- 2. the link said is what is shared ------------------------------------------------------------------------------
def test_post_shares_the_link_said_not_its_name():
    assert post_said("share the link example.org/trail on my facebook")[0] == "example.org/trail"
    assert post_said("post the url https://bikes.example/a on linkedin")[0] == "https://bikes.example/a"
    assert post_said("tweet the link bikes.example/route")[0] == "bikes.example/route"
    assert post_said("share the link to this page on facebook")[0] == "this page"
    assert post_said("post the article about bikes on facebook")[0] == "the article about bikes"   # no link said
    assert post_said("share this on facebook")[0] == "this"


def test_facebook_share_opens_the_link_said():
    _, s = run(["share the link bikes.example/route on facebook"])
    tabs = [t["url"] for t in s["browser"]["tabs"]]
    assert any(u == "https://www.facebook.com/sharer/sharer.php?u=bikes.example%2Froute" for u in tabs), tabs


def test_facebook_share_of_this_page_link_is_the_page():
    setup = {"tabs": [{"url": "https://bikes.example/route", "title": "Route"}], "running": ["Safari"],
             "frontmost": "Safari"}
    _, s = run(["share the link to this page on facebook"], setup)
    assert any("sharer.php?u=https%3A%2F%2Fbikes.example%2Froute" in t["url"] for t in s["browser"]["tabs"])
