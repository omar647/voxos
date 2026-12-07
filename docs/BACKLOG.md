# VoxOS backlog (offline improvement loop)

Work is done **offline only**: SimBackend, synthetic speech written to files with `say -o`, and the benchmarks.
Nothing touches the real desktop (no MacBackend, no osascript/open/keystrokes, no audible `say`, no messages sent).

Principle for every fix: VoxOS does what was said, literally and step by step, the way a person would.
Fix the general cause; never special-case a benchmark task or a single phrase.

Gate: the full test suite must pass, and the rules benchmark (`./voxos bench --planner rules`) must not regress.

## Queue (top first)

1. **Rules benchmark, what's left (141/150):** the 9 recovery tasks (an app that isn't installed -> its website or
   another app). The LLM planner does these (10/10); doing it in rules would substitute what was said, so it needs
   the user's call.
2. **Dictation quality.** Bias toward contact names and app names, number words, spelled names, punctuation
   for dictated text. Measure with the harness's WER (scripts/voice_e2e.py).
3. **Robustness.** Wake word not heard at all under chatter (11/72 "Vox, ..." chatter clips); a spoken wake
   word that isn't a word at all would help ("Hey Vox" / a two-syllable name: user's call). Commands split by a
   pause after a whole clause ("Open Safari." / "and go to github.com", docs/VOICE_E2E.md).
4. **Harder LLM benchmark.** The 61 LLM tasks now pass 61/61 with qwen2.5:7b, so they no longer show what is weak.
   Add longer chains, chains with a failure in the middle, multi-turn references across apps, and form filling.
5. **Messaging, the rest.** "ask X for Y", "tell X about Y", questions with noun subjects and regular past tense
   ("ask X if the package arrived"); group chats named without "group"/"chat".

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
- Messaging phrasing corpus (tests/test_messaging_corpus.py, 123 cases): ask X if/whether/wh -> a direct question,
  tell X I said hi -> "Hi", let X know, tell/ask X to -> "Can you ...?", remind X to/that/about, say hi to X, wish X,
  object pronouns about the recipient, named group chats, several recipients (one confirmed message each).
- LLM chains (qwen2.5:7b, LLM-only on the 61 reasoning tasks: 52/61 -> 61/61; chains 20/26 -> 26/26; auto
  147/150 -> 150/150): plan coverage against the router's clauses (a dropped or merged part is sent back once),
  "open a terminal and run X" runs X in that terminal, references resolved in the context, clicks on paths never
  read are refused, 45 s planning timeout for long chains on a cold prompt cache.
- Literal steps (tests/test_literal_coverage.py): search on the site named, "in <app>, ..." happens in that app,
  "go to X and click Y", fields by their labels ("put X in the to field"), "open <folder> in a terminal".
- Safety regression suite (tests/test_safety_regression.py); a typed line break in a chat app is confirmed like
  Return.
