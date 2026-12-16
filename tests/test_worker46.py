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


# -- an address to open in a new tab planned as a tab switch ---------------------------------------------------------
def test_switch_to_an_address_said_to_open_opens_it():
    from voxos.agent.prompting import new_tab_said
    u = "fill in the form, send it, then open github.com in a new tab"
    out = new_tab_said(u, [A("click_text", {"target": "Send"}), A("switch_tab", {"query": "github.com"}),
                           A("press_keys", {"keys": "return"})])
    assert [(a.tool, a.args) for a in out] == [("click_text", {"target": "Send"}),
                                               ("open_url", {"url": "https://github.com"})]
    # a tab switch to something else, or with no new tab said, stays
    assert new_tab_said("switch to github", [A("switch_tab", {"query": "github.com"})])[0].tool == "switch_tab"


def test_fill_form_covers_a_field_clause():
    from voxos.agent.prompting import _uncovered
    from voxos.core.types import Clause, Span
    c = Clause(text="put Omar in the name field", intent="type_text", confidence=0.98, slots=(Span("text", "Omar"),))
    assert _uncovered([c], [A("fill_form", {"fields": "the name Omar"})], 0.9) == []


# -- "my projects folder" with no folder called projects -------------------------------------------------------------
def test_plural_projects_folder_not_guessed():
    r, s, llm = run(["start a terminal in my projects folder"],
                    plans=[[A("new_terminal", {"cwd": f"{H}/Desktop/opengrid-main"})]],
                    replans=[[A("ask_user", {"question": "Which project?"})]])
    assert len(s["terminal"]["windows"]) <= 1 and not any(
        w["cwd"].endswith("opengrid-main") for w in s["terminal"]["windows"])


# -- a note said after a colon, the router unsure of the rest ---------------------------------------------------------
def test_colon_note_taken_from_the_rules():
    r, s, llm = run(["new note called packing: socks, two shirts, a charger"])
    assert not llm.plan_calls
    assert any(n["title"] == "packing" and "charger" in n["body"] for n in s["notes"])


# -- "change my wallpaper" with no picture said (D77) ---------------------------------------------------------------
def test_wallpaper_opens_the_pane():
    r, s, llm = run(["update my desktop picture"])
    assert not llm.plan_calls
    assert s["settings"]["pane"] == "Wallpaper"
    from voxos.agent.settings import pane_steps
    assert pane_steps("set my wallpaper to beach.jpg") is None     # a picture said: not this
