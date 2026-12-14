"""Worker 36: the model path. Repairs and stops that save a model call or keep a 7B slip from running, checked with
a scripted planner standing in for qwen2.5:7b on SimBackend."""

from voxos.agent.followup import followup
from voxos.agent.testing import ScriptedPlanner
from voxos.core.context import Context, _url_query
from voxos.core.types import Action
from voxos.eval.benchmark import Task, sim_agent_factory


def A(tool, **args):
    return Action(tool, args)


def run(turns, plans=(), replans=(), setup=None, answers=()):
    llm = ScriptedPlanner("ollama", plans=list(plans), replans=list(replans))
    task = Task(id="t", turns=list(turns), setup=dict(setup or {}), answers=list(answers))
    agent, backend = sim_agent_factory("auto", planners={"ollama": llm})(task)
    results = [agent.handle(t) for t in turns]
    return results, backend.snapshot(), llm


CONTACTS = {"Dad": "+14155550109", "Nina Ross": "nina@example.com", "Sam Patel": "+14155550102"}


# -- the words "that" / "it" the 7B wrote as the message ------------------------------------------------------------
def test_that_after_a_read_is_what_was_read():
    res, snap, _ = run(["what's on my calendar tomorrow", "text that to dad"],
                       plans=[[A("send_message", to="dad", text="that"), A("done", summary="")]],
                       setup={"contacts": CONTACTS})
    sent = snap["messages"]["sent"]
    assert len(sent) == 1 and "Dentist" in sent[0]["text"] and sent[0]["text"].lower() != "that"


def test_it_after_a_note_is_the_note():
    res, snap, _ = run(["make a note called groceries saying eggs and bread", "text it to sam"],
                       plans=[[A("send_message", to="sam", text="it")]], setup={"contacts": CONTACTS})
    assert [m["text"] for m in snap["messages"]["sent"]] == ["eggs and bread"]


def test_real_words_are_left_alone():
    res, snap, _ = run(["text sam that dinner is at 8"], plans=[[A("send_message", to="sam", text="dinner is at 8")]],
                       setup={"contacts": CONTACTS})
    assert [m["text"] for m in snap["messages"]["sent"]] == ["dinner is at 8"]


# -- a volume step nothing asked for -----------------------------------------------------------------------------
def test_volume_step_with_no_sound_word_is_left_out():
    res, snap, llm = run(["make a note called groceries saying eggs", "share it with nina"],
                         plans=[[A("send_message", to="nina", text="eggs"), A("set_volume", delta=10)]],
                         setup={"contacts": CONTACTS})
    assert [p.source for p in res[-1].plans] == ["ollama"]
    assert snap["volume"] == 50 and len(snap["messages"]["sent"]) == 1
    assert llm.replan_calls == []


def test_volume_step_the_user_asked_for_runs():
    res, snap, _ = run(["make a note called gym saying legs", "and crank the music while you're at it"],
                       plans=[[A("set_volume", delta=30)]])
    # (worker 40: the hedge "while you're at it" is talk, so the rules now read the rest themselves: a step up)
    assert [p.source for p in res[-1].plans] in (["ollama"], ["rules"]) and snap["volume"] > 50


# -- questions left unanswered -------------------------------------------------------------------------------------
def test_unanswered_question_from_the_model_stops_the_turn():
    res, snap, llm = run(["sort out the thing from earlier"],
                         plans=[[A("ask_user", question="Which thing do you mean?")]],
                         replans=[[A("open_app", name="Safari")]])
    assert llm.replan_calls == [] and "Safari" not in snap["running"]
    assert "answer" in res[-1].spoken_reply.lower()


# -- follow-ups the rules now read -----------------------------------------------------------------------------------
def _ctx_after(action, output=None):
    c = Context()
    c.observe(action, True, output)
    c.last_actions = [action]
    c.turn_actions = [action]
    return c


def test_level_the_same_for_the_other_setting():
    c = _ctx_after(A("set_field", app="System Settings", path="Brightness", value="60"))
    assert followup("and the volume to the same", c) == "set the volume to 60"
    c = _ctx_after(A("set_volume", level=30))
    assert followup("the brightness to the same", c) == "set the brightness to 30"


def test_same_search_on_another_site_after_a_site_search():
    c = _ctx_after(A("open_url", url="https://www.youtube.com/results?search_query=usb+c+hubs"))
    assert followup("and on amazon", c) == "search for usb c hubs on amazon"
    assert followup("now do the same on google", c) == "search for usb c hubs on google"
    assert c.last("query") == "usb c hubs"


def test_url_query():
    assert _url_query("https://www.google.com/search?q=best+ramen") == "best ramen"
    assert _url_query("https://github.com/omar/voxos") is None


# -- tools that take what was meant ----------------------------------------------------------------------------------
def test_screenshot_into_a_folder_is_a_file_there():
    res, snap, _ = run(["screenshot to my documents folder"], plans=[[A("screenshot", path="/Users/user/Documents")]])
    assert snap["screenshots"] and snap["screenshots"][0].startswith("/Users/user/Documents/")
    assert snap["screenshots"][0].endswith(".png")


def test_find_a_kind_of_file_by_its_name_word():
    res, snap, _ = run(["find my budget spreadsheet"], plans=[[A("find_files", query="budget spreadsheet")]],
                       replans=[[A("done", summary="")]],
                       setup={"files": {"/Users/user/Documents/budget.xlsx": "b", "/Users/user/Documents/budget.txt": "t"}})
    found = [s for s in res[0].steps if s.action.tool == "find_files"][0]
    assert found.output == ["/Users/user/Documents/budget.xlsx"]


def test_open_a_guessed_name_opens_the_one_file_that_fits():
    res, snap, llm = run(["open my boarding pass the flight thing in downloads"],
                         plans=[[A("open_file", path="/Users/user/Downloads/my boarding pass the flight thing.pdf")]],
                         setup={"files": {"/Users/user/Downloads/flight-confirmation.pdf": "x",
                                          "/Users/user/Downloads/notes.txt": "n"}})
    assert snap["opened"] == ["/Users/user/Downloads/flight-confirmation.pdf"] and llm.replan_calls == []


def test_open_a_guessed_name_with_two_that_fit_is_not_guessed():
    res, snap, _ = run(["open the flight thing in downloads"],
                       plans=[[A("open_file", path="/Users/user/Downloads/flight thing.pdf")]],
                       setup={"files": {"/Users/user/Downloads/flight-out.pdf": "x",
                                        "/Users/user/Downloads/flight-back.pdf": "y"}})
    assert snap["opened"] == []


def test_text_requests_planned_with_the_wrong_tool_are_sent_back():
    from voxos.agent.prompting import mismatched_steps
    assert mismatched_steps("text the second line to ana", [A("type_text", text="the second line")])
    assert mismatched_steps("in messages reply to alex: yes still on", [A("show_email", query="alex")])
    assert mismatched_steps("email it to nina", [A("send_message", to="nina", text="eggs")])
    assert not mismatched_steps("email the summary to bob and text sam", [A("send_message", to="sam", text="x")])
    assert not mismatched_steps("open the email from alex", [A("show_email", query="alex")])
    assert not mismatched_steps("text sam hi", [A("send_message", to="sam", text="hi")])


def _agent():
    task = Task(id="t", turns=[], setup={})
    agent, backend = sim_agent_factory("auto", planners={"ollama": ScriptedPlanner("ollama")})(task)
    return agent


def test_typing_words_nobody_said_is_refused():
    agent = _agent()
    assert agent._unsaid_value(A("type_text", text="happy birthday"), "now do the same on google", [])
    assert agent._unsaid_value(A("type_text", text="hello world"), "put hello world in there", []) is None
    assert agent._unsaid_value(A("type_text", text="ls -la"), "list what's here", []) is None


def test_the_app_said_to_keep_is_never_quit():
    agent = _agent()
    t = "close the youtube one but don't quit safari"
    assert agent._unasked_step(A("quit_app", name="Safari"), t)
    assert not agent._unasked_step(A("quit_app", name="Spotify"), t)
    assert not agent._unasked_step(A("quit_app", name="Safari"), "quit safari")


def test_a_file_named_whole_is_not_swapped_for_a_near_one():
    res, snap, _ = run(["open flight.docx in my downloads please"],
                       plans=[[A("open_file", path="/Users/user/Downloads/flight.docx")]],
                       setup={"files": {"/Users/user/Downloads/flight-confirmation.pdf": "x"}})
    assert snap["opened"] == []


def test_screenshot_saved_where_said_and_no_guessed_open():
    res, snap, _ = run(["take a screenshot and save it in my downloads folder"],
                       plans=[[A("screenshot"), A("open_file", path="/Users/user/Downloads/screenshot.png")]])
    assert snap["screenshots"] and snap["screenshots"][0].startswith("/Users/user/Downloads/")
    assert snap["opened"] == []


def test_that_number_in_a_note_after_a_count():
    res, snap, _ = run(["how many files are in my downloads", "put that number in a note called count"],
                       plans=[[A("run_shell", command="ls /Users/user/Downloads | wc -l"), A("done", summary="")]],
                       setup={"files": {"/Users/user/Downloads/a.txt": "a", "/Users/user/Downloads/b.txt": "b"}})
    assert [(n["title"], n["body"]) for n in snap["notes"]] == [("count", "2")]
