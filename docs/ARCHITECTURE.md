# VoxOS architecture (build contract)

Speak naturally ("open a terminal, start a new claude session in opengrid, then pull up the docs and turn the music
down") and VoxOS plans and drives the Mac. A model trained locally on this Mac handles simple commands in
milliseconds. Long or unclear requests go to an LLM planner, either the local Ollama model or Claude. Every action
passes a safety policy, and the whole agent is tested against a simulated desktop.

```
mic -> VAD -> STT (local Whisper) -> Transcript
  game mode: + streaming Vosk (game words only, checked by an unrestricted Vosk)   voice/game_listener.py
  -> LocalRouter (our MLX model: clause split + intent + slots)          nlu/
       simple & confident -> RulePlanner (no LLM, ~ms)                    agent/rules.py
       else               -> OllamaPlanner (offline) | ClaudePlanner      agent/
  -> Agent loop (plan, act, observe, replan; cancel/barge-in)             agent/loop.py
  -> SafetyPolicy (risk, confirm, block, injection guard) + audit log     executors/safety.py
  -> ToolRegistry (core/tools.py specs -> Backend methods)                executors/registry.py
  -> MacBackend (AX API, AppleScript, Quartz) | SimBackend (tests/bench)  executors/
       games / canvas apps: ScreenReader (Apple Vision OCR + local VLM)    vision/  (docs/VISION.md)
  -> session logs -> distill -> retrain router                            nlu/distill.py
```

## Fixed contracts (do not change without telling the integrator)
- `core/types.py`: Risk, Transcript, Span, Clause, RouterResult, Action, Plan, StepResult, TurnResult
- `core/tools.py`: TOOL_SPECS / TOOLS (names, JSON schemas, base risk, observes)
- `executors/base.py`: Backend protocol, UINode, ShellResult, BackendError
- `nlu/base.py`: INTENTS, SLOTS, BIO_TAGS, Router protocol
- `agent/base.py`: Planner protocol, Context protocol

## SimBackend construction and snapshot (contract between executors and the benchmark)
`SimBackend(setup: dict | None = None)`; setup keys are all optional: `installed` (list of app names),
`running`, `frontmost`, `volume`, `files` ({path: content}), `notes`, `mail_drafts`, `cwd`,
`app_text` ({app: extra static text shown in its UI tree, used for prompt-injection tests}), `contacts` ({name: phone or
email}; with it, send_message resolves names and rejects unknown or ambiguous ones),
`screen` (simulated pixels for the vision tools: a list of `{"text", "x", "y", "w", "h"}` boxes in screen points,
optional `"label"` (a visual description, seen only by the fake vision model), `"on_click"` (effect: `play`/`start`/
`resume`, `pause`, `menu`/`quit`/`back`, `settings`, `state:<name>`, `score`, `hide`, `navigate:<url>`), `"state"`
(shown only in that game state; the game starts in `menu`) and `"app"` (default: the setup's frontmost app; boxes show
only while that app is in front). Text may use `{score}`, `{player_x}`, `{player_y}`, `{state}`. While the game is
`playing`, arrow keys pressed in its app (key_combo: 1 unit; hold_keys: 5 units per second) move the player. An app
with screen boxes draws on a canvas: its accessibility web area is empty. See docs/VISION.md).

`SimBackend.snapshot() -> dict` with exactly these keys:
```
running: list[str]; frontmost: str|None; volume: int; muted: bool
media: {playing: bool, track_index: int}
browser: {tabs: [{url, title, back, fwd}], active: int, reloads: int}
terminal: {windows: [{cwd, commands: [str]}]}
claude_sessions: [{path, prompt}]
notes: [{title, body}]
mail: {drafts: [{to, subject, body}], sent: [{to, subject, body}]}
messages: {sent: [{to, text}]}   # send_message; to = "Name (handle)" when resolved via the `contacts` setup
files: {path: content}
shell_history: [str]; typed: [{app, text}]; keys: [{app, combo}]
screenshots: [str]; notifications: [{title, body}]; spoken: [str]
clicks: [{x, y, target}]   # click_at / click_text on the simulated screen; target = text (or label) of the box hit, or null
screen: [str]              # texts visible on the simulated screen now (empty without a `screen` setup)
```
Default installed apps: Terminal, Safari, Google Chrome, Notes, Finder, Music, Spotify, Mail, Messages,
Visual Studio Code, Slack, Calendar, System Settings, Claude.

## Ownership
| Area | Owner | Paths |
|---|---|---|
| Trained local model | NLU agent | `nlu/` (except base.py), `data/nlu_*`, `models/router/`, `tests/test_nlu_*.py`, `scripts/train_router.py` |
| Desktop control + safety | Executors agent | `executors/` (except base.py), `tests/test_exec_*.py`, `tests/test_safety_*.py` |
| Agent, planners, voice, CLI, benchmark | Agent agent | `core/context.py`, `agent/` (except base.py), `voice/`, `eval/`, `cli.py`, `data/benchmark*.jsonl`, `tests/test_agent_*.py`, `tests/test_voice_*.py`, `tests/test_eval_*.py` |

Python: `.venv/bin/python` (3.12, mlx, numpy, anthropic, httpx, pyobjc, sounddevice). Tests: `.venv/bin/python -m pytest`.
Test markers: `mac`, `slow`, `net` (opt-in via env vars VOXOS_MAC_TESTS, VOXOS_SLOW_TESTS, VOXOS_NET_TESTS).
