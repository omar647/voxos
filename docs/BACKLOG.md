# VoxOS backlog (offline improvement loop)

Work is done **offline only**: SimBackend, synthetic speech written to files with `say -o`, and the benchmarks.
Nothing touches the real desktop (no MacBackend, no osascript/open/keystrokes, no audible `say`, no messages sent).

Principle for every fix: VoxOS does what was said, literally and step by step, the way a person would.
Fix the general cause; never special-case a benchmark task or a single phrase.

Gate: the full test suite must pass, and the rules benchmark (`./voxos bench --planner rules`) must not regress.

## Queue (top first)

1. **click_text near-misses.** "h100 index" found no label; the page had "H100 80GB SXM5 NEOCLOUD ... index".
   Rank labels by shared words (all target words present -> strong candidate), not just by string ratio. Still
   never click a guess for a named text target; offer the closest labels instead.
2. **Rules benchmark failures** (docs/RESULTS_rules.md): analyze each failure group (recovery, ui, reference,
   chain) and fix general causes.
3. **Auto benchmark (qwen2.5:7b, 51/61):** chain tasks are the weakest (19/26). Analyze the transcripts; improve
   prompting, plan validation and recovery in general ways.
4. **Messaging phrasing corpus.** Build a broad test set: "ask X if he's coming" -> "Are you coming?",
   "tell X I said hi", "let X know I'm late", "text X and Y ...", quoted vs reported speech, names that are
   also words. Fix what fails.
5. **Literal-steps coverage.** "open youtube and search for X", "go to X and click Y", "in notes type X",
   "open X then Y then Z". Test set, then general fixes.
6. **Dictation quality.** Bias toward contact names and app names, number words, spelled names, punctuation
   for dictated text. Measure with the harness's WER.
7. **Robustness.** The wake word under chatter: Parakeet hears "Vox" as Box/Fox/Boss/Bobs/Voffs/Vosk (harness with
   "Vox, ..." commands: 27/67 chatter vs 48/67 without the wake word). Wake-word false triggers from the room.
   Commands split by a pause after a whole clause ("Open Safari." / "and go to github.com", docs/VOICE_E2E.md).
8. **Safety regression suite.** Every DANGEROUS path is confirmed; injection text in pages/messages never
    becomes an action.

When the queue runs low, refill it from what the harness and the benchmarks show is weakest.

## Done
- Offline voice harness: `scripts/voice_e2e.py`, docs/VOICE_E2E.md.
- The 5-14 s transcription delay: speech-model memory paged out under memory pressure (models now wired) and
  background voices holding the VAD open (relative end of speech). See docs/VOICE_E2E.md.
- Chatter robustness: trim to the main speaker, fillers-only transcripts ignored, end of speech on the 200 ms
  level (chatter 31/67 -> 48/67, WER 45.6% -> 16.7%; clean/quiet/noise unchanged). See docs/VOICE_E2E.md.
- Latency: transcribe at the pause, keep-warm every 1 s, hold after an unfinished sentence (end of speech ->
  transcript median clean 846 -> 330 ms, chatter 1913 -> 667 ms, quiet 448 -> 247 ms). The adaptive early end
  was measured and dropped (no faster, cut chains at commas).
