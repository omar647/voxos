"""System Settings switches (agent/settings.py): set_toggle steps, each pressed only if it isn't that way already."""

import pytest

from voxos.agent.settings import settings_steps


def toggles(steps):
    return [(a.args["label"], a.args["on"]) for a in steps if a.tool == "set_toggle"]


@pytest.mark.parametrize("said,want", [
    ("in system settings turn off wi-fi and bluetooth and switch to dark mode",
     [("Wi-Fi", False), ("Bluetooth", False), ("Dark", True)]),
    ("turn off wifi", [("Wi-Fi", False)]),
    ("turn bluetooth on", [("Bluetooth", True)]),
    ("enable dark mode", [("Dark", True)]),
    ("switch to light mode", [("Light", True)]),
    ("turn off wi-fi, bluetooth and dark mode", None),          # "turn off dark mode" isn't one option to pick
    ("turn off reduce motion in system settings", [("reduce motion", False)]),
    ("in settings, disable bluetooth", [("Bluetooth", False)]),
    ("turn off the lights", None),
    ("turn the volume up", None),
    ("turn it off", None),
    ("turn off wi-fi and set the volume to 20", None),         # the rules do each clause
    ("switch to safari", None),
])
def test_settings_steps(said, want):
    steps = settings_steps(said)
    if want is None:
        assert steps is None
    else:
        assert steps[0].tool == "open_app" and steps[0].args == {"name": "System Settings"}
        assert toggles(steps) == want


def test_sim_end_to_end_is_idempotent():
    from voxos import cli
    from voxos.agent.loop import Agent
    from voxos.agent.rules import RulePlanner
    from voxos.executors.sim import SimBackend
    b = SimBackend()
    agent = Agent(router=cli.make_router(), planners={"rules": RulePlanner(folders=[])},
                  registry=cli.make_registry(b, "normal"), mode="rules")
    for _ in range(2):          # said twice: still off, never toggled back on
        agent.handle("turn off wi-fi and bluetooth")
        assert b.snapshot()["settings"]["wifi"] is False and b.snapshot()["settings"]["bluetooth"] is False
