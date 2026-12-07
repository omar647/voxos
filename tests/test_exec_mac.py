"""MacBackend: command construction with every OS call mocked, AppleScript escaping, keycodes, and a few real
read-only smoke tests (marked mac; run with VOXOS_MAC_TESTS=1)."""

import random
import re
import shlex
import subprocess
import sys

import pytest

from voxos.executors.base import Backend, BackendError
from voxos.executors.keys import KEYCODES, MOD_FLAGS, KeyComboError, normalize_combo, parse_combo
from voxos.executors.mac import (ACCESSIBILITY_HELP, MacBackend, applescript_quote, claude_command,
                                 note_script, notification_script, terminal_script)


# ------------------------------------------------------------------ a tiny AppleScript string-expression evaluator
def as_eval(expr: str) -> str:
    """Evaluate the subset applescript_quote emits: "..." literals, linefeed/return/tab, (character id N), &."""
    out, i, n = [], 0, len(expr)
    expect_value = True
    while i < n:
        c = expr[i]
        if c == " ":
            i += 1
            continue
        if not expect_value:
            assert expr.startswith("&", i), f"expected & at {i} in {expr!r}"
            i += 1
            expect_value = True
            continue
        if c == '"':
            i += 1
            buf = []
            while True:
                assert i < n, f"unterminated literal in {expr!r}"
                ch = expr[i]
                if ch == "\\":
                    assert expr[i + 1] in '\\"', f"bad escape in {expr!r}"
                    buf.append(expr[i + 1])
                    i += 2
                elif ch == '"':
                    i += 1
                    break
                else:
                    assert ch not in "\r\n", "raw newline inside literal"
                    buf.append(ch)
                    i += 1
            out.append("".join(buf))
        else:
            m = re.match(r"linefeed|return|tab|\(character id (\d+)\)", expr[i:])
            assert m, f"unexpected token at {i} in {expr!r}"
            tok = m.group(0)
            out.append({"linefeed": "\n", "return": "\r", "tab": "\t"}.get(tok) or chr(int(m.group(1) or 0)))
            i += len(tok)
        expect_value = False
    assert not expect_value or not out, "dangling &"
    return "".join(out)


SAMPLES = ["", "hello", 'say "hi"', "back\\slash", "\\\"", 'a"b\\c"d', "line1\nline2", "cr\rlf\r\n",
           "tab\there", "unicode: café ñ 日本語 🎵🚀", "emoji 👨‍👩‍👧", "quote at end\"", "\\", '"', "\n",
           "end of string\\", "\x07bell\x00nul\x1b[31m", "& concatenation & \" & linefeed &", "it's",
           "`$(rm -rf ~)`", "tell application \"Finder\" to delete"]


@pytest.mark.parametrize("text", SAMPLES)
def test_applescript_quote_roundtrip(text):
    expr = applescript_quote(text)
    assert "\n" not in expr and "\r" not in expr
    assert as_eval(expr) == text


def test_applescript_quote_fuzz():
    rng = random.Random(1234)
    pool = list('ab "\\\n\r\t&é日🎵\x01') + ["linefeed", '\\"', '"&"']
    for _ in range(500):
        s = "".join(rng.choice(pool) for _ in range(rng.randint(0, 30)))
        assert as_eval(applescript_quote(s)) == s


def test_applescript_quote_simple_is_literal():
    assert applescript_quote("hi") == '"hi"'
    assert applescript_quote('a"b') == '"a\\"b"'
    assert applescript_quote("a\nb") == '"a" & linefeed & "b"'


@pytest.mark.parametrize("prompt", ["fix the tests", "it's \"quoted\"", "$(rm -rf ~)", "`whoami`; ls", "a && b",
                                    "multi\nline", "", None])
@pytest.mark.parametrize("path", ["/Users/me/opengrid main/terminal", "/tmp/x", "/Users/me/it's here", None])
def test_claude_command_quoting(path, prompt):
    cmd = claude_command(path, prompt)
    words = shlex.split(cmd)
    expect = (["cd", path, "&&"] if path else []) + ["claude"] + ([prompt] if prompt else [])
    assert words == expect


def test_terminal_and_note_and_notification_scripts():
    cmd = claude_command("/Users/me/my proj", 'say "hi"')
    s = terminal_script(cmd)
    m = re.search(r"do script (.+)\n", s)
    assert as_eval(m.group(1)) == cmd and 'tell application "Terminal"' in s
    n = note_script('Shopping "list"', "milk\n<eggs>")
    assert "make new note" in n and "&lt;eggs&gt;" in n
    body = notification_script('T "1"', "B\\2")
    m = re.fullmatch(r"display notification (.+) with title (.+)", body)
    assert as_eval(m.group(1)) == "B\\2" and as_eval(m.group(2)) == 'T "1"'


# ------------------------------------------------------------------ keys
def test_keycode_map_complete():
    for ch in "abcdefghijklmnopqrstuvwxyz0123456789":
        assert ch in KEYCODES
    for k in ("return", "tab", "space", "delete", "escape", "left", "right", "up", "down", "f1", "f12",
              "home", "end", "pageup", "pagedown", "forwarddelete", "-", "=", "[", "]", ";", "'", ",", ".", "/",
              "`", "\\"):
        assert k in KEYCODES
    assert KEYCODES["a"] == 0 and KEYCODES["return"] == 36 and KEYCODES["space"] == 49 and KEYCODES["t"] == 17
    assert len(set(KEYCODES.values())) == len(KEYCODES)


@pytest.mark.parametrize("combo,expected", [
    ("cmd+t", (("cmd",), "t")), ("Command+Shift+4", (("shift", "cmd"), "4")), ("ctrl+alt+delete", (("ctrl", "option"), "delete")),
    ("return", ((), "return")), ("Enter", ((), "return")), ("esc", ((), "escape")), ("cmd+space", (("cmd",), "space")),
    ("cmd++", (("shift", "cmd"), "=")), ("shift+cmd+]", (("shift", "cmd"), "]")), ("cmd+?", (("shift", "cmd"), "/")),
    ("⌘+⇧+3", (("shift", "cmd"), "3")), ("opt+left", (("option",), "left")), ("F5", ((), "f5"))])
def test_parse_combo(combo, expected):
    assert parse_combo(combo) == expected


@pytest.mark.parametrize("bad", ["", "cmd+", "cmd+banana", "t+cmd", "+cmd", "hyper+x"])
def test_parse_combo_rejects(bad):
    with pytest.raises(KeyComboError):
        parse_combo(bad)


def test_normalize_combo():
    assert normalize_combo("Shift+Cmd+D") == normalize_combo("cmd+shift+d") == "shift+cmd+d"


# ------------------------------------------------------------------ fakes for the OS layer
class Proc:
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout, self.stderr, self.returncode = stdout, stderr, returncode


class FakeRun:
    def __init__(self):
        self.calls = []
        self.volume = 40
        self.fail = None

    def __call__(self, argv, capture_output=True, text=True, timeout=None, input=None, cwd=None, env=None):
        self.calls.append({"argv": argv, "timeout": timeout, "input": input, "cwd": cwd})
        assert timeout is not None and timeout > 0, "every subprocess needs a timeout"
        if self.fail == "timeout":
            raise subprocess.TimeoutExpired(argv, timeout)
        if self.fail == "error":
            return Proc("", "execution error: boom", 1)
        if argv[0] == "osascript":
            m = re.search(r"set volume output volume (\d+)", input or "")
            if m:
                self.volume = int(m.group(1))
            if "output volume of" in (input or ""):
                return Proc(f"{self.volume}\n")
            return Proc("")
        if argv[0] == "mdfind":
            return Proc("/Users/me/plan.md\n/Users/me/Documents/plan-b.md\n")
        if argv[0] == "/bin/zsh":
            return Proc("hi\n", "", 0)
        return Proc("")

    def last(self, prog):
        return [c for c in self.calls if c["argv"][0] == prog][-1]


class FakeApp:
    def __init__(self, name, pid, policy=0):
        self.name, self.pid, self.policy = name, pid, policy
        self.terminated = False
        self.activated = None

    def localizedName(self):
        return self.name

    def activationPolicy(self):
        return self.policy

    def processIdentifier(self):
        return self.pid

    def terminate(self):
        self.terminated = True
        return True

    def activateWithOptions_(self, opts):
        self.activated = opts
        return True


class FakeWorkspace:
    def __init__(self, apps, front):
        self.apps = apps
        self.front = front

    def runningApplications(self):
        return self.apps

    def frontmostApplication(self):
        return next(a for a in self.apps if a.name == self.front)


class El:
    def __init__(self, role, title="", value=None, children=(), subrole=None, enabled=True):
        self.attrs = {"AXRole": role, "AXTitle": title, "AXValue": value, "AXChildren": list(children),
                      "AXSubrole": subrole, "AXEnabled": enabled}
        self.actions = []
        self.set = {}


class FakeAX:
    def __init__(self, trusted=True):
        self.trusted = trusted
        self.send = El("AXButton", "Send")
        self.field = El("AXTextField", "Subject", "Hi")
        self.pw = El("AXTextField", "Password", "secret", subrole="AXSecureTextField")
        self.root = El("AXApplication", "Mail", children=[El("AXWindow", "New Message",
                                                             children=[self.send, self.field, self.pw])])
        self.focused = self.pw

    def AXIsProcessTrusted(self):
        return self.trusted

    def AXUIElementCreateApplication(self, pid):
        return self.root

    def AXUIElementCreateSystemWide(self):
        return El("AXSystemWide", children=[])

    def AXUIElementCopyAttributeValue(self, el, attr, _):
        if attr == "AXFocusedUIElement":
            return 0, self.focused
        v = el.attrs.get(attr)
        return (0, v) if v not in (None, "") else (-25212, None)

    def AXUIElementPerformAction(self, el, action):
        el.actions.append(action)
        return 0

    def AXUIElementSetAttributeValue(self, el, attr, value):
        el.set[attr] = value
        return 0


class FakeQuartz:
    kCGHIDEventTap = 0

    def __init__(self):
        self.posted = []

    def CGEventCreateKeyboardEvent(self, src, code, down):
        return {"code": code, "down": down, "flags": 0, "text": None}

    def CGEventKeyboardSetUnicodeString(self, ev, n, text):
        ev["text"], ev["n"] = text, n

    def CGEventSetFlags(self, ev, flags):
        ev["flags"] = flags

    def CGEventPost(self, tap, ev):
        self.posted.append(ev)


def make_mac(trusted=True, front="Mail"):
    run = FakeRun()
    apps = [FakeApp("Finder", 1), FakeApp("Mail", 2), FakeApp("Spotify", 3), FakeApp("loginwindow", 4, policy=2)]
    dirs = {"/Applications": ["Safari.app", "Mail.app", "Spotify.app", "notes.txt", "Visual Studio Code.app"],
            "/System/Applications": ["Notes.app", "Music.app", "Mail.app"],
            "/System/Applications/Utilities": ["Terminal.app"]}

    def listdir(d):
        if d not in dirs:
            raise FileNotFoundError(d)
        return dirs[d]
    m = MacBackend(run=run, workspace=FakeWorkspace(apps, front), ax=FakeAX(trusted), quartz=FakeQuartz(),
                   home="/Users/me", sleep=lambda s: None, listdir=listdir,
                   isdir=lambda p: not p.endswith("missing"), exists=lambda p: p.endswith("Finder.app"))
    return m, run, apps


# ------------------------------------------------------------------ MacBackend with mocks
def test_mac_is_a_backend():
    m, _, _ = make_mac()
    assert isinstance(m, Backend) and m.name == "mac"


def test_running_frontmost_installed():
    m, _, _ = make_mac()
    assert m.running_apps() == ["Finder", "Mail", "Spotify"]        # background-only apps filtered
    assert m.frontmost_app() == "Mail"
    assert m.installed_apps() == ["Finder", "Mail", "Music", "Notes", "Safari", "Spotify", "Terminal",
                                  "Visual Studio Code"]


def test_open_quit_focus():
    m, run, apps = make_mac()
    m.open_app("vscode")
    assert run.last("open")["argv"] == ["open", "-a", "/Applications/Visual Studio Code.app"]
    with pytest.raises(BackendError):
        m.open_app("Photoshop")
    m.quit_app("Spotify")
    assert apps[2].terminated
    m.quit_app("Notes")            # not running: no-op
    m.focus_app("finder")
    assert apps[0].activated == 2
    with pytest.raises(BackendError):
        m.focus_app("Notes")


def test_ui_tree_press_set_value_via_cache():
    m, _, _ = make_mac()
    t = m.ui_tree("Mail")
    assert t.role == "application" and t.label == "Mail"
    win = t.children[0]
    assert [(c.role, c.label, c.path) for c in win.children] == [
        ("button", "Send", "0/0"), ("text_field", "Subject", "0/1"), ("secure_text_field", "Password", "0/2")]
    assert win.children[2].value == ""                 # password values are never read out
    m.press("Mail", "0/0")
    assert m.ax.send.actions == ["AXPress"]
    m.set_value("Mail", "0/1", "Re: Hi")
    assert m.ax.field.set["AXValue"] == "Re: Hi"
    with pytest.raises(BackendError, match="read_ui"):
        m.press("Mail", "7/7")


def test_ax_untrusted_gives_actionable_error():
    m, _, _ = make_mac(trusted=False)
    for call in (lambda: m.ui_tree("Mail"), lambda: m.press("Mail", "0"), lambda: m.key_combo("cmd+t"),
                 lambda: m.type_text("x")):
        with pytest.raises(BackendError) as e:
            call()
        assert "Privacy & Security > Accessibility" in str(e.value)
    assert "System Settings" in ACCESSIBILITY_HELP
    assert m.focused_element() is None


def test_focused_element_detects_secure_field():
    m, _, _ = make_mac()
    assert m.focused_element().role == "secure_text_field"


def test_key_combo_events():
    m, _, _ = make_mac()
    m.key_combo("cmd+shift+t")
    ev = m.quartz.posted
    flags = MOD_FLAGS["cmd"] | MOD_FLAGS["shift"]
    assert [(e["code"], e["down"]) for e in ev] == [(56, True), (55, True), (17, True), (17, False), (55, False),
                                                    (56, False)]
    assert ev[2]["flags"] == flags and ev[3]["flags"] == flags
    with pytest.raises(BackendError):
        m.key_combo("cmd+nope")


def test_type_text_unicode_chunks_and_newlines():
    m, _, _ = make_mac()
    text = "héllo 🎵" * 5 + "\nnext"
    m.type_text(text)
    downs = [e for e in m.quartz.posted if e["down"]]
    typed = "".join(e["text"] for e in downs if e["text"] is not None)
    assert typed == text.replace("\n", "")
    assert any(e["code"] == 36 for e in downs)                  # newline -> return key
    for e in downs:
        if e["text"] is not None:
            assert e["n"] == len(e["text"].encode("utf-16-le")) // 2 <= 20


def test_volume_media_notify_speak_screenshot_url():
    m, run, _ = make_mac()
    assert m.get_volume() == 40
    m.set_volume(150)
    assert "set volume output volume 100" in run.last("osascript")["input"]
    assert m.get_volume() == 100
    m.media("next")
    assert run.last("osascript")["input"] == 'tell application "Spotify" to next track'   # Spotify running, Music not
    with pytest.raises(BackendError):
        m.media("rewind")
    m.notify('Done "now"', "ok")
    assert as_eval(re.search(r"with title (.+)$", run.last("osascript")["input"]).group(1)) == 'Done "now"'
    m.speak("-rf hello")
    assert run.last("say")["argv"] == ["say", "-f", "-"] and run.last("say")["input"] == "-rf hello"
    p = m.screenshot()
    assert run.last("screencapture")["argv"] == ["screencapture", "-x", p] and p.startswith("/Users/me/Desktop/")
    assert m.screenshot("~/x.png") == "/Users/me/x.png"
    m.open_url("github.com")
    assert run.last("open")["argv"] == ["open", "https://github.com"]


def test_get_volume_missing_value():
    m, run, _ = make_mac()
    run.volume = "missing value"
    with pytest.raises(BackendError, match="volume"):
        m.get_volume()


def test_run_shell_and_errors():
    m, run, _ = make_mac()
    r = m.run_shell("echo hi", cwd="~/proj", timeout_s=5)
    c = run.last("/bin/zsh")
    assert c["argv"] == ["/bin/zsh", "-c", "echo hi"] and c["cwd"] == "/Users/me/proj" and c["timeout"] == 5
    assert (r.exit_code, r.stdout) == (0, "hi\n")
    with pytest.raises(BackendError):
        m.run_shell("ls", cwd="/x/missing")
    run.fail = "timeout"
    with pytest.raises(BackendError, match="timed out"):
        m.run_shell("sleep 100")
    with pytest.raises(BackendError, match="timed out"):
        m.run_applescript("delay 100")
    run.fail = "error"
    with pytest.raises(BackendError, match="boom"):
        m.run_applescript("bad")


def test_terminal_claude_note_find():
    m, run, _ = make_mac()
    m.new_terminal("git pull", "~/opengrid main")
    script = run.last("osascript")["input"]
    cmd = as_eval(re.search(r"do script (.+)\n", script).group(1))
    assert shlex.split(cmd) == ["cd", "/Users/me/opengrid main", "&&", "git", "pull"]
    m.start_claude("opengrid", "fix the 'flaky' test")
    cmd = as_eval(re.search(r"do script (.+)\n", run.last("osascript")["input"]).group(1))
    assert shlex.split(cmd) == ["cd", "/Users/me/opengrid", "&&", "claude", "fix the 'flaky' test"]
    with pytest.raises(BackendError, match="no folder"):
        m.start_claude("/abs/missing", "x")
    m.create_note("Ideas", "one")
    assert "make new note" in run.last("osascript")["input"]
    assert m.find_files("plan") == ["/Users/me/plan.md", "/Users/me/Documents/plan-b.md"]
    assert run.last("mdfind")["argv"] == ["mdfind", "-name", "plan"]


def test_every_subprocess_had_a_timeout():
    m, run, _ = make_mac()
    m.get_volume(); m.speak("x"); m.screenshot(); m.find_files("q"); m.open_url("x.com"); m.run_shell("ls")
    assert run.calls and all(c["timeout"] for c in run.calls)


# ------------------------------------------------------------------ real machine: read-only smoke tests
mac = pytest.mark.mac
needs_darwin = pytest.mark.skipif(sys.platform != "darwin", reason="macOS only")


@mac
@needs_darwin
def test_real_running_and_frontmost():
    m = MacBackend()
    apps = m.running_apps()
    assert "Finder" in apps
    fm = m.frontmost_app()
    assert fm is None or isinstance(fm, str)


@mac
@needs_darwin
def test_real_installed_apps():
    apps = MacBackend().installed_apps()
    assert "Finder" in apps and len(apps) > 5


@mac
@needs_darwin
def test_real_get_volume():
    try:
        v = MacBackend().get_volume()
    except BackendError as e:
        pytest.skip(f"no readable output volume: {e}")
    assert 0 <= v <= 100


@mac
@needs_darwin
def test_real_accessibility_check():
    assert isinstance(MacBackend().accessibility_trusted(), bool)


@mac
@needs_darwin
def test_real_finder_ui_tree_if_trusted():
    m = MacBackend()
    if not m.accessibility_trusted():
        with pytest.raises(BackendError, match="Accessibility"):
            m.ui_tree("Finder")
        pytest.skip("Accessibility not granted to this terminal")
    t = m.ui_tree("Finder", max_depth=3)
    assert t.role == "application" and any(True for _ in t.walk())


@mac
@needs_darwin
def test_real_osascript_escaping_roundtrip():
    m = MacBackend()
    for s in ['say "hi"', "back\\slash", "a\nb", "café 🎵", "tab\tx"]:
        assert m.run_applescript(f"return {applescript_quote(s)}") == s.replace("\r", "\n")


def test_front_and_running_apps_come_from_lsappinfo():
    """Live: NSWorkspace went stale in the voice loop (no AppKit run loop), so every open_app 'failed its check'."""
    from voxos.executors.mac import MacBackend

    class Run:
        def __call__(self, argv, capture_output=True, text=True, timeout=None, input=None, cwd=None, env=None):
            import subprocess
            out = ""
            if argv[:2] == ["lsappinfo", "front"]:
                out = "ASN:0x0-0x7e78e71\n"
            elif argv[:4] == ["lsappinfo", "info", "-only", "name"]:
                out = '"LSDisplayName"="System Settings"\n'
            elif argv[:2] == ["lsappinfo", "visibleProcessList"]:
                out = 'ASN:0x0-0x7e78e71-"System_Settings": ASN:0x0-0x7df1dea-"Terminal": ASN:0x0-0x1-"Google_Chrome": '
            assert env is not None and not any(k.startswith("MallocStackLogging") for k in env)
            return subprocess.CompletedProcess(argv, 0, out, "")

    class WS:
        def frontmostApplication(self):
            raise AssertionError("stale NSWorkspace must not be used when lsappinfo works")

    m = MacBackend(run=Run(), workspace=WS(), ax=object())
    m._installed = {"System Settings": "/System/Applications/System Settings.app",
                    "Google Chrome": "/Applications/Google Chrome.app", "Terminal": "/x/Terminal.app"}
    assert m.frontmost_app() == "System Settings"
    assert m.running_apps() == ["System Settings", "Terminal", "Google Chrome"]


# ------------------------------------------------------------------ browser tabs (scripts checked, nothing run)
def _tab_mac(listing: dict, front="Safari"):
    m, _, _ = make_mac()
    sent: list[str] = []

    def run_as(script):
        sent.append(script)
        for browser, rows in listing.items():
            if script.startswith("set sep to character id 9") and f'tell application "{browser}"' in script:
                return rows
        return ""
    m.run_applescript = run_as
    m.running_apps = lambda: ["Finder", *listing]
    m.frontmost_app = lambda: front
    return m, sent


def test_tab_listing_scripts_use_each_browsers_words():
    s = MacBackend._tab_listing("Safari")
    assert "(name of t)" in s and "character id 9" in s and '"\\t"' not in s
    c = MacBackend._tab_listing("Google Chrome")
    assert "(title of t)" in c and 'tell application "Google Chrome"' in c


def test_list_tabs_reads_every_browser():
    m, _ = _tab_mac({"Safari": "1\t1\thttps://github.com/a\tGitHub - a\n1\t2\thttps://github.com/b\tGitHub - b",
                     "Google Chrome": "2\t1\thttps://x.com\tX\tmore\nnot a row"})
    tabs = m.list_tabs()
    assert [(t["browser"], t["window"], t["index"], t["url"], t["title"]) for t in tabs] == [
        ("Safari", 1, 1, "https://github.com/a", "GitHub - a"), ("Safari", 1, 2, "https://github.com/b", "GitHub - b"),
        ("Google Chrome", 2, 1, "https://x.com", "X\tmore")]


def test_switch_tab_by_address_picks_that_tab_in_its_window():
    m, sent = _tab_mac({"Safari": "1\t1\thttps://github.com/a\tA\n2\t1\thttps://github.com/b\tB"})
    assert m.switch_tab("https://github.com/b") == "https://github.com/b in Safari"
    assert "set current tab of window 2 to tab 1 of window 2" in sent[-1] and "set index of window 2 to 1" in sent[-1]
    m, sent = _tab_mac({"Google Chrome": "1\t3\thttps://github.com/a\tA"}, front="Google Chrome")
    assert m.switch_tab("github") == "https://github.com/a in Google Chrome"
    assert "set active tab index of window 1 to 3" in sent[-1]
    with pytest.raises(BackendError):
        m.switch_tab("youtube")


# ------------------------------------------------------------------ review of the Mac paths only tested on Sim
def _mac_tree(*children):
    m, _, _ = make_mac()
    m.ax.root = El("AXApplication", "Mail", children=[El("AXWindow", "Main", children=list(children))])
    return m


def test_untitled_switches_fields_and_rows_take_the_text_beside_them():
    caption = El("AXStaticText", "", "Bluetooth")
    field = El("AXTextField", "")
    field.attrs["AXTitleUIElement"] = caption
    m = _mac_tree(El("AXGroup", "", children=[El("AXStaticText", "", "Wi-Fi"), El("AXCheckBox", "", 1,
                                                                                    subrole="AXSwitch")]),
                  El("AXRow", "", children=[El("AXCell", "", children=[El("AXStaticText", "", "Appearance")])]),
                  field)
    win = m.ui_tree("Mail").children[0]
    assert win.children[0].children[1].label == "Wi-Fi" and win.children[0].children[1].value == "1"
    assert win.children[1].label == "Appearance"
    assert win.children[2].label == "Bluetooth"


def test_a_group_with_several_texts_names_nothing():
    m = _mac_tree(El("AXGroup", "", children=[El("AXStaticText", "", "a"), El("AXStaticText", "", "b"),
                                              El("AXCheckBox", "", 0)]))
    assert m.ui_tree("Mail").children[0].children[0].children[2].label == ""


def test_a_sheet_over_the_window_is_reported_and_its_own_buttons_still_press():
    m = _mac_tree(El("AXButton", "Send"),
                  El("AXSheet", "", children=[El("AXStaticText", "", "Save changes?"), El("AXButton", "Cancel"),
                                              El("AXButton", "Don't Save")]))
    m.ui_tree("Mail")
    with pytest.raises(BackendError, match=r"^Mail has a dialog open: 'Save changes\?' with buttons 'Cancel', "
                                           r"\"Don't Save\"; answer it first"):
        m.press("Mail", "0/0")
    m.press("Mail", "0/1/1")                      # Cancel, in the sheet
    from voxos.agent.loop import _DIALOG
    try:
        m.ui_tree("Mail")
        m.set_value("Mail", "0/0", "x")
    except BackendError as e:
        assert _DIALOG.search(str(e)).group("app") == "Mail"     # the agent's cautious answer reads it


def test_a_row_that_cant_be_pressed_is_selected_not_just_focused():
    m = _mac_tree(El("AXRow", "Wi-Fi"))
    m.ui_tree("Mail")
    m.ax.AXUIElementPerformAction = lambda el, a: -25205
    m.press("Mail", "0/0")
    row = m.ax.root.attrs["AXChildren"][0].attrs["AXChildren"][0]
    assert row.set == {"AXSelected": True}


def test_close_tab_closes_in_the_browser_in_front():
    m, sent = _tab_mac({"Safari": "", "Google Chrome": ""}, front="Google Chrome")
    m.close_tab()
    assert sent[-1] == 'tell application "Google Chrome" to close active tab of front window'


def test_note_scripts_skip_recently_deleted_and_mute_says_muted():
    from voxos.executors.mac import add_to_note_script, rename_note_script
    for s in (add_to_note_script("a", "b"), rename_note_script("a", "b")):
        assert 'name of container of x is not "Recently Deleted"' in s and "item 1 of found" not in s
    m, _, _ = make_mac()
    seen = []
    m.run_applescript = seen.append
    m.set_muted(True)
    m.set_muted(False)
    assert seen == ["set volume with output muted", "set volume without output muted"]


def test_browser_nav_scripts_the_browser_instead_of_keys_where_it_can():
    assert MacBackend.browser_nav_script("Google Chrome", "back") == \
        'tell application "Google Chrome" to go back active tab of front window'
    assert "set URL of current tab of front window" in MacBackend.browser_nav_script("Safari", "reload")
    assert MacBackend.browser_nav_script("Safari", "back") is None          # Safari has no Back command: keys
    m, _, _ = make_mac()
    sent = []
    m.run_applescript = sent.append
    m._resolve = lambda n: n
    assert m.browser_nav("Google Chrome", "reload") and sent == [
        'tell application "Google Chrome" to reload active tab of front window']
    assert not m.browser_nav("Safari", "forward")


# ------------------------------------------------------------------ notes and emails listed for "which one?"
def test_mail_messages_parse_newest_first_and_show_email_selects_by_id():
    m, _, _ = make_mac()
    sent: list[str] = []

    def run_as(script, timeout=20):
        sent.append(script)
        if "count of messages of inbox" in script:
            return ("12\tSara Lee <sara@example.com>\tQ3 report\t90000\n"
                    "15\tSara Lee <sara@example.com>\tLunch\t60\nbad row\n9\tBob <b@x.com>\tHi\t")
        return "ok"
    m.run_applescript = run_as
    msgs = m.mail_messages()
    assert [x["id"] for x in msgs] == ["15", "12", "9"]          # by age; no age last
    assert msgs[0] == {"id": "15", "from": "Sara Lee <sara@example.com>", "subject": "Lunch", "age": 60}
    m.show_email("15")
    assert "whose id is 15" in sent[-1] and "set selected messages of v to {m}" in sent[-1]
    with pytest.raises(BackendError):
        m.show_email("15 or true")


def test_note_titles_leave_out_recently_deleted():
    from voxos.executors.mac import NOTE_TITLES_SCRIPT
    m, _, _ = make_mac()
    m.run_applescript = lambda script, timeout=20: "Shopping list\n\nIdeas"
    assert m.note_titles() == ["Shopping list", "Ideas"]
    assert '"Recently Deleted"' in NOTE_TITLES_SCRIPT
