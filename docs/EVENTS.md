# `voxos listen --events jsonl`: the event stream (schema v1)

For front ends (the macOS app in `macos-app/`). With `--events jsonl`, stdout carries **only** events, one JSON object
per line; every human-readable line (`heard> ...`, `plan [rules]`, loading messages, warnings) goes to stderr
instead. Without the flag, `voxos listen` prints exactly what it always has. Code: `src/voxos/voice/events.py`;
tests: `tests/test_voice_events.py`.

```bash
./voxos listen --backend mac --events jsonl --parent-pid $APP_PID [--ptt] [--api-key-keychain voxos-anthropic]
```

## Every event

| key | type | meaning |
|---|---|---|
| `v` | int | schema version, `1`. A reader should ignore events with a higher `v` it doesn't know, and unknown keys. |
| `type` | string | one of the types below |
| `t` | float | unix time in seconds (3 decimals) |

Keys whose value would be `null` are left out.

A secret VoxOS read from the user's sensitive data (`~/.aws`, `~/.ssh`, `.env` files ...: docs/SECURITY.md 3b, D112)
never appears in any event: wherever it would (a step's `output` or `args`, a plan, a question, a reply), it reads
`[kept private]`. The part the user asked for (an access key ID, a user name) is shown.

## Types

| type | keys | when |
|---|---|---|
| `hello` | `schema` ("voxos.events"), `pid`, `backend`, `planner`, `ptt`, `wake`, `policy` | first line |
| `state` | `state`, plus `what` (loading), `waiting` ("planner", thinking), `step` (acting: the tool), `id` (confirming / asking) | the state changed (identical repeats are not written) |
| `planner` | `ok`, `reason`, `using` (planners in use) | after the planner-model check (D92): `ok: false` means the local model was left out and why; the session runs on `using` (e.g. `["rules"]`) |
| `ptt` | `held` | push-to-talk started / stopped (a reply to `start` / `stop` / a newline) |
| `transcript` | `text`, `confidence` | a request was heard (or typed with `text ...`) |
| `ignored` | `text`, `reason` | speech that wasn't taken as a request (noise, no wake word, unclear) |
| `plan` | `source` ("rules", "ollama", "claude", ...), `actions` [`{tool, args}`], `notes` | a plan was made |
| `step` | `tool`, `args`, `ok`, `skipped`, `ms`, `error`, `output` (at most 500 characters) | a step ran (or was skipped: refused or declined) |
| `confirm` | `id`, `question`, `tool`, `reason` | a risky step waits for a yes / no (spoken too; either answer counts) |
| `confirm_answer` | `id`, `yes` | the confirmation was answered (by voice, by the app, or no answer: `yes: false`) |
| `ask` | `id`, `question` | VoxOS asked a question ("Which one?") |
| `answer` | `id`, `text` | the answer it got (`text` missing: no answer in time) |
| `reply` | `text`, `done`, `ms` | the turn ended: what VoxOS said, and whether the request was done |
| `cancel` / `queued` | `text` | the running turn was cancelled / a request waits for the running turn |
| `note` | `kind`, `text` | informational: `escalate` (rules handed over to the LLM), `guard`, `game`, `ack`, `barge_in`, `hold` |
| `error` | `message` | something failed (a planner, the microphone, an unknown stdin command); the session goes on unless an `exit` follows |
| `exit` | `reason` ("stdin closed", "parent gone", "quit", "interrupt", "error", "ended") | last line before the process exits |

### States

`loading` (`what`: agent, contact names, speech model, planner model) -> `listening` (the mic is open for requests) or
`idle` (push-to-talk, key not held) -> `thinking` (a request is being planned; `waiting: "planner"` while an LLM
answers) -> `acting` (`step`: the tool running now) -> `confirming` / `asking` (waiting for an answer) -> back to
`listening` / `idle` after the `reply`. `stopped` comes just before `exit`.

A typical turn:

```json
{"v":1,"type":"transcript","t":1766070000.1,"text":"open safari","confidence":0.93}
{"v":1,"type":"state","t":1766070000.1,"state":"thinking"}
{"v":1,"type":"plan","t":1766070000.1,"source":"rules","actions":[{"tool":"open_app","args":{"name":"Safari"}}]}
{"v":1,"type":"state","t":1766070000.2,"state":"acting","step":"open_app"}
{"v":1,"type":"step","t":1766070000.2,"tool":"open_app","args":{"name":"Safari"},"ok":true,"skipped":false,"ms":12.0,"output":"opened Safari"}
{"v":1,"type":"reply","t":1766070000.2,"text":"Opened Safari.","done":true,"ms":180.5}
{"v":1,"type":"state","t":1766070000.2,"state":"listening"}
```

## stdin commands (events mode; one per line)

| command | effect |
|---|---|
| `start` / `stop` | push-to-talk: start / stop recording (exact: a repeated `start` stays on). Needs `--ptt`. |
| empty line | push-to-talk toggle (the old `--ptt` behaviour) |
| `confirm yes` / `confirm no` / `confirm <id> yes\|no` | answer the waiting confirmation (with an id: only that one) |
| `answer <text>` | answer the waiting question |
| `text <request>` | a typed request, handled like a heard one (no wake word needed) |
| `cancel` | cancel the running turn (like saying "stop") |
| `quit` | end the session |

An answer from the app is the same answer a spoken one is: it goes through the same confirmation code, so the
policy, the injection guard and the turn don't depend on where the answer came from. A command that doesn't apply
(nothing waiting, wrong id, unknown word) is an `error` event and changes nothing.

**stdin closing ends the session** (events mode only): if the app dies, its end of the pipe closes and VoxOS exits.

Without `--events`, stdin is only read with `--ptt`: the commands above work there too, and any other line toggles
push-to-talk, as every line did before; stdin closing doesn't end the session.

## Other flags for front ends

- `--parent-pid N`: exit when process N is gone or is no longer this process's parent (checked twice a second). If a
  turn is still running, the process exits at most 5 s later.
- `--api-key-file PATH` / `--api-key-keychain SERVICE[:ACCOUNT]`: the Claude planner's key when the environment has
  none (an app started from Finder). Order: the file flag, the Keychain flag, `ANTHROPIC_API_KEY`, then
  `~/.voxos/config.json` `anthropic_api_key_file` / `anthropic_api_key_keychain`. The Keychain is only read
  (`security find-generic-password -w`); VoxOS never writes a Keychain item. A key file must be chmod 600. The key
  goes to the planner directly, never into the environment of commands VoxOS runs. Code: `src/voxos/core/apikey.py`.

## One-shot JSON commands

`voxos doctor --json` (the backend's health) and `voxos policy --json` (the safety policy in effect) each answer with
one JSON object; they are documented in docs/CLI_JSON.md.

## Versioning

A change that removes or renames a key or a type, or changes a value's meaning, raises `v`. Adding a type or a key
does not; readers ignore what they don't know.
