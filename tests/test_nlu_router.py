"""The shipped router (models/router/): regression guard on the real set, model-vs-baseline, latency, decoding and
post-processing behaviour, save/load roundtrip."""

import json
from pathlib import Path

import numpy as np
import pytest

from voxos.core.types import RouterResult
from voxos.nlu.base import INTENTS, Router
from voxos.nlu.baseline import BaselineRouter
from voxos.nlu.labels import load_jsonl
from voxos.nlu.metrics import evaluate
from voxos.nlu.normalize import Normalizer, normalize_keys, normalize_level, normalize_url, strip_fillers
from voxos.nlu.router import DEFAULT_MODEL_DIR, LocalRouter

REPO = Path(__file__).resolve().parents[1]
MODEL_DIR = REPO / "models" / "router"
needs_model = pytest.mark.skipif(not (MODEL_DIR / "weights.safetensors").exists(), reason="no trained model")


@pytest.fixture(scope="module")
def router():
    return LocalRouter(MODEL_DIR)


@pytest.fixture(scope="module")
def real():
    return load_jsonl(REPO / "data" / "nlu_eval_real.jsonl")


@pytest.fixture(scope="module")
def real_metrics(router, real):
    return evaluate(router.parse_many([e.text for e in real]), real)


# ------------------------------------------------------------------------------------------- shipped model -------

@needs_model
def test_shipped_model_is_small_and_complete():
    for f in ("weights.safetensors", "config.json", "vocab.json", "metrics.json"):
        assert (MODEL_DIR / f).exists(), f
    assert (MODEL_DIR / "weights.safetensors").stat().st_size < 8_000_000
    cfg = json.loads((MODEL_DIR / "config.json").read_text())
    assert cfg["intents"] == list(INTENTS)
    assert 0 < cfg["temperature"] < 10 and 0 <= cfg["threshold"] < 1
    assert DEFAULT_MODEL_DIR.resolve() == MODEL_DIR.resolve()


@needs_model
def test_real_set_regression_guard(real_metrics):
    m = real_metrics
    assert m["intent_acc"] >= 0.93, m["intent_acc"]
    assert m["slot_f1"] >= 0.90, m["slot_f1"]
    assert m["segmentation_em"] >= 0.90, m["segmentation_em"]
    assert m["full_em"] >= 0.85, m["full_em"]
    assert m["wrong_exec_rate"] <= 0.03


@needs_model
def test_model_beats_baseline_on_real_set(real_metrics, real):
    b = BaselineRouter()
    mb = evaluate([b.parse(e.text) for e in real], real)
    assert real_metrics["full_em"] > mb["full_em"] + 0.05
    assert real_metrics["slot_f1"] > mb["slot_f1"]
    assert real_metrics["segmentation_em"] > mb["segmentation_em"]


@needs_model
def test_model_beats_baseline_on_synthetic_dev(router):
    from voxos.nlu.grammar import generate
    dev = generate(150, "dev", seed=99)
    mm = evaluate(router.parse_many([e.text for e in dev]), dev)
    mb = evaluate([BaselineRouter().parse(e.text) for e in dev], dev)
    assert mm["full_em"] > 0.85 and mm["full_em"] > mb["full_em"] + 0.4


@needs_model
def test_latency_under_10ms(router, real):
    ms = [router.parse(e.text).latency_ms for e in real[:80]]
    assert np.percentile(ms, 50) < 10.0, np.percentile(ms, 50)
    assert np.percentile(ms, 95) < 25.0       # generous: other processes may share the machine during tests


@needs_model
def test_flagship_utterance(router):
    r = router.parse("ok so open a terminal and open a new claude session in the opengrid folder then turn the "
                     "volume down to like twenty and search for b200 prices")
    assert isinstance(r, RouterResult) and r.is_simple
    assert [c.intent for c in r.clauses] == ["new_terminal", "start_claude", "volume_set", "web_search"]
    assert r.clauses[1].slot("path") == "opengrid"
    assert r.clauses[2].slot("level") == "20"
    assert r.clauses[3].slot("query") == "b200 prices"
    assert r.latency_ms > 0


@needs_model
@pytest.mark.parametrize("text,intent,slot,value", [
    ("open vs code", "open_app", "app", "Visual Studio Code"),
    ("um could you please open chrome", "open_app", "app", "Google Chrome"),
    ("go to github dot com slash anthropics", "open_url", "url", "github.com/anthropics"),
    ("set the volume to fifty percent", "volume_set", "level", "50"),
    ("press command shift four", "press_keys", "keys", "cmd+shift+4"),
    ("run git status", "run_command", "command", "git status"),
    ("quit spotify", "quit_app", "app", "Spotify"),
])
def test_end_to_end_normalized_slots(router, text, intent, slot, value):
    r = router.parse(text)
    assert len(r.clauses) == 1
    assert r.clauses[0].intent == intent
    assert r.clauses[0].slot(slot) == value


@needs_model
def test_complex_requests_go_to_the_llm(router):
    for t in ("figure out why the build is failing and fix it", "summarize this page for me",
              "look at this error and tell me what's wrong"):
        r = router.parse(t)
        assert not r.is_simple, t


@needs_model
def test_span_offsets_point_into_clause_text(router, real):
    norm = router.norm
    for res in router.parse_many([e.text for e in real]):
        for c in res.clauses:
            assert c.text in res.text
            for s in c.slots:
                raw = c.text[s.start:s.end]
                assert raw and norm.slot(s.label, raw) == s.value
                assert s.label in INTENTS[c.intent]


@needs_model
def test_low_confidence_falls_back_to_complex():
    r = LocalRouter(MODEL_DIR, threshold=1.01, warmup=False)
    res = r.parse("open safari then mute")
    assert [c.intent for c in res.clauses] == ["complex", "complex"]
    assert all(not c.slots for c in res.clauses)
    assert not res.is_simple


@needs_model
def test_known_apps_constructor_arg():
    r = LocalRouter(MODEL_DIR, known_apps=("Ghostty", "Safari"), warmup=False)
    assert r.parse("open ghosty").clauses[0].slot("app") == "Ghostty"


@needs_model
def test_empty_and_overlong_input(router):
    assert router.parse("").clauses == ()
    assert router.parse("   ").clauses == ()
    long = " and ".join(["open safari"] * 80)
    r = router.parse(long)
    assert r.clauses and not r.is_simple


@needs_model
def test_protocol_conformance(router):
    def takes(r: Router) -> RouterResult:
        return r.parse("mute")
    assert takes(router).clauses[0].intent == "mute"
    assert takes(BaselineRouter()).clauses[0].intent == "mute"


@needs_model
def test_save_load_roundtrip_identical(router, tmp_path):
    from voxos.nlu.train import save_model
    save_model(router.model, router.tok, tmp_path, router.temperature, router.threshold)
    r2 = LocalRouter(tmp_path, warmup=False)
    texts = ["open safari then go to google dot com", "set volume to 30 and play the next song"]
    for a, b in zip(router.forward([t.split() for t in texts]), r2.forward([t.split() for t in texts])):
        for x, y in zip(a, b):
            np.testing.assert_array_equal(x, y)
    assert router.parse_many(texts) == [RouterResult(r.text, r.clauses) for r in r2.parse_many(texts)]


@needs_model
def test_batched_parse_matches_single(router, real):
    texts = [e.text for e in real[:40]]
    many = router.parse_many(texts, batch_size=16)
    for t, m in zip(texts, many):
        s = router.parse(t)
        assert [(c.intent, c.text, c.slots) for c in s.clauses] == [(c.intent, c.text, c.slots) for c in m.clauses]


# ------------------------------------------------------------------------------------------- post-processing ----

@pytest.mark.parametrize("raw,want", [("fifty", "50"), ("twenty five", "25"), ("seventy-five", "75"), ("80%", "80"),
                                      ("a hundred", "100"), ("half", "50"), ("like twenty", "20"), ("7", "7"),
                                      ("150", "100")])
def test_level_normalization(raw, want):
    assert normalize_level(raw) == want


@pytest.mark.parametrize("raw,want", [("google dot com", "google.com"), ("Google.com", "google.com"),
                                      ("github dot com slash anthropics", "github.com/anthropics"),
                                      ("docs dot python dot org", "docs.python.org"),
                                      ("localhost colon 3000", "localhost:3000"), ("news.ycombinator.com", "news.ycombinator.com")])
def test_url_normalization(raw, want):
    assert normalize_url(raw) == want


@pytest.mark.parametrize("raw,want", [("command t", "cmd+t"), ("cmd shift 4", "cmd+shift+4"),
                                      ("command shift four", "cmd+shift+4"), ("shift command z", "cmd+shift+z"),
                                      ("enter", "return"), ("control c", "ctrl+c"), ("command plus t", "cmd+t"),
                                      ("the down arrow", "down"), ("cmd+t", "cmd+t")])
def test_key_normalization(raw, want):
    assert normalize_keys(raw) == want


@pytest.mark.parametrize("raw,want", [("vs code", "Visual Studio Code"), ("chrome", "Google Chrome"),
                                      ("saffari", "Safari"), ("the terminal app", "Terminal"),
                                      ("settings", "System Settings"), ("spotfy", "Spotify"),
                                      ("obsidian", "Obsidian"), ("Final Cut Pro", "Final Cut Pro")])
def test_app_fuzzy_match(raw, want):
    assert Normalizer().app(raw) == want


def test_filler_stripping_and_idempotence():
    assert strip_fillers("um hello there uh") == "hello there"
    assert strip_fillers("you know b200 prices") == "b200 prices"
    n = Normalizer()
    for lab, v in [("level", "fifty"), ("url", "google dot com"), ("keys", "command t"), ("app", "vs code"),
                   ("command", "ls dash la"), ("path", "tilde slash code slash api"), ("text", "um hi")]:
        once = n.slot(lab, v)
        assert n.slot(lab, once) == once


def test_baseline_handles_simple_cases():
    b = BaselineRouter()
    r = b.parse("open safari and then set the volume to fifty")
    assert [c.intent for c in r.clauses] == ["open_app", "volume_set"]
    assert r.clauses[0].slot("app") == "Safari" and r.clauses[1].slot("level") == "50"
    r = b.parse("figure out why the build is failing")
    assert r.clauses[0].intent == "complex" and not r.is_simple
    for c in b.parse("could you search for salt and pepper shrimp").clauses:
        for s in c.slots:
            assert c.text[s.start:s.end]


def test_router_works_from_another_thread():
    """The voice loop runs agent.handle on a worker thread. Lazily loaded MLX weights belong to the loading thread, so
    the router failed there ('There is no Stream(cpu, 1) in current thread') and every request fell to the LLM."""
    import threading
    from voxos.nlu.router import LocalRouter
    r = LocalRouter()
    out = []

    def work():
        try:
            out.append(r.parse("open safari").clauses[0].intent)
        except Exception as e:      # pragma: no cover - the failure being tested
            out.append(repr(e))
    t = threading.Thread(target=work)
    t.start()
    t.join(30)
    assert out == ["open_app"]


@needs_model
@pytest.mark.parametrize("text,want", [
    ("quit spotify and slack, open calendar, then search for flights to tokyo",
     ["quit_app", "quit_app", "open_app", "web_search"]),
    ("open notes and mail, then quit safari", ["open_app", "open_app", "quit_app"]),
])
def test_a_verbless_app_clause_shares_the_verb_before_it(router, text, want):
    assert [c.intent for c in router.parse(text).clauses] == want


def test_shared_verb_needs_and_plus_one_app_only():
    from voxos.nlu.router import _shared_verb
    from voxos.nlu.tokenizer import tokenize
    toks = tokenize("quit spotify and slack")
    clauses = [(0, 2, "quit_app", 1.0), (2, 4, "open_app", 1.0)]
    assert _shared_verb(toks, clauses, [(0, "app", 1, 2), (1, "app", 3, 4)])[1][2] == "quit_app"
    toks = tokenize("quit spotify and open slack")
    clauses = [(0, 2, "quit_app", 1.0), (2, 5, "open_app", 1.0)]
    assert _shared_verb(toks, clauses, [(0, "app", 1, 2), (1, "app", 4, 5)])[1][2] == "open_app"
