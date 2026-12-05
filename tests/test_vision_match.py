"""Fuzzy target matching: spoken phrase -> OCR box, with tie-breaking and ambiguity."""

import pytest

from voxos.vision.match import best_match, normalize, parse_target, score_text
from voxos.vision.ocr import TextBox


def box(text, x=0, y=0, w=80, h=30, conf=0.95):
    return TextBox(text, conf, x, y, w, h)


@pytest.mark.parametrize("spoken,core,desc,pos", [
    ("play", "play", (), ()),
    ("the start button", "start", (), ()),
    ("click on the Sign In button", "sign in", (), ()),
    ("the red start button", "start", ("red",), ()),
    ("the button that says \"Log in\"", "log in", (), ()),
    ("top settings link", "settings", (), ("top",)),
    ("the big green one", "", ("big", "green"), ()),
    ("tap where it says continue", "continue", (), ()),
])
def test_parse_target(spoken, core, desc, pos):
    t = parse_target(spoken)
    assert (t.core, t.descriptors, t.positions) == (core, desc, pos)


@pytest.mark.parametrize("core,text,lo,hi", [
    ("play", "PLAY", 1.0, 1.0),
    ("play", "Play!", 1.0, 1.0),
    ("sign in", "SignIn", 0.97, 0.97),
    ("play", "PIay", 0.93, 0.93),             # OCR read l as I
    ("settings", "5ettings", 0.93, 0.93),
    ("play", "Play now", 0.8, 0.85),
    ("play", "Press play to start the game", 0.7, 0.76),
    ("start game", "START", 0.74, 0.76),
    ("settings", "Score: 0", 0.0, 0.3),
    ("", "anything", 0.0, 0.0),
])
def test_score_text(core, text, lo, hi):
    assert lo <= score_text(core, text) <= hi


def test_exact_beats_contains_and_fuzzy():
    boxes = [box("Play now", 0, 100), box("PIay", 0, 200), box("PLAY", 0, 300)]
    r = best_match("play", boxes)
    assert r.best.box.text == "PLAY" and not r.ambiguous and len(r.candidates) == 3


def test_no_match_reports_closest():
    r = best_match("settings", [box("Settngs menu thing is long", 0, 0), box("Score", 0, 50)])
    assert r.best is None or r.best.box.text.startswith("Settngs")


def test_nothing_close():
    r = best_match("quit", [box("Score: 0"), box("PLAY", 0, 50)])
    assert r.best is None and "no text matching" in r.reason


def test_two_identical_texts_are_ambiguous():
    r = best_match("delete", [box("Delete", 0, 0), box("Delete", 400, 300)])
    assert r.ambiguous and r.best is not None and "2 places" in r.reason


def test_same_text_same_place_is_not_ambiguous():
    # OCR sometimes returns overlapping duplicates of one word
    r = best_match("ok", [box("OK", 100, 100), box("OK", 102, 101)])
    assert not r.ambiguous


def test_position_word_breaks_the_tie():
    boxes = [box("Continue", 0, 500), box("Continue", 0, 100)]
    r = best_match("the top continue button", boxes)
    assert not r.ambiguous and r.best.box.y == 100
    r = best_match("bottom continue", boxes)
    assert r.best.box.y == 500
    r = best_match("continue on the right", [box("Continue", 50, 0), box("Continue", 900, 0)])
    assert r.best.box.x == 900


def test_colour_word_with_several_candidates_is_ambiguous():
    r = best_match("the red start button", [box("START", 0, 0), box("START", 500, 0)])
    assert r.ambiguous and "START" in r.reason
    r = best_match("the red start button", [box("START", 0, 0), box("Start game", 500, 0)])
    assert r.ambiguous and "red" in r.reason


def test_colour_word_with_one_candidate_is_fine():
    r = best_match("the red start button", [box("START", 0, 0), box("Quit", 0, 100)])
    assert not r.ambiguous and r.best.box.text == "START"


def test_only_visual_description_has_no_ocr_answer():
    r = best_match("the big green one", [box("PLAY")])
    assert r.best is None and "visual" in r.reason


def test_tie_breaks_prefer_taller_then_higher_confidence_then_topmost():
    # same text length and score; the taller box (a button) beats body text
    small = box("Play", 0, 0, h=14)
    tall = box("Play", 0, 300, h=40)
    r = best_match("play", [small, tall], tie=0.0)
    assert r.best.box is tall


def test_closest_length_wins_among_partial_matches():
    r = best_match("start", [box("Start the game now please"), box("Start game", 0, 200)])
    assert r.best.box.text == "Start game"


def test_normalize():
    assert normalize("  Sign’s  In!! ") == "signs in"
    assert normalize("Tom & Jerry") == "tom and jerry"
