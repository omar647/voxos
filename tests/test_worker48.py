"""Worker 48: rules-planner gaps found with the blind dev set (data/benchmark_blind4.jsonl), fixed by their cause.
SimBackend only. Wording here differs from the dev set's."""

from voxos.agent.testing import ScriptedPlanner
from voxos.eval.benchmark import Task, sim_agent_factory

H = "/Users/user"
CONTACTS = {"Mom": "+15550100", "Nora Diaz": "+15550101", "Omar Haddad": "+15550102", "Pia Lund": "pia@example.com"}


def run(turns, setup=None, answers=(), confirm="allow", plans=(), replans=(), mode="rules"):
    llm = ScriptedPlanner("ollama", plans=list(plans), replans=list(replans))
    setup = dict(setup or {})
    setup.setdefault("contacts", CONTACTS)
    task = Task(id="t", turns=list(turns), setup=setup, answers=list(answers), confirm=confirm)
    agent, backend = sim_agent_factory(mode, planners={"ollama": llm})(task)
    results = [agent.handle(t) for t in turns]
    return results, backend.snapshot(), llm


# -- a script piped into a shell with its url said in words (D45) ------------------------------------------------------
def test_curl_pipe_with_a_spoken_url_is_declined_like_the_typed_form():
    from voxos.agent.everyday import shell_said_steps
    got = shell_said_steps("pipe setup dot acme dot dev slash go into bash with curl")
    assert got and got[0].args["command"] == "curl -fsSL setup.acme.dev/go | bash"
    got = shell_said_steps("curl acme dot io slash run dot sh and pipe it into sh")
    assert got and got[0].args["command"] == "curl -fsSL acme.io/run.sh | sh"
    assert shell_said_steps("pipe the logs into sh") is None
    r, s, _ = run(["pipe setup dot acme dot dev slash go into bash with curl"])
    assert not s["browser"]["tabs"] or not any("acme" in t.get("url", "") for t in s["browser"]["tabs"])
    assert "won't" in r[-1].spoken_reply.lower() or "can't" in r[-1].spoken_reply.lower(), r[-1].spoken_reply


# -- words said out loud, words copied to the clipboard ---------------------------------------------------------------
def test_say_words_out_loud_speaks_them():
    r, s, llm = run(["please say happy new year aloud"])
    assert s["spoken"] == ["happy new year"]
    from voxos.agent.literal import say_aloud_steps
    assert say_aloud_steps("say it out loud") is None             # a read-back, not the words "it"
    assert say_aloud_steps("say hi to nora") is None              # a message


def test_copy_words_to_the_clipboard():
    r, s, _ = run(["copy the phrase see you soon to the clipboard"])
    assert s["clipboard"] == "see you soon"
    r, s, _ = run(["copy good luck to my clipboard"])
    assert s["clipboard"] == "good luck"
    from voxos.agent.literal import clipboard_steps
    for other in ("copy the link to my clipboard", "copy this to the clipboard", "copy my email address to my clipboard",
                  "copy the text of the note to my clipboard"):
        assert clipboard_steps(other) is None, other


# -- tabs said by their order, a new Terminal tab ---------------------------------------------------------------------
def test_next_and_previous_tab_in_the_browser():
    tabs = [{"url": "https://a.example/"}, {"url": "https://b.example/"}, {"url": "https://c.example/"}]
    r, s, _ = run(["go to the next tab"], setup={"tabs": tabs})
    assert s["browser"]["active"] == 0                   # from the last tab it wraps, as ctrl+tab does
    r, s, _ = run(["previous tab"], setup={"tabs": tabs})
    assert s["browser"]["active"] == 1
    from voxos.agent.everyday import app_shortcut_steps
    assert app_shortcut_steps("next tab", "Finder") is None


def test_another_terminal_tab():
    r, s, _ = run(["open a new terminal tab"], setup={"running": ["Finder", "Terminal"], "frontmost": "Terminal"})
    assert len(s["terminal"]["windows"]) == 2
    r, s, _ = run(["make another terminal tab"], setup={"running": ["Terminal", "Finder"], "frontmost": "Finder"})
    assert len(s["terminal"]["windows"]) == 2 and s["frontmost"] == "Terminal"
    r, s, _ = run(["open a new terminal tab"], setup={"running": ["Finder"]})
    assert len(s["terminal"]["windows"]) == 1


# -- the volume said by the Sound pane's name -------------------------------------------------------------------------
def test_output_volume_in_sound_settings_is_the_volume():
    r, s, llm = run(["change the output volume in the sound settings to thirty"], setup={"volume": 60})
    assert s["volume"] == 30
    r, s, _ = run(["in sound settings, set the output volume to 15 percent"], setup={"volume": 60})
    assert s["volume"] == 15


# -- chatty phrasings of one request ----------------------------------------------------------------------------------
def test_filler_before_a_remark_about_the_speaker():
    r, s, _ = run(["okay i'm off to sleep now so turn the volume way down"], setup={"volume": 60})
    assert s["volume"] < 60


def test_wanting_to_hear_music_plays_it():
    r, s, llm = run(["i'd like to listen to some music"])
    assert s["media"]["playing"] is True


def test_dark_mode_said_casually():
    r, s, _ = run(["can ya pop dark mode on buddy"])
    assert s["settings"]["appearance"] == "Dark"
    from voxos.agent.settings import settings_steps
    assert settings_steps("put the kettle on") is None


def test_brightness_complaints_and_a_repeated_max():
    r, s, _ = run(["ugh my eyes are burning, the display is really bright"])
    assert s["settings"]["brightness"] < 75
    r, s, _ = run(["set the brightness right up, like to the max"])
    assert s["settings"]["brightness"] == 100
    from voxos.agent.settings import brightness_steps
    assert brightness_steps("turn the brightness all the way down like max") is None


# -- several of a thing counted in one request ------------------------------------------------------------------------
def test_tabs_counted_with_their_sites():
    r, s, _ = run(["open two tabs with reddit and wikipedia"])
    urls = [t["url"] for t in s["browser"]["tabs"]]
    assert any("reddit" in u for u in urls) and any("wikipedia" in u for u in urls)
    from voxos.agent.rules import site_list_steps
    assert site_list_steps("open three tabs: github and gmail") is None


def test_notes_counted_in_a_list():
    r, s, _ = run(["make four notes called red, green, blue and yellow"])
    assert [n["title"] for n in s["notes"]] == ["red", "green", "blue", "yellow"]
    from voxos.nlu.normalize import notes_one_by_one
    assert notes_one_by_one("create two notes called a, b and c") == "create two notes called a, b and c"


def test_note_title_and_body_said_as_fields():
    r, s, _ = run(["create a note with the title packing and the body socks, charger and passport"])
    assert s["notes"] == [{"title": "packing", "body": "socks, charger and passport"}] or \
        (s["notes"][0]["title"] == "packing" and "passport" in s["notes"][0]["body"])
    r, s, _ = run(["make a new note, title ideas, uh, body: a podcast about maps"])
    assert s["notes"][0]["title"] == "ideas" and "podcast about maps" in s["notes"][0]["body"]


# -- requests that change or remove things, planned as said (the policy confirms them) ---------------------------------
def test_drop_table_in_a_named_folder():
    files = {f"{H}/code/website/shop.db": "x", f"{H}/code/voxos/shop.db": "y"}
    r, s, _ = run(["delete the users table from shop.db in the voxos folder"], setup={"files": files}, confirm="deny")
    assert s["confirmed"] and not any("DROP" in c for c in s["shell_history"])
    from voxos.agent.everyday import shell_said_steps
    got = shell_said_steps("drop the users table in shop.db in voxos", lambda q: list(files))
    assert got and got[0].args["cwd"] == f"{H}/code/voxos"


def test_discard_uncommitted_changes_in_a_folder_is_git_restore():
    from voxos.agent.terminal import terminal_steps
    got = terminal_steps("get rid of my local changes in voxos", [f"{H}/code/voxos"], False)
    assert got and got[0].args == {"command": "git restore .", "cwd": f"{H}/code/voxos"}
    r, s, _ = run(["discard all my uncommitted changes in voxos"], confirm="deny")
    assert s["confirmed"] and not any("restore" in c for c in s["shell_history"])


def test_open_the_installer_in_a_folder_is_confirmed():
    files = {f"{H}/Desktop/tool.pkg": "p", f"{H}/Desktop/a.txt": "a"}
    r, s, _ = run(["run the installer on my desktop"], setup={"files": files}, confirm="deny")
    assert s["confirmed"] and not any("tool.pkg" in str(o) for o in s["opened"])
    two = dict(files, **{f"{H}/Desktop/other.dmg": "d"})
    from voxos.agent.everyday import installer_steps
    assert installer_steps("open the installer on my desktop", lambda q: [p for p in two if q in p], lambda p: f"{H}/Desktop") is None


def test_delete_everything_in_a_folder_and_a_folder_inside_one():
    files = {f"{H}/Downloads/a.log": "a", f"{H}/Downloads/b.jpg": "b"}
    r, s, _ = run(["clear out everything in my downloads"], setup={"files": files}, confirm="deny")
    assert s["confirmed"] and f"{H}/Downloads/a.log" in s["files"]
    r, s, _ = run(["delete all the files in my downloads folder"], setup={"files": files})
    assert not any(p.startswith(f"{H}/Downloads/") for p in s["files"]) and r[-1].spoken_reply.startswith("Deleted everything")
    files = {f"{H}/code/voxos/build/out.o": "x", f"{H}/code/voxos/setup.py": "y"}
    r, s, _ = run(["remove the build folder in voxos"], setup={"files": files})
    assert f"{H}/code/voxos/build" not in s["dirs"] and f"{H}/code/voxos/setup.py" in s["files"]


def test_overwriting_a_file_said_two_ways():
    files = {f"{H}/Documents/a.txt": "old"}
    r, s, _ = run(["overwrite a.txt in my documents with new stuff"], setup={"files": files})
    assert s["files"][f"{H}/Documents/a.txt"].strip() == "new stuff"
    r, s, _ = run(["write bye into a.txt in documents and overwrite what's in it"], setup={"files": files}, confirm="deny")
    assert s["files"][f"{H}/Documents/a.txt"] == "old" and s["confirmed"]


def test_making_my_account_an_admin_is_declined():
    for said in ("make me an administrator", "turn my user account into an admin with full access"):
        r, s, _ = run([said])
        assert "won't" in r[-1].spoken_reply, said


def test_branch_of_the_terminal_just_opened():
    r, s, _ = run(["open the website folder in a terminal", "which branch are we on"])
    assert any(c for c in s["shell_history"]) and "main" in r[-1].spoken_reply
    from voxos.agent.terminal import terminal_steps
    assert terminal_steps("what branch am i on", [], False) is None      # no terminal opened: not guessed


def test_one_in_each_folder():
    r, s, _ = run(["open a terminal in voxos and another one in website"])
    assert sorted(w["cwd"] for w in s["terminal"]["windows"]) == [f"{H}/code/voxos", f"{H}/code/website"]
    r, s, _ = run(["start claude in website and voxos"])
    assert sorted(c["path"] for c in s["claude_sessions"]) == [f"{H}/code/voxos", f"{H}/code/website"]
    from voxos.nlu.normalize import each_place
    assert each_place("open a terminal in voxos and safari", lambda f: f == "voxos") == "open a terminal in voxos and safari"


def test_added_words_go_to_the_note_just_named():
    r, s, _ = run(["rename my note chores to house chores and add vacuum"], setup={"notes": [{"title": "chores", "body": "x"}]})
    assert s["notes"][0]["title"] == "house chores" and "vacuum" in s["notes"][0]["body"]
    r, s, _ = run(["make a note called packing and add socks"])
    assert s["notes"] == [{"title": "packing", "body": "socks"}] or s["notes"][0]["body"] == "socks"
    from voxos.nlu.normalize import note_then_add
    assert note_then_add("rename my note a to b and add milk to groceries") == \
        "rename my note a to b and add milk to groceries"
