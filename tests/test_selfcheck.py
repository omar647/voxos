"""voxos selfcheck: the plan, the questions and the cleanup, on SimBackend (the live run is the user's)."""

from __future__ import annotations

import pytest

from voxos import selfcheck as S
from voxos.executors.base import BackendError

USER = {"running": ["Finder", "Safari"], "notes": ["Shopping", "VoxOS self-check 1999 (mine)"],
        "files": {"~/Documents/keep.txt": "mine"}}


def make(answers=None, setup=None, **kw):
    out: list[str] = []
    asked: list[str] = []

    def ask(q):
        asked.append(q)
        if answers is None:
            return "y"
        for key, a in answers.items():
            if key in q:
                return a
        return "y"
    sc = S.build(False, setup=setup or dict(USER), ask=ask, out=out.append, clock=lambda: 1_700_000_000, **kw)
    sc.out_lines, sc.asked = out, asked
    return sc


def test_every_check_passes_on_sim_and_leaves_nothing_behind():
    sc = make()
    b = sc.reg.backend
    b.open_url("https://github.com/omar/voxos")            # the user's own tab
    sc.run()
    assert [r.status for r in sc.results] == ["PASS"] * len(sc.items()), [r.line() for r in sc.results]
    titles = [n["title"] for n in b.notes]
    assert titles == ["Shopping", "VoxOS self-check 1999 (mine)"]          # the user's notes, as they were
    assert [t["url"] for t in b.tabs] == ["https://github.com/omar/voxos"]  # only the scratch tabs closed
    assert not any(S.MARK in p for p in list(b.files) + list(b.dirs))
    assert b.files["/Users/user/Documents/keep.txt"] == "mine"
    assert b.settings["appearance"] == "Light"                             # switched and put back
    assert "System Settings" not in b.running                              # it wasn't open before
    assert b.settings["wifi"] and b.settings["bluetooth"]                  # read, never pressed


def test_only_harmless_tools_run():
    sc = make()
    sc.run()
    tools = {a.tool for a in sc.ran}
    assert tools <= S.ALLOWED_TOOLS
    assert not tools & {"send_message", "run_shell", "applescript", "type_text", "press_keys"}
    snap = sc.reg.backend.snapshot()
    assert snap["mail"]["sent"] == [] and snap["messages"]["sent"] == []
    with pytest.raises(S.CheckFailed):
        sc.step("send_message", to="Mom", text="hi")


def test_the_program_is_asked_about_and_never_opened():
    sc = make()
    sc.run(["program"])
    assert sc.results[0].status == "PASS"
    assert "asked first" in sc.results[0].detail
    assert sc.reg.backend.opened_files == []


def test_n_skips_and_q_stops_the_rest():
    sc = make({"Notes: create": "n", "list, switch": "q"})
    sc.run()
    st = {r.key: r.status for r in sc.results}
    assert st["notes"] == "SKIP" and st["notes-fallback"] == "PASS"
    assert all(st[k] == "SKIP" for k in ("tabs", "nav", "form", "settings-read", "finder", "program"))
    assert not any("Run " in q for q in sc.asked[3:])      # nothing asked after q


def test_end_of_input_stops():
    sc = S.build(False, ask=lambda q: (_ for _ in ()).throw(EOFError()), out=lambda s: None)
    sc.run()
    assert all(r.status == "SKIP" for r in sc.results)


def test_appearance_is_only_switched_on_yes():
    sc = make({"Switch the Mac": "n"})
    sc.run(["settings-appearance"])
    assert sc.results[0].status == "PASS" and "not switched" in sc.results[0].detail
    assert not any(a.tool == "set_toggle" for a in sc.ran)


def test_a_failure_is_reported_and_cleanup_still_runs():
    sc = make()
    b = sc.reg.backend

    def broken(title, new_title):
        raise BackendError("Notes didn't answer")
    b.rename_note = broken
    sc.run(["notes"])
    r = sc.results[0]
    assert r.status == "FAIL" and "Notes didn't answer" in r.error
    assert [n["title"] for n in b.notes] == ["Shopping", "VoxOS self-check 1999 (mine)"]   # the test note is gone


def test_a_switch_left_flipped_is_put_back():
    sc = make()
    b = sc.reg.backend
    real = sc.fx.appearance
    calls = {"n": 0}

    def flaky():           # the second switch "doesn't happen": the cleanup must restore Light
        calls["n"] += 1
        return "Dark" if calls["n"] >= 2 and b.settings["appearance"] == "Dark" else real()
    sc.fx.appearance = flaky
    orig = sc.reg.execute

    def no_restore(act):
        if act.tool == "set_toggle" and act.args.get("label") == "Light" and calls.get("blocked") is None:
            calls["blocked"] = True
            return orig(type(act)("wait", {"seconds": 0}))
        return orig(act)
    sc.reg.execute = no_restore
    sc.run(["settings-appearance"])
    assert sc.results[0].status == "FAIL"
    assert b.settings["appearance"] == "Light"


def test_report_is_written(tmp_path):
    path = tmp_path / "selfcheck.txt"
    sc = make(report=str(path))
    sc.run(["notes", "finder"])
    text = path.read_text()
    assert "2 passed, 0 failed" in text and "PASS  Notes" in text and "PASS  Finder" in text
    import os
    assert os.stat(path).st_mode & 0o777 == 0o600            # readable by the user only (core/privacy.py)


def test_report_keeps_the_folder_mode(tmp_path):
    import os
    d = tmp_path / "shared"
    d.mkdir(mode=0o755)
    os.chmod(d, 0o755)
    sc = make(report=str(d / "r.txt"))
    sc.run(["finder"])
    assert os.stat(d / "r.txt").st_mode & 0o777 == 0o600
    assert os.stat(d).st_mode & 0o777 == 0o755               # a folder the user chose isn't tightened


def test_notes_are_only_deleted_by_their_own_prefix():
    for fx in (S.SimFixtures(S.build(False).reg.backend), S.MacFixtures(object.__new__(_FakeMac))):
        with pytest.raises(ValueError):
            fx.delete_note("Shopping")
    with pytest.raises(ValueError):
        S.MacFixtures.delete_note_script("Shopping")
    assert S.NOTE_PREFIX in S.MacFixtures.note_titles_script()
    for b in ("Safari", "Google Chrome"):
        assert S.MARK in S.MacFixtures.close_scratch_script(b)
        assert S.MARK in S.MacFixtures.navigate_script(b, "file:///x")


class _FakeMac:
    home = "/Users/x"


def test_mac_scratch_folder_removal_needs_the_mark(tmp_path):
    fx = S.MacFixtures(_FakeMac())
    with pytest.raises(ValueError):
        fx.remove_dir(str(tmp_path))
    d = tmp_path / f"{S.MARK}-1"
    fx.write_file(str(d / "a.txt"), "x")
    fx.remove_dir(str(d))
    assert not d.exists()


def test_live_needs_a_terminal():
    assert S.main(True, stdin_tty=False) == 2
