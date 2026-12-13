"""Build the planner's worked-example library (data/plan_examples.jsonl) from benchmark runs that passed.

    ./voxos bench --planner rules --file data/benchmark_hard.jsonl --no-write --json runs/rules_hard.json   (each set)
    ./voxos bench --planner auto  --file data/benchmark_hard.jsonl --no-write --json runs/auto_hard.json
    PYTHONPATH=src .venv/bin/python scripts/build_examples.py runs/*.json

Only the dev sets listed in DEV_FILES may feed it: every task in a report must be a task of one of those files with
the same first utterance, or the build stops (so no validation or locked task can reach the library). From each
passed task the first turn is taken when none of its steps failed or was skipped; with --follow-ups every such turn,
a later one ("close it") with the turns said before it (the last MAX_BEFORE, as `before`), since what it means
depends on them (measured: val1 auto 310 -> 305 with them, reference -2, safety -4; so off by default). Its steps become one plan:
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
             "benchmark_injection3", "benchmark_safety2", "benchmark_dictation", "benchmark_shapes", "benchmark_refs2"]
MAX_ACTIONS = 8
MAX_CHARS = 700
MAX_BEFORE = 2
_PATH_ID = re.compile(r"^\s*\d+(?:/\d+)*\s*$")


def dev_tasks() -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for name in DEV_FILES:
        for t in load_tasks(ROOT / "data" / f"{name}.jsonl"):
            out[t.id] = list(t.turns)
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


_LEVEL_SAID = re.compile(r"\d|\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|"
                         r"fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|fou?rty|fifty|sixty|"
                         r"seventy|eighty|ninety|hundred|max\w*|min\w*|full|half|all\s+the\s+way|mute\w*|up|down|"
                         r"louder|quieter|bit|lot)\b", re.I)


def _made_up(utterance: str, acts: list[dict]) -> bool:
    """A plan that put in a value the request never said (worker 36: "set the volume" -> level 30, "text Sara" ->
    "I'm running late"): a passed task, but a bad example (the 7B copies values from the examples)."""
    said = set(re.findall(r"[a-z0-9]+", utterance.lower()))
    for a in acts:
        if a["tool"] in ("read_ui", "run_shell", "show_email", "look", "find_files"):
            return False            # what follows may carry what was read (a time from an email): data, not made up
        g = a.get("args") or {}
        if a["tool"] == "set_volume" and "level" in g and not _LEVEL_SAID.search(utterance):
            return True
        if a["tool"] in ("send_message", "create_note", "add_to_note") and (g.get("text") or g.get("body")):
            words = [w for w in re.findall(r"[a-z0-9]+", str(g.get("text") or g.get("body")).lower()) if len(w) >= 3]
            if words and sum(w not in said for w in words) / len(words) > 0.5:
                return True
    return False


def build(reports: list[Path], follow_ups: bool = False) -> list[dict]:
    tasks = dev_tasks()
    best: dict[str, tuple[int, dict]] = {}
    for p in reports:
        rep = json.loads(p.read_text(encoding="utf-8"))
        for r in rep["results"]:
            said = [t["utterance"] for t in r.get("turns") or []]
            if r["id"] not in tasks or not said or tasks[r["id"]][:len(said)] != said:
                sys.exit(f"{p}: task {r['id']!r} is not a dev task; only {', '.join(DEV_FILES)} may build examples")
            if not r.get("passed"):
                continue
            for k, turn in enumerate(r["turns"]):
                if k and not follow_ups:
                    break
                got = plan_of(turn.get("calls") or [])
                if got is None or len(got[0]) > MAX_ACTIONS:
                    continue
                if _made_up(said[k], got[0]):
                    continue
                ex = {"utterance": said[k], "actions": got[0], "done": got[1]}
                if k:
                    ex["before"] = said[max(0, k - MAX_BEFORE):k]
                if len(json.dumps(ex, ensure_ascii=False)) > MAX_CHARS:
                    continue
                rank = 1 if "auto" in p.name else 0
                key = _key(ex)
                if key not in best or rank > best[key][0]:
                    best[key] = (rank, ex)
    return [ex for _, ex in sorted(best.values(), key=lambda t: _key(t[1]))]


def _key(ex: dict) -> str:
    """One example per request; a follow-up per request after the same turn."""
    before = ex.get("before") or []
    return normalize(ex["utterance"]) + ("" if not before else " | after " + normalize(before[-1]))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("reports", nargs="+", type=Path, help="bench --json reports of the dev sets")
    ap.add_argument("--out", type=Path, default=ROOT / "data" / "plan_examples.jsonl")
    ap.add_argument("--keep", type=Path, default=None,
                    help="a library to grow: its examples stay, the reports add requests it doesn't have yet")
    ap.add_argument("--follow-ups", action="store_true",
                    help="also later turns, with the turns before them (val1 auto 310 -> 305 with them: off)")
    a = ap.parse_args(argv)
    exs = build(a.reports, follow_ups=a.follow_ups)
    if a.keep is not None and a.keep.exists():
        dev = {u for turns in dev_tasks().values() for u in turns}
        kept = [json.loads(x) for x in a.keep.read_text(encoding="utf-8").splitlines() if x.strip()]
        if any(e["utterance"] not in dev or any(b not in dev for b in e.get("before") or []) for e in kept):
            sys.exit(f"{a.keep}: holds a request that is not a dev task's")
        have = {_key(e) for e in kept}
        exs = sorted(kept + [e for e in exs if _key(e) not in have], key=_key)
    a.out.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in exs), encoding="utf-8")
    print(f"{len(exs)} examples -> {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
