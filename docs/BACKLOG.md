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
4. **Hard set, what's left (39 tasks, qwen2.5:7b; `bench --planner ollama --file data/benchmark_hard.jsonl`):**
   a contact form missing a required field (the 7B fills it from another value instead of asking: a guard for an
   email address put into a field not labelled for one would help), "open my project" with several projects
   (picks one instead of asking), clarify turns that end with "no answer" / a declined read-back under load, and
   "open the second one" after a find whose question went unanswered. Run-to-run spread is about 3 tasks.
5. **"go to X" with the browser open opens a new tab** (Sim and `open URL` on the Mac), so "go back" after it has
   no page to go back to. A person would type X into the current tab's address bar. Doing that changes what
   "go to" does everywhere: the user's call.
6. **Messaging, the rest.** "ask X for Y", "tell X about Y", questions with noun subjects and regular past tense
   ("ask X if the package arrived"); group chats named without "group"/"chat".

When the queue runs low, refill it from what the harness and the benchmarks show is weakest.

## Done
- Browser references: tabs by position ("close the first one", "the other tab", "the second tab", "that tab",
  "the youtube tab"), Back / Forward / Reload (browser_nav), "open the wikipedia result"; closing a tab never quits
  the browser (rules, literal pre-pass, and a guard on LLM quit_app). 4 hard-set tasks added.
- Forms field by field: Mail compose and reply (agent/compose.py), web forms and in-app forms by their labels
  (fill_form, executors/forms.py), System Settings switches (set_toggle, agent/settings.py); several "Label: value"
  pairs typed into one field are sent back; a rules step blocked by a dialog answers it cautiously and retries.
- Hard LLM set (data/benchmark_hard.jsonl, 35 tasks: 4-6 step chains, failures mid-chain, dialogs, forms, references
  across turns, refuse/confirm, one clarifying question). qwen2.5:7b 12/35 -> 27/35; old 61 LLM tasks still 61/61.
  Sim: dialogs, web forms, asked/confirmed in the snapshot. Agent: open_file, add_to_note, mute, close_tab(query),
  read the app after a failed click, no repeated looks, no made-up field values, ask before picking one of several
  files, bare references refused, literal steps recover through the LLM.
- Messaging: object pronouns stay as said in first-person messages; a request after the message ("... and then turn
  the volume down") runs after it; spoken punctuation ("comma", "question mark", final "period").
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
