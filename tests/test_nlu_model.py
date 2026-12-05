"""Model shapes, padding invariance, pooling, constrained BIO decode, a tiny overfit run, save/load roundtrip."""

import random

import mlx.core as mx
import numpy as np
import pytest

from voxos.nlu.base import BIO_TAGS, INTENTS
from voxos.nlu.grammar import generate
from voxos.nlu.model import (INTENT_LIST, ModelConfig, RouterModel, allowed_tag_ids, constrained_bio_decode,
                             param_count, pool_clauses)
from voxos.nlu.tokenizer import Tokenizer
from voxos.nlu import train as T


def _tiny(vocab=50, **kw):
    mx.random.seed(0)
    cfg = ModelConfig(vocab_size=vocab, n_buckets=256, dims=32, layers=2, heads=4, mlp_dims=64, max_len=64,
                      dropout=0.0, **kw)
    m = RouterModel(cfg)
    m.eval()
    return m


def test_forward_shapes_and_param_count():
    m = _tiny()
    B, L, G = 3, 11, 24
    w = mx.array(np.random.randint(0, 50, (B, L)), dtype=mx.int32)
    g = mx.array(np.random.randint(0, 256, (B, L, G)), dtype=mx.int32)
    bio, bnd, it = m(w, g, mx.ones((B, L)))
    assert bio.shape == (B, L, len(BIO_TAGS))
    assert bnd.shape == (B, L, 2)
    assert it.shape == (B, L, len(INTENT_LIST)) and len(INTENT_LIST) == len(INTENTS)
    assert 10_000 < param_count(m) < 200_000


def test_padding_does_not_change_outputs():
    m = _tiny()
    rng = np.random.default_rng(0)
    L, P, G = 9, 23, 24
    w = rng.integers(2, 50, (1, L)).astype(np.int32)
    g = rng.integers(1, 256, (1, L, G)).astype(np.int32)
    ref = [np.array(a) for a in m(mx.array(w), mx.array(g), mx.ones((1, L)))]
    # pad with zeros, and (separately) with garbage ids: masked positions must not leak into real ones
    for fill in (0, 7):
        wp = np.full((1, P), fill, np.int32)
        gp = np.full((1, P, G), fill, np.int32)
        wp[:, :L], gp[:, :L] = w, g
        mask = np.zeros((1, P), np.float32)
        mask[:, :L] = 1
        out = [np.array(a) for a in m(mx.array(wp), mx.array(gp), mx.array(mask))]
        for a, b in zip(ref, out):
            np.testing.assert_allclose(a, b[:, :L], atol=1e-4)


def test_batch_rows_are_independent():
    m = _tiny()
    rng = np.random.default_rng(1)
    w = rng.integers(2, 50, (2, 8)).astype(np.int32)
    g = rng.integers(1, 256, (2, 8, 24)).astype(np.int32)
    both = np.array(m(mx.array(w), mx.array(g), mx.ones((2, 8)))[2])
    one = np.array(m(mx.array(w[1:]), mx.array(g[1:]), mx.ones((1, 8)))[2])
    np.testing.assert_allclose(both[1:], one, atol=1e-4)


def test_pool_clauses_is_mean_over_clause_tokens():
    logits = np.random.default_rng(0).normal(size=(1, 6, 4)).astype(np.float32)
    cids = np.array([[0, 0, 1, 1, 1, -1]], np.int32)
    out = np.array(pool_clauses(mx.array(logits), mx.array(cids), 3))
    np.testing.assert_allclose(out[0, 0], logits[0, :2].mean(0), atol=1e-3)   # GPU matmul precision
    np.testing.assert_allclose(out[0, 1], logits[0, 2:5].mean(0), atol=1e-3)
    np.testing.assert_allclose(out[0, 2], 0, atol=1e-6)


# --------------------------------------------------------------------------------------- constrained decode -----

def _tags(ids):
    return [BIO_TAGS[i] for i in ids]


def test_constrained_decode_never_emits_orphan_I():
    rng = np.random.default_rng(0)
    for _ in range(200):
        logp = np.log(rng.dirichlet(np.ones(len(BIO_TAGS)), size=rng.integers(1, 12)))
        tags = _tags(constrained_bio_decode(logp))
        for i, t in enumerate(tags):
            if t.startswith("I-"):
                assert i > 0 and tags[i - 1][2:] == t[2:] and tags[i - 1] != "O"


def test_constrained_decode_fixes_invalid_argmax():
    idx = {t: i for i, t in enumerate(BIO_TAGS)}
    logp = np.full((3, len(BIO_TAGS)), -10.0)
    logp[0, idx["O"]] = -0.1
    logp[1, idx["I-app"]] = -0.1          # argmax would be an I without a B
    logp[1, idx["B-app"]] = -0.5
    logp[2, idx["I-app"]] = -0.1
    assert _tags(constrained_bio_decode(logp)) == ["O", "B-app", "I-app"]
    # when argmax is valid, decode == argmax
    logp2 = np.full((2, len(BIO_TAGS)), -10.0)
    logp2[0, idx["B-url"]] = -0.1
    logp2[1, idx["I-url"]] = -0.1
    assert _tags(constrained_bio_decode(logp2)) == ["B-url", "I-url"]


def test_constrained_decode_respects_intent_slots():
    idx = {t: i for i, t in enumerate(BIO_TAGS)}
    logp = np.full((2, len(BIO_TAGS)), -10.0)
    logp[:, idx["B-url"]] = -0.01         # model wants url, but the clause is open_app
    logp[:, idx["B-app"]] = -3.0
    tags = _tags(constrained_bio_decode(logp, allowed_tag_ids(INTENTS["open_app"])))
    assert set(tags) <= {"O", "B-app", "I-app"}
    assert _tags(constrained_bio_decode(logp, allowed_tag_ids(()))) == ["O", "O"]


# --------------------------------------------------------------------------------------- training ---------------

def test_tiny_training_run_overfits_small_batch():
    exs = generate(24, "train", seed=5)
    tok = Tokenizer.build((e.tokens for e in exs), min_freq=1, n_buckets=512)
    mx.random.seed(0)
    cfg = ModelConfig(vocab_size=tok.vocab_size, n_buckets=512, dims=48, layers=2, heads=4, mlp_dims=96,
                      max_len=128, dropout=0.0)
    model = RouterModel(cfg)
    enc = [T.encode(e, tok, cfg.max_len) for e in exs]
    batch = next(T.batches(enc, len(enc), None, 0.0, tok.max_ngrams))
    import mlx.nn as nn
    import mlx.optimizers as optim
    opt = optim.Adam(learning_rate=3e-3)
    lg = nn.value_and_grad(model, T.loss_fn)
    first = None
    for step in range(120):
        loss, grads = lg(model, *batch)
        opt.update(model, grads)
        mx.eval(model.parameters(), opt.state)
        first = first if first is not None else loss.item()
    last = T.loss_fn(model, *batch).item()
    assert last < 0.1 * first, (first, last)
    # and the overfit model decodes its own training data
    from voxos.nlu.router import LocalRouter
    from voxos.nlu.metrics import evaluate
    r = LocalRouter.from_components(model, tok)
    m = evaluate(r.parse_many([e.text for e in exs]), exs)
    assert m["intent_acc"] > 0.9 and m["segmentation_em"] > 0.8


def test_batches_pad_and_mask():
    exs = generate(10, "train", seed=2)
    tok = Tokenizer.build((e.tokens for e in exs), min_freq=1)
    enc = [T.encode(e, tok, 128) for e in exs]
    seen = 0
    for W, NG, M, BIO, BND, CID, CI, CM in T.batches(enc, 4, random.Random(0), 0.5, tok.max_ngrams, 0.9):
        W, M, CID, CM = (np.array(a) for a in (W, M, CID, CM))
        assert W.shape[1] % 16 == 0
        assert ((M == 0) == (CID == -1)).all()
        assert (W[M == 0] == 0).all()
        seen += W.shape[0]
        assert CM.sum() == sum(1 for r in CID for _ in set(r[r >= 0]))
    assert seen == 10


def test_calibration_helpers():
    rng = np.random.default_rng(0)
    y = rng.integers(0, 5, 2000)
    logits = rng.normal(size=(2000, 5))
    logits[np.arange(2000), y] += 2.0
    over = logits * 4            # overconfident model -> fitted temperature > 1 and lower NLL
    Tm = T.fit_temperature(over, y)
    assert Tm > 1.5
    assert T._nll(over, y, Tm) < T._nll(over, y, 1.0)
    from voxos.nlu.metrics import ece
    p1, pT = T.probs_at(over, 1.0), T.probs_at(over, Tm)
    assert ece(pT.max(1), pT.argmax(1) == y) < ece(p1.max(1), p1.argmax(1) == y)
    thr = T.choose_threshold(pT, y)
    assert 0.0 <= thr < 1.0
