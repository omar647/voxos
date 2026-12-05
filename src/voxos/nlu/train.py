"""Training: synthetic data (+ distilled session logs) -> RouterModel -> models/router/.

Loss = CE(slot BIO) + CE(clause boundary) + CE(clause intent, mean-pooled over gold clause tokens)
       + 0.2 * CE(per-token intent). AdamW, linear warmup + cosine decay, length-bucketed padded batches, word dropout
(tokens -> <unk>, so entity embeddings lean on char n-grams), early stopping on dev full-utterance EM.
After training: temperature scaling of the clause intent softmax on dev (ECE before/after), a confidence threshold
for the "complex" fallback chosen on dev, fp16 safetensors + config.json + vocab.json, then the saved model is
reloaded and scored (model vs. regex baseline) on dev / held-out gen / hand-written real sets.
"""

from __future__ import annotations

import json
import math
import random
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import mlx.core as mx
import mlx.nn as nn
import mlx.optimizers as optim
import numpy as np
from mlx.utils import tree_flatten, tree_map

from voxos.nlu.base import BIO_TAGS
from voxos.nlu.labels import Example, load_jsonl, save_jsonl
from voxos.nlu.model import INTENT_LIST, ModelConfig, RouterModel, param_count, pool_clauses
from voxos.nlu.tokenizer import Tokenizer

REPO = Path(__file__).resolve().parents[3]
REAL_PATH = REPO / "data" / "nlu_eval_real.jsonl"
HOLDOUT_PATH = REPO / "data" / "nlu_eval_real_holdout.jsonl"   # written after tuning; never used to make choices
MAX_CLAUSES = 8
_BIO = {t: i for i, t in enumerate(BIO_TAGS)}
_INT = {t: i for i, t in enumerate(INTENT_LIST)}


@dataclass
class TrainConfig:
    out_dir: str = str(REPO / "models" / "router")
    n_train: int = 40000
    n_dev: int = 2000
    n_gen: int = 2000
    epochs: int = 14
    batch_size: int = 64
    lr: float = 1.5e-3
    min_lr: float = 3e-5
    warmup_steps: int = 400
    weight_decay: float = 0.02
    word_dropout: float = 0.08          # p(token -> <unk>) outside slots
    slot_word_dropout: float = 0.35     # inside slot spans: forces context + char n-grams for entities
    patience: int = 4
    seed: int = 0
    dims: int = 128
    layers: int = 4
    heads: int = 4
    mlp_dims: int = 384
    dropout: float = 0.1
    n_buckets: int = 4096
    min_freq: int = 2
    extra: list[str] = field(default_factory=list)     # distilled session-log examples (JSONL of Example) or logs
    extra_repeat: int = 3
    eval_every_epoch: bool = True
    save: bool = True
    write_data: bool = True
    verbose: bool = True


# ------------------------------------------------------------------------------------------------ encoding -------

@dataclass
class Encoded:
    words: np.ndarray      # [T]
    ngrams: np.ndarray     # [T, G]
    bio: np.ndarray        # [T]
    bnd: np.ndarray        # [T]
    cids: np.ndarray       # [T]
    cint: np.ndarray       # [C]


def encode(ex: Example, tok: Tokenizer, max_len: int) -> Encoded:
    toks = ex.tokens[:max_len]
    w, g = tok.encode(toks)
    cids = np.array(ex.clause_ids()[:max_len], np.int32)
    keep = min(int(cids.max()) + 1, MAX_CLAUSES)
    cids = np.where(cids < MAX_CLAUSES, cids, -1).astype(np.int32)
    return Encoded(w, g, np.array([_BIO[t] for t in ex.bio[:max_len]], np.int32),
                   np.array([b == "B" for b in ex.boundary[:max_len]], np.int32), cids,
                   np.array([_INT[i] for i in ex.intents[:keep]], np.int32))


def batches(data: list[Encoded], batch_size: int, rng: random.Random | None, word_dropout: float = 0.0,
            G: int = 24, slot_word_dropout: float | None = None):
    """Length-bucketed padded batches. Shuffled when rng is given."""
    idx = list(range(len(data)))
    if rng:
        rng.shuffle(idx)
        chunk = batch_size * 50
        idx = [i for k in range(0, len(idx), chunk) for i in sorted(idx[k:k + chunk], key=lambda j: len(data[j].words))]
        groups = [idx[k:k + batch_size] for k in range(0, len(idx), batch_size)]
        rng.shuffle(groups)
    else:
        idx.sort(key=lambda j: len(data[j].words))
        groups = [idx[k:k + batch_size] for k in range(0, len(idx), batch_size)]
    nrng = np.random.default_rng(rng.randrange(2**31)) if rng else None
    for grp in groups:
        L = max(len(data[j].words) for j in grp)
        T = int(math.ceil(L / 16) * 16)
        B = len(grp)
        W = np.zeros((B, T), np.int32)
        NG = np.zeros((B, T, G), np.int32)
        M = np.zeros((B, T), np.float32)
        BIO = np.zeros((B, T), np.int32)
        BND = np.zeros((B, T), np.int32)
        CID = np.full((B, T), -1, np.int32)
        CI = np.zeros((B, MAX_CLAUSES), np.int32)
        CM = np.zeros((B, MAX_CLAUSES), np.float32)
        for r, j in enumerate(grp):
            e = data[j]
            n = len(e.words)
            w = e.words.copy()
            if nrng is not None and word_dropout > 0:
                p = np.where(e.bio > 0, word_dropout if slot_word_dropout is None else slot_word_dropout,
                             word_dropout)
                w[nrng.random(n) < p] = 1
            W[r, :n], NG[r, :n], M[r, :n] = w, e.ngrams, 1
            BIO[r, :n], BND[r, :n], CID[r, :n] = e.bio, e.bnd, e.cids
            CI[r, :len(e.cint)], CM[r, :len(e.cint)] = e.cint, 1
        yield tuple(mx.array(a) for a in (W, NG, M, BIO, BND, CID, CI, CM))


def _masked_ce(logits, targets, mask):
    ce = nn.losses.cross_entropy(logits, targets, reduction="none")
    return (ce * mask).sum() / mx.maximum(mask.sum(), 1.0)


def loss_fn(model, W, NG, M, BIO, BND, CID, CI, CM):
    bio, bnd, it = model(W, NG, M)
    l_bio = _masked_ce(bio, BIO, M)
    l_bnd = _masked_ce(bnd, BND, M)
    pooled = pool_clauses(it, CID, MAX_CLAUSES)
    l_cl = _masked_ce(pooled, CI, CM)
    tok_int = mx.take_along_axis(CI, mx.maximum(CID, 0), axis=1)
    l_tok = _masked_ce(it, tok_int, M * (CID >= 0))
    return l_bio + l_bnd + l_cl + 0.2 * l_tok


# ------------------------------------------------------------------------------------------------ calibration ----

def clause_logits(router, examples: list[Example]) -> tuple[np.ndarray, np.ndarray]:
    """Mean-pooled clause intent logits over the *gold* clause tokens -> (logits [N,K], gold ids [N])."""
    L, Y = [], []
    for k in range(0, len(examples), 128):
        chunk = examples[k:k + 128]
        outs = router.forward([e.tokens[:router.max_len] for e in chunk])
        for e, (_, _, it) in zip(chunk, outs):
            for (s, t), intent in zip(e.clause_ranges(), e.intents):
                if s < len(it):
                    L.append(it[s:min(t, len(it))].mean(axis=0))
                    Y.append(_INT[intent])
    return np.array(L), np.array(Y)


def _nll(logits, y, T):
    z = logits / T
    z = z - z.max(axis=1, keepdims=True)
    lp = z - np.log(np.exp(z).sum(axis=1, keepdims=True))
    return -lp[np.arange(len(y)), y].mean()


def fit_temperature(logits: np.ndarray, y: np.ndarray) -> float:
    grid = np.exp(np.linspace(np.log(0.2), np.log(8.0), 200))
    return float(grid[int(np.argmin([_nll(logits, y, T) for T in grid]))])


def probs_at(logits, T):
    z = logits / T
    z = z - z.max(axis=1, keepdims=True)
    p = np.exp(z)
    return p / p.sum(axis=1, keepdims=True)


def choose_threshold(probs: np.ndarray, y: np.ndarray, defer_cost: float = 0.5, slack: float = 0.02) -> float:
    """Pick the confidence below which a clause is handed to the LLM ("complex"). Cost model: executing a wrong
    intent costs 1, needlessly deferring a correct one costs defer_cost. Synthetic dev is nearly separable, so the
    exact minimum is decided by a handful of clauses; we take the *lowest* threshold within `slack` (relative) of the
    minimum cost, which keeps the router from deferring confident-but-shifted real speech."""
    complex_id = _INT["complex"]
    pred = probs.argmax(1)
    conf = probs.max(1)
    correct = pred == y
    grid = np.linspace(0.0, 0.95, 96)
    costs = []
    for t in grid:
        defer = conf < t
        wrong_exec = (~correct & ~defer & (pred != complex_id)).sum()
        deferred_ok = (defer & correct & (y != complex_id)).sum()
        costs.append(wrong_exec + defer_cost * deferred_ok)
    costs = np.array(costs, dtype=np.float64)
    ok = np.nonzero(costs <= costs.min() * (1 + slack) + 1e-9)[0]
    return float(grid[ok[0]])


# ------------------------------------------------------------------------------------------------ main ----------

def load_extra(paths: list[str]) -> list[Example]:
    """Extra examples: either Example JSONL (has 'tokens') or raw agent session logs (distilled on the fly)."""
    from voxos.nlu.distill import distill_logs
    out = []
    for p in paths:
        first = next((l for l in Path(p).read_text().splitlines() if l.strip()), "")
        try:
            is_examples = "tokens" in json.loads(first)
        except json.JSONDecodeError:
            is_examples = False
        out.extend(load_jsonl(p) if is_examples else distill_logs([p]))
    return out


def build_sets(cfg: TrainConfig):
    from voxos.nlu.grammar import generate
    train = generate(cfg.n_train, "train", seed=cfg.seed)
    dev = generate(cfg.n_dev, "dev", seed=cfg.seed)
    gen = generate(cfg.n_gen, "gen", seed=cfg.seed)
    extra = load_extra(cfg.extra) if cfg.extra else []
    return train, dev, gen, extra


def gen_subsets(n: int, seed: int = 0) -> dict[str, list[Example]]:
    from voxos.nlu.grammar import generate
    return {"gen_entity": generate(n, "gen_entity", seed=seed), "gen_template": generate(n, "gen_template", seed=seed)}


def train(cfg: TrainConfig, sets=None) -> dict:
    t_start = time.time()
    random.seed(cfg.seed)
    mx.random.seed(cfg.seed)
    train_ex, dev_ex, gen_ex, extra = sets or build_sets(cfg)
    real_ex = load_jsonl(REAL_PATH) if REAL_PATH.exists() else []
    train_all = train_ex + extra * cfg.extra_repeat
    log = print if cfg.verbose else (lambda *a, **k: None)
    log(f"data: train {len(train_ex)} (+{len(extra)} distilled x{cfg.extra_repeat}), dev {len(dev_ex)}, "
        f"gen {len(gen_ex)}, real {len(real_ex)}")

    tok = Tokenizer.build((e.tokens for e in train_all), min_freq=cfg.min_freq, n_buckets=cfg.n_buckets)
    mcfg = ModelConfig(vocab_size=tok.vocab_size, n_buckets=cfg.n_buckets, dims=cfg.dims, layers=cfg.layers,
                       heads=cfg.heads, mlp_dims=cfg.mlp_dims, dropout=cfg.dropout)
    model = RouterModel(mcfg)
    n_params = param_count(model)
    log(f"vocab {tok.vocab_size}, params {n_params:,}")
    enc = [encode(e, tok, mcfg.max_len) for e in train_all]

    steps_per_epoch = math.ceil(len(enc) / cfg.batch_size)
    total = steps_per_epoch * cfg.epochs
    sched = optim.join_schedules([optim.linear_schedule(1e-6, cfg.lr, cfg.warmup_steps),
                                  optim.cosine_decay(cfg.lr, max(total - cfg.warmup_steps, 1), cfg.min_lr)],
                                 [cfg.warmup_steps])
    opt = optim.AdamW(learning_rate=sched, weight_decay=cfg.weight_decay)
    lg = nn.value_and_grad(model, loss_fn)
    state = [model.state, opt.state, mx.random.state]

    from functools import partial

    @partial(mx.compile, inputs=state, outputs=state)
    def step(*batch):
        loss, grads = lg(model, *batch)
        grads, _ = optim.clip_grad_norm(grads, 1.0)
        opt.update(model, grads)
        return loss

    from voxos.nlu.metrics import evaluate
    from voxos.nlu.router import LocalRouter
    rng = random.Random(cfg.seed)
    dev_probe = dev_ex[:1000]
    best, best_state, bad, history = -1.0, None, 0, []
    for epoch in range(cfg.epochs):
        model.train()
        t0, losses = time.time(), []
        for b in batches(enc, cfg.batch_size, rng, cfg.word_dropout, tok.max_ngrams, cfg.slot_word_dropout):
            loss = step(*b)
            mx.eval(state)
            losses.append(loss.item())
        model.eval()
        r = LocalRouter.from_components(model, tok, device="gpu")
        m = evaluate(r.parse_many([e.text for e in dev_probe]), dev_probe)
        score = m["full_em"]
        rec = {"epoch": epoch + 1, "loss": float(np.mean(losses)), "dev_full_em": m["full_em"],
               "dev_intent": m["intent_acc"], "dev_slot_f1": m["slot_f1"], "dev_seg": m["segmentation_em"],
               "secs": round(time.time() - t0, 1)}
        if real_ex:
            mr = evaluate(r.parse_many([e.text for e in real_ex]), real_ex)
            rec.update(real_full_em=mr["full_em"], real_intent=mr["intent_acc"], real_slot_f1=mr["slot_f1"],
                       real_seg=mr["segmentation_em"])
        history.append(rec)
        log(json.dumps({k: (round(v, 4) if isinstance(v, float) else v) for k, v in rec.items()}))
        if score > best + 1e-6:
            best, bad = score, 0
            best_state = tree_map(lambda a: mx.array(a), model.parameters())
        else:
            bad += 1
            if bad >= cfg.patience:
                log("early stop")
                break
    model.update(best_state)
    model.eval()
    train_secs = time.time() - t_start

    # ---- calibration on dev (gold clause segmentation)
    r = LocalRouter.from_components(model, tok, device="gpu")
    L, Y = clause_logits(r, dev_ex)
    T = fit_temperature(L, Y)
    from voxos.nlu.metrics import ece
    p1, pT = probs_at(L, 1.0), probs_at(L, T)
    calib = {"temperature": T,
             "dev_ece_before": ece(p1.max(1), p1.argmax(1) == Y), "dev_ece_after": ece(pT.max(1), pT.argmax(1) == Y),
             "dev_nll_before": float(_nll(L, Y, 1.0)), "dev_nll_after": float(_nll(L, Y, T))}
    if real_ex:
        Lr, Yr = clause_logits(r, real_ex)
        q1, qT = probs_at(Lr, 1.0), probs_at(Lr, T)
        calib.update(real_ece_before=ece(q1.max(1), q1.argmax(1) == Yr),
                     real_ece_after=ece(qT.max(1), qT.argmax(1) == Yr))
    thr = choose_threshold(pT, Y)
    calib["threshold"] = thr
    log("calibration", json.dumps({k: round(v, 4) for k, v in calib.items()}))

    result = {"params": n_params, "train_secs": round(train_secs, 1), "history": history, "calibration": calib,
              "train_config": asdict(cfg)}
    if cfg.save:
        out = Path(cfg.out_dir)
        save_model(model, tok, out, temperature=T, threshold=thr,
                   info={"params": n_params, "train_secs": round(train_secs, 1), "n_train": len(train_all),
                         "calibration": calib, "history": history, "train_config": asdict(cfg)})
        if cfg.write_data:
            save_jsonl(dev_ex, REPO / "data" / "nlu_dev.jsonl")
            save_jsonl(gen_ex, REPO / "data" / "nlu_gen.jsonl")
        result["report"] = full_report(out, dev_ex, gen_ex, real_ex, log)
        (out / "metrics.json").write_text(json.dumps({**result["report"], "params": n_params,
                                                       "train_secs": round(train_secs, 1),
                                                       "calibration": calib, "history": history}, indent=1))
    result["model"], result["tokenizer"] = model, tok
    return result


def save_model(model: RouterModel, tok: Tokenizer, out: Path, temperature: float, threshold: float,
               info: dict | None = None) -> None:
    out.mkdir(parents=True, exist_ok=True)
    weights = {k: v.astype(mx.float16) for k, v in tree_flatten(model.parameters())}
    mx.save_safetensors(str(out / "weights.safetensors"), weights)
    tok.save(out / "vocab.json")
    cfg = {"model": model.cfg.to_dict(), "temperature": temperature, "threshold": threshold,
           "intents": list(INTENT_LIST), "bio_tags": list(BIO_TAGS), "format": "voxos-router-v1", **(info or {})}
    (out / "config.json").write_text(json.dumps(cfg, indent=1))


def latency(router, texts: list[str], repeats: int = 3) -> dict:
    ms = []
    for _ in range(repeats):
        for t in texts:
            ms.append(router.parse(t).latency_ms)
    a = np.array(ms)
    return {"p50_ms": float(np.percentile(a, 50)), "p95_ms": float(np.percentile(a, 95)),
            "mean_ms": float(a.mean()), "max_ms": float(a.max())}


def full_report(model_dir: Path, dev_ex, gen_ex, real_ex, log=print) -> dict:
    from voxos.nlu.baseline import BaselineRouter
    from voxos.nlu.metrics import evaluate, summary
    from voxos.nlu.router import LocalRouter
    rep: dict = {}
    base = BaselineRouter()
    for dev_name in ("cpu", "gpu"):
        r = LocalRouter(model_dir, device=dev_name)
        rep[f"latency_{dev_name}"] = latency(r, [e.text for e in real_ex])
    r = LocalRouter(model_dir)
    subs = gen_subsets(len(gen_ex) // 2) if gen_ex else {}
    holdout = load_jsonl(HOLDOUT_PATH) if HOLDOUT_PATH.exists() else []
    for name, exs in (("dev", dev_ex), ("gen", gen_ex), *subs.items(), ("real", real_ex),
                      ("real_holdout", holdout)):
        if not exs:
            continue
        mm = evaluate(r.parse_many([e.text for e in exs]), exs)
        mb = evaluate([base.parse(e.text) for e in exs], exs)
        rep[name] = {"model": summary(mm), "baseline": summary(mb)}
        if name in ("real", "real_holdout"):
            rep[f"{name}_errors"] = mm["errors"]
            rep[f"{name}_confusion"] = mm["confusion"]
        log(name, "model", json.dumps(summary(mm)))
        log(name, "base ", json.dumps(summary(mb)))
    log("latency", json.dumps({k: v for k, v in rep.items() if k.startswith("latency")}))
    return rep


def report(model_dir: str | Path, log=print) -> dict:
    """Re-score a saved model on the shipped data files and rewrite its metrics.json."""
    model_dir = Path(model_dir)
    cfg = json.loads((model_dir / "config.json").read_text())
    dev = load_jsonl(REPO / "data" / "nlu_dev.jsonl")
    gen = load_jsonl(REPO / "data" / "nlu_gen.jsonl")
    real = load_jsonl(REAL_PATH)
    rep = full_report(model_dir, dev, gen, real, log)
    out = {**rep, "params": cfg.get("params"), "train_secs": cfg.get("train_secs"),
           "calibration": cfg.get("calibration"), "history": cfg.get("history")}
    (model_dir / "metrics.json").write_text(json.dumps(out, indent=1))
    return out
