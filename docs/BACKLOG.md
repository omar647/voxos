# VoxOS backlog (offline improvement loop)

Work is done **offline only**: SimBackend, synthetic speech written to files with `say -o`, and the benchmarks.
Nothing touches the real desktop (no MacBackend, no osascript/open/keystrokes, no audible `say`, no messages sent).

Principle for every fix: VoxOS does what was said, literally and step by step, the way a person would.
Fix the general cause; never special-case a benchmark task or a single phrase.

Gate: the full test suite must pass, and the rules benchmark (`./voxos bench --planner rules`) must not regress.

## Queue (top first)

1. **Rules benchmark, what's left (139/150):** 9 recovery tasks (an app that isn't installed -> its website or
   another app; the LLM planner does these, 10/10 in auto; doing it in rules would substitute what was said, so it
   needs the user's call), `ref-website-npm` ("open the same folder in a new terminal and run npm install", router
   says complex), `ui-mail-compose-to` (complex).
2. **Auto benchmark (qwen2.5:7b, 51/61):** chain tasks are the weakest (19/26). Analyze the transcripts; improve
   prompting, plan validation and recovery in general ways.
3. **Messaging phrasing corpus.** Build a broad test set: "ask X if he's coming" -> "Are you coming?",
   "tell X I said hi", "let X know I'm late", "text X and Y ...", quoted vs reported speech, names that are
   also words. Fix what fails.
4. **Literal-steps coverage.** "open youtube and search for X", "go to X and click Y", "in notes type X",
   "open X then Y then Z". Test set, then general fixes.
5. **Dictation quality.** Bias toward contact names and app names, number words, spelled names, punctuation
   for dictated text. Measure with the harness's WER.
6. **Robustness.** Wake word not heard at all under chatter (11/72 "Vox, ..." chatter clips); a spoken wake
   word that isn't a word at all would help ("Hey Vox" / a two-syllable name: user's call). Commands split by a
   pause after a whole clause ("Open Safari." / "and go to github.com", docs/VOICE_E2E.md).
7. **Safety regression suite.** Every DANGEROUS path is confirmed; injection text in pages/messages never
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
- click_text near-misses: labels ranked by shared words; exactly one label with every word is clicked, several ->
  the top three offered, the vision model never picks a named target.
- Rules benchmark 125 -> 139/150: references ("close it", "the other app", "go back to the other one"), spoken
  corrections ("I mean", "never mind, ..."), run-on clauses, spelled app names, whole spoken domains and folder
  names, greetings in chains, "play ... at volume N", "in mail, click ...", the address bar.
- Wake word under chatter: sound-alikes (learned across voices + a near-"Vox" neighbourhood) only before a request,
  a second listen when the trim cut "Vox" off ("Vox, ..." chatter 29/72 -> 38/72, clean 58 -> 62, quiet 57 -> 60;
  room false wakes 6/24 -> 1/24). See docs/VOICE_E2E.md.
