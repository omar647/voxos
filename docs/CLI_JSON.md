# `voxos doctor --json` and `voxos policy --json`: one-shot JSON for front ends

The macOS app (`macos-app/`, README "Backend hooks" 6 and 7) runs these in the VoxOS folder and decodes stdout.
Each writes **one JSON object on one line** to stdout and nothing else; warnings go to stderr. The live session's
event stream is a different thing: docs/EVENTS.md.

Versioning is as for the events: `v` is `1`. Removing or renaming a key, or changing a value's meaning, raises `v`;
adding a key or a check id does not, and readers ignore what they don't know. Unlike the events, keys are always
present: a value that isn't known is `null`.

## `voxos doctor --json` (schema `voxos.doctor`)

```bash
./voxos doctor --json [--api-key-file PATH] [--api-key-keychain SERVICE[:ACCOUNT]]
```

Exit status 0 when every **required** check passes, 1 otherwise; the object is written either way. Code:
`src/voxos/doctor.py`; tests: `tests/test_worker59.py`. Plain `voxos doctor` prints the same checks, one line each
(`ok`, `warn` for an optional check that didn't pass, `FAIL` for a required one), with the same exit status
(worker 74).

It only looks. No permission is requested (`AXIsProcessTrusted`, `CGPreflightScreenCaptureAccess` and
`AVCaptureDevice authorizationStatus` never prompt), the microphone is never opened (the default input device is only
named), Ollama is asked for `/api/tags` only (nothing is loaded, pulled or deleted), and components are found with
`importlib.util.find_spec`, not imported. macOS answers the permission questions for the process that started voxos:
VoxOS.app when the app runs it, the terminal when you do.

| key | type | meaning |
|---|---|---|
| `v` | int | `1` |
| `schema` | string | `"voxos.doctor"` |
| `ok` | bool | every check with `required: true` passed |
| `voxos` | string | the backend's version |
| `python` | object | `version`, `executable` (the interpreter running voxos) |
| `checks` | list | the checks below, in this order |
| `permissions` | object | `accessibility`, `microphone`, `screen_recording`, `automation`: each `granted`, `denied`, `not_determined`, `restricted` or `unknown`. `automation` is always `unknown` here (it is per controlled app; the app checks System Events itself) |
| `input_device` | string or null | the default input device's name |
| `planner` | object | the Ollama planner VoxOS would use (below) |
| `ollama` | object | `reachable` (bool), `host`, `models` (installed names, sorted) |
| `paths` | object | name -> `{path, exists}`: `install`, `voxos_home`, `config`, `planner_pin`, `router_model`, `vosk_model`, and the `voxos privacy` stores (`sessions`, `audit`, `retrain_log`, `context`, `mic_test`, `selfcheck`, `skills`); relative store paths are resolved against the folder voxos runs in. ~/.voxos/locked is never listed |

Each check: `id`, `title`, `kind` (`permission`, `audio`, `service`, `model`, `config`, `component`), `ok`,
`required`, `detail` (one line for a person), `fix` (a command or a place in System Settings for the user, or null;
the app shows it with a Copy button and never runs it).

| id | kind | required | passes when |
|---|---|---|---|
| `accessibility` | permission | yes | Accessibility is granted |
| `microphone` | permission | yes | Microphone is granted |
| `screen_recording` | permission | no | Screen Recording is granted (screen vision) |
| `input_device` | audio | yes | there is a default input device |
| `ollama` | service | no | Ollama answers on localhost:11434 (rules-only works without it) |
| `planner_model` | model | no | the planner model is installed and, when one is pinned in ~/.voxos/planner.json, its digest matches the pin (D92) |
| `api_key` | config | no | a Claude key source is configured (the source only, never the key) |
| `router_model` | component | no | models/router is there |
| `mlx_whisper` | component | yes | mlx-whisper is installed (speech recognition) |
| `vosk` | component | no | Vosk and its model are installed (game mode) |
| `say` | component | yes | the `say` command exists (spoken replies) |

`planner`: `model`, `source` (`pin`, `env`: VOXOS_OLLAMA_MODEL overrides it, `defaults`), `pinned` (bool),
`pin_file`, `digest` (the pinned digest or null), `installed` (bool), `installed_digest` (Ollama's, or null),
`digest_ok` (bool; null when nothing is pinned), `prompt`, `output_format`, `examples`. A planner whose digest doesn't
match is not used by `voxos listen` (the `planner` event says so); the check's `fix` points at `voxos model check` and
the gate, never at pulling a model over the pin.

```json
{"v":1,"schema":"voxos.doctor","ok":true,"voxos":"0.1.0","python":{"version":"3.12.8","executable":"/Users/me/voxos/.venv/bin/python"},
 "checks":[{"id":"accessibility","title":"Accessibility permission","kind":"permission","ok":true,"required":true,"detail":"granted","fix":null}, "..."],
 "permissions":{"accessibility":"granted","microphone":"granted","screen_recording":"denied","automation":"unknown"},
 "input_device":"MacBook Pro Microphone",
 "planner":{"model":"qwen2.5:7b","source":"defaults","pinned":false,"pin_file":"/Users/me/.voxos/planner.json","digest":null,"installed":true,"installed_digest":"845dbda0ea48...","digest_ok":null,"prompt":"default","output_format":"schema","examples":3},
 "ollama":{"reachable":true,"host":"http://localhost:11434","models":["qwen2.5:7b"]},
 "paths":{"install":{"path":"/Users/me/voxos","exists":true},"...":{}}}
```

(Wrapped here for reading; the real output is one line.)

## `voxos policy --json` (schema `voxos.policy`)

```bash
./voxos policy --json [--policy strict|normal|yolo] [--capabilities read,local,...]
```

The policy a session started with the same `--policy` / `--capabilities` would run under, built from a real
`SafetyPolicy` and the tool catalogue, so it moves with `executors/safety.py`. The app always asks for
`--policy normal` (the only policy it runs). Exit status 0; 2 for a mode or capability that doesn't exist (the
message on stderr). Without `--json` it prints the same as a short list. Code: `src/voxos/executors/policy_info.py`.

| key | type | meaning |
|---|---|---|
| `v` | int | `1` |
| `schema` | string | `"voxos.policy"` |
| `mode` | string | `strict`, `normal` or `yolo` |
| `mode_text` | string | what the mode confirms, in words |
| `modes` | list | every mode: `{mode, text}` |
| `confirm` | object | risk level (`safe`, `moderate`, `dangerous`, `blocked`) -> whether a step at that level waits for a yes in this mode. `blocked` is always false: blocked steps never run, so they are never asked about |
| `confirm_from` | string or null | the lowest risk that is confirmed (`moderate` in strict, `dangerous` in normal, null in yolo) |
| `capabilities` | object | `granted` and `all` (lists of `read`, `local`, `external`, `code`), `words` (capability -> what it lets a step do), `all_granted` (bool) |
| `max_actions_per_turn` | int | the per-request step budget |
| `base_risk_is_floor` | bool | always true: a tool's base risk is where a step starts; its arguments can raise it (an `rm -rf`, a Send button, a sending AppleScript), never lower it below the floor except for read-only shell commands |
| `tools` | list | every tool: `tool`, `base_risk`, `capability`, `granted` (this session may use it at all), `confirmed_at_base` (a step of this tool is confirmed even before its arguments are looked at) |
| `rules` | list | the checks the policy adds on top, in words: `id`, `decision` (`confirm`, `block`, `refuse`, `record`), `applies` (in this mode), `text` |

Rule ids: `dangerous_confirmed`, `blocked_never_run`, `no_passwords`, `no_public_posts`, `read_text_not_commands`,
`unasked_sends`, `write_scope`, `capabilities`, `rate_limit`, `fixed_for_session`, `audit` (docs/SECURITY.md has the
detail behind each).
