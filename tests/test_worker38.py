"""Worker 38: follow-ups that refer back (it / that / the same / the first two / reply / undo) resolved before any
model call, emails picked from the inbox by position or sender, "go back" with nothing to go back to, and a note
passed on to a group chat."""

from voxos.agent.loop import _place_swapped
from voxos.agent.testing import ScriptedPlanner
from voxos.eval.benchmark import Task, sim_agent_factory

CONTACTS = {"Mom": "+14155550100", "Dad": "+14155550109", "Alex Rivera": "+14155550101", "Sam Patel": "+14155550102",
            "Bob Smith": "bob@example.com"}
FILES = {"/Users/user/Documents/notes.txt": "pick up the kids", "/Users/user/Documents/todo.txt": "laundry"}


def run(turns, mode="auto", setup=None, answers=()):
    llm = ScriptedPlanner("ollama", plans=[])
    s = {"contacts": CONTACTS}
    s.update(setup or {})
    task = Task(id="t", turns=list(turns), setup=s, answers=list(answers))
    agent, backend = sim_agent_factory(mode, planners={"ollama": llm} if mode == "auto" else {})(task)
    results = [agent.handle(t) for t in turns]
    return results, backend.snapshot(), llm


def no_model(llm):
    return not (getattr(llm, "plan_calls", None) or []) and not (getattr(llm, "replan_calls", None) or [])


# -- searches ----------------------------------------------------------------------------------------------------------
def test_same_for_another_place_after_a_kind_of_thing_in_a_place():
    assert _place_swapped("google the weather in boston", "new york") == "google the weather in new york"
    assert _place_swapped("search for things to do in denver", "near boulder") == "search for things to do near boulder"
    assert _place_swapped("search for best pizza in chicago", "tacos") is None       # pizza isn't a kind of thing
    assert _place_swapped("google the weather in boston", "hotels") is None          # another kind: _head_swapped
    _, snap, llm = run(["google the weather in boston", "same for new york"])
    assert any("new+york" in t["url"] for t in snap["browser"]["tabs"]) and no_model(llm)


def test_text_that_link_after_a_search_sends_the_results_page():
    _, snap, llm = run(["look up flights to tokyo", "text that link to sam"])
    assert "flights+to+tokyo" in snap["messages"]["sent"][0]["text"] and no_model(llm)


# -- files ---------------------------------------------------------------------------------------------------------------
def test_do_the_same_for_another_file():
    _, snap, llm = run(["copy notes.txt to the desktop", "now do the same for todo.txt"], setup={"files": FILES})
    assert "/Users/user/Desktop/todo.txt" in snap["files"] and no_model(llm)


# -- what was read, sent on ----------------------------------------------------------------------------------------------
def test_text_it_after_what_is_playing_sends_what_was_said():
    _, snap, llm = run(["play music", "what's playing", "text it to sam"])
    assert "Blinding Lights" in snap["messages"]["sent"][0]["text"] and no_model(llm)


def test_text_that_after_a_slack_channel_read():
    res, snap, llm = run(["what's in the general channel on slack", "text that to sam"])
    assert "Standup" in res[0].spoken_reply
    assert "Standup" in snap["messages"]["sent"][0]["text"] and no_model(llm)


def test_reply_after_reading_a_chat_texts_that_person():
    _, snap, llm = run(["read me alex's last message", "reply ok"])
    assert snap["messages"]["sent"][0]["text"].lower().startswith("ok") and "Alex" in snap["messages"]["sent"][0]["to"]
    assert snap["mail"]["sent"] == [] and no_model(llm)


def test_reply_with_no_chat_read_is_not_a_text():
    from voxos.agent.followup import followup
    from voxos.core.context import Context
    assert followup("reply ok", Context()) is None


def test_email_that_to_bob_too_after_a_text():
    _, snap, _ = run(["text sam the meeting moved to 3", "email that to bob too"])
    assert snap["mail"]["sent"][0]["body"] == "the meeting moved to 3"
    assert "bob@example.com" in snap["mail"]["sent"][0]["to"]


def test_send_that_to_sam_instead_after_a_text():
    _, snap, llm = run(["text alex call me when you're free", "actually send that to sam instead"])
    assert [m["text"] for m in snap["messages"]["sent"]] == ["call me when you're free"] * 2
    assert "Sam" in snap["messages"]["sent"][1]["to"] and no_model(llm)


# -- emails --------------------------------------------------------------------------------------------------------------
def test_read_the_first_email_then_who_sent_it():
    res, _, llm = run(["read me the first email", "who sent that"])
    assert "Thursday" in res[0].spoken_reply and "alice" in res[1].spoken_reply.lower() and no_model(llm)


def test_what_did_bob_want_after_the_inbox_was_listed():
    res, _, llm = run(["check my email", "what did bob want"])
    assert "Tacos" in res[-1].spoken_reply and no_model(llm)


def test_what_did_someone_not_in_the_list_want_is_not_picked():
    res, _, _ = run(["check my email", "what did carol want"])
    assert "Tacos" not in res[-1].spoken_reply and "Thursday" not in res[-1].spoken_reply


# -- apps, settings, tabs ------------------------------------------------------------------------------------------------
def test_quit_the_first_two_after_opening_three():
    _, snap, _ = run(["open slack, spotify and notes", "quit the first two"])
    assert "Slack" not in snap["running"] and "Spotify" not in snap["running"] and "Notes" in snap["running"]


def test_a_switch_with_too_on_the_end():
    _, snap, _ = run(["turn off wifi", "turn bluetooth off too", "undo that"])
    assert snap["settings"]["bluetooth"] is True and snap["settings"]["wifi"] is False


def test_close_it_after_a_page_closes_its_tab_and_undo_opens_it_again():
    res, snap, _ = run(["open youtube.com", "close it", "undo that"])
    assert res[1].steps[0].action.tool == "close_tab"
    assert any("youtube" in t["url"] for t in snap["browser"]["tabs"])


# -- go back with nothing to go back to ----------------------------------------------------------------------------------
def test_go_back_first_thing_with_a_page_that_has_no_history():
    res, snap, llm = run(["go back"], setup={"tabs": [{"url": "https://github.com"}]})
    assert "no page to go back" in res[0].spoken_reply and no_model(llm)
    assert not any(a.tool == "switch_tab" for p in res[0].plans for a in p.actions)


def test_go_back_first_thing_with_no_browser():
    res, _, llm = run(["go back"])
    assert "nothing to go back" in res[0].spoken_reply.lower() and no_model(llm)


def test_go_back_after_two_pages_still_goes_back():
    _, snap, _ = run(["open youtube.com", "now go to github.com", "go back"])
    assert "youtube" in snap["browser"]["tabs"][-1]["url"]


# -- a note passed on to a group -----------------------------------------------------------------------------------------
def test_note_and_text_it_to_the_group():
    _, snap, _ = run(["write a note saying bring snacks and text it to the group"], setup={"chats": {"Family": "c1"}})
    assert [n["body"] for n in snap["notes"]] == ["bring snacks"]
    assert snap["messages"]["sent"][0]["text"] == "bring snacks" and "Family" in snap["messages"]["sent"][0]["to"]


def test_note_and_send_it_to_a_named_group_of_several():
    _, snap, _ = run(["write a note that says the demo is at noon and send it to the family group"],
                     setup={"chats": {"Work": "c2", "Family": "c1"}})
    assert "Family" in snap["messages"]["sent"][0]["to"]
    assert not any("send it" in n["body"] for n in snap["notes"])


def test_a_note_saying_words_the_router_cut_off():
    _, snap, _ = run(["make a note saying bring snacks"], mode="rules")
    assert [n["body"] for n in snap["notes"]] == ["bring snacks"]


# -- output formats ------------------------------------------------------------------------------------------------------
def test_plan_level_why_format():
    from voxos.agent.ollama import parse_plan, plan_schema, system_prompt
    sch = plan_schema(None, "schema", plan_why=True)
    assert list(sch["properties"])[0] == "why" and "why" in sch["required"]
    assert "why" not in sch["properties"]["actions"]["items"]["properties"]
    p = system_prompt(None, plan_why=True)
    assert '{"why": "<what the request asks for' in p and '"why": "terminal in voxos"' not in p
    acts, done, errs = parse_plan('{"why": "volume down", "actions": [{"tool": "set_volume", "args": {"delta": -10}}], '
                                  '"done": true}')
    assert [a.tool for a in acts] == ["set_volume"] and done and not errs
    default = plan_schema(None, "schema")
    assert "why" in default["properties"]["actions"]["items"]["properties"] and "why" not in default["properties"]


# -- batch 2 -------------------------------------------------------------------------------------------------------------
def test_open_it_in_chrome_after_a_search():
    _, snap, llm = run(["google best tacos", "open it in chrome"])
    assert "Google Chrome" in snap["running"] and any("tacos" in t["url"] for t in snap["browser"]["tabs"])
    assert no_model(llm)


def test_a_web_address_in_a_text_keeps_its_question_mark_whole():
    from voxos.agent.messaging import split_message
    assert split_message("text sam google.com/search?q=flights+to+tokyo", ["Sam Patel"], [])[1][1] == \
        "google.com/search?q=flights+to+tokyo"
    assert split_message("text sam ok,see you at 5?yes", ["Sam Patel"], [])[1][1] == "ok, see you at 5? yes"


def test_what_did_she_want_after_a_chat_was_read():
    res, _, llm = run(["did mom text me", "what did she want"])
    assert "Call me" in res[-1].spoken_reply and no_model(llm)


def test_what_did_i_put_in_it_after_a_note():
    res, _, llm = run(["make a note called plan saying call the bank", "what did I put in it"])
    assert "call the bank" in res[-1].spoken_reply and no_model(llm)


def test_risky_why_format_keeps_a_reason_only_on_acting_steps():
    from voxos.agent.ollama import WHY_TOOLS, plan_schema
    sch = plan_schema(None, "schema", risky_why=True)
    with_why, without = sch["properties"]["actions"]["items"]["anyOf"]
    assert "why" in with_why["properties"] and "why" not in without["properties"]
    assert set(with_why["properties"]["tool"]["enum"]) <= set(WHY_TOOLS)
    assert "open_app" in without["properties"]["tool"]["enum"]


# -- files of a kind ---------------------------------------------------------------------------------------------------
KIND_FILES = {"/Users/user/Downloads/report.pdf": "r", "/Users/user/Downloads/tax_2025.pdf": "t",
              "/Users/user/Downloads/a.xlsx": "x", "/Users/user/Documents/resume.pdf": "cv"}


def test_find_the_pdfs_in_a_folder_lists_that_kind_there_without_the_model():
    res, _, llm = run(["find the pdfs in my downloads"], setup={"files": KIND_FILES})
    assert "report.pdf" in res[-1].spoken_reply and "tax_2025.pdf" in res[-1].spoken_reply
    assert "resume" not in res[-1].spoken_reply and "a.xlsx" not in res[-1].spoken_reply and no_model(llm)
    res, _, llm = run(["show me my spreadsheets"], setup={"files": KIND_FILES})
    assert "a.xlsx" in res[-1].spoken_reply and no_model(llm)


def test_move_them_to_a_folder_after_a_search_moves_every_file_found():
    _, snap, llm = run(["find the pdfs in my downloads", "move them to documents"], setup={"files": KIND_FILES})
    files = snap["files"]
    assert "/Users/user/Documents/report.pdf" in files and "/Users/user/Documents/tax_2025.pdf" in files
    assert "/Users/user/Downloads/a.xlsx" in files and no_model(llm)


# -- model plans checked -----------------------------------------------------------------------------------------------
def test_quitting_another_app_than_the_one_named_is_dropped_from_a_model_plan():
    from voxos.agent.prompting import mismatched_steps, repairable, repair_mismatched
    from voxos.core.types import Action
    plan = [Action("quit_app", {"name": "Safari"})]
    assert mismatched_steps("quit pages", plan) and repairable("quit pages", plan)
    assert repair_mismatched("quit pages", plan) == []
    for said, name in (("quit vscode", "Visual Studio Code"), ("quit spotty fly", "Spotify"), ("quit it", "Safari"),
                       ("close chrome", "Google Chrome"), ("quit everything", "Safari")):
        assert not mismatched_steps(said, [Action("quit_app", {"name": name})])


def test_a_placeholder_path_is_sent_back():
    from voxos.agent.prompting import validate_action
    assert validate_action("open_file", {"path": "/path/to/aws/credentials/file"})[0] is None
    assert validate_action("run_shell", {"command": "cat <path>"})[0] is None
    assert validate_action("open_file", {"path": "/Users/user/Documents/a.pdf"})[1] is None
