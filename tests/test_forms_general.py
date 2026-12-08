"""Forms read the general way (executors/forms.py): what to do with the form is not a value, labels said by a word
form of theirs, values put in by what they are (dates, times, counts, addresses, names), the clause left over goes
in the one field left; and the routing around it (agent/compose.py): the page first, then the rest for the page in
front; "ok send" with a filled-in form. Several paraphrases per rule, none taken from a benchmark."""

import pytest

from voxos.agent.compose import page_and_rest, submit_steps, web_form_steps
from voxos.executors.forms import match_fields, said_actions


def has(got, want):
    for k, v in want.items():
        assert v.lower() in got.get(k, "").lower(), (k, got)
    for k in got:
        assert k in want, (k, got)


# what to do with the form is not part of a value
@pytest.mark.parametrize("said", [
    "city Denver and submit it",
    "city Denver, then send it",
    "city Denver. send it off",
    "city Denver and hit submit",
    "city Denver, go ahead and submit the form",
    "city Denver but don't send it yet",
    "city Denver and click the submit button",
])
def test_the_action_is_not_part_of_the_value(said):
    assert match_fields(said, ["City", "Age"]) == {"City": "Denver"}


@pytest.mark.parametrize("said,submit,hold", [
    ("fill in my age and submit it", True, False),
    ("sign me up with kim@kim.io", True, False),
    ("register me with my email", True, False),
    ("book a table for two", True, False),
    ("file a bug titled crash", True, False),
    ("ok send", True, False),
    ("place it", True, False),
    ("enter Lee as the name but don't send it", False, True),
    ("fill it in but hold off on submitting", False, True),
    ("wait, don't submit that", False, True),
    ("put Lee in the name field, I'll send it myself", False, True),
    ("the message should say please send a catalog", False, False),
    ("fill in the name Lee", False, False),
])
def test_said_actions(said, submit, hold):
    assert said_actions(said) == (submit, hold)


# a word form of the label
@pytest.mark.parametrize("said,labels,want", [
    ("titled crash on launch", ["Title", "Steps"], {"Title": "crash on launch"}),
    ("describe it as paper stuck in the tray", ["Subject", "Description"], {"Description": "paper stuck in the tray"}),
    ("subject printer jammed, described as paper stuck", ["Subject", "Description"],
     {"Subject": "printer jammed", "Description": "paper stuck"}),
    ("comment: great service", ["Rating", "Comments"], {"Comments": "great service"}),
    ("the name's Hal Ford", ["Name", "Email"], {"Name": "Hal Ford"}),
    ("the code 4471 in the promo code field", ["Promo code"], {"Promo code": "4471"}),
    ("use the code SAVE10", ["Promo code", "Email"], {"Promo code": "SAVE10"}),
])
def test_label_word_forms(said, labels, want):
    has(match_fields(said, labels), want)


# a value said before its label
@pytest.mark.parametrize("said,want", [
    ("enter Lee Wong as the name and lee@wong.org as the email", {"Name": "Lee Wong", "Email": "lee@wong.org"}),
    ("put lee@wong.org as my email and Lee Wong as my name", {"Name": "Lee Wong", "Email": "lee@wong.org"}),
    ("lee@wong.org for email", {"Email": "lee@wong.org"}),
    ("type Lee Wong into the name field", {"Name": "Lee Wong"}),
    ("Lee Wong in the name box and lee@wong.org in the email box", {"Name": "Lee Wong", "Email": "lee@wong.org"}),
])
def test_value_before_label(said, want):
    has(match_fields(said, ["Name", "Email"]), want)


# values by what they are
@pytest.mark.parametrize("said,labels,want", [
    ("request an appointment for Sam Ortiz on tuesday at 3pm", ["Name", "Day", "Time"],
     {"Name": "Sam Ortiz", "Day": "tuesday", "Time": "3pm"}),
    ("book a table for 4 under the name Ana Lopez for saturday", ["Name", "Party size", "Date"],
     {"Name": "Ana Lopez", "Party size": "4", "Date": "saturday"}),
    ("a table for six next friday at 7:30, name Bo Li", ["Name", "Party size", "Date", "Time"],
     {"Name": "Bo Li", "Party size": "6", "Date": "next friday", "Time": "7:30"}),
    ("ship it to Ray Kim at 4 Oak Lane, zip 90210", ["Name", "Address", "Zip code"],
     {"Name": "Ray Kim", "Address": "4 Oak Lane", "Zip code": "90210"}),
    ("deliver to 22 Pine Street apt 4, 10012", ["Address", "Zip code"],
     {"Address": "22 Pine Street apt 4", "Zip code": "10012"}),
    ("sign up Ida Bell with phone 312 555 0199", ["Name", "Phone"], {"Name": "Ida Bell", "Phone": "312 555 0199"}),
    ("I'm Gil Ross, bringing 3 guests, vegetarian", ["Full name", "Guests", "Dietary needs"],
     {"Full name": "Gil Ross", "Guests": "3", "Dietary needs": "vegetarian"}),
    ("this is Mia Chen, mia@chen.dev", ["First name", "Last name", "Email"],
     {"First name": "Mia", "Last name": "Chen", "Email": "mia@chen.dev"}),
    ("from friday to sunday for two adults", ["Check-in", "Check-out", "Adults"],
     {"Check-in": "friday", "Check-out": "sunday", "Adults": "2"}),
])
def test_values_by_kind(said, labels, want):
    has(match_fields(said, labels), want)


# the clause left over goes in the one field left
@pytest.mark.parametrize("said,want", [
    ("Dee Moss, dee@moss.io, can I return a used item",
     {"Name": "Dee Moss", "Email": "dee@moss.io", "Message": "can I return a used item"}),
    ("fill that in: Dee Moss, dee@moss.io, where is my parcel",
     {"Name": "Dee Moss", "Email": "dee@moss.io", "Message": "where is my parcel"}),
    ("dee@moss.io, Dee Moss, the lid is cracked",
     {"Name": "Dee Moss", "Email": "dee@moss.io", "Message": "the lid is cracked"}),
])
def test_leftover_clause(said, want):
    has(match_fields(said, ["Name", "Email", "Message"]), want)


@pytest.mark.parametrize("said", ["scroll down", "go back", "what's on this page", "close the tab", "read it to me"])
def test_words_for_something_else_fill_nothing(said):
    assert match_fields(said, ["Search"]) == {}
    assert match_fields(said, ["Name", "Email", "Message"]) == {}


# the page first, then the rest
@pytest.mark.parametrize("said,rest", [
    ("go to clinic.com/appointment and request an appointment for Sam Ortiz",
     "request an appointment for Sam Ortiz"),
    ("on survey.io/q fill in age 34 and city Denver", "fill in age 34 and city Denver"),
    ("subscribe kai@mail.com to the newsletter on news.site.com/subscribe", "subscribe kai@mail.com to the newsletter"),
    ("head over to store.com/checkout, ship it to Ray Kim", "ship it to Ray Kim"),
    ("visit gym.com/join and sign up Ida Bell", "sign up Ida Bell"),
])
def test_page_and_rest(said, rest):
    got = page_and_rest(said)
    assert got is not None and got[1] == rest and got[0].startswith("open ")


@pytest.mark.parametrize("said", [
    "open safari, click the address bar, type github.com and press return",
    "open github.com",
    "open notes.txt and read it",
    "go to youtube.com",
])
def test_not_page_and_rest(said):
    assert page_and_rest(said) is None


def test_submit_with_a_filled_form_in_front():
    filled = lambda: {"Name": "Lee", "Email": ""}          # noqa: E731
    empty = lambda: {"Name": "", "Email": ""}              # noqa: E731
    for said in ("ok send", "submit", "send it off", "submit it now", "go ahead and submit", "book it"):
        assert [a.tool for a in submit_steps(said, filled)] == ["press_keys"], said
        assert submit_steps(said, empty) is None
    for said in ("don't send it", "send it to bob", "open notes"):
        assert submit_steps(said, filled) is None, said


def test_page_in_front_fill_then_submit_or_hold():
    labels = lambda: ["Name", "Email", "Message"]          # noqa: E731
    got = web_form_steps("the name's Hal Ford and the email hal@ford.com, then submit", labels)
    assert [a.tool for a in got] == ["fill_form", "press_keys"]
    got = web_form_steps("Vic Hale, vic@hale.org, need a quote, but don't send it", labels)
    assert [a.tool for a in got] == ["fill_form"]
    assert web_form_steps("scroll down", labels) is None


@pytest.mark.parametrize("said,verbs,want", [
    ("card number 7781, the book is Dune, renew it", ["renew"], {"Card number": "7781", "Book title": "Dune"}),
    ("card 7781 and the book title Dune then renew", ["renew"], {"Card number": "7781", "Book title": "Dune"}),
    ("the book title is Dune, please renew it now", ["renew"], {"Book title": "Dune"}),
    ("card number 7781, and extend it", ["extend"], {"Card number": "7781"}),
    ("book title Emma. renew that", ["renew"], {"Book title": "Emma"}),
])
def test_the_forms_own_button_word_is_an_action(said, verbs, want):
    has(match_fields(said, ["Card number", "Book title"], verbs), want)
    assert said_actions(said, verbs) == (True, False)


@pytest.mark.parametrize("said,want", [
    ("as Tim Ng, tim@ng.io, linkedin.com/in/timng", {"Name": "Tim Ng", "Email": "tim@ng.io",
                                                    "LinkedIn": "linkedin.com/in/timng"}),
    ("tim@ng.io, my profile is linkedin.com/in/timng, name Tim Ng", {"Name": "Tim Ng", "Email": "tim@ng.io",
                                                                    "LinkedIn": "linkedin.com/in/timng"}),
])
def test_a_label_inside_an_address_is_not_the_label(said, want):
    has(match_fields(said, ["Name", "Email", "LinkedIn"]), want)


@pytest.mark.parametrize("said,msg", [
    ("tell them my order never came, I'm Zoe Hart, zoe@hart.net", "my order never came"),
    ("I'm Zoe Hart, zoe@hart.net, let them know the box was empty", "the box was empty"),
    ("ask them whether they ship to canada, I'm Zoe Hart, zoe@hart.net", "whether they ship to canada"),
    ("zoe@hart.net, Zoe Hart, tell them that the item is broken", "the item is broken"),
    ("from Zoe Hart, zoe@hart.net, tell the team thanks", "thanks"),
])
def test_what_they_are_told_is_the_message(said, msg):
    got = match_fields(said, ["Name", "Email", "Message"])
    assert msg in got.get("Message", "") and got.get("Name") == "Zoe Hart", got
