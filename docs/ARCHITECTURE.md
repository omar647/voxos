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
  -> Agent loop (plan, act, observe, replan; cancel/barge-in)             agent/loop.py + agent/turn/
  -> SafetyPolicy (risk, confirm, block, injection guard) + audit log     executors/safety.py
  -> ToolRegistry (core/tools.py specs -> Backend methods)                executors/registry.py
  -> MacBackend (AX API, AppleScript, Quartz) | SimBackend (tests/bench)  executors/
       games / canvas apps: ScreenReader (Apple Vision OCR + local VLM)    vision/  (docs/VISION.md)
  -> session logs -> distill -> retrain router                            nlu/distill.py
```

## The agent loop: agent/loop.py and agent/turn/

`agent/loop.py` holds the `Agent` class only: its state, `handle()` (one turn in, one `TurnResult` out), the
plan -> act -> verify -> replan loop (`_plan_and_act`), planner choice (`_chain`, `_first_plan`, `_replan`), the plan
read-back (`_plan_ok`, `_grounded`) and step execution (`_execute*`). Everything else lives in `agent/turn/`, as
pure modules (text in, text out; test them on their own) and as mixins that `Agent` inherits (methods that read
the agent's state: context, registry, router, `ask`). No member is defined in two places, so the split changes
nothing about how a call resolves; names other code imports from `voxos.agent.loop` are re-exported there.

A turn, in order (`Agent._run`):

```
handle(transcript)                                 loop.py: cancel phrase, pending "which one?", undo record, log
 _run
  1. _rewrite_said   said.py        what was said, rewritten the way it was meant (fillers, "X er Y", corrections,
                                    "don't X", undo, references), using rewrite.py / corrections.py / nlu/normalize.py
  2. _shortcut       shortcuts.py   answered or split before any planner: a form on the page, "again", conditions,
                                    who a message is for, one clarifying question (which.py), what was just listed
                                    or read (recall.py), data flows (flows.py), several messages (people.py), notes
                                    and mail (notes.py, mail.py), many apps at once (broad_turns.py), literal steps
                                    (literal_steps.py, screen.py); returns the text, literal steps or a finished turn
  3. _plan_and_act   loop.py        router (+ clauses.py), the planner chain, then each step:
                                      repairs.py  the step with what was said put back (words, folder, tab ...)
                                      guards.py   is it what was said? else failed with the reason, and replanned
                                      which.py    several things fit: one question
                                      execute     registry (SafetyPolicy inside)
                                      recovery.py a failed step carried on the way a person would, else replan
                                    bounded by max_steps / max_replans / the CancelToken; reply.make_reply
```

| module | kind | what it holds |
|---|---|---|
| common.py | pure | modes, `CancelToken`, `is_cancel_phrase`, yes / no, a step's signature, env switches |
| options.py | pure | the options of a "which one?" named as said, and the one an answer picks |
| corrections.py | pure | spoken self-corrections ("X, no, Y", "I mean", "actually", "skip the Z") |
| rewrite.py | pure | rewrites before planning ("open safari er chrome", "open slack but first mute" ...) |
| flowtext.py | pure | text helpers for data flows: a step's value, README commands, steps a text hands over |
| patterns.py | pure | regexes shared by several parts (one part's own live in its module) |
| said.py | mixin | stage 1, `_rewrite_said` |
| shortcuts.py | mixin | stage 2, `_shortcut` |
| clauses.py | mixin | router clauses split where one request ran into the next |
| guards.py | mixin + pure | checks on a planner's step before it runs (the static ones are module functions) |
| repairs.py | mixin + pure | the planner's step with what was said put back |
| recovery.py | mixin + pure | after a failed step; checks that end a plan early |
| which.py | mixin | one question when several things fit or something is missing |
| recall.py | mixin | about what was just listed / read / said; the last request corrected |
| flows.py | mixin | requests in parts, later parts using what earlier ones did |
| literal_steps.py | mixin | requests turned into steps exactly as said (`_literal`) |
| screen.py | mixin | the dialog or form on screen now |
| notes.py, mail.py, people.py | mixin | notes from what was read; Mail; who a message is for, then the text |
| broad_turns.py, special.py | mixin | many things at once (D31-D33); game mode, watch-me, undo, conditions |

Tests that take the parts on their own: `tests/test_agent_components_*.py`.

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
email, or a list of both}; with it, send_message resolves names and rejects unknown or ambiguous ones, and texts a
contact's phone before an email as the Mac does),
`screen` (simulated pixels for the vision tools: a list of `{"text", "x", "y", "w", "h"}` boxes in screen points,
optional `"label"` (a visual description, seen only by the fake vision model), `"on_click"` (effect: `play`/`start`/
`resume`, `pause`, `menu`/`quit`/`back`, `settings`, `state:<name>`, `score`, `hide`, `navigate:<url>`), `"state"`
(shown only in that game state; the game starts in `menu`) and `"app"` (default: the setup's frontmost app; boxes show
only while that app is in front). Text may use `{score}`, `{player_x}`, `{player_y}`, `{state}`. A browser page a task set up (`tabs[].text`, `web_forms`, a sign-in page) shows look its text, then its links,
form fields (label, typed value) and buttons as OCR boxes, clickable like their accessibility nodes (D103); page boxes
are not in snapshot()["screen"]. While the game is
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
