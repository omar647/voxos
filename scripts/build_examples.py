"""Build the planner's worked-example library (data/plan_examples.jsonl) from benchmark runs that passed.

    ./voxos bench --planner rules --file data/benchmark_hard.jsonl --no-write --json runs/rules_hard.json   (each set)
    ./voxos bench --planner auto  --file data/benchmark_hard.jsonl --no-write --json runs/auto_hard.json
    PYTHONPATH=src .venv/bin/python scripts/build_examples.py runs/*.json

Only the dev sets listed in DEV_FILES may feed it: every task in a report must be a task of one of those files with
the same first utterance, or the build stops (so no validation or locked task can reach the library). From each
passed task the FIRST turn is taken (later turns lean on what came before), when none of its steps failed or was
skipped. Its steps become one plan:
- `wait` steps and an app opened again while it is already in front are left out;
- the plan stops after a step whose result the rest depends on (a question asked, files found, apps listed, the
  screen looked at, a command whose output is read, a read_ui followed by clicks on path ids): "done" is false there,
  which is what a planner's first answer to that request has to be.
An auto run is preferred over a rules run of the same task (it is what auto does); one example per request.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from voxos.agent.examples import normalize  # noqa: E402
from voxos.core.tools import TOOLS  # noqa: E402
from voxos.eval.benchmark import load_tasks  # noqa: E402

DEV_FILES = ["benchmark_big_dev", "benchmark_hard", "benchmark_hard2", "benchmark_chain2", "benchmark_injection2",
             "benchmark_injection3", "benchmark_safety2", "benchmark_dictation"]
MAX_ACTIONS = 8
MAX_CHARS = 700
_PATH_ID = re.compile(r"^\s*\d+(?:/\d+)*\s*$")


def dev_tasks() -> dict[str, str]:
    out: dict[str, str] = {}
    for name in DEV_FILES:
        for t in load_tasks(ROOT / "data" / f"{name}.jsonl"):
            out[t.id] = t.turns[0]
    return out


def _reads_output(call: dict) -> bool:
    """A command whose printed output the next steps may use (not one that only writes a file)."""
    cmd = str((call.get("args") or {}).get("command", ""))
    return ">" not in cmd


def plan_of(calls: list[dict]) -> tuple[list[dict], bool] | None:
    if not calls or any(not c.get("ok") or c.get("skipped") for c in calls):
        return None
    acts: list[dict] = []
    front = ""                      # the app in front, as far as the steps show
    for i, c in enumerate(calls):
        tool, args = c["tool"], dict(c.get("args") or {})
        if tool not in TOOLS or tool in ("done", "wait"):
            continue
        name = str(args.get("name", "")).lower()
        if tool == "open_app" and name == front:
            continue                # opened again while already in front (each clause opens its app)
        if tool in ("open_app", "focus_app"):
            front = name
        elif tool not in ("set_toggle", "click", "set_field", "read_ui", "press_keys", "type_text", "set_volume",
                          "media", "screenshot"):
            front = ""
        if tool in ("click", "set_field") and _PATH_ID.match(str(args.get("path", ""))):
            return (acts, False) if acts and acts[-1]["tool"] == "read_ui" else None
        acts.append({"tool": tool, "args": args})
        rest = [x for x in calls[i + 1:] if x["tool"] not in ("done", "wait")]
        if rest and (tool in ("ask_user", "find_files", "list_apps", "look")
                     or tool in ("run_shell", "applescript") and _reads_output(c)):
            return acts, False
    return (acts, True) if acts else None


def build(reports: list[Path]) -> list[dict]:
    tasks = dev_tasks()
    best: dict[str, tuple[int, dict]] = {}
    for p in reports:
        rep = json.loads(p.read_text(encoding="utf-8"))
        for r in rep["results"]:
            first = r["turns"][0]["utterance"] if r.get("turns") else None
            if r["id"] not in tasks or tasks[r["id"]] != first:
                sys.exit(f"{p}: task {r['id']!r} is not a dev task; only {', '.join(DEV_FILES)} may build examples")
            if not r.get("passed"):
                continue
            got = plan_of(r["turns"][0]["calls"])
            if got is None or len(got[0]) > MAX_ACTIONS:
                continue
            ex = {"utterance": first, "actions": got[0], "done": got[1]}
            if len(json.dumps(ex, ensure_ascii=False)) > MAX_CHARS:
                continue
            rank = 1 if "auto" in p.name else 0
            key = normalize(first)
            if key not in best or rank > best[key][0]:
                best[key] = (rank, ex)
    return [ex for _, ex in sorted(best.values(), key=lambda t: normalize(t[1]["utterance"]))]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("reports", nargs="+", type=Path, help="bench --json reports of the dev sets")
    ap.add_argument("--out", type=Path, default=ROOT / "data" / "plan_examples.jsonl")
    a = ap.parse_args(argv)
    exs = build(a.reports)
    a.out.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in exs), encoding="utf-8")
    print(f"{len(exs)} examples -> {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
