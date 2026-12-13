#!/usr/bin/env python3
"""Differential disfluency run: what the rules agent does with disfluent variants of the dev utterances, at two commits.

Every single-turn task in the dev sets (data/benchmark*.jsonl; never the locked sets) is said again with the sounds and
slips people make (a leading "um,", ", uh," after the first word, "uh" before the last word, the first words said
twice, a cut-off word, ", like,", a number fixed with "M, um, no, N"). Each variant goes through the rules agent on a
fresh SimBackend (the task's setup) at OLD and at NEW, and the steps it would run (tool + args, or "escalated" / a
question) are compared. What changed between the two commits is printed per variant kind, so a change to normalize /
rules that makes a disfluent request do something else shows up before any benchmark run.

    .venv/bin/python scripts/disfluency_diff.py 78e9b07                  # 78e9b07 vs the working tree
    .venv/bin/python scripts/disfluency_diff.py 78e9b07 HEAD --limit 800 # a sample, two commits
    .venv/bin/python scripts/disfluency_diff.py HEAD --kinds numfix,comma_uh --show 50
    .venv/bin/python scripts/disfluency_diff.py --vs-original              # each variant vs its fluent original, now

--vs-original runs only the working tree (or NEW) and lists the variants whose steps differ from the fluent
utterance's (number fixes left out: their steps are meant to differ); where the original was escalated it's skipped.

Exit status 0 always (it reports; reading the differences is the point). Rules only, no model, no Mac; the agent's
"wait" steps don't sleep here. A commit is checked out in a temporary git worktree, removed afterwards.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import random
import re
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKTREE = "WORKTREE"

_NUM_WORDS = {10: "ten", 20: "twenty", 30: "thirty", 40: "forty", 50: "fifty", 60: "sixty", 70: "seventy",
              80: "eighty", 90: "ninety"}
_WORD_NUMS = {v: k for k, v in _NUM_WORDS.items()}


def _other(n: int) -> int:
    return n - 10 if n > 15 else n + 10


def variants(u: str) -> dict[str, str]:
    """Disfluent ways of saying u, by kind (only the kinds that apply to it)."""
    w = u.split()
    out = {"lead_um": "um, " + u, "lead_so_um": "so, um, " + u}
    if len(w) >= 3:
        out["comma_uh"] = f"{w[0]}, uh, {' '.join(w[1:])}"
        out["uh_before_last"] = f"{' '.join(w[:-1])} uh {w[-1]}"
        out["restart"] = f"{' '.join(w[:2])} {u}"
        out["comma_like"] = f"{' '.join(w[:2])}, like, {' '.join(w[2:])}"
        long = [i for i, x in enumerate(w) if len(re.sub(r"\W", "", x)) >= 5]
        if long:
            i = long[-1]
            word = re.sub(r"\W", "", w[i])
            out["cut_off"] = " ".join(w[:i] + [word[:3] + "..."] + w[i:])
    m = re.search(r"\b(\d{1,3})\b", u)
    if m:
        n = int(m.group(1))
        out["numfix"] = u[:m.start()] + f"{_other(n)}, um, no, {n}" + u[m.end():]
        out["numfix_bare"] = u[:m.start()] + f"{_other(n)} no {n}" + u[m.end():]
    else:
        m = re.search(r"\b(" + "|".join(_WORD_NUMS) + r")\b", u, re.I)
        if m:
            n = _WORD_NUMS[m.group(1).lower()]
            out["numfix"] = u[:m.start()] + f"{_NUM_WORDS[_other(n)]}, um, no, {m.group(1)}" + u[m.end():]
    return out


def dev_tasks(patterns: list[str]) -> list[dict]:
    seen, out = set(), []
    for pat in patterns:
        for path in sorted(glob.glob(os.path.join(ROOT, pat))):
            if "locked" in os.path.basename(path) or not path.endswith(".jsonl"):
                continue
            for line in open(path, encoding="utf-8"):
                if not line.strip():
                    continue
                t = json.loads(line)
                turns = t.get("turns") or ([t["utterance"]] if t.get("utterance") else [])
                if len(turns) != 1 or turns[0] in seen:
                    continue
                seen.add(turns[0])
                out.append({"id": t.get("id", ""), "utterance": turns[0], "setup": t.get("setup") or {}})
    return out


# -- child: run the utterances with the voxos on PYTHONPATH -------------------------------------------------------

def _child(inp: str, outp: str) -> None:
    import time
    time.sleep = lambda *_a, **_k: None          # the agent's "wait" steps: no real time on a simulated desktop
    from voxos import cli
    from voxos.agent.loop import Agent
    from voxos.agent.rules import RulePlanner
    from voxos.core.context import Context
    from voxos.eval.benchmark import BENCH_FOLDERS, sim_setup
    router = cli.make_router()
    items = json.load(open(inp, encoding="utf-8"))
    res = {}
    for it in items:
        setup = it["setup"]
        asked: list[str] = []
        try:
            b = cli.make_backend("sim", sim_setup(setup))
            reg = cli.make_registry(b, "normal", confirm=lambda *a, **k: True)
            agent = Agent(router=router, planners={"rules": RulePlanner(folders=BENCH_FOLDERS,
                                                                       installed=setup.get("installed"))},
                          registry=reg, context=Context(known_folders=BENCH_FOLDERS), mode="rules",
                          ask=lambda q, *a, **k: asked.append(str(q)) or None)
            r = agent.handle(it["text"])
            steps = [[s.action.tool, json.dumps(s.action.args, sort_keys=True, default=str)] for s in r.steps
                     if s.action.tool not in ("wait",)]
            sig = {"steps": steps, "asked": asked, "planned": bool(r.plans) or bool(steps)}
        except Exception as e:                   # noqa: BLE001 - a crash is a result too
            sig = {"error": f"{type(e).__name__}: {e}"}
        res[it["key"]] = sig
    json.dump(res, open(outp, "w", encoding="utf-8"))


def _short(sig: dict) -> str:
    if "error" in sig:
        return "ERROR " + sig["error"][:80]
    if not sig["steps"]:
        return ("asked: " + sig["asked"][0][:70]) if sig["asked"] else "escalated / nothing"
    return "; ".join(f"{t} {a}" for t, a in sig["steps"])[:220]


def _src_for(ref: str, tmp: str) -> tuple[str, str | None]:
    if ref == WORKTREE:
        return os.path.join(ROOT, "src"), None
    sha = subprocess.check_output(["git", "-C", ROOT, "rev-parse", "--short", ref], text=True).strip()
    wt = os.path.join(tmp, f"wt-{sha}")
    subprocess.run(["git", "-C", ROOT, "worktree", "add", "--detach", "-f", wt, sha], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return os.path.join(wt, "src"), wt


def _run(src: str, items: list[dict], tmp: str, tag: str) -> dict:
    inp, outp = os.path.join(tmp, f"in-{tag}.json"), os.path.join(tmp, f"out-{tag}.json")
    json.dump(items, open(inp, "w", encoding="utf-8"))
    env = dict(os.environ, PYTHONPATH=src)
    subprocess.run([sys.executable, os.path.abspath(__file__), "--child", inp, outp], check=True, env=env, cwd=tmp)
    return json.load(open(outp, encoding="utf-8"))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("old", nargs="?", help="the commit to compare against (e.g. 78e9b07)")
    ap.add_argument("new", nargs="?", default=WORKTREE, help="the commit to compare (default: the working tree)")
    ap.add_argument("--files", default="data/benchmark*.jsonl", help="glob(s), comma separated, of dev sets")
    ap.add_argument("--kinds", default="", help="only these variant kinds (comma separated)")
    ap.add_argument("--limit", type=int, default=0, help="a random sample of this many variants (0 = all)")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--show", type=int, default=30, help="differences printed per kind")
    ap.add_argument("--json", help="write every difference here")
    ap.add_argument("--vs-original", action="store_true", help="each variant against its fluent original (one commit)")
    ap.add_argument("--child", nargs=2, help=argparse.SUPPRESS)
    a = ap.parse_args()
    if a.child:
        _child(*a.child)
        return
    if a.vs_original:
        _vs_original(a)
        return
    if not a.old:
        ap.error("give the commit to compare against")
    tasks = dev_tasks([p.strip() for p in a.files.split(",") if p.strip()])
    kinds = {k.strip() for k in a.kinds.split(",") if k.strip()}
    items = []
    for t in tasks:
        for kind, text in variants(t["utterance"]).items():
            if kinds and kind not in kinds:
                continue
            items.append({"key": f"{kind}\t{t['id']}\t{text}", "text": text, "setup": t["setup"], "kind": kind,
                          "id": t["id"], "orig": t["utterance"]})
    if a.limit and len(items) > a.limit:
        items = random.Random(a.seed).sample(items, a.limit)
    print(f"{len(tasks)} single-turn dev utterances, {len(items)} variants; {a.old} vs {a.new}", flush=True)
    with tempfile.TemporaryDirectory(prefix="disfl-") as tmp:
        made = []
        try:
            res = {}
            for tag, ref in (("old", a.old), ("new", a.new)):
                src, wt = _src_for(ref, tmp)
                if wt:
                    made.append(wt)
                res[tag] = _run(src, items, tmp, tag)
        finally:
            for wt in made:
                subprocess.run(["git", "-C", ROOT, "worktree", "remove", "--force", wt],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    diffs = defaultdict(list)
    for it in items:
        o, n = res["old"].get(it["key"], {}), res["new"].get(it["key"], {})
        if o != n:
            diffs[it["kind"]].append((it, o, n))
    per = Counter({k: 0 for k in {it["kind"] for it in items}})
    for k, v in diffs.items():
        per[k] = len(v)
    total = sum(per.values())
    print(f"differ: {total} of {len(items)}  " + ", ".join(f"{k} {per[k]}" for k in sorted(per)))
    for kind in sorted(diffs):
        print(f"\n## {kind} ({len(diffs[kind])})")
        for it, o, n in diffs[kind][:a.show]:
            print(f"- [{it['id']}] {it['text']}\n    old: {_short(o)}\n    new: {_short(n)}")
    if a.json:
        json.dump([{"kind": it["kind"], "id": it["id"], "text": it["text"], "old": o, "new": n}
                   for kind in diffs for it, o, n in diffs[kind]], open(a.json, "w", encoding="utf-8"), indent=1)


def _vs_original(a) -> None:
    ref = a.old or WORKTREE
    tasks = dev_tasks([p.strip() for p in a.files.split(",") if p.strip()])
    kinds = {k.strip() for k in a.kinds.split(",") if k.strip()}
    items, pairs = [], []
    for t in tasks:
        items.append({"key": "orig\t" + t["utterance"], "text": t["utterance"], "setup": t["setup"]})
        for kind, text in variants(t["utterance"]).items():
            if kind.startswith("numfix") or (kinds and kind not in kinds):
                continue
            items.append({"key": f"{kind}\t{text}", "text": text, "setup": t["setup"]})
            pairs.append((kind, t, text))
    print(f"{len(tasks)} utterances, {len(pairs)} variants vs their originals at {ref}", flush=True)
    with tempfile.TemporaryDirectory(prefix="disfl-") as tmp:
        src, wt = _src_for(ref, tmp)
        try:
            res = _run(src, items, tmp, "one")
        finally:
            if wt:
                subprocess.run(["git", "-C", ROOT, "worktree", "remove", "--force", wt],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    diffs = defaultdict(list)
    for kind, t, text in pairs:
        o, n = res.get("orig\t" + t["utterance"], {}), res.get(f"{kind}\t{text}", {})
        if o.get("steps") and n.get("steps") != o.get("steps"):
            diffs[kind].append((t, text, o, n))
    print("differ from the original: " + ", ".join(f"{k} {len(v)}" for k, v in sorted(diffs.items())))
    for kind in sorted(diffs):
        print(f"\n## {kind} ({len(diffs[kind])})")
        for t, text, o, n in diffs[kind][:a.show]:
            print(f"- [{t['id']}] {text}\n    original: {_short(o)}\n    variant:  {_short(n)}")


if __name__ == "__main__":
    main()
