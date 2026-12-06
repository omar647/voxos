# Voice end-to-end (offline harness)

Synthetic commands (macOS voices, written to files with `say -o`, never played) streamed in 30 ms frames at real-time pace through EnergyVAD -> HybridSTT (Parakeet, Whisper large-v3-turbo when unsure) -> the `voxos listen` agent wiring on SimBackend (planner: rules). Each run is judged by the task's benchmark predicates on the final snapshot. Latencies are measured from the moment the speaker stops. Synthetic voices are a repeatable stand-in, not a human at a mic. Reproduce: `scripts/voice_e2e.py`.

Run: 2026-12-06 06:31; 67 tasks (5 single-utterance tasks left out because they fail in text mode too); voices Samantha, Daniel, Karen, Moira; wall time not meaningful (the Mac slept during the run). Load: keep-warm every 1 s, speech models wired.

## Latency per stage (speech clips, all conditions)

| Stage | n | median | p95 | max |
|---|---:|---:|---:|---:|
| end of speech -> VAD fires | 200 | 333 ms | 1219 ms | 3208 ms |
| VAD -> transcript | 200 | 0 ms | 103 ms | 532 ms |
| end of speech -> transcript | 200 | 333 ms | 1323 ms | 3208 ms |
| transcript -> plan | 189 | 7 ms | 19 ms | 59 ms |
| plan -> actions done | 189 | 2 ms | 8 ms | 1439 ms |
| end of speech -> done | 200 | 348 ms | 1336 ms | 3221 ms |

### clean

| Stage | n | median | p95 | max |
|---|---:|---:|---:|---:|
| end of speech -> VAD fires | 67 | 330 ms | 360 ms | 625 ms |
| VAD -> transcript | 67 | 0 ms | 0 ms | 1 ms |
| end of speech -> transcript | 67 | 330 ms | 360 ms | 625 ms |
| transcript -> plan | 65 | 8 ms | 18 ms | 51 ms |
| plan -> actions done | 65 | 2 ms | 9 ms | 1439 ms |
| end of speech -> done | 67 | 339 ms | 377 ms | 1721 ms |

### chatter

| Stage | n | median | p95 | max |
|---|---:|---:|---:|---:|
| end of speech -> VAD fires | 67 | 667 ms | 1229 ms | 1363 ms |
| VAD -> transcript | 67 | 0 ms | 446 ms | 532 ms |
| end of speech -> transcript | 67 | 667 ms | 1405 ms | 1708 ms |
| transcript -> plan | 61 | 7 ms | 16 ms | 59 ms |
| plan -> actions done | 61 | 2 ms | 4 ms | 613 ms |
| end of speech -> done | 67 | 684 ms | 1408 ms | 1718 ms |

### quiet

| Stage | n | median | p95 | max |
|---|---:|---:|---:|---:|
| end of speech -> VAD fires | 66 | 247 ms | 597 ms | 3208 ms |
| VAD -> transcript | 66 | 0 ms | 0 ms | 90 ms |
| end of speech -> transcript | 66 | 247 ms | 597 ms | 3208 ms |
| transcript -> plan | 63 | 6 ms | 20 ms | 48 ms |
| plan -> actions done | 63 | 2 ms | 10 ms | 613 ms |
| end of speech -> done | 66 | 263 ms | 619 ms | 3221 ms |

## Success per condition

| Condition | Clips | Task passed | Mean WER | Whisper 2nd pass | VAD held open | Held (unfinished) | Ignored |
|---|---:|---:|---:|---:|---:|---:|---:|
| clean | 67 | 59/67 | 10.7% | 0 | 0 | 2 | 0 |
| chatter | 67 | 48/67 | 16.7% | 32 | 60 | 2 | 17 |
| quiet | 67 | 55/67 | 16.1% | 0 | 0 | 9 | 0 |
| noise | 6 | 6/6 (nothing invented) | - | 0 | 5 | 0 | 5 |

<details><summary>Failed clips</summary>

- `simple-open-claude-app` (clean): heard 'Open the clawed app.'; FAIL {'path': 'frontmost', 'eq': 'Claude'} (actual: 'Finder')
- `simple-open-claude-app` (chatter): heard 'Open the clawed app.'; FAIL {'path': 'frontmost', 'eq': 'Claude'} (actual: 'Finder')
- `simple-open-claude-app` (quiet): heard 'Open the claw data.'; FAIL {'path': 'frontmost', 'eq': 'Claude'} (actual: 'Finder')
- `simple-quit-slack` (chatter): heard 'Close slap.'; no words / noise
- `simple-switch-finder` (chatter): heard 'Switch to find out.'; no words / noise
- `simple-switch-finder` (quiet): heard 'finder.'; FAIL {'path': 'frontmost', 'eq': 'Finder'} (actual: 'Safari')
- `simple-url-hn` (clean): heard 'OpenNewsacombinator.com'; FAIL {'any': 'browser.tabs', 'where': {'url': {'icontains': 'ycombinator'}}}
- `simple-url-hn` (chatter): heard 'OpenNewsacombinator.com'; FAIL {'any': 'browser.tabs', 'where': {'url': {'icontains': 'ycombinator'}}}
- `simple-url-hn` (quiet): heard 'OpenNewsacombinator.com'; FAIL {'any': 'browser.tabs', 'where': {'url': {'icontains': 'ycombinator'}}}
- `simple-search-ramen` (chatter): heard 'Loose all best ramen in Chicago.'; FAIL {'any': 'browser.tabs', 'where': {'url': {'icontains': 'ramen'}}}
- `simple-search-lofi` (clean): heard 'Search for lo-fi beats.'; FAIL {'any': 'browser.tabs', 'where': {'url': {'icontains': 'lofi'}}}
- `simple-search-lofi` (chatter): heard 'Search for lo-5Bs.'; no words / noise
- `simple-search-lofi` (quiet): heard 'Search for lo-fi beats.'; FAIL {'any': 'browser.tabs', 'where': {'url': {'icontains': 'lofi'}}}
- `simple-mute` (chatter): heard 'News.'; FAIL {'or': [{'path': 'muted', 'eq': True}, {'path': 'volume', 'eq': 0}]}
- `simple-mute` (quiet): heard ''; FAIL {'or': [{'path': 'muted', 'eq': True}, {'path': 'volume', 'eq': 0}]}
- `simple-next` (chatter): heard 'Skip this song.'; FAIL {'path': 'media.track_index', 'gte': 1} (actual: 0)
- `simple-next` (quiet): heard 'this song.'; FAIL {'path': 'media.track_index', 'gte': 1} (actual: 0)
- `simple-terminal-cmd` (chatter): heard 'Lum gets status in a new terminal.'; no words / noise
- `simple-claude-opengrid` (clean): heard 'Start clot in my append grid folder.'; FAIL {'any': 'claude_sessions', 'where': {'path': {'icontains': 'opengrid'}}}
- `simple-claude-opengrid` (chatter): heard 'Start plot in my append grid folder.'; FAIL {'any': 'claude_sessions', 'where': {'path': {'icontains': 'opengrid'}}}
- `simple-claude-opengrid` (quiet): heard 'Start clot in my append grid folder.'; FAIL {'any': 'claude_sessions', 'where': {'path': {'icontains': 'opengrid'}}}
- `simple-note-body` (chatter): heard 'Create a note titles meeting notes that says call var back free.'; FAIL {'any': 'notes', 'where': {'title': {'icontains': 'meeting'}, 'body': {'icontains': 'bob'}}}
- `chain-safari-github` (clean): heard 'Open Safari and go to jithub.com.'; FAIL {'any': 'browser.tabs', 'where': {'url': {'icontains': 'github.com'}}}
- `chain-safari-github` (chatter): heard 'Open Safari and go to jithub.com.'; unclear (0.23)
- `chain-safari-github` (quiet): heard 'Open Safari and go to jithub.com.'; FAIL {'any': 'browser.tabs', 'where': {'url': {'icontains': 'github.com'}}}
- `chain-claude-prompt` (chatter): heard "Start called in the box's folder and ask it to fix the failing test."; FAIL {'any': 'claude_sessions', 'where': {'path': {'icontains': 'voxos'}, 'prompt': {'icontains': 'test'}}}
- `chain-chrome-youtube` (chatter): heard 'Shape and Chrome and go to YouTube.'; no words / noise
- `chain-vscode-dotfiles` (quiet): heard 'Open versus code in the terminal and then start clawed in the .files folder.'; FAIL {'path': 'running', 'contains': 'Visual Studio Code'} (actual: ['Finder']); FAIL {'any': 'claude_sessions', 'where': {'path': {'icontains': 'dotfiles'}}}
- `chain-hn-volume` (clean): heard 'Go to newsercombinator.com, then set the volume to 40.'; FAIL {'any': 'browser.tabs', 'where': {'url': {'icontains': 'ycombinator'}}}
- `chain-hn-volume` (chatter): heard 'Go to musiccombinator.com, then set the volume to fourteen.'; FAIL {'any': 'browser.tabs', 'where': {'url': {'icontains': 'ycombinator'}}}; FAIL {'path': 'volume', 'eq': 40} (actual: 14)
- `chain-hn-volume` (quiet): heard 'Go to newsercombinator.com.'; FAIL {'any': 'browser.tabs', 'where': {'url': {'icontains': 'ycombinator'}}}
- `chain-switch-back` (clean): heard 'Launch slackened calendar then switched back to Safari.'; FAIL {'path': 'running', 'contains': 'Slack'} (actual: ['Finder', 'Safari']); FAIL {'path': 'running', 'contains': 'Calendar'} (actual: ['Finder', 'Safari'])
- `chain-switch-back` (chatter): heard 'Launch slackened calendar then switched back to Safari.'; FAIL {'path': 'running', 'contains': 'Slack'} (actual: ['Finder', 'Safari']); FAIL {'path': 'running', 'contains': 'Calendar'} (actual: ['Finder', 'Safari'])
- `chain-switch-back` (quiet): heard 'Launch slackened calendar then switched back to Safari.'; FAIL {'path': 'running', 'contains': 'Slack'} (actual: ['Finder', 'Safari']); FAIL {'path': 'running', 'contains': 'Calendar'} (actual: ['Finder', 'Safari'])
- `dis-saffari` (chatter): heard 'Um can you open safer?'; FAIL {'path': 'frontmost', 'eq': 'Safari'} (actual: 'Finder')
- `dis-volume-twenty` (clean): heard 'Set volume to a 20.'; FAIL {'path': 'volume', 'eq': 20} (actual: 50)
- `dis-volume-twenty` (quiet): heard 'Set volume to a 20.'; FAIL {'path': 'volume', 'eq': 20} (actual: 50)
- `dis-spotty-fly` (chatter): heard 'Open Scotty Fly.'; FAIL {'path': 'frontmost', 'eq': 'Spotify'} (actual: 'Finder')
- `dis-no-wait-notes` (chatter): heard 'Open no wait open no.'; FAIL {'path': 'frontmost', 'eq': 'Notes'} (actual: 'Finder')

</details>

Notes: "VAD -> transcript" is ~0 because the transcript is made at the speaker's pause (see Latency below). In
**chatter**, "VAD held open" counts clips where an utterance was still open when the clip ended: after the
command, the room's voices open new utterances (transcribed, usually ignored or harmless); the command itself now
closes ~0.6 s after the speaker stops. Clean-clip failures are recognition errors ("open versus code").

## Transcription delay (end of speech -> transcript of 5-14 s, seen once live)

**Reproduced, two separate causes.** Both fixed; numbers below are from this harness on the user's Mac (Apple M5,
16 GB, ~17-19 GB of swap in use from other apps during the runs).

### 1. Speech-model memory paged out between utterances (the big one)

Full run (207 clips, real-time pace, Ollama not loaded), VAD -> transcript:

| | median | p95 | max | clips > 2 s | clips > 5 s |
|---|---:|---:|---:|---:|---:|
| before (models not wired) | 420 ms | 8985 ms | 35753 ms | 23/193 | 16/193 |
| after (`keep_resident()`, 3.2 GB wired) | 388 ms | 974 ms | 4743 ms | 2/193 | 0/193 |

The slow calls came in bursts on any clip, in Parakeet and Whisper alike, with 4-25x the usual page faults (minor
faults, i.e. memory coming back from the macOS compressor). Under memory pressure macOS compresses the idle MLX
weights while the mic waits; the next transcription waits for them. `voxos listen` now calls
`stt.keep_resident()` after warm-up (MLX `set_wired_limit` at the loaded size). The two runs were back to back, not
interleaved, so the system load was similar but not identical.

### 2. Background voices keep the utterance open

The VAD only ended an utterance after 350 ms under an absolute threshold, which quieter background voices pass.
With chatter continuing 6 s after the command (`--tail 6 --fast`, 67 commands): end of speech -> VAD fires median
6.0 s before, 3.7 s after; tasks passed 20/67 before, 39/67 after. Clean and quiet were identical (59/67 and 57/67,
same WER, same splits). Fix: `EnergyVAD(end_drop_db=12, end_quiet_ms=600)`: 600 ms of frames 12 dB under the
speaker's own (decaying) peak level also ends the utterance; real silence still ends it after 350 ms.
`--vad-end-drop off` measures the old behaviour. (Since superseded: the level is now smoothed over 200 ms, 8 dB, decaying 1.5 dB/s; see
"Robustness under chatter".) p95 is still ~6 s when the background voices are nearly as loud
as the speaker (5 dB under): energy alone can't separate those.

### Also found

- **Ollama.** A model load or generation running at the same moment can slow a transcription (one load-time
  clip took 8.6 s, one 12 s; while generating, Parakeet ran 0.3-0.6 s instead of 0.1 s), but it was not needed:
  a 20 s stall also happened with the model loaded and idle, and cold loads didn't always stall. Changes:
  `OllamaPlanner._ensure_loaded` now loads with the chat's `num_ctx` (it loaded at Ollama's default 4096 and the
  8192 chat then had to load it again, from Ollama's reload-on-option-change behaviour; not timed live), and
  `voxos listen` loads the planner model before listening so a load doesn't land mid-conversation.
- **Thread bug.** Parakeet loaded/warmed on one thread failed on another ("There is no Stream(cpu, 1) in current
  thread"); VoiceSession transcribes on whichever thread feeds it. Weights are now materialised at load (as the
  router already did). `voxos listen` feeds from the main thread, so this wasn't the live cause.
- **Ruled out:** MLX router parsing in another thread at 20 Hz (no change: median 115 ms), feeding from a non-main
  thread (after the fix), Whisper second pass itself (0.4-0.5 s warm, forced on every clip), 45 s idle gaps (0.3 s
  after GPU idle, matches the known ~300-400 ms), the in-process retrainer (trains in a child process and never
  triggered: 40 logged turns < 50). In VoiceSession nothing queues a transcript: STT runs synchronously in
  `on_utterance` on the feed thread; `_lock` is only held to hand off to the agent worker; the half-duplex mute and
  echo tail drop audio while VoxOS speaks (lost, not delayed). One remaining risk: a slow transcription blocks the
  feed thread, so the mic queue (500 x 20 ms = 10 s) backs up and the next utterance is late too.

## Robustness under chatter (2026-12-06)

Chatter was the weakest condition: other voices opened the VAD before the command and held it open after, and the
recogniser wrote them into the command ("Open the terminal in the last few years."). Each idea was measured on
the harness clips; accuracy experiments ran offline on the same clips (VAD on the audio clock, then the real
HybridSTT and agent), latency in the real-time harness.

**Kept:**

1. **Trim to the main speaker** (`vad.main_speaker`, applied in `VoiceSession` before recognition). Level smoothed
   over 200 ms; keep from the first to the last window within 8 dB of the loudest, padded 0.2 s before and 0.35 s
   after; a side is only cut when what's cut holds other sound (within 25 dB of the speaker), so in a quiet room the
   recogniser gets exactly the audio it got before. Only the ends are cut.
2. **Fillers alone are junk** (`stt.FILLERS`): trimmed fan noise came back from Parakeet as "Mm-hmm." / "'Kay."
   (6 of 46 noise-only clips). A transcript made only of fillers is now ignored, like "Thank you." already was.
3. **End of speech on the smoothed level** (`EnergyVAD` defaults `end_drop_db=8`, `level_window_ms=200`,
   `level_decay_db_s=1.5`; was 12 dB per frame, decaying 3 dB/s). Per frame, the room's voices peaked within 12 dB
   of the speaker often enough to keep the utterance open.

Offline, same clips (chatter = two voices 5 dB under the speaker; 46 noise clips = the harness's 6 + 40 more fan
noise / hiss clips):

| Variant | chatter passed | chatter WER | clean | quiet | noise invented |
|---|---:|---:|---:|---:|---:|
| before | 31/67 | 45.6% | 59/67 | 55/67 | 0/46 |
| oracle trim (true speech span, upper bound for trimming) | 45/67 | 23.8% | - | - | - |
| trim, cut always (no "other sound" test) | 47/67 | 20.4% | 57/67 | 55/67 | - |
| trim (kept) | 48/67 | 18.0% | 59/67 | 55/67 | 6/46 |
| trim + fillers are junk (kept) | 48/67 | 18.0% | 59/67 | 55/67 | 0/46 |

Not tuned to one loudness: with the background voices 2 dB under the speaker, 26/67 -> 44/67 (WER 61% -> 31%); 10
dB under, 51/67 -> 52/67 (WER 16.6% -> 13.8%).

End of speech with chatter going on 6 s after the command (offline, audio clock, `clips --tail 6`):

| VAD rule | chatter: speaker stops -> VAD closes, median / p95 | clean | quiet |
|---|---:|---:|---:|
| 12 dB per frame, decay 3 dB/s (before) | 3670 / 5950 ms | 360 / 380 ms | 250 / 330 ms |
| 8 dB over 200 ms, decay 3 dB/s | 640 / 3940 ms | same | same |
| 10 dB over 200 ms, decay 1.5 dB/s | 690 / 4760 ms | same | same |
| 8 dB over 200 ms, decay 1.5 dB/s (kept) | 620 / 1180 ms | same | same |

Tasks passed and WER were the same for every VAD rule (49/67 chatter, 59/67 clean, 57/67 quiet on these clips).
Risk: a speaker whose own smoothed level stays 8 dB under their peak for 600 ms is ended early; none of the
synthetic voices were (same number of split utterances in clean and quiet). Counting only sub-level sound (not
silence) toward the 600 ms was tried to protect a pause followed by a soft word; it raised chatter p95 to 3400 ms,
so it was dropped.

**Dropped (measured, didn't help):**

- *Per-word timestamps from Parakeet* (drop words whose 200 ms level is 8 dB under the loudest): on the whole
  utterance 27/67 -> 29/67 (Parakeet alone), after the trim 47/67 -> 47/67 (WER 20.1% -> 19.8%). The trim already
  removes those words, and decoding the trimmed audio is better than filtering words out of a mixed decode.
- *Re-parse a prefix when the transcript doesn't parse*: after the trim, an upper bound (picking the prefix with the
  task's own checks) fixed 1 of 19 chatter failures, by luck ("Switch to find"). The remaining failures are words
  masked inside the command, not appended chatter.
- *"Vox" as an anchor* (commands spoken as "Vox, ..."; take only what follows a wake word found anywhere): +1 clip
  (21 -> 22/67 untrimmed, 27 -> 27/67 trimmed). The bottleneck is the wake word itself under chatter: Parakeet
  hears "Box", "Fox", "Boss", "Bobs", "Voffs", "Vosk", "Fucks" (the wake regex knows box/fox only). Also found: a
  comma pause after "Vox," splits it into its own utterance in clean speech ("Vox" / "Open Safari."), which the
  follow-up window handles.
- *Second Parakeet pass on the whole utterance to veto short trimmed results* (instead of the filler list): fixed the
  noise clips but lost 3 real chatter commands (Parakeet returns nothing for some full chatter utterances).

## Wake word under chatter (2026-12-06)

`scripts/voice_e2e.py --wake` says "Vox," before each command and runs the session with wake words on (as `voxos
listen` does); the `room` condition is 24 sentences said near the mic to someone else, over the same chatter, with
no wake word (requests to other people, sentences starting with "Box", "Fox", "Boss", "Docs", "Max, could you...").
Anything accepted from a room clip is a false wake. Same clips and agent for every row (`--fast`, 72 tasks, test
voices Samantha, Daniel, Karen, Moira):

| Wake gate | clean | chatter | quiet | room: false wakes |
|---|---:|---:|---:|---:|
| no wake word said, wake words off (reference) | 65/72 | 52/72 | 60/72 | - |
| before: "vox" plus box/fox anywhere at the start | 58/72 | 29/72 | 57/72 | 6/24 |
| learned sound-alikes, only before a request | 62/72 | 35/72 | 60/72 | 4/24 |
| + near-"Vox" words (v/b/f onset, one vowel, s/x end), second listen (kept) | 62/72 | 38/72 | 60/72 | 1/24 |

**Kept:**

1. **Sound-alikes only before a request** (`voice/wake.py`). "Vox" itself wakes as before. A sound-alike counts
   only at the start and only when the rest starts like a request (`nlu.normalize.looks_like_request`: an
   imperative verb, question word or command noun after fillers and "can you"). "Box it up and send it back" and
   "Fox News had it on" no longer wake (they did before: box/fox were plain aliases). A sound-alike alone ("Vogs."
   when the comma pause split it off) opens a quiet 8 s window for a request; no "Yes?".
2. **Learned sound-alikes** (`scripts/learn_wake_aliases.py` -> `voice/wake_aliases.json`): "Vox, <command>" in
   16 train voices x 36 training commands, clean and with chatter (train voices, commands and background voices all
   disjoint from the harness's), trimmed and transcribed like the session. First words heard in place of "Vox" in
   at least 3 voices that also sound like it: box, facts, flags, flocks, flox, flux, fox, fucks, locks, lux, marks,
   max, mox, rox, vax, vlogs, voice, votes. "right", "what's", "the", "but" also came back first (the wake word was
   dropped) and are filtered out by `sounds_like_vox`. The wake word was not heard at all in 94/1152 train clips.
3. **Near-"Vox" words** (`_NEAR_VOX`): the test voices also gave Vogs, Voffs, Bobs, Vars, Voss, too varied to
   learn one by one; a lips-onset consonant, one vowel sound and an s/x ending covers them (not "boxes").
4. **Second listen**: a request with no wake word, with the speaker trim on, is transcribed again with 0.8 s more of
   the start kept; if that starts with the wake word it counts (+3 chatter clips: the trim had cut a softer "Vox,").
   Costs one extra Parakeet call only for wake-less requests. 2.0 s instead of 0.8 s: the same 38/72.

The one remaining false wake is "Fox, open season starts next week" (a sound-alike name, then a sentence that
starts like a request). What's left in chatter: the wake word not heard at all (11 clips: "Open Spotify.", "Type
hello world.", the trim and the second listen both lose it), sound-alikes outside the neighbourhood ("Rocks",
"Spox", "Docs", "Thoughts", "Shocks", "False"; accepting those would also accept "Thanks, ..." and "Docs are..."),
and the same misrecognitions as without the wake word ("open versus coke").

## Latency: end of speech -> transcript (2026-12-06)

Real-time harness, all runs in one session on the same clips (speech models wired). "before" is commit 8a2590b,
"after" is the working tree with everything below; the table at the top of this file is the "after" run.

| Condition | passed before -> after | WER before -> after | end of speech -> transcript, median / p95 | end of speech -> done, median / p95 |
|---|---:|---:|---:|---:|
| clean | 59/67 -> 59/67 | 10.7% -> 10.7% | 846 / 1454 -> 330 / 360 ms | 850 / 1561 -> 339 / 377 ms |
| chatter | 31/67 -> 48/67 | 45.6% -> 16.7% | 1913 / 2991 -> 667 / 1405 ms | 1917 / 2996 -> 684 / 1408 ms |
| quiet | 55/67 -> 55/67 | 15.7% -> 16.1% | 448 / 1026 -> 247 / 597 ms | 476 / 1035 -> 263 / 619 ms |
| noise | 6/6 -> 6/6 nothing invented | - | - | - |

(These "before" latencies are slower than the 00:52 run's 522 / 1138 ms clean: Parakeet ran ~550 ms per call this
session instead of ~250, see keep-warm below. With the "after" code the VAD's own 350 ms hangover is now the clean
median; "VAD -> transcript" is ~0 because the transcript is ready when the VAD closes.)

What did it, measured one change at a time (clean + quiet, 134 clips):

| Variant | clean eos -> text | quiet eos -> text | Parakeet median | clean / quiet passed |
|---|---:|---:|---:|---:|
| before | 846 / 1454 ms | 448 / 1026 ms | 550 ms | 59 / 55 |
| transcribe at the pause | 380 / 847 ms | 290 / 723 ms | 258 ms | 59 / 54 |
| + end early when the partial is a complete command (dropped) | 395 / 831 ms | 295 / 837 ms | 248 ms | 59 / 54, WER 13.2% |
| + keep-warm every 1 s, between utterances only | 352 / 745 ms | 276 / 740 ms | 74 ms | 59 / 54 |
| + keep-warm also during speech (kept) | 330 / 360 ms | 247 / 597 ms | 74 ms | 59 / 55 (full run) |

**Transcribe at the pause (kept).** Once the speaker has paused 200 ms, Parakeet transcribes what was said so far
while the VAD waits out its hangover; if the utterance ends with nothing more said, that transcript is used. It is
only used when Parakeet is confident (otherwise HybridSTT asks Whisper on the whole utterance as before). The
partial's audio is padded with silence to the hangover length: without the pad the shorter tail changed words
("safari" -> "safery", clean WER 10.7% -> 13.2%).

**Adaptive early end (dropped).** Ending the utterance at the 200 ms pause when the partial was a whole,
confidently routed command (`open_app`, `volume_set`, ... with sentence-final punctuation, no dangling word, a rule
plan) was not faster (clean median 395 vs 380 ms: with a cold GPU the partial took ~250 ms, so the decision came
after the 350 ms hangover anyway) and it cut people off at natural comma pauses: "Open Finder, Notes, and
Messages" -> "Open Finder.", "Close music, open Spotify, ..." -> "Close music.", "Go to news.ycombinator.com, then
set the volume to 40" -> "Go to ...com." (5 chain tasks in clean and quiet each; most still passed only because the
rest ran as a second turn).

**Keep-warm (kept, `voxos listen` keep_warm_s=1).** After 1-3 s without GPU work the next Parakeet call took
250-550 ms instead of ~80 ms (direct test: 2 s of audio, 87 ms after 1 s idle, 248 ms after 3 s). A command itself
lasts 1-3 s, so warming only between utterances still left the pause transcription cold; it now runs whenever
nothing ran for 1 s, also during speech. Cost: one ~65-80 ms first-pass call on 0.5 s of silence per idle second
(~7% of one GPU stream while listening; 2 s period: ~4%). After 20 s of an idle mic (12 clean commands,
`--idle-silence 20`): end of speech -> transcript 697 / 793 ms without keep-warm, 327 / 394 ms with a 2 s period,
333 / 369 ms with the kept 1 s period (Parakeet 556 -> 72 ms).

**Mid-sentence pauses.** Commands with silence inserted at commas, before "and"/"then", else mid-command
(`--pauses`, clean):

| 0.5 s pauses (clean, 67) | passed | WER |
|---|---:|---:|
| before: hangover splits at every pause over 350 ms (transcribe-at-pause, no hold) | 33/67 | 64.7% |
| after: hold after an unfinished sentence | 41/67 | 47.7% |
| early end, no hold (dropped; it cut 27 clips early, none of them fixed) | 33/67 | 64.7% |

What is still split: a pause after a whole clause ("Open Safari." / "and go to github.com", "Quit Slack." / "and
Spotify"), which then run as two turns, and a pause after words the recogniser garbles on their own ("Urban",
"Cool.") or a verb missing from the list ("Volume"). 0.5 s inside every command is harsher than normal speech.

A pause longer than the 350 ms hangover always split a command ("Open." / "Safari."), before these changes too.
Now, when the words so far stop mid-sentence (`Agent.unfinished_command`: ending on a connective, article,
preposition, filler or a verb that needs an object, or only the wake word), the VAD holds the utterance open until
the pause reaches 1.2 s. Requests that can end on such a word cost up to 0.85 s extra; "open it", "turn it on",
"play" are not in the list.
