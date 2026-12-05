"""Distill agent session logs into router training examples.

Each log line: {"utterance": str, "plan_source": "claude"|"ollama"|"rules", "actions": [{"tool", "args"}],
"success": bool}. Successful plans with exactly one real tool call (ignoring done/say/wait/notify) are mapped back to
(intent, slots); each slot value is string-matched in the utterance (trying spoken variants: "50" <-> "fifty",
"google.com" <-> "google dot com", "Visual Studio Code" <-> "vs code", "cmd+t" <-> "command t") to get its span.
Examples where any slot value cannot be found are dropped rather than mislabelled.

    python scripts/train_router.py --extra logs/sessions/*.jsonl
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Iterable

from voxos.nlu.labels import Example, assemble
from voxos.nlu.normalize import APP_ALIASES, ONES

IGNORED_TOOLS = frozenset({"done", "say", "wait", "notify", "list_apps"})
MEDIA = {"play": "media_play", "pause": "media_pause", "next": "media_next", "previous": "media_previous",
         "prev": "media_previous", "resume": "media_play", "stop": "media_pause"}


def _int_words(n: int) -> list[str]:
    tens = ("", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")
    if n < 20:
        return [ONES[n]]
    if n == 100:
        return ["a hundred", "one hundred", "hundred"]
    t, o = divmod(n, 10)
    return [tens[t]] if o == 0 else [f"{tens[t]} {ONES[o]}", f"{tens[t]}-{ONES[o]}"]


def variants(label: str, value) -> list[str]:
    v = str(value).strip()
    out = [v]
    if label == "app":
        out += [a for a, c in APP_ALIASES.items() if c.lower() == v.lower()]
    elif label == "level":
        try:
            n = int(float(v))
            out = [f"{n}%", f"{n} percent", str(n)] + _int_words(n) + (["half"] if n == 50 else [])
        except ValueError:
            pass
    elif label == "url":
        bare = re.sub(r"^https?://", "", v).removeprefix("www.").rstrip("/")
        spoken = re.sub(r"\s+", " ", bare.replace(".", " dot ").replace("/", " slash ").replace(":", " colon ")).strip()
        out += [bare, spoken]
    elif label == "keys":
        sp = v.replace("+", " ")
        out += [sp, sp.replace("cmd", "command"), sp.replace("ctrl", "control"), sp.replace("return", "enter"),
                sp.replace("cmd", "command").replace("ctrl", "control")]
    elif label == "path":
        base = v.rstrip("/").split("/")[-1]
        out += [base]
    # longest first so "visual studio code" wins over "code"
    return sorted({x for x in out if x}, key=len, reverse=True)


def find_span(utterance: str, label: str, value) -> tuple[int, int] | None:
    for cand in variants(label, value):
        m = re.search(r"(?<![\w])" + re.escape(cand) + r"(?![\w])", utterance, re.I)
        if m:
            return m.start(), m.end()
    return None


def action_to_label(action: dict) -> tuple[str, dict] | None:
    tool, a = action.get("tool"), action.get("args") or {}
    if tool == "open_app":
        return "open_app", {"app": a.get("name")}
    if tool == "quit_app":
        return "quit_app", {"app": a.get("name")}
    if tool == "focus_app":
        return "switch_app", {"app": a.get("name")}
    if tool == "open_url":
        return "open_url", {"url": a.get("url")}
    if tool == "web_search":
        return "web_search", {"query": a.get("query")}
    if tool == "set_volume":
        if a.get("level") is not None:
            return "volume_set", {"level": a["level"]}
        d = a.get("delta") or 0
        return ("volume_up", {}) if d > 0 else ("volume_down", {}) if d < 0 else None
    if tool == "media":
        it = MEDIA.get(str(a.get("action", "")).lower())
        return (it, {}) if it else None
    if tool == "screenshot":
        return "screenshot", {}
    if tool == "type_text":
        return "type_text", {"text": a.get("text")}
    if tool == "press_keys":
        return "press_keys", {"keys": a.get("keys")}
    if tool == "run_shell":
        return "run_command", {"command": a.get("command")}
    if tool == "new_terminal":
        return "new_terminal", {"command": a.get("command")}
    if tool == "start_claude":
        return "start_claude", {"prompt": a.get("prompt"), "path": a.get("path")}
    if tool == "create_note":
        return "create_note", {"title": a.get("title"), "text": a.get("body")}
    if tool == "find_files":
        return "find_file", {"query": a.get("query")}
    if tool in ("read_ui", "look"):
        return "read_screen", {"app": a.get("app")}
    if tool == "click_text":
        return "click", {"target": a.get("target"), "app": a.get("app")}
    return None   # click / click_at (an AX path or coordinates, not the spoken target), applescript, ask_user, ...


def example_from_record(rec: dict) -> Example | None:
    if not rec.get("success"):
        return None
    utt = (rec.get("utterance") or "").strip()
    acts = [a for a in rec.get("actions", []) if a.get("tool") not in IGNORED_TOOLS]
    if not utt or len(acts) != 1:
        return None
    lab = action_to_label(acts[0])
    if lab is None:
        return None
    intent, slots = lab
    spans = []
    for name, val in slots.items():
        if val in (None, ""):
            continue
        sp = find_span(utt, name, val)
        if sp is None:
            return None
        spans.append((name, *sp))
    spans.sort(key=lambda x: x[1])
    if any(a[2] > b[1] for a, b in zip(spans, spans[1:])):
        return None
    try:
        return assemble(utt, [(0, intent)], spans, split="distill",
                        meta={"source": "distill", "plan_source": rec.get("plan_source", "")})
    except ValueError:
        return None


def distill_records(records: Iterable[dict]) -> list[Example]:
    out, seen = [], set()
    for r in records:
        ex = example_from_record(r)
        if ex and ex.text.lower() not in seen:
            seen.add(ex.text.lower())
            out.append(ex)
    return out


def distill_logs(paths: Iterable[str | Path]) -> list[Example]:
    recs = []
    for p in paths:
        for line in Path(p).read_text().splitlines():
            line = line.strip()
            if line:
                try:
                    recs.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    return distill_records(recs)
