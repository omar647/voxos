# Changelog

## 0.1.0 (unreleased)

The first release. It covers everything from the first commit (2026-12-04) to now. docs/BACKLOG.md "Done" has the
detail, and its Decisions D1-D114 record each behaviour choice.

### Voice
- On-device speech recognition: Parakeet first, with Whisper large-v3-turbo as a second pass when unsure.
  Includes auto-gain and an energy VAD that trims to the main speaker. `voxos mic-test` picks the model for your voice.
- "Vox" wake word for rooms with other people talking, with an 8 s follow-up window. Also push-to-talk (`--ptt`),
  barge-in with headphones (`--barge-in`), echo suppression, and "On it." while the LLM plans.
- Dictation: spoken punctuation, contact names matched by sound, and spelled names joined.
- Game mode: streaming Vosk limited to game words fires moves mid-sentence, checked by an unrestricted recognizer.

### Understanding and planning
- VoxOS's own router: a 1.6M-parameter MLX Transformer trained on this Mac. It splits a request into clauses,
  intents and slots in about 2 ms.
- A rules planner handles confident requests with no LLM: chains, references ("it", "the other one"), corrections,
  disfluencies, terminal and git commands, files, notes, messages, mail, browser tabs, web forms and System
  Settings switches. Per D88 it no longer grows by phrasing.
- LLM planner: a local qwen2.5:7b through Ollama (structured output, worked examples), or Claude. It replans after
  failures and asks instead of guessing.
- Planner model pinned by digest in `~/.voxos/planner.json`. It is checked before each session; if the check fails,
  VoxOS runs on the rules and says why. `scripts/model_gate.py` refuses a model that scores worse, and
  `voxos model status | check | rollback` manages the pin.
- Learning: gated router retraining from your own successful requests, with a personal holdout, 5 kept versions
  and `voxos retrain --rollback`. Watch-me mode learns a task from one demonstration.

### Desktop control
- macOS through the Accessibility API, AppleScript and Quartz events. Each step is checked after it runs.
- Screen vision for games and canvas apps: Apple Vision OCR, then a local qwen2.5vl:3b.
- A simulated desktop (SimBackend) with the same interface, used by the tests and benchmarks.

### Safety and privacy
- Every step goes through one choke point (SafetyPolicy) with risk levels SAFE / MODERATE / DANGEROUS / BLOCKED,
  modes strict / normal / yolo, and a real shell parser.
  - Sends, deletes, payments, overwrites and running programs are confirmed.
  - `rm -rf ~`, `curl | sh`, public posts and password fields are blocked.
- Capabilities per tool (`--capabilities read,local,external,code`). Writes outside home are confirmed. VoxOS's
  own data and code can't be changed by a voice step.
- Prompt-injection guard with provenance:
  - Text read from pages, mail, files or the clipboard never becomes a command or a recipient.
  - A read-only request can't change anything.
  - A secret read from sensitive files is never sent, said, logged or shown ("[kept private]").
- Privacy: secrets are redacted before anything is written. Logs are 0600 with retention limits.
  `voxos privacy show | prune | clear`.
- Claude API key from a file or the Keychain (read only): `--api-key-file`, `--api-key-keychain`.

### Command line
- `voxos text | say | listen | bench | selfcheck | doctor | policy | mic-test | retrain | model | privacy`.
- `voxos listen --events jsonl` (docs/EVENTS.md), plus `voxos doctor --json` and `voxos policy --json`
  (docs/CLI_JSON.md), for front ends.
- `voxos selfcheck --live`: the Mac-only paths, one check at a time, each asked about first.
- `voxos doctor` prints the same checks as `doctor --json` (including the planner pin and Screen Recording) and
  exits 1 only when a required check fails; an optional one, such as the Claude API key, is a warning.

### macOS app (new)
- SwiftUI menu-bar app (`macos-app/`): onboarding with permission status, Start / Stop, Confirm / Cancel for risky
  steps, a Type a request field, log viewer, and Settings (General, read-only Safety, Permissions, Data / Clear my
  data). Global hotkey. Always runs `--policy normal`.
- `macos-app/scripts/build_app.sh` builds the .app, zip and dmg (ad-hoc or Developer ID signed, optional
  notarization). CI attaches them to a GitHub release on a `v*` tag.
- The app has not been launched yet; it gets its first manual run as part of this release (docs/RELEASE_CHECKLIST.md).

### Benchmarks
- 150-task simulated benchmark (`voxos bench`), blind dev sets (blind4-blind7), and a hidden 400-task set scored
  only by the owner (auto 353 / 400). docs/BENCHMARKS.md has all of them.
- `scripts/real_mac_bench.py`: 60 safe everyday tasks on the real Mac. It restores state after each task and only
  runs with `--live --i-am-at-the-mac`. No live results yet.

### Packaging
- MIT license.
- `mlx-whisper` is now a declared dependency. `voxos doctor` treats it as required, and a fresh install was missing it.
