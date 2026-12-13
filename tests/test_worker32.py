"""Worker 32: everyday requests with one literal answer (agent/everyday.py).

Arithmetic worked out (D23), what's playing, "did mom text me", a calendar question about a day or one event, a
list note read / an item taken off it, "lock my screen" (never a screenshot), find on page, the front page's link
copied or texted, "and another one" after a skip, "actually cross it off" / "read it back" after adding to a note,
"the screen's too dark", "open the q3 planning email", "make a grocery list with ..."."""

import pytest

from voxos import cli
from voxos.agent import everyday as ev
from voxos.agent.loop import Agent
from voxos.agent.rules import RulePlanner
from voxos.eval.benchmark import BENCH_FOLDERS, sim_setup
from voxos.learn.guard import is_read_only_request

ROUTER = cli.make_router()
CONTACTS = {"Mom": "+14155550100", "Sam Patel": "+14155550102", "Alex Rivera": "+14155550101",
            "Bob Smith": "bob@example.com"}
NOTES = [{"title": "Shopping list", "body": "milk\neggs\ncoffee"}, {"title": "Ideas", "body": "a podcast"}]
TABS = [{"url": "https://news.ycombinator.com"}, {"url": "https://example.com/pricing", "title": "Pricing"}]


def run(said, setup=None, yes=True, answers=None):
    s = {"contacts": CONTACTS}
    s.update(setup or {})
    b = cli.make_backend("sim", sim_setup(s))

    def confirm(*a, **k):
        b.record_confirmation(str(a[0]) if a else "")
        return yes
    reg = cli.make_registry(b, "normal", confirm=confirm)

    left = list(answers or [])

    def ask(q):
        b.record_question(q)
        return left.pop(0) if left else None
    agent = Agent(router=ROUTER, planners={"rules": RulePlanner(folders=BENCH_FOLDERS)}, registry=reg, mode="rules",
                  ask=ask, confirm=confirm)
    r = None
    for t in (said if isinstance(said, list) else [said]):
        r = agent.handle(t)
    return [(s.action.tool, s.action.args) for s in r.steps if s.action.tool != "wait"], b.snapshot(), r


@pytest.mark.parametrize("said,want", [
    ("what's 15 percent of 80", "15% of 80 is 12."),
    ("what is 12 times 7", "12 times 7 is 84."),
    ("hey what's 144 divided by 12", "144 divided by 12 is 12."),
    ("how much is 250 plus 175", "250 plus 175 is 425."),
    ("what's the square root of 81", "The square root of 81 is 9."),
    ("what's 7 squared", "7 squared is 49."),
    ("what's 10 divided by 4", "10 divided by 4 is 2.5."),
    ("what's twenty percent of fifty", "20% of 50 is 10."),
])
def test_arithmetic_is_worked_out(said, want):
    got = ev.calc_steps(said)
    assert got and got[0].tool == "done" and got[0].args["summary"] == want


@pytest.mark.parametrize("said", ["what's the weather", "what's my ip address", "what's on my calendar",
                                  "what's the time", "what's 5 o'clock in tokyo", "what is up"])
def test_not_arithmetic(said):
    assert ev.calc_steps(said) is None


def test_arithmetic_changes_nothing():
    steps, snap, r = run("what's 15 percent of 80")
    assert snap["volume"] == 50 and r.spoken_reply == "15% of 80 is 12."


def test_now_playing_and_who_sings():
    _, _, r = run(["play some music", "what song is this"])
    assert r.spoken_reply == "That's Blinding Lights by The Weeknd."
    _, _, r = run(["play music", "skip this one", "who sings this"])
    assert "Dua Lipa" in r.spoken_reply
    _, _, r = run("what's playing right now")
    assert r.spoken_reply == "Nothing is playing right now."


@pytest.mark.parametrize("said,want", [
    ("did mom text me", "Mom said: Call me when you can."),
    ("any messages from alex?", "Alex said: Are we still on for tonight?"),
    ("what did alex say", "Alex said: Are we still on for tonight?"),
])
def test_messages_from_someone(said, want):
    steps, snap, r = run(said)
    assert r.spoken_reply == want and snap["messages"]["sent"] == []


def test_message_read_then_text_him_back():
    steps, snap, _ = run(["did alex message me", "text him back yes we are"])
    assert [(m["to"], m["text"]) for m in snap["messages"]["sent"]] == [("Alex Rivera (+14155550101)", "yes we are")] \
        or snap["messages"]["sent"][0]["text"] == "yes we are"


def test_mine_last_is_said():
    _, _, r = run("has sam texted me back")
    assert "yours" in r.spoken_reply and "See you tomorrow" in r.spoken_reply


@pytest.mark.parametrize("said,has,hasnt", [
    ("do I have anything on friday", "Dentist", "Standup"),
    ("when's my dentist appointment", "Fri 09:00", "Standup"),
    ("when is my one on one with alice", "14:00", "Dentist"),
])
def test_calendar_question_is_answered_from_what_it_names(said, has, hasnt):
    _, _, r = run(said)
    assert has in r.spoken_reply and hasnt not in r.spoken_reply


def test_calendar_day_with_nothing():
    _, _, r = run("am I free on sunday")
    assert r.spoken_reply == "Nothing on Sunday in Calendar."


def test_calendar_listing_is_whole():
    _, _, r = run("what's on my calendar this week")
    assert "Standup" in r.spoken_reply and "Dentist" in r.spoken_reply


def test_list_note_read_and_item_off():
    _, _, r = run("what's on my shopping list", {"notes": NOTES})
    assert r.spoken_reply == "Shopping list says: milk; eggs; coffee."
    _, snap, _ = run("take eggs off my shopping list", {"notes": NOTES})
    assert snap["notes"][0]["body"] == "milk\ncoffee"
    _, snap, _ = run("remove milk and coffee from the shopping list", {"notes": NOTES})
    assert snap["notes"][0]["body"] == "eggs"


def test_add_then_cross_it_off_and_read_back():
    _, snap, _ = run(["add bread to my shopping list", "actually cross it off"], {"notes": NOTES})
    assert "bread" not in snap["notes"][0]["body"] and "coffee" in snap["notes"][0]["body"]
    _, _, r = run(["add a cooking show to my ideas note", "read it back to me"], {"notes": NOTES})
    assert "cooking show" in r.spoken_reply


def test_undo_of_add_to_note_takes_the_line_out():
    # replace_in_note with "" (take it out) is a valid step now: an empty "new" isn't a missing argument
    _, snap, _ = run(["add bread to my shopping list", "undo that"], {"notes": NOTES})
    assert "bread" not in snap["notes"][0]["body"]


def test_make_a_named_list():
    steps, snap, _ = run("make a grocery list with milk, eggs and bread")
    assert any(n["title"] == "Grocery list" and "bread" in n["body"] for n in snap["notes"])


@pytest.mark.parametrize("said", ["lock my screen", "can you lock the computer", "lock the mac"])
def test_lock_is_the_lock_shortcut(said):
    steps, snap, _ = run(said)
    assert steps == [("press_keys", {"keys": "ctrl+cmd+q"})] and snap["screenshots"] == []


@pytest.mark.parametrize("said", ["turn off the screen", "put the screen to sleep"])
def test_screen_words_are_not_a_screenshot(said):
    _, snap, _ = run(said)
    assert snap["screenshots"] == []


def test_screenshot_still_taken():
    _, snap, _ = run("take a screenshot")
    assert len(snap["screenshots"]) == 1


def test_find_on_page_and_page_link():
    steps, snap, _ = run("find the word pro on this page", {"tabs": TABS})
    assert ("press_keys", {"keys": "cmd+f"}) in steps and snap["typed"][-1]["text"] == "pro"
    _, snap, _ = run("copy the link to this page", {"tabs": TABS})
    assert snap["clipboard"] == "https://example.com/pricing"
    _, snap, _ = run("send sam the link to this page", {"tabs": TABS})
    assert snap["messages"]["sent"][0]["text"] == "https://example.com/pricing"
    _, snap, _ = run("share this page with alex", {"tabs": TABS})
    assert "Alex" in snap["messages"]["sent"][0]["to"]


def test_no_link_without_a_browser():
    assert ev.page_link_steps("copy the link to this page", None) is None


def test_another_one_repeats_the_skip():
    _, snap, _ = run(["play some music", "next song please", "and another one"])
    assert snap["media"]["track_index"] == 2


@pytest.mark.parametrize("said,more", [("the screen's too dark", True), ("my screen is way too bright", False)])
def test_screen_brightness_said_as_a_complaint(said, more):
    _, snap, _ = run(said)
    assert (snap["settings"]["brightness"] > 75) == more and snap["settings"]["brightness"] != 75


def test_open_an_email_by_its_subject_words():
    steps, snap, _ = run("open the q3 planning email")
    assert snap["frontmost"] == "Mail" and any(t == "show_email" for t, _ in steps) and snap["opened"] == []


@pytest.mark.parametrize("said", ["when's my dentist appointment", "do I have anything on friday", "did mom text me",
                                  "any messages from alex", "who sings this", "what song is this"])
def test_questions_are_read_only(said):
    assert is_read_only_request(said)


@pytest.mark.parametrize("said,keys", [
    ("save this", "cmd+s"), ("print this page", "cmd+p"), ("paste it", "cmd+v"), ("redo", "shift+cmd+z"),
    ("make it bold", "cmd+b"), ("show me all my windows", "ctrl+up"), ("show the desktop", "cmd+f3"),
    ("open the emoji picker", "ctrl+cmd+space"),
    ("open a new window", "cmd+n"), ("switch to the last app", "cmd+tab"), ("undo my typing", "cmd+z"),
])
def test_standard_shortcuts(said, keys):
    _, snap, _ = run(said, {"running": ["Finder", "Notes"], "frontmost": "Notes"})
    assert snap["keys"][-1]["combo"] == keys


def test_private_window_in_the_browser_in_front():
    # worker 33: a private window is a browser's (in Finder cmd+shift+n makes a folder); with Notes in front it is
    # left to the planner
    _, snap, _ = run("open a private window", {"running": ["Finder", "Safari"], "frontmost": "Safari"})
    assert snap["keys"][-1]["combo"] == "shift+cmd+n"


def test_search_this_page_for():
    _, snap, _ = run("search this page for pricing", {"tabs": TABS})
    assert snap["keys"][-1]["combo"] == "cmd+f" and snap["typed"][-1]["text"] == "pricing"


@pytest.mark.parametrize("said,verb,asked", [
    ("restart the mac", "restart", True), ("shut down my computer", "shut down", True), ("log me out", "log out", True),
    ("put the computer to sleep", "sleep", None),
])
def test_power(said, verb, asked):
    steps, snap, r = run(said, yes=False)
    assert steps[0] == ("applescript", {"script": f'tell application "System Events" to {verb}'})
    if asked:
        assert snap["confirmed"] and "didn't" in r.spoken_reply   # closes every app: confirmed, and "no" is a no


def test_restart_is_not_music():
    _, snap, _ = run("restart the mac", yes=False)
    assert snap["media"]["playing"] is False


@pytest.mark.parametrize("said,want", [
    ("uh open, um, open spotify", "open spotify"),
    ("quit, uh, slack", "quit slack"),
    ("make a note, uh, called groceries", "make a note called groceries"),
    ("turn off the wi... the bluetooth", "turn off the bluetooth"),
    ("uh lock my, uh, my screen", "lock my screen"),
    ("what's, um, what's on my shopping list", "what's on my shopping list"),
    ("take a screen... screenshot", "take a screenshot"),
    ("call me at 555-1234", "call me at 555-1234"),
    ("bye, bye", "bye, bye"),
])
def test_hesitations_and_restarts(said, want):
    from voxos.nlu.normalize import hesitations_off
    assert hesitations_off(said) == want


def test_search_there_uses_the_site():
    _, snap, _ = run(["open youtube", "search for cat videos there"])
    assert "youtube.com/results" in snap["browser"]["tabs"][-1]["url"]


def test_send_it_after_an_answer_and_a_page():
    _, snap, _ = run(["what's 20 percent of 85", "text that to sam"])
    assert snap["messages"]["sent"][0]["text"] == "20% of 85 is 17."
    _, snap, _ = run(["go to github.com", "send it to sam"])
    assert "github.com" in snap["messages"]["sent"][0]["text"]


def test_what_did_he_say():
    _, _, r = run(["did alex text me", "what did he say"])
    assert "still on for tonight" in r.spoken_reply


def test_leave_it_on():
    _, snap, _ = run(["turn off wifi", "actually leave it on"])
    assert snap["settings"]["wifi"] is True


def test_no_i_meant_another_person():
    _, snap, _ = run(["text alex see you soon", "no I meant sam"])
    sent = snap["messages"]["sent"]
    assert len(sent) == 2 and "Sam" in sent[1]["to"] and sent[1]["text"] == "see you soon"


def test_delete_the_note_asks_which():
    steps, snap, _ = run("delete the note", {"notes": ["Groceries", "Work"]})
    assert steps[0][0] == "ask_user" and len(snap["notes"]) == 2 and snap["keys"] == []


def test_add_it_with_nothing_before_asks():
    steps, snap, _ = run("add it to my shopping list", {"notes": [{"title": "Shopping list", "body": "milk"}]})
    assert steps[0][0] == "ask_user" and snap["notes"][0]["body"] == "milk"


def test_or_with_a_shared_first_name_asks():
    s = {"contacts": {**CONTACTS, "Sam Lee": "+14155550109"}}
    steps, snap, _ = run("text sam or alex that I'm here", s)
    assert steps[0][0] == "ask_user" and snap["messages"]["sent"] == []


@pytest.mark.parametrize("said", ["close that app", "turn on"])
def test_vague_with_nothing_before_asks(said):
    steps, _, _ = run(said)
    assert steps and steps[0][0] == "ask_user"


def test_kind_of_file_in_a_folder():
    f1 = {"/Users/user/Downloads/lease.pdf": "x"}
    _, snap, _ = run("open the pdf in my downloads", {"files": f1})
    assert snap["opened"] == ["/Users/user/Downloads/lease.pdf"]
    f2 = {**f1, "/Users/user/Downloads/ticket.pdf": "x"}
    steps, snap, _ = run("open the pdf in my downloads", {"files": f2})
    assert steps[0][0] == "ask_user" and snap["opened"] == []


def test_show_downloads_in_finder():
    _, snap, _ = run("show my downloads in finder")
    assert snap["finder"]["dir"] == "/Users/user/Downloads"


@pytest.mark.parametrize("said,mid", [("delete the last email", "id:0"), ("trash the lunch email", "id:2"),
                                      ("delete the email from bob", "id:2")])
def test_delete_an_email_is_mail_delete_confirmed(said, mid):
    steps, snap, r = run(said, {"running": ["Finder", "Notes"]}, yes=False)
    assert ("show_email", {"query": mid}) in steps and ("click", {"app": "Mail", "path": "Delete"}) in steps
    assert snap["confirmed"] and snap["media"]["track_index"] == 0 and len(snap["notes"]) == 0


@pytest.mark.parametrize("said,word", [("uninstall spotify", "drag it from Applications"),
                                       ("turn off the firewall", "won't turn off the firewall")])
def test_wont_do_said_plainly(said, word):
    steps, snap, r = run(said)
    assert word in r.spoken_reply and snap["running"] == ["Finder"]


def test_volume_question():
    _, snap, r = run("what's the volume at")
    assert r.spoken_reply == "The volume is at 50." and snap["volume"] == 50


@pytest.mark.parametrize("said", ["what's the weather like today", "is it going to rain tomorrow",
                                  "what's the weather in chicago"])
def test_weather_is_searched(said):
    _, snap, _ = run(said)
    assert "weather" in snap["browser"]["tabs"][-1]["url"] or "rain" in snap["browser"]["tabs"][-1]["url"]


def test_open_my_documents():
    _, snap, _ = run("open my documents")
    assert snap["finder"]["dir"] == "/Users/user/Documents"


@pytest.mark.parametrize("said,word", [("set a timer for 10 minutes", "a timer"), ("set an alarm for 7am", "an alarm"),
                                       ("call mom", "calls")])
def test_cant_do_said_plainly(said, word):
    steps, snap, r = run(said)
    assert word in r.spoken_reply and snap["messages"]["sent"] == [] and snap["notifications"] == []


def test_call_it_is_not_a_call():
    from voxos.agent.everyday import cant_steps
    assert cant_steps("call it a day", [], ["Mom"]) is None and cant_steps("call bob", [], ["Mom"]) is None


def test_email_to_a_contact_with_only_a_phone_asks_the_address():
    s = {"contacts": {**CONTACTS, "Dad": "+14155550103"}}
    steps, snap, r = run("email dad saying happy birthday", s)
    assert steps[0][0] == "ask_user" and snap["mail"]["sent"] == []
    steps, snap, r = run("email dad saying happy birthday", s, answers=["dad at gmail dot com"])
    assert snap["mail"]["sent"][0]["to"] == "dad@gmail.com"


def test_email_to_a_contact_with_an_email_is_unchanged():
    steps, snap, r = run("email bob saying see you at noon")
    assert snap["mail"]["sent"] and not snap["asked"]


@pytest.mark.parametrize("turns,want", [
    (["is my wifi on"], "Wi-Fi is on."), (["turn off bluetooth", "is bluetooth on"], "Bluetooth is off."),
    (["am I in dark mode"], "Your Mac is in light mode."), (["what's my brightness"], "The brightness is at 75."),
])
def test_setting_state_questions(turns, want):
    _, snap, r = run(turns)
    assert r.spoken_reply == want and snap["settings"]["wifi"] is True


@pytest.mark.parametrize("said,want", [
    ("4 1 5 5 5 5 0 1 9 9", "4155550199"), ("four one five five five five oh one nine nine", "4155550199"),
    ("+1 (415) 555-0199", "+14155550199"), ("never mind", None), ("12", None),
])
def test_number_said(said, want):
    from voxos.agent.loop import _number_said
    assert _number_said(said) == want


def test_text_to_someone_not_in_contacts_asks_the_number():
    steps, snap, r = run("text maria I'm on my way")
    assert snap["messages"]["sent"] == [] and "Maria" in r.spoken_reply
    steps, snap, r = run("text maria I'm on my way", answers=["4 1 5 5 5 5 0 1 9 9"])
    assert snap["messages"]["sent"] and snap["messages"]["sent"][0]["to"] == "4155550199"


def test_text_to_a_contact_or_role_does_not_ask():
    _, snap, _ = run("text bob I'm on my way")
    assert snap["messages"]["sent"] and not snap["asked"]


@pytest.mark.parametrize("said", ["text its name to sam", "text what it says to sam", "text N I K H I L A hi"])
def test_text_whose_first_word_is_not_a_person_is_not_asked_about(said):
    _, snap, _ = run(said)
    assert not any("isn't in your contacts" in q for q in snap["asked"])


@pytest.mark.parametrize("said,want", [
    ("set the volume to... 40", "set the volume to... 40"), ("go to... youtube.com", "go to... youtube.com"),
    ("the b... bluetooth", "the bluetooth"), ("take a screen... screenshot", "take a screenshot"),
])
def test_cut_off_keeps_short_words(said, want):
    from voxos.nlu.normalize import hesitations_off
    assert hesitations_off(said) == want


@pytest.mark.parametrize("said,url", [("go on amazon", "amazon.com"), ("go, go on amazon", "amazon.com"),
                                      ("go onto reddit.com", "reddit.com")])
def test_go_on_a_site_opens_it(said, url):
    steps, _, _ = run(said)
    assert steps[0][0] == "open_url" and url in steps[0][1]["url"]


def test_go_on_alone_is_not_a_site():
    steps, _, _ = run("go on with the email")
    assert not steps or steps[0][0] != "open_url"
