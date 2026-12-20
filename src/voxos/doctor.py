"""`voxos doctor --json`: the backend's health as one JSON object, for front ends (the macOS app's onboarding).
Schema `voxos.doctor` v1, documented in docs/CLI_JSON.md.

Everything here only looks: no permission is requested (AXIsProcessTrusted, CGPreflightScreenCaptureAccess and
AVCaptureDevice authorizationStatus never prompt), the microphone is never opened (the input device is only named),
Ollama is asked for /api/tags and nothing else (no model is loaded, pulled or deleted), and no component is imported
to find out whether it is installed (importlib.util.find_spec). macOS attributes the permission answers to the
process that started voxos: the app when the app runs it, the terminal when you do.

Every probe is a field of `Probes`, so tests pass fakes and nothing real is touched.
"""

from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

SCHEMA = "voxos.doctor"
VERSION = 1
OLLAMA_HOST = "http://localhost:11434"
INSTALL = Path(__file__).resolve().parents[2]          # the VoxOS folder (src/voxos/doctor.py -> ../..)
PERMISSION_STATES = ("granted", "denied", "not_determined", "restricted", "unknown")


# ------------------------------------------------------------------------------------------------ real probes
def _accessibility() -> str:
    try:
        from ApplicationServices import AXIsProcessTrusted       # no prompt (the ...WithOptions form prompts)
    except Exception:
        return "unknown"
    try:
        return "granted" if AXIsProcessTrusted() else "denied"
    except Exception:
        return "unknown"


def _screen_recording() -> str:
    try:
        from Quartz import CGPreflightScreenCaptureAccess        # no prompt (CGRequest... prompts)
    except Exception:
        return "unknown"
    try:
        return "granted" if CGPreflightScreenCaptureAccess() else "denied"
    except Exception:
        return "unknown"


_AV_STATUS = {0: "not_determined", 1: "restricted", 2: "denied", 3: "granted"}


def _microphone() -> str:
    """AVCaptureDevice authorizationStatusForMediaType: AVMediaTypeAudio ("soun"). Reads the status only; never
    requestAccess, never opens the device."""
    try:
        import objc
        from Foundation import NSBundle
        b = NSBundle.bundleWithPath_("/System/Library/Frameworks/AVFoundation.framework")
        if b is None or not b.load():
            return "unknown"
        dev = objc.lookUpClass("AVCaptureDevice")
        return _AV_STATUS.get(int(dev.authorizationStatusForMediaType_("soun")), "unknown")
    except Exception:
        return "unknown"


def _input_device() -> str | None:
    """The default input device's name (PortAudio lists devices; no stream is opened)."""
    import sounddevice as sd
    dev = sd.query_devices(kind="input")
    return str(dev.get("name", dev)) if dev else None


def _ollama_tags() -> dict[str, str] | None:
    """{name: digest} from /api/tags, None when Ollama doesn't answer. Read-only."""
    import httpx
    try:
        r = httpx.get(f"{OLLAMA_HOST}/api/tags", timeout=1.5)
        if r.status_code != 200:
            return None
        models = r.json().get("models", []) or []
    except Exception:
        return None
    return {str(m.get("name")): str(m.get("digest") or "") for m in models if m.get("name")}


def _find_spec(name: str) -> bool:
    import importlib.util
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


@dataclass
class Probes:
    accessibility: Callable[[], str] = _accessibility
    screen_recording: Callable[[], str] = _screen_recording
    microphone: Callable[[], str] = _microphone
    input_device: Callable[[], str | None] = _input_device
    ollama_tags: Callable[[], dict | None] = _ollama_tags
    find_spec: Callable[[str], bool] = _find_spec
    which: Callable[[str], str | None] = shutil.which
    api_key: Callable[[], tuple[str, bool, str]] | None = None     # cli.api_key_check (the source, never the key)
    env: dict = field(default_factory=lambda: dict(os.environ))
    install: Path = INSTALL
    cwd: Path | None = None


# ------------------------------------------------------------------------------------------------ the report
def _check(cid: str, title: str, kind: str, ok: bool, required: bool, detail: str,
           fix: str | None = None) -> dict:
    return {"id": cid, "title": title, "kind": kind, "ok": bool(ok), "required": bool(required), "detail": detail,
            "fix": fix}


def _perm(state: Any) -> str:
    s = str(state or "unknown")
    return s if s in PERMISSION_STATES else "unknown"


def _path(p: Path | str) -> dict:
    p = Path(p)
    return {"path": str(p), "exists": p.exists()}


def _planner(probes: Probes, tags: dict | None) -> tuple[dict, dict]:
    from voxos.agent import model_pin as mp
    env = probes.env
    path = Path(env["VOXOS_PLANNER_PIN"]) if env.get("VOXOS_PLANNER_PIN") else \
        Path(env.get("HOME") or os.path.expanduser("~")) / ".voxos" / "planner.json"
    pin = mp.current(path)
    s = mp.planner_settings(env, path)
    source = "env" if env.get("VOXOS_OLLAMA_MODEL") and (pin is None or env["VOXOS_OLLAMA_MODEL"] != pin.model) \
        else ("pin" if pin is not None else "defaults")
    model, want = s["model"], s["digest"]
    have = mp.digest_of(model, tags) if tags else None
    installed = bool(tags) and (have is not None or model in tags or f"{model}:latest" in tags)
    digest_ok = None if not want else (installed and mp.same_digest(want, have))
    info = {"model": model, "source": source, "pinned": pin is not None, "pin_file": str(path),
            "digest": want, "installed": installed, "installed_digest": have, "digest_ok": digest_ok,
            "prompt": s["prompt"], "output_format": s["output_format"], "examples": s["examples"]}
    if tags is None:
        ok, detail = False, f"Ollama isn't answering at {OLLAMA_HOST}"
        fix = "ollama serve   # or open the Ollama app"
    elif not installed:
        ok, detail = False, f"the planner model {model} isn't installed in Ollama"
        fix = f"ollama pull {model}" if source == "defaults" or not pin else \
            "voxos model rollback   # or install the pinned model again and run scripts/model_gate.py"
    elif want and not digest_ok:
        ok = False
        detail = (f"{model} in Ollama isn't the pinned model (digest {str(have)[:12]}, pinned {want[:12]}); "
                  "VoxOS plans with the rules until it is")
        fix = "voxos model check   # then scripts/model_gate.py, or voxos model rollback"
    else:
        ok = True
        detail = f"{model} installed" + (", digest matches the pin" if want else " (no digest pinned)")
        fix = None
    return info, _check("planner_model", "Planner model", "model", ok, False, detail, fix)


def report(probes: Probes | None = None) -> dict:
    """The doctor's findings as a dict (schema voxos.doctor v1). Never raises for a failing probe: it becomes a
    failed check."""
    pr = probes or Probes()
    checks: list[dict] = []

    perms = {"accessibility": _perm(_safe(pr.accessibility, "unknown")),
             "microphone": _perm(_safe(pr.microphone, "unknown")),
             "screen_recording": _perm(_safe(pr.screen_recording, "unknown")),
             "automation": "unknown"}
    pane = "System Settings > Privacy & Security > "
    for key, title, required, where in (("accessibility", "Accessibility permission", True, "Accessibility"),
                                        ("microphone", "Microphone permission", True, "Microphone"),
                                        ("screen_recording", "Screen Recording permission", False,
                                         "Screen Recording")):
        st = perms[key]
        checks.append(_check(key, title, "permission", st == "granted", required,
                             {"granted": "granted", "denied": "not granted", "not_determined": "not asked yet",
                              "restricted": "restricted on this Mac", "unknown": "couldn't be read"}[st],
                             None if st == "granted" else f"{pane}{where}: enable VoxOS (or your terminal)"))

    try:
        dev = pr.input_device()
        dev_err = None
    except Exception as e:
        dev, dev_err = None, f"{type(e).__name__}: {e}"
    checks.append(_check("input_device", "Microphone input", "audio", dev is not None, True,
                         dev if dev else (dev_err or "no input device"),
                         None if dev else "connect a microphone, or choose one in System Settings > Sound > Input"))

    tags = _safe(pr.ollama_tags, None)
    checks.append(_check("ollama", "Ollama", "service", tags is not None, False,
                         (f"answering, models: {', '.join(sorted(tags)) or 'none'}" if tags is not None
                          else f"not answering at {OLLAMA_HOST} (the rules planner works without it)"),
                         None if tags is not None else "ollama serve   # or open the Ollama app"))
    planner, pcheck = _planner(pr, tags)
    checks.append(pcheck)

    if pr.api_key is not None:
        name, ok, detail = _safe(pr.api_key, ("Claude API key", False, "couldn't check"))
        checks.append(_check("api_key", name, "config", ok, False, detail,
                             None if ok else "security add-generic-password -s voxos-anthropic -a \"$USER\" -w"))

    router = pr.install / "models" / "router"
    has_router = router.is_dir() and any(router.iterdir())
    checks.append(_check("router_model", "Router model", "component", has_router, False,
                         str(router) if has_router else f"missing {router} (requests go to the planners)",
                         None if has_router else "PYTHONPATH=src .venv/bin/python scripts/train_router.py"))
    whisper = bool(_safe(lambda: pr.find_spec("mlx_whisper"), False))
    checks.append(_check("mlx_whisper", "mlx-whisper (speech)", "component", whisper, True,
                         "installed" if whisper else "not installed",
                         None if whisper else "uv pip install --python .venv/bin/python mlx-whisper"))
    vosk_dir = Path(pr.env.get("VOXOS_VOSK_MODEL") or
                    Path(pr.env.get("HOME") or os.path.expanduser("~")) / ".voxos" / "models" /
                    "vosk-model-small-en-us-0.15")
    vosk = bool(_safe(lambda: pr.find_spec("vosk"), False))
    vosk_model = (vosk_dir / "am").exists()
    checks.append(_check("vosk", "Vosk (game mode)", "component", vosk and vosk_model, False,
                         "installed, model present" if vosk and vosk_model else
                         ("not installed" if not vosk else f"the model downloads on first game-mode listen to {vosk_dir}"),
                         "uv pip install --python .venv/bin/python vosk" if not vosk else None))
    say = _safe(lambda: pr.which("say"), None)
    checks.append(_check("say", "say (speech output)", "component", bool(say), True, say or "not found", None))

    home = Path(pr.env.get("HOME") or os.path.expanduser("~")) / ".voxos"
    paths = {"install": _path(pr.install), "voxos_home": _path(home), "config": _path(home / "config.json"),
             "planner_pin": _path(planner["pin_file"]), "router_model": _path(router), "vosk_model": _path(vosk_dir)}
    paths.update(_store_paths(pr, home))

    return {"v": VERSION, "schema": SCHEMA, "ok": all(c["ok"] for c in checks if c["required"]),
            "voxos": _version(), "python": {"version": sys.version.split()[0], "executable": sys.executable},
            "checks": checks, "permissions": perms, "input_device": dev, "planner": planner,
            "ollama": {"reachable": tags is not None, "host": OLLAMA_HOST, "models": sorted(tags or {})},
            "paths": paths}


def _store_paths(pr: Probes, home: Path) -> dict:
    """Where the backend's stores are (core/retention.py), relative ones against the folder voxos runs in. Only their
    existence is looked at; ~/.voxos/locked is not a store and is never listed."""
    from voxos.core.retention import DEFAULT_STORES
    out = {}
    base = pr.cwd or Path.cwd()
    for s in DEFAULT_STORES:
        p = s.path
        if s.name == "audit" and pr.env.get("VOXOS_AUDIT_DIR"):
            p = pr.env["VOXOS_AUDIT_DIR"]
        if s.name == "skills" and pr.env.get("VOXOS_SKILLS"):
            p = pr.env["VOXOS_SKILLS"]
        if p.startswith("~/.voxos/"):
            q = home / p[len("~/.voxos/"):]
        else:
            q = Path(os.path.expanduser(p))
            q = q if q.is_absolute() else base / q
        out[s.name] = _path(q)
    return out


def _version() -> str:
    try:
        from voxos import __version__
        return str(__version__)
    except Exception:
        return "unknown"


def _safe(fn: Callable[[], Any], default: Any) -> Any:
    try:
        return fn()
    except Exception:
        return default
