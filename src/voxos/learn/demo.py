"""Watch-me mode: learn a task from one demonstration, then replay it on request.

  "watch me, this is how I export a PDF from Pages"  ->  Recorder starts
  ... the user clicks File > Export To > PDF..., types a name, presses Next ...
  "done"                                              ->  Skill saved: name, trigger phrases, steps

What gets recorded is the CONTROL, not the pixel: every click is stored as a Locator (role, label, the chain of
ancestor roles/labels, its index among look-alike siblings). On replay the Locator is matched against the live
accessibility tree, so the skill survives moved windows, resized panes and small layout changes. Replay goes
through the ToolRegistry, so the SafetyPolicy and confirmation still apply to every recorded step.

Privacy rules (enforced in Recorder, tested):
  - nothing is recorded unless a Recorder is explicitly started; it stops on "done"/"stop watching"/timeout
  - secure text fields (passwords) are never recorded, not even their length
  - apps in `exclude_apps` (default: Messages, 1Password, Keychain Access, banking apps) pause recording entirely
  - recordings stay on disk under the skills directory; nothing is uploaded
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Callable, Iterable

from voxos.core.types import Action, StepResult
from voxos.executors.base import UINode

DEFAULT_EXCLUDED = ("Messages", "1Password", "1Password 7", "Bitwarden", "Keychain Access", "Passwords", "WhatsApp",
                    "Signal", "Chase", "Bank of America", "Wells Fargo", "Robinhood", "Coinbase")
SECURE_ROLES = ("secure_text_field",)
STOP_PHRASES = ("done", "stop watching", "that's it", "thats it", "finished", "end recording")
_WORD = re.compile(r"[a-z0-9]+")


# ------------------------------------------------------------------------------------------------ locating controls
@dataclass(frozen=True)
class Locator:
    role: str
    label: str
    ancestors: tuple[tuple[str, str], ...] = ()   # (role, label) from the window down to the parent
    nth: int = 0                                 # index among nodes with the same role+label in the tree
    value_hint: str = ""                         # for fields: the value at record time (only for disambiguation)

    def to_dict(self) -> dict:
        return {"role": self.role, "label": self.label, "ancestors": [list(a) for a in self.ancestors],
                "nth": self.nth, "value_hint": self.value_hint}

    @classmethod
    def from_dict(cls, d: dict) -> "Locator":
        return cls(d["role"], d.get("label", ""), tuple(tuple(a) for a in d.get("ancestors", ())), d.get("nth", 0),
                   d.get("value_hint", ""))


def _sim(a: str, b: str) -> float:
    a, b = a.strip().lower(), b.strip().lower()
    if a == b:
        return 1.0
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


def _ancestry(root: UINode) -> dict[str, tuple[tuple[str, str], ...]]:
    """path -> ancestor chain (excluding the application node and the node itself)."""
    out: dict[str, tuple[tuple[str, str], ...]] = {}

    def walk(n: UINode, chain: tuple[tuple[str, str], ...]):
        out[n.path] = chain
        nxt = chain if n.role == "application" else chain + ((n.role, n.label),)
        for c in n.children:
            walk(c, nxt)

    walk(root, ())
    return out


def locator_for(root: UINode, path: str) -> Locator:
    """Build a Locator for the node at `path` in a tree snapshot."""
    chains = _ancestry(root)
    target = next((n for n in root.walk() if n.path == path), None)
    if target is None:
        raise KeyError(f"no node at path {path!r}")
    twins = [n for n in root.walk() if n.role == target.role and n.label == target.label]
    nth = next(i for i, n in enumerate(twins) if n.path == path)
    hint = target.value if target.role in ("text_field", "text_area", "combo_box") else ""
    return Locator(target.role, target.label, chains.get(path, ()), nth, hint[:80])


def score(loc: Locator, node: UINode, chain: tuple[tuple[str, str], ...]) -> float:
    """0..1 how well a live node matches a recorded Locator. Role must match; label carries most weight."""
    if node.role != loc.role:
        return 0.0
    label = _sim(loc.label, node.label) if (loc.label or node.label) else 0.6
    if loc.ancestors and chain:
        # compare the ancestor chains from the nearest parent outwards
        pairs = list(zip(reversed(loc.ancestors), reversed(chain)))
        anc = sum((0.5 * (r1 == r2) + 0.5 * _sim(l1, l2)) for (r1, l1), (r2, l2) in pairs) / max(len(loc.ancestors),
                                                                                                    len(chain))
    else:
        anc = 0.5
    s = 0.7 * label + 0.3 * anc
    return s * (1.0 if node.enabled else 0.8)


@dataclass(frozen=True)
class Match:
    node: UINode
    score: float
    margin: float   # best minus second best; small margin = ambiguous


def find(root: UINode, loc: Locator, threshold: float = 0.72) -> Match | None:
    """Best live node for a Locator, or None if nothing is close enough. Ties are broken by the recorded nth."""
    chains = _ancestry(root)
    scored = [(score(loc, n, chains[n.path]), i, n) for i, n in enumerate(root.walk())]
    scored = [t for t in scored if t[0] > 0]
    if not scored:
        return None
    best = max(s for s, _, _ in scored)
    if best < threshold:
        return None
    top = [t for t in scored if best - t[0] < 1e-9]
    pick = top[min(loc.nth, len(top) - 1)] if len(top) > 1 else top[0]
    rest = [s for s, _, n in scored if n is not pick[2]]
    margin = best - max(rest) if rest else best
    return Match(pick[2], best, margin)


# ------------------------------------------------------------------------------------------------ recording
@dataclass
class DemoStep:
    kind: str                      # open_app | click | set_field | type | keys | open_url
    app: str = ""
    locator: Locator | None = None
    value: str = ""
    param: str | None = None       # name of a parameter this value was lifted into, e.g. "name"
    ts: float = 0.0

    def to_dict(self) -> dict:
        d = {"kind": self.kind, "app": self.app, "value": self.value, "param": self.param, "ts": self.ts}
        d["locator"] = self.locator.to_dict() if self.locator else None
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "DemoStep":
        loc = Locator.from_dict(d["locator"]) if d.get("locator") else None
        return cls(d["kind"], d.get("app", ""), loc, d.get("value", ""), d.get("param"), d.get("ts", 0.0))


@dataclass
class Skill:
    name: str
    triggers: list[str]
    steps: list[DemoStep]
    params: list[str] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    uses: int = 0
    successes: int = 0

    def to_dict(self) -> dict:
        return {"name": self.name, "triggers": self.triggers, "params": self.params, "created_at": self.created_at,
                "uses": self.uses, "successes": self.successes, "steps": [s.to_dict() for s in self.steps]}

    @classmethod
    def from_dict(cls, d: dict) -> "Skill":
        return cls(d["name"], list(d["triggers"]), [DemoStep.from_dict(s) for s in d["steps"]], list(d.get("params", [])),
                   d.get("created_at", 0.0), d.get("uses", 0), d.get("successes", 0))


class Recorder:
    """Turns a stream of raw UI events into DemoSteps, applying the privacy rules.

    Event sources (learn/mac_recorder.py on a real Mac, or tests) call:
      on_app(app)                         app became frontmost
      on_press(app, tree, path)           user clicked the node at `path` in `tree`
      on_value(app, tree, path, value)    a field's value changed (typing settled)
      on_keys(app, combo)                 a shortcut with a modifier (cmd+s), or return / escape / tab
    """

    def __init__(self, task: str, exclude_apps: Iterable[str] = DEFAULT_EXCLUDED, clock: Callable[[], float] = time.time,
                 max_steps: int = 200):
        self.task = task.strip()
        self.exclude = {a.lower() for a in exclude_apps}
        self.clock = clock
        self.max_steps = max_steps
        self.steps: list[DemoStep] = []
        self.dropped: dict[str, int] = {"excluded_app": 0, "secure_field": 0, "overflow": 0}
        self.active = True
        self._last_app: str | None = None

    def _ok(self, app: str) -> bool:
        if not self.active:
            return False
        if app.lower() in self.exclude:
            self.dropped["excluded_app"] += 1
            return False
        if len(self.steps) >= self.max_steps:
            self.dropped["overflow"] += 1
            return False
        return True

    def on_app(self, app: str) -> None:
        if not self._ok(app) or app == self._last_app:
            return
        self._last_app = app
        self.steps.append(DemoStep("open_app", app, ts=self.clock()))

    def _ensure_app(self, app: str) -> None:
        if app != self._last_app:
            self.on_app(app)

    def on_press(self, app: str, tree: UINode, path: str) -> None:
        if not self._ok(app):
            return
        node = next((n for n in tree.walk() if n.path == path), None)
        if node is None:
            return
        if node.role in SECURE_ROLES:
            self.dropped["secure_field"] += 1
            return
        self._ensure_app(app)
        if node.role in ("text_field", "text_area", "combo_box"):
            return   # focusing a field is implied by the set_field that follows
        self.steps.append(DemoStep("click", app, locator_for(tree, path), ts=self.clock()))

    def on_value(self, app: str, tree: UINode, path: str, value: str) -> None:
        if not self._ok(app):
            return
        node = next((n for n in tree.walk() if n.path == path), None)
        if node is None or node.role in SECURE_ROLES:
            self.dropped["secure_field"] += node is not None
            return
        self._ensure_app(app)
        loc = locator_for(tree, path)
        loc = Locator(loc.role, loc.label, loc.ancestors, loc.nth, "")   # never keep the typed value in the locator
        prev = self.steps[-1] if self.steps else None
        if prev and prev.kind == "set_field" and prev.app == app and prev.locator == loc:
            prev.value, prev.ts = value, self.clock()   # typing settles into one step
            return
        self.steps.append(DemoStep("set_field", app, loc, value, ts=self.clock()))

    def on_keys(self, app: str, combo: str) -> None:
        if not self._ok(app):
            return
        self._ensure_app(app)
        self.steps.append(DemoStep("keys", app, value=combo, ts=self.clock()))

    def stop(self) -> Skill:
        self.active = False
        name, triggers = task_name(self.task)
        steps = list(self.steps)
        params = lift_params(self.task, steps)
        return Skill(name, triggers, steps, params)


# ------------------------------------------------------------------------------------------------ naming and params
_LEAD = re.compile(r"^(?:ok(?:ay)?\s+|so\s+|hey\s+)*(?:watch\s+me[,.]?\s*)?(?:this\s+is\s+how\s+(?:i|you|to)\s+|"
                   r"here'?s\s+how\s+(?:i|you|to)\s+|i'?ll\s+show\s+you\s+how\s+to\s+|learn\s+how\s+to\s+)?", re.I)


def task_name(spoken: str) -> tuple[str, list[str]]:
    """'watch me, this is how I export a PDF from Pages' -> ('export a pdf from pages', [that, ...])."""
    core = _LEAD.sub("", spoken.strip()).strip(" .,!?").lower()
    core = core or "untitled skill"
    triggers = [core]
    if core.startswith(("a ", "the ")):
        triggers.append(core.split(" ", 1)[1])
    return core, triggers


def lift_params(task: str, steps: list[DemoStep]) -> list[str]:
    """Typed values that look like data (not boilerplate) become parameters the user can change on replay.

    A typed value becomes parameter `p{i}`, and also gets a friendlier name when the task mentions a slot word
    right before it ("called X", "named X", "to X"). On replay, the matcher fills params from the new utterance.
    """
    params: list[str] = []
    for s in steps:
        if s.kind == "set_field" and s.value.strip():
            name = (s.locator.label.lower().strip() if s.locator and s.locator.label else "") or f"p{len(params)}"
            name = re.sub(r"[^a-z0-9]+", "_", name).strip("_") or f"p{len(params)}"
            while name in params:
                name += "_"
            s.param = name
            params.append(name)
    return params


# ------------------------------------------------------------------------------------------------ library
class SkillLibrary:
    def __init__(self, directory: str | Path):
        self.dir = Path(directory).expanduser()
        self._skills: dict[str, Skill] = {}
        for p in sorted(self.dir.glob("*.json")) if self.dir.is_dir() else ():
            try:
                s = Skill.from_dict(json.loads(p.read_text()))
                self._skills[s.name] = s
            except (ValueError, KeyError):
                continue

    @staticmethod
    def _file(name: str) -> str:
        return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:80] + ".json"

    def save(self, skill: Skill) -> Path:
        self._skills[skill.name] = skill
        from voxos.core.privacy import kept_private_obj, write_private
        p = self.dir / self._file(skill.name)
        # 0600: a skill holds what was typed; never a secret read from sensitive data (D112)
        write_private(p, json.dumps(kept_private_obj(skill.to_dict()), indent=1))
        return p

    def delete(self, name: str) -> bool:
        s = self._skills.pop(name, None)
        if s:
            (self.dir / self._file(name)).unlink(missing_ok=True)
        return s is not None

    def all(self) -> list[Skill]:
        return list(self._skills.values())

    def match(self, utterance: str, threshold: float = 0.75) -> tuple[Skill, float] | None:
        """Best skill whose trigger matches the utterance (word overlap + fuzzy ratio)."""
        u = " ".join(_WORD.findall(utterance.lower()))
        uw = set(u.split())
        best: tuple[Skill, float] | None = None
        for s in self._skills.values():
            for t in s.triggers:
                tw = set(_WORD.findall(t))
                if not tw:
                    continue
                cover = len(tw & uw) / len(tw)
                sc = 0.6 * cover + 0.4 * SequenceMatcher(None, t, u).ratio()
                if best is None or sc > best[1]:
                    best = (s, sc)
        return best if best and best[1] >= threshold else None


# ------------------------------------------------------------------------------------------------ replay
@dataclass
class ReplayReport:
    skill: str
    ok: bool
    steps: list[StepResult]
    failed_at: int | None = None
    reason: str = ""


class Replayer:
    """Re-runs a Skill through the ToolRegistry, re-finding each control in the live UI and checking it worked."""

    def __init__(self, registry, backend, sleep: Callable[[float], None] = time.sleep, settle_s: float = 0.4,
                 retries: int = 2):
        self.registry, self.backend, self.sleep = registry, backend, sleep
        self.settle_s, self.retries = settle_s, retries

    def _locate(self, app: str, loc: Locator) -> Match | None:
        for attempt in range(self.retries + 1):
            m = find(self.backend.ui_tree(app), loc)
            if m:
                return m
            self.sleep(self.settle_s)
        return None

    def run(self, skill: Skill, params: dict[str, str] | None = None) -> ReplayReport:
        params = params or {}
        results: list[StepResult] = []
        for i, step in enumerate(skill.steps):
            if step.kind == "open_app":
                act = Action("open_app", {"name": step.app}, why=f"skill '{skill.name}' step {i + 1}")
            elif step.kind == "keys":
                act = Action("press_keys", {"keys": step.value}, why=f"skill '{skill.name}' step {i + 1}")
            elif step.kind in ("click", "set_field"):
                m = self._locate(step.app, step.locator)
                if m is None:
                    return ReplayReport(skill.name, False, results, i,
                                        f"could not find '{step.locator.label}' ({step.locator.role}) in {step.app}")
                if step.kind == "click":
                    act = Action("click", {"app": step.app, "path": m.node.path}, why=f"skill '{skill.name}' step {i + 1}")
                else:
                    value = params.get(step.param, step.value) if step.param else step.value
                    act = Action("set_field", {"app": step.app, "path": m.node.path, "value": value},
                                 why=f"skill '{skill.name}' step {i + 1}")
            else:
                return ReplayReport(skill.name, False, results, i, f"unknown step kind {step.kind}")
            r = self.registry.execute(act)
            results.append(r)
            if not r.ok:
                return ReplayReport(skill.name, False, results, i, r.error or ("skipped" if r.skipped else "failed"))
            if step.kind == "set_field" and not self._verify_value(step, act.args["value"]):
                return ReplayReport(skill.name, False, results, i, f"'{step.locator.label}' did not take the value")
        skill.uses += 1
        skill.successes += 1
        return ReplayReport(skill.name, True, results)

    def _verify_value(self, step: DemoStep, value: str) -> bool:
        m = find(self.backend.ui_tree(step.app), step.locator)
        return m is not None and m.node.value == value


# ------------------------------------------------------------------------------------------------ training data
def grounding_examples(skill: Skill, trees: dict[int, UINode]) -> list[dict]:
    """(instruction, serialized tree, target path) rows for training a UI-grounding model from demonstrations.

    `trees[i]` is the tree the user saw at step i. Rows go to data/grounding/*.jsonl.
    """
    from voxos.executors.registry import format_tree
    rows = []
    for i, s in enumerate(skill.steps):
        if s.kind not in ("click", "set_field") or i not in trees or s.locator is None:
            continue
        m = find(trees[i], s.locator)
        if m is None:
            continue
        verb = "click" if s.kind == "click" else "fill"
        rows.append({"task": skill.name, "instruction": f"{verb} '{s.locator.label}' ({s.locator.role}) in {s.app}",
                     "tree": format_tree(trees[i], budget=4000), "target": m.node.path})
    return rows


def is_stop_phrase(text: str) -> bool:
    t = " ".join(_WORD.findall(text.lower()))
    return any(t == p or t.endswith(" " + p) for p in (" ".join(_WORD.findall(s)) for s in STOP_PHRASES))


__all__ = ["Locator", "locator_for", "find", "Match", "DemoStep", "Skill", "Recorder", "SkillLibrary", "Replayer",
           "ReplayReport", "task_name", "lift_params", "grounding_examples", "is_stop_phrase", "DEFAULT_EXCLUDED"]
