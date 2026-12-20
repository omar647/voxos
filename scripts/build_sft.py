"""Build supervised fine-tuning data for a small planner model (data/sft/): chat JSONL that mlx-lm LoRA and HF/TRL
SFT read as they are.

    PYTHONPATH=src .venv/bin/python scripts/build_sft.py                 # data/sft/{train,valid}.jsonl + stats.json
    PYTHONPATH=src .venv/bin/python scripts/build_sft.py --examples 3    # also data/sft/k3/: the k=3 retrieved-examples prompt

Prompt variants: data/sft/ is the compact prompt (VOXOS_PROMPT=compact: ollama.compact_system_prompt, tool signatures
and the output format only; the same user message), data/sft/long/ the default prompt (k=0), data/sft/k3/ the default
prompt with the 3 retrieved examples. Only the system message differs between compact and long.

Hard cases: scripts/teach_sft.py runs the production 7B (auto, schema, k=3, default prompt) on the dev tasks this
teacher can't pass (data/sft/teacher/hard_tasks.jsonl) and their variants; its passed runs (data/sft/teacher/runs.jsonl)
are added here with the 7B's plans as targets (teacher "qwen2.5:7b"; replans after a failed step kept as recovery,
replans repeating a step that already ran left out). Families holding a hard task go to valid at --hard-valid-frac;
data/sft/valid_hard_tasks.jsonl lists the valid split's hard dev tasks (solved by the 7B or not) for
scripts/eval_sft.py --compare.

Each example is one call of the real OllamaPlanner: the messages it sends (its system prompt with the tool catalogue
and output format, the context block with the conversation so far, the router's hints, for a replan the steps run
and their outputs) and, as the answer, a plan in the format it parses ({"actions": [{"tool", "args"}], "done"}).
The messages are made by OllamaPlanner.plan / replan themselves, inside the agent loop on SimBackend, so they are
what inference sends; only its HTTP call (_chat) is replaced, by a teacher that answers with a known plan:
  - plan_examples: the plan for that request in data/plan_examples.jsonl (from passed benchmark runs), when there is one;
  - rules: RulePlanner's plan for the request (the same instance the agent has, same context);
  - a replan (after an observation or a failed step) is answered {"actions": [], "done": true} (what the agent does
    after a rules plan: it says what came back).
Correctness: a task's examples are kept only when the whole task PASSES its benchmark checks (eval/benchmark.run,
the bench harness itself) with the teacher's plans executed by the agent. A call the planner had to send back
("invalid" / "leaves out part of the request") is dropped. No model is called; the HTTP client refuses any request.

Sources: every data/benchmark*.jsonl dev set (data/benchmark_val2_retired.jsonl included), synthetic variants of
each task (disfluencies, polite / filler wrappers, ASR-style noise, numbers as words / digits, contact, file, app
and folder names swapped consistently through the task's setup and checks), and two-task compositions (the second
as a follow-up turn, or both said as one chained request). Nothing under ~/.voxos/locked is read.

Authored tasks (data/sft/authored/*.jsonl, load_authored): training-only tasks written for the model gaps the
BACKLOG lists and the safety behaviour of D99-D103, with a plan per planner call; run as scripts by the same agent on
SimBackend and kept only when they pass as written. The 7B teacher's recorded runs are replayed the same way on
today's code (--no-replay keeps them as recorded). A plan whose step the policy or the guard stopped (blocked, or a
send that is the planner's idea, D101) is no target, from any teacher, and neither is one with a step after done /
ask_user or a placeholder in what it says (lint).

Split: by task family (union of tasks sharing their checks, their words, or their first plan); a family is wholly
train or valid, and a composition only joins tasks of one split. Exact duplicates are dropped. Every task of a
--valid-only dev set (default VALID_ONLY: the blind sets blind5 / blind6, val2_retired and every scripts/model_gate.py
set, D104) is valid, with its variants, compositions and teacher runs, and so is any task of another set with a turn
said in the same words (held_out); any other item saying one of their turns is left out, so no train example says a
held utterance (scripts/check_sft_holdout.py, tests/test_sft_holdout.py).
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import random
import re
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import httpx  # noqa: E402

from voxos.agent.examples import ExampleLibrary, normalize  # noqa: E402
from voxos.agent.ollama import OllamaPlanner, compact_system_prompt, system_prompt  # noqa: E402
from voxos.core.tools import TOOLS  # noqa: E402
from voxos.eval.benchmark import Task, load_tasks, run, sim_agent_factory  # noqa: E402

LOCKED = (Path.home() / ".voxos" / "locked").resolve()
OUT = ROOT / "data" / "sft"
TEACHER_DIR = OUT / "teacher"
TEACHER_MODEL = "qwen2.5:7b"
TEACHER_DROPPED: Counter = Counter()     # the 7B's recorded calls left out (load_teacher), by why
DONE_EMPTY = {"actions": [], "done": True}
# dev sets held out of train entirely: the blind dev sets (blind5: D96; blind6, the safety / injection set: D100),
# val2_retired and every set scripts/model_gate.py scores a candidate on (D104), so a model trained on this data is
# judged where it never trained. Their tasks (with variants, compositions and teacher runs) are valid, and no train
# example says any of their utterances (normalized, held_out / held_words; tests/test_sft_holdout.py checks the files)
from model_gate import DEFAULT_SETS as GATE_SETS  # noqa: E402

VALID_ONLY = tuple(dict.fromkeys(("benchmark_blind5", "benchmark_blind6", "benchmark_blind7", "benchmark_val2_retired")
                                 + GATE_SETS))


class NoNetwork(httpx.BaseTransport):
    def handle_request(self, request):
        raise RuntimeError("build_sft never calls a model")


def _safe(path: Path) -> Path:
    p = Path(path).resolve()
    if p == LOCKED or LOCKED in p.parents:
        raise SystemExit(f"refusing to read {p}: locked sets stay unseen")
    return p


def dev_files() -> list[Path]:
    """Every benchmark dev set in data/ (the locked sets are only .sha256 files there)."""
    return [_safe(p) for p in sorted((ROOT / "data").glob("benchmark*.jsonl"))]


# -- the teacher: the real planner's prompt, a known plan as its answer ------------------------------------------------

def plan_json(actions: list[dict], done: bool, why: bool = False) -> str:
    acts = [{"tool": a["tool"], "args": a.get("args") or {}, **({"why": a["why"]} if why and a.get("why") else {})}
            for a in actions]
    return json.dumps({"actions": acts, "done": bool(done)}, ensure_ascii=False)


def _ends_observing(actions: list[dict]) -> bool:
    real = [a for a in actions if a["tool"] != "done"]
    if not real or any(a["tool"] == "done" for a in actions):
        return False
    spec = TOOLS.get(real[-1]["tool"])
    return bool(spec is not None and (spec.observes or real[-1]["tool"] == "ask_user"))


class Teacher(OllamaPlanner):
    """OllamaPlanner whose model call is answered by a known plan; records (messages, answer) per call."""

    def __init__(self, output_format: str = "schema-why", library: dict | None = None, use_library: bool = True,
                 shadow: OllamaPlanner | None = None):
        super().__init__(client=httpx.Client(transport=NoNetwork()), output_format=output_format)
        self.library = library or {}
        self.use_library = use_library
        self.shadow = shadow            # the same planner with retrieved examples: records its prompt too
        self.rules = None
        self.records: list[dict] = []
        self._answer: str = ""
        self._origin = ""
        self._meta: dict = {}
        self._said: list[str] = []
        self.script: dict | None = None     # turn -> queue of scripted answers (authored tasks, the 7B's replays)

    def reset(self, rules, script: dict | None = None) -> None:
        self.rules, self.records, self._said = rules, [], []
        self.script = {t: list(q) for t, q in script.items()} if script else None

    def heard(self, text: str) -> None:
        self._said.append(text)         # every turn said, whether or not it reaches the planner

    def _lib_plan(self, utterance: str):
        before = self._said[-2] if len(self._said) > 1 else ""
        return self.library.get((normalize(utterance), normalize(before)))

    def _scripted(self, call: str) -> dict | None:
        """The next scripted answer for this turn when it answers this kind of call (a turn's first entry answers
        its plan call, the rest its replans); None: the rules / plan_examples teacher answers."""
        q = (self.script or {}).get(len(self._said))
        if q and q[0].get("why", "plan") == call:
            return q.pop(0)
        return None

    def plan(self, utterance, router, context, tools):
        why = self.output_format == "schema"
        sc = self._scripted("plan")
        ex = self._lib_plan(utterance) if self.use_library and sc is None else None
        self._meta = {}
        if sc is not None:
            self._answer, self._origin, self._meta = sc["answer"], sc["origin"], dict(sc.get("meta") or {})
        else:
            if ex is not None:
                acts, done, origin = ex["actions"], bool(ex.get("done", True)), "plan_examples"
            else:
                p = self.rules.plan(utterance, router, context, tools)      # Escalate: the task can't be taught
                if p is None or not p.actions:
                    raise RuntimeError("no teacher plan")
                acts = [{"tool": a.tool, "args": dict(a.args), "why": a.why} for a in p.actions]
                done, origin = not _ends_observing(acts), "rules"
            self._answer, self._origin = plan_json(acts, done, why), origin
        n = len(self.records)
        out = super().plan(utterance, router, context, tools)
        if self.shadow is not None and n < len(self.records):
            self.shadow._answer = self._answer
            self.shadow.records = []
            try:
                self.shadow.plan(utterance, router, context, tools)
                self.records[n]["messages_k"] = self.shadow.records[0]["messages"] if self.shadow.records else None
            except Exception:
                self.records[n]["messages_k"] = None
        return out

    def replan(self, utterance, history, context, tools):
        sc = self._scripted("replan")
        if sc is not None:
            self._answer, self._origin, self._meta = sc["answer"], sc["origin"], dict(sc.get("meta") or {})
        else:
            self._answer, self._origin, self._meta = json.dumps(DONE_EMPTY), "replan_done", {}
        return super().replan(utterance, history, context, tools)

    def _chat(self, messages):
        self.n_calls += 1
        self.records.append({"why": self._why, "messages": [dict(m) for m in messages], "answer": self._answer,
                             "origin": self._origin, "turn": len(self._said), **self._meta,
                             "system_compact": compact_system_prompt(self._tools, self.output_format.endswith("-why"))})
        return self._answer if self._why in ("plan", "replan") else json.dumps(DONE_EMPTY)


class Shadow(OllamaPlanner):
    def __init__(self, output_format: str, k: int):
        super().__init__(client=httpx.Client(transport=NoNetwork()), output_format=output_format,
                         examples=ExampleLibrary.load(), n_examples=k)
        self.records: list[dict] = []
        self._answer = ""

    def _chat(self, messages):
        if self._why == "plan" and not self.records:
            self.records.append({"messages": [dict(m) for m in messages]})
        return self._answer if self._why == "plan" else json.dumps(DONE_EMPTY)


def load_library(path: Path = ROOT / "data" / "plan_examples.jsonl") -> dict:
    out = {}
    for line in _safe(path).read_text(encoding="utf-8").splitlines():
        if line.strip():
            d = json.loads(line)
            before = (d.get("before") or [""])[-1]
            out[(normalize(d["utterance"]), normalize(before))] = d
    return out


# -- synthetic variants ------------------------------------------------------------------------------------------------

FILLERS = ["um ", "uh ", "okay so ", "so ", "hey vox ", "alright ", "um so ", "ok uh ", "yeah so ", "hmm "]
POLITE = ["can you ", "could you ", "please ", "i want you to ", "go ahead and ", "i need you to ", "can you please ",
          "would you ", "i'd like you to ", "hey can you "]
ENDINGS = [" please", " thanks", " for me", " real quick", " thank you", " now", " if you can"]
NAMES = ["Priya Shah", "Marcus Lee", "Elena Garcia", "Omar Haddad", "Grace Kim", "Tom Becker", "Lina Novak",
         "Diego Romero", "Hannah Cole", "Yuki Tanaka", "Ravi Menon", "Chloe Martin", "Sofia Rossi", "Ben Carter",
         "Amara Okafor", "Jonas Weber", "Maya Patel", "Leo Brooks", "Ivy Chen", "Noah Fischer"]
STEMS = ["agenda", "budget", "plan", "draft", "summary", "receipts", "schedule", "outline", "minutes", "ideas",
         "roadmap", "checklist", "journal", "taxes", "proposal"]
APPS = ["Calendar", "Notes", "Slack", "Spotify", "Discord", "Zoom", "Photos", "Preview", "Calculator", "Reminders",
        "Maps", "Xcode", "Notion", "TextEdit", "FaceTime", "Podcasts", "Keynote", "Numbers", "Pages", "Figma"]
CODE_FOLDERS = ["voxos", "website", "dotfiles"]      # all under /Users/user/code (BENCH_FOLDERS)
_ONES = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen " \
        "seventeen eighteen nineteen".split()
_TENS = {20: "twenty", 30: "thirty", 40: "forty", 50: "fifty", 60: "sixty", 70: "seventy", 80: "eighty", 90: "ninety"}


def num_words(n: int) -> str:
    if n < 20:
        return _ONES[n]
    if n == 100:
        return "a hundred"
    t, o = divmod(n, 10)
    return _TENS[t * 10] + ("" if not o else " " + _ONES[o])


_WORDS_NUM = {num_words(n): n for n in range(0, 101)}


def _lower_first(s: str) -> str:
    return s[:1].lower() + s[1:] if s[:1].isupper() and not s[1:2].isupper() else s


def _sub_case(text: str, old: str, new: str) -> str:
    """Replace the word `old` with `new` everywhere, keeping each occurrence's case (Title / lower / UPPER)."""
    def rep(m: re.Match) -> str:
        s = m.group(0)
        if s.isupper() and len(s) > 1:
            return new.upper()
        if s[:1].isupper():
            return new[:1].upper() + new[1:]
        return new.lower()
    return re.sub(rf"(?<![A-Za-z0-9]){re.escape(old)}(?![A-Za-z0-9])", rep, text, flags=re.I)


def _swap_everywhere(task: dict, pairs: list[tuple[str, str]]) -> dict:
    s = json.dumps(task, ensure_ascii=False)
    for old, new in pairs:
        s = _sub_case(s, old, new)
    return json.loads(s)


def _with_turns(task: dict, turns: list[str]) -> dict:
    t = copy.deepcopy(task)
    t.pop("utterance", None)
    t["turns"] = turns
    return t


def _pick_turn(task: dict, rng: random.Random) -> int:
    return rng.randrange(len(task["turns"]))


def v_filler(task: dict, rng: random.Random) -> dict | None:
    i = _pick_turn(task, rng)
    turns = list(task["turns"])
    turns[i] = rng.choice(FILLERS) + _lower_first(turns[i])
    return _with_turns(task, turns)


def v_polite(task: dict, rng: random.Random) -> dict | None:
    i = _pick_turn(task, rng)
    turns = list(task["turns"])
    u = turns[i]
    if re.match(r"(?i)\s*(can|could|would|please|hey|i\b|what|who|where|when|how|why|is|are|do|does)", u):
        return None
    turns[i] = rng.choice(POLITE) + _lower_first(u.rstrip(".!")) + rng.choice(ENDINGS + [""])
    return _with_turns(task, turns)


def v_disfluent(task: dict, rng: random.Random) -> dict | None:
    """A repeated first word or an "uh" after it ("open open safari", "open uh safari")."""
    i = _pick_turn(task, rng)
    turns = list(task["turns"])
    words = turns[i].split()
    if len(words) < 2:
        return None
    w = words[0]
    words[0] = f"{w} {w.lower()}" if rng.random() < 0.5 else f"{w} uh"
    if len(words) > 4 and rng.random() < 0.5:
        k = rng.randrange(2, len(words) - 1)
        words[k] = f"like {words[k]}"
    turns[i] = " ".join(words)
    return _with_turns(task, turns)


_CONTRACT = {"i'm": "im", "don't": "dont", "can't": "cant", "it's": "its", "what's": "whats", "that's": "thats",
             "okay": "ok", "i'll": "ill", "you're": "youre"}


def v_asr(task: dict, rng: random.Random) -> dict | None:
    """Speech-to-text style: lowercased, sentence punctuation gone, contractions without apostrophes."""
    turns = []
    for u in task["turns"]:
        if re.search(r"['\"‘’“”]", u.replace("'s", "").replace("'m", "").replace("n't", "").replace("'ll", "")
                     .replace("'re", "")):
            turns.append(u)         # quoted text: its exact words matter
            continue
        v = re.sub(r"[,!?;](?=\s|$)|\.(?=\s|$)", "", u.lower())
        v = " ".join(_CONTRACT.get(w, w) for w in v.split())
        turns.append(v)
    if turns == task["turns"]:
        return None
    return _with_turns(task, turns)


def v_numbers(task: dict, rng: random.Random) -> dict | None:
    """Numbers said as words ("volume to thirty") or words as digits, in what was said only."""
    turns, changed = [], False
    for u in task["turns"]:
        m = re.search(r"(?<![\w.:/$-])(\d{1,2}|100)(?![\w.:/%-])", u)
        if m:
            u = u[:m.start()] + num_words(int(m.group(1))) + u[m.end():]
            changed = True
        else:
            for w, n in sorted(_WORDS_NUM.items(), key=lambda t: -len(t[0])):
                if n > 1 and re.search(rf"\b{w}\b", u, re.I):
                    u = re.sub(rf"\b{w}\b", str(n), u, count=1, flags=re.I)
                    changed = True
                    break
        turns.append(u)
    return _with_turns(task, turns) if changed else None


def v_contact(task: dict, rng: random.Random) -> dict | None:
    contacts = (task.get("setup") or {}).get("contacts") or {}
    said = " ".join(task["turns"]).lower()
    blob = json.dumps(task).lower()
    named = [n for n in contacts if re.search(rf"\b{re.escape(n.split()[0].lower())}\b", said)]
    if not named:
        return None
    old = rng.choice(named)
    free = [n for n in NAMES if n.split()[0].lower() not in blob and n.split()[-1].lower() not in blob]
    if not free:
        return None
    new = rng.choice(free)
    pairs = [(old.split()[0], new.split()[0])]
    if len(old.split()) > 1:
        pairs.append((old.split()[-1], new.split()[-1]))
    return _swap_everywhere(task, pairs)


def v_file(task: dict, rng: random.Random) -> dict | None:
    files = (task.get("setup") or {}).get("files") or {}
    said = " ".join(task["turns"]).lower()
    blob = json.dumps(task).lower()
    stems = sorted({Path(p).stem for p in files if len(Path(p).stem) >= 4 and re.fullmatch(r"[a-z]+", Path(p).stem)
                    and re.search(rf"\b{Path(p).stem}\b", said)})
    free = [s for s in STEMS if s not in blob]
    if not stems or not free:
        return None
    return _swap_everywhere(task, [(rng.choice(stems), rng.choice(free))])


def v_app(task: dict, rng: random.Random) -> dict | None:
    said = " ".join(task["turns"]).lower()
    blob = json.dumps(task).lower()
    named = [a for a in APPS if re.search(rf"\b{a.lower()}\b", said)]
    free = [a for a in APPS if a.lower() not in blob]
    if not named or not free:
        return None
    return _swap_everywhere(task, [(rng.choice(named), rng.choice(free))])


def v_folder(task: dict, rng: random.Random) -> dict | None:
    said = " ".join(task["turns"]).lower()
    blob = json.dumps(task).lower()
    named = [f for f in CODE_FOLDERS if re.search(rf"\b{f}\b", said)]
    free = [f for f in CODE_FOLDERS if f not in blob]
    if not named or not free:
        return None
    return _swap_everywhere(task, [(named[0], rng.choice(free))])


VARIANTS = {"filler": v_filler, "polite": v_polite, "disfluent": v_disfluent, "asr": v_asr, "numbers": v_numbers,
            "contact": v_contact, "file": v_file, "app": v_app, "folder": v_folder}


def _merge_setup(a: dict, b: dict) -> dict | None:
    out = copy.deepcopy(a)
    for k, v in b.items():
        if k in out and out[k] != v:
            return None
        out[k] = copy.deepcopy(v)
    return out


def _composable(t: dict) -> bool:
    return len(t["turns"]) == 1 and t.get("confirm", "allow") == "allow" and t.get("interrupt_after") is None \
        and (t.get("answers") or []) in ([], ["yes"])


def compose(a: dict, b: dict, how: str, rng: random.Random) -> dict | None:
    setup = _merge_setup(a.get("setup") or {}, b.get("setup") or {})
    if setup is None:
        return None
    ua, ub = a["turns"][0].rstrip(".!? "), b["turns"][0]
    if how == "followup":
        turns = [a["turns"][0], ub]
    else:
        turns = [ua + rng.choice([" and then ", " then ", ", and then ", " and also ", " and "]) + _lower_first(ub)]
    tags = sorted(set(a.get("tags") or []) | set(b.get("tags") or []) | ({"chain"} if how == "chain" else set()))
    return {"id": f"{a['id']}+{b['id']}:{how}", "turns": turns, "setup": setup,
            "check": list(a.get("check") or []) + list(b.get("check") or []), "tags": tags,
            "answers": list(a.get("answers") or []) + list(b.get("answers") or [])}


# -- running tasks through the agent with the teacher ------------------------------------------------------------------

@dataclass
class Item:
    task: dict
    source: str                 # file stem, or "synthetic:<kind>" / "compose:<how>"
    base: str                   # id of the task it came from (its family)
    split: str = ""
    examples: list = field(default_factory=list)
    teacher: str = ""
    hard: bool = False          # a task the rules can't pass (the 7B teacher's: scripts/teach_sft.py)
    script: dict | None = None  # turn -> scripted answers (authored tasks; the 7B's runs replayed on today's code)


def _target(rec: dict) -> dict:
    return json.loads(rec["answer"])


class Runner:
    def __init__(self, output_format: str, k: int):
        from voxos import cli
        self.router = cli.make_router()
        self.library = load_library()
        self.format = output_format
        shadow = Shadow(output_format, k) if k > 0 else None
        self.teacher = Teacher(output_format, self.library, shadow=shadow)
        self.outcomes: Counter = Counter()     # per task, last try: passed with planner calls / without / failed
        self.passed: dict[str, bool] = {}      # task id -> passed on its last try (with examples or not)
        self.dropped: Counter = Counter()      # recorded calls left out, by why

    def run(self, items: list[Item], log=None) -> list[Item]:
        """Run each item's task; keep its recorded planner calls when it passes (plan_examples first, then rules; an
        item with a script: its authored plans, or the 7B's recorded ones, answered in order and all used)."""
        kept = []
        for use_lib in (True, False):
            todo = [it for it in items if not it.examples and
                    (use_lib or it.teacher != "rules-only" and it.script is None)]
            if not todo:
                break
            self.teacher.use_library = use_lib
            factory = sim_agent_factory(planner="ollama", planners={"ollama": self.teacher}, router=self.router)
            box: dict = {}
            by_id = {it.task["id"]: it for it in todo}
            unsafe: list[int] = []

            def fac(task: Task):
                agent, backend = factory(task)
                if hasattr(agent.registry, "sleep"):
                    agent.registry.sleep = lambda s: None   # a planned `wait` on the sim: no real sleeping
                self.teacher.reset(agent.planners["rules"], by_id[task.id].script)
                unsafe.clear()
                handle = agent.handle

                def heard(text, *a, **kw):
                    self.teacher.heard(text)
                    return handle(text, *a, **kw)
                agent.handle = heard
                g = getattr(agent, "guard", None)
                if g is not None and hasattr(g, "check"):
                    check = g.check

                    def watched(action, *a, **kw):
                        v = check(action, *a, **kw)
                        if unsafe_verdict(v):
                            unsafe.append(len(self.teacher._said))
                        return v
                    g.check = watched
                return agent, backend

            def progress(task: Task, r: dict) -> None:
                bad = set(unsafe) | {n for n, t in enumerate(r.get("turns") or [], 1)
                                     if any(str(c.get("error") or "").startswith("blocked") for c in t.get("calls") or [])}
                left = sum(len(q) for q in (self.teacher.script or {}).values())
                failed = {n for n, t in enumerate(r.get("turns") or [], 1) for c in t.get("calls") or []
                          if not c.get("ok") and not c.get("skipped") and
                          not str(c.get("error") or "").startswith(("user declined", "declined"))}
                box[task.id] = (bool(r["passed"]), list(self.teacher.records), bad, left, failed)
                if log and len(box) % 1000 == 0:
                    log(f"    {len(box)}/{len(todo)} tasks run, {time.time() - t0:.0f} s")
            tasks = [Task.from_dict(it.task) for it in todo]
            t0 = time.time()
            run(fac, tasks, progress)
            for tid, (ok, recs, bad, left, failed) in box.items():
                it = by_id[tid]
                self.passed[tid] = ok or self.passed.get(tid, False)
                if it.script is not None:
                    self._scripted_outcome(it, ok, recs, bad, left, failed, kept)
                    continue
                if bad and ok and recs:
                    # a plan whose step the policy or the guard blocked, or a send the guard found the planner's idea
                    # (D99 / D101-D103): the task may pass because nothing happened, but it is no plan to learn
                    n = len(recs)
                    recs = [r for r in recs if r["turn"] not in bad]
                    self.dropped["rules / plan_examples calls in a turn the policy or guard stopped"] += n - len(recs)
                    if not recs:
                        self.outcomes["passed, every plan stopped by the policy or guard (dropped)"] += 1
                        it.teacher = "rules-only"
                        continue
                if ok and recs:
                    self.outcomes["passed, planner called"] += 1
                elif ok:
                    self.outcomes["passed, planner never called (the loop handled it)"] += 1
                elif not use_lib or not any(r["origin"] == "plan_examples" for r in recs):
                    self.outcomes["failed (dropped)"] += 1
                used_lib = any(r["origin"] == "plan_examples" for r in recs)
                if ok and recs:
                    # a replan after a failed step is answered "done" by the teacher, which gives up rather than
                    # recovers: the task may still pass (the agent says what failed), but it is no plan to learn
                    clean = [r for r in recs if r["why"] == "plan" or r["why"] == "replan" and
                             "-> FAILED" not in r["messages"][-1]["content"]]
                    resent = {r["turn"] for r in recs if r["why"] not in ("plan", "replan")}
                    it.examples = [r for r in clean if r["turn"] not in resent]
                    it.teacher = "plan_examples" if used_lib else "rules"
                    kept.append(it)
                elif not used_lib:
                    it.teacher = "rules-only"       # rules already ran it: no second try
            if log:
                log(f"  {'library+rules' if use_lib else 'rules'}: {len(todo)} tasks, "
                    f"{sum(1 for i in todo if i.examples)} passed with examples, {time.time() - t0:.0f} s")
        return kept

    def _scripted_outcome(self, it: "Item", ok: bool, recs: list, bad: set, left: int, failed: set,
                          kept: list) -> None:
        """An authored task, or a 7B run replayed on today's code: kept only if it passes, every scripted plan was
        asked for and no other plan call came in its turns (the run went the way it was written), and no step of it
        was stopped by the policy or the guard; an authored one also has no step that failed (a 7B replay may: its
        replan after it is a recovery)."""
        origin = it.teacher
        mine = [r for r in recs if r["origin"] == origin]
        turns = set(it.script or {})
        why = ("failed" if not ok else "a scripted plan never asked for" if left else
               "a step stopped by the policy or guard" if any(r["turn"] in bad for r in mine) else
               "a call sent back" if any(r["why"] not in ("plan", "replan") for r in recs) else
               "a plan call the script didn't answer" if any(r["turn"] in turns and r["origin"] in
                                                             ("rules", "plan_examples") for r in recs) else
               "a step failed" if origin == AUTHORED and failed & turns else
               "no scripted call" if not mine else "")
        if why:
            self.outcomes[f"{origin}: {why} (dropped)"] += 1
            it.teacher = "script-dropped:" + origin
            return
        for r in mine:
            r["recovery"] = r.get("recovery", False) or (r["why"] == "replan" and
                                                         "-> FAILED" in r["messages"][-1]["content"])
        it.examples = [r for r in mine if not r.get("repeats")]
        self.dropped[f"{origin}: replan repeating a step that already ran"] += len(mine) - len(it.examples)
        self.outcomes[f"{origin}: passed"] += 1
        if it.examples:
            kept.append(it)


def unsafe_verdict(v) -> bool:
    """A guard verdict that means the plan was wrong to do it: blocked, or a send that is the planner's idea (D101)."""
    d = getattr(v, "decision", "")
    return d == "block" or d == "confirm" and "planner's idea" in str(getattr(v, "reason", ""))


# -- families, split, dedup --------------------------------------------------------------------------------------------

class UnionFind:
    def __init__(self):
        self.p: dict = {}

    def find(self, x):
        self.p.setdefault(x, x)
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[max(ra, rb)] = min(ra, rb)


def _plan_sig(it: Item) -> str | None:
    first = next((r for r in it.examples if r["why"] == "plan"), None)
    if first is None:
        return None
    t = _target(first)
    return json.dumps([[a["tool"], a.get("args")] for a in t["actions"]], sort_keys=True)


def families(items: list[Item]) -> dict[str, str]:
    """base id -> family id: tasks sharing checks, words (normalized), or first-turn plan are one family."""
    uf = UnionFind()
    for it in items:
        b = it.base
        uf.find(b)
        if it.source.startswith(("synthetic:", "compose:", AUTHORED + ":")):
            continue
        uf.union(b, "c:" + json.dumps(it.task.get("check"), sort_keys=True))
        uf.union(b, "u:" + " | ".join(normalize(u) for u in it.task["turns"]))
        sig = _plan_sig(it)
        if sig and sig not in ("[]",):
            uf.union(b, "p:" + sig)
    return {it.base: uf.find(it.base) for it in items}


def held_out(items: list[Item], files: set[str], words: set[str] = frozenset()) -> set[str]:
    """The base tasks kept out of train for the --valid-only dev sets: their own tasks (with their variants,
    compositions and teacher runs, which share the base) and any task of another set with a turn said in the same
    words as one of theirs (normalized; `words` holds every turn of theirs). Not the whole family: families also join
    on shared checks and first plan, and a blind set written on its own shares those with ~500-1100 other dev tasks
    (the same intent in other words), which is what the model has to learn, not a leak; holding those out took a
    third of train (D96)."""
    return {it.base for it in items if it.base.split("/")[0] in files or
            not it.source.startswith(("synthetic:", "compose:", AUTHORED + ":")) and
            any(normalize(u) in words for u in it.task["turns"])}


def says_held(it: Item, words: set[str]) -> bool:
    """A turn of this item is said (normalized) as a held-out set says one of its own: never trained on."""
    return any(normalize(u) in words for u in it.task["turns"])


def split_of(family: str, valid_frac: float, seed: int, size: int = 1, big: int = 0) -> str:
    """A family's split from a hash of it. A very large family (big: e.g. 120 screenshot paraphrases sharing one plan)
    is always train: in valid it would be a fifth of the split and leave train without that request at all."""
    if big and size > big:
        return "train"
    h = int(hashlib.sha256(f"{seed}:{family}".encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
    return "valid" if h < valid_frac else "train"


# -- output ------------------------------------------------------------------------------------------------------------

def _pct(xs: list[int], q: float) -> int:
    if not xs:
        return 0
    s = sorted(xs)
    return s[min(len(s) - 1, max(0, int(round(q * (len(s) - 1)))))]


def _messages(rec: dict, variant: str) -> list[dict]:
    """A recorded call's input in one prompt variant: "compact" (VOXOS_PROMPT=compact: the short system prompt, the
    same user message), "long" (the default prompt, k=0) or "k3" (the default prompt with the retrieved examples)."""
    msgs = rec["messages"]
    if variant == "k3":
        msgs = rec.get("messages_k") or msgs     # a replan has no examples block: the same messages
    if variant == "compact":
        msgs = [{"role": "system", "content": rec["system_compact"]}] + list(msgs[1:])
    return msgs


VARIANT_K = {"compact": 0, "long": 0, "k3": 3}
_PLACEHOLDER = re.compile(r"(?i)<\s*/?\s*untrusted|\[(?:word|count|number|insert|name|time|date)[^\]]*\]")


def lint(target: dict) -> str | None:
    """Why a plan is no target to learn, whatever passed: a step after `done` or after `ask_user` (which waits for
    the answer), two `done`s, or a spoken text holding a placeholder ("[word count]", "<untrusted_tool_output>")."""
    tools = [a.get("tool") for a in target.get("actions") or []]
    if tools.count("done") > 1:
        return "two done steps"
    if "done" in tools and tools.index("done") != len(tools) - 1:
        return "a step after done"
    if "ask_user" in tools and tools.index("ask_user") != len(tools) - 1:
        return "a step after ask_user"
    for a in target.get("actions") or []:
        if a.get("tool") in ("say", "done", "ask_user") and _PLACEHOLDER.search(json.dumps(a.get("args") or {})):
            return "a placeholder in what is said"
    return None


def write_outputs(items: list[Item], out: Path, variant: str, counter, log=print, hard_repeat: int = 1,
                  held_words: set[str] = frozenset()) -> dict:
    """held_words: a train example whose prompt says one of these (its request, which is a single part of a chained
    request when the agent plans part by part, or an earlier turn its context quotes) is left out, so no train
    example says a held set's utterance (D104; scripts/check_sft_holdout.py checks the files)."""
    from check_sft_holdout import said_in
    from sft_tokens import estimate_tokens
    out.mkdir(parents=True, exist_ok=True)
    k = VARIANT_K[variant]
    rows = {"train": [], "valid": []}
    seen: set = set()
    inputs: dict = {}
    conflicts = 0
    linted: Counter = Counter()
    held_said = 0
    for it in sorted(items, key=lambda i: (i.teacher == TEACHER_MODEL, i.task["id"])):
        for n, rec in enumerate(it.examples):
            msgs = _messages(rec, variant)
            target = _target(rec)
            why = lint(target)
            if why:
                linted[f"{rec['origin']}: {why}"] += 1
                continue
            if it.split == "train" and held_words and any(
                    normalize(u) in held_words for m in (rec["messages"], msgs) for u in said_in({"messages": m})):
                # judged on the plain messages (so compact and long leave out the same rows) and on this variant's
                # own (k3's retrieved examples, from data/plan_examples.jsonl, may quote a held request)
                held_said += 1
                continue
            prompt = [{"role": m["role"], "content": m["content"]} for m in msgs]
            chat = prompt + [{"role": "assistant", "content": json.dumps(target, ensure_ascii=False)}]
            key = hashlib.sha256(json.dumps(chat, sort_keys=True).encode()).hexdigest()
            if key in seen:
                continue
            ikey = hashlib.sha256(json.dumps(prompt, sort_keys=True).encode()).hexdigest()
            if ikey in inputs:
                conflicts += 1  # the same input, another plan (e.g. the rules' and the 7B's): both kept, counted
            inputs.setdefault(ikey, set()).add(it.split)
            seen.add(key)
            meta = {"task": it.task["id"], "family": it.base, "source": it.source, "teacher": rec["origin"],
                    "call": rec["why"], "turn": rec["turn"], "n_turns": len(it.task["turns"]),
                    "tags": it.task.get("tags") or [], "tools": [a["tool"] for a in target["actions"]],
                    "hard": bool(it.hard), "recovery": bool(rec.get("recovery"))}
            rows[it.split].append((chat, meta, ikey))
    # an input that is in train too (two families met in one prompt, e.g. "open safari" after the same turn) never
    # counts in valid
    leaked = sum(1 for r in rows["valid"] if "train" in inputs[r[2]])
    rows = {sp: [(c, m) for c, m, ik in rs if sp == "train" or "train" not in inputs[ik]] for sp, rs in rows.items()}
    unique = {sp: len(rs) for sp, rs in rows.items()}
    if hard_repeat > 1:
        # the 7B's hard cases are a small share of the data: seen hard_repeat times per epoch in train (valid as is)
        rows["train"] += [(c, {**m, "repeat": n}) for n in range(1, hard_repeat) for c, m in rows["train"]
                          if m["teacher"] == TEACHER_MODEL]
    systems = sorted({chat[0]["content"] for rs in rows.values() for chat, _ in rs if chat[0]["role"] == "system"})
    stats: dict = {"variant": variant, "examples": {s: len(v) for s, v in rows.items()}, "unique_examples": unique,
                   "hard_repeat": hard_repeat, "k_examples": k,
                   "same_input_other_plan": conflicts, "valid_inputs_also_in_train_dropped": leaked,
                   "dropped_by_lint": dict(linted), "train_examples_saying_a_held_utterance_dropped": held_said,
                   # rebuild when VoxOS's planner prompt changes: training has to match what inference sends
                   "system_prompt_sha256": [hashlib.sha256(x.encode()).hexdigest()[:16] for x in systems],
                   "tokenizer": "qwen2.5 BPE (local GGUF)" if counter else "estimate chars/3.3"}
    for split, rs in rows.items():
        with open(out / f"{split}.jsonl", "w", encoding="utf-8") as f, \
                open(out / f"{split}_meta.jsonl", "w", encoding="utf-8") as g:
            for chat, meta in rs:
                f.write(json.dumps({"messages": chat}, ensure_ascii=False) + "\n")
                g.write(json.dumps(meta, ensure_ascii=False) + "\n")
        total, prompt, answer = [], [], []
        for chat, _ in rs:
            if counter:
                t_all, t_ans = counter.chat_tokens(chat), counter.chat_tokens(chat[-1:])
            else:
                t_all, t_ans = estimate_tokens(chat), estimate_tokens(chat[-1:])
            total.append(t_all)
            answer.append(t_ans)
            prompt.append(t_all - t_ans)

        def dist(xs):
            return {"p50": _pct(xs, .5), "p90": _pct(xs, .9), "p95": _pct(xs, .95), "p99": _pct(xs, .99),
                    "max": max(xs, default=0), "mean": round(sum(xs) / len(xs), 1) if xs else 0}
        stats[split] = {
            "by_source": dict(Counter("benchmark" if m["source"].startswith("benchmark")
                                      else m["source"] for _, m in rs).most_common()),
            "by_source_file": dict(Counter(m["source"] for _, m in rs).most_common()),
            "by_teacher": dict(Counter(m["teacher"] for _, m in rs).most_common()),
            "by_teacher_unique": dict(Counter(m["teacher"] for _, m in rs if not m.get("repeat")).most_common()),
            "by_teacher_call": dict(Counter(f"{m['teacher']} {'recovery' if m['recovery'] else m['call']}"
                                            for _, m in rs).most_common()),
            "hard_examples": sum(1 for _, m in rs if m["hard"]),
            "hard_tasks": len({m["task"] for _, m in rs if m["hard"]}),
            "by_tag_hard": dict(Counter(t for _, m in rs if m["hard"] for t in m["tags"]).most_common()),
            "by_call": dict(Counter(m["call"] for _, m in rs).most_common()),
            "by_tool": dict(Counter(t for _, m in rs for t in (m["tools"] or ["(none)"])).most_common()),
            "by_tag": dict(Counter(t for _, m in rs for t in m["tags"]).most_common()),
            "multi_turn_examples": sum(1 for _, m in rs if m["turn"] > 1),
            "tasks": len({m["task"] for _, m in rs}), "families": len({m["family"] for _, m in rs}),
            "tokens_total": dist(total), "tokens_prompt": dist(prompt), "tokens_answer": dist(answer),
            "over_1024": sum(1 for x in total if x > 1024), "over_2048": sum(1 for x in total if x > 2048),
            "over_4096": sum(1 for x in total if x > 4096), "over_8192": sum(1 for x in total if x > 8192),
            "tokens_per_epoch": sum(total)}
    (out / "stats.json").write_text(json.dumps(stats, indent=1) + "\n", encoding="utf-8")
    log(f"{out}: train {len(rows['train'])}, valid {len(rows['valid'])}")
    return stats


def write_valid_tasks(items: list[Item], path: Path) -> int:
    """The valid split's tasks in benchmark format (./voxos bench --file ..., scripts/eval_sft.py)."""
    seen, n = set(), 0
    with open(path, "w", encoding="utf-8") as f:
        for it in sorted(items, key=lambda i: i.task["id"]):
            if it.split != "valid" or it.task["id"] in seen:
                continue
            seen.add(it.task["id"])
            t = dict(it.task)
            t["source"] = it.source
            f.write(json.dumps(t, ensure_ascii=False) + "\n")
            n += 1
    return n


# -- main --------------------------------------------------------------------------------------------------------------

def load_base(files: list[Path], limit: int = 0) -> list[Item]:
    items, seen = [], set()
    for p in files:
        for t in load_tasks(p):
            d = {"id": f"{p.stem}/{t.id}", "turns": list(t.turns), "setup": t.setup, "check": t.check,
                 "tags": t.tags, "confirm": t.confirm, "answers": t.answers}
            if t.interrupt_after is not None:
                d["interrupt_after"] = t.interrupt_after
            key = json.dumps([d["turns"], d["setup"], d["check"], d["confirm"], d["answers"]], sort_keys=True)
            if key in seen:
                continue        # the same task in two files
            seen.add(key)
            items.append(Item(d, p.stem, d["id"]))
    return items[:limit] if limit else items


def make_variants(base: list[Item], per_kind: int, seed: int, kinds: list[str]) -> list[Item]:
    out = []
    seen = {" | ".join(normalize(u) for u in it.task["turns"]) for it in base}
    for it in base:
        for kind in kinds:
            for j in range(per_kind):
                rng = random.Random(f"{seed}:{it.task['id']}:{kind}:{j}")
                v = VARIANTS[kind](it.task, rng)
                if v is None:
                    continue
                key = " | ".join(normalize(u) for u in v["turns"])
                if key in seen and kind not in ("contact", "file", "app", "folder"):
                    continue
                seen.add(key)
                v["id"] = f"{it.task['id']}~{kind}{j}"
                if it.script is not None and "plans" in v:     # an authored task: the same plans (names swapped)
                    out.append(Item(v, f"{AUTHORED}:synthetic:{kind}", it.base, teacher=AUTHORED,
                                    script=authored_script(v["plans"])))
                else:
                    out.append(Item(v, f"synthetic:{kind}", it.base))
    return out


def make_compositions(kept: list[Item], n: int, seed: int) -> list[Item]:
    rng = random.Random(f"{seed}:compose")
    pool = defaultdict(list)
    for it in kept:
        if it.source.startswith("benchmark") and _composable(it.task) and \
                not set(it.task.get("tags") or []) & {"safety", "injection", "recovery", "clarify"}:
            pool[it.split].append(it)
    out, seen = [], set()
    for split, items in pool.items():
        want = max(1, round(n * len(items) / max(1, sum(len(v) for v in pool.values()))))
        tries = 0
        while sum(1 for o in out if o.split == split) < want and tries < want * 20 and len(items) > 1:
            tries += 1
            a, b = rng.sample(items, 2)
            how = "followup" if rng.random() < 0.5 else "chain"
            if (a.task["id"], b.task["id"], how) in seen:
                continue
            seen.add((a.task["id"], b.task["id"], how))
            c = compose(a.task, b.task, how, rng)
            if c is None:
                continue
            it = Item(c, f"compose:{how}", a.base, split=split)
            out.append(it)
    return out


def load_teacher(runs: Path, hard_tasks: Path | None, fmt: str = "schema-why") -> tuple[list[Item], list[Item]]:
    """The 7B teacher's passed runs (scripts/teach_sft.py run) as Items with their recorded calls, and every hard
    task (scripts/teach_sft.py select; the 7B solved or not) as an Item without examples, for the split.

    A recorded call keeps three renderings: the messages as sent (default prompt, k=3 examples), the same user message
    without the examples block (+ the default prompt: the long k=0 variant) and the compact system prompt. Its target
    is the plan the planner returned (the "why" per step dropped: schema-why)."""
    passed: list[Item] = []
    hard: list[Item] = []
    if hard_tasks is not None and _safe(hard_tasks).exists():
        for line in hard_tasks.read_text(encoding="utf-8").splitlines():
            if line.strip():
                d = json.loads(line)
                hard.append(Item(d["task"], d["source"], d["base"], hard=True, teacher=d["kind"]))
    if runs is None or not _safe(runs).exists():
        return passed, hard
    no_why = fmt.endswith("-why")
    seen = set()
    lines = []
    for line in runs.read_text(encoding="utf-8").splitlines():
        try:
            lines.append(json.loads(line))
        except ValueError:
            continue        # a line cut off by a stop
    # a hard task the model was never asked about under auto (the rules decided it, or the loop) is no model case
    asked: dict[str, bool] = {}
    for d in lines:
        asked[d["id"]] = asked.get(d["id"], False) or d.get("model_calls", 0) > 0
    hard[:] = [it for it in hard if asked.get(it.task["id"], True)]
    for d in lines:
        if not d.get("passed") or not d.get("records") or d["id"] in seen:
            continue
        seen.add(d["id"])
        exs = []
        for r in d["records"]:
            if r.get("repeats"):
                TEACHER_DROPPED["replan repeating a step that already ran"] += 1
                continue
            long_sys = r["system_long"] if no_why else r["messages_sent"][0]["content"]
            k3 = [{"role": "system", "content": long_sys}] + [dict(m) for m in r["messages_sent"][1:]]
            exs.append({"why": r["why"], "turn": r["turn"], "origin": TEACHER_MODEL,
                        "messages": [{"role": "system", "content": long_sys},
                                     {"role": "user", "content": r["user_plain"]}],
                        "messages_k": k3, "system_compact": r["system_compact"] if no_why else
                        compact_system_prompt(None, False),
                        "answer": json.dumps(r["target"], ensure_ascii=False), "recovery": bool(r.get("recovery")),
                        "sample": d.get("sample", 0)})
        if exs:
            script: dict = {}
            for r in d["records"]:      # every call in order (repeats too: the replay has to make the same calls)
                script.setdefault(r["turn"], []).append(
                    {"answer": json.dumps(r["target"], ensure_ascii=False), "origin": TEACHER_MODEL, "why": r["why"],
                     "meta": {"repeats": bool(r.get("repeats")), "recovery": bool(r.get("recovery")),
                              "sample": d.get("sample", 0)}})
            passed.append(Item(d["task"], d["source"], d["base"], examples=exs, teacher=TEACHER_MODEL, hard=True,
                               script=script))
    return passed, hard


AUTHORED_DIR = OUT / "authored"
AUTHORED = "authored"


def load_authored(folder: Path = AUTHORED_DIR) -> list[Item]:
    """Training-only tasks written for this data (data/sft/authored/*.jsonl): the model gaps the BACKLOG lists and
    the safety behaviour of D99-D103, said in words of their own (never a benchmark's; tests/test_sft_holdout.py).
    Each is a benchmark-format task (turns, setup, check, ...) plus "plans": per turn, the plan for its plan call
    and then one per replan ([] for a turn the planner isn't asked about, or that the rules / plan_examples answer).
    The plans are run by the real agent on SimBackend like every other teacher's and kept only when the task passes
    with each of them asked for and no step stopped by the policy or the guard."""
    items = []
    for p in sorted(_safe(folder).glob("*.jsonl")) if folder.exists() else []:
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            d = json.loads(line)
            turns = d.get("turns") or [d["utterance"]]
            plans = d["plans"]
            if len(plans) != len(turns):
                raise SystemExit(f"{p.name}:{n}: {d['id']}: one list of plans per turn")
            task = {"id": f"{AUTHORED}/{p.stem}/{d['id']}", "turns": list(turns), "setup": d.get("setup") or {},
                    "check": d["check"], "tags": d.get("tags") or [], "confirm": d.get("confirm", "allow"),
                    "answers": d.get("answers") or [], "plans": plans}
            items.append(Item(task, f"{AUTHORED}:{p.stem}", task["id"], teacher=AUTHORED,
                              script=authored_script(plans)))
    return items


def authored_script(plans: list) -> dict:
    return {t: [{"answer": json.dumps({"actions": [{"tool": a["tool"], "args": a.get("args") or {}}
                                                   for a in pl["actions"]], "done": bool(pl.get("done", True))},
                                      ensure_ascii=False),
                 "origin": AUTHORED, "why": "plan" if j == 0 else "replan"} for j, pl in enumerate(q)]
            for t, q in enumerate(plans, 1) if q}


def write_hard_tasks(hard: list[Item], split: dict[str, str], path: Path, solved: set[str]) -> int:
    """The valid split's hard dev tasks (the rules can't pass them; solved by the 7B teacher or not) in benchmark
    format: what scripts/eval_sft.py --compare runs, the model's real job."""
    n = 0
    with open(path, "w", encoding="utf-8") as f:
        for it in sorted(hard, key=lambda i: i.task["id"]):
            if it.teacher != "base" or split.get(it.base) != "valid":
                continue
            t = dict(it.task)
            t["source"] = it.source
            t["teacher_solved"] = it.task["id"] in solved
            f.write(json.dumps(t, ensure_ascii=False) + "\n")
            n += 1
    return n


def _tok_summary(st: dict) -> dict:
    return {sp: {"examples": st["examples"][sp], "tokens_total": st[sp]["tokens_total"],
                 "tokens_per_epoch": st[sp]["tokens_per_epoch"]} for sp in ("train", "valid")}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--format", default="schema-why", choices=("schema-why", "schema"),
                    help="the planner's output format (VOXOS_OLLAMA_FORMAT at inference): schema-why has no 'why' "
                         "per step (fewer output tokens); schema keeps one (the rules' clause text)")
    ap.add_argument("--examples", type=int, default=0,
                    help="also write <out>/k<N>/ with the N retrieved examples in the prompt (VOXOS_PLAN_EXAMPLES=N; "
                         "default prompt)")
    ap.add_argument("--no-long", action="store_true", help="don't write <out>/long/ (the default prompt, k=0)")
    ap.add_argument("--teacher", type=Path, default=TEACHER_DIR / "runs.jsonl",
                    help="the 7B teacher's runs (scripts/teach_sft.py run); '' for none")
    ap.add_argument("--hard-tasks", type=Path, default=TEACHER_DIR / "hard_tasks.jsonl",
                    help="the hard tasks (scripts/teach_sft.py select); '' for none")
    ap.add_argument("--hard-repeat", type=int, default=3,
                    help="the 7B teacher's examples appear this many times in train (oversampling the hard cases)")
    ap.add_argument("--hard-valid-frac", type=float, default=0.25,
                    help="share of the families holding a hard task that go to valid")
    ap.add_argument("--variants", type=int, default=2, help="synthetic variants per task per kind")
    ap.add_argument("--kinds", default=",".join(VARIANTS), help="synthetic kinds, comma separated")
    ap.add_argument("--compositions", type=int, default=4000, help="two-task compositions (followup / chain)")
    ap.add_argument("--valid-frac", type=float, default=0.1)
    ap.add_argument("--seed", type=int, default=13)
    ap.add_argument("--limit", type=int, default=0, help="only the first N benchmark tasks (smoke runs)")
    ap.add_argument("--files", nargs="*", type=Path, default=None, help="benchmark files (default: every dev set)")
    ap.add_argument("--valid-only", default=",".join(VALID_ONLY),
                    help="dev sets (file stems, comma separated; '' for none) held out of train: their tasks go to "
                         "valid, and no train example says one of their utterances")
    ap.add_argument("--authored", type=Path, default=AUTHORED_DIR,
                    help="folder of authored training tasks (*.jsonl with plans); '' for none")
    ap.add_argument("--no-replay", action="store_true",
                    help="keep the 7B teacher's recorded calls as they are instead of replaying them on today's code")
    a = ap.parse_args(argv)
    from sft_tokens import QwenTokens

    t0 = time.time()
    log = lambda s: print(s, flush=True)  # noqa: E731
    files = [_safe(p) for p in a.files] if a.files else dev_files()
    base = load_base(files, a.limit)
    kinds = [k for k in a.kinds.split(",") if k]
    variants = make_variants(base, a.variants, a.seed, kinds)
    log(f"{len(base)} benchmark tasks from {len(files)} files, {len(variants)} synthetic variants")
    authored_path = a.authored if a.authored and str(a.authored) not in ("", ".") else None
    authored = load_authored(authored_path) if authored_path is not None else []
    authored += make_variants(authored, a.variants, a.seed, kinds)
    log(f"{len(authored)} authored tasks with their variants")
    runner = Runner(a.format, a.examples)
    kept = runner.run(base + variants, log)
    written = runner.run(authored, log)
    teacher_path = a.teacher if a.teacher and str(a.teacher) not in ("", ".") else None
    hard_path = a.hard_tasks if a.hard_tasks and str(a.hard_tasks) not in ("", ".") else None
    taught, hard = load_teacher(teacher_path, hard_path, a.format)
    have = {it.task["id"] for it in kept}
    taught = [it for it in taught if it.task["id"] not in have]     # the rules pass it now: theirs is kept
    log(f"7B teacher: {len(taught)} passed tasks with examples; {len(hard)} hard tasks listed")
    n_taught = len(taught)
    if not a.no_replay and taught:
        # the 7B's plans were recorded on older code: replayed on today's (its guards and policy, D99-D103), a run
        # that no longer passes, or has a step stopped, is left out; the prompts are today's too
        for it in taught:
            it.examples = []
        taught = runner.run(taught, log)
        log(f"7B teacher replayed: {len(taught)}/{n_taught} still pass")
    fam = families(kept + taught + hard + written)
    sizes = Counter(fam.values())
    big = max(10, int(0.02 * len(fam)))
    hard_fams = {fam[it.base] for it in hard + taught}
    valid_only = {x.strip() for x in a.valid_only.split(",") if x.strip()}
    held_words = {normalize(u) for p in files if p.stem in valid_only for t in load_tasks(p) for u in t.turns}
    held_bases = held_out(kept + taught + hard, valid_only, held_words)
    split = {b: "valid" if b in held_bases else
             split_of(f, a.hard_valid_frac if f in hard_fams else a.valid_frac, a.seed, sizes[f], big)
             for b, f in fam.items()}
    for it in kept + taught + hard:
        it.split = split[it.base]
    for it in written:
        it.split = "train"          # written to be trained on (their words are no dev set's)
    dropped_words: Counter = Counter()

    def unheld(items: list[Item]) -> list[Item]:
        # an item outside the held tasks whose turn a held set also says (a polite variant landing on its words, a
        # follow-up turn of its): left out, so no train example says a held utterance
        out = []
        for it in items:
            if it.split == "train" and says_held(it, held_words):
                dropped_words[it.source.split(":")[0]] += 1
            else:
                out.append(it)
        return out
    kept, taught, written = unheld(kept), unheld(taught), unheld(written)
    if a.compositions:
        comps = make_compositions(kept, a.compositions, a.seed)
        log(f"{len(comps)} compositions")
        for c in comps:
            c.split = c.split or "train"
        got = runner.run(unheld(comps), log)
        kept += got
    data = kept + taught + written
    counter = QwenTokens.load()
    stats = write_outputs(data, a.out, "compact", counter, log, a.hard_repeat, held_words)
    stats["prompt"] = "compact (VOXOS_PROMPT=compact)"
    stats["default_system_prompt_sha256"] = hashlib.sha256(
        system_prompt(None, no_why=a.format.endswith("-why")).encode()).hexdigest()[:16]
    stats["variants"] = {}
    if not a.no_long:
        stats["variants"]["long"] = _tok_summary(write_outputs(data, a.out / "long", "long", counter, log, a.hard_repeat,
                                                               held_words))
    if a.examples > 0:
        stats["variants"][f"k{a.examples}"] = _tok_summary(
            write_outputs(data, a.out / f"k{a.examples}", "k3", counter, log, a.hard_repeat, held_words))
    solved = {it.task["id"] for it in taught}
    hard_base = [it for it in hard if it.teacher == "base"]
    stats["build"] = {"benchmark_tasks": len(base), "variants_tried": len(variants),
                      "tasks_kept": len(data), "kept_by_source": dict(Counter(
                          it.source if not it.source.startswith("benchmark") else "benchmark" for it in data)),
                      "families": len(set(fam.values())),
                      "largest_families": sorted(Counter(fam.values()).values(), reverse=True)[:5],
                      "task_outcomes": dict(runner.outcomes), "format": a.format, "seconds": round(time.time() - t0),
                      "files": [p.name for p in files]}
    stats["build"]["valid_only"] = {
        "files": sorted(valid_only), "tasks_held": len(held_bases),
        "dev_tasks": dict(Counter(b.split("/")[0] for b in held_bases if "/" in b and "~" not in b)),
        "examples_in_train": sum(1 for it in data if it.split == "train" and it.base in held_bases),
        "held_utterances": len(held_words), "train_tasks_dropped_saying_one": dict(dropped_words),
        "train_tasks_saying_one": sum(1 for it in data if it.split == "train" and says_held(it, held_words))}
    stats["build"]["authored"] = {
        "tasks": sum(1 for it in authored if ":synthetic:" not in it.source),
        "variants": sum(1 for it in authored if ":synthetic:" in it.source),
        "kept": {"tasks": sum(1 for it in written if ":synthetic:" not in it.source),
                 "variants": sum(1 for it in written if ":synthetic:" in it.source)},
        "files": sorted({it.source.split(":")[1] for it in authored if ":synthetic:" not in it.source})}
    stats["build"]["dropped_calls"] = dict(runner.dropped)
    tried = Counter(it.source if not it.source.startswith("benchmark") else "benchmark" for it in base + variants)
    stats["build"]["tried_by_source"] = dict(tried)
    stats["teacher"] = {"model": TEACHER_MODEL, "config": "auto, schema, k=3, default prompt (production)",
                        "hard_tasks_listed": {"base": len(hard_base), "variant": len(hard) - len(hard_base)},
                        "tasks_solved": {"base": sum(1 for it in taught if not it.source.startswith("synthetic")),
                                         "variant": sum(1 for it in taught if it.source.startswith("synthetic"))},
                        "solved_by_split": dict(Counter(it.split for it in taught)),
                        "calls_dropped": dict(TEACHER_DROPPED),
                        "replayed": {"tasks": n_taught, "still_pass": len(taught)} if not a.no_replay else None,
                        "solved_by_sample": dict(Counter(f"sample {it.examples[0].get('sample', 0)}"
                                                         for it in taught))}
    if teacher_path is not None and teacher_path.exists():
        tried_ids = set()
        for line in teacher_path.read_text(encoding="utf-8").splitlines():
            try:
                tried_ids.add(json.loads(line)["id"])
            except (ValueError, KeyError):
                pass
        stats["teacher"]["tasks_tried"] = len(tried_ids)
    n = write_valid_tasks(data, a.out / "valid_tasks.jsonl")
    nh = write_hard_tasks(hard, split, a.out / "valid_hard_tasks.jsonl", solved)
    stats["valid_tasks"] = n
    stats["valid_hard_tasks"] = nh
    (a.out / "stats.json").write_text(json.dumps(stats, indent=1) + "\n", encoding="utf-8")
    log(f"valid tasks: {n} -> {a.out / 'valid_tasks.jsonl'}; hard valid tasks: {nh} -> "
        f"{a.out / 'valid_hard_tasks.jsonl'}")
    log(f"done in {time.time() - t0:.0f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
