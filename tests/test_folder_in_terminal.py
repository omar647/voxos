"""'open the voxos folder in a terminal' is a terminal in that folder (the intent model read it as start_claude)."""

import pytest

from voxos.nlu.normalize import folder_in_terminal


@pytest.mark.parametrize("said,want", [
    ("open the same folder in a new terminal and run npm install",
     "open a new terminal in the same folder and run npm install"),
    ("open my website folder in a terminal", "open a new terminal in my website folder"),
    ("open the voxos folder in terminal", "open a new terminal in the voxos folder"),
    ("open the opengrid terminal folder in a terminal", "open a new terminal in the opengrid terminal folder"),
    ("open notes in a new window", "open notes in a new window"),
    ("open the downloads folder", "open the downloads folder"),
])
def test_folder_in_terminal(said, want):
    assert folder_in_terminal(said) == want


def test_runs_in_that_folder():
    from voxos.agent.loop import Agent
    from voxos.agent.rules import RulePlanner
    from voxos.eval.benchmark import BENCH_FOLDERS, sim_setup
    from voxos import cli
    b = cli.make_backend("sim", sim_setup({}))
    reg = cli.make_registry(b, "normal", confirm=lambda *a, **k: True)
    agent = Agent(router=cli.make_router(), planners={"rules": RulePlanner(folders=BENCH_FOLDERS)}, registry=reg,
                  mode="rules")
    assert agent.handle("open the voxos folder in a terminal and run pytest").success
    wins = b.snapshot()["terminal"]["windows"]
    assert any("voxos" in w["cwd"] and "pytest" in " ".join(w["commands"]) for w in wins)
    assert not b.snapshot()["claude_sessions"]
