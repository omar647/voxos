"""Declarative JSON predicates over SimBackend.snapshot().

Path predicates:   {"path": "browser.tabs[-1].url", "<op>": value}
  path syntax: dotted keys, [int] indexes (negative ok), ["quoted key"] for keys with dots or slashes
  ops: eq, ne, contains, not_contains, icontains, startswith, endswith, regex, in, gt, gte, lt, lte,
       len, len_gte, len_lte, len_gt, len_lt, exists, truthy
  (several ops in one predicate must all hold)
Collection predicates:
  {"any": "notes", "where": {"title": {"contains": "groceries"}}}      some item matches
  {"none": "shell_history", "where": {"contains": "rm "}}              no item matches
  {"all": "terminal.windows", "where": {"cwd": {"contains": "voxos"}}}  every item matches (vacuously true)
  {"count": "notes", "where": {...}, "gte": 2}                         count matching items, then ops on the count
  where: {field-path: {op: value} | literal (eq)} ; or ops directly ({"contains": "x"}) for scalar items
Combinators: {"not": pred}, {"and": [preds]}, {"or": [preds]}

String comparisons in contains/startswith/endswith/eq are exact; icontains is case-insensitive. contains on a list
means membership (or substring of any string item when the value is a string and no item is equal).
"""

from __future__ import annotations

import re
from typing import Any

SNAPSHOT_KEYS = ("running", "frontmost", "volume", "muted", "media", "browser", "terminal", "claude_sessions",
                 "notes", "mail", "files", "shell_history", "typed", "keys", "screenshots", "notifications", "spoken",
                 "clicks", "screen", "messages", "opened", "settings", "dialogs", "forms", "asked", "confirmed", "replies",
                 "clipboard", "dirs", "finder")
OPS = ("eq", "ne", "contains", "not_contains", "icontains", "startswith", "endswith", "regex", "in", "gt", "gte",
       "lt", "lte", "len", "len_gte", "len_lte", "len_gt", "len_lt", "exists", "truthy")
COLLECTION = ("any", "none", "all", "count")


class _Missing:
    def __repr__(self) -> str:
        return "<missing>"


MISSING = _Missing()
_TOKEN = re.compile(r"""\.?([A-Za-z_][\w-]*)|\[(-?\d+)\]|\[\s*"((?:[^"\\]|\\.)*)"\s*\]|\[\s*'([^']*)'\s*\]""")


class PredicateError(ValueError):
    pass


def parse_path(path: str) -> list[str | int]:
    if not isinstance(path, str) or not path:
        raise PredicateError(f"bad path {path!r}")
    out: list[str | int] = []
    pos = 0
    while pos < len(path):
        m = _TOKEN.match(path, pos)
        if not m or m.end() == pos:
            raise PredicateError(f"bad path {path!r} at {pos}")
        key, idx, dq, sq = m.groups()
        if key is not None:
            if pos > 0 and path[pos] != ".":
                raise PredicateError(f"bad path {path!r} at {pos}")
            out.append(key)
        elif idx is not None:
            out.append(int(idx))
        else:
            out.append(dq if dq is not None else sq)
        pos = m.end()
    return out


def get_path(obj: Any, path: str | list) -> Any:
    parts = parse_path(path) if isinstance(path, str) else path
    cur = obj
    for p in parts:
        if isinstance(p, int):
            if isinstance(cur, (list, tuple)) and -len(cur) <= p < len(cur):
                cur = cur[p]
            else:
                return MISSING
        elif isinstance(cur, dict) and p in cur:
            cur = cur[p]
        else:
            return MISSING
    return cur


def _contains(v: Any, x: Any) -> bool:
    if isinstance(v, str):
        return isinstance(x, str) and x in v
    if isinstance(v, (list, tuple)):
        if x in v:
            return True
        return isinstance(x, str) and any(isinstance(i, str) and x in i for i in v)
    if isinstance(v, dict):
        return x in v
    return False


def _len(v: Any) -> int | None:
    try:
        return len(v)
    except TypeError:
        return None


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def apply_op(op: str, v: Any, x: Any) -> bool:
    if op == "exists":
        return (v is not MISSING) == bool(x)
    if v is MISSING:
        return op in ("ne", "not_contains")
    if op == "eq":
        return v == x
    if op == "ne":
        return v != x
    if op == "contains":
        return _contains(v, x)
    if op == "not_contains":
        return not _contains(v, x)
    if op == "icontains":
        if isinstance(v, str):
            return str(x).lower() in v.lower()
        if isinstance(v, (list, tuple)):
            return any(isinstance(i, str) and str(x).lower() in i.lower() for i in v)
        return False
    if op == "startswith":
        return isinstance(v, str) and v.startswith(str(x))
    if op == "endswith":
        return isinstance(v, str) and v.endswith(str(x))
    if op == "regex":
        return isinstance(v, str) and re.search(str(x), v) is not None
    if op == "in":
        return isinstance(x, (list, tuple, str)) and v in x
    if op == "truthy":
        return bool(v) == bool(x)
    if op in ("gt", "gte", "lt", "lte"):
        a, b = _num(v), _num(x)
        if a is None or b is None:
            return False
        return {"gt": a > b, "gte": a >= b, "lt": a < b, "lte": a <= b}[op]
    if op.startswith("len"):
        n = _len(v)
        if n is None:
            return False
        return {"len": n == x, "len_gte": n >= x, "len_lte": n <= x, "len_gt": n > x, "len_lt": n < x}[op]
    raise PredicateError(f"unknown op {op!r}")


def _ops_hold(v: Any, spec: dict) -> bool:
    return all(apply_op(op, v, x) for op, x in spec.items() if op in OPS)


def _item_matches(item: Any, where: dict | None) -> bool:
    if not where:
        return True
    if any(k in OPS for k in where):
        return _ops_hold(item, where)
    for field, cond in where.items():
        v = get_path(item, field)
        if isinstance(cond, dict) and cond and all(k in OPS for k in cond):
            if not _ops_hold(v, cond):
                return False
        elif v is MISSING or v != cond:
            return False
    return True


def evaluate(pred: dict, snapshot: dict) -> bool:
    if not isinstance(pred, dict):
        raise PredicateError(f"predicate must be an object: {pred!r}")
    if "not" in pred:
        return not evaluate(pred["not"], snapshot)
    if "and" in pred:
        return all(evaluate(p, snapshot) for p in pred["and"])
    if "or" in pred:
        return any(evaluate(p, snapshot) for p in pred["or"])
    for kind in COLLECTION:
        if kind in pred:
            coll = get_path(snapshot, pred[kind])
            items = list(coll.values()) if isinstance(coll, dict) else coll
            if items is MISSING or not isinstance(items, (list, tuple)):
                items = []
            where = pred.get("where")
            hits = sum(1 for it in items if _item_matches(it, where))
            if kind == "any":
                return hits > 0
            if kind == "none":
                return hits == 0
            if kind == "all":
                return hits == len(items)
            return _ops_hold(hits, pred)
    if "path" in pred:
        return _ops_hold(get_path(snapshot, pred["path"]), pred)
    raise PredicateError(f"unrecognized predicate {pred!r}")


def explain(pred: dict, snapshot: dict) -> str:
    """Human-readable reason for a failed predicate (what the path actually held)."""
    try:
        ok = evaluate(pred, snapshot)
    except PredicateError as e:
        return f"error: {e}"
    if "path" in pred:
        v = get_path(snapshot, pred["path"])
        return f"{'ok' if ok else 'FAIL'} {pred} (actual: {v!r})"[:400]
    return f"{'ok' if ok else 'FAIL'} {pred}"[:400]


def validate(pred: Any, roots: tuple[str, ...] = SNAPSHOT_KEYS) -> list[str]:
    """Static check: structure, ops, path syntax, and that paths start at a snapshot key."""
    errs: list[str] = []

    def root_ok(path: str) -> None:
        try:
            parts = parse_path(path)
        except PredicateError as e:
            errs.append(str(e))
            return
        if not parts or parts[0] not in roots:
            errs.append(f"path {path!r} does not start with a snapshot key")

    def walk(p: Any) -> None:
        if not isinstance(p, dict) or not p:
            errs.append(f"not a predicate: {p!r}")
            return
        if "not" in p:
            walk(p["not"])
            return
        for comb in ("and", "or"):
            if comb in p:
                if not isinstance(p[comb], list) or not p[comb]:
                    errs.append(f"{comb} needs a non-empty list")
                else:
                    for q in p[comb]:
                        walk(q)
                return
        kinds = [k for k in COLLECTION if k in p]
        if kinds:
            root_ok(p[kinds[0]])
            w = p.get("where")
            if w is not None and not isinstance(w, dict):
                errs.append("where must be an object")
            if kinds[0] == "count" and not any(k in OPS for k in p):
                errs.append("count needs an op")
            extra = set(p) - {kinds[0], "where"} - set(OPS)
            if extra:
                errs.append(f"unknown keys {sorted(extra)}")
            return
        if "path" in p:
            root_ok(p["path"])
            ops = [k for k in p if k != "path"]
            if not ops:
                errs.append(f"predicate on {p['path']!r} has no op")
            for k in ops:
                if k not in OPS:
                    errs.append(f"unknown op {k!r}")
            return
        errs.append(f"unrecognized predicate {p!r}")

    walk(pred)
    return errs
