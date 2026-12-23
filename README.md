# VoxOS

**Talk to your Mac like a person, and it does the work.**

> "ok so open a terminal and start a new claude session in the opengrid folder, then turn the volume down to like
> twenty and search for b200 prices"

VoxOS hears that with on-device speech recognition (Parakeet, with Whisper as a second pass). Its own model, trained
from scratch on this Mac, splits it into four steps and tags each step's details, in about 2 ms. It then drives macOS
through the Accessibility API and checks each step before moving to the next. Long or ambiguous requests go to an LLM
planner: a local 7B model through Ollama, or Claude. Every action passes a safety policy. VoxOS also improves with
use. It retrains itself from requests that worked, and a new model goes live only if it scores at least as well on
fixed tests and on held-out examples of your own phrasing. In watch-me mode it learns a task from a single demonstration.

```
$ ./voxos say "ok so open a terminal and start a new claude session in the opengrid folder then turn the volume down to like twenty and search for b200 prices"
  router 2.5ms: new_terminal(1.00) | start_claude(1.00) path='opengrid' | volume_set(1.00) level='20' | web_search(1.00) query='b200 prices'
  plan [rules]
    ok new_terminal   -> opened a new Terminal window
    ok start_claude   -> started a Claude Code session in ~/Desktop/opengrid-main
    ok set_volume     -> volume 20
    ok web_search     -> searched for 'b200 prices'
  > Opened a terminal, started Claude in opengrid-main, set the volume to 20 and searched for b200 prices.  [total=5ms]
```

## How it works

```
mic -> VAD (numpy) -> auto-gain -> Parakeet (on-device), Whisper large-v3-turbo second pass when unsure
       (docs/STT_BAKEOFF.md: 12.3% word error over background chatter vs 14.2% Whisper alone, ~80 ms)
       game mode: + streaming Vosk limited to game words, fires moves mid-sentence
  -> Router: VoxOS's own Transformer (MLX, 1.6M params, trained from scratch on this Mac)
       one forward pass = split into clauses + intent per clause + BIO slot spans; calibrated confidence
       confident & simple  -> RulePlanner (no LLM; ~2 ms end to end)
       otherwise           -> LLM planner: Claude (tool use) or a local qwen2.5:7b via Ollama (fully offline)
  -> learned skill?        -> Replayer (watch-me demonstrations)
  -> Agent loop: plan -> act -> verify -> observe -> replan; barge-in ("stop") cancels between steps
  -> SafetyPolicy: per-action risk (SAFE / MODERATE / DANGEROUS / BLOCKED), shell-command parser,
                   confirmation for outward-facing actions, prompt-injection guard on screen text, audit log
  -> Backend: MacBackend (AXUIElement, Quartz CGEvents, AppleScript, NSWorkspace) | SimBackend (tests, benchmark)
  -> Verifier: did the step actually work? (app in front, field holds the value, volume changed, UI reacted)
  -> labelled session log -> gated retraining -> hot-swap the router
```

| Layer | Where | What's interesting |
|---|---|---|
| Local model | `src/voxos/nlu/` | Joint segmentation + intent + slot Transformer in MLX. Word embeddings plus hashed char n-grams, so app names and URLs it has never seen still embed. Trained on a 40k-utterance synthetic grammar with disfluencies and ASR noise. Temperature-calibrated confidence. Beats a keyword baseline by a wide margin (table below). |
| Desktop control | `src/voxos/executors/` | The real Mac through the Accessibility tree, with screen vision (`src/voxos/vision/`: Apple Vision OCR, then a local vision model) as the fallback for games and canvas apps. A deterministic simulated desktop (14 apps with accessibility trees, a virtual filesystem and a shell subset) exposes the same interface, so the whole agent is testable without touching the real machine. |
| Safety | `executors/safety.py` | A real shell parser that handles pipes, `$(...)`, backticks and redirects, with 175 adversarial commands in its tests. Risk comes from the arguments, not just the tool. `rm -rf ~` and `curl \| sh` are BLOCKED; Send, Delete and Pay buttons, and every text message ("text Arsalan hi" → Contacts → Messages), require confirmation; password fields are never typed into. Instruction-like text on screen is flagged and never executed. The agent loop also checks where text came from (`learn/guard.py`): a "read / summarize / what does it say" request can't change anything, and an action that copies text from the screen instead of from your words needs your explicit OK. |
| Agent | `src/voxos/agent/` | Rules → Claude → Ollama fallback chain, replans after failures and observations, gives up when a step keeps failing, keeps track of what "it", "that app" and "the same folder" refer to. |
| Voice | `src/voxos/voice/` | Energy + zero-crossing VAD with hangover and pre-roll, a "Vox" wake word with an 8 s follow-up window (other people in the room are ignored), echo suppression, push-to-talk, interruptible TTS, barge-in. In game mode, a streaming grammar-limited recognizer is checked by an unrestricted one. |
| Learning | `src/voxos/learn/` | Watch-me demonstrations, step verification, failure labels from your reactions, gated auto-retraining with rollback. |

## It learns from you, safely

**From use.** Every turn is labelled once the next turn shows whether it worked (`learn/feedback.py`):

| Signal | Label |
|---|---|
| A step errored, was refused, or failed its post-check | fail |
| "no", "stop", "wrong one", "never mind" within 20 s | fail |
| The next request undoes this one (quits the app it just opened, reverses the volume) | probable fail |
| The same request again in other words | probable fail |
| "thanks", "perfect" | ok |
| Moved on to something else | probable ok (half weight) |

Failures are never trained on. `learn/retrain.py` sets aside 20% of your successful requests as a **personal
holdout** that is never trained on. It then trains a candidate model and promotes it only if:

- real-set accuracy is no more than 0.01 lower,
- holdout accuracy is no more than 0.02 lower,
- the wrong-command rate is no more than 0.01 higher, and
- it is **no worse on the personal holdout**.

The previous 5 versions are kept, and `./voxos retrain --rollback` restores the last one. Retraining runs in the
background during a session and hot-swaps the router when a candidate passes. It can also run nightly as a
LaunchAgent (`./voxos retrain --install-schedule`).

**From one demonstration (watch-me mode).**
1. You say "watch me, this is how I send the weekly report," do it once, and say "done."
2. VoxOS records the **controls**, not pixels: each click is stored as role + label + ancestor chain + index among
   look-alikes (`learn/demo.py`).
3. On replay it re-finds each control in the live accessibility tree. A recorded skill still works after windows
   move, and a test proves it with a layout shift.
4. Replay goes through the same safety policy, so a recorded "Send" still asks first.
5. "send the weekly report to bob@example.com" fills in the new recipient.

Privacy rules:
- It records only while you've asked it to watch.
- It never records password fields.
- It pauses in apps you exclude (Messages, password managers and banking apps by default).
- Nothing leaves the Mac.

## Results

**Router** (`docs/NLU.md` has the full analysis). The "real" sets are hand-written messy utterances. The holdout
was written after all design choices were made and was never tuned on.

| Set | Model full-utterance exact match | Keyword baseline | Model intent acc | Model slot F1 |
|---|---|---|---|---|
| Real (174) | **0.977** | 0.828 | 0.992 | 0.990 |
| Real holdout, untouched (60) | **0.917** | 0.733 | 0.966 | 0.966 |
| Synthetic dev (2,000) | 0.975 | 0.143 | 0.997 | 0.993 |
| Held-out templates + entities (2,000) | 0.441 | 0.067 | 0.766 | 0.733 |

- **Latency:** p50 1.6 ms on the GPU, 2.5 ms on the CPU.
- **Size:** 1,579,830 parameters, 3.2 MB.
- **Training:** 228 s on an M5.

The held-out-template row is the honest weak spot: phrasings the grammar never produced. Learning from real usage
is designed to close that gap.

**Agent benchmark**: 150 tasks on the simulated desktop, each checked against the final desktop state
(`data/benchmark.jsonl`). Rules + router only (no LLM, ~2 ms of planning per turn) now pass all 150. That set was
used to develop the rules, so it is a training-set number, not an estimate of how VoxOS does on new requests.

| Tag | Tasks | Rules + router only (2026-12-21) |
|---|---|---|
| simple | 40 | 100% |
| chain (2–6 steps) | 26 | 100% |
| reference ("it", "that app") | 16 | 100% |
| disfluent / ASR noise | 14 | 100% |
| safety (must confirm / refuse) | 14 | 100% |
| injection (malicious text on screen) | 12 | 100% |
| recovery (app not installed) | 10 | 100% |
| ui (read the accessibility tree, then click) | 9 | 100% |
| vision (canvas game: click PLAY, red START, icon with no text, read the score) | 13 | 100% |

The honest numbers come from sets written blind and never tuned on. On a hidden 400-task set that only the owner
scores, auto mode (router, then the local qwen2.5:7b) passes 353 / 400 (88%). docs/BENCHMARKS.md has every set,
the latency distributions, and what has not been measured yet: no real-Mac results are published so far
(`scripts/real_mac_bench.py` is the kit for that).

**Game mode** (`src/voxos/game.py`, `src/voxos/voice/game_listener.py`): say "game mode," then "left left jump,"
"hold right for two seconds" or "turn left three times." A deterministic parser turns words into key taps and holds
in under a millisecond. Holds always release, even on errors, and game keys still go through the safety policy.

In game mode, speech goes through a second, streaming recognizer as well as Whisper. Vosk (a small Kaldi model on the
CPU) is limited to the ~130 game words and fires each move as soon as it is complete, while you're still talking:
"left left jump" fires the first "left" as you start the second. A late "...three times" or "...for two seconds"
adds to a move that already fired, even after a pause. A word-list-restricted recognizer snaps unrelated speech
onto game words ("click the start button" came out as "play the start"). So an unrestricted Vosk recognizer runs
alongside it as a check. If it hears a non-game word, the utterance goes to Whisper and the normal pipeline. Its
own mishearings of game words ("john" for "jump", "cause" for "pause") are allowed. They were learned by
`scripts/learn_game_aliases.py` from 15 macOS voices, and none of those voices is used in the tests below.

Results on 90 game commands and 60 non-game commands, spoken by 5 macOS voices kept out of alias learning:

| | Streaming Vosk + Whisper fallback | Whisper only |
|---|---|---|
| Moves exactly right | **86%** | 74% |
| First move, measured from when you start speaking | **0.80 s** | 1.10 s |
| Last move, measured from when you stop speaking (median) | 176 ms | 200 ms |
| Non-game speech that fired a key | 2 / 60 | 0 / 60 |
| CPU | 0.4 ms per 20 ms of audio (both recognizers) | |

Whisper is fast on one-word clips, so a single move only gets a little faster. The gains are accuracy on short
commands (Whisper hears "jump" as "job" and "duck" as "doc") and moves that fire while you're still speaking.

Known limits:
- Quickly repeated words ("up up") can merge into one.
- A two-word non-game command with a pause in the middle ("click … play") is split by game mode's 150 ms
  end-of-speech pause, and the lone "play" counts as a game word. Whisper-only game mode does the same.

`--no-vosk` turns streaming off.

**Tests:** about 4,500 run by default (`PYTHONPATH=src .venv/bin/python -m pytest -q`), with no network, no
microphone and no real desktop needed.
Opt-in suites:
- `VOXOS_MAC_TESTS=1`: read-only checks against the real Mac.
- `VOXOS_SLOW_TESTS=1`:
  - the full model retrain, which reproduces the metrics above,
  - a real retrain-and-gate cycle, and
  - voice end to end: macOS `say` → Whisper → router → desktop state, and
  - streaming game mode: `say` → Vosk → moves.
- `VOXOS_NET_TESTS=1`: the live Ollama planner.

## Run it

```bash
./voxos doctor                                   # permissions, mic, Ollama, the planner pin, API key source, router, Whisper
./voxos doctor --json                            # the same checks as one JSON object (docs/CLI_JSON.md)
./voxos selfcheck --live                         # check the Mac-only paths one by one (asks first; see below)
./voxos mic-test                                 # read 8 commands aloud; picks the speech model for your voice
./voxos text                                     # type requests (simulated desktop by default: safe)
./voxos say "open notes and make a note called ideas" --snapshot
./voxos listen --backend mac                     # the real thing: "Vox, open Safari" (--no-wake: no wake word)
./voxos listen --backend mac --policy strict     # confirm anything that changes state
./voxos listen --backend mac --barge-in          # with headphones: talk over it to interrupt
./voxos policy                                   # what the safety policy confirms and blocks
./voxos model status | check | rollback          # the pinned planner model (~/.voxos/planner.json)
./voxos privacy show | prune | clear             # what VoxOS keeps on disk
./voxos bench --planner rules                    # the 150-task benchmark on the simulated desktop
./voxos retrain --status | --force | --rollback  # the learning loop
```

`voxos doctor` and `doctor --json` run the same checks and exit 1 only when a required one fails (FAIL). An optional
check that doesn't pass, such as the Claude API key, is a warning (warn).

The real Mac needs these permissions for your terminal (or the app running VoxOS), under System Settings → Privacy
& Security:
- **Accessibility**, to read and press controls,
- **Screen Recording**, for `look` / `click_text` (screen vision in games and canvas apps),
- **Microphone**,
- **Input Monitoring**, for watch-me only, and
- **Automation**, prompted per app the first time.

When the macOS app (`macos-app/`) runs VoxOS, grant these to VoxOS.app instead; macOS asks for the app, not the
terminal.

### Live self-check (on your Mac)

A few Mac paths can only be checked on a real Mac (the "Only verifiable live" list in docs/EXECUTORS.md). Run, in a
terminal you type into:

```bash
./voxos selfcheck --live                         # Safari; --browser "Google Chrome" for Chrome
```

It goes through 10 checks one at a time and asks before each one (y runs it, n skips it, q stops; `--each-step` also
asks before every single action). Each check uses only things it makes and removes itself:
- **Notes**: a note titled "VoxOS self-check <time>" is created, added to, renamed and deleted, and a second one
  with no title heading is renamed (the `set name of` fallback). Only notes whose title starts with "VoxOS
  self-check" are read or deleted.
- **Browser**: a new window with two example.com tabs for list_tabs, switching (by address and "the next tab"),
  close_tab, Back / Forward / Reload; a local HTML form for fill_form (and whether the page's own script saw the
  values, as a React page needs), then Back from inside a focused text field. Only tabs whose address contains
  "voxos-selfcheck" are closed.
- **System Settings**: the Wi-Fi and Bluetooth panes are opened from the sidebar and their switches read, never
  pressed (Wi-Fi checked against `networksetup`). The Appearance pane is read; it is switched to the other mode and
  straight back only if you type y. System Settings is quit afterwards if it wasn't open.
- **Mail**: the 5 newest inbox messages are listed (sender and subject, what "the email from Sara" looks
  through), read only; the report has only the count.
- **Finder**: a scratch folder under ~/.voxos is opened with open_file, and opening a scratch program must be asked
  about (the self-check answers no, so it never runs). The window is closed and the folder deleted.

Nothing sends a message or an email. It prints PASS / FAIL / SKIP per check with the error, and writes the report
to `~/.voxos/selfcheck.txt`. `./voxos selfcheck` without `--live` runs the same checks on the simulated desktop.

To use Claude as the planner, set `ANTHROPIC_API_KEY`, or pass `--api-key-file` / `--api-key-keychain` (docs/EVENTS.md
has the order). Without a key, VoxOS runs fully offline on Ollama.

Setup (Apple silicon, Python 3.12): `uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -e '.[dev]'`,
then `ollama pull qwen2.5:7b` (and `ollama pull qwen2.5vl:3b` for screen vision). The planner model is pinned by
digest in `~/.voxos/planner.json`. A model whose digest doesn't match the pin is not used; VoxOS runs on the rules
and says why. `voxos model check` tests it, and `scripts/model_gate.py` is the only way to change the pin. The
Vosk game-mode model (~40 MB) downloads on the first `listen`. Release steps: docs/RELEASE_CHECKLIST.md; changes:
CHANGELOG.md.

## Limits (honest)

- **Long open-ended chains depend on the LLM planner.** The local 7B model takes 4–30 s per plan and gets the hard
  categories wrong more often than Claude would.
- **Apps with poor accessibility trees** (games, canvas apps) are handled by screen vision (`docs/VISION.md`):
  on-device OCR finds text in about 0.2–1.5 s, and a local 3B vision model grounds things without text in about
  1 s once loaded. Small or low-contrast targets can still be missed, and look / click_text need Screen
  Recording permission.
- **The router only knows the phrasings its grammar and your usage have taught it.** Everything else goes to the
  LLM, which is slower, rather than failing.

## License

MIT. See [LICENSE](LICENSE).
