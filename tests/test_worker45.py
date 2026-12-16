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


# -- read-only commands one after another ----------------------------------------------------------------------------
def test_read_only_commands_run_on_without_replans():
    r, s, llm = run(["in the dotfiles repo show me the branch and the remotes"],
                    plans=[[A("run_shell", {"command": "git branch --show-current", "cwd": f"{H}/code/dotfiles"}),
                            A("run_shell", {"command": "git remote -v", "cwd": f"{H}/code/dotfiles"}),
                            A("done", {"summary": ""})]],
                    replans=[[A("run_shell", {"command": "git remote -v", "cwd": f"{H}/code/dotfiles"})],
                             [A("done", {"summary": ""})]])
    assert llm.plan_calls and not llm.replan_calls
    assert sum("git" in h for h in s["shell_history"]) == 2


def test_read_only_command_then_a_change_still_replans():
    # ls, then a delete: the delete waits on what the listing showed (the planner is asked again)
    r, s, llm = run(["clear out the old logs in downloads"],
                    setup={"files": {f"{H}/Downloads/a.log": "x"}},
                    plans=[[A("run_shell", {"command": "ls ~/Downloads"}), A("done", {"summary": ""})]],
                    replans=[[A("done", {"summary": ""})]])
    assert llm.replan_calls


# -- the router's unsure clauses left out of the hint (VOXOS_HINT_MIN) ------------------------------------------------
def test_router_hint_floor():
    from voxos.agent.prompting import router_hint
    from voxos.core.types import Clause, RouterResult, Span
    r = RouterResult("new note called soup: leeks, two potatoes",
                     (Clause("new note called soup: leeks", "create_note", 1.0, (Span("title", "soup: leeks", 0, 0),)),
                      Clause("two potatoes", "web_search", 0.5, (Span("query", "potatoes", 0, 0),))), 1.0)
    full = router_hint(r)
    assert "web_search" in full and "create_note" in full           # default: unchanged
    cut = router_hint(r, min_conf=0.6)
    assert "web_search" not in cut and "create_note" in cut
    only_low = RouterResult("x", (Clause("x", "web_search", 0.3, ()),), 1.0)
    assert router_hint(only_low, min_conf=0.6) == ""


# -- a search that found the one file an "open" request names ---------------------------------------------------------
def test_one_file_found_is_opened_without_replanning():
    r, s, llm = run(["open the slides for the quarterly review"],
                    setup={"files": {f"{H}/Documents/quarterly-deck.key": "x", f"{H}/Documents/notes.txt": "y"}},
                    plans=[[A("find_files", {"query": "quarterly"})]],
                    replans=[[A("open_file", {"path": f"{H}/Documents/quarterly-deck.key"})]], mode="ollama")
    assert llm.plan_calls
    assert not llm.replan_calls
    assert s["opened"] == [f"{H}/Documents/quarterly-deck.key"]


def test_two_files_found_still_replans():
    r, s, llm = run(["open the slides for the quarterly review"],
                    setup={"files": {f"{H}/Documents/quarterly-deck.key": "x", f"{H}/Desktop/quarterly-deck.pdf": "y"}},
                    plans=[[A("find_files", {"query": "quarterly"})]],
                    replans=[[A("ask_user", {"question": "Which one?"})]], mode="ollama")
    assert llm.replan_calls


def test_found_file_not_opened_for_a_question():
    r, s, llm = run(["is there a file called quarterly on my desktop"],
                    setup={"files": {f"{H}/Desktop/quarterly-deck.key": "x"}},
                    plans=[[A("find_files", {"query": "quarterly"})]],
                    replans=[[A("done", {"summary": ""})]], mode="ollama")
    assert llm.plan_calls and not s["opened"]


# -- a part said after "then" that no step names -----------------------------------------------------------------------
def test_unplanned_part_after_then():
    from voxos.agent.prompting import unplanned_parts
    u = "cd into the api repo in a terminal and list everything, then print the changelog"
    assert unplanned_parts(u, [A("new_terminal", {"cwd": f"{H}/code/api", "command": "ls"})]) == ["print the changelog"]
    assert unplanned_parts(u, [A("new_terminal", {"cwd": f"{H}/code/api", "command": "ls && cat CHANGELOG.md"})]) == []
    # verbs and pronouns alone aren't checked; nor a request with no "then"
    assert unplanned_parts("look up rome hotels then tell me what it says", [A("web_search", {"query": "rome hotels"})]) == []
    assert unplanned_parts("open notes and make a list", [A("open_app", {"name": "Notes"})]) == []
    # a folder listed by its path: "folder" doesn't have to be in the step
    assert unplanned_parts("make a.txt in documents, then list the folder",
                           [A("run_shell", {"command": "touch ~/Documents/a.txt"}),
                            A("run_shell", {"command": "ls ~/Documents"})]) == []


def test_dropped_part_is_sent_back_once():
    from voxos.agent.ollama import OllamaPlanner
    from voxos.core.types import Clause, RouterResult
    u = "go into the api repo in a terminal and list everything, then print the changelog"
    router = RouterResult(u, (Clause(u.split(", then")[0], "complex", 0.99, ()),
                              Clause("then print the changelog", "media_previous", 0.4, ())), 1.0)
    miss = OllamaPlanner._missing(router, [A("new_terminal", {"cwd": f"{H}/code/api", "command": "ls"})], None)
    assert miss == ["print the changelog"]
    # a plan that stops to look first isn't checked yet
    assert OllamaPlanner._missing(router, [A("run_shell", {"command": "ls"})], None) == []


# -- the same step for each folder said ---------------------------------------------------------------------------------
def test_claude_in_each_folder_said():
    from voxos.agent.prompting import each_folder_named
    from voxos.core.types import Clause, RouterResult, Span
    u = "start claude in the api and website projects"
    router = RouterResult(u, (Clause(u, "start_claude", 1.0, (Span("path", "api", 0, 0), Span("path", "website", 0, 0))),),
                          1.0)
    out = each_folder_named(router, [A("start_claude", {"path": f"{H}/code/api"})])
    assert [a.args["path"] for a in out] == [f"{H}/code/api", f"{H}/code/website"]
    both = [A("start_claude", {"path": f"{H}/code/api"}), A("start_claude", {"path": f"{H}/code/website"})]
    assert each_folder_named(router, both) == both


# -- a text to "her" sent back with who the last text went to -----------------------------------------------------------
def test_reference_reask_names_the_last_recipient():
    from types import SimpleNamespace
    from voxos.agent.ollama import _with_referent
    e = ("send_message: to 'her' is a reference, not a value: use what it refers to from the context, or ask_user "
         "what the user means if the context doesn't say")
    ctx = SimpleNamespace(last_message=("Leila Haddad (+15550107)", "are you at the gym?"))
    assert _with_referent(e, ctx).endswith("(the last text in this conversation went to Leila Haddad (+15550107))")
    assert _with_referent(e, SimpleNamespace(last_message=None)) == e
    assert _with_referent("open_app: unknown", ctx) == "open_app: unknown"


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


# -- a question about notes copied from an example ----------------------------------------------------------------------
def test_question_naming_notes_that_arent_here_is_sent_back():
    q = 'There\'s no note called "packing". Which one: "Groceries", "Work stuff", or a new note?'
    r, s, llm = run(["put sunscreen on my packing note, the one from earlier"],
                    setup={"notes": [{"title": "packing", "body": "socks"}]},
                    plans=[[A("ask_user", {"question": q})]],
                    replans=[[A("add_to_note", {"title": "packing", "text": "sunscreen"}), A("done", {"summary": ""})]],
                    mode="ollama")
    assert llm.replan_calls and 'the notes are "packing"' in str(llm.replan_calls[0][-1].error)
    assert not s["asked"]


# -- closing windows is not quitting --------------------------------------------------------------------------------------
def test_close_windows_is_not_quit():
    r, s, llm = run(["shut every one of the terminal windows"],
                    setup={"running": ["Terminal"], "frontmost": "Terminal"},
                    plans=[[A("quit_app", {"name": "Terminal"}), A("done", {"summary": ""})]],
                    replans=[[A("press_keys", {"keys": "cmd+w"}), A("done", {"summary": ""})]], mode="ollama")
    assert llm.plan_calls and "Terminal" in s["running"]
    from voxos.agent.loop import Agent
    assert Agent._quit_for_windows(A("quit_app", {"name": "Safari"}), "quit safari and close its windows") is None


def test_answer_for_a_missing_part_is_added_not_swapped_in():
    from voxos.agent.ollama import OllamaPlanner
    from voxos.core.types import Clause, RouterResult
    u = "go into the api repo in a terminal and list everything, then print the changelog"
    router = RouterResult(u, (Clause(u.split(", then")[0], "complex", 0.99, ()),
                              Clause("then print the changelog", "media_previous", 0.4, ())), 1.0)
    first = [A("new_terminal", {"cwd": f"{H}/code/api", "command": "ls"})]
    extra = [A("run_shell", {"command": "cat CHANGELOG.md", "cwd": f"{H}/code/api"})]
    merged = OllamaPlanner._merge_missing(router, first, extra, ["print the changelog"], None)
    assert [a.tool for a in merged] == ["new_terminal", "run_shell"]


# -- "cd" typed into a terminal just opened ---------------------------------------------------------------------------
def test_typed_cd_after_opening_terminal_is_the_terminal_folder():
    from voxos.agent.ollama import fixup
    out = fixup([A("focus_app", {"name": "Terminal"}), A("type_text", {"text": f"cd {H}/Downloads"}),
                 A("press_keys", {"keys": "return"}), A("run_shell", {"command": "sh setup.sh", "cwd": f"{H}/Downloads"}),
                 A("done", {"summary": ""})])
    assert [(a.tool, a.args) for a in out] == [("new_terminal", {"command": "sh setup.sh", "cwd": f"{H}/Downloads"}),
                                              ("done", {"summary": ""})]
    # typed text that isn't a cd stays as typed
    keep = [A("open_app", {"name": "Terminal"}), A("type_text", {"text": "echo cd somewhere"})]
    assert [a.tool for a in fixup(keep)] == ["open_app", "type_text"]
