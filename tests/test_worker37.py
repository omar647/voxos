"""Worker 37: notes passed on, Slack / Messages read, folders filled right after they are made, counted Claude
sessions, Finder chains, follow-ups on a note or a page, "close everything" (D39), and the cases auto now takes from
the rules when the router isn't sure (RulePlanner.sure)."""

from voxos.agent.broad import close_everything_answer, close_everything_said
from voxos.agent.testing import ScriptedPlanner
from voxos.core.types import Action
from voxos.eval.benchmark import Task, sim_agent_factory

CONTACTS = {"Dad": "+14155550109", "Nina Ross": "nina@example.com", "Sam Patel": "+14155550102"}
FILES = {"/Users/user/Downloads/invoice.pdf": "inv", "/Users/user/Downloads/receipt2.pdf": "r",
         "/Users/user/Downloads/notes.txt": "n"}


def run(turns, mode="rules", setup=None, answers=(), plans=()):
    llm = ScriptedPlanner("ollama", plans=list(plans))
    task = Task(id="t", turns=list(turns), setup=dict(setup or {}), answers=list(answers))
    agent, backend = sim_agent_factory(mode, planners={"ollama": llm} if mode == "auto" else {})(task)
    results = [agent.handle(t) for t in turns]
    return results, backend.snapshot(), llm


# -- a note passed on ------------------------------------------------------------------------------------------------
def test_email_it_to_a_contact_after_a_note_sends_the_note():
    _, snap, _ = run(["make a note called groceries saying eggs and bread", "email it to nina"], setup={"contacts": CONTACTS})
    assert [m["body"] for m in snap["mail"]["sent"]] == ["eggs and bread"]
    assert snap["mail"]["sent"][0]["subject"] == "groceries"


def test_note_and_email_that_in_one_request():
    _, snap, _ = run(["jot down a note that says pick up the dry cleaning and email that to nina"],
                     setup={"contacts": CONTACTS})
    assert [m["body"] for m in snap["mail"]["sent"]] == ["pick up the dry cleaning"]


def test_note_and_text_it_sends_the_note_words():
    _, snap, _ = run(["write a note saying buy milk and text it to sam"], setup={"contacts": CONTACTS})
    assert [m["text"] for m in snap["messages"]["sent"]] == ["buy milk"]
    assert not any("text it" in n["body"] for n in snap["notes"])


def test_email_it_to_a_contact_with_no_address_asks_and_sends_nothing():
    res, snap, _ = run(["make a note called groceries saying eggs", "email it to dad"], setup={"contacts": CONTACTS})
    assert snap["mail"]["sent"] == [] and snap["asked"]


def test_send_it_to_a_printer_is_not_an_email():
    _, snap, _ = run(["make a note called groceries saying eggs", "email it to my desktop"], setup={"contacts": CONTACTS})
    assert snap["mail"]["sent"] == []


# -- Slack and Messages read -----------------------------------------------------------------------------------------
def test_slack_channel_read():
    res, snap, _ = run(["open slack and tell me what people are saying in random"])
    assert "Coffee" in res[-1].spoken_reply
    res, _, _ = run(["what's going on in the engineering channel"])
    assert "Deploy" in res[-1].spoken_reply


def test_slack_needs_slack_or_a_channel_word():
    from voxos.agent.everyday import slack_channel_steps
    assert slack_channel_steps("what's going on in the world", None) is None
    assert slack_channel_steps("read the general channel in slack", ["#general"])[1].args["path"] == "#general"
    assert slack_channel_steps("what's going on in #nope", ["#general"]) is None


def test_open_messages_and_read_a_persons_last_message():
    res, _, _ = run(["open messages and read me alex's last message"])
    assert "tonight" in res[-1].spoken_reply


# -- a folder filled right after it is made --------------------------------------------------------------------------
def test_move_into_the_folder_just_made():
    _, snap, _ = run(["make a folder called receipts in documents, then move invoice.pdf from downloads into it"],
                     setup={"files": FILES})
    assert "/Users/user/Documents/receipts/invoice.pdf" in snap["files"]


def test_put_two_files_in_there():
    res, snap, _ = run(["make a new folder called receipts on the desktop and put invoice.pdf and receipt2.pdf in there"],
                       setup={"files": FILES})
    assert {"/Users/user/Desktop/receipts/invoice.pdf", "/Users/user/Desktop/receipts/receipt2.pdf"} <= set(snap["files"])
    assert "receipts" in res[-1].spoken_reply


def test_move_them_is_the_files_found_last():
    _, snap, _ = run(["make a folder called stuff on the desktop", "move them into it"], mode="auto",
                     setup={"files": FILES})
    assert not any(p.startswith("/Users/user/Desktop/stuff/") for p in snap["files"])   # nothing was found
    llm = ScriptedPlanner("ollama", plans=[[Action("find_files", {"query": "pdf"})]])
    task = Task(id="t", turns=[], setup={"files": FILES})
    agent, backend = sim_agent_factory("auto", planners={"ollama": llm})(task)
    agent.handle("find the pdfs in my downloads")
    agent.handle("make a folder called stuff on the desktop")
    agent.handle("move them into it")
    files = backend.snapshot()["files"]
    assert "/Users/user/Desktop/stuff/invoice.pdf" in files and "/Users/user/Desktop/stuff/receipt2.pdf" in files
    assert "/Users/user/Downloads/notes.txt" in files


# -- counts, Finder, follow-ups --------------------------------------------------------------------------------------
def test_two_claude_sessions():
    res, snap, _ = run(["open two claude sessions"])
    # D98 (worker 54): no folder said and no answer to "Which folder?": both in the home folder, and said so
    assert len(snap["claude_sessions"]) == 2 and res[-1].spoken_reply == "Started 2 Claude sessions in your home folder."


def test_finder_then_folder_then_sort_under_auto_without_the_model():
    res, snap, llm = run(["open finder then go to downloads then sort by date"], mode="auto")
    assert llm.plan_calls == [] and snap["finder"]["dir"].endswith("Downloads")
    assert any(k["combo"] == "ctrl+option+cmd+5" for k in snap["keys"])


def test_finder_documents_folder():
    _, snap, _ = run(["open finder and go to my documents folder"], mode="auto")
    assert snap["finder"]["dir"].endswith("Documents")


def test_open_it_in_a_new_tab_after_a_page():
    _, snap, _ = run(["open youtube", "open it in a new tab"], mode="auto")
    assert len(snap["browser"]["tabs"]) == 2 and all("youtube" in t["url"] for t in snap["browser"]["tabs"])


def test_whats_in_it_after_a_note_reads_the_note():
    res, _, _ = run(["make a note called gym saying legs day", "what's in it"])
    assert "legs day" in res[-1].spoken_reply and "Notes shows" not in res[-1].spoken_reply


def test_verb_for_each_leaves_a_part_with_its_own_verb():
    from voxos.agent.loop import verb_for_each
    assert "open sort" not in verb_for_each("open finder, then go to downloads, then sort by date")
    assert verb_for_each("go to reddit, then hacker news") == "go to reddit, then go to hacker news"


# -- close everything (D39) ------------------------------------------------------------------------------------------
def test_close_everything_asks_once():
    res, snap, _ = run(["close everything"], setup={"running": ["Safari", "Notes"]})
    assert len(snap["asked"]) == 1 and "Safari" in snap["running"]
    _, snap, _ = run(["close everything"], setup={"running": ["Safari", "Notes"]}, answers=["quit them"])
    assert "Safari" not in snap["running"] and "Notes" not in snap["running"]
    _, snap, _ = run(["close it all"], setup={"running": ["Safari", "Notes"]}, answers=["just the windows"])
    assert "Safari" in snap["running"] and any(k["combo"] == "option+cmd+w" for k in snap["keys"])


def test_close_everything_words():
    assert close_everything_said("close everything") and close_everything_said("ok close it all please")
    assert not close_everything_said("close everything in safari")
    assert close_everything_answer("yes") is None and close_everything_answer("the windows") == "windows"
    assert close_everything_answer("quit the apps") == "quit" and close_everything_answer("no") is None


# -- auto takes the rules' plan when they were taught the case --------------------------------------------------------
def test_sure_cases_skip_the_model_under_auto():
    for turns, setup in ((["open chrome and show my history"], {}), (["mute the sound and lock the screen"], {}),
                         (["skip this song, it's bad"], {"media": {"playing": True}}),
                         (["next song, this one is terrible"], {"media": {"playing": True}}),
                         (["open safari", "open notes", "go back"], {})):
        res, snap, llm = run(turns, mode="auto", setup=setup)
        assert llm.plan_calls == [], turns
    _, snap, _ = run(["next song, this one is terrible"], setup={"media": {"playing": True}})
    assert snap["media"]["track_index"] == 1 and snap["typed"] == []


def test_unsure_request_the_rules_were_not_taught_still_goes_to_the_model():
    res, snap, llm = run(["put youtube up in google chrome"], mode="auto",
                         plans=[[Action("open_url", {"url": "https://youtube.com", "browser": "Google Chrome"})]])
    assert llm.plan_calls


def test_terminal_nobody_asked_for_is_sent_back():
    res, snap, llm = run(["open a private window"], mode="auto",
                         plans=[[Action("new_terminal", {"command": "open -na 'Safari' --args --private-browsing"})]])
    assert snap["terminal"]["windows"] == []


def test_reload_planned_as_a_second_switch_tab_is_the_reload():
    from voxos.agent.prompting import reload_said
    acts = [Action("switch_tab", {"query": "second"}), Action("switch_tab", {"query": "second"})]
    out = reload_said("switch to the second tab and reload it", acts)
    assert [a.tool for a in out] == ["switch_tab", "browser_nav"] and out[1].args == {"action": "reload"}
    assert reload_said("switch to the second tab", acts) == acts
