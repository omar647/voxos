"""What VoxOS keeps on disk, for how long, and how to see and clear it (`voxos privacy`).

    stores = default_stores()                 # every place VoxOS writes data about the user (below)
    report(stores)                            # [{name, path, files, bytes, oldest, days, max_mb, ...}]
    prune(stores)                             # apply the retention policy: too old, then too big (oldest first)
    clear(stores, ["sessions", "audit"])      # delete what those stores hold

Default policy (docs/SECURITY.md "Data retention"; override per store in ~/.voxos/config.json, e.g.
{"retention": {"sessions": {"days": 14, "max_mb": 20}}}; "days": null keeps a store until it is cleared):

| store       | where                          | what                                                   | kept      | cap    |
|-------------|--------------------------------|--------------------------------------------------------|-----------|--------|
| sessions    | logs/sessions/*.jsonl          | what was said and done, per request (router retraining) | 30 days   | 50 MB  |
| audit       | logs/audit/*.jsonl             | every action and the safety decision on it              | 30 days   | 100 MB |
| retrain_log | logs/retrain.log               | the nightly retrain's output                            | 30 days   | 5 MB   |
| context     | ~/.voxos/last_context.json     | what the last one-shot command referred to              | 1 day     |        |
| mic_test    | ~/.voxos/mic_test/             | recordings of your voice and what you read (mic-test)   | 30 days   |        |
| selfcheck   | ~/.voxos/selfcheck.txt         | the last live self-check report                         | 30 days   |        |
| skills      | ~/.voxos/skills/ (Mac)         | tasks you taught VoxOS (watch-me)                       | until cleared |    |

Relative paths are where the writers put them: the folder VoxOS was started from. Pruning runs when a real (Mac)
session starts; `voxos privacy prune` runs it by hand. Settings (~/.voxos/config.json, the planner pin
~/.voxos/planner.json) and downloaded models are not personal data and are not stores.

~/.voxos/locked is never listed, read or touched by anything here (it holds the hidden benchmark sets): a store
whose path is in it, or a file that resolves into it, is refused.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

DAY = 86400.0


def voxos_home() -> Path:
    return Path(os.path.expanduser("~")) / ".voxos"


def locked_dir() -> Path:
    return voxos_home() / "locked"


@dataclass(frozen=True)
class Store:
    name: str
    path: str               # a folder (its files directly inside) or one file; ~ and relative paths allowed
    what: str
    days: float | None      # files older than this are pruned (None: kept until cleared)
    max_mb: float | None = None   # the folder's total size cap (oldest files go first)
    pattern: str = "*"
    in_all: bool = True     # cleared by `voxos privacy clear --all`

    def resolved(self, base: str | os.PathLike | None = None) -> Path:
        p = Path(os.path.expanduser(self.path))
        if not p.is_absolute():
            p = Path(base or os.getcwd()) / p
        return p


DEFAULT_STORES: tuple[Store, ...] = (
    Store("sessions", "logs/sessions", "what you said and what VoxOS did, one line per request", 30, 50, "*.jsonl"),
    Store("audit", "logs/audit", "every action and the safety decision on it", 30, 100, "*.jsonl"),
    Store("retrain_log", "logs/retrain.log", "the nightly retrain's output", 30, 5),
    Store("context", "~/.voxos/last_context.json", "what the last one-shot command referred to", 1),
    Store("mic_test", "~/.voxos/mic_test", "recordings of your voice and what you read (mic-test)", 30),
    Store("selfcheck", "~/.voxos/selfcheck.txt", "the last live self-check report", 30),
    Store("skills", "~/.voxos/skills", "tasks you taught VoxOS (watch-me mode)", None, None, "*.json"),
)


class LockedPathError(PermissionError):
    pass


def _inside(p: Path, root: Path) -> bool:
    try:
        rp, rr = os.path.realpath(p), os.path.realpath(root)
    except OSError:
        return True
    return rp == rr or rp.startswith(rr.rstrip("/") + "/")


def check_not_locked(p: Path) -> None:
    """Refuse any path in ~/.voxos/locked (or that resolves into it through a link)."""
    if _inside(p, locked_dir()):
        raise LockedPathError(f"{p} is in ~/.voxos/locked, which VoxOS never touches")


def load_overrides(config: Path | None = None) -> dict:
    path = config or voxos_home() / "config.json"
    try:
        d = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    r = d.get("retention") if isinstance(d, dict) else None
    return r if isinstance(r, dict) else {}


def default_stores(overrides: dict | None = None, sessions_dir: str | None = None,
                   skills_dir: str | None = None) -> list[Store]:
    """The stores with the user's overrides ({"sessions": {"days": 14, "max_mb": 20}}) applied."""
    ov = load_overrides() if overrides is None else overrides
    out = []
    for s in DEFAULT_STORES:
        if s.name == "sessions" and sessions_dir:
            s = replace(s, path=sessions_dir)
        if s.name == "audit" and os.environ.get("VOXOS_AUDIT_DIR"):
            s = replace(s, path=os.environ["VOXOS_AUDIT_DIR"])     # where AuditLog writes (executors/audit.py)
        if s.name == "skills" and skills_dir:
            s = replace(s, path=skills_dir)
        o = ov.get(s.name)
        if isinstance(o, dict):
            kw = {}
            if "days" in o and (o["days"] is None or isinstance(o["days"], (int, float))):
                kw["days"] = o["days"]
            if "max_mb" in o and (o["max_mb"] is None or isinstance(o["max_mb"], (int, float))):
                kw["max_mb"] = o["max_mb"]
            s = replace(s, **kw)
        out.append(s)
    return out


def _files(store: Store, base=None) -> list[Path]:
    p = store.resolved(base)
    check_not_locked(p)
    if p.is_file():
        return [p]
    if not p.is_dir():
        return []
    out = []
    for f in sorted(p.glob(store.pattern)):
        if f.is_file() and not f.is_symlink() and not _inside(f, locked_dir()):
            out.append(f)
    return out


def report(stores: list[Store], base=None, now: float | None = None) -> list[dict]:
    now = time.time() if now is None else now
    rows = []
    for s in stores:
        try:
            files = _files(s, base)
        except LockedPathError:
            continue
        sizes = [f.stat().st_size for f in files]
        oldest = min((f.stat().st_mtime for f in files), default=None)
        rows.append({"name": s.name, "path": str(s.resolved(base)), "what": s.what, "files": len(files),
                     "bytes": sum(sizes), "oldest_days": None if oldest is None else round((now - oldest) / DAY, 1),
                     "days": s.days, "max_mb": s.max_mb})
    return rows


def prune(stores: list[Store], base=None, now: float | None = None,
          remove: Callable[[Path], None] | None = None) -> list[str]:
    """Delete files older than each store's days, then the oldest until it is under its size cap (the newest file
    is always kept). Returns the paths removed."""
    now = time.time() if now is None else now
    rm = remove or (lambda f: f.unlink(missing_ok=True))
    gone: list[str] = []
    for s in stores:
        try:
            files = _files(s, base)
        except LockedPathError:
            continue
        keep = []
        for f in files:
            if s.days is not None and now - f.stat().st_mtime > s.days * DAY:
                rm(f)
                gone.append(str(f))
            else:
                keep.append(f)
        if s.max_mb is not None and keep:
            cap = s.max_mb * 1024 * 1024
            keep.sort(key=lambda f: f.stat().st_mtime)
            total = sum(f.stat().st_size for f in keep)
            for f in keep[:-1]:
                if total <= cap:
                    break
                total -= f.stat().st_size
                rm(f)
                gone.append(str(f))
    return gone


def clear(stores: list[Store], names: list[str] | None = None, base=None,
          remove: Callable[[Path], None] | None = None) -> list[str]:
    """Delete everything the named stores hold (names None: every store with in_all). Returns the paths removed."""
    rm = remove or (lambda f: f.unlink(missing_ok=True))
    want = [s for s in stores if (s.name in names if names else s.in_all)]
    gone: list[str] = []
    for s in want:
        try:
            files = _files(s, base)
        except LockedPathError:
            continue
        for f in files:
            rm(f)
            gone.append(str(f))
    return gone


def human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"
