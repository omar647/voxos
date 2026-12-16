"""Worker 46: the model path after an observed or failed step (what the replan would have had to guess), done
deterministically where what was said or seen settles it. SimBackend only; the auto planner gets a scripted
stand-in. Wording differs from data/benchmark_w45_model.jsonl and data/benchmark_w46_model.jsonl."""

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


# -- the terminal's folder --------------------------------------------------------------------------------------------
def test_terminal_folder_question_reads_the_window():
    r, s, llm = run(["which directory is the terminal in"],
                    setup={"running": ["Terminal"], "frontmost": "Terminal", "cwd": f"{H}/code/website"})
    assert not llm.plan_calls
    assert "~/code/website" in r[-1].spoken_reply


# -- a terminal and a cd said as separate parts ----------------------------------------------------------------------
def test_terminal_cd_rewrites():
    from voxos.agent.loop import terminal_cd
    assert terminal_cd("launch terminal, cd to website and run npm test") == \
        "open a terminal in website and run npm test"
    assert terminal_cd("hop into the thesis folder in a terminal") == "open a terminal in thesis"
    assert terminal_cd("open terminal and type hello") is None


def test_terminal_cd_leaves_an_unknown_folder_as_said():
    r, s, llm = run(["go into the garden project in a terminal and run npm start, then text sam it's up"],
                    plans=[[A("new_terminal", {"cwd": f"{H}/Desktop/garden", "command": "npm start"})]])
    assert s["messages"]["sent"] == [] and "couldn't find" in r[-1].spoken_reply


def test_terminal_cd_runs_without_the_model():
    r, s, llm = run(["open terminal, cd into website, and run git status"])
    assert not llm.plan_calls
    assert any(w["cwd"].endswith("/website") and "git status" in w["commands"] for w in s["terminal"]["windows"])


# -- the readme of the folder the conversation is in -----------------------------------------------------------------
def test_readme_of_the_folder_just_used():
    r, s, llm = run(["open a terminal in website and run git status", "now show me the readme"])
    assert not llm.plan_calls
    win = s["terminal"]["windows"][-1]
    assert win["cwd"].endswith("/website") and any("README" in c for c in win["commands"])
