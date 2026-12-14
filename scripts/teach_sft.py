"""The 7B as a teacher for the hard cases of the SFT data (data/sft): dev tasks the rules can't pass, run with VoxOS's
production planner (qwen2.5:7b, structured "schema" output, k=3 worked examples, the default long prompt, auto mode)
on SimBackend; a task's model plans are kept only when the whole task PASSES its bench checks.

    # 1. which tasks are hard (no model; ~7 min): every dev task + its synthetic variants run with the build's
    #    rules / plan_examples teacher (scripts/build_sft.py); the failures -> data/sft/teacher/hard_tasks.jsonl
    PYTHONPATH=src .venv/bin/python scripts/teach_sft.py select
    # 2. the 7B on them (model calls: one model job at a time; resumable, a line per sample in runs.jsonl)
    PYTHONPATH=src .venv/bin/python scripts/teach_sft.py run [--max-hours 8] [--limit N]
    # 3. scripts/build_sft.py reads data/sft/teacher/runs.jsonl and adds the passed plans as targets
    PYTHONPATH=src .venv/bin/python scripts/teach_sft.py summary

A task is tried at temperature 0 first (what production does); when it fails, up to --retries more samples at
--temperature (seeded) and the first that passes is kept. Every call of the planner in a passing run is recorded: the
first plan of a turn and its replans (after an observation, and after a failed step: real recovery), each with the
plan the planner returned (after VoxOS's own repairs: an "invalid" or "leaves out part" re-ask folded in), the messages
as sent (k=3 long prompt) and the same call's user message without the examples block, so build_sft can re-render it
into the compact prompt's input. Nothing under ~/.voxos/locked is read (build_sft._safe on every file).
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import build_sft  # noqa: E402
from voxos.agent.ollama import OllamaPlanner, compact_system_prompt  # noqa: E402
from voxos.eval.benchmark import Task, run, sim_agent_factory  # noqa: E402

TEACHER = ROOT / "data" / "sft" / "teacher"
MODEL = "qwen2.5:7b"
DONE_MARK = "model marked the plan done"


def _sig(tool: str, args: dict | None) -> str:
    return tool + json.dumps(args or {}, sort_keys=True, ensure_ascii=False)


def plan_target(plan) -> dict:
    """A Plan as the student's answer: {"actions": [{"tool", "args"}], "done"} (schema-why: no "why"). The "done"
    step _run appends for a plan marked done is the flag, not a step."""
    if plan is None:
        return {"actions": [], "done": True}
    acts, done = [], False
    for a in plan.actions:
        if a.tool == "done":
            done = True
            if a.why == DONE_MARK and not (a.args or {}).get("summary"):
                continue
        acts.append({"tool": a.tool, "args": dict(a.args or {})})
    return {"actions": acts, "done": done}


class Recorder(OllamaPlanner):
    """VoxOS's production Ollama planner, recording each plan / replan call with what it returned."""

    def __init__(self, model: str = MODEL, k: int = 3, output_format: str = "schema", timeout: float = 45.0):
        from voxos.agent.examples import ExampleLibrary
        super().__init__(model=model, examples=ExampleLibrary.load() if k > 0 else None, n_examples=k,
                         output_format=output_format, timeout=timeout)
        self.records: list[dict] = []
        self.sampling: dict | None = None      # {"temperature": t, "seed": s} for a retry sample
        self.turn = 0
        self._sent: list[list[dict]] = []

    def start_task(self) -> None:        # (not "reset": the agent calls a planner's reset() every turn)
        self.records, self.turn, self._sent = [], 0, []

    def _post_within(self, url, body, deadline):
        if self.sampling and isinstance(body.get("options"), dict):
            body = dict(body, options={**body["options"], **self.sampling})
        return super()._post_within(url, body, deadline)

    def _chat(self, messages):
        self._sent.append([dict(m) for m in messages])
        return super()._chat(messages)

    def _record(self, why: str, plain_user: str, plan, n_sent: int, t0: float, n_calls: int,
                history=None) -> None:
        sent = self._sent[n_sent:]
        if not sent:
            return
        first = sent[0][:2]
        target = plan_target(plan)
        ran = {_sig(s.action.tool, s.action.args) for s in (history or []) if s.ok and not s.skipped}
        self.records.append({
            "repeats": any(_sig(x["tool"], x["args"]) in ran for x in target["actions"]
                           if x["tool"] not in ("read_ui", "look", "list_apps", "wait", "say", "done")),
            "why": why, "turn": self.turn, "messages_sent": first, "user_plain": plain_user,
            "system_long": build_sft_system_long(self), "system_compact": compact_system_prompt(self._tools, True),
            "raw": self.last_raw, "target": target, "calls": self.n_calls - n_calls,
            "reasks": [c["why"] for c in self.calls[-(self.n_calls - n_calls):]] if self.n_calls > n_calls else [],
            "recovery": why == "replan" and "-> FAILED" in first[1]["content"],
            "ms": round((time.perf_counter() - t0) * 1000)})

    def plan(self, utterance, router, context, tools):
        plain = self.plan_message(utterance, router, context, examples=False)
        n, c, t0 = len(self._sent), self.n_calls, time.perf_counter()
        p = super().plan(utterance, router, context, tools)
        self._record("plan", plain, p, n, t0, c)
        return p

    def replan(self, utterance, history, context, tools):
        n, c, t0 = len(self._sent), self.n_calls, time.perf_counter()
        p = super().replan(utterance, history, context, tools)
        sent = self._sent[n:]
        self._record("replan", sent[0][1]["content"] if sent else "", p, n, t0, c, history)
        return p


def build_sft_system_long(p: OllamaPlanner) -> str:
    """The default long system prompt for this call's tools with no "why" per step (the k=0 long variant)."""
    from voxos.agent.ollama import system_prompt
    return system_prompt(p._tools, no_why=True)


# -- 1. selection -----------------------------------------------------------------------------------------------------

def select(a) -> int:
    t0 = time.time()
    files = build_sft.dev_files()
    base = build_sft.load_base(files)
    kinds = list(build_sft.VARIANTS)
    variants = build_sft.make_variants(base, a.build_variants, a.seed, kinds)
    print(f"{len(base)} dev tasks from {len(files)} files, {len(variants)} variants: rules / plan_examples run ...",
          flush=True)
    runner = build_sft.Runner("schema-why", 0)
    runner.run(base + variants, lambda s: print(s, flush=True))
    hard = [it for it in base if not runner.passed.get(it.task["id"])]
    hard_ids = {it.base for it in hard}
    by_base = defaultdict(list)
    for v in variants:
        if v.base in hard_ids and not runner.passed.get(v.task["id"]):
            by_base[v.base].append(v)
    picked = []
    for b in sorted(by_base):
        vs = by_base[b]
        rng = random.Random(f"{a.seed}:{b}:pick")
        rng.shuffle(vs)
        seen_kinds, out = set(), []
        for v in vs:                                  # distinct kinds first
            if v.source not in seen_kinds and len(out) < a.variants:
                out.append(v)
                seen_kinds.add(v.source)
        picked += out
    TEACHER.mkdir(parents=True, exist_ok=True)
    path = a.out or TEACHER / "hard_tasks.jsonl"
    with open(path, "w", encoding="utf-8") as f:
        for it in hard + picked:
            f.write(json.dumps({"id": it.task["id"], "source": it.source, "base": it.base,
                                "kind": "base" if it in hard else "variant", "task": it.task},
                               ensure_ascii=False) + "\n")
    print(f"hard: {len(hard)} of {len(base)} dev tasks, {len(picked)} of their variants -> {path} "
          f"({time.time() - t0:.0f} s)")
    print("  hard by file:", dict(Counter(it.source for it in hard).most_common()))
    return 0


# -- 2. the 7B run ----------------------------------------------------------------------------------------------------

def load_done(path: Path) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = defaultdict(list)
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    d = json.loads(line)
                except ValueError:
                    continue        # a line cut off by a stop: that sample runs again
                out[d["id"]].append(d)
    return out


def unload(model: str = MODEL) -> None:
    import httpx
    try:
        httpx.post("http://localhost:11434/api/generate", json={"model": model, "keep_alive": 0}, timeout=30)
    except Exception:
        pass


def run_teacher(a) -> int:
    hard = [json.loads(x) for x in Path(a.tasks).read_text(encoding="utf-8").splitlines() if x.strip()]
    hard.sort(key=lambda d: (d["kind"] != "base", d["id"]))      # every dev task before any variant
    if a.limit:
        hard = hard[:a.limit]
    out = Path(a.runs)
    out.parent.mkdir(parents=True, exist_ok=True)
    done = load_done(out)
    rec = Recorder(model=a.model, k=a.examples, output_format=a.format, timeout=a.timeout)
    if not rec.available():
        print(f"{a.model} isn't available in Ollama on localhost:11434", file=sys.stderr)
        return 2
    from voxos import cli
    router = cli.make_router()
    factory = sim_agent_factory(planner="auto", planners={"ollama": rec}, router=router)

    def fac(task: Task):
        agent, backend = factory(task)
        if hasattr(agent.registry, "sleep"):
            agent.registry.sleep = lambda s: None
        rec.start_task()
        handle = agent.handle

        def counted(text, *x, **kw):
            rec.turn += 1
            return handle(text, *x, **kw)
        agent.handle = counted
        return agent, backend

    t_start = time.time()
    n_run = n_pass = 0
    try:
        # sample 0 (temperature 0, what production does) over every task first, dev tasks before variants; then the
        # retries of the ones that failed: a stop part-way leaves the widest coverage
        for s in range(1 + a.retries):
            for i, d in enumerate(hard):
                prev = done.get(d["id"], [])
                if any(p["passed"] for p in prev) or any(p["sample"] == s for p in prev):
                    continue
                if s > 0 and not prev:
                    continue            # its sample 0 hasn't run (--limit / a stop)
                if s > 0 and not a.retry_no_calls and all(p["model_calls"] == 0 for p in prev):
                    continue            # the model was never asked (rules / the loop): sampling changes nothing
                if a.max_hours and time.time() - t_start > a.max_hours * 3600:
                    print(f"stopping: --max-hours {a.max_hours} reached", flush=True)
                    return 0
                rec.sampling = None if s == 0 else {"temperature": a.temperature, "seed": 1000 + s}
                box: dict = {}
                t0 = time.time()
                run(fac, [Task.from_dict(d["task"])], lambda task, r: box.update(r=r))
                r = box.get("r") or {"passed": False, "error": "no result", "turns": []}
                calls = [c for t in r.get("turns", []) for c in t.get("llm_calls") or []]
                line = {"id": d["id"], "base": d["base"], "source": d["source"], "kind": d["kind"], "sample": s,
                        "temperature": 0 if s == 0 else a.temperature, "passed": bool(r["passed"]),
                        "error": r.get("error"), "failed_checks": (r.get("failed_checks") or [])[:4],
                        "model_calls": len(calls), "wall_s": round(time.time() - t0, 1),
                        "turn_ms": [t.get("latency_ms") for t in r.get("turns", [])],
                        "sources": [t.get("sources") for t in r.get("turns", [])],
                        "records": rec.records if r["passed"] else [], "task": d["task"]}
                with open(out, "a", encoding="utf-8") as f:
                    f.write(json.dumps(line, ensure_ascii=False) + "\n")
                done[d["id"]].append(line)
                n_run += 1
                n_pass += line["passed"]
                print(f"[s{s} {i + 1}/{len(hard)}] {'PASS' if line['passed'] else 'fail'} {d['id']} "
                      f"({line['model_calls']} calls, {line['wall_s']} s; {n_pass}/{n_run} this run, "
                      f"{(time.time() - t_start) / 60:.0f} min)", flush=True)
    finally:
        unload(a.model)
    return 0


# -- 3. summary -------------------------------------------------------------------------------------------------------

def summary(a) -> dict:
    done = load_done(Path(a.runs))
    tried = Counter()
    solved = Counter()
    by_sample = Counter()
    recs = Counter()
    for tid, lines in done.items():
        kind = lines[0]["kind"]
        tried[kind] += 1
        win = next((x for x in lines if x["passed"]), None)
        if win:
            solved[kind] += 1
            by_sample[f"sample {win['sample']}"] += 1
            for r in win["records"]:
                recs["recovery replan" if r["recovery"] else r["why"]] += 1
    out = {"tried": dict(tried), "solved": dict(solved), "solved_by_sample": dict(by_sample),
           "records": dict(recs)}
    print(json.dumps(out, indent=1))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("select")
    s.add_argument("--variants", type=int, default=2, help="synthetic variants kept per hard task (distinct kinds)")
    s.add_argument("--build-variants", type=int, default=2, help="as build_sft --variants")
    s.add_argument("--seed", type=int, default=13)
    s.add_argument("--out", type=Path, default=None)
    r = sub.add_parser("run")
    r.add_argument("--tasks", type=Path, default=TEACHER / "hard_tasks.jsonl")
    r.add_argument("--runs", type=Path, default=TEACHER / "runs.jsonl")
    r.add_argument("--model", default=MODEL)
    r.add_argument("--format", default="schema")
    r.add_argument("--examples", type=int, default=3)
    r.add_argument("--timeout", type=float, default=45.0)
    r.add_argument("--retries", type=int, default=2, help="more samples at --temperature when a task fails")
    r.add_argument("--temperature", type=float, default=0.7)
    r.add_argument("--retry-no-calls", action="store_true",
                   help="also resample a failed task the model was never asked about")
    r.add_argument("--limit", type=int, default=0)
    r.add_argument("--max-hours", type=float, default=0)
    m = sub.add_parser("summary")
    m.add_argument("--runs", type=Path, default=TEACHER / "runs.jsonl")
    a = ap.parse_args(argv)
    if a.cmd == "select":
        return select(a)
    if a.cmd == "run":
        if a.model != MODEL:
            print(f"note: teacher model {a.model} (the production teacher is {MODEL})", file=sys.stderr)
        return run_teacher(a)
    summary(a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
