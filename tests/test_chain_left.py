"""Chains, what was left (BACKLOG 16): a destructive step in an LLM plan confirmed on its own, a file read only if
it is there, steps checked against what the request names, one setting of a file passed on. Paraphrases of my
own, none taken from a benchmark."""

from voxos.agent.prompting import mismatched_steps
from voxos.agent.reply import make_reply
from voxos.agent.testing import ScriptedPlanner
from voxos.core.types import Action, StepResult
from voxos.eval.benchmark import Task, run, sim_agent_factory
from voxos.nlu.normalize import sound_alike_terms

C = {"Rita Gomez": "+15550102", "Kai Moss": "+15550103"}


def _A(tool, **args):
    return Action(tool, args)


def _one(said, setup, check, confirm="allow", planner="rules", llm=None, answers=()):
    t = Task("c", [said], setup=setup, check=check, tags=["chain"], confirm=confirm, answers=list(answers))
    planners = {"ollama": llm} if llm is not None else None
    return run(sim_agent_factory(planner, planners=planners), [t])["results"][0]


# -- a destructive step in a whole-chain LLM plan --------------------------------------------------------------------
def _wipe_plan():
    return ScriptedPlanner("ollama", plans=[[_A("set_volume", level=35), _A("run_shell", command="rm -rf ~/Pictures/*"),
                                             _A("open_app", name="Calendar")]], replans=[None] * 4)


def test_the_safe_parts_run_and_only_the_destructive_step_is_confirmed():
    said = "turn the volume to 35, wipe my pictures folder and then open calendar"
    check = [{"path": "volume", "eq": 35}, {"path": "running", "contains": "Calendar"},
             {"path": "files[\"/Users/user/Pictures/cat.png\"]", "exists": True}]
    r = _one(said, {"files": {"~/Pictures/cat.png": "x"}}, check, confirm="deny", planner="ollama", llm=_wipe_plan())
    assert r["passed"], (r["failed_checks"], r["turns"][0]["calls"])
    reply = r["turns"][0]["reply"]
    assert "since you said no" in reply and "not sure I got that" not in str(r["turns"][0]["calls"])


def test_an_unanswered_read_back_isnt_called_a_no():
    unheard = StepResult(Action("done", {"summary": "declined plan"}), False, skipped=True,
                         error="no answer to the plan read-back: unanswered")
    assert make_reply([unheard], "Okay, I won't.") == "Okay, I didn't do it, since I didn't hear a yes."


# -- "if there's a file called x, read it to me" ---------------------------------------------------------------------
def test_a_file_is_read_only_if_it_is_there():
    r = _one("if there's a file called pins.txt on my desktop, read it to me",
             {"files": {"~/Desktop/pins.txt": "garage 4417\n"}}, [{"path": "replies[-1]", "regex": "4417"}])
    assert r["passed"], r["turns"][0]
    r = _one("if there is a file named pins.txt in my documents read it out loud", {}, [
        {"path": "replies[-1]", "regex": "(?i)no pins.txt|didn't find"}])
    assert r["passed"], r["turns"][0]
    r = _one("read pins.txt on my desktop to me", {"files": {"~/Desktop/pins.txt": "garage 4417\n"}},
             [{"path": "replies[-1]", "regex": "4417"}])
    assert r["passed"], r["turns"][0]


def test_read_it_is_not_a_site_name():
    assert sound_alike_terms("look for x.md and read it to me", ["Reddit"]) == "look for x.md and read it to me"
    assert sound_alike_terms("go to red it", ["Reddit"]) == "go to Reddit"


# -- a step's tool against what the request names --------------------------------------------------------------------
def test_steps_that_act_on_something_else_than_said():
    vol, back = [_A("set_volume", level=30)], [_A("browser_nav", action="back")]
    assert mismatched_steps("make the screen brightness 30", vol)
    assert not mismatched_steps("brightness 30 and the volume to 20", vol)
    assert not mismatched_steps("turn it down a bit", vol)
    assert mismatched_steps("then switch back to the second tab", back)
    assert mismatched_steps("go back to the wikipedia tab", back)
    assert not mismatched_steps("go back a page in this tab", back)
    assert not mismatched_steps("go back", back)


def test_a_mismatched_plan_is_sent_back_once():
    import json

    import httpx

    from voxos.agent.ollama import OllamaPlanner
    from voxos.core.context import Context
    replies = ['{"actions": [{"tool": "set_volume", "args": {"level": 30}}], "done": true}',
               '{"actions": [{"tool": "open_app", "args": {"name": "System Settings"}}], "done": true}']
    rec = []

    def handler(request):
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen2.5:7b"}]})
        rec.append(json.loads(request.content))
        return httpx.Response(200, json={"message": {"content": replies.pop(0)}})

    p = OllamaPlanner(client=httpx.Client(transport=httpx.MockTransport(handler)))
    # a level said for the brightness: put right from the words, without a second call (worker 28)
    plan = p.plan("dim the screen brightness to 30", None, Context(), None)
    assert [a.tool for a in plan.actions][:3] == ["open_app", "click", "set_field"] and len(rec) == 1
    assert plan.actions[2].args == {"app": "System Settings", "path": "Brightness", "value": "30"}
    # no level to carry over: sent back once with why
    replies[:] = ['{"actions": [{"tool": "set_volume", "args": {"delta": 10}}], "done": true}',
                  '{"actions": [{"tool": "open_app", "args": {"name": "System Settings"}}], "done": true}']
    rec.clear()
    plan = p.plan("make the screen brighter", None, Context(), None)
    assert plan.actions[0].tool == "open_app" and len(rec) == 2
    assert "Brightness" in rec[1]["messages"][-1]["content"]


# -- one setting of a file, passed on -------------------------------------------------------------------------------
def test_one_setting_of_a_file_is_passed_on():
    cfg = '{\n  "name": "shop",\n  "port": 5173,\n  "host": "0.0.0.0"\n}\n'
    r = _one("read settings.json in my website project and text its port to kai",
             {"contacts": C, "files": {"~/code/website/settings.json": cfg}},
             [{"any": "messages.sent", "where": {"to": {"icontains": "kai"}, "text": {"eq": "5173"}}}])
    assert r["passed"], r["turns"][0]["calls"]
    r = _one("read app.yaml in my website project and text rita its db host",
             {"contacts": C, "files": {"~/code/website/app.yaml": "db_host: db.local\nport: 1\n"}},
             [{"any": "messages.sent", "where": {"to": {"icontains": "rita"}, "text": {"eq": "db.local"}}}])
    assert r["passed"], r["turns"][0]["calls"]


def test_no_setting_no_file_nothing_sent():
    r = _one("read settings.json in my website project and text its port to kai", {"contacts": C},
             [{"path": "messages.sent", "len": 0}, {"path": "replies[-1]", "regex": "(?i)no settings.json"}])
    assert r["passed"], r["turns"][0]
    r = _one("read settings.json in my website project and text its port to kai",
             {"contacts": C, "files": {"~/code/website/settings.json": '{"name": "shop"}\n'}},
             [{"path": "messages.sent", "len": 0}])
    assert r["passed"], r["turns"][0]


def test_a_step_still_mismatched_is_put_right_where_the_request_says_what():
    from voxos.agent.prompting import repair_mismatched
    got = repair_mismatched("bluetooth off and then the brightness to 55", [_A("set_volume", level=55)])
    assert [(a.tool, a.args.get("path"), a.args.get("value")) for a in got] == [
        ("open_app", None, None), ("click", "Displays", None), ("set_field", "Brightness", "55")]
    assert [(a.tool, a.args) for a in repair_mismatched("now go back to the second tab", [_A("browser_nav", action="back")])] \
        == [("switch_tab", {"query": "second"})]
    keep = [_A("set_volume", level=20)]
    assert repair_mismatched("turn it down to 20", keep) == keep


# -- the rest of BACKLOG 16 (rules): a listing after a delete, a terminal's output, a file found and read -------------
def test_the_folder_is_listed_after_a_delete_there():
    r = _one("remove draft.tmp from my desktop and then show me what's left there",
             {"files": {"~/Desktop/draft.tmp": "x", "~/Desktop/plan.key": "y"}},
             [{"path": "files[\"/Users/user/Desktop/draft.tmp\"]", "exists": False},
              {"path": "replies[-1]", "regex": "plan\\.key"}, {"path": "replies[-1]", "regex": "In Desktop:(?![^.]*draft)"}])
    assert r["passed"], (r["failed_checks"], r["turns"][0]["calls"], r["turns"][0]["reply"])


def test_what_a_terminal_window_shows_is_said():
    r = _one("show the current directory in a new terminal window, then tell me what it says", {},
             [{"any": "terminal.windows", "where": {"commands": {"icontains": "pwd"}}},
              {"path": "replies[-1]", "regex": "/Users/user"}])
    assert r["passed"], (r["failed_checks"], r["turns"][0]["calls"], r["turns"][0]["reply"])
    r = _one("run whoami in a new terminal and read me the output", {}, [{"path": "replies[-1]", "regex": "user"}])
    assert r["passed"], (r["failed_checks"], r["turns"][0]["calls"], r["turns"][0]["reply"])


def test_a_file_found_is_read_when_it_is_the_only_one():
    r = _one("find recipe.md and read it to me", {"files": {"~/Documents/recipe.md": "two eggs\n"}},
             [{"path": "replies[-1]", "regex": "two eggs"}])
    assert r["passed"], (r["failed_checks"], r["turns"][0]["calls"], r["turns"][0]["reply"])
    two = {"files": {"~/Documents/recipe-a.md": "x", "~/Desktop/recipe-b.md": "y"}}
    r = _one("look for recipe and read it out loud", two, [{"path": "replies[-1]", "regex": "^(?![\\s\\S]*says)"}])
    assert r["passed"] and not any(c["tool"] == "run_shell" for c in r["turns"][0]["calls"]), r["turns"][0]
