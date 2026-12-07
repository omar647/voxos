"""Check a benchmark file before anyone scores against it.

    .venv/bin/python scripts/validate_bench.py data/benchmark_big_dev.jsonl [more.jsonl ...] [--prefix big-]
        [--sha256 data/benchmark_big_locked.sha256]

For every task:
  - it parses and passes voxos.eval.benchmark.validate_tasks (ids unique, tags known, ops known, paths rooted);
  - its setup builds a SimBackend (the same sim_setup() the benchmark uses);
  - every predicate path, and every `where` field, names something a SimBackend snapshot can hold: the path is
    walked through a snapshot of a sim that has been driven through every kind of state (tabs, terminal windows,
    notes, drafts, sent mail and texts, forms, dialogs, ...). List indexes and keys of open dicts (files, form
    values) may be beyond what exists, the shape may not;
  - its checks are NOT all true on the task's initial snapshot (a task the do-nothing agent passes is free).
With --sha256 FILE, the first file's sha256 must equal the hash in FILE (the locked half can't be edited silently).
Exit 1 on any problem, listing them.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from voxos.eval.benchmark import Task, sim_setup, validate_tasks  # noqa: E402
from voxos.eval.predicates import COLLECTION, MISSING, OPS, get_path, parse_path, evaluate  # noqa: E402
from voxos.executors.sim import SimBackend  # noqa: E402

OPEN_DICTS = {("files",), ("forms", "values"), ("forms", "submitted", "*", "values")}


def rich_snapshot() -> dict:
    """A snapshot with an item in every list, so item shapes are known."""
    b = SimBackend(sim_setup({
        "running": ["Finder", "Safari", "Terminal", "Notes", "Mail"], "frontmost": "Safari",
        "notes": [{"title": "t", "body": "b"}], "mail_drafts": [{"to": "a@b.c", "subject": "s", "body": "b"}],
        "dialogs": [{"app": "Notes", "title": "Alert", "buttons": ["OK"]}],
        "web_forms": {"example.com/form": {"fields": ["Name"], "submit": "Send"}},
        "screen": [{"text": "PLAY", "x": 10, "y": 10, "w": 50, "h": 20}]}))
    b.open_url("https://github.com/")
    b.open_url("https://example.com/form")
    b.open_url("https://www.youtube.com/")
    b.key_combo("cmd+[")
    b.run_shell("echo hi")
    b.new_terminal("ls")
    b.start_claude(None, "hi")
    b.create_note("n", "x")
    b.send_message("Mom", "hi")
    b.screenshot()
    b.notify("t", "b")
    b.speak("s")
    b.click_at(20, 20)
    b.hold_keys("right", 1)
    b.record_question("q?")
    b.record_confirmation("send_message")
    b.opened_files.append("/x")
    b._answer_dialog("Notes", "OK")
    b.dialogs["Mail"] = {"app": "Mail", "title": "T", "text": "", "buttons": ["OK"]}
    b.page_forms["page:Name"] = "x"
    b.form_submissions.append({"form": "example.com/form", "values": {"Name": "x"}})
    b.sent.append({"to": "a", "subject": "s", "body": "b"})
    b.focus_app("Notes")
    b.type_text("x")
    snap = b.snapshot()
    snap["replies"] = ["r"]
    return snap


RICH = rich_snapshot()


def _shape_ok(obj, parts: list, trail: tuple) -> bool:
    """Can parts be walked from obj (a rich-snapshot value), allowing open dict keys and any list index?"""
    if not parts:
        return True
    p, rest = parts[0], parts[1:]
    if isinstance(obj, list):
        if not isinstance(p, int):
            return False
        return not obj or _shape_ok(obj[0], rest, trail + ("*",))
    if isinstance(obj, dict):
        if isinstance(p, int):
            return False
        if trail in OPEN_DICTS:
            return not rest or (bool(obj) and _shape_ok(next(iter(obj.values())), rest, trail + ("*",)))
        return p in obj and _shape_ok(obj[p], rest, trail + (p,))
    if isinstance(obj, str):
        return False
    return False


def path_ok(path: str) -> bool:
    return _shape_ok(RICH, parse_path(path), ())


def _item_of(path: str):
    """A representative item of the collection at path in the rich snapshot (or MISSING)."""
    v = get_path(RICH, [0 if isinstance(x, int) else x for x in parse_path(path)])
    if isinstance(v, dict):
        if not v:
            return MISSING
        return next(iter(v.values()))
    if isinstance(v, list):
        return v[0] if v else MISSING
    return MISSING


def check_paths(pred, errs: list[str], tid: str) -> None:
    if not isinstance(pred, dict):
        return
    if "not" in pred:
        check_paths(pred["not"], errs, tid)
        return
    for comb in ("and", "or"):
        if comb in pred:
            for q in pred[comb]:
                check_paths(q, errs, tid)
            return
    kind = next((k for k in COLLECTION if k in pred), None)
    if kind:
        coll = pred[kind]
        if not path_ok(coll):
            errs.append(f"{tid}: collection path {coll!r} is not in a snapshot")
            return
        where = pred.get("where") or {}
        if where and not any(k in OPS for k in where):
            item = _item_of(coll)
            for field in where:
                if item is MISSING:
                    errs.append(f"{tid}: {coll!r} items have no fields ({field!r})")
                elif not isinstance(item, dict) or not _shape_ok(
                        item, parse_path(field),
                        tuple("*" if isinstance(x, int) else x for x in parse_path(coll)) + ("*",)):
                    errs.append(f"{tid}: {coll!r} items have no field {field!r}")
        return
    if "path" in pred and not path_ok(pred["path"]):
        errs.append(f"{tid}: path {pred['path']!r} is not in a snapshot")


def check_file(path: Path, prefix: str | None) -> tuple[list[Task], list[str]]:
    errs: list[str] = []
    tasks: list[Task] = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.startswith("//"):
            continue
        try:
            d = json.loads(line)
            tasks.append(Task.from_dict(d))
        except (ValueError, KeyError) as e:
            errs.append(f"{path}:{n}: does not parse: {e}")
    errs += validate_tasks(tasks)
    for t in tasks:
        if prefix and not t.id.startswith(prefix):
            errs.append(f"{t.id}: id does not start with {prefix!r}")
        try:
            snap = SimBackend(sim_setup(t.setup)).snapshot()
        except Exception as e:          # a setup the sim can't build
            errs.append(f"{t.id}: setup does not build a SimBackend: {type(e).__name__}: {e}")
            continue
        snap["replies"] = ["" for _ in t.turns]
        for p in t.check:
            check_paths(p, errs, t.id)
        try:
            if all(evaluate(p, snap) for p in t.check):
                errs.append(f"{t.id}: every check already holds before anything is done (free task)")
        except Exception as e:
            errs.append(f"{t.id}: checks fail to evaluate: {e}")
        if t.answers and not any(isinstance(a, str) and a.strip() for a in t.answers):
            errs.append(f"{t.id}: empty scripted answers")
    return tasks, errs


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("files", nargs="+", type=Path)
    ap.add_argument("--prefix", default=None, help="every id must start with this (e.g. big-)")
    ap.add_argument("--sha256", type=Path, default=None, help="a file holding the expected sha256 of the first file")
    a = ap.parse_args(argv)
    all_errs: list[str] = []
    ids: dict[str, Path] = {}
    total = 0
    for f in a.files:
        tasks, errs = check_file(f, a.prefix)
        total += len(tasks)
        all_errs += errs
        for t in tasks:
            if t.id in ids and ids[t.id] != f:
                all_errs.append(f"{t.id}: in both {ids[t.id]} and {f}")
            ids[t.id] = f
    if a.sha256:
        want = a.sha256.read_text(encoding="utf-8").split()[0].strip()
        got = hashlib.sha256(a.files[0].read_bytes()).hexdigest()
        if want != got:
            all_errs.append(f"{a.files[0]}: sha256 {got} != {want} in {a.sha256}")
    for e in all_errs:
        print(e)
    print(f"{total} tasks in {len(a.files)} file(s): {'OK' if not all_errs else f'{len(all_errs)} problems'}")
    return 1 if all_errs else 0


if __name__ == "__main__":
    sys.exit(main())
