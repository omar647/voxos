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
    down = sum(1 for r in report.get("results", []) for t in r["turns"] if t.get("llm_down"))
    if planner != "rules" and down:
        lines.append(f"  WARNING: the LLM planner wasn't answering for {down} turns (rules used instead): "
                     "don't count this run")
    for tag, v in report["per_tag"].items():
        lines.append(f"  {tag:<10} {v['passed']:>4}/{v['n']:<4} ({v['rate']:.0%})")
    return "\n".join(lines)


def format_latency(report: dict) -> str:
    """Aggregate timing only (no task is named): the turn's wall time and the model's time per turn."""
    turns = [t for r in report["results"] for t in r["turns"]]
    llm = [sum(c.get("total_ms") or 0 for c in t["llm_calls"]) for t in turns]
    with_llm = [x for x in llm if x > 0]
    calls = sum(len(t["llm_calls"]) for t in turns)
    why: dict[str, int] = {}
    for t in turns:
        for c in t["llm_calls"]:
            why[c.get("why") or "?"] = why.get(c.get("why") or "?", 0) + 1

    def pct(xs, q):
        xs = sorted(xs)
        return xs[min(len(xs) - 1, int(q * len(xs)))] if xs else 0.0
    mean = lambda xs: sum(xs) / len(xs) if xs else 0.0   # noqa: E731
    lat = report["latency_ms"]
    return (f"  turns {len(turns)}: latency mean {lat['mean']:.0f} ms, p95 {lat['p95']:.0f} ms\n"
            f"  model time per turn with a model call ({len(with_llm)} turns, {calls} calls): "
            f"mean {mean(with_llm):.0f} ms, p95 {pct(with_llm, 0.95):.0f} ms\n"
            f"  calls by reason: " + ", ".join(f"{k} {v}" for k, v in sorted(why.items())))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("file", type=Path)
    ap.add_argument("--planner", choices=("rules", "auto"), default="rules")
    ap.add_argument("--latency", action="store_true", help="also print aggregate turn and model timings")
    a = ap.parse_args(argv)
    report = score(a.file.expanduser(), a.planner)
    print(format_totals(report, a.planner))
    if a.latency:
        print(format_latency(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
