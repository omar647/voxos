"""Where the Claude planner's API key comes from, so it works when VoxOS is started from Finder (the macOS app), where
the shell's environment isn't inherited.

Order (the first that gives a key wins):
  1. --api-key-file PATH                  a file holding the key (first line)
  2. --api-key-keychain SERVICE[:ACCOUNT]  a generic password in the login Keychain
  3. ANTHROPIC_API_KEY in the environment  (as before)
  4. ~/.voxos/config.json "anthropic_api_key_file" / "anthropic_api_key_keychain" ("SERVICE" or "SERVICE:ACCOUNT")

The Keychain is only read, with `security find-generic-password -w`; VoxOS never adds, changes or deletes a Keychain
item (store it yourself: `security add-generic-password -s voxos-anthropic -a "$USER" -w`). A key file must be
readable by you only (chmod 600); a group- or world-readable file is refused. The key is passed to the planner
directly: it is never put into the environment, so commands VoxOS runs can't see it. ~/.voxos/locked is refused.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

SECURITY = "/usr/bin/security"


@dataclass
class KeyResult:
    key: str | None
    source: str             # "file", "keychain", "environment", "config file", "config keychain", "" (none)
    problem: str = ""       # why a configured source gave no key (said once at start)


def read_key_file(path: str) -> tuple[str | None, str]:
    from voxos.core.retention import LockedPathError, check_not_locked
    p = Path(os.path.expanduser(path))
    try:
        check_not_locked(p)
        st = p.stat()
    except LockedPathError as e:
        return None, str(e)
    except OSError as e:
        return None, f"can't read the key file {p}: {e.strerror or e}"
    if not stat.S_ISREG(st.st_mode):
        return None, f"the key file {p} isn't a file"
    if st.st_mode & 0o077:
        return None, f"the key file {p} is readable by others (chmod 600 {p})"
    try:
        lines = p.read_text(encoding="utf-8").strip().splitlines()
    except (OSError, UnicodeDecodeError) as e:
        return None, f"can't read the key file {p}: {e}"
    key = lines[0].strip() if lines else ""
    return (key, "") if key else (None, f"the key file {p} is empty")


def keychain_command(spec: str) -> list[str]:
    """`security find-generic-password` for "SERVICE" or "SERVICE:ACCOUNT" (read only: -w prints the password)."""
    service, _, account = spec.partition(":")
    cmd = [SECURITY, "find-generic-password", "-s", service]
    if account:
        cmd += ["-a", account]
    return cmd + ["-w"]


def read_keychain(spec: str, run: Callable = subprocess.run) -> tuple[str | None, str]:
    if not spec.partition(":")[0]:
        return None, "no Keychain service named"
    try:
        r = run(keychain_command(spec), capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, f"Keychain lookup failed: {e}"
    key = (r.stdout or "").strip()
    if r.returncode != 0 or not key:
        return None, f"no Keychain item for {spec!r} (security exit {r.returncode})"
    return key, ""


def _config(path: Path | None = None) -> dict:
    from voxos.core.retention import voxos_home
    try:
        d = json.loads((path or voxos_home() / "config.json").read_text())
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def resolve_api_key(key_file: str | None = None, keychain: str | None = None, env: dict | None = None,
                    config: dict | None = None, run: Callable = subprocess.run) -> KeyResult:
    env = os.environ if env is None else env
    problems = []
    if key_file:
        k, why = read_key_file(key_file)
        if k:
            return KeyResult(k, "file")
        problems.append(why)
    if keychain:
        k, why = read_keychain(keychain, run)
        if k:
            return KeyResult(k, "keychain")
        problems.append(why)
    if env.get("ANTHROPIC_API_KEY"):
        return KeyResult(None, "environment", "; ".join(problems))   # the planner reads it itself, as before
    cfg = _config() if config is None else config
    f, kc = cfg.get("anthropic_api_key_file"), cfg.get("anthropic_api_key_keychain")
    if isinstance(f, str) and f:
        k, why = read_key_file(f)
        if k:
            return KeyResult(k, "config file", "; ".join(problems))
        problems.append(why)
    if isinstance(kc, str) and kc:
        k, why = read_keychain(kc, run)
        if k:
            return KeyResult(k, "config keychain", "; ".join(problems))
        problems.append(why)
    return KeyResult(None, "", "; ".join(problems))
