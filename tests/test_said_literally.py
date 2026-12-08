"""Requests said the way people say them, turned into steps by the literal pre-pass (any planner): forms on a page,
settings and brightness, volume and music, files, terminals, emails, and texts (agent/*.py)."""

import pytest

from voxos.agent.compose import web_form_steps
from voxos.agent.files import file_open_steps, looks_like_file
from voxos.agent.mail import new_email_steps, reply_email_steps, send_draft_steps, spoken_addresses
from voxos.agent.messaging import same_message, several_messages
from voxos.agent.settings import settings_steps
from voxos.agent.sound import song_steps, sound_steps
from voxos.agent.terminal import known_folder, terminal_steps
from voxos.core.context import Context
from voxos.executors.forms import match_fields


def tools(steps):
    return [(a.tool, a.args) for a in steps or []]


# ------------------------------------------------------------------ forms
@pytest.mark.parametrize("said,labels,want", [
    ("full name Abe Lowe and 4 guests", ["Full name", "Guests"], {"Full name": "Abe Lowe", "Guests": "4"}),
    ("put Jane Doe as the name", ["Name", "Email"], {"Name": "Jane Doe"}),
    ("from Dana Kim, dana@kim.co: please call me back", ["Name", "Email", "Message"],
     {"Name": "Dana Kim", "Email": "dana@kim.co", "Message": "please call me back"}),
])
def test_match_fields_infers_what_was_meant(said, labels, want):
    got = match_fields(said, labels)
    for k, v in want.items():
        assert v.lower() in got.get(k, "").lower(), (k, got)


def test_web_form_steps_open_fill_submit_or_hold():
    steps = web_form_steps("sign up on example.com/signup, name Omar Haddad, email omar@haddad.io")
    assert [a.tool for a in steps] == ["open_url", "wait", "fill_form", "press_keys"]
    held = web_form_steps("on example.com/signup fill in my name Ana Ruiz and email ana@ruiz.es, but don't submit yet")
    assert [a.tool for a in held] == ["open_url", "wait", "fill_form"]
    assert web_form_steps("open github.com") is None


# ------------------------------------------------------------------ settings
def test_brightness_steps():
    steps = settings_steps("set brightness to 40")
    assert ("set_field", {"app": "System Settings", "path": "Brightness", "value": "40"}) in tools(steps)
    assert any(a.tool == "set_field" and a.args["value"].startswith("-") for a in settings_steps("dim the screen a bit"))
    assert any(a.args.get("value") == "0" for a in settings_steps("turn the brightness all the way down"))


def test_settings_keep_and_off():
    steps = tools(settings_steps("turn off the wifi but leave bluetooth alone"))
    assert any(t == "set_toggle" and a.get("on") is False and "wi" in a["label"].lower() for t, a in steps)
    assert not any("bluetooth" in str(a).lower() for _, a in steps)


# ------------------------------------------------------------------ sound
@pytest.mark.parametrize("said,want", [
    ("crank it all the way up", [("set_volume", {"level": 100})]),
    ("turn the volume up by 10", [("set_volume", {"delta": 10})]),
    ("play music at volume thirty", [("media", {"action": "play"}), ("set_volume", {"level": 30})]),
])
def test_sound_steps(said, want):
    assert tools(sound_steps(said, Context())) == want


def test_skip_songs_and_more():
    assert [a.args.get("action") for a in sound_steps("skip two songs ahead", Context())] == ["next", "next"]
    ctx = Context()
    ctx.volumes = [(60, 50, -10)]
    assert tools(sound_steps("more", ctx)) == [("set_volume", {"delta": -10})]


def test_song_steps_by_name_only():
    steps = song_steps("play midnight city by m83", ["Music"])
    assert steps and steps[-1].tool == "click_text"
    assert song_steps("play music and skip two songs", ["Music"]) is None


# ------------------------------------------------------------------ files
FILES = ["/Users/user/Documents/resume.pdf", "/Users/user/Documents/budget-2026.xlsx", "/Users/user/Downloads/report.pdf",
         "/Users/user/Documents/report-notes.md"]


def find(q):
    return [f for f in FILES if q.lower() in f.lower()]


def test_file_open_steps():
    assert tools(file_open_steps("open my resume", find)) == [("open_file", {"path": FILES[0]})]
    assert tools(file_open_steps("open the budget spreadsheet", find)) == [("open_file", {"path": FILES[1]})]
    assert tools(file_open_steps("open report.pdf", find)) == [("open_file", {"path": FILES[2]})]
    assert file_open_steps("open spotify", find, ["Spotify"]) is None
    assert looks_like_file("report.docx") and not looks_like_file("github.com")


# ------------------------------------------------------------------ terminal
FOLDERS = ["/Users/user/code/voxos", "/Users/user/code/website", "/Users/user/Downloads",
           "/Users/user/Desktop/opengrid-main/opengrid-terminal"]


def test_known_folder_is_exact():
    assert known_folder("opengrid terminal", FOLDERS).endswith("opengrid-terminal")
    assert known_folder("my downloads", FOLDERS) == "/Users/user/Downloads"
    assert known_folder("a terminal", FOLDERS) is None and known_folder("vox", FOLDERS) is None


def test_terminal_steps():
    assert tools(terminal_steps("pop open a terminal in opengrid terminal", FOLDERS, False)) == \
        [("new_terminal", {"cwd": FOLDERS[3]})]
    typed = tools(terminal_steps("run ls there", FOLDERS, True))
    assert typed[1] == ("type_text", {"text": "ls"})
    assert terminal_steps("run ls there", FOLDERS, False) is None


# ------------------------------------------------------------------ mail
def contact(name):
    return {"priya": "Priya Shah", "leo": "Leo Brooks"}.get(name.lower())


def test_spoken_addresses():
    assert spoken_addresses("email team at startup dot io running late") == "email team@startup.io running late"
    assert spoken_addresses("meet me at the park") == "meet me at the park"


def test_new_email_send_and_draft():
    sent = tools(new_email_steps("email priya that the report is ready", contact))
    assert ("set_field", {"app": "Mail", "path": "To", "value": "Priya Shah"}) in sent
    assert sent[-1] == ("click", {"app": "Mail", "path": "Send"})
    draft = tools(new_email_steps("draft an email to priya about the offsite but don't send it yet", contact))
    assert ("set_field", {"app": "Mail", "path": "Subject", "value": "the offsite"}) in draft
    assert ("click", {"app": "Mail", "path": "Send"}) not in draft
    written = tools(new_email_steps("write leo an email titled slides saying here are the slides from today", contact))
    assert ("click", {"app": "Mail", "path": "Send"}) not in written       # "write" never sends unless "send it"
    assert new_email_steps("email bob that hi", contact) is None           # no such contact: the planners take it


def test_reply_email_needs_one_email_and_sends_only_when_said():
    fits = lambda q: {"bob lunch": 1, "lunch": 1, "bob": 1, "alice": 2}.get(q, 0)
    steps = tools(reply_email_steps("reply to bob's lunch email saying sounds good", fits))
    assert ("show_email", {"query": "bob lunch"}) in steps and steps[-1][0] == "set_field"
    sent = tools(reply_email_steps("reply to bob's lunch email saying sounds good and send it", fits))
    assert sent[-1] == ("click", {"app": "Mail", "path": "Send"})
    assert reply_email_steps("reply to alice's email saying ok", fits) is None   # two fit: the agent asks


def test_send_draft_picks_one():
    drafts = [{"to": "alice@example.com", "subject": "Numbers", "send": "1/0/0"},
              {"to": "leo.brooks@example.com", "subject": "Personal", "send": "0/0/0"}]
    assert tools(send_draft_steps("send the draft to alice, not the other one", drafts)) == \
        [("click", {"app": "Mail", "path": "1/0/0"})]
    assert send_draft_steps("send the draft I have open", drafts) is None
    assert send_draft_steps("send the draft I have open", drafts[:1]) is not None


def test_a_draft_with_no_recipient_asks_who():
    drafts = [{"to": "", "subject": "Budget", "send": "0/0/0", "to_path": "0/1"}]
    asked = []
    steps = send_draft_steps("send the budget email", drafts, lambda n: None, lambda d: asked.append(d) or
                             "to kim at example dot com")
    assert tools(steps) == [("set_field", {"app": "Mail", "path": "To", "value": "kim@example.com"}),
                            ("click", {"app": "Mail", "path": "Send"})]
    assert asked == drafts
    assert send_draft_steps("send the budget draft", drafts, None, lambda d: None) == []    # no answer: nothing
    assert send_draft_steps("send the budget draft", drafts) is None                       # nobody to ask


def test_a_draft_in_closed_mail_is_found_and_asked_for():
    from voxos.eval.benchmark import Task, run, sim_agent_factory
    t = Task("d", ["send the budget email"], setup={"mail_drafts": [{"to": "", "subject": "Budget", "body": "x"}],
                                                    "contacts": {"Kim Wu": "kim@example.com"}},
             check=[{"path": "mail.sent", "len": 1}, {"any": "mail.sent", "where": {"to": {"icontains": "kim"}}}],
             tags=["simple"], answers=["kim"])
    r = run(sim_agent_factory("rules"), [t])["results"][0]
    assert r["passed"], r["failed_checks"]
    assert r["turns"][0]["reply"] == "Opened Mail, filled in To and clicked Send."


# ------------------------------------------------------------------ texts
CONTACTS = ["Mom", "Dad", "Sam Patel", "Priya Shah", "Jordan Lee"]


def test_same_message_and_several():
    assert same_message("tell dad too", ("Mom", "I landed"), CONTACTS) == ("dad", "I landed")
    two = several_messages("text mom i landed and text dad i landed too", CONTACTS)
    assert two and len(two) == 2


def test_the_same_to_the_other_one_of_that_name():
    contacts = CONTACTS + ["Sam Ortiz", "Jordan Park"]
    assert same_message("send the same to the other sam", ("Sam Patel", "hi"), contacts) == ("Sam Ortiz", "hi")
    assert same_message("and the same to the other one", ("Jordan Lee", "ok"), contacts) == ("Jordan Park", "ok")
    assert same_message("send the same to the other sam", ("Sam Ortiz", "hi"), contacts) == ("Sam Patel", "hi")
    assert same_message("send the same to the other priya", ("Priya Shah", "hi"), contacts) is None   # no other


# ------------------------------------------------------------------ files moved, deleted, made
from voxos.agent.fileops import Files, file_steps  # noqa: E402
from voxos.agent.rules import site_list_steps  # noqa: E402

DISK = {"/Users/user/Downloads/old_invoice.pdf", "/Users/user/Downloads/a.dmg", "/Users/user/Downloads/b.dmg",
        "/Users/user/Desktop/todo.txt", "/Users/user/Desktop/Screenshot 1.png", "/Users/user/.zshrc",
        "/Users/user/code/voxos/README.md"}


def disk():
    dirs = {"~/Desktop": "/Users/user/Desktop", "~/Downloads": "/Users/user/Downloads", "~/Documents":
            "/Users/user/Documents", "~": "/Users/user"}
    return Files(["/Users/user/code/voxos"], lambda p: dirs[p],
                 lambda q: [f for f in DISK if q.lower() in f.rsplit("/", 1)[-1].lower()], lambda p: p in DISK)


def cmd(said, last=None):
    steps = file_steps(said, disk(), last)
    return steps[0].args["command"] if steps else None


def test_file_steps():
    assert cmd("delete old_invoice.pdf from my downloads") == "rm /Users/user/Downloads/old_invoice.pdf"
    assert cmd("delete every dmg in downloads") == "rm /Users/user/Downloads/a.dmg /Users/user/Downloads/b.dmg"
    assert cmd("delete the installer dmg in my downloads") is None          # two dmgs: not this one
    assert cmd("delete the screenshots on my desktop") == "rm '/Users/user/Desktop/Screenshot 1.png'"
    assert cmd("rename todo.txt on the desktop to todo-list.txt") == \
        "mv /Users/user/Desktop/todo.txt /Users/user/Desktop/todo-list.txt"
    assert cmd("copy readme.md from voxos to the desktop") == \
        "cp /Users/user/code/voxos/README.md /Users/user/Desktop/README.md"
    assert cmd("add a line 'walk the dog' to todo.txt on my desktop") == "echo 'walk the dog' >> /Users/user/Desktop/todo.txt"
    assert cmd("append alias gs='git status' to my .zshrc").endswith(">> /Users/user/.zshrc")
    assert cmd("make an empty file called a.txt in downloads") == "touch /Users/user/Downloads/a.txt"
    assert cmd("move it to documents", "/Users/user/Desktop/todo.txt") == \
        "mv /Users/user/Desktop/todo.txt /Users/user/Documents/todo.txt"
    assert cmd("delete nothing.pdf from my downloads") is None


def test_site_lists():
    assert [a.args["url"] for a in site_list_steps("open youtube, github and the python docs")] == \
        ["https://www.youtube.com", "https://github.com", "https://docs.python.org/3/"]
    assert [a.args["query"] for a in site_list_steps("close youtube and apple")] == ["youtube.com", "apple.com"]
    assert site_list_steps("open spotify and github", ["Spotify"]) is None
    assert site_list_steps("open github") is None
