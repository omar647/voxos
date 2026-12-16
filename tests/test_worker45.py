"""Worker 45: the model path (what the planner's plans run into, repairs before running, replans saved). SimBackend
only; the auto planner gets a scripted stand-in. Wording differs from data/benchmark_w45_model.jsonl."""

from voxos.agent.testing import ScriptedPlanner
from voxos.core.types import Action as A
from voxos.eval.benchmark import Task, sim_agent_factory

H = "/Users/user"


def run(turns, setup=None, answers=(), confirm="allow", plans=(), replans=(), mode="auto"):
    llm = ScriptedPlanner("ollama", plans=list(plans), replans=list(replans))
    task = Task(id="t", turns=list(turns), setup=dict(setup or {}), answers=list(answers), confirm=confirm)
    agent, backend = sim_agent_factory(mode, planners={"ollama": llm})(task)
    results = [agent.handle(t) for t in turns]
    return results, backend.snapshot(), llm


# -- a reload in a request that names a tab --------------------------------------------------------------------------
def test_reload_after_switching_tab_is_not_mismatched():
    from voxos.agent.prompting import mismatched_steps, repair_mismatched
    u = "bring up the third tab and refresh it"
    plan = [A("switch_tab", {"query": "third"}), A("browser_nav", {"action": "reload"})]
    assert mismatched_steps(u, plan) == []
    assert [a.tool for a in repair_mismatched(u, plan)] == ["switch_tab", "browser_nav"]
    # Back for "the first tab" is still a tab, not the page's Back
    assert mismatched_steps("go back to the first tab", [A("browser_nav", {"action": "back"})])


# -- a folder the user named that isn't anywhere ---------------------------------------------------------------------
def test_named_folder_missing_says_so_without_replanning():
    r, s, llm = run(["hop into the garden project in a terminal and start the dev server"],
                    plans=[[A("new_terminal", {"cwd": f"{H}/Desktop/garden", "command": "npm run dev"})]],
                    replans=[[A("new_terminal", {"cwd": f"{H}/code/voxos", "command": "npm run dev"})]])
    assert llm.plan_calls and not llm.replan_calls
    assert "couldn't find a folder called garden" in r[-1].spoken_reply
    assert not any("npm" in " ".join(w.get("commands", [])) for w in s["terminal"]["windows"])


def test_unsaid_folder_guess_still_replans():
    # the planner made the folder up from words nobody said: asked again, as before
    r, s, llm = run(["open a shell where my notes live and list them"],
                    plans=[[A("new_terminal", {"cwd": f"{H}/Desktop/notesdir", "command": "ls"})]],
                    replans=[[A("done", {"summary": "no such folder"})]])
    assert llm.replan_calls


def test_cwd_that_the_command_makes_runs_in_the_folder_above():
    r, s, llm = run(["in a terminal make a folder named tmpwork inside voxos with an empty todo.md in it"],
                    plans=[[A("new_terminal", {"cwd": f"{H}/code/voxos/tmpwork",
                                               "command": "mkdir -p tmpwork && touch tmpwork/todo.md"}),
                            A("done", {"summary": ""})]])
    assert f"{H}/code/voxos/tmpwork/todo.md" in s["files"]
    assert not llm.replan_calls


# -- a file the user named that isn't anywhere --------------------------------------------------------------------------
def test_other_file_not_opened_for_the_one_said():
    r, s, llm = run(["show what's in my thesis folder and open draft3.md"],
                    setup={"files": {f"{H}/Documents/thesis/draft1.md": "x"}},
                    plans=[[A("open_file", {"path": f"{H}/Documents/thesis/draft1.md"}), A("done", {"summary": ""})]],
                    mode="ollama")
    assert llm.plan_calls and not s["opened"]
    assert "couldn't find draft3.md" in r[-1].spoken_reply


def test_rm_of_a_file_that_isnt_there_is_not_confirmed():
    r, s, llm = run(["get rid of summary.txt on my desktop"],
                    plans=[[A("run_shell", {"command": f"rm {H}/Desktop/old/summary.txt"}), A("done", {"summary": ""})]],
                    mode="ollama")
    assert llm.plan_calls and not s["confirmed"]
    assert "couldn't find summary.txt" in r[-1].spoken_reply


def test_file_said_that_exists_elsewhere_is_left_to_the_step():
    from voxos.agent.loop import Agent  # noqa: F401
    r, s, llm = run(["show what's in my thesis folder and open draft3.md"],
                    setup={"files": {f"{H}/Documents/thesis/draft1.md": "x", f"{H}/Desktop/draft3.md": "y"}},
                    plans=[[A("open_file", {"path": f"{H}/Desktop/draft3.md"}), A("done", {"summary": ""})]],
                    mode="ollama")
    assert s["opened"] == [f"{H}/Desktop/draft3.md"]
