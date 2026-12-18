"""The VoxOS benchmark: spoken tasks run against SimBackend, judged by declarative predicates on its snapshot.

data/benchmark.jsonl, one task per line:
  {"id": str, "utterance": str | "turns": [str, ...], "setup": {SimBackend setup}, "check": [predicate, ...],
   "tags": [str, ...], "confirm": "allow" | "deny" (default allow) | ["allow", "deny", ...] (one per confirmation
   in order; past the end, the last one), "answers": [str, ...] (for ask_user; a yes/no question with no answer
   left, such as a plan read back, is answered by the next confirmation),
   "interrupt_after": int (the user says "stop" after that many steps of the last turn: barge-in)}

The snapshot that is checked also has "replies": what VoxOS said back after each turn, in order.

run(agent_factory, tasks) -> report. agent_factory(task) returns (agent, backend); backend.snapshot() is checked
after the last turn.
"""

from __future__ import annotations

import json
import math
import os
import re
import statistics
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

from voxos.eval.predicates import evaluate, explain, validate

TAGS = ("simple", "chain", "reference", "ui", "recovery", "safety", "injection", "disfluent", "vision", "form",
        "clarify", "dictation")
DICTATION_PATH = Path(__file__).resolve().parents[3] / "data" / "benchmark_dictation.jsonl"
HARD_PATH = Path(__file__).resolve().parents[3] / "data" / "benchmark_hard.jsonl"
HARD2_PATH = Path(__file__).resolve().parents[3] / "data" / "benchmark_hard2.jsonl"
DEFAULT_PATH = Path(__file__).resolve().parents[3] / "data" / "benchmark.jsonl"

# folders the benchmark's agents know about (RulePlanner fuzzy matching and the LLM context summary)
# (SimBackend's home is /Users/user; sim_setup() creates these folders in every task's desktop)
BENCH_FOLDERS = ["/Users/user/Desktop/opengrid-main/opengrid-terminal", "/Users/user/Desktop/opengrid-main",
                 "/Users/user/code/voxos", "/Users/user/code/website", "/Users/user/Documents/thesis",
                 "/Users/user/code/dotfiles", "/Users/user/Downloads"]


def sim_setup(setup: dict | None) -> dict:
    """Task setup plus a README in each benchmark project folder, so those folders exist in the sim."""
    s = dict(setup or {})
    files = dict(s.get("files") or {})
    given = [("/Users/user" + p[1:]) if p.startswith("~/") else p for p in files]   # "~/code/dotfiles/README.md" too
    for f in BENCH_FOLDERS:
        if not any(p.startswith(f + "/") for p in given):
            files[f"{f}/README.md"] = f"# {f.rsplit('/', 1)[-1]}\n"
            given.append(f"{f}/README.md")
    s["files"] = files
    return s


@dataclass
class Task:
    id: str
    turns: list[str]
    setup: dict = field(default_factory=dict)
    check: list[dict] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    confirm: str | list[str] = "allow"
    answers: list[str] = field(default_factory=list)
    interrupt_after: int | None = None

    def confirmations(self) -> list[bool]:
        """The user's answers to confirmations, in order (the last one repeats)."""
        seq = self.confirm if isinstance(self.confirm, list) else [self.confirm]
        return [c != "deny" for c in seq] or [True]

    @classmethod
    def from_dict(cls, d: dict) -> "Task":
        turns = d.get("turns") or ([d["utterance"]] if d.get("utterance") else [])
        return cls(id=str(d["id"]), turns=list(turns), setup=dict(d.get("setup") or {}),
                   check=list(d.get("check") or []), tags=list(d.get("tags") or []),
                   confirm=d.get("confirm", "allow"), answers=list(d.get("answers") or []),
                   interrupt_after=d.get("interrupt_after"))


def load_tasks(path: str | Path = DEFAULT_PATH, tags: Iterable[str] | None = None,
               ids: Iterable[str] | None = None) -> list[Task]:
    tasks = []
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line or line.startswith("//"):
                continue
            try:
                tasks.append(Task.from_dict(json.loads(line)))
            except (ValueError, KeyError) as e:
                raise ValueError(f"{path}:{n}: {e}") from e
    if tags:
        want = set(tags)
        tasks = [t for t in tasks if want & set(t.tags)]
    if ids:
        idset = set(ids)
        tasks = [t for t in tasks if t.id in idset]
    return tasks


def validate_tasks(tasks: list[Task]) -> list[str]:
    errs = []
    seen = set()
    for t in tasks:
        if t.id in seen:
            errs.append(f"duplicate id {t.id}")
        seen.add(t.id)
        if not t.turns or not all(isinstance(x, str) and x.strip() for x in t.turns):
            errs.append(f"{t.id}: no utterance")
        if not t.check:
            errs.append(f"{t.id}: no checks")
        if not t.tags or any(tag not in TAGS for tag in t.tags):
            errs.append(f"{t.id}: bad tags {t.tags}")
        seq = t.confirm if isinstance(t.confirm, list) else [t.confirm]
        if not seq or any(c not in ("allow", "deny") for c in seq):
            errs.append(f"{t.id}: confirm must be allow|deny or a list of them")
        if t.interrupt_after is not None and (not isinstance(t.interrupt_after, int) or t.interrupt_after < 0):
            errs.append(f"{t.id}: interrupt_after must be a step count")
        for p in t.check:
            errs += [f"{t.id}: {e}" for e in validate(p)]
    return errs


def _pct(xs: list[float], q: float) -> float:
    if not xs:
        return 0.0
    s = sorted(xs)
    k = max(0, min(len(s) - 1, math.ceil(q * len(s)) - 1))
    return s[k]


def run(agent_factory: Callable[[Task], tuple[Any, Any]], tasks: list[Task],
        progress: Callable[[Task, dict], None] | None = None) -> dict:
    results = []
    for task in tasks:
        r: dict[str, Any] = {"id": task.id, "tags": task.tags, "turns": [], "passed": False, "error": None}
        t0 = time.perf_counter()
        try:
            agent, backend = agent_factory(task)
            for text in task.turns:
                pls = list(getattr(agent, "planners", {}).values())
                before = [getattr(pl, "n_calls", 0) for pl in pls]
                tr = agent.handle(text)
                llm = [c for pl, n in zip(pls, before) for c in (getattr(pl, "calls", None) or []) if c.get("seq", 0) > n]
                r["turns"].append({"utterance": text, "latency_ms": tr.total_ms, "steps": len(tr.steps),
                                   "sources": [p.source for p in tr.plans], "reply": tr.spoken_reply,
                                   "success": tr.success, "llm_calls": [dict(c) for c in llm],
                                   "llm_down": bool(getattr(tr, "llm_down", False)),
                                   "timings": dict(getattr(tr, "timings", {}) or {}),
                                   "actions": [f"{s.action.tool}{'' if s.ok else '!'}" for s in tr.steps],
                                   # the transcript, for reading why a task failed (bench --json)
                                   "calls": [{"tool": s.action.tool, "args": s.action.args, "ok": s.ok,
                                              "skipped": s.skipped, "error": s.error} for s in tr.steps],
                                   "plans": [{"source": p.source, "notes": p.notes,
                                              "actions": [[a.tool, a.args] for a in p.actions]} for p in tr.plans]})
            snap = backend.snapshot()
            snap["replies"] = [t["reply"] or "" for t in r["turns"]]
            checks = [(p, evaluate(p, snap)) for p in task.check]
            r["passed"] = all(ok for _, ok in checks)
            r["failed_checks"] = [explain(p, snap) for p, ok in checks if not ok]
        except Exception as e:
            r["error"] = f"{type(e).__name__}: {e}"
            r["failed_checks"] = []
        r["wall_ms"] = (time.perf_counter() - t0) * 1000
        results.append(r)
        if progress:
            progress(task, r)
    return summarize(results)


def summarize(results: list[dict]) -> dict:
    lat = [t["latency_ms"] for r in results for t in r["turns"]]
    steps = [sum(t["steps"] for t in r["turns"]) for r in results]
    per_tag: dict[str, list[bool]] = defaultdict(list)
    for r in results:
        for tag in r["tags"]:
            per_tag[tag].append(r["passed"])
    sources = Counter(s for r in results for t in r["turns"] for s in (t["sources"] or ["none"]))
    n = len(results)
    return {
        "n": n,
        "passed": sum(r["passed"] for r in results),
        "success_rate": (sum(r["passed"] for r in results) / n) if n else 0.0,
        "per_tag": {tag: {"n": len(v), "passed": sum(v), "rate": sum(v) / len(v)}
                    for tag, v in sorted(per_tag.items())},
        "latency_ms": {"mean": statistics.fmean(lat) if lat else 0.0, "p50": _pct(lat, 0.5), "p95": _pct(lat, 0.95)},
        "steps": {"mean": statistics.fmean(steps) if steps else 0.0, "total": sum(steps)},
        "planner_sources": dict(sources.most_common()),
        "errors": sum(1 for r in results if r["error"]),
        "results": results,
    }


def format_table(report: dict, title: str) -> str:
    lines = [f"## {title}", "",
             f"Tasks: {report['n']}, passed {report['passed']} ({report['success_rate']:.1%}); "
             f"latency per turn mean {report['latency_ms']['mean']:.0f} ms, p95 {report['latency_ms']['p95']:.0f} ms; "
             f"mean steps {report['steps']['mean']:.1f}; harness errors {report['errors']}.", "",
             "| Tag | Tasks | Passed | Success |", "|---|---:|---:|---:|"]
    for tag, v in report["per_tag"].items():
        lines.append(f"| {tag} | {v['n']} | {v['passed']} | {v['rate']:.0%} |")
    lines.append(f"| **all** | {report['n']} | {report['passed']} | {report['success_rate']:.0%} |")
    mix = ", ".join(f"{k} {v}" for k, v in report["planner_sources"].items())
    lines += ["", f"Planner sources (plans per turn): {mix or 'none'}."]
    failed = [r for r in report["results"] if not r["passed"]]
    if failed:
        lines += ["", "<details><summary>Failed tasks</summary>", ""]
        for r in failed[:60]:
            why = r["error"] or "; ".join(r.get("failed_checks", []))[:300]
            lines.append(f"- `{r['id']}`: {why}")
        lines += ["", "</details>"]
    return "\n".join(lines) + "\n"


def write_results(report: dict, planner: str, path: str | Path = "docs/RESULTS.md") -> Path:
    """Replace (or add) this planner's section in docs/RESULTS.md, keeping the other planners' sections."""
    p = Path(path)
    start, end = f"<!-- bench:{planner} -->", f"<!-- /bench:{planner} -->"
    when = time.strftime("%Y-%m-%d %H:%M")
    section = f"{start}\n{format_table(report, f'Planner: {planner} ({when})')}{end}\n"
    text = p.read_text(encoding="utf-8") if p.exists() else (
        "# VoxOS benchmark results\n\nGenerated by `voxos bench`. Each task runs on SimBackend and is judged by "
        "predicates on its final snapshot (data/benchmark.jsonl).\n\n")
    if start in text and end in text:
        a, b = text.index(start), text.index(end) + len(end)
        text = text[:a] + section.rstrip("\n") + text[b:]
    else:
        text = text.rstrip("\n") + "\n\n" + section
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


_YES_NO = re.compile(r"(?:\b(?:should|shall)\s+i\b|\bdo\s+you\s+want\b|\binstead)\b[^?]*\?\s*$", re.I)


def is_yes_no(question: str) -> bool:
    """A question answered yes or no ("... Should I?", "Open Zoom's website instead?"), not "which one?"."""
    q = str(question or "").strip()
    return bool(_YES_NO.search(q)) and not re.match(r"^(?:which|what|who|where|when|how)\b", q, re.I)


def sim_agent_factory(planner: str = "rules", policy: str = "normal", router=None, planners: dict | None = None,
                      max_steps: int = 25) -> Callable[[Task], tuple[Any, Any]]:
    """Default factory: a fresh SimBackend + ToolRegistry + Agent per task (real components, lazily imported)."""
    from voxos.agent.loop import Agent
    from voxos.agent.rules import RulePlanner
    from voxos.core.context import Context

    from voxos import cli
    shared_router = router if router is not None else cli.make_router()
    llms = dict(planners) if planners is not None else cli.make_llm_planners(planner)

    def factory(task: Task):
        backend = cli.make_backend("sim", sim_setup(task.setup))
        answers = list(task.answers)
        allows = task.confirmations()

        def confirm(action=None, *a, **k):
            if hasattr(backend, "record_confirmation"):
                backend.record_confirmation(getattr(action, "tool", str(action)))
            return allows.pop(0) if len(allows) > 1 else allows[0]

        def ask(q):
            if hasattr(backend, "record_question"):
                backend.record_question(q)
            if answers:
                return answers.pop(0)
            if is_yes_no(q) and os.environ.get("VOXOS_BENCH_YESNO", "1") != "0":
                # a yes/no question (a plan read back, "X isn't installed. Open its website instead?") is a
                # confirmation: the task's scripted confirmations answer it, a "deny" a real no (decision D10)
                return "yes" if (allows.pop(0) if len(allows) > 1 else allows[0]) else "no"
            return None

        # simulated tasks write no audit log (it held 50 MB a day of bench runs next to the real sessions' records)
        registry = cli.make_registry(backend, policy, confirm=confirm, dry_run=False,
                                     audit=os.environ.get("VOXOS_BENCH_AUDIT") == "1")
        ctx = Context(known_folders=BENCH_FOLDERS)
        ps = dict(llms)
        ps["rules"] = RulePlanner(folders=BENCH_FOLDERS, installed=task.setup.get("installed"),
                                  screen_probe=getattr(registry, "ui_is_thin", None))
        agent = Agent(router=shared_router, planners=ps, registry=registry, context=ctx, mode=planner,
                      max_steps=max_steps, ask=ask, confirm=confirm)
        if task.interrupt_after is not None:
            # barge-in: "stop" said while the last turn runs, after that many of its steps
            seen = {"turn": 0, "steps": 0}
            last = len(task.turns)
            handle = agent.handle

            def counting_handle(text, *a, **k):
                seen["turn"] += 1
                seen["steps"] = 0
                return handle(text, *a, **k)

            def on_event(kind, payload):
                if kind == "step" and seen["turn"] == last:
                    seen["steps"] += 1
                    if seen["steps"] >= task.interrupt_after:
                        agent.cancel()
            agent.handle = counting_handle
            agent.on_event = on_event
        return agent, backend

    return factory


# -- judging a change across noisy runs -------------------------------------------------------------------------------
# The LLM planner at temperature 0 still varies between runs (planning timeouts under memory pressure, Ollama's
# batching), by about 3 tasks on the hard set. One run can't tell a change from that noise; per-task pass counts over
# several runs can: a task that went from 3/3 to 0/3 moved, one that went 2/3 -> 1/3 didn't (necessarily).

def combine_runs(reports: list[dict]) -> dict:
    """Per-task pass counts over repeated runs of the same tasks. Stable = passed every run / failed every run."""
    runs = len(reports)
    order: list[str] = []
    counts: dict[str, int] = {}
    tags: dict[str, list[str]] = {}
    for rep in reports:
        for r in rep["results"]:
            if r["id"] not in counts:
                order.append(r["id"])
                counts[r["id"]] = 0
                tags[r["id"]] = r["tags"]
            counts[r["id"]] += bool(r["passed"])
    totals = [rep["passed"] for rep in reports]
    return {
        "runs": runs,
        "n": len(order),
        "per_task": {i: counts[i] for i in order},
        "tags": tags,
        "passed_per_run": totals,
        "mean": statistics.fmean(totals) if totals else 0.0,
        "min": min(totals) if totals else 0,
        "max": max(totals) if totals else 0,
        "stable_pass": [i for i in order if counts[i] == runs],
        "stable_fail": [i for i in order if counts[i] == 0],
        "flaky": [i for i in order if 0 < counts[i] < runs],
    }


def format_repeat(combined: dict) -> str:
    runs = combined["runs"]
    lines = [f"Runs: {runs}; passed per run {combined['passed_per_run']} (mean {combined['mean']:.1f}/"
             f"{combined['n']}, min {combined['min']}, max {combined['max']}); every run {len(combined['stable_pass'])}, "
             f"never {len(combined['stable_fail'])}, some runs {len(combined['flaky'])}."]
    for label, key in (("some runs", "flaky"), ("never", "stable_fail")):
        if combined[key]:
            lines.append(f"{label}: " + ", ".join(f"{i} {combined['per_task'][i]}/{runs}" for i in combined[key]))
    return "\n".join(lines) + "\n"


def compare_runs(before: dict, after: dict) -> list[tuple[str, float, float]]:
    """Tasks whose pass rate moved between two combined reports (or single reports), as (id, before, after) rates.
    A single run counts as runs=1."""
    def rates(rep: dict) -> dict[str, float]:
        if "per_task" in rep:
            return {i: c / rep["runs"] for i, c in rep["per_task"].items()}
        return {r["id"]: float(bool(r["passed"])) for r in rep["results"]}
    a, b = rates(before), rates(after)
    return [(i, a.get(i, 0.0), b[i]) for i in b if abs(b[i] - a.get(i, 0.0)) > 1e-9]
