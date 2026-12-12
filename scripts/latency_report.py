"""Where the time goes in a benchmark run: read a `voxos bench --json` report of a DEV set and print the turn
latency, the model calls by reason, the split of a call between reading the prompt and writing the answer, why plans
were asked again, and (with --turns) the slowest turns with their calls.

    PYTHONPATH=src .venv/bin/python -m voxos.cli bench --planner auto --file data/benchmark_shapes.jsonl \
        --no-write --no-log --json /tmp/shapes.json
    PYTHONPATH=src .venv/bin/python scripts/latency_report.py /tmp/shapes.json [--turns 15]

Never point this at a report of a locked set (the locked sets are only scored by scripts/score_locked.py, whose
--latency prints the aggregate part of this report).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path


def pct(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))] if xs else 0.0


def mean(xs) -> float:
    xs = list(xs)
    return sum(xs) / len(xs) if xs else 0.0


def report(data: dict, n_turns: int = 0) -> str:
    turns = [(r["id"], t) for r in data["results"] for t in r["turns"]]
    calls = [c for _, t in turns for c in t["llm_calls"]]
    lat = [t["latency_ms"] for _, t in turns]
    model = [sum(c.get("total_ms") or 0 for c in t["llm_calls"]) for _, t in turns]
    with_model = [m for m in model if m > 0]
    out = [f"tasks {data['n']}, passed {data['passed']}; turns {len(turns)}: latency mean {mean(lat):.0f} ms, "
           f"p95 {pct(lat, 0.95):.0f} ms",
           f"turns with a model call {len(with_model)} ({len(with_model) / max(1, len(turns)):.0%}), "
           f"{len(calls)} calls; model time per such turn mean {mean(with_model):.0f} ms, "
           f"p95 {pct(with_model, 0.95):.0f} ms",
           "calls by reason: " + ", ".join(f"{k} {v}" for k, v in Counter(c.get("why") or "?" for c in calls)
                                          .most_common())]
    for why in ("plan", "replan", "invalid", "missing"):
        cs = [c for c in calls if c.get("why") == why]
        if cs:
            out.append(f"  {why:<8} n={len(cs):<4} prompt {mean(c.get('prompt_tokens') or 0 for c in cs):>5.0f} tok "
                       f"{mean(c.get('prompt_ms') or 0 for c in cs):>6.0f} ms | output "
                       f"{mean(c.get('out_tokens') or 0 for c in cs):>4.0f} tok {mean(c.get('eval_ms') or 0 for c in cs):>6.0f} ms"
                       f" | total {mean(c.get('total_ms') or 0 for c in cs):>6.0f} ms, load "
                       f"{mean(c.get('load_ms') or 0 for c in cs):>5.0f} ms")
    causes = Counter(c.get("cause") or "?" for c in calls if c.get("why") == "replan")
    if causes:
        out.append("replans after: " + ", ".join(f"{k} {v}" for k, v in causes.most_common()))
    if n_turns:
        out.append("")
        out.append(f"slowest {n_turns} turns:")
        for tid, t in sorted(turns, key=lambda x: -x[1]["latency_ms"])[:n_turns]:
            out.append(f"  {t['latency_ms']:>7.0f} ms  {tid}: {t['utterance'][:90]!r}")
            for c in t["llm_calls"]:
                extra = c.get("cause") or ", ".join(c.get("errors") or c.get("missing") or [])
                out.append(f"      {c.get('why'):<8} {c.get('total_ms') or 0:>6.0f} ms in {c.get('prompt_tokens')} "
                           f"out {c.get('out_tokens')}  {extra[:100]}")
            out.append(f"      steps: {' '.join(t.get('actions') or [])}")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("report", type=Path)
    ap.add_argument("--turns", type=int, default=0, help="also list the N slowest turns with their model calls")
    a = ap.parse_args(argv)
    if "locked" in a.report.resolve().parts:
        print("refusing a report under a locked directory", file=sys.stderr)
        return 2
    print(report(json.loads(a.report.read_text()), a.turns))
    return 0


if __name__ == "__main__":
    sys.exit(main())
