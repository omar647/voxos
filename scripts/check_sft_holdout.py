"""Prove the fine-tuning data never trains on a held-out or gate set (D96, D100, D104), and that the authored
training tasks (data/sft/authored/) copy no benchmark's words.

    PYTHONPATH=src .venv/bin/python scripts/check_sft_holdout.py          # exit 1 and a list when anything leaks

1. Every utterance a train example says (its request, and the earlier turns quoted in its context) is normalized
   (agent/examples.normalize: lowercase, words only) and looked up among every turn of the held sets
   (build_sft.VALID_ONLY: blind5, blind6, val2_retired and every set scripts/model_gate.py scores). One found is a
   leak. Checked in data/sft/train.jsonl, long/train.jsonl and k3/train.jsonl when they are there. The valid split
   holds the held sets' tasks on purpose (it is never trained on) and is not checked.
2. No authored task's turn is said (normalized) by any benchmark task, held or not, and no run of 8 words of what it
   says, sets up or plans appears in any benchmark file: the authored tasks are written in words of their own.

tests/test_sft_holdout.py runs both. Nothing under ~/.voxos/locked is read.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from voxos.agent.examples import normalize  # noqa: E402

SFT = ROOT / "data" / "sft"
TRAIN_FILES = ("train.jsonl", "long/train.jsonl", "k3/train.jsonl")
SHINGLE = 8
_REQUEST = re.compile(r'^Request: "(.*)"\s*$', re.M)
_TURN = re.compile(r'^\s+"(.*)" -> ', re.M)          # "Recent turns:" lines in the context block


def held_sets() -> tuple[str, ...]:
    from build_sft import VALID_ONLY
    return VALID_ONLY


def _turns(d: dict) -> list[str]:
    return list(d.get("turns") or ([d["utterance"]] if d.get("utterance") else []))


def _tasks(path: Path) -> list[dict]:
    from build_sft import _safe
    return [json.loads(x) for x in _safe(path).read_text(encoding="utf-8").splitlines() if x.strip()]


def held_utterances(data: Path = ROOT / "data", sets: tuple[str, ...] | None = None) -> dict[str, set[str]]:
    """normalized turn -> the held sets saying it."""
    out: dict[str, set[str]] = {}
    for s in sets if sets is not None else held_sets():
        p = data / f"{s}.jsonl"
        if not p.exists():
            continue        # a blind set not written yet (tests/test_sft_holdout.py wants the gate's and blind5/6)
        for d in _tasks(p):
            for u in _turns(d):
                out.setdefault(normalize(u), set()).add(s)
    return out


def said_in(row: dict) -> list[str]:
    """What a chat example says the user said: the request and the earlier turns its context quotes."""
    user = next((m["content"] for m in row.get("messages") or [] if m.get("role") == "user"), "")
    return _REQUEST.findall(user) + _TURN.findall(user)


def train_leaks(held: dict[str, set[str]], sft: Path = SFT) -> list[tuple[str, int, str, list[str]]]:
    """(file, line, utterance, held sets) for every train example saying a held utterance."""
    leaks = []
    for name in TRAIN_FILES:
        p = sft / name
        if not p.exists():
            continue
        with open(p, encoding="utf-8") as f:
            for n, line in enumerate(f, 1):
                if not line.strip():
                    continue
                for u in said_in(json.loads(line)):
                    hit = held.get(normalize(u))
                    if hit:
                        leaks.append((name, n, u, sorted(hit)))
    return leaks


def _strings(x) -> list[str]:
    if isinstance(x, str):
        return [x]
    if isinstance(x, dict):
        return [s for v in x.values() for s in _strings(v)]
    if isinstance(x, list):
        return [s for v in x for s in _strings(v)]
    return []


def _shingles(text: str, n: int = SHINGLE) -> set[str]:
    w = normalize(text).split()
    return {" ".join(w[i:i + n]) for i in range(len(w) - n + 1)}


def authored_copies(folder: Path = SFT / "authored", data: Path = ROOT / "data") -> list[tuple[str, str, str]]:
    """(authored task, what, the words) for each authored turn a benchmark task also says, and each run of
    SHINGLE words of an authored task (turns, setup, plans) found in a benchmark file."""
    bench_turns: set[str] = set()
    bench_shingles: set[str] = set()
    for p in sorted(data.glob("benchmark*.jsonl")):
        for d in _tasks(p):
            bench_turns |= {normalize(u) for u in _turns(d)}
            for s in _strings(d):
                bench_shingles |= _shingles(s)
    out = []
    for p in sorted(folder.glob("*.jsonl")) if folder.exists() else []:
        for d in _tasks(p):
            tid = f"{p.stem}/{d.get('id')}"
            for u in _turns(d):
                if normalize(u) in bench_turns:
                    out.append((tid, "turn said by a benchmark task", u))
            for s in _strings({k: v for k, v in d.items() if k in ("turns", "utterance", "setup", "plans", "answers")}):
                for sh in _shingles(s) & bench_shingles:
                    out.append((tid, f"{SHINGLE} words found in a benchmark file", sh))
    return out


def main(argv: list[str] | None = None) -> int:
    held = held_utterances()
    leaks = train_leaks(held)
    copies = authored_copies()
    have = [n for n in TRAIN_FILES if (SFT / n).exists()]
    print(f"held sets: {', '.join(held_sets())} ({len(held)} utterances)")
    print(f"train files checked: {', '.join(have) or 'none (data/sft not built)'}; leaks: {len(leaks)}")
    for name, n, u, sets in leaks[:40]:
        print(f"  {name}:{n}: {u!r} ({', '.join(sets)})")
    print(f"authored tasks copying a benchmark: {len(copies)}")
    for tid, what, words in copies[:40]:
        print(f"  {tid}: {what}: {words!r}")
    return 1 if leaks or copies else 0


if __name__ == "__main__":
    sys.exit(main())
