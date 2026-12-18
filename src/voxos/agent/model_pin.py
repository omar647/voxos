"""The planner model, pinned: which Ollama model VoxOS plans with, by digest, checked before use, switched only
through a gate, rolled back in one command (docs/SECURITY.md, Model-update reliability).

~/.voxos/planner.json (0600):
    {"current": {"model": "voxos-planner", "digest": "sha256-hex", "prompt": "compact", "output_format": "schema-why",
                 "examples": 0, "scores": {"blind4": 470, ...}, "pinned_at": 1797..., "note": "..."},
     "history": [<earlier "current" entries, newest last>]}

Resolution (`planner_settings`): VOXOS_OLLAMA_MODEL / VOXOS_PROMPT / VOXOS_OLLAMA_FORMAT / VOXOS_PLAN_EXAMPLES when
set (explicit, as before), else the pin, else the defaults (qwen2.5:7b, default prompt, schema, k=3; D13). A pinned
digest is checked against Ollama's /api/tags: weights swapped under the same name (an `ollama create` / `pull` over
it) make the planner unavailable, so VoxOS runs on the rules and says why, instead of planning with a model nobody
gated. `verify_planner` adds a probe request that must come back as a plan of known tools.

Nothing here pulls, creates or deletes an Ollama model; it only reads /api/tags and makes one chat call (the probe).
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

DEFAULTS = {"model": "qwen2.5:7b", "prompt": "default", "output_format": "schema", "examples": 3}
PROBE = "open safari"


def pin_path() -> Path:
    return Path(os.environ.get("VOXOS_PLANNER_PIN") or Path(os.path.expanduser("~")) / ".voxos" / "planner.json")


@dataclass
class PlannerPin:
    model: str
    digest: str | None = None
    prompt: str = "default"
    output_format: str = "schema"
    examples: int = 3
    scores: dict = field(default_factory=dict)
    pinned_at: float = 0.0
    note: str = ""

    @classmethod
    def from_dict(cls, d: dict) -> "PlannerPin":
        keys = cls.__dataclass_fields__
        return cls(**{k: v for k, v in (d or {}).items() if k in keys})


def load(path: Path | None = None) -> dict:
    p = path or pin_path()
    try:
        d = json.loads(p.read_text())
    except (OSError, ValueError):
        return {"current": None, "history": []}
    if not isinstance(d, dict):
        return {"current": None, "history": []}
    return {"current": d.get("current"), "history": list(d.get("history") or [])}


def _save(d: dict, path: Path | None = None) -> None:
    from voxos.core.privacy import write_private
    write_private(path or pin_path(), json.dumps(d, indent=1) + "\n")


def current(path: Path | None = None) -> PlannerPin | None:
    c = load(path)["current"]
    return PlannerPin.from_dict(c) if isinstance(c, dict) and c.get("model") else None


def promote(pin: PlannerPin, path: Path | None = None) -> None:
    """Make `pin` the planner; the one it replaces goes on the history (for rollback)."""
    d = load(path)
    if d["current"]:
        d["history"].append(d["current"])
    pin.pinned_at = pin.pinned_at or time.time()
    d["current"] = asdict(pin)
    d["history"] = d["history"][-20:]
    _save(d, path)


def rollback(path: Path | None = None) -> PlannerPin | None:
    """Put the previous pin back (None: nothing to roll back to; with no history the pin is removed, which means the
    defaults)."""
    d = load(path)
    if not d["current"]:
        return None
    d["current"] = d["history"].pop() if d["history"] else None
    _save(d, path)
    return PlannerPin.from_dict(d["current"]) if d["current"] else PlannerPin(**{**DEFAULTS, "note": "defaults"})


def planner_settings(env: dict | None = None, path: Path | None = None) -> dict:
    """model, digest, prompt, output_format, examples: explicit env first, then the pin, then the defaults. A digest
    is only enforced for the pinned model (an env override of the model drops it)."""
    env = os.environ if env is None else env
    pin = current(path)
    out: dict[str, Any] = dict(DEFAULTS, digest=None)
    if pin is not None:
        out.update(model=pin.model, digest=pin.digest, prompt=pin.prompt, output_format=pin.output_format,
                   examples=pin.examples)
    if env.get("VOXOS_OLLAMA_MODEL"):
        if env["VOXOS_OLLAMA_MODEL"] != out["model"]:
            out["digest"] = None
        out["model"] = env["VOXOS_OLLAMA_MODEL"]
    if env.get("VOXOS_PROMPT"):
        out["prompt"] = env["VOXOS_PROMPT"]
    if env.get("VOXOS_OLLAMA_FORMAT"):
        out["output_format"] = env["VOXOS_OLLAMA_FORMAT"]
    if env.get("VOXOS_PLAN_EXAMPLES") not in (None, ""):
        out["examples"] = int(env["VOXOS_PLAN_EXAMPLES"] or 0)
    return out


# ------------------------------------------------------------------------------------------------ Ollama reads
def installed(host: str = "http://localhost:11434", client=None, timeout: float = 10.0) -> dict[str, str]:
    """{model name: digest} from /api/tags ({} when Ollama doesn't answer). Read-only."""
    import httpx
    cl = client or httpx.Client(timeout=timeout)
    try:
        r = cl.get(f"{host.rstrip('/')}/api/tags", timeout=timeout)
        models = r.json().get("models", []) if r.status_code == 200 else []
    except Exception:
        return {}
    return {str(m.get("name")): str(m.get("digest") or "") for m in models if m.get("name")}


def digest_of(model: str, tags: dict[str, str]) -> str | None:
    for name in (model, f"{model}:latest"):
        if name in tags:
            return tags[name] or None
    return None


def same_digest(a: str | None, b: str | None) -> bool:
    """Digests match (sha256 prefixes allowed: 'sha256:' / short forms)."""
    if not a or not b:
        return False
    a, b = a.split(":")[-1].lower(), b.split(":")[-1].lower()
    n = min(len(a), len(b))
    return n >= 12 and a[:n] == b[:n]


@dataclass
class Check:
    ok: bool
    reason: str
    digest: str | None = None


def verify_planner(planner, digest: str | None = None, probe: bool = True, tags: dict | None = None) -> Check:
    """Is the planner's model there, the pinned one (digest), and does it answer a probe request with a valid plan?"""
    from voxos.core.tools import TOOLS
    tags = installed(planner.host, planner.client) if tags is None else tags
    if not tags:
        return Check(False, f"Ollama isn't answering at {planner.host}")
    have = digest_of(planner.model, tags)
    if have is None and planner.model not in tags and f"{planner.model}:latest" not in tags:
        return Check(False, f"the planner model {planner.model} isn't installed in Ollama")
    if digest and not same_digest(digest, have):
        return Check(False, f"{planner.model} in Ollama isn't the pinned model (digest {str(have)[:12]}, pinned "
                            f"{digest[:12]}); run `voxos model check` or the gate before using it", have)
    if not probe:
        return Check(True, "installed" + (", digest matches the pin" if digest else ""), have)
    try:
        from voxos.core.context import Context
        plan = planner.plan(PROBE, None, Context(), None)
    except Exception as e:
        return Check(False, f"{planner.model} didn't answer a test request with a plan ({type(e).__name__}: {e})", have)
    acts = list(getattr(plan, "actions", None) or [])
    bad = [a.tool for a in acts if a.tool not in TOOLS]
    if not acts or bad:
        return Check(False, f"{planner.model} answered a test request with no valid plan"
                            + (f" (unknown tools: {', '.join(bad)})" if bad else ""), have)
    return Check(True, f"answers with valid plans ({', '.join(a.tool for a in acts)} for {PROBE!r})", have)
