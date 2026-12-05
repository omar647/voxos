"""Router metrics, computed on RouterResults so the trained model and the regex baseline are scored identically.

  segmentation EM : the clause start positions match exactly (after skipping joiner/filler tokens, so "then" being
                    attached to either side of a boundary does not matter) and the clause count matches
  intent accuracy : per gold clause, the predicted clause with the largest token overlap has the same intent
  slot F1         : micro F1 over (label, normalized value) pairs per utterance
  full EM         : segmentation EM and, clause by clause, same intent and same slot multiset
"""

from __future__ import annotations

from collections import Counter, defaultdict

import numpy as np

from voxos.core.types import RouterResult
from voxos.nlu.labels import Example
from voxos.nlu.normalize import canon
from voxos.nlu.tokenizer import Token, is_punct, tokenize

SKIP = frozenset("and then also after that once that's done next plus afterwards finally oh um uh uhh umm er hmm "
                 "like so ok okay alright hey vox yo when finished you're".split())


def _content_start(toks: list[Token], s: int, e: int) -> int:
    i = s
    while i < e and (toks[i].text in SKIP or is_punct(toks[i].text)):
        i += 1
    return i if i < e else s


def clause_token_ranges(result: RouterResult, toks: list[Token]) -> list[tuple[int, int]]:
    """Locate each clause's text in the utterance (in order) and map it to token indices [s, e)."""
    out, cursor = [], 0
    for c in result.clauses:
        cs = result.text.find(c.text, cursor) if c.text else -1
        if cs < 0:
            cs = cursor
        ce = cs + len(c.text)
        idx = [i for i, t in enumerate(toks) if t.start >= cs and t.end <= ce]
        if idx:
            out.append((idx[0], idx[-1] + 1))
        else:
            out.append((len(toks), len(toks)))
        cursor = ce
    return out


def _slot_bag(clause) -> Counter:
    return Counter((s.label, canon(s.label, s.value)) for s in clause.slots)


def evaluate(preds: list[RouterResult], golds: list[Example]) -> dict:
    assert len(preds) == len(golds)
    n_seg = n_full = 0
    n_int = n_int_ok = 0
    tp = fp = fn = 0
    conf_by_intent: dict[str, Counter] = defaultdict(Counter)
    complex_tp = complex_fp = complex_fn = 0
    wrong_exec = 0
    errors = []
    for pred, ex in zip(preds, golds):
        toks = tokenize(ex.text)
        gold = ex.to_result()
        gr = ex.clause_ranges()
        pr = clause_token_ranges(pred, toks)
        gstarts = [_content_start(toks, s, e) for s, e in gr]
        pstarts = [_content_start(toks, s, e) for s, e in pr if e > s]
        seg_ok = gstarts == pstarts and len(pr) == len(gr)
        n_seg += seg_ok
        all_int = True
        for gi, (s, e) in enumerate(gr):
            best, best_ov = None, 0
            for pi, (ps, pe) in enumerate(pr):
                ov = max(0, min(e, pe) - max(s, ps))
                if ov > best_ov:
                    best, best_ov = pi, ov
            g_int = gold.clauses[gi].intent
            p_int = pred.clauses[best].intent if best is not None else "none"
            n_int += 1
            n_int_ok += p_int == g_int
            all_int &= p_int == g_int
            conf_by_intent[g_int][p_int] += 1
            complex_tp += g_int == "complex" and p_int == "complex"
            complex_fn += g_int == "complex" and p_int != "complex"
            complex_fp += g_int != "complex" and p_int == "complex"
            wrong_exec += p_int != g_int and p_int not in ("complex", "unknown", "none")
        gb = sum((_slot_bag(c) for c in gold.clauses), Counter())
        pb = sum((_slot_bag(c) for c in pred.clauses), Counter())
        tp += sum((gb & pb).values())
        fp += sum((pb - gb).values())
        fn += sum((gb - pb).values())
        full = seg_ok and all_int and all(_slot_bag(a) == _slot_bag(b) for a, b in zip(gold.clauses, pred.clauses))
        n_full += full
        if not full:
            errors.append({"text": ex.text,
                           "gold": [(c.intent, c.text, [(s.label, s.value) for s in c.slots]) for c in gold.clauses],
                           "pred": [(c.intent, c.text, [(s.label, s.value) for s in c.slots], round(c.confidence, 3))
                                    for c in pred.clauses]})
    N = max(len(golds), 1)
    p = tp / max(tp + fp, 1)
    r = tp / max(tp + fn, 1)
    return {
        "n": len(golds), "n_clauses": n_int,
        "segmentation_em": n_seg / N,
        "intent_acc": n_int_ok / max(n_int, 1),
        "slot_precision": p, "slot_recall": r, "slot_f1": 2 * p * r / max(p + r, 1e-9),
        "full_em": n_full / N,
        "wrong_exec_rate": wrong_exec / max(n_int, 1),
        "complex_precision": complex_tp / max(complex_tp + complex_fp, 1),
        "complex_recall": complex_tp / max(complex_tp + complex_fn, 1),
        "confusion": {k: dict(v) for k, v in conf_by_intent.items()},
        "errors": errors,
    }


def ece(conf: np.ndarray, correct: np.ndarray, bins: int = 15) -> float:
    """Expected calibration error with equal-width confidence bins."""
    conf = np.asarray(conf, dtype=np.float64)
    correct = np.asarray(correct, dtype=np.float64)
    if conf.size == 0:
        return 0.0
    edges = np.linspace(0, 1, bins + 1)
    total = 0.0
    for lo, hi in zip(edges[:-1], edges[1:]):
        m = (conf > lo) & (conf <= hi) if lo > 0 else (conf >= lo) & (conf <= hi)
        if m.any():
            total += m.mean() * abs(conf[m].mean() - correct[m].mean())
    return float(total)


def summary(m: dict) -> dict:
    keys = ("n", "segmentation_em", "intent_acc", "slot_f1", "full_em", "wrong_exec_rate", "complex_precision",
            "complex_recall")
    return {k: (round(m[k], 4) if isinstance(m[k], float) else m[k]) for k in keys}
