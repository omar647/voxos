"""The same scripted scenario runs on SimBackend and on a mocked MacBackend: both expose the full Backend protocol
(plus the registry's extension methods) and both get through every step."""

import inspect

import pytest

from voxos.core.types import Action
from voxos.executors.base import Backend
from voxos.executors.registry import ToolRegistry
from voxos.executors.safety import SafetyPolicy
from voxos.executors.sim import SimBackend

from test_exec_mac import make_mac

PROTOCOL = [n for n, v in vars(Backend).items() if callable(v) and not n.startswith("_")]
EXTENSIONS = ["new_terminal", "start_claude", "create_note", "find_files", "focused_element", "path_exists",
              "resolve_dir"]


def sim():
    b = SimBackend({"running": ["Finder", "Mail", "Spotify"], "frontmost": "Mail", "volume": 40,
                    "files": {"~/opengrid/README.md": "x", "~/plan.md": "p"},
                    "mail_drafts": [{"to": "a@b.c", "subject": "Hi", "body": "x"}]})
    return b


def mac():
    return make_mac()[0]


BACKENDS = {"sim": sim, "mac": mac}

SCENARIO = [
    Action("list_apps"),
    Action("open_app", {"name": "Notes"}),
    Action("focus_app", {"name": "Finder"}),
    Action("read_ui", {"app": "Mail"}),
    Action("set_volume", {"delta": -10}),
    Action("set_volume", {"level": 70}),
    Action("media", {"action": "play"}),
    Action("media", {"action": "next"}),
    Action("open_url", {"url": "https://example.com"}),
    Action("web_search", {"query": "voxos"}),
    Action("run_shell", {"command": "echo hi"}),
    Action("new_terminal", {"command": "ls", "cwd": "~"}),
    Action("start_claude", {"path": "opengrid", "prompt": "summarise the README"}),
    Action("create_note", {"title": "Ideas", "body": "voice"}),
    Action("find_files", {"query": "plan"}),
    Action("screenshot"),
    Action("notify", {"title": "Done", "body": "ok"}),
    Action("say", {"text": "all done"}),
    Action("press_keys", {"keys": "cmd+shift+4"}),
    Action("type_text", {"text": "hello"}),
    Action("wait", {"seconds": 0.1}),
    Action("quit_app", {"name": "Spotify"}),
    Action("done", {"summary": "ok"}),
]


@pytest.mark.parametrize("kind", BACKENDS)
def test_full_protocol(kind):
    b = BACKENDS[kind]()
    assert isinstance(b, Backend)
    for name in PROTOCOL + EXTENSIONS:
        assert callable(getattr(b, name, None)), f"{kind} lacks {name}"
    for name in PROTOCOL:
        want = list(inspect.signature(getattr(Backend, name)).parameters)[1:]
        got = list(inspect.signature(getattr(b, name)).parameters)
        assert got[: len(want)] == want, f"{kind}.{name} signature {got} != {want}"


@pytest.mark.parametrize("kind", BACKENDS)
def test_scenario(kind):
    b = BACKENDS[kind]()
    if kind == "mac":
        b.ax.focused = None                    # nothing focused: typing goes to the front app
    r = ToolRegistry(b, SafetyPolicy("normal"), confirm=lambda *a: True, sleep=lambda s: None)
    results = [r.execute(a) for a in SCENARIO]
    failed = [(res.action.tool, res.error) for res in results if not res.ok]
    assert failed == []
    out = {res.action.tool: res.output for res in results}
    assert out["run_shell"]["exit_code"] == 0 and out["run_shell"]["stdout"] == "hi\n"
    assert out["set_volume"].startswith("volume 70")
    assert out["read_ui"].startswith("<untrusted_screen_content")
    assert any("plan" in p for p in out["find_files"])
    assert out["screenshot"].endswith(".png")
