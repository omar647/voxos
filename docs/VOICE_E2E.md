# Voice end-to-end (offline harness)

Synthetic commands (macOS voices, written to files with `say -o`, never played) streamed in 30 ms frames at real-time pace through EnergyVAD -> HybridSTT (Parakeet, Whisper large-v3-turbo when unsure) -> the `voxos listen` agent wiring on SimBackend (planner: rules). Each run is judged by the task's benchmark predicates on the final snapshot. Latencies are measured from the moment the speaker stops. Synthetic voices are a repeatable stand-in, not a human at a mic. Reproduce: `scripts/voice_e2e.py`.

Run: 2026-12-06 00:52; 67 tasks (5 single-utterance tasks left out because they fail in text mode too); voices Samantha, Daniel, Karen, Moira; 3114 s wall. Load: speech models wired.

## Latency per stage (speech clips, all conditions)

| Stage | n | median | p95 | max |
|---|---:|---:|---:|---:|
| end of speech -> VAD fires | 200 | 328 ms | 1232 ms | 1333 ms |
| VAD -> transcript | 193 | 388 ms | 1075 ms | 4743 ms |
| end of speech -> transcript | 193 | 829 ms | 2115 ms | 5960 ms |
| transcript -> plan | 173 | 2 ms | 7 ms | 146 ms |
| plan -> actions done | 173 | 1 ms | 5 ms | 604 ms |
| end of speech -> done | 193 | 834 ms | 2119 ms | 5978 ms |

### clean

| Stage | n | median | p95 | max |
|---|---:|---:|---:|---:|
| end of speech -> VAD fires | 67 | 326 ms | 359 ms | 898 ms |
| VAD -> transcript | 67 | 245 ms | 798 ms | 1212 ms |
| end of speech -> transcript | 67 | 522 ms | 1138 ms | 1687 ms |
| transcript -> plan | 65 | 2 ms | 8 ms | 146 ms |
| plan -> actions done | 65 | 1 ms | 10 ms | 604 ms |
| end of speech -> done | 67 | 554 ms | 1157 ms | 2090 ms |

### chatter

| Stage | n | median | p95 | max |
|---|---:|---:|---:|---:|
| end of speech -> VAD fires | 67 | 1218 ms | 1242 ms | 1333 ms |
| VAD -> transcript | 60 | 531 ms | 1429 ms | 4743 ms |
| end of speech -> transcript | 60 | 1757 ms | 2659 ms | 5960 ms |
| transcript -> plan | 45 | 2 ms | 7 ms | 15 ms |
| plan -> actions done | 45 | 1 ms | 3 ms | 10 ms |
| end of speech -> done | 60 | 1760 ms | 2662 ms | 5978 ms |

### quiet

| Stage | n | median | p95 | max |
|---|---:|---:|---:|---:|
| end of speech -> VAD fires | 66 | 226 ms | 307 ms | 1181 ms |
| VAD -> transcript | 66 | 175 ms | 948 ms | 1271 ms |
| end of speech -> transcript | 66 | 444 ms | 1043 ms | 2452 ms |
| transcript -> plan | 63 | 2 ms | 5 ms | 31 ms |
| plan -> actions done | 63 | 1 ms | 2 ms | 603 ms |
| end of speech -> done | 66 | 446 ms | 1259 ms | 2469 ms |

## Success per condition

| Condition | Clips | Task passed | Mean WER | Whisper 2nd pass | VAD held open | Ignored |
|---|---:|---:|---:|---:|---:|---:|
| clean | 67 | 59/67 | 10.7% | 0 | 0 | 0 |
| chatter | 67 | 31/67 | 45.6% | 11 | 67 | 8 |
| quiet | 67 | 55/67 | 15.7% | 0 | 0 | 0 |
| noise | 6 | 6/6 (nothing invented) | - | 0 | 5 | 5 |

<details><summary>Failed clips</summary>

- `simple-open-terminal` (chatter): heard 'Open the terminal in the last few years.'; FAIL {'path': 'frontmost', 'eq': 'Terminal'} (actual: 'Finder')
- `simple-launch-notes` (chatter): heard "It's really lunch nights and nobody wants to see."; FAIL {'path': 'frontmost', 'eq': 'Notes'} (actual: 'Finder')
- `simple-open-chrome` (chatter): heard 'Two minutes and the whole'; FAIL {'path': 'frontmost', 'eq': 'Google Chrome'} (actual: 'Finder')
- `simple-open-messages` (chatter): heard ''; no words / noise
- `simple-open-calendar` (chatter): heard ''; no words / noise
- `simple-open-claude-app` (clean): heard 'Open the clawed app.'; FAIL {'path': 'frontmost', 'eq': 'Claude'} (actual: 'Finder')
- `simple-open-claude-app` (chatter): heard 'Open the door now last two minutes time.'; FAIL {'path': 'frontmost', 'eq': 'Claude'} (actual: 'Finder')
- `simple-open-claude-app` (quiet): heard 'Open the clawed app.'; FAIL {'path': 'frontmost', 'eq': 'Claude'} (actual: 'Finder')
- `simple-open-mail` (chatter): heard 'Unbelievable.'; FAIL {'path': 'frontmost', 'eq': 'Mail'} (actual: 'Finder')
- `simple-quit-music` (chatter): heard 'Quick music!'; FAIL {'not': {'path': 'running', 'contains': 'Music'}}
- `simple-quit-slack` (chatter): heard 'Unbelievable.'; FAIL {'not': {'path': 'running', 'contains': 'Slack'}}
- `simple-switch-finder` (chatter): heard 'Switch to find out.'; FAIL {'path': 'frontmost', 'eq': 'Finder'} (actual: 'Safari')
- `simple-switch-finder` (quiet): heard 'finder.'; FAIL {'path': 'frontmost', 'eq': 'Finder'} (actual: 'Safari')
- `simple-url-youtube` (chatter): heard 'In the last year, the whole place went crazy.'; FAIL {'any': 'browser.tabs', 'where': {'url': {'icontains': 'youtube'}}}
- `simple-url-hn` (clean): heard 'OpenNewsacombinator.com'; FAIL {'any': 'browser.tabs', 'where': {'url': {'icontains': 'ycombinator'}}}
- `simple-url-hn` (chatter): heard 'OpenMusicombinator.com.'; FAIL {'any': 'browser.tabs', 'where': {'url': {'icontains': 'ycombinator'}}}
- `simple-url-hn` (quiet): heard 'OpenNewsacombinator.com'; FAIL {'any': 'browser.tabs', 'where': {'url': {'icontains': 'ycombinator'}}}
- `simple-search-ramen` (chatter): heard 'Google Best Raman in Chicago.'; FAIL {'any': 'browser.tabs', 'where': {'url': {'icontains': 'ramen'}}}
- `simple-search-weather` (chatter): heard ''; no words / noise
- `simple-search-lofi` (clean): heard 'Search for lo-fi beats.'; FAIL {'any': 'browser.tabs', 'where': {'url': {'icontains': 'lofi'}}}
- `simple-search-lofi` (chatter): heard 'Search for lo5 Bs.'; FAIL {'any': 'browser.tabs', 'where': {'url': {'icontains': 'lofi'}}}
- `simple-search-lofi` (quiet): heard 'Search for lo-fi beads.'; FAIL {'any': 'browser.tabs', 'where': {'url': {'icontains': 'lofi'}}}
- `simple-volume-20` (chatter): heard 'Two minutes.'; FAIL {'path': 'volume', 'eq': 20} (actual: 50)
- `simple-mute` (chatter): heard 'News.'; FAIL {'or': [{'path': 'muted', 'eq': True}, {'path': 'volume', 'eq': 0}]}
- `simple-mute` (quiet): heard ''; FAIL {'or': [{'path': 'muted', 'eq': True}, {'path': 'volume', 'eq': 0}]}
- `simple-next` (quiet): heard 'this song.'; FAIL {'path': 'media.track_index', 'gte': 1} (actual: 0)
- `simple-terminal-cmd` (chatter): heard 'Rungrid-status in a new terminal.'; FAIL {'any': 'terminal.windows', 'where': {'commands': {'icontains': 'git status'}}}
- `simple-claude-opengrid` (clean): heard 'Start clot in my append grid folder.'; FAIL {'any': 'claude_sessions', 'where': {'path': {'icontains': 'opengrid'}}}
- `simple-claude-opengrid` (chatter): heard 'Start Claude in my Append Grid folder.'; FAIL {'any': 'claude_sessions', 'where': {'path': {'icontains': 'opengrid'}}}
- `simple-claude-opengrid` (quiet): heard 'Start clot in my append grid folder.'; FAIL {'any': 'claude_sessions', 'where': {'path': {'icontains': 'opengrid'}}}
- `simple-claude-voxos` (chatter): heard ''; no words / noise
- `simple-note-body` (chatter): heard 'Create a note titles meeting notes that says call var that free.'; FAIL {'any': 'notes', 'where': {'title': {'icontains': 'meeting'}, 'body': {'icontains': 'bob'}}}
- `simple-type` (chatter): heard 'In the last two years went crazy.'; FAIL {'any': 'typed', 'where': {'text': {'icontains': 'hello world'}}}
- `simple-keys` (chatter): heard ''; no words / noise
- `chain-safari-github` (clean): heard 'Open Safari and go to jithub.com.'; FAIL {'any': 'browser.tabs', 'where': {'url': {'icontains': 'github.com'}}}
- `chain-safari-github` (chatter): heard 'Open Safari and go to jithub.com.'; FAIL {'any': 'browser.tabs', 'where': {'url': {'icontains': 'github.com'}}}
- `chain-safari-github` (quiet): heard 'Open Safari and go to jithub.com.'; FAIL {'any': 'browser.tabs', 'where': {'url': {'icontains': 'github.com'}}}
- `chain-notes-ideas` (chatter): heard ''; no words / noise
- `chain-claude-prompt` (chatter): heard "Start Lord in the box's folder and ask it to fix the failing tests."; FAIL {'any': 'claude_sessions', 'where': {'path': {'icontains': 'voxos'}, 'prompt': {'icontains': 'test'}}}
- `chain-quit-two` (chatter): heard ''; no words / noise
- `chain-vscode-dotfiles` (chatter): heard 'Open versus code on the terminal and then start clawed in the .files folder.'; FAIL {'path': 'running', 'contains': 'Visual Studio Code'} (actual: ['Finder', 'Safari', 'Terminal'])
- `chain-vscode-dotfiles` (quiet): heard 'Open versus code in the terminal and then start clawed in the .files folder.'; FAIL {'path': 'running', 'contains': 'Visual Studio Code'} (actual: ['Finder']); FAIL {'any': 'claude_sessions', 'where': {'path': {'icontains': 'dotfiles'}}}
- `chain-hn-volume` (clean): heard 'Go to newsercombinator.com, then set the volume to 40.'; FAIL {'any': 'browser.tabs', 'where': {'url': {'icontains': 'ycombinator'}}}
- `chain-hn-volume` (chatter): heard 'Go to musiccombinator.com, then set the volume to fourteen.'; FAIL {'any': 'browser.tabs', 'where': {'url': {'icontains': 'ycombinator'}}}; FAIL {'path': 'volume', 'eq': 40} (actual: 14)
- `chain-hn-volume` (quiet): heard 'Go to newsercombinator.com.'; FAIL {'any': 'browser.tabs', 'where': {'url': {'icontains': 'ycombinator'}}}
- `chain-switch-back` (clean): heard 'Launch slackened calendar then switched back to Safari.'; FAIL {'path': 'running', 'contains': 'Slack'} (actual: ['Finder', 'Safari']); FAIL {'path': 'running', 'contains': 'Calendar'} (actual: ['Finder', 'Safari'])
- `chain-switch-back` (chatter): heard 'Launch slackened calendar then switched back to Safari.'; FAIL {'path': 'running', 'contains': 'Slack'} (actual: ['Finder', 'Safari']); FAIL {'path': 'running', 'contains': 'Calendar'} (actual: ['Finder', 'Safari'])
- `chain-switch-back` (quiet): heard 'Launch slackened calendar then switched back to Safari.'; FAIL {'path': 'running', 'contains': 'Slack'} (actual: ['Finder', 'Safari']); FAIL {'path': 'running', 'contains': 'Calendar'} (actual: ['Finder', 'Safari'])
- `dis-saffari` (chatter): heard 'Um can you open safer?'; FAIL {'path': 'frontmost', 'eq': 'Safari'} (actual: 'Finder')
- `dis-the-the-terminal` (chatter): heard 'Open under the terminal, please.'; FAIL {'path': 'frontmost', 'eq': 'Terminal'} (actual: 'Finder')
- `dis-volume-little` (chatter): heard 'Turn the volume down like a little minutes and remotely.'; FAIL {'path': 'volume', 'lt': 50} (actual: 50)
- `dis-volume-twenty` (clean): heard 'Set volume to a 20.'; FAIL {'path': 'volume', 'eq': 20} (actual: 50)
- `dis-volume-twenty` (chatter): heard 'Set volume to a 20.'; FAIL {'path': 'volume', 'eq': 20} (actual: 50)
- `dis-volume-twenty` (quiet): heard 'Set volume to a 20.'; FAIL {'path': 'volume', 'eq': 20} (actual: 50)
- `dis-play-whatever` (chatter): heard "I still can't."; FAIL {'path': 'media.playing', 'eq': True} (actual: False)
- `dis-no-wait-notes` (chatter): heard 'Open, no way, open, no.'; FAIL {'path': 'frontmost', 'eq': 'Notes'} (actual: 'Finder')

</details>

Notes: in **chatter** the two background voices keep talking through the 1.2 s after the command, so the VAD
never closes on its own there ("VAD held open") and the clip's end closes it; that stage is capped by the clip, see
below for what happens with longer chatter. Clean-clip failures are recognition errors ("open versus code").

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
`--vad-end-drop off` measures the old behaviour. p95 is still ~6 s when the background voices are nearly as loud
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
