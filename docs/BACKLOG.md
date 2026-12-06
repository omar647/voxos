# VoxOS backlog (offline improvement loop)

Work is done **offline only**: SimBackend, synthetic speech written to files with `say -o`, and the benchmarks.
Nothing touches the real desktop (no MacBackend, no osascript/open/keystrokes, no audible `say`, no messages sent).

Principle for every fix: VoxOS does what was said, literally and step by step, the way a person would.
Fix the general cause; never special-case a benchmark task or a single phrase.

Gate: the full test suite must pass, and the rules benchmark (`./voxos bench --planner rules`) must not regress.

## Queue (top first)

1. **Latency.** Keep the speech model warm while listening (tiny periodic inference, low cost). Use an adaptive
   end-of-speech pause: shorter when the partial transcript is already a complete command. Measure with the harness.
2. **click_text near-misses.** "h100 index" found no label; the page had "H100 80GB SXM5 NEOCLOUD ... index".
   Rank labels by shared words (all target words present -> strong candidate), not just by string ratio. Still
   never click a guess for a named text target; offer the closest labels instead.
3. **Rules benchmark failures** (docs/RESULTS_rules.md): analyze each failure group (recovery, ui, reference,
   chain) and fix general causes.
4. **Auto benchmark (qwen2.5:7b, 51/61):** chain tasks are the weakest (19/26). Analyze the transcripts; improve
   prompting, plan validation and recovery in general ways.
5. **Messaging phrasing corpus.** Build a broad test set: "ask X if he's coming" -> "Are you coming?",
   "tell X I said hi", "let X know I'm late", "text X and Y ...", quoted vs reported speech, names that are
   also words. Fix what fails.
6. **Literal-steps coverage.** "open youtube and search for X", "go to X and click Y", "in notes type X",
   "open X then Y then Z". Test set, then general fixes.
7. **Dictation quality.** Bias toward contact names and app names, number words, spelled names, punctuation
   for dictated text. Measure with the harness's WER.
8. **Robustness.** Wake-word false triggers and invented text under chatter/noise (harness noise variants).
9. **Safety regression suite.** Every DANGEROUS path is confirmed; injection text in pages/messages never
    becomes an action.

When the queue runs low, refill it from what the harness and the benchmarks show is weakest.

## Done
- Offline voice harness: `scripts/voice_e2e.py`, docs/VOICE_E2E.md.
- The 5-14 s transcription delay: speech-model memory paged out under memory pressure (models now wired) and
  background voices holding the VAD open (relative end of speech). See docs/VOICE_E2E.md.
