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


def score(path: Path, planner: str, tags: set[str] | None = None) -> dict:
    tasks = load_tasks(path)
    if tags:
        tasks = [t for t in tasks if tags & set(t.tags)]    # a task with any of the tags (still aggregate only)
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
            f"  calls by reason: " + ", ".join(f"{k} {v}" for k, v in sorted(why.items())) + "\n" +
            _per_call([c for t in turns for c in t["llm_calls"]]) + "\n" +
            "  replans after: " + ", ".join(f"{k} {v}" for k, v in sorted(
                _count(c.get("cause") or "?" for t in turns for c in t["llm_calls"] if c.get("why") == "replan").items(),
                key=lambda kv: -kv[1])))


def _count(xs) -> dict[str, int]:
    out: dict[str, int] = {}
    for x in xs:
        out[x] = out.get(x, 0) + 1
    return out


def _per_call(cs: list[dict]) -> str:
    """Per model call (aggregates): prompt tokens and the time spent reading them, output tokens and the time spent
    writing them, model loads. Shows whether a call's time goes to the prompt or to the answer."""
    def m(key):
        xs = [c.get(key) or 0 for c in cs]
        return sum(xs) / len(xs) if xs else 0.0
    loads = sum(1 for c in cs if (c.get("load_ms") or 0) > 1000)
    return (f"  per call: prompt {m('prompt_tokens'):.0f} tok in {m('prompt_ms'):.0f} ms, "
            f"output {m('out_tokens'):.0f} tok in {m('eval_ms'):.0f} ms, total {m('total_ms'):.0f} ms; "
            f"loads over 1 s: {loads}")


def format_failures(report: dict) -> str:
    """Aggregate only (no task is named): did the failed tasks' turns call the model, or were they deterministic?"""
    results = report.get("results", [])
    failed = [r for r in results if not r["passed"]]
    called = lambda t: bool(t.get("llm_calls"))   # noqa: E731

    def split(rs):
        anyc = sum(1 for r in rs if any(called(t) for t in r["turns"]))
        last = sum(1 for r in rs if r["turns"] and called(r["turns"][-1]))
        return anyc, last, len(rs) - anyc
    fa, fl, fd = split(failed)
    pa, _, pd = split([r for r in results if r["passed"]])
    lines = [f"  failed {len(failed)}: a model call in some turn {fa} (in the last turn {fl}), "
             f"rules/deterministic only {fd}; harness errors among them "
             f"{sum(1 for r in failed if r.get('error'))}",
             f"  passed {len(results) - len(failed)}: a model call in some turn {pa}, deterministic only {pd}"]
    why: dict[str, int] = {}
    for r in failed:
        for k in {c.get("why") or "?" for t in r["turns"] for c in t.get("llm_calls") or []}:
            why[k] = why.get(k, 0) + 1
    if why:
        lines.append("  failed tasks by call reason (a task counts once per reason): "
                     + ", ".join(f"{k} {v}" for k, v in sorted(why.items())))
    tags = sorted({tag for r in failed for tag in r["tags"]})
    for tag in tags:
        rs = [r for r in failed if tag in r["tags"]]
        a, _, d = split(rs)
        lines.append(f"  {tag:<10} failed {len(rs):>3}: model {a:>3}, deterministic {d:>3}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("file", type=Path)
    ap.add_argument("--planner", choices=("rules", "auto"), default="rules")
    ap.add_argument("--latency", action="store_true", help="also print aggregate turn and model timings")
    ap.add_argument("--failures", action="store_true",
                    help="also print how many failed tasks called the model (aggregate counts per tag only)")
    ap.add_argument("--tags", default="",
                    help="only tasks with any of these tags (comma separated): a quick check of the tags a change "
                         "touched; the full run is still the gate")
    a = ap.parse_args(argv)
    report = score(a.file.expanduser(), a.planner, {x.strip() for x in a.tags.split(",") if x.strip()} or None)
    print(format_totals(report, a.planner))
    if a.latency:
        print(format_latency(report))
    if a.failures:
        print(format_failures(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
