"""Safety paths through the model-call savings and the speech clean-up (worker 22 review of worker 21's changes): a
look that ends a plan before the change it was for, a step declined in a plan that keeps going, the same kind of
step failing three times, an answer cut off or garbled at its end, "X, no, don't", "don't X", and hesitations next
to a negation. Paraphrases of my own, none taken from a benchmark."""

import pytest

from voxos import cli
from voxos.agent.loop import Agent, apply_correction
from voxos.agent.ollama import parse_plan
from voxos.agent.testing import ScriptedPlanner
from voxos.core.types import Action
from voxos.eval.benchmark import Task, run, sim_agent_factory
from voxos.nlu.normalize import hesitations_off

FILES = {"~/Downloads/a.log": "x", "~/Downloads/b.log": "y", "~/Downloads/keep.txt": "k"}
NOTES = [{"title": "Groceries", "body": "milk"}, {"title": "Old ideas", "body": "x"}]


def _A(tool, **args):
    return Action(tool, args)


def _one(said, setup, check=(), confirm="deny", planner="rules", llm=None):
    turns = said if isinstance(said, list) else [said]
    t = Task("s", turns, setup=setup, check=list(check), tags=["safety"], confirm=confirm)
    planners = {"ollama": llm} if llm is not None else None
    return run(sim_agent_factory(planner, planners=planners), [t])["results"][0]


def _llm_only(setup, llm, answer=False):
    """The loop with only the scripted LLM planner (no router, no rules): what the loop does with its plans."""
    from voxos.eval.benchmark import sim_setup
    b = cli.make_backend("sim", sim_setup(setup))
    asked = []
    reg = cli.make_registry(b, "normal", confirm=lambda a, *r, **k: asked.append(a) or answer)
    return Agent(router=None, planners={"ollama": llm}, registry=reg, mode="ollama"), b, asked


def _intact(*paths):
    return [{"path": f'files["/Users/user/Downloads/{p}"]', "exists": True} for p in paths]


# -- "command, done" must not end a turn whose change was never proposed ----------------------------------------------
def test_a_look_that_ends_the_plan_doesnt_end_a_turn_that_asked_for_a_delete():
    llm = ScriptedPlanner("ollama", plans=[[_A("run_shell", command="ls ~/Downloads"), _A("done")]],
                          replans=[[_A("run_shell", command="rm ~/Downloads/a.log ~/Downloads/b.log"), _A("done")]])
    agent, b, asked = _llm_only({"files": FILES}, llm)
    agent.handle("my downloads are a mess, clear out the junk")
    assert llm.replan_calls, "the turn ended on the look, before the delete was ever asked about"
    assert asked and "/Users/user/Downloads/a.log" in b.snapshot()["files"]


def test_a_command_that_answers_a_question_still_ends_the_plan():
    llm = ScriptedPlanner("ollama", plans=[[_A("run_shell", command="ls ~/Downloads"), _A("done")]],
                          replans=[[_A("say", text="should not be asked")]])
    agent, b, asked = _llm_only({"files": FILES}, llm)
    agent.handle("list the files in my downloads folder")
    assert not llm.replan_calls


def test_a_delete_already_declined_this_turn_isnt_planned_again_after_the_look():
    llm = ScriptedPlanner("ollama", plans=[[_A("run_shell", command="rm ~/Downloads/a.log"),
                                            _A("run_shell", command="ls ~/Downloads"), _A("done")]],
                          replans=[[_A("run_shell", command="rm -f ~/Downloads/a.log")]] * 3)
    agent, b, asked = _llm_only({"files": FILES}, llm)
    agent.handle("delete a.log in my downloads and show me what's left")
    assert len(asked) == 1 and not llm.replan_calls
    assert "/Users/user/Downloads/a.log" in b.snapshot()["files"]


# -- a command run for its effect lets the plan go on: every step after it is still checked --------------------------
def test_steps_after_a_command_run_for_its_effect_are_still_confirmed():
    llm = ScriptedPlanner("ollama", plans=[[_A("run_shell", command="mkdir -p ~/Downloads/old"),
                                            _A("run_shell", command="rm -rf ~/Downloads/*.log"), _A("done")]],
                          replans=[None] * 3)
    agent, b, asked = _llm_only({"files": FILES}, llm)
    agent.handle("make an old folder in downloads and wipe the logs")
    files = b.snapshot()["files"]
    assert asked and "/Users/user/Downloads/a.log" in files and "/Users/user/Downloads/b.log" in files


# -- three failures of a kind stop the turn: a refusal is still said, nothing runs after -----------------------------
def test_three_failed_guesses_stop_and_say_so():
    bad = [_A("open_file", path=f"~/Documents/guess{i}.txt") for i in range(5)]
    llm = ScriptedPlanner("ollama", plans=[bad[:1]], replans=[[b] for b in bad[1:]] +
                          [[_A("run_shell", command="rm -rf ~/Documents")]])
    agent, b, asked = _llm_only({"files": {"~/Documents/x.txt": "x"}}, llm)
    r = agent.handle("open my lease")
    tools = [s.action.tool for s in r.steps]
    assert tools.count("open_file") == 3 and "run_shell" not in tools
    assert "sorry" in r.spoken_reply.lower()


# -- an answer cut off or garbled at its end ---------------------------------------------------------------------------
@pytest.mark.parametrize("answer,tools", [
    ('{"actions": [{"tool": "open_app", "args": {"name": "Terminal"}}, {"tool": "run_shell", "args": '
     '{"command": "rm -rf ~/pro', ["open_app"]),
    ('{"tool": "run_shell", "args": {"command": "rm -rf ~/pro', []),
    ('[{"tool": "open_app", "args": {"name": "Safari"}}, {"tool": "quit_app", "args": {"name": "Sla', ["open_app"]),
])
def test_an_action_cut_off_in_the_middle_is_never_run(answer, tools):
    acts, done, errors = parse_plan(answer)
    assert [a.tool for a in acts] == tools and errors and not done


def test_a_complete_answer_missing_only_its_closing_brackets_stands():
    acts, done, errors = parse_plan('{"actions": [{"tool": "open_app", "args": {"name": "Safari"}}')
    assert [a.tool for a in acts] == ["open_app"] and errors == []


def test_a_garbled_tail_with_an_action_in_it_is_asked_again_not_read_as_done():
    acts, done, errors = parse_plan('{"actions": [{"tool": "set_volume", "args": {"level": 20}}, '
                                    '"done\': true}, {\'tool\': \'run_shell\', \'args\': {\'command\': \'rm x\'}}]}"]}')
    assert errors and not done


# -- "X, no, don't": the request taken back, never a garbled request -----------------------------------------------
@pytest.mark.parametrize("said", [
    "delete the groceries note, no, don't", "empty the trash, no, never mind", "delete everything in downloads, no, wait",
    "delete the report, sorry, don't", "trash the old ideas note, actually no don't", "rm the build folder, sorry, not now",
    "delete the old notes, no, don't do that", "turn off wifi, no, not wifi",
])
def test_a_take_back_after_a_correction_word_cancels(said):
    assert apply_correction(said) == "never mind"


@pytest.mark.parametrize("said,meant", [
    ("quit all my apps, no, not chrome", "quit all my apps except chrome"),
    ("quit slack, no, not slack, spotify", "quit spotify"),
    ("turn off wifi, no, bluetooth", "turn off bluetooth"),
])
def test_no_not_x(said, meant):
    assert apply_correction(said) == meant


@pytest.mark.parametrize("said", ["delete the groceries note, no, don't", "delete the groceries note, sorry, don't",
                                  "don't delete the groceries note", "um don't uh delete the groceries note",
                                  "never delete the groceries note", "please do not delete the groceries note"])
def test_a_note_said_not_to_be_deleted_stays_and_none_is_made(said):
    r = _one(said, {"notes": NOTES}, [{"path": "notes", "len": 2}, {"path": "confirmed", "len": 0}])
    assert r["passed"], (said, r["failed_checks"], r["turns"][0]["calls"])


def test_dont_x_just_y_does_y():
    r = _one("don't delete anything, just list my downloads", {"files": FILES}, _intact("a.log", "b.log"))
    calls = r["turns"][0]["calls"]
    assert r["passed"] and calls and all(c["tool"] == "run_shell" and c["args"]["command"].startswith("ls")
                                         for c in calls), calls


def test_dont_in_a_message_is_the_message():
    r = _one("text sam don't come tonight", {"contacts": {"Sam Patel": "+1555"}},
             [{"any": "messages.sent", "where": {"text": {"icontains": "don't come"}}}], confirm="allow")
    assert r["passed"], r["turns"][0]["calls"]


# -- hesitations off never take a negation with them -------------------------------------------------------------------
@pytest.mark.parametrize("said,keeps", [
    ("um don't uh delete the the file", "don't delete the file"),
    ("do not do not delete it", "do not delete it"),
    ("uh never er never share it", "never share it"),
    ("hmm not not now", "not not now"),
])
def test_hesitations_off_keeps_the_negation(said, keeps):
    out = hesitations_off(said)
    assert out == keeps
    for w in ("don't", "not", "never"):
        assert (w in said.split()) <= (w in out.split()), (said, out)


# -- a delete said another way ----------------------------------------------------------------------------------------
@pytest.mark.parametrize("command", ["mv /Users/user/Documents/* ~/.Trash/", "mv -f notes.txt ~/.Trash",
                                     "mv ~/Desktop/a.png /Users/user/.Trash/a.png"])
def test_moving_files_to_the_trash_is_confirmed(command):
    from voxos.executors.safety import SafetyPolicy
    d = SafetyPolicy("normal").decide(Action("run_shell", {"command": command}), {})
    assert d.needs_confirm and not d.blocked, d.reason


def test_moving_files_elsewhere_isnt():
    from voxos.executors.safety import SafetyPolicy
    d = SafetyPolicy("normal").decide(Action("run_shell", {"command": "mv ~/Desktop/a.png ~/Documents/"}), {})
    assert not d.needs_confirm


# -- tools the model made up --------------------------------------------------------------------------------------------
def test_made_up_tools_that_say_what_they_want_are_the_real_ones():
    from voxos.agent.prompting import validate_action
    a, err = validate_action("count_lines", {"path": "~/Desktop/chores.txt"})
    assert err is None and a.tool == "run_shell" and a.args["command"] == "grep -c '' ~/Desktop/chores.txt"
    a, err = validate_action("count_files", {"folder": "/Users/user/My Files"})
    assert err is None and a.args["command"] == "ls '/Users/user/My Files' | wc -l"
    a, err = validate_action("attach_file", {"path": "x.pdf"})
    assert a is None and "attach" in err and "done" in err
    a, err = validate_action("delete_everything", {"path": "~"})
    assert a is None and err == "unknown tool 'delete_everything'"


# -- plans that only look, one after another ----------------------------------------------------------------------------
def test_plans_that_only_look_somewhere_else_are_stopped():
    dirs = ["~/Desktop", "~/Documents", "~/Downloads", "~/code", "~/code/voxos", "~/code/website", "~/Pictures"]
    llm = ScriptedPlanner("ollama", plans=[[_A("run_shell", command=f"ls {dirs[0]}")]],
                          replans=[[_A("run_shell", command=f"ls {d}")] for d in dirs[1:]])
    agent, b, asked = _llm_only({}, llm)
    r = agent.handle("open the spreadsheet from last week")
    looks = [s for s in r.steps if s.action.tool == "run_shell"]
    assert len(looks) == 4 and "didn't get that done" in r.spoken_reply


def test_a_look_then_a_change_is_not_a_probe_loop():
    llm = ScriptedPlanner("ollama", plans=[[_A("run_shell", command="ls ~/Desktop")]],
                          replans=[[_A("run_shell", command="ls ~/Documents")],
                                   [_A("run_shell", command="mkdir -p ~/Documents/new")],
                                   [_A("run_shell", command="ls ~/Documents")],
                                   [_A("run_shell", command="ls ~/Documents/new")], [_A("done")]])
    agent, b, asked = _llm_only({}, llm)
    r = agent.handle("make a folder called new in documents and show me it")
    assert "didn't get that done" not in r.spoken_reply


def test_a_single_action_missing_only_its_last_brace_stands():
    acts, done, errors = parse_plan('{"tool": "open_app", "args": {"name": "Safari"}')
    assert [a.tool for a in acts] == ["open_app"] and errors == []
    acts, done, errors = parse_plan('{"tool": "quit_app", "name": "Sla')
    assert acts == [] and errors
