"""Forms, round 5: values said the way they are spoken (an email with "underscore" / "dash", digits one by one, a
number in words, "half past seven", a web address with "dot"), a first and last name said for one Name field, "the
same for the X", fillers, clearing the whole form, the field's value asked back, and a spoken answer to "What should
I put in the Email field?"."""

import pytest

from voxos import cli
from voxos.eval.benchmark import Task, sim_agent_factory
from voxos.executors.forms import cleared_fields, match_fields, spoken_email, spoken_value

FACTORY = sim_agent_factory("rules", router=cli.make_router(), planners={})
SIGNUP = {"web_forms": {"example.com/signup": {"fields": ["Name", "Email"], "submit": "Sign Up"}}}


def _run(turns, setup=None, answers=()):
    agent, b = FACTORY(Task.from_dict({"id": "t", "turns": turns, "setup": setup or {}, "answers": list(answers)}))
    replies = [agent.handle(t).spoken_reply for t in turns]
    return b.snapshot(), replies


@pytest.mark.parametrize("label, said, want", [
    ("ZIP code", "six oh six one four", "60614"),
    ("Phone", "five five five one two three four", "5551234"),
    ("Age", "thirty two", "32"),
    ("Budget", "five thousand dollars", "5000 dollars"),
    ("Budget", "two hundred and fifty", "250"),
    ("Time", "half past seven", "7:30"),
    ("Time", "quarter to nine", "8:45"),
    ("Time", "a quarter past twelve", "12:15"),
    ("Website", "eve moss dot art", "evemoss.art"),
    ("Email", "ivy at cho dot kr", "ivy@cho.kr"),
    ("Company", "thirty two degrees", "thirty two degrees"),      # not a number field: as said
    ("Message", "half past seven works", "half past seven works"),
])
def test_spoken_value(label, said, want):
    assert spoken_value(label, said) == want


def test_spoken_email_symbols():
    assert spoken_email("jo underscore ko at mail dot com") == "jo_ko@mail.com"
    assert spoken_email("as Lu Pan with lu dash pan at pan dot org") == "as Lu Pan with lu-pan@pan.org"


@pytest.mark.parametrize("said, labels, want", [
    ("name Jo Ko, email jo underscore ko at mail dot com", ["Name", "Email"], {"Name": "Jo Ko", "Email": "jo_ko@mail.com"}),
    ("as Lu Pan with lu dash pan at pan dot org", ["Name", "Email"], {"Name": "Lu Pan", "Email": "lu-pan@pan.org"}),
    ("my first name is Ada and my last name is Lowe, email ada@lowe.dev", ["Name", "Email"],
     {"Name": "Ada Lowe", "Email": "ada@lowe.dev"}),
    ("first name Ned, last name Hu, street 4 Pine Road", ["Full name", "Street"],
     {"Full name": "Ned Hu", "Street": "4 Pine Road"}),
    ("first name Ned, last name Hu", ["First name", "Last name"], {"First name": "Ned", "Last name": "Hu"}),
    ("name, uh, Ana Lim, email ana@lim.io", ["Name", "Email"], {"Name": "Ana Lim", "Email": "ana@lim.io"}),
    ("name Ray Cho, phone 312 555 0101, and the same for the emergency phone", ["Name", "Phone", "Emergency phone"],
     {"Name": "Ray Cho", "Phone": "312 555 0101", "Emergency phone": "312 555 0101"}),
    ("under Kim Ode for 2 on friday at half past seven", ["Name", "Party size", "Date", "Time"],
     {"Name": "Kim Ode", "Party size": "2", "Date": "friday", "Time": "7:30"}),
])
def test_match_fields_spoken(said, labels, want):
    assert match_fields(said, labels) == want


def test_clear_the_whole_form():
    assert cleared_fields("actually clear the form", ["Name", "Email"]) == ["Name", "Email"]
    assert cleared_fields("clear the email field", ["Name", "Email"]) == ["Email"]
    snap, _ = _run(["on example.com/signup fill in name Rae Kim and email rae@kim.io but don't submit",
                    "actually clear the form"], SIGNUP)
    assert snap["forms"]["values"] == {"Name": "", "Email": ""} and not snap["forms"]["submitted"]


def test_the_field_asked_back():
    snap, replies = _run(["open example.com/signup and put in name Uma Das and email uma@das.in but don't submit",
                          "what did you put in the email field?", "what's in the phone field"], SIGNUP)
    assert "uma@das.in" in replies[1] and not snap["forms"]["submitted"]
    assert "uma" not in (replies[2] or "").lower()          # no such field: not answered from another one


def test_a_spoken_answer_for_the_missing_email():
    snap, _ = _run(["sign me up on example.com/signup as Ivy Cho"], SIGNUP, answers=["ivy at cho dot kr"])
    assert snap["forms"]["submitted"][0]["values"] == {"Name": "Ivy Cho", "Email": "ivy@cho.kr"}


@pytest.mark.parametrize("label, said, want", [
    ("Date of birth", "march third nineteen ninety", "march 3rd 1990"),
    ("Date", "june fifth two thousand and five", "june 5th 2005"),
    ("Date", "the twenty first of may", "the 21st of may"),
    ("Date", "friday", "friday"),
    ("Phone", "number is 312, 555, 0101", "312 555 0101"),
])
def test_spoken_dates_and_phone_groups(label, said, want):
    assert spoken_value(label, said) == want


def test_plus_in_an_email_and_an_ordinal_in_words():
    assert spoken_email("bo plus news at li dot co") == "bo+news@li.co"
    got = match_fields("for Lia Moss on the third of march at 10am", ["Name", "Date", "Time"])
    assert got == {"Name": "Lia Moss", "Date": "the 3rd of march", "Time": "10am"}


def test_digits_said_twice_stay():
    from voxos.nlu.normalize import hesitations_off
    assert hesitations_off("phone five five five, zero one zero one") == "phone five five five, zero one zero one"
    assert hesitations_off("turn off the turn off the wifi") == "turn off the wifi"
