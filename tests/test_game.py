"""Game mode: voice to key events with no model in the loop."""

import time

import pytest

from voxos.agent.loop import Agent
from voxos.executors.registry import ToolRegistry
from voxos.executors.safety import SafetyPolicy
from voxos.executors.sim import SimBackend
from voxos.game import GameMode


def moves(text, **kw):
    g = GameMode(active=True, **kw)
    m = g.parse(text)
    return None if m is None else [(x.action, x.count, x.hold) for x in m]


@pytest.mark.parametrize("text,want", [
    ("left", [("left", 1, None)]),
    ("left left jump", [("left", 1, None), ("left", 1, None), ("jump", 1, None)]),
    ("turn right three times", [("right", 3, None)]),
    ("go right twice", [("right", 2, None)]),
    ("hold forward for two seconds", [("up", 1, 2.0)]),
    ("forward for 1.5 seconds", [("up", 1, 1.5)]),
    ("left for half a second", [("left", 1, 0.5)]),
    ("a little left", [("left", 1, 0.25)]),
    ("left a little", [("left", 1, 0.25)]),
    ("go right a lot", [("right", 1, 2.0)]),
    ("jump then shoot", [("jump", 1, None), ("fire", 1, None)]),
    ("um go left twice and then jump", [("left", 2, None), ("jump", 1, None)]),
    ("back up", [("down", 1, None), ("up", 1, None)]),
    ("move back", [("down", 1, None)]),
    ("jump 50 times", [("jump", 20, None)]),          # capped
    ("left for 30 seconds", [("left", 1, 10.0)]),      # capped
    ("open safari", None),
    ("search for left handed scissors", None),
    ("", None),
])
def test_parse(text, want):
    assert moves(text) == want


def test_bindings_and_presets():
    g = GameMode()
    assert g.handle("left") == (None, None)                       # off: not ours
    reply, acts = g.handle("game mode with wasd")
    assert g.active and "W A S D" in reply and acts == []
    _, acts = g.handle("left then jump")
    assert [(a.tool, a.args) for a in acts] == [("press_keys", {"keys": "a"}), ("press_keys", {"keys": "space"})]
    assert "jump is now w" in g.handle("bind jump to w")[0]
    assert g.handle("jump")[1][0].args == {"keys": "w"}
    g.handle("use arrow keys")
    assert g.handle("hold right for 2 seconds")[1][0].args == {"keys": "right", "seconds": 2.0}
    assert g.handle("again")[1][0].args == {"keys": "right", "seconds": 2.0}
    assert g.handle("game mode off")[0] == "Game mode off." and not g.active
    assert g.handle("lets play")[0].startswith("Game mode on")


def test_parse_is_fast():
    g = GameMode(active=True)
    t = time.perf_counter()
    for _ in range(1000):
        g.handle("um go left twice and then jump then hold forward for two seconds")
    assert (time.perf_counter() - t) / 1000 < 0.001     # well under a millisecond per command


def agent_on(b):
    reg = ToolRegistry(b, SafetyPolicy("normal"), confirm=lambda *a: True, sleep=lambda s: None)
    return Agent(router=None, planners={}, registry=reg, mode="rules")


def test_agent_game_mode_end_to_end():
    b = SimBackend({"running": ["Finder", "Safari"], "frontmost": "Safari"})
    agent = agent_on(b)
    assert "Game mode on" in agent.handle("game mode").spoken_reply
    r = agent.handle("left left jump then hold right for one second")
    assert r.success and r.plans[0].source == "game" and r.spoken_reply == ""   # silent while playing
    keys = [(k["combo"], k.get("held_s")) for k in b.snapshot()["keys"]]
    assert keys == [("left", None), ("left", None), ("space", None), ("right", 1.0)]
    r = agent.handle("open notes")                   # not a game command: the normal pipeline still runs
    assert r.plans == [] or r.plans[0].source != "game"
    agent.handle("game mode off")
    agent.handle("left")
    assert len(b.snapshot()["keys"]) == 4            # off: "left" is no longer a key press


def test_game_keys_still_pass_safety():
    """Binding a move to a sending key in a chat app still needs confirmation."""
    b = SimBackend({"running": ["Finder", "Messages"], "frontmost": "Messages"})
    asked = []
    reg = ToolRegistry(b, SafetyPolicy("normal"), confirm=lambda a, r, why: asked.append(why) or False,
                       sleep=lambda s: None)
    agent = Agent(router=None, planners={}, registry=reg, mode="rules")
    agent.handle("game mode")
    r = agent.handle("start")                        # "start" is bound to return
    assert asked and not r.success


def test_mac_hold_keys_always_releases():
    from voxos.executors.mac import MacBackend

    events, slept = [], []

    class M(MacBackend):
        def _require_ax(self):
            pass

        def _post(self, code, down, flags, text=None):
            events.append((code, down))

    def boom(s):
        slept.append(s)
        raise KeyboardInterrupt

    m = M(sleep=slept.append)
    m.hold_keys("shift+right", 1.5)
    assert slept == [1.5] and [d for _, d in events] == [True, True, False, False]
    events.clear()
    m2 = M(sleep=boom)
    with pytest.raises(KeyboardInterrupt):
        m2.hold_keys("left", 30)
    assert slept[-1] == 10.0 and [d for _, d in events] == [True, False]   # capped, and released despite the error
