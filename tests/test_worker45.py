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
