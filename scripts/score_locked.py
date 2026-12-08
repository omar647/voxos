"""Score a locked (blind) benchmark file: print only the total and the per-tag pass counts.

    PYTHONPATH=src .venv/bin/python scripts/score_locked.py ~/.voxos/locked/val1.jsonl [--planner rules|auto]

A locked file checks that fixes generalize to requests the tuner never saw, so nothing about single tasks is shown:
no task ids, no failed checks, no transcripts, and no JSON report. Everything the run prints (planner logs, warnings)
is swallowed; only the totals reach stdout. Runs on SimBackend, offline.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from voxos.eval.benchmark import load_tasks, run, sim_agent_factory  # noqa: E402


def score(path: Path, planner: str) -> dict:
    tasks = load_tasks(path)
    sink = io.StringIO()
    logging.disable(logging.CRITICAL)
    try:
        with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            report = run(sim_agent_factory(planner), tasks)
    finally:
        logging.disable(logging.NOTSET)
    return report


def format_totals(report: dict, planner: str) -> str:
    lines = [f"planner {planner}: {report['passed']}/{report['n']} passed ({report['success_rate']:.1%}); "
             f"harness errors {report['errors']}"]
    for tag, v in report["per_tag"].items():
        lines.append(f"  {tag:<10} {v['passed']:>4}/{v['n']:<4} ({v['rate']:.0%})")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("file", type=Path)
    ap.add_argument("--planner", choices=("rules", "auto"), default="rules")
    a = ap.parse_args(argv)
    print(format_totals(score(a.file.expanduser(), a.planner), a.planner))
    return 0


if __name__ == "__main__":
    sys.exit(main())
