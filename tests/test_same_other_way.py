"""The same words again by the other way: an email's words as a text ("and text her the same thing") and a text's
words as an email ("email that to him too"). Paraphrases of my own, none taken from a benchmark."""

from voxos.eval.benchmark import Task, run, sim_agent_factory

BOOK = {"Ines Moreau": "ines.moreau@example.org", "Tom Reyes": "+15550199", "Kai Lund": "kai@lund.dev",
        "Mom": "+15550100"}


def _run(turns, check, answers=(), planner="rules"):
    t = Task("x", list(turns), setup={"contacts": BOOK}, check=check, tags=["reference"], answers=list(answers))
    return run(sim_agent_factory(planner), [t])["results"][0]


def test_an_email_then_the_same_as_a_text_to_her():
    r = _run(["email ines.moreau@example.org subject tickets body the tickets are in your inbox",
              "now text her the same thing"],
             [{"any": "messages.sent", "where": {"to": {"icontains": "Ines"}, "text": {"icontains": "in your inbox"}}}])
    assert r["passed"], r["failed_checks"]


def test_a_text_then_the_same_as_an_email_to_his_address():
    r = _run(["text kai the demo moved to 3pm", "email that to him as well"],
             [{"any": "mail.sent", "where": {"to": {"icontains": "kai@lund.dev"}, "body": {"icontains": "3pm"}}}])
    assert r["passed"], r["failed_checks"]


def test_no_address_known_is_asked_for():
    r = _run(["text tom the gate code is 7781", "email it to him too"],
             [{"any": "mail.sent", "where": {"to": {"icontains": "tom@reyes.io"}, "body": {"icontains": "7781"}}},
              {"path": "asked", "len_gte": 1}], answers=["tom@reyes.io"])
    assert r["passed"], r["failed_checks"]


def test_no_address_given_nothing_is_emailed():
    r = _run(["text tom the gate code is 7781", "email it to him too"], [{"path": "mail.sent", "len": 0}])
    assert r["passed"], r["failed_checks"]


def test_after_a_text_a_text_to_him_is_not_this():
    r = _run(["text tom the gate code is 7781", "send the same to mom"],
             [{"any": "messages.sent", "where": {"to": {"icontains": "Mom"}, "text": {"icontains": "7781"}}},
              {"path": "mail.sent", "len": 0}])
    assert r["passed"], r["failed_checks"]
