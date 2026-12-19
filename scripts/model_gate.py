"""The gate a new planner model passes before it becomes VoxOS's default (docs/SECURITY.md, Model-update reliability).

    # score a candidate (e.g. the fine-tuned voxos-planner, data/sft/README.md) on the dev sets, against the pinned
    # planner's stored scores (or a fresh run of it), and pin it only if no set drops
    PYTHONPATH=src .venv/bin/python scripts/model_gate.py --candidate voxos-planner --prompt compact \
        --format schema-why --examples 0 --promote
    # record the current planner's scores in its pin first (the baseline later candidates are held to)
    PYTHONPATH=src .venv/bin/python scripts/model_gate.py --baseline-only
    # undo a promotion: ./voxos model rollback

Each set runs as `voxos bench --planner auto --file <set> --no-write --no-log --json ...` with the candidate's
VOXOS_OLLAMA_MODEL / VOXOS_PROMPT / VOXOS_OLLAMA_FORMAT / VOXOS_PLAN_EXAMPLES. The gate refuses when any set scores
below its baseline (minus --tolerance, default 0) and lists the tasks lost; it never pulls, creates or deletes a model.
It makes model calls for an hour or more: run it alone (hold the heavy-job lock), never alongside another model job.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from voxos.agent import model_pin as mp  # noqa: E402

# benchmark_blind5 and benchmark_blind6 are the sets data/sft holds out of train entirely (D96, D100): the others are in
# the fine-tuning data, so a candidate trained on it scores high on them by memory; the blind sets are where it has to
# generalize (blind6: safety and injection)
DEFAULT_SETS = ("benchmark_blind4", "benchmark_blind5", "benchmark_blind6", "benchmark_val2_retired", "benchmark_w44",
                "benchmark_w45_model", "benchmark_hard", "benchmark_hard2", "benchmark_injection2", "benchmark_safety2")

Runner = Callable[[str, dict], dict]       # (set file, env overrides) -> {"passed": int, "n": int, "tasks": {id: bool}}


def settings_env(model: str, prompt: str, fmt: str, examples: int) -> dict:
    return {"VOXOS_OLLAMA_MODEL": model, "VOXOS_PROMPT": prompt, "VOXOS_OLLAMA_FORMAT": fmt,
            "VOXOS_PLAN_EXAMPLES": str(examples)}


def bench_runner(set_file: str, env_over: dict) -> dict:
    """One dev set under --planner auto with these settings, through VoxOS's normal bench path."""
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, "r.json")
        env = {**os.environ, **env_over, "PYTHONPATH": str(ROOT / "src"), "VOXOS_PLANNER_CHECK": "0"}
        subprocess.run([sys.executable, "-m", "voxos.cli", "bench", "--planner", "auto", "--file", set_file,
                        "--no-write", "--no-log", "--json", out], cwd=ROOT, env=env, check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        rep = json.loads(Path(out).read_text())
    tasks = {str(r.get("id")): bool(r.get("passed", r.get("success"))) for r in rep.get("results", [])}
    return {"passed": int(rep.get("passed", sum(tasks.values()))), "n": int(rep.get("n", len(tasks))), "tasks": tasks}


def score(sets: list[str], env_over: dict, runner: Runner) -> dict:
    return {s: runner(str(ROOT / "data" / f"{s}.jsonl"), env_over) for s in sets}


def judge(candidate: dict, baseline: dict, tolerance: int = 0) -> tuple[bool, list[str]]:
    """Pass only if every set holds its baseline score (minus tolerance). Lines say what moved."""
    ok, lines = True, []
    for s, c in candidate.items():
        b = baseline.get(s)
        if b is None:
            ok = False
            lines.append(f"{s}: no baseline score: refusing (run --baseline-only first)")
            continue
        bp = b["passed"] if isinstance(b, dict) else int(b)
        lost = sorted(t for t, v in (b.get("tasks", {}) if isinstance(b, dict) else {}).items()
                      if v and not c["tasks"].get(t, False))
        drop = c["passed"] < bp - tolerance
        ok = ok and not drop
        lines.append(f"{s}: {bp} -> {c['passed']}/{c['n']}" + ("  DROP" if drop else "") +
                     (f"  lost: {', '.join(lost[:12])}" + (" ..." if len(lost) > 12 else "") if lost else ""))
    return ok, lines


def main(argv: list[str] | None = None, runner: Runner = bench_runner, tags: dict | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--candidate", help="the Ollama model to try (e.g. voxos-planner)")
    ap.add_argument("--prompt", default="default")
    ap.add_argument("--format", default="schema")
    ap.add_argument("--examples", type=int, default=3)
    ap.add_argument("--sets", nargs="*", default=list(DEFAULT_SETS))
    ap.add_argument("--tolerance", type=int, default=0, help="tasks a set may lose (default 0)")
    ap.add_argument("--fresh-baseline", action="store_true", help="re-run the current planner instead of its stored scores")
    ap.add_argument("--baseline-only", action="store_true", help="score the current planner and store it in its pin")
    ap.add_argument("--promote", action="store_true", help="pin the candidate if it passes")
    ap.add_argument("--json", default=None, help="write the scores here")
    a = ap.parse_args(argv)

    cur = mp.planner_settings(env={})            # what is pinned (or the defaults), env overrides ignored
    cur_env = settings_env(cur["model"], cur["prompt"], cur["output_format"], cur["examples"])
    tags = mp.installed() if tags is None else tags
    pin = mp.current()
    if a.baseline_only:
        base = score(a.sets, cur_env, runner)
        digest = mp.digest_of(cur["model"], tags) or cur.get("digest")
        p = pin or mp.PlannerPin(model=cur["model"], prompt=cur["prompt"], output_format=cur["output_format"],
                                 examples=cur["examples"])
        p.digest = p.digest or digest
        p.scores = {**(p.scores or {}), **base}
        d = mp.load()
        d["current"] = mp.asdict(p)
        mp._save(d)
        for s, r in base.items():
            print(f"{s}: {r['passed']}/{r['n']}")
        print(f"stored as the baseline of {p.model} in {mp.pin_path()}")
        return 0
    if not a.candidate:
        ap.error("--candidate is required (or --baseline-only)")
    digest = mp.digest_of(a.candidate, tags)
    if digest is None and a.candidate not in tags:
        print(f"refused: {a.candidate} isn't installed in Ollama (this script never pulls or creates models)")
        return 2
    stored = (pin.scores if pin else {}) or {}
    need = [s for s in a.sets if a.fresh_baseline or s not in stored]
    baseline = {**{s: stored[s] for s in a.sets if s in stored}, **(score(need, cur_env, runner) if need else {})}
    cand = score(a.sets, settings_env(a.candidate, a.prompt, a.format, a.examples), runner)
    ok, lines = judge(cand, baseline, a.tolerance)
    print(f"candidate {a.candidate} (digest {str(digest)[:12]}) vs {cur['model']}:")
    for line in lines:
        print("  " + line)
    if a.json:
        Path(a.json).write_text(json.dumps({"candidate": cand, "baseline": baseline, "passed": ok}, indent=1))
    if not ok:
        print("REFUSED: a set scored below the current planner; the default model is unchanged.")
        return 1
    if a.promote:
        mp.promote(mp.PlannerPin(model=a.candidate, digest=digest, prompt=a.prompt, output_format=a.format,
                                 examples=a.examples, scores=cand, note="promoted by scripts/model_gate.py"))
        print(f"PROMOTED: {a.candidate} is VoxOS's planner (pinned by digest). Undo: ./voxos model rollback")
    else:
        print("PASSED (not promoted: add --promote)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
