"""agent/turn/rewrite.py and corrections.py on their own: pure text rewrites of what was said, before planning.
(Functions with tests of their own elsewhere, e.g. apply_correction or verb_for_each, are not repeated here.)"""
import pytest

from voxos.agent.turn.corrections import _thing_at_end, actually_again, particle_fixed
from voxos.agent.turn.rewrite import (_number_said, _refer_split, _site_put_on, dont_leave, number_pick,
                                      read_note_then_add, spoken_domain)


@pytest.mark.parametrize("said,meant", [
    ("open duck duck go dot com", "open duckduckgo.com"),
    ("open github dot com", "open github.com"),
    ("turn the volume up", "turn the volume up"),
])
def test_spoken_domain(said, meant):
    assert spoken_domain(said) == meant


@pytest.mark.parametrize("said,meant", [
    ("of those, open number two", "open the second one"),
    ("open number 3", "open the third one"),
    ("call me at number nine", "call me at number nine"),
])
def test_number_pick(said, meant):
    assert number_pick(said) == meant


@pytest.mark.parametrize("said,meant", [
    ("put on youtube music", "open youtube music"),
    ("play netflix", "open netflix"),
    ("play some jazz", "play some jazz"),
])
def test_a_site_put_on_is_opened(said, meant):
    assert _site_put_on(said) == meant


def test_read_note_then_add_names_the_note_again():
    assert read_note_then_add("read my todo note and add milk to it") == \
        "read my todo note, then add milk to my todo note"
    assert read_note_then_add("read my todo note") == "read my todo note"


@pytest.mark.parametrize("said,meant", [
    ("don't leave bluetooth on", "turn bluetooth off"),
    ("don't leave the wifi off", "turn wifi on"),
    ("don't leave me", "don't leave me"),
])
def test_dont_leave(said, meant):
    assert dont_leave(said) == meant


@pytest.mark.parametrize("said,meant", [
    ("turn the wifi off, actually on", "turn the wifi on"),
    ("turn wifi off", "turn wifi off"),
    ("turn the wifi on, actually on", "turn the wifi on, actually on"),
])
def test_particle_fixed(said, meant):
    assert particle_fixed(said) == meant


def test_actually_again_only_from_a_word_said_before():
    assert actually_again("text leo bring chips, actually bring salsa") == "text leo bring salsa"
    assert actually_again("open safari, actually chrome") == "open safari, actually chrome"


def test_thing_at_end():
    assert _thing_at_end("turn off dark mode") == "dark mode"
    assert _thing_at_end("open safari") == "safari"


@pytest.mark.parametrize("said,number", [
    ("it's 555 123 4567", "5551234567"),
    ("five five five one two three four five six seven", "5551234567"),
    ("no idea", None),
])
def test_number_said(said, number):
    assert _number_said(said) == number


def test_refer_split():
    assert _refer_split("take a screenshot and open it") == ["take a screenshot", "open it"]
    assert _refer_split("open safari") is None
