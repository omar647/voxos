"""Generator determinism, label consistency, held-out hygiene, markup parsing, tokenizer offsets."""

import json
import re
from pathlib import Path

import numpy as np
import pytest

from voxos.nlu import grammar
from voxos.nlu.base import BIO_TAGS, INTENTS
from voxos.nlu.grammar import generate, split_templates
from voxos.nlu.labels import Example, assemble, bio_spans, from_markup, load_jsonl, validate
from voxos.nlu.tokenizer import PAD, UNK, Tokenizer, tokenize

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def train_sample():
    return generate(1500, "train", seed=7)


def test_generator_is_deterministic():
    a = [e.to_json() for e in generate(200, "train", seed=3)]
    b = [e.to_json() for e in generate(200, "train", seed=3)]
    c = [e.to_json() for e in generate(200, "train", seed=4)]
    assert a == b
    assert a != c
    assert [e.to_json() for e in generate(50, "gen")] == [e.to_json() for e in generate(50, "gen")]


@pytest.mark.parametrize("split", ["train", "dev", "gen", "gen_entity", "gen_template"])
def test_label_consistency(split):
    for ex in generate(600, split, seed=1):
        assert validate(ex) == [], ex.text
        assert ex.boundary[0] == "B"
        assert ex.boundary.count("B") == len(ex.intents)
        cids = ex.clause_ids()
        for k, lab, s, e in ex.spans():
            assert lab in INTENTS[ex.intents[k]], (ex.text, lab, ex.intents[k])
            assert set(cids[s:e]) == {k}
        # gold RouterResult clause texts are substrings in order, slot offsets point at the raw span
        res = ex.to_result()
        assert len(res.clauses) == len(ex.intents)
        cur = 0
        for c in res.clauses:
            pos = ex.text.find(c.text, cur)
            assert pos >= 0
            cur = pos + len(c.text)
            for sp in c.slots:
                assert 0 <= sp.start < sp.end <= len(c.text)


def test_chain_lengths_and_noise_present(train_sample):
    n = [len(e.intents) for e in train_sample]
    assert min(n) == 1 and max(n) == 6
    texts = " ".join(e.text.lower() for e in train_sample)
    for marker in (" um ", " uh ", " like ", " dot com", " percent", "could you please", "go ahead and",
                   " and then ", " after that ", "once that's done"):
        assert marker in texts, marker
    assert any(re.search(r"\b\w+- ", e.text) for e in train_sample), "restarts like 'open sa- open safari'"
    assert {e.meta["style"] for e in train_sample} == {"asr", "whisper", "mixed"}
    intents = {i for e in train_sample for i in e.intents}
    assert intents == set(INTENTS), set(INTENTS) - intents


def test_held_out_entities_never_in_train(train_sample):
    held_apps = {a.lower() for _, aliases in grammar.APPS.held for a in aliases}
    held_cmds = set(grammar.COMMANDS.held)
    held_domains = set(grammar.DOMAINS.held)
    for ex in generate(4000, "train", seed=11):
        toks = ex.tokens
        for k, lab, s, e in ex.spans():
            val = " ".join(toks[s:e])
            if lab == "app":
                assert val not in held_apps, ex.text
            if lab == "command":
                assert val not in held_cmds, ex.text
            if lab == "url":
                assert not any(re.search(r"(^|[\s/.])" + re.escape(d) + r"($|/)", val) for d in held_domains), ex.text
    # and the gen split really uses them
    gen = generate(400, "gen")
    gen_apps = {" ".join(g.tokens[s:e]) for g in gen for _, lab, s, e in g.spans() if lab == "app"}
    assert gen_apps and gen_apps <= held_apps


def test_held_out_templates_exist_for_most_intents():
    with_held = [k for k in grammar.T if split_templates(k)[1]]
    assert len(with_held) >= 25
    for k in grammar.T:
        tr, hd = split_templates(k)
        assert tr, k
        assert not set(tr) & set(hd)


def test_template_expansion_grammar():
    import random
    rng = random.Random(0)
    outs = {grammar.expand("(open|launch (up|)) (the |){app}", rng) for _ in range(200)}
    assert outs == {"open {app}", "open the {app}", "launch up {app}", "launch {app}", "launch up the {app}",
                    "launch the {app}"}


def test_markup_parse():
    ex = from_markup("ok so [open a terminal|new_terminal] and [open a new claude session in the {opengrid|path} "
                     "folder|start_claude] then [turn the volume down to like {twenty|level}|volume_set]")
    assert ex.intents == ["new_terminal", "start_claude", "volume_set"]
    assert ex.tokens[:3] == ["ok", "so", "open"]
    b = [i for i, t in enumerate(ex.boundary) if t == "B"]
    assert [ex.tokens[i] for i in b] == ["ok", "and", "then"]
    assert [(lab, " ".join(ex.tokens[s:e])) for lab, s, e in bio_spans(ex.bio)] == [("path", "opengrid"),
                                                                                    ("level", "twenty")]
    res = ex.to_result()
    assert res.clauses[2].slot("level") == "20"
    assert res.clauses[1].text == "and open a new claude session in the opengrid folder"


def test_assemble_rejects_bad_labels():
    with pytest.raises(ValueError):
        assemble("open safari", [(0, "open_app")], [("url", 5, 11)])      # url not allowed for open_app
    with pytest.raises(ValueError):
        assemble("open safari", [(0, "open_app")], [("app", 6, 11)])      # misaligned with tokens


def test_real_eval_set_is_valid():
    exs = load_jsonl(REPO / "data" / "nlu_eval_real.jsonl")
    assert len(exs) >= 150
    for ex in exs:
        assert validate(ex) == [], ex.text
    assert sum(len(e.intents) > 1 for e in exs) >= 40
    assert sum("complex" in e.intents for e in exs) >= 15
    assert any(len(e.intents) == 6 for e in exs)


def test_shipped_data_files_parse():
    for name in ("nlu_dev.jsonl", "nlu_gen.jsonl"):
        p = REPO / "data" / name
        if p.exists():
            first = json.loads(p.read_text().splitlines()[0])
            assert validate(Example.from_dict(first)) == []


# ---------------------------------------------------------------------------------------------- tokenizer ------

TRICKY = [
    "Open Safari, then go to google.com.",
    "open sa- open safari",
    "press cmd+shift+4 and set volume to 50%",
    "it's ~/code/opengrid-terminal ok?",
    "run python3 manage.py migrate && ls -la",
    "go to github.com/anthropics/claude-code!",
    "type “hello” — it’s fine",
    "  leading spaces\tand\nnewlines  ",
]


@pytest.mark.parametrize("text", TRICKY)
def test_tokenizer_offsets_roundtrip(text):
    toks = tokenize(text)
    assert toks
    for t in toks:
        assert text[t.start:t.end].lower().replace("’", "'") == t.text
    assert all(a.end <= b.start for a, b in zip(toks, toks[1:]))
    # nothing but whitespace is dropped
    covered = "".join(text[t.start:t.end] for t in toks)
    assert covered == re.sub(r"\s+", "", text)


def test_tokenizer_keeps_entities_whole():
    assert [t.text for t in tokenize("go to google.com.")] == ["go", "to", "google.com", "."]
    assert [t.text for t in tokenize("hit cmd+t")] == ["hit", "cmd+t"]
    assert [t.text for t in tokenize("volume 80%")] == ["volume", "80%"]
    assert [t.text for t in tokenize("open saf- open safari")] == ["open", "saf-", "open", "safari"]


def test_tokenizer_vocab_ngrams_and_persistence(tmp_path):
    tok = Tokenizer.build([["open", "safari", "open"], ["open", "chrome", "chrome"]], min_freq=2)
    assert tok.vocab[:2] == [PAD, UNK]
    assert set(tok.vocab[2:]) == {"open", "chrome"}
    w, g = tok.encode(["open", "obsidian"], pad_to=4)
    assert w.tolist() == [tok.index["open"], 1, 0, 0]
    assert (g[1] > 0).sum() > 5 and (g[2] == 0).all()
    # deterministic hashing across instances, capped
    tok2 = Tokenizer(tok.vocab)
    assert np.array_equal(tok2.encode(["obsidian"])[1], tok.encode(["obsidian"])[1])
    long = tok.encode(["news.ycombinator.com/item"])[1]
    assert (long > 0).sum() == tok.max_ngrams
    # similar unseen words share n-grams (that is the point)
    a, b = set(tok.encode(["telegram"])[1][0]), set(tok.encode(["telegrams"])[1][0])
    assert len(a & b) >= 8
    tok.save(tmp_path / "v.json")
    tok3 = Tokenizer.load(tmp_path / "v.json")
    assert tok3.vocab == tok.vocab and np.array_equal(tok3.encode(["x.com"])[1], tok.encode(["x.com"])[1])


def test_bio_tags_cover_schema():
    assert BIO_TAGS[0] == "O"
    for slots in INTENTS.values():
        for s in slots:
            assert f"B-{s}" in BIO_TAGS and f"I-{s}" in BIO_TAGS
