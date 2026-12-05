"""The router network (MLX): word + hashed char-n-gram embeddings -> pre-norm Transformer encoder -> three heads.

  bio_head      per-token slot tag (BIO_TAGS)
  boundary_head per-token clause tag (0 = I inside, 1 = B clause start)
  intent_head   per-token intent logits; a clause's intent is the mean of its tokens' logits

Padding is masked out of attention (keys) and n-gram pooling, positions are learned and absolute, so appending
padding never changes the outputs at real positions.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass

import mlx.core as mx
import mlx.nn as nn
import numpy as np

from voxos.nlu.base import BIO_TAGS, INTENTS

INTENT_LIST: tuple[str, ...] = tuple(INTENTS)


@dataclass
class ModelConfig:
    vocab_size: int
    n_buckets: int = 4096
    dims: int = 128
    layers: int = 4
    heads: int = 4
    mlp_dims: int = 384
    max_len: int = 128
    dropout: float = 0.1
    n_bio: int = len(BIO_TAGS)
    n_intents: int = len(INTENT_LIST)

    def to_dict(self) -> dict:
        return asdict(self)


class EncoderLayer(nn.Module):
    def __init__(self, d: int, heads: int, mlp: int, dropout: float):
        super().__init__()
        self.heads = heads
        self.ln1 = nn.LayerNorm(d)
        self.qkv = nn.Linear(d, 3 * d)
        self.out = nn.Linear(d, d)
        self.ln2 = nn.LayerNorm(d)
        self.fc1 = nn.Linear(d, mlp)
        self.fc2 = nn.Linear(mlp, d)
        self.drop = nn.Dropout(dropout)

    def __call__(self, x: mx.array, attn_bias: mx.array) -> mx.array:
        B, T, D = x.shape
        h = self.ln1(x)
        q, k, v = mx.split(self.qkv(h), 3, axis=-1)
        dh = D // self.heads
        q, k, v = (a.reshape(B, T, self.heads, dh).transpose(0, 2, 1, 3) for a in (q, k, v))
        a = mx.fast.scaled_dot_product_attention(q, k, v, scale=1.0 / math.sqrt(dh), mask=attn_bias)
        a = a.transpose(0, 2, 1, 3).reshape(B, T, D)
        x = x + self.drop(self.out(a))
        x = x + self.drop(self.fc2(nn.gelu(self.fc1(self.ln2(x)))))
        return x


class RouterModel(nn.Module):
    def __init__(self, cfg: ModelConfig):
        super().__init__()
        self.cfg = cfg
        d = cfg.dims
        self.word_emb = nn.Embedding(cfg.vocab_size, d)
        self.ngram_emb = nn.Embedding(cfg.n_buckets, d)
        self.pos_emb = nn.Embedding(cfg.max_len, d)
        self.ln_in = nn.LayerNorm(d)
        self.drop = nn.Dropout(cfg.dropout)
        self.layers = [EncoderLayer(d, cfg.heads, cfg.mlp_dims, cfg.dropout) for _ in range(cfg.layers)]
        self.ln_out = nn.LayerNorm(d)
        self.bio_head = nn.Linear(d, cfg.n_bio)
        self.boundary_head = nn.Linear(d, 2)
        self.intent_head = nn.Linear(d, cfg.n_intents)

    def __call__(self, words: mx.array, ngrams: mx.array, mask: mx.array):
        """words [B,T] int, ngrams [B,T,G] int (0 = pad), mask [B,T] (1 real, 0 pad)
        -> bio [B,T,n_bio], boundary [B,T,2], intent [B,T,n_intents] logits."""
        B, T = words.shape
        g = self.ngram_emb(ngrams)                                    # [B,T,G,d]
        gm = (ngrams > 0).astype(g.dtype)[..., None]
        g = (g * gm).sum(axis=2) / mx.maximum(gm.sum(axis=2), 1.0)
        x = self.word_emb(words) + g + self.pos_emb(mx.arange(T))[None]
        x = self.drop(self.ln_in(x))
        bias = ((1.0 - mask.astype(x.dtype)) * -1e9)[:, None, None, :]   # mask padded keys
        for layer in self.layers:
            x = layer(x, bias)
        x = self.ln_out(x)
        return self.bio_head(x), self.boundary_head(x), self.intent_head(x)


def param_count(model: nn.Module) -> int:
    from mlx.utils import tree_flatten
    return sum(v.size for _, v in tree_flatten(model.parameters()))


def pool_clauses(token_logits: mx.array, clause_ids: mx.array, n_clauses: int) -> mx.array:
    """Mean-pool per-token logits over each clause. token_logits [B,T,K], clause_ids [B,T] (-1 = pad)
    -> [B,C,K]."""
    onehot = (clause_ids[:, None, :] == mx.arange(n_clauses)[None, :, None]).astype(token_logits.dtype)  # [B,C,T]
    cnt = mx.maximum(onehot.sum(axis=-1, keepdims=True), 1.0)
    return (onehot @ token_logits) / cnt


# ---------------------------------------------------------------------------------------- constrained BIO ------

def _transition_matrix(n_tags: int = len(BIO_TAGS)) -> np.ndarray:
    """trans[i, j] = 0 if tag j may follow tag i else -inf. I-x may only follow B-x or I-x."""
    t = np.zeros((n_tags, n_tags), dtype=np.float32)
    for j, tj in enumerate(BIO_TAGS):
        if tj.startswith("I-"):
            for i, ti in enumerate(BIO_TAGS):
                if ti[2:] != tj[2:] or ti == "O":
                    t[i, j] = -np.inf
    return t


_TRANS = _transition_matrix()
_TAG_INDEX = {t: i for i, t in enumerate(BIO_TAGS)}


def allowed_tag_ids(slots: tuple[str, ...] | None) -> np.ndarray:
    if slots is None:
        return np.arange(len(BIO_TAGS))
    tags = ["O"] + [f"{p}-{s}" for s in slots for p in ("B", "I")]
    return np.array([_TAG_INDEX[t] for t in tags])


def constrained_bio_decode(logp: np.ndarray, allowed: np.ndarray | None = None) -> list[int]:
    """Viterbi over BIO log-probs [T, n_tags] with I-x only after B-x/I-x, no I at position 0, and tags restricted
    to `allowed` (e.g. the slots of the clause's intent). Returns tag ids into BIO_TAGS."""
    T = logp.shape[0]
    if T == 0:
        return []
    ids = np.arange(logp.shape[1]) if allowed is None else np.asarray(allowed)
    lp = logp[:, ids]
    tr = _TRANS[np.ix_(ids, ids)]
    start_ok = np.array([0.0 if not BIO_TAGS[i].startswith("I-") else -np.inf for i in ids], dtype=np.float32)
    score = lp[0] + start_ok
    back = np.zeros((T, len(ids)), dtype=np.int64)
    for t in range(1, T):
        cand = score[:, None] + tr                 # [prev, cur]
        back[t] = cand.argmax(axis=0)
        score = cand.max(axis=0) + lp[t]
    path = [int(score.argmax())]
    for t in range(T - 1, 0, -1):
        path.append(int(back[t, path[-1]]))
    path.reverse()
    return [int(ids[k]) for k in path]
