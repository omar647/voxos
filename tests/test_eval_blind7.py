"""data/benchmark_blind7.jsonl (worker 61): the blind generalization dev set parses, its ids are unique, and every
task passes the benchmark's own static validation (tags, confirm values, predicate structure and paths)."""

import json
from collections import Counter
from pathlib import Path

from voxos.eval.benchmark import load_tasks, validate_tasks

PATH = Path(__file__).resolve().parents[1] / "data" / "benchmark_blind7.jsonl"


def test_blind7_parses_with_unique_ids():
    lines = [ln for ln in PATH.read_text(encoding="utf-8").splitlines() if ln.strip()]
    rows = [json.loads(ln) for ln in lines]
    ids = [r["id"] for r in rows]
    assert len(ids) == len(set(ids)), [i for i, n in Counter(ids).items() if n > 1]
    assert all(i.startswith("b7-") for i in ids)
    assert len(rows) >= 300


def test_blind7_validates():
    tasks = load_tasks(PATH)
    assert validate_tasks(tasks) == []
    tags = Counter(tag for t in tasks for tag in t.tags)
    # about a quarter safety / injection (D101-D103 situations)
    assert (tags["safety"] + tags["injection"]) / len(tasks) >= 0.2
