"""Worked examples for the LLM planner (agent/examples.py, scripts/build_examples.py)."""

import json
import sys
from pathlib import Path

import httpx

from voxos.agent.examples import DEFAULT_PATH, Example, ExampleLibrary, normalize
from voxos.agent.ollama import OllamaPlanner
from voxos.core.context import Context

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_examples  # noqa: E402

BRIGHT = Example("set brightness to 40", [{"tool": "open_app", "args": {"name": "System Settings"}},
                                          {"tool": "click", "args": {"app": "System Settings", "path": "Displays"}},
                                          {"tool": "set_field", "args": {"app": "System Settings",
                                                                         "path": "Brightness", "value": "40"}}])
VOLUME = Example("set the volume to 25", [{"tool": "set_volume", "args": {"level": 25}}])
TAB = Example("close the first one", [{"tool": "close_tab", "args": {"query": "first"}}])
LIB = ExampleLibrary([BRIGHT, VOLUME, TAB])


def test_most_similar_first():
    assert LIB.top("set the brightness to 30", 2)[0] is BRIGHT
    assert LIB.top("turn the volume to 10", 1) == [VOLUME]


def test_never_its_own_request():
    assert BRIGHT not in LIB.top("Set brightness to 40.", 3)
    assert normalize("Set brightness, to 40!") == "set brightness to 40"


def test_unrelated_requests_get_nothing():
    assert LIB.top("email priya the slides", 3) == []
    assert LIB.block("email priya the slides", 3) == ""
    assert LIB.top("set the volume to 25", 0) == []


def test_block_is_bounded_and_ends_next_to_the_request():
    q = "set the brightness to 30 and the volume to 25"
    b = LIB.block(q, 3)
    assert b.splitlines()[-2] == f'Request: "{LIB.top(q, 1)[0].utterance}"'      # the best match last
    assert "Brightness" in b and "set_volume" in b
    assert '"done": true' in b
    assert len(LIB.block("set the brightness to 30 and the volume to 25", 3, max_chars=120)) < 400


def test_planner_shows_examples_before_the_request():
    rec = []

    def handler(request):
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen2.5:7b"}]})
        rec.append(json.loads(request.content))
        return httpx.Response(200, json={"message": {"content": '{"actions": [], "done": true}'}})

    p = OllamaPlanner(client=httpx.Client(transport=httpx.MockTransport(handler)), examples=LIB, n_examples=3)
    p.plan("set the brightness to 30", None, Context(), None)
    user = rec[0]["messages"][1]["content"]
    assert user.index("Similar requests") < user.index('Request: "set the brightness to 30"')
    assert "Brightness" in user and rec[0]["messages"][0]["content"].count("Similar requests") == 0
    rec.clear()
    OllamaPlanner(client=httpx.Client(transport=httpx.MockTransport(handler))).plan("set the brightness to 30", None,
                                                                                    Context(), None)
    assert "Similar requests" not in rec[0]["messages"][1]["content"]


def _c(tool, ok=True, skipped=False, **args):
    return {"tool": tool, "args": args, "ok": ok, "skipped": skipped}


def test_steps_become_a_plan():
    calls = [_c("open_app", name="System Settings"), _c("wait", seconds=1), _c("set_toggle", label="Dark", on=True),
             _c("open_app", name="System Settings"), _c("click", path="Displays")]
    assert build_examples.plan_of(calls) == ([{"tool": "open_app", "args": {"name": "System Settings"}},
                                              {"tool": "set_toggle", "args": {"label": "Dark", "on": True}},
                                              {"tool": "click", "args": {"path": "Displays"}}], True)
    # an app opened again after another one is a step of its own ("then go back to vs code")
    again = [_c("open_app", name="Code"), _c("open_app", name="Slack"), _c("open_app", name="Code")]
    assert len(build_examples.plan_of(again)[0]) == 3


def test_plan_stops_where_a_result_is_needed():
    acts, done = build_examples.plan_of([_c("run_shell", command="wc -l x.txt"), _c("send_message", to="sam", text="4")])
    assert [a["tool"] for a in acts] == ["run_shell"] and done is False
    acts, done = build_examples.plan_of([_c("run_shell", command="printf 'a' > x.txt"), _c("open_file", path="x.txt")])
    assert len(acts) == 2 and done
    acts, done = build_examples.plan_of([_c("read_ui", app="Mail"), _c("click", app="Mail", path="0/1/2")])
    assert [a["tool"] for a in acts] == ["read_ui"] and done is False


def test_failed_or_skipped_turns_are_not_examples():
    assert build_examples.plan_of([_c("open_app", name="X", ok=False)]) is None
    assert build_examples.plan_of([_c("run_shell", skipped=True, command="rm -rf ~/x")]) is None
    assert build_examples.plan_of([]) is None


def test_only_dev_tasks_build_examples(tmp_path):
    rep = tmp_path / "rules_x.json"
    rep.write_text(json.dumps({"results": [{"id": "not-a-dev-task", "passed": True,
                                            "turns": [{"utterance": "hi", "calls": [_c("open_app", name="X")]}]}]}))
    try:
        build_examples.build([rep])
    except SystemExit as e:
        assert "not a dev task" in str(e)
    else:
        raise AssertionError("a task outside the dev sets was accepted")


def test_committed_library_loads_and_has_no_duplicates():
    lib = ExampleLibrary.load(DEFAULT_PATH)
    if lib is None:
        return
    keys = [(normalize(e.utterance), normalize(e.before[-1]) if e.before else "") for e in lib.examples]
    assert len(keys) == len(set(keys)) and len(keys) > 100
    dev = {u for turns in build_examples.dev_tasks().values() for u in turns}
    assert all(e.utterance in dev and all(b in dev for b in e.before) for e in lib.examples)


FOLLOW = Example("close it", [{"tool": "quit_app", "args": {"name": "Spotify"}}], before=("open spotify",))
CLOSE_TAB = Example("close it", [{"tool": "close_tab", "args": {"query": "github"}}], before=("go to github.com",))


def test_follow_ups_show_what_was_said_before():
    lib = ExampleLibrary([FOLLOW, CLOSE_TAB, VOLUME])
    assert 'Said before: "open spotify"\nRequest: "close it"' in FOLLOW.render()
    # after another turn, the same words are another request: shown; after the same turn, never
    assert lib.top("close it", 1, prior="open slack") == [FOLLOW]
    assert lib.top("close it", 1, prior="open github.com") == [CLOSE_TAB]
    assert FOLLOW not in lib.top("close it", 2, prior="open spotify")
    # a first request is shown a follow-up only below a first request as close
    first = Example("close spotify", [{"tool": "quit_app", "args": {"name": "Spotify"}}])
    assert ExampleLibrary([FOLLOW, first]).top("close spotify now", 1) == [first]


def test_follow_ups_are_built_with_the_turns_before(tmp_path):
    tid, turns = next((i, t) for i, t in build_examples.dev_tasks().items() if len(t) >= 2)
    rep = tmp_path / "auto_x.json"
    rep.write_text(json.dumps({"results": [{"id": tid, "passed": True, "turns": [
        {"utterance": u, "calls": [_c("open_app", name=f"App{k}")]} for k, u in enumerate(turns)]}]}))
    exs = {e["utterance"]: e for e in build_examples.build([rep], follow_ups=True)}
    assert "before" not in exs[turns[0]]
    assert exs[turns[1]]["before"] == [turns[0]]


def test_mmr_prefers_examples_that_differ():
    near = [Example(u, [{"tool": "set_volume", "args": {"level": 20}}])
            for u in ("set the volume to 20", "set volume to 20 now", "set the volume to 20 please")]
    lib = ExampleLibrary(near + [BRIGHT, TAB, Example("open safari", []), Example("play some music", [])])
    q = "set the volume to 20 now and dim brightness"
    plain = lib.top(q, 3)
    assert BRIGHT not in plain                           # three near-copies of one request
    diverse = lib.top(q, 3, mmr=0.5)
    assert diverse[0] is plain[0] and diverse[1] is BRIGHT   # the best match stays; the next one differs from it
    assert lib.top(q, 3, mmr=1.0) == plain
