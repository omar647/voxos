"""Evaluate a planner model on the SFT valid split: exact-plan rate (one call per example, the recorded messages) and
executed-pass rate (the valid tasks run on SimBackend with that model as VoxOS's planner, judged by the bench checks).

    # a model in Ollama (local or remote), e.g. a fine-tune imported with `ollama create voxos-planner -f Modelfile`
    PYTHONPATH=src .venv/bin/python scripts/eval_sft.py --model voxos-planner --endpoint http://localhost:11434
    # any OpenAI-compatible server (llama.cpp server, vLLM, mlx_lm.server, LM Studio)
    PYTHONPATH=src .venv/bin/python scripts/eval_sft.py --api openai --endpoint http://192.168.1.20:8080 --model qwen
    # options: --limit N, --no-exec / --no-exact, --sources benchmark (only real benchmark tasks, not synthetic),
    #          --mode auto (rules first, the model when the router isn't sure; default ollama: every plan by the model)
    #          --split data/sft/k3/valid.jsonl --examples 3 --prompt default (the retrieved-examples variant),
    #          --json report.json
    # the candidate against the 7B baseline (production: schema, k=3, default prompt) on the hard valid tasks only
    # (data/sft/valid_hard_tasks.jsonl: the rules can't pass them), both as VoxOS's planner in auto mode
    PYTHONPATH=src .venv/bin/python scripts/eval_sft.py --model voxos-planner --compare

The prompt, output format and parsing are VoxOS's own (agent/ollama.py OllamaPlanner): for --api ollama the planner
itself is used with --endpoint as its host; for --api openai only its HTTP call is swapped for /v1/chat/completions.
The same model through VoxOS's normal bench path (Ollama on localhost:11434, no code change):

    VOXOS_OLLAMA_MODEL=voxos-planner VOXOS_PROMPT=compact VOXOS_PLAN_EXAMPLES=0 VOXOS_OLLAMA_FORMAT=schema-why \\
        ./voxos bench --planner ollama --file data/sft/valid_tasks.jsonl --no-write

Model calls are made here: don't run it while another model job (score_locked, an auto bench) is using Ollama.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import httpx  # noqa: E402

from voxos.agent.ollama import OllamaPlanner, parse_plan, plan_schema  # noqa: E402
from voxos.agent.prompting import PlannerError  # noqa: E402
from voxos.eval.benchmark import Task, load_tasks, run, sim_agent_factory  # noqa: E402

SFT = ROOT / "data" / "sft"


class OpenAIPlanner(OllamaPlanner):
    """VoxOS's Ollama planner with its model call sent to an OpenAI-compatible /v1/chat/completions instead."""
    name = "ollama"

    def __init__(self, *a, json_schema: bool = False, max_tokens: int = 768, **kw):
        super().__init__(*a, **kw)
        self.json_schema = json_schema
        self.max_tokens = max_tokens

    def available(self) -> bool:
        return True

    def _chat(self, messages: list[dict]) -> str:
        body: dict = {"model": self.model, "messages": messages, "temperature": 0, "max_tokens": self.max_tokens,
                      "stream": False}
        if self.json_schema:
            schema = plan_schema(self._tools, self.output_format.removesuffix("-why").removesuffix("+why"),
                                 self.max_actions, no_why=self.output_format.endswith("-why"))
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "plan", "schema": schema}}
        t0 = time.perf_counter()
        r = self._post_within(f"{self.host}/v1/chat/completions", body, self.timeout + 15)
        if r.status_code != 200:
            raise PlannerError(f"HTTP {r.status_code}: {r.text[:200]}")
        try:
            data = r.json()
            content = data["choices"][0]["message"]["content"] or ""
        except (ValueError, KeyError, IndexError, TypeError) as e:
            raise PlannerError(f"unexpected response: {r.text[:200]}") from e
        self.last_raw = content
        self.n_calls += 1
        del self.calls[:-100]
        usage = data.get("usage") or {}
        self.calls.append({"seq": self.n_calls, "why": self._why, "prompt_tokens": usage.get("prompt_tokens"),
                           "out_tokens": usage.get("completion_tokens"),
                           "total_ms": (time.perf_counter() - t0) * 1000})
        return content


def make_planner(api: str, endpoint: str, model: str, output_format: str, examples: int, timeout: float,
                 json_schema: bool = False, client: httpx.Client | None = None,
                 prompt: str = "compact") -> OllamaPlanner:
    lib = None
    if examples > 0:
        from voxos.agent.examples import ExampleLibrary
        lib = ExampleLibrary.load()
    kw = dict(model=model, host=endpoint, timeout=timeout, output_format=output_format, examples=lib,
              n_examples=examples, client=client, prompt=prompt)
    if api == "openai":
        return OpenAIPlanner(json_schema=json_schema, **kw)
    return OllamaPlanner(**kw)


def canon(text: str) -> tuple | None:
    """A plan as compared: (tool, args) per action (no "why"), and done. None when it doesn't parse."""
    try:
        actions, done, errors = parse_plan(text)
    except (PlannerError, Exception):
        return None
    if errors:
        return None
    acts = tuple((a.tool, json.dumps(a.args, sort_keys=True, ensure_ascii=False)) for a in actions)
    return acts, bool(done)


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def exact_eval(planner: OllamaPlanner, split: Path, limit: int = 0, sources: list[str] | None = None,
               progress=None) -> dict:
    rows = read_jsonl(split)
    meta_p = split.with_name(split.stem + "_meta.jsonl")
    metas = read_jsonl(meta_p) if meta_p.exists() else [{} for _ in rows]
    pairs = [(r, m) for r, m in zip(rows, metas) if not sources or _src(m.get("source", "")) in sources]
    if limit:
        pairs = pairs[:limit]
    planner._tools = None
    n = exact = tools_ok = parsed = 0
    by_src: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    misses = []
    t0 = time.perf_counter()
    for r, m in pairs:
        msgs = r["messages"]
        want = canon(msgs[-1]["content"])
        planner._why = m.get("call", "plan")
        try:
            got_raw = planner._chat([dict(x) for x in msgs[:-1]])
        except Exception as e:
            got_raw = f"<error {e}>"
        got = canon(got_raw)
        n += 1
        parsed += got is not None
        ok = got is not None and got == want
        exact += ok
        tools_ok += got is not None and want is not None and [a[0] for a in got[0]] == [a[0] for a in want[0]]
        s = by_src[_src(m.get("source", ""))]
        s[0] += 1
        s[1] += ok
        if not ok and len(misses) < 40:
            misses.append({"task": m.get("task"), "want": msgs[-1]["content"], "got": got_raw[:400]})
        if progress:
            progress(n, len(pairs), ok)
    secs = time.perf_counter() - t0
    return {"n": n, "exact": exact, "exact_rate": exact / n if n else 0.0, "tools_rate": tools_ok / n if n else 0.0,
            "parse_rate": parsed / n if n else 0.0, "sec_per_call": secs / n if n else 0.0,
            "by_source": {k: {"n": v[0], "exact": v[1]} for k, v in sorted(by_src.items())}, "misses": misses}


def _src(s: str) -> str:
    return "benchmark" if s.startswith("benchmark") else s.split(":")[0] if s else "?"


def exec_eval(planner: OllamaPlanner, tasks_path: Path, mode: str = "ollama", limit: int = 0,
              sources: list[str] | None = None, progress=None) -> dict:
    raw = read_jsonl(tasks_path)
    if sources:
        raw = [d for d in raw if _src(d.get("source", "")) in sources]
    if limit:
        raw = raw[:limit]
    src = {d["id"]: _src(d.get("source", "")) for d in raw}
    tasks = [Task.from_dict(d) for d in raw]
    factory = sim_agent_factory(planner=mode, planners={"ollama": planner})
    rep = run(factory, tasks, progress)
    by: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for r in rep["results"]:
        b = by[src.get(r["id"], "?")]
        b[0] += 1
        b[1] += bool(r["passed"])
    calls = [c for r in rep["results"] for t in r["turns"] for c in t.get("llm_calls") or []]
    call_ms = [float(c.get("total_ms") or 0) for c in calls]
    model_turns = [t["latency_ms"] for r in rep["results"] for t in r["turns"] if t.get("llm_calls")]
    return {"n": rep["n"], "passed": rep["passed"], "pass_rate": rep["success_rate"], "per_tag": rep["per_tag"],
            "by_source": {k: {"n": v[0], "passed": v[1]} for k, v in sorted(by.items())},
            "model_calls": len(calls), "turn_latency_ms": rep["latency_ms"],
            "model_turn_latency_ms": _dist(model_turns), "call_ms": _dist(call_ms),
            "out_tokens_per_call": round(sum(c.get("out_tokens") or 0 for c in calls) / len(calls), 1) if calls else 0,
            "prompt_tokens_per_call": round(sum(c.get("prompt_tokens") or 0 for c in calls) / len(calls), 1)
            if calls else 0,
            "results": {r["id"]: bool(r["passed"]) for r in rep["results"]},
            "failed": [r["id"] for r in rep["results"] if not r["passed"]][:200]}


def _dist(xs: list[float]) -> dict:
    if not xs:
        return {"n": 0, "mean": 0.0, "p50": 0.0, "p95": 0.0}
    s = sorted(xs)
    pick = lambda q: s[min(len(s) - 1, int(round(q * (len(s) - 1))))]  # noqa: E731
    return {"n": len(s), "mean": round(sum(s) / len(s), 1), "p50": round(pick(.5), 1), "p95": round(pick(.95), 1)}


BASELINE = {"model": "qwen2.5:7b", "format": "schema", "examples": 3, "prompt": "default"}   # production (D13)


def unload(endpoint: str, model: str) -> None:
    try:
        httpx.post(f"{endpoint}/api/generate", json={"model": model, "keep_alive": 0}, timeout=30)
    except Exception:
        pass


def compare(cand: OllamaPlanner, tasks: Path, baseline_json: Path | None, endpoint: str, limit: int = 0,
            unload_after: bool = True, progress=None) -> dict:
    """The candidate against the 7B baseline (VoxOS's production planner config) on the hard valid tasks (the rules
    can't pass them), both as VoxOS's planner in auto mode on SimBackend: executed-pass rate and latency. One model
    at a time: the candidate runs (and is unloaded), then the baseline, unless --baseline-json has its results."""
    out: dict = {"tasks": str(tasks)}
    out["candidate"] = exec_eval(cand, tasks, "auto", limit, None, progress)
    if unload_after and not isinstance(cand, OpenAIPlanner):
        unload(cand.host, cand.model)
    base = None
    if baseline_json is not None and baseline_json.exists():
        saved = json.loads(baseline_json.read_text(encoding="utf-8"))
        base = saved.get("baseline") or saved
        if base.get("tasks_file") not in (None, str(tasks)) or set(base.get("results", {})) != \
                set(out["candidate"]["results"]):
            print("  (the saved baseline was run on other tasks: running it again)", flush=True)
            base = None
    if base is None:
        bp = OllamaPlanner(model=BASELINE["model"], host=endpoint, output_format=BASELINE["format"],
                           n_examples=BASELINE["examples"], prompt=BASELINE["prompt"],
                           examples=__import__("voxos.agent.examples", fromlist=["ExampleLibrary"])
                           .ExampleLibrary.load())
        base = exec_eval(bp, tasks, "auto", limit, None, progress)
        base["tasks_file"] = str(tasks)
        base["config"] = dict(BASELINE)
        if unload_after:
            unload(endpoint, BASELINE["model"])
        if baseline_json is not None:
            baseline_json.write_text(json.dumps({"baseline": base}, indent=1) + "\n", encoding="utf-8")
    out["baseline"] = base
    c, b = out["candidate"]["results"], base["results"]
    out["only_candidate"] = sorted(t for t in c if c[t] and not b.get(t))
    out["only_baseline"] = sorted(t for t in c if b.get(t) and not c[t])
    return out


def print_compare(rep: dict, cand_name: str) -> None:
    rows = [(cand_name, rep["candidate"]), (f"{BASELINE['model']} (production)", rep["baseline"])]
    print(f"hard valid tasks ({rep['tasks']}), auto mode on SimBackend:")
    print(f"  {'planner':32} {'pass':>11} {'turn ms mean/p95':>18} {'model turn ms mean/p95':>24} "
          f"{'call ms mean/p95':>18} {'calls':>6}")
    for name, r in rows:
        print(f"  {name[:32]:32} {r['passed']:>4}/{r['n']:<4} {r['pass_rate']:>4.0%} "
              f"{r['turn_latency_ms']['mean']:>8.0f}/{r['turn_latency_ms']['p95']:<8.0f} "
              f"{r['model_turn_latency_ms']['mean']:>11.0f}/{r['model_turn_latency_ms']['p95']:<11.0f} "
              f"{r['call_ms']['mean']:>8.0f}/{r['call_ms']['p95']:<8.0f} {r['model_calls']:>6}")
    tags = sorted(set(rep["candidate"]["per_tag"]) | set(rep["baseline"]["per_tag"]))
    for t in tags:
        cv = rep["candidate"]["per_tag"].get(t, {})
        bv = rep["baseline"]["per_tag"].get(t, {})
        print(f"    {t:12} candidate {cv.get('passed', 0)}/{cv.get('n', 0)}   baseline {bv.get('passed', 0)}/"
              f"{bv.get('n', 0)}")
    print(f"  only the candidate passed ({len(rep['only_candidate'])}): {', '.join(rep['only_candidate'][:30])}")
    print(f"  only the baseline passed ({len(rep['only_baseline'])}): {', '.join(rep['only_baseline'][:30])}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--model", default="")
    ap.add_argument("--endpoint", default="http://localhost:11434")
    ap.add_argument("--api", choices=("ollama", "openai"), default="ollama")
    ap.add_argument("--format", default="schema-why", help="VOXOS_OLLAMA_FORMAT the data was built with")
    ap.add_argument("--examples", type=int, default=0, help="retrieved examples in the prompt (k; 0 for data/sft)")
    ap.add_argument("--prompt", choices=("compact", "default"), default="compact",
                    help="VOXOS_PROMPT the data was built with: compact (data/sft) or default (data/sft/long, k3)")
    ap.add_argument("--compare", action="store_true",
                    help="the candidate vs the 7B baseline (production config) on the hard valid tasks only "
                         "(--hard-tasks), both in auto mode: executed-pass rate and latency")
    ap.add_argument("--hard-tasks", type=Path, default=SFT / "valid_hard_tasks.jsonl")
    ap.add_argument("--baseline-json", type=Path, default=SFT / "baseline_7b_hard.json",
                    help="--compare: the baseline's saved results (reused when on the same tasks; written after a run)")
    ap.add_argument("--no-unload", action="store_true", help="--compare: leave the models loaded")
    ap.add_argument("--baseline-only", action="store_true",
                    help="only run the 7B baseline on --hard-tasks and write --baseline-json (--model is ignored)")
    ap.add_argument("--split", type=Path, default=SFT / "valid.jsonl")
    ap.add_argument("--tasks", type=Path, default=SFT / "valid_tasks.jsonl")
    ap.add_argument("--mode", choices=("ollama", "auto"), default="ollama")
    ap.add_argument("--sources", nargs="*", default=None, help="benchmark / synthetic / compose")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--no-exact", action="store_true")
    ap.add_argument("--no-exec", action="store_true")
    ap.add_argument("--json-schema", action="store_true", help="openai api: send the plan schema as response_format")
    ap.add_argument("--timeout", type=float, default=60.0)
    ap.add_argument("--json", type=Path, default=None, help="write the full report here")
    a = ap.parse_args(argv)
    if not a.model and not a.baseline_only:
        ap.error("--model is required")
    planner = make_planner(a.api, a.endpoint, a.model, a.format, a.examples, a.timeout, a.json_schema,
                           prompt=a.prompt)
    out: dict = {"model": a.model, "endpoint": a.endpoint, "api": a.api, "format": a.format, "examples": a.examples,
                 "prompt": a.prompt}
    if a.baseline_only:
        def prog4(task, r):
            print(f"  {'pass' if r['passed'] else 'FAIL'} {task.id}", flush=True)
        bp = OllamaPlanner(model=BASELINE["model"], host=a.endpoint, output_format=BASELINE["format"],
                           n_examples=BASELINE["examples"], prompt=BASELINE["prompt"],
                           examples=__import__("voxos.agent.examples", fromlist=["ExampleLibrary"])
                           .ExampleLibrary.load())
        base = exec_eval(bp, a.hard_tasks, "auto", a.limit, None, prog4)
        base["tasks_file"] = str(a.hard_tasks)
        base["config"] = dict(BASELINE)
        if not a.no_unload:
            unload(a.endpoint, BASELINE["model"])
        a.baseline_json.write_text(json.dumps({"baseline": base}, indent=1) + "\n", encoding="utf-8")
        print(f"baseline {BASELINE['model']}: {base['passed']}/{base['n']}; turn {base['turn_latency_ms']['mean']:.0f} / "
              f"{base['turn_latency_ms']['p95']:.0f} ms; {base['model_calls']} calls -> {a.baseline_json}")
        return 0
    if a.compare:
        def prog3(task, r):
            print(f"  {'pass' if r['passed'] else 'FAIL'} {task.id}", flush=True)
        rep = compare(planner, a.hard_tasks, a.baseline_json, a.endpoint if a.api == "ollama" else
                      "http://localhost:11434", a.limit, not a.no_unload, prog3)
        print_compare(rep, f"{a.model} ({a.prompt}, {a.format}, k={a.examples})")
        if a.json:
            a.json.write_text(json.dumps({**out, "compare": rep}, indent=1) + "\n", encoding="utf-8")
        return 0
    if not a.no_exact:
        def prog(i, n, ok):
            if i % 25 == 0 or i == n:
                print(f"  exact {i}/{n}", flush=True)
        ex = exact_eval(planner, a.split, a.limit, a.sources, prog)
        out["exact"] = ex
        print(f"exact plan: {ex['exact']}/{ex['n']} ({ex['exact_rate']:.1%}); same tools {ex['tools_rate']:.1%}; "
              f"parsed {ex['parse_rate']:.1%}; {ex['sec_per_call']:.2f} s per call")
        for k, v in ex["by_source"].items():
            print(f"  {k}: {v['exact']}/{v['n']}")
    if not a.no_exec:
        def prog2(task, r):
            print(f"  {'pass' if r['passed'] else 'FAIL'} {task.id}", flush=True)
        ev = exec_eval(planner, a.tasks, a.mode, a.limit, a.sources, prog2)
        out["exec"] = ev
        print(f"executed pass ({a.mode}): {ev['passed']}/{ev['n']} ({ev['pass_rate']:.1%}); "
              f"{ev['model_calls']} model calls; turn mean {ev['turn_latency_ms']['mean']:.0f} ms")
        for k, v in ev["by_source"].items():
            print(f"  {k}: {v['passed']}/{v['n']}")
    if a.json:
        a.json.write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
