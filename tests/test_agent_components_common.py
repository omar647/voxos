"""agent/turn/common.py, options.py and flowtext.py on their own: the small shared pieces of the agent loop."""
import threading

from voxos.agent.turn.common import (CancelToken, _available, _bare_request, _declines, _describe, _is_app,
                                     _plain_join_words, _plain_or, _signature, _your, is_cancel_phrase)
from voxos.agent.turn.flowtext import _acts_only, _field_value
from voxos.agent.turn.options import _pieces, option_names, pick_option, shlex_split
from voxos.core.types import Action


def test_cancel_token_starts_clear_and_stays_cancelled():
    tok = CancelToken()
    assert not tok.cancelled
    tok.cancel()
    assert tok.cancelled
    tok.cancel()
    assert tok.cancelled


def test_cancel_token_is_seen_from_another_thread():
    tok = CancelToken()
    t = threading.Thread(target=tok.cancel)
    t.start()
    t.join()
    assert tok.cancelled


def test_cancel_phrases():
    for said in ("stop", "Stop!", "cancel that", "never mind", "no, stop it please", "okay forget it", "be quiet"):
        assert is_cancel_phrase(said), said
    for said in ("", None, "stop the music in spotify", "open safari", "cancel my meeting at 3"):
        assert not is_cancel_phrase(said), said


def test_declines_only_strings_that_start_with_a_no():
    assert _declines("no") and _declines("Nope, leave it") and _declines("never mind") and _declines("  cancel")
    assert not _declines("yes") and not _declines("know what, sure") and not _declines(None) and not _declines(0)


def test_signature_ignores_argument_order():
    a = Action("set_field", {"app": "Safari", "path": "Name", "value": "Jo"})
    b = Action("set_field", {"value": "Jo", "path": "Name", "app": "Safari"})
    assert _signature(a) == _signature(b)
    assert _signature(a) != _signature(Action("set_field", {"app": "Safari", "path": "Name", "value": "Al"}))
    assert _signature(Action("look", {})) == "look{}"


def test_describe_counts_clicks_and_joins_the_rest():
    acts = [Action("open_app", {"name": "System Settings"}), Action("click", {"path": "1"}),
            Action("click_text", {"text": "Wi-Fi"}), Action("type_text", {"text": "echo hi"})]
    assert _describe(acts) == "open app 'System Settings', click 2 things, then type text 'echo hi'"
    assert _describe([Action("click", {})]) == "click 1 thing"
    assert _describe([]) == "do that"


def test_said_back_wording_helpers():
    assert _your("delete my notes and email me") == "delete your notes and email you"
    assert _bare_request("and then text sam it's up") == "text sam it's up"
    assert _plain_or(["a"]) == "'a'" and _plain_or(["a", "b", "c"]) == "'a', 'b' or 'c'"
    assert _plain_join_words(["x"]) == "x" and _plain_join_words(["x", "y", "z"]) == "x, y or z"


def test_available_reads_an_attribute_a_call_or_nothing():
    class P:
        pass

    class Down:
        available = False

    class Up:
        def available(self):
            return True

    class Broken:
        def available(self):
            raise RuntimeError("no server")

    assert _available(P()) and not _available(Down()) and _available(Up()) and not _available(Broken())


def test_is_app_knows_app_names_not_settings():
    assert _is_app("safari") and _is_app("the notes app")
    assert not _is_app("bluetooth")


def test_option_names_add_the_folder_only_where_names_repeat():
    assert option_names(["/a/x.txt", "/b/x.txt", "/a/y.md"]) == ["x.txt in a", "x.txt in b", "y.md"]


def test_pick_option_by_position_or_name():
    opts = ["/a/x.txt", "/a/y.txt"]
    assert pick_option("the second one", opts) == 1
    assert pick_option("y", opts) == 1
    assert pick_option("banana", opts) is None


def test_name_pieces_and_a_forgiving_shell_split():
    assert _pieces("chapter_2-final.md") == ["chapter", "2", "final", "md"]
    assert shlex_split("cat 'my file.txt'") == ["cat", "my file.txt"]
    assert shlex_split("echo 'unterminated") == ["echo", "'unterminated"]     # never raises


def test_commands_that_only_act():
    assert _acts_only("mkdir -p x")
    assert not _acts_only("ls -la") and not _acts_only("git status")


def test_field_value_from_labelled_lines():
    assert _field_value(["To: bob@x.com", "Subject: lunch", "hi"], "subject") == "lunch"
    assert _field_value(["To: bob"], "subject") is None
