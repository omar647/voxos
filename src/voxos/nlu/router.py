"""LocalRouter: the trained MLX model behind the Router protocol.

    router = LocalRouter()                       # loads models/router/ (or $VOXOS_ROUTER_DIR), warms up
    result = router.parse("open safari then turn the volume down to like twenty")
    result.clauses[1].intent, result.clauses[1].slot("level")   # "volume_set", "20"

Decode: clause starts where P(B) > 0.5; clause intent = softmax(mean token intent logits / T) with T fitted on dev;
confidence below the dev-chosen threshold -> "complex" (hand it to an LLM planner); slots are Viterbi-decoded with
I-x only after B-x/I-x and only the slots the clause's intent allows; slot values are normalized (numbers, spoken
URLs, key names, fuzzy app names).
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Sequence

import mlx.core as mx
import numpy as np
from mlx.utils import tree_map

from voxos.core.types import RouterResult
from voxos.nlu.base import BIO_TAGS, INTENTS
from voxos.nlu.labels import build_result
from voxos.nlu.model import INTENT_LIST, ModelConfig, RouterModel, allowed_tag_ids, constrained_bio_decode
from voxos.nlu.normalize import DEFAULT_APPS, FILLERS, Normalizer
from voxos.nlu.tokenizer import Tokenizer, is_punct, tokenize

DEFAULT_MODEL_DIR = Path(os.environ.get("VOXOS_ROUTER_DIR", Path(__file__).resolve().parents[3] / "models" / "router"))
_JOINER_WORDS = frozenset("and then also after that once done next plus so ok okay".split()) | FILLERS
_ALLOWED = {it: allowed_tag_ids(INTENTS[it]) for it in INTENTS}
# intents that are useless without this slot: if decoding finds none, recover the most likely span
REQUIRED = {"open_app": "app", "quit_app": "app", "switch_app": "app", "open_url": "url", "web_search": "query",
            "volume_set": "level", "type_text": "text", "press_keys": "keys", "run_command": "command",
            "find_file": "query"}
_TAG = {t: i for i, t in enumerate(BIO_TAGS)}
RECOVER_MIN_P = 0.05


def _softmax(x: np.ndarray, axis: int = -1) -> np.ndarray:
    x = x - x.max(axis=axis, keepdims=True)
    e = np.exp(x)
    return e / e.sum(axis=axis, keepdims=True)


def _log_softmax(x: np.ndarray, axis: int = -1) -> np.ndarray:
    x = x - x.max(axis=axis, keepdims=True)
    return x - np.log(np.exp(x).sum(axis=axis, keepdims=True))


def _bucket(n: int, max_len: int) -> int:
    for b in (8, 16, 24, 32, 48, 64, 96, 128, 192, 256):
        if n <= b:
            return min(b, max_len)
    return max_len


class LocalRouter:
    """Router.parse(text) -> RouterResult using the locally trained model."""

    def __init__(self, model_dir: str | Path | None = None, known_apps: Sequence[str] = DEFAULT_APPS,
                 threshold: float | None = None, device: str = "gpu", warmup: bool = True):
        model_dir = Path(model_dir or DEFAULT_MODEL_DIR)
        cfg = json.loads((model_dir / "config.json").read_text())
        model = RouterModel(ModelConfig(**cfg["model"]))
        model.load_weights(str(model_dir / "weights.safetensors"))
        model.update(tree_map(lambda a: a.astype(mx.float32), model.parameters()))
        tok = Tokenizer.load(model_dir / "vocab.json")
        self._init(model, tok, cfg.get("temperature", 1.0),
                   cfg.get("threshold", 0.0) if threshold is None else threshold, known_apps, device)
        self.model_dir = model_dir
        self.info = cfg
        if warmup:
            self.warmup()

    @classmethod
    def from_components(cls, model: RouterModel, tokenizer: Tokenizer, temperature: float = 1.0,
                        threshold: float = 0.0, known_apps: Sequence[str] = DEFAULT_APPS,
                        device: str = "cpu") -> "LocalRouter":
        self = cls.__new__(cls)
        self._init(model, tokenizer, temperature, threshold, known_apps, device)
        self.model_dir, self.info = None, {}
        return self

    def _init(self, model, tok, temperature, threshold, known_apps, device):
        self.model, self.tok = model, tok
        self.model.eval()
        # Materialise the weights now. Loaded weights are lazy, and a lazy array belongs to the creating thread's
        # stream, so the voice loop's worker thread failed with "There is no Stream(cpu, 1) in current thread".
        mx.eval(self.model.parameters())
        self.temperature = float(temperature)
        self.threshold = float(threshold)
        self.norm = Normalizer(tuple(known_apps))
        self.device = mx.cpu if device == "cpu" else mx.gpu
        self.max_len = model.cfg.max_len
        self._fwd = mx.compile(lambda w, g, m: self.model(w, g, m))

    # ------------------------------------------------------------------------------------------------------------
    def warmup(self) -> None:
        for n in (8, 16, 24, 32, 48, 64):
            self.parse(" ".join(["open safari then mute"] * (n // 4))[: n * 6])

    def forward(self, token_lists: list[list[str]]) -> list[tuple[np.ndarray, np.ndarray, np.ndarray]]:
        """Run the network on a batch of token lists -> per-utterance (bio, boundary, intent) logits (numpy)."""
        if not token_lists:
            return []
        T = _bucket(max(len(t) for t in token_lists), self.max_len)
        B = len(token_lists)
        W = np.zeros((B, T), np.int32)
        G = np.zeros((B, T, self.tok.max_ngrams), np.int32)
        M = np.zeros((B, T), np.float32)
        for i, toks in enumerate(token_lists):
            w, g = self.tok.encode(toks[:T], pad_to=T)
            W[i], G[i], M[i, :min(len(toks), T)] = w, g, 1.0
        with mx.stream(self.device):
            bio, bnd, it = self._fwd(mx.array(W), mx.array(G), mx.array(M))
            mx.eval(bio, bnd, it)
        bio, bnd, it = np.array(bio), np.array(bnd), np.array(it)
        return [(bio[i, :len(t)], bnd[i, :len(t)], it[i, :len(t)]) for i, t in enumerate(token_lists)]

    def parse(self, text: str) -> RouterResult:
        t0 = time.perf_counter()
        res = self.parse_many([text])[0]
        return RouterResult(res.text, res.clauses, (time.perf_counter() - t0) * 1000.0)

    def parse_many(self, texts: Sequence[str], batch_size: int = 64) -> list[RouterResult]:
        out: list[RouterResult] = []
        for b in range(0, len(texts), batch_size):
            chunk = texts[b:b + batch_size]
            toks = [tokenize(t) for t in chunk]
            ok = [i for i, t in enumerate(toks) if 0 < len(t) <= self.max_len]
            outs = dict(zip(ok, self.forward([[x.text for x in toks[i]] for i in ok])))
            for i, text in enumerate(chunk):
                if i in outs:
                    out.append(self.decode(text, toks[i], *outs[i]))
                elif not toks[i]:
                    out.append(RouterResult(text, ()))
                else:   # longer than the model's context: let the LLM planner have it
                    out.append(build_result(text, toks[i], [(0, len(toks[i]), "complex", 0.0)], [], norm=self.norm))
        return out

    # ------------------------------------------------------------------------------------------------------------
    def segment(self, toks, bnd: np.ndarray) -> list[tuple[int, int]]:
        pb = _softmax(bnd)[:, 1]
        starts = [0] + [i for i in range(1, len(toks)) if pb[i] > 0.5]
        ranges = [(s, starts[k + 1] if k + 1 < len(starts) else len(toks)) for k, s in enumerate(starts)]
        # a "clause" of only joiners/fillers/punctuation is not a clause: merge it into its neighbour
        merged: list[list[int]] = []
        for s, e in ranges:
            empty = all(is_punct(t.text) or t.text in _JOINER_WORDS for t in toks[s:e])
            if empty and merged:
                merged[-1][1] = e
            elif merged and all(is_punct(t.text) or t.text in _JOINER_WORDS
                                for t in toks[merged[-1][0]:merged[-1][1]]):
                merged[-1][1] = e
            else:
                merged.append([s, e])
        return [(s, e) for s, e in merged]

    def clause_intent(self, it: np.ndarray, s: int, e: int) -> tuple[str, float, np.ndarray]:
        probs = _softmax(it[s:e].mean(axis=0) / self.temperature)
        k = int(probs.argmax())
        return INTENT_LIST[k], float(probs[k]), probs

    def decode(self, text, toks, bio, bnd, it, latency_ms: float = 0.0) -> RouterResult:
        clauses, spans = [], []
        logp_bio = _log_softmax(bio)
        for ci, (s, e) in enumerate(self.segment(toks, bnd)):
            intent, conf, _ = self.clause_intent(it, s, e)
            if conf < self.threshold and intent not in ("complex", "unknown"):
                intent = "complex"
            clauses.append((s, e, intent, conf))
            if not INTENTS[intent]:
                continue
            tags = constrained_bio_decode(logp_bio[s:e], _ALLOWED[intent])
            req = REQUIRED.get(intent)
            if req and not any(BIO_TAGS[t] in (f"B-{req}",) for t in tags):
                tags = _recover(logp_bio[s:e], tags, req)
            cur = None
            for j, tid in enumerate(tags + [0]):
                tag = BIO_TAGS[tid]
                if cur and not tag.startswith("I-"):
                    spans.append((ci, cur[0], s + cur[1], s + j))
                    cur = None
                if tag.startswith("B-"):
                    cur = (tag[2:], j)
            spans = [sp for sp in spans if not _all_filler(toks, sp)]
        clauses, spans = _url_guard(text, toks, clauses, spans)
        clauses = _shared_verb(toks, clauses, spans)
        return build_result(text, toks, clauses, spans, latency_ms, norm=self.norm)


def _recover(logp: np.ndarray, tags: list[int], slot: str) -> list[int]:
    """Required slot missing: start a span at the token with the highest P(B-slot) (if >= RECOVER_MIN_P) and extend
    it while P(I-slot) beats P(O)."""
    b, i_, o = _TAG[f"B-{slot}"], _TAG[f"I-{slot}"], _TAG["O"]
    pb = np.exp(logp[:, b])
    j = int(pb.argmax())
    if pb[j] < RECOVER_MIN_P or tags[j] != o:
        return tags
    out = list(tags)
    out[j] = b
    k = j + 1
    while k < len(out) and out[k] == o and logp[k, i_] > logp[k, o]:
        out[k] = i_
        k += 1
    return out


def _url_guard(text, toks, clauses, spans):
    """A URL must look like one: "open figma" tagged as open_url(url="figma") becomes open_app(app="figma"),
    because a bare word with no dot/colon/slash (spoken or written) is an app name, not a website."""
    out_c, out_s = list(clauses), list(spans)
    for ci, (s, e, intent, conf) in enumerate(clauses):
        if intent != "open_url":
            continue
        mine = [k for k, sp in enumerate(out_s) if sp[0] == ci and sp[1] == "url"]
        if len(mine) != 1:
            continue
        k = mine[0]
        raw = " ".join(t.text for t in toks[out_s[k][2]:out_s[k][3]])
        if not any(ch in raw for ch in ".:/") and not any(w in raw.split() for w in ("dot", "colon", "slash")):
            out_c[ci] = (s, e, "open_app", conf)
            out_s[k] = (ci, "app", out_s[k][2], out_s[k][3])
    return out_c, out_s


_APP_VERBS = ("open_app", "quit_app", "switch_app")


def _shared_verb(toks, clauses, spans):
    """'quit spotify and slack, open calendar': 'and slack' has no verb of its own, so it shares the one before it
    (the model tagged it open_app). Only a clause that is joiners plus one app name, after another app clause."""
    out = list(clauses)
    for ci in range(1, len(out)):
        s, e, intent, conf = out[ci]
        prev = out[ci - 1][2]
        if intent not in _APP_VERBS or prev not in _APP_VERBS or prev == intent:
            continue
        mine = [sp for sp in spans if sp[0] == ci]
        if len(mine) != 1 or mine[0][1] != "app":
            continue
        rest = [t.text for k, t in enumerate(toks[s:e], start=s) if not mine[0][2] <= k < mine[0][3]]
        if rest and all(is_punct(w) or w in _JOINER_WORDS for w in rest) and any(w == "and" for w in rest):
            out[ci] = (s, e, prev, conf)
    return out


def _all_filler(toks, sp) -> bool:
    return all(t.text in FILLERS or is_punct(t.text) for t in toks[sp[2]:sp[3]])
