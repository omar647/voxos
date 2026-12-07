"""LLM chain plans: a dropped or merged part of a chained request is caught (router clauses) and sent back once;
'open a terminal and run X' runs X in that terminal."""

from voxos.agent.ollama import fixup
from voxos.agent.prompting import uncovered_clauses
from voxos.core.types import Action
from voxos.nlu.router import LocalRouter

R = LocalRouter()


def A(tool, **args):
    return Action(tool, args)


def test_run_after_opening_a_terminal_runs_in_it():
    out = fixup([A("new_terminal", cwd="/u/web"), A("run_shell", command="npm run dev")])
    assert [(a.tool, a.args) for a in out] == [("new_terminal", {"command": "npm run dev", "cwd": "/u/web"})]
    out = fixup([A("open_app", name="Terminal"), A("run_shell", command="git status"), A("open_app", name="Safari")])
    assert [(a.tool, a.args) for a in out] == [("new_terminal", {"command": "git status"}),
                                                ("open_app", {"name": "Safari"})]
    out = fixup([A("run_shell", command="ls")])                       # no terminal opened: stays hidden
    assert out[0].tool == "run_shell"


def test_dropped_clause_is_found():
    r = R.parse("open chrome and go to youtube")
    assert uncovered_clauses(r, [A("open_app", name="Google Chrome")])
    assert not uncovered_clauses(r, [A("open_app", name="Google Chrome"), A("open_url", url="https://youtube.com")])


def test_merged_terminals_are_found():
    r = R.parse("open a new terminal and run python3 --version, then open another terminal and run git log")
    one = [A("new_terminal", command="python3 --version"), A("run_shell", command="git log")]
    two = [A("new_terminal", command="python3 --version"), A("new_terminal", command="git log")]
    assert uncovered_clauses(r, one) and not uncovered_clauses(r, two)


def test_recovery_counts_as_covering():
    r = R.parse("open spotify and play music")
    assert uncovered_clauses(r, [A("open_url", url="https://open.spotify.com")]) == ["and play music"]
    assert not uncovered_clauses(r, [A("open_url", url="https://open.spotify.com"), A("media", action="play")])


def test_single_clause_is_never_checked():
    assert uncovered_clauses(R.parse("open safari"), []) == []


def test_context_summary_resolves_references_for_the_llm():
    from voxos.core.context import Context
    c = Context()
    c.observe(A("open_app", name="Safari"))
    c.observe(A("open_app", name="Notes"))
    s = c.summary()
    assert '"it" / "that app" = Notes' in s and '"the other one" = Safari' in s
    assert "References" not in Context().summary()


def test_default_browser_argument_is_dropped():
    from voxos.agent.prompting import validate_action
    a, err = validate_action("open_url", {"url": "https://spotify.com", "browser": "default"})
    assert err is None and a.args == {"url": "https://spotify.com"}
    a, _ = validate_action("open_url", {"url": "https://x.com", "browser": "Safari"})
    assert a.args["browser"] == "Safari"


def test_the_media_step_left_out_is_the_one_named():
    r = R.parse("play music, skip to the next song, turn it up a bit, take a screenshot, and then open slack")
    acts = [A("media", action="next"), A("set_volume", delta=10), A("screenshot"), A("open_app", name="Slack")]
    assert uncovered_clauses(r, acts) == ["play music"]
    assert not uncovered_clauses(r, [A("media", action="play")] + acts)


def test_steps_for_a_missing_clause_go_where_it_was_said():
    from voxos.agent.prompting import insert_at
    rr = R.parse("open safari, then open notes, then turn the volume up")
    texts = [c.text for c in rr.clauses]
    plan = [A("open_app", name="Safari"), A("set_volume", delta=10)]
    missing = uncovered_clauses(rr, plan)
    assert missing == [texts[1]]
    assert insert_at(rr, plan, missing[0]) == 1
    assert insert_at(rr, [A("set_volume", delta=10), A("open_app", name="Safari")], missing[0]) == 2
