# VoxOS NLU: the locally trained router

VoxOS's first stage after speech-to-text is a small Transformer that I trained from scratch in MLX on this Mac
(Apple M5). In one forward pass it:

1. splits a rambling utterance into clauses,
2. classifies each clause's intent (one of the 29 in `nlu/base.py`; `complex` means "send this to the LLM planner"),
3. tags slot spans in BIO format (`app`, `url`, `query`, `level`, `keys`, `command`, `prompt`, `path`, ...).

It runs in about 1.6 ms per utterance on the GPU, so simple commands never wait for an LLM.

```python
from voxos.nlu.router import LocalRouter
router = LocalRouter()        # loads models/router/ (or $VOXOS_ROUTER_DIR), compiles, warms up
r = router.parse("ok so open a terminal and open a new claude session in the opengrid folder "
                 "then turn the volume down to like twenty and search for b200 prices")
[(c.intent, c.slot("path") or c.slot("level") or c.slot("query")) for c in r.clauses]
# [('new_terminal', None), ('start_claude', 'opengrid'), ('volume_set', '20'), ('web_search', 'b200 prices')]
r.is_simple, r.confidence, r.latency_ms     # True, ~1.0, ~1.7
```

## Files

| Path | What |
|---|---|
| `src/voxos/nlu/grammar.py` | seeded synthetic data generator (templates, entity pools, noise, chaining, held-out splits) |
| `src/voxos/nlu/labels.py` | `Example` format, `assemble` (char annotations -> token labels), `validate`, markup parser, `build_result` |
| `src/voxos/nlu/tokenizer.py` | lowercase word tokenizer with char offsets, hashed char n-gram features, JSON vocab |
| `src/voxos/nlu/model.py` | MLX `RouterModel`, clause mean-pooling, constrained BIO Viterbi |
| `src/voxos/nlu/train.py` | training loop, calibration, threshold choice, save, evaluation report |
| `src/voxos/nlu/router.py` | `LocalRouter` (the `Router` protocol implementation) |
| `src/voxos/nlu/normalize.py` | slot post-processing (numbers, spoken URLs, key names, fuzzy app names, fillers) |
| `src/voxos/nlu/metrics.py` | segmentation EM / intent acc / slot F1 / full EM / wrong-execution rate / ECE |
| `src/voxos/nlu/baseline.py` | `BaselineRouter`: a hand-written keyword/regex router with the same output |
| `src/voxos/nlu/distill.py` | session logs -> new training examples |
| `scripts/train_router.py` | CLI: train, `--extra logs/sessions/*.jsonl`, `--report-only` |
| `models/router/` | `weights.safetensors` (fp16, 3.2 MB), `config.json`, `vocab.json`, `metrics.json` |
| `data/nlu_eval_real.jsonl` | 174 hand-written, hand-labelled realistic utterances |
| `data/nlu_eval_real_holdout.jsonl` | 60 more, written after all tuning, scored only at the end (see "Honesty notes") |
| `data/nlu_dev.jsonl`, `data/nlu_gen.jsonl` | the synthetic dev and held-out generalization sets used for the numbers below |

## Label conventions

- Every token belongs to exactly one clause. A joiner ("then", "and after that", ",") belongs to the clause it
  introduces. Leading fillers ("ok so um") belong to the first clause, trailing ones to the last. Clause text in the
  `RouterResult` is the exact substring, with leading/trailing punctuation trimmed (never trimming into a slot).
- Slot spans are the bare value: `open the {calendar} app`, `in the {opengrid} folder`,
  `set the volume to {fifty} percent`, `click the {submit} button`.
- `"and"` splits clauses ("open a new terminal and run git pull" is two clauses), except inside a value
  ("search for salt and pepper shrimp", "type milk eggs and bread") and in the fixed continuations
  "start claude ... and ask it to / tell it to / have it {prompt}" and "open a terminal and have it run {command}".
- "open a/new terminal" is `new_terminal`. "open terminal" is `open_app(app=Terminal)`. "open claude" is
  `open_app(Claude)`, while "claude session" / "claude code" / "claude in {path}" is `start_claude`.
- `complex` covers screen-referencing, multi-app or open-ended requests ("figure out why the build is failing and fix
  it", "reply to sarah's last email and tell her i'll be late", "summarize this page"). It is one clause, internal
  "and"s included. `unknown` covers non-commands ("testing one two three").

## Data

**Generator** (`grammar.py`, fully deterministic for a given `(n, split, seed)`; 20k utterances/s):
- 230 templates over 29 intents (161 train, 69 held out), written in a small grammar where `(a|b|)` picks an
  alternative (nested, empty allowed), `{app}` is a slot and `<loc>`/`<pr>` are macros. For example, the
  `start_claude` templates expand to thousands of surface forms.
- Entity pools with a held-out part: 78 apps (16 held out, e.g. Obsidian, Figma, Warp, Final Cut Pro), 67 domains
  (13 held out) with optional paths, 65 shell commands (10 held out). Compositional queries are built from products,
  cities, foods, concepts, teams and companies (each with held-out values). There are also file names, dictation
  texts, note titles and bodies, Claude prompts (verb x object), project paths, click targets, and key combos
  (1/7 of combos held out by hash).
- Open-vocabulary material (15% of slot fills in train/dev): random common-word phrases (sometimes containing
  "and"/"then"/"with") and pseudo app names made of random syllables. These force span detection to use context and
  char n-grams instead of memorized lists.
- ASR noise: three styles. ASR style is lowercase with no punctuation, number words, and spoken URLs/commands
  ("github dot com slash anthropics", "ls dash la"). Whisper style uses capitals, commas, periods, digits and "80%".
  Mixed style combines the two. Other noise: fillers ("um", "uh", "like", "you know") at random positions, restarts
  ("open sa- open safari"), duplicated words, dropped function words.
- Politeness wrappers ("could you please", "I want you to", "go ahead and", ...) and suffixes ("for me", "real
  quick"), utterance prefixes ("ok so", "hey vox") and suffixes ("so yeah", "thanks").
- Chains of 1-6 clauses (27/29/20/12/7/5%) joined by 40 weighted joiners ("and", "then", "and then", ",", ". then",
  "once that's done", "after that", "oh and also", none at all, ...).
- Splits: `train` (40k) and `dev` (2k) never contain held-out templates or entities. `gen` (2k) uses held-out
  entities everywhere and held-out templates half the time. For error analysis it is also split into `gen_entity`
  (held-out entities, train templates) and `gen_template` (held-out templates, train entities).
- `validate()` checks every example: known tags, well-formed BIO, spans inside one clause, every slot allowed by its
  clause's intent, token offsets consistent with the text.

**Real sets**: I wrote these by hand in a bracket markup
(`ok so [open {safari|app}|open_app] then [mute|mute]`) and converted them with `labels.from_markup`. The main set
has 174 utterances: 125 single clause, 49 multi-clause up to 6 clauses, 22 `complex` clauses, plus restarts,
duplicated words, Whisper-style punctuation, number words, spoken URLs, and dictation containing "and"/"then".

## Model

```
tokens -> word embedding (vocab 2,892, min freq 2, 8% word dropout; 35% inside slot spans)
        + mean of hashed char n-gram embeddings (n=2,3,4 + whole token + digit/letter shape; 4,096 buckets, <=24/token)
        + learned absolute positions (max 128)
        -> LayerNorm -> 4 x pre-norm Transformer encoder layer (d=128, 4 heads, GELU MLP 384, dropout 0.1,
           padding masked out of attention keys) -> LayerNorm
        -> bio_head (23 BIO tags) | boundary_head (B/I) | intent_head (29 intents, per token)
```

- **Parameters: 1,579,830** (word emb 370k, n-gram emb 524k, positions 16k, encoder 4 x 165k, heads 7k). Weights
  are stored as fp16 safetensors (3.2 MB) and loaded to fp32.
- Clause intent = softmax(mean of the clause's per-token intent logits / T).
- Loss = CE(BIO) + CE(boundary) + CE(clause intent, pooled over gold clauses) + 0.2 x CE(per-token intent).
- Decoding: a clause starts where P(B) > 0.5. Clauses made only of joiners or fillers merge into a neighbour. BIO
  uses Viterbi with I-x allowed only after B-x/I-x, and only over the tags of the slots the clause's intent allows.
  Intents that need a slot (open_app needs app, and so on) get a recovery pass if decoding found none: take the most
  likely B-x token when P >= 0.05. A URL guard turns `open_url(url="figma")` with no dot/slash/colon into
  `open_app(app="figma")`.
- Post-processing (`normalize.py`, every function idempotent): "fifty" -> "50", "twenty-five" -> "25",
  "half" -> "50", "80%" -> "80". "google dot com" -> "google.com". "command shift four" -> "cmd+shift+4",
  "enter" -> "return". "ls dash la" -> "ls -la". "tilde slash code" -> "~/code". Fillers are stripped from values.
  App names are fuzzy-matched to `known_apps` (constructor argument; default is the ARCHITECTURE.md list) through
  an alias table ("vs code", "chrome", "settings") and difflib (cutoff 0.8). Unknown apps are kept title-cased.
- Inputs longer than 128 tokens become one `complex` clause with confidence 0, so the LLM gets them.

## Training

AdamW (lr 1.5e-3, wd 0.02), 400-step linear warmup then cosine decay to 3e-5, batch 64, length-bucketed padding to
multiples of 16, grad clip 1.0, `mx.compile`d step. Training ran 14 epochs (8,750 steps), with early stopping on dev
full-utterance EM (patience 4) and the best epoch kept. **Training time: 228 s wall** on the M5 GPU, with other
jobs sharing the machine (5-6 s/epoch when idle). Reproduce with
`.venv/bin/python scripts/train_router.py`.

**Calibration.** I fitted a temperature on dev clause logits by NLL grid search: T = 1.16. Synthetic dev is nearly
separable, so ECE was tiny before and after (dev 0.0003 -> 0.0002). On the real set, ECE went from 0.0115 to 0.0111.

**Complex fallback threshold.** I chose it on dev with a cost model: executing a wrong intent costs 1, needlessly
deferring a correct one costs 0.5, and the rule takes the lowest threshold within 2% of the minimum cost. On this
dev set the minimum is at **0.0**: the model's dev mistakes are confident, so no threshold removes them without
deferring more correct clauses. An earlier run chose 0.81 and deferred a correct "open safari" at confidence 0.80 on
real speech, which is why the rule prefers low thresholds. Low-confidence clauses still carry their confidence, so
`RouterResult.confidence` is available to the agent, and `LocalRouter(threshold=...)` overrides the value.

## Results

Full table in `models/router/metrics.json`. Clause-level metrics are over gold clauses. "Wrong exec" is the share of
clauses where the router predicted a *different executable* intent. That is the harmful error; deferring to
`complex` is the safe one.

| Set | System | Seg. EM | Intent acc | Slot F1 | Full EM | Wrong exec |
|---|---|---|---|---|---|---|
| dev (synthetic, 2,000) | **model** | **0.983** | **0.997** | **0.993** | **0.975** | 0.3% |
| | baseline | 0.700 | 0.497 | 0.307 | 0.143 | 15.0% |
| gen: held-out templates + entities (2,000) | **model** | **0.865** | **0.766** | **0.733** | **0.441** | 15.5% |
| | baseline | 0.701 | 0.368 | 0.248 | 0.067 | 12.6% |
|  gen_entity (1,000) | **model** | **0.965** | **0.976** | **0.894** | **0.820** | 2.2% |
|  gen_template (1,000) | **model** | **0.818** | **0.691** | **0.745** | **0.368** | 19.7% |
| **real, hand-written (174)** | **model** | **0.989** | **0.992** | **0.990** | **0.977** | 0.4% |
| | baseline | 0.914 | 0.954 | 0.889 | 0.828 | 2.5% |
| **real holdout, untouched (60)** | **model** | **0.967** | **0.966** | **0.966** | **0.917** | 2.3% |
| | baseline | 0.900 | 0.875 | 0.865 | 0.733 | 2.3% |

Targets on the real set (intent >= 0.93, slot F1 >= 0.90, segmentation EM >= 0.90) are met on both real sets.

**Latency** (`parse()` end to end: tokenize, features, forward, decode, normalize; after warmup, real-set
utterances, other jobs running on the machine):

| Device | p50 | p95 | max |
|---|---|---|---|
| GPU (default) | 1.58 ms | 2.50 ms | 5.7 ms |
| CPU (`device="cpu"`) | 2.54 ms | 4.01 ms | 11.3 ms |

On an idle machine, GPU p50 was 0.57 ms in an earlier run.

## Error analysis

**Real set (4 of 174 wrong):**
- `hey quit slack and quit discord i need to focus`: the model split off "i need to focus" as `switch_app`
  ("focus" is a switch verb). The gold label attaches it to the last clause as noise. This is a genuinely ambiguous
  trailing comment and the only wrong execution on the set.
- `type out see you at noon`: text span stops at "at", so "noon" is dropped.
- `write thanks so much and have a great weekend`: "write X and Y" looks like the `complex` "help me write a cover
  letter and ..." family, so the whole clause is deferred to the LLM. That is safe but unnecessary.
- `volume up volume up`: two clauses with no joiner, merged into one.

**Real holdout (5 of 60 wrong):**
- `what's the apple stock price` -> `read_screen`. "What's the ..." questions look like "what's on my screen". The
  generator has no question-form web searches (and my gold span "apple" is arguably wrong; it should be
  "apple stock price").
- `it's way too loud` -> `confirm`. The confidence of 0.48 is the lowest on the set; "way" broke the learned
  "it's too loud" pattern.
- `hit escape twice` -> keys "escape+twice". The span ran into the repeat count.
- `shut down zoom i'm done with the call` and `find a good sushi place ... and book a table for two`: extra clauses
  were split off trailing chatter / an internal "and". The first is deferred to the LLM (safe). The second stays
  `complex` either way.

**Held-out templates are the weak spot (gen_template full EM 0.37).** These are phrasings the model never saw:
"smack the retry button", "make it so", "get me into telegram", "call it off". Many of these misses become safe
`complex` deferrals, but "Wrong exec" there is 19.7%. Typical patterns: novel verbs ("dig up", "mash", "cycle over
to") get read as the nearest known verb's intent, and novel idioms with no lexical cue ("ship it" = confirm) fail.
This is the expected limit of a template-trained model. The distillation loop exists to close this gap: every
utterance an LLM planner handles successfully becomes new training data.
**Held-out entities generalize well (gen_entity full EM 0.82, slot F1 0.89)** thanks to char n-grams, slot-aware word
dropout and open-vocabulary fills. Before those two changes, `gen` slot F1 was 0.61 and full EM 0.35. Remaining
entity errors are boundary errors on long unseen multiword values ("optimize the websocket server" tagged
partially) and unseen apps whose names are common words ("Things", "Bear").

**Baseline.** The regex router is strong on clean single commands, but it splits on every "and"/"then" (breaking
"salt and pepper shrimp" and "start claude ... and have it ..."). It has no notion of joiner context and collapses on
paraphrases and noise (dev full EM 0.14).

## Distillation

`nlu/distill.py` reads agent session logs (`{"utterance", "plan_source", "actions": [{"tool","args"}], "success"}`).
It keeps successful plans with exactly one real tool call (ignoring done/say/wait/notify/list_apps) and maps the
tool back to an intent: `open_app` -> open_app, `focus_app` -> switch_app, `set_volume{level|delta}` ->
volume_set/up/down, `media{action}` -> media_*, `run_shell` -> run_command, `read_ui` -> read_screen, and so on. It
locates each argument in the utterance with spoken variants ("50" -> "fifty"/"50%", "https://github.com" ->
"github dot com", "Visual Studio Code" -> "vs code", "cmd+t" -> "command t", "~/code/opengrid" -> "opengrid").
Records whose values cannot be found are dropped, never guessed. `click` is skipped because its argument is an AX
path, not the spoken target. Multi-tool plans are skipped because clause boundaries can't be recovered from them.
`scripts/train_router.py --extra logs/sessions/*.jsonl` mixes the results in (repeated 3x by default).

## Tests

`.venv/bin/python -m pytest tests/test_nlu_*.py -q`: 95 pass and 1 slow test is skipped, in about 5 s.
- `test_nlu_data.py`: generator determinism, label consistency on every split, held-out hygiene, grammar
  expansion, markup parsing, tokenizer offset roundtrips, n-gram features.
- `test_nlu_model.py`: shapes, padding invariance (zero and garbage pads), batch independence, pooling,
  constrained decode, a tiny run that overfits a batch, batching/masking, calibration helpers.
- `test_nlu_router.py`: covers the shipped model. It includes a real-set regression guard (intent >= 0.93, slot
  F1 >= 0.90, seg >= 0.90, full EM >= 0.85, wrong exec <= 3%), model-vs-baseline checks on real and dev, latency
  (p50 < 10 ms), end-to-end normalized slots, complex fallback, threshold override, `known_apps`, empty and overlong
  input, Router protocol conformance, save/load roundtrip with identical outputs, batched == single parsing, and
  normalization unit tests.
- `test_nlu_distill.py`: mapping, rejections, word-boundary matching, log file to `train()` mixing, CLI.
  `VOXOS_SLOW_TESTS=1` runs a full from-scratch training and asserts the real-set targets.

## Honesty notes

- I wrote the 174-utterance real set before tuning the generator, but I then looked at its errors and made
  generic changes because of them: query time suffixes, the URL guard, the threshold rule, required-slot recovery,
  and fixing a template that contradicted the "open X and ..." convention. So it is partly a development set. To
  get an untouched number, I wrote `nlu_eval_real_holdout.jsonl` (60 utterances) after those choices. It was scored
  twice: once on the previous model (full EM 0.900, intent 0.966, slot F1 0.966) and once on the shipped model
  (0.917 / 0.966 / 0.966). Nothing was tuned on it.
- I wrote both the real sets and the baseline regexes, which makes the baseline's real-set numbers optimistic (its
  patterns cover my phrasing habits). On synthetic data, the baseline is far weaker.
- Both real sets are typed text imitating ASR output from one author, not real microphone transcripts. The
  distillation loop is how real usage should take over.
