"""Which note an add-to-note means: the title's words said singular or plural, with or without "list"; a note named
as "my X list"; courtesy words after it; and one question when no note has the words. Paraphrases of my own, none
taken from a benchmark."""

import pytest

from voxos.executors.named import notes_that_fit

NOTES = [{"title": "Groceries", "body": "apples"}, {"title": "Work stuff", "body": "email Dana"},
         {"title": "Packing list", "body": "passport"}, {"title": "Book club", "body": "dune"}]


def _run(said, answers=(), notes=NOTES):
    from voxos.eval.benchmark import Task, run, sim_agent_factory
    t = Task("n", [said], setup={"notes": [dict(n) for n in notes]}, check=[], tags=["simple"], answers=list(answers))
    return run(sim_agent_factory("rules"), [t])["results"][0]["turns"][-1]["calls"]


@pytest.mark.parametrize("said,want", [
    ("grocery list", "Groceries"), ("the grocery note", "Groceries"), ("groceries", "Groceries"),
    ("packing", "Packing list"), ("my packing list", "Packing list"), ("book clubs", "Book club"),
    ("work", "Work stuff"), ("the work list", "Work stuff"),
])
def test_a_note_said_by_its_words(said, want):
    exact, fit = notes_that_fit(said, [n["title"] for n in NOTES])
    assert (exact or (fit[0] if len(fit) == 1 else None)) == want


def test_words_no_note_has_fit_none():
    assert notes_that_fit("shopping", [n["title"] for n in NOTES]) == (None, [])
    assert notes_that_fit("gym list", [n["title"] for n in NOTES]) == (None, [])


@pytest.mark.parametrize("said,title,text", [
    ("add sunscreen to my packing list", "Packing list", "sunscreen"),
    ("put a phone charger on the packing list", "Packing list", "a phone charger"),
    ("add bread to my groceries note thx", "Groceries", "bread"),
    ("put uh oat milk on the grocery list note", "Groceries", "oat milk"),
    ("add salt and pepper to the grocery note please", "Groceries", "salt and pepper"),
    ("write call the dentist in my work note thanks", "Work stuff", "call the dentist"),
    ("add um the hobbit to the book club list", "Book club", "the hobbit"),
])
def test_add_to_the_note_said(said, title, text):
    calls = _run(said)
    assert [(c["tool"], c["args"]["title"], c["args"]["text"], c["ok"]) for c in calls] == \
        [("add_to_note", title, text, True)]


@pytest.mark.parametrize("said,answer,title", [
    ("add eggs to my shopping note", "the groceries one", "Groceries"),
    ("put eggs in the errands note", "groceries", "Groceries"),
    ("add finish slides to my todo note", "work stuff", "Work stuff"),
    ("add a towel to my trip note", "packing", "Packing list"),
    ("add eggs to my shopping list", "yeah the groceries one", "Groceries"),
])
def test_no_note_has_the_words_asks_which(said, answer, title):
    calls = _run(said, [answer])
    assert calls[0]["tool"] == "ask_user" and "or a new note" in calls[0]["args"]["question"]
    assert (calls[-1]["tool"], calls[-1]["args"]["title"], calls[-1]["ok"]) == ("add_to_note", title, True)


@pytest.mark.parametrize("answer", ["a new one", "make a new note", "new note please", "just create it",
                                    "start a new one"])
def test_no_note_has_the_words_a_new_one(answer):
    calls = _run("add eggs to my shopping note", [answer])
    assert (calls[-1]["tool"], calls[-1]["args"], calls[-1]["ok"]) == \
        ("create_note", {"title": "shopping", "body": "eggs"}, True)


@pytest.mark.parametrize("answer", ["never mind", "no", "cancel"])
def test_no_note_has_the_words_never_mind(answer):
    calls = _run("add eggs to my shopping note", [answer])
    assert [c["tool"] for c in calls] == ["ask_user"]


@pytest.mark.parametrize("said,title", [
    ("create a note titled app ideas", "app ideas"),
    ("make a note called weekend chores", "weekend chores"),
    ("start a new note named mom birthday gifts", "mom birthday gifts"),
    ("create a note titled q3 board prep", "q3 board prep"),
    ("make a note called trip plans saying book flights", "trip plans"),
])
def test_the_title_is_every_word_after_titled(said, title):
    calls = _run(said, notes=[])
    assert calls[0]["tool"] == "create_note" and calls[0]["args"]["title"] == title


LISTS = [{"title": "Movies to watch", "body": "alien"}, {"title": "Gift list", "body": "socks"},
         {"title": "Todo list", "body": "taxes"}]


@pytest.mark.parametrize("said,answer,title,text", [
    ("add 'call the plumber' to my list", "the todo one", "Todo list", "call the plumber"),
    ("put a scarf on my list", "gift", "Gift list", "a scarf"),
    ('add "renew passport" to the list', "the second one", "Todo list", "renew passport"),
])
def test_my_list_with_several_lists_asks_which(said, answer, title, text):
    calls = _run(said, [answer], notes=LISTS)
    assert calls[0]["tool"] == "ask_user" and '"Gift list" or "Todo list"' in calls[0]["args"]["question"]
    assert (calls[-1]["tool"], calls[-1]["args"]["title"], calls[-1]["args"]["text"], calls[-1]["ok"]) == \
        ("add_to_note", title, text, True)


def test_my_list_with_one_list_is_that_one():
    calls = _run("add a scarf to my list", notes=LISTS[:2])
    assert [(c["tool"], c["args"]["title"], c["ok"]) for c in calls] == [("add_to_note", "Gift list", True)]
