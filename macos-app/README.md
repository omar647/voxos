# VoxOS for macOS (menu-bar app)

A native SwiftUI front end for VoxOS. It lives in the menu bar, walks a new user through setup and permissions,
and runs the Python backend (`./voxos listen --backend mac --policy normal --events jsonl --parent-pid <app>`) as a
child process, reading its JSON event stream (`../docs/EVENTS.md`). It does not replace the backend or the CLI;
everything the app does, you can also do from a terminal.

- **Onboarding** (first launch, and later from **Setup** in the menu): what VoxOS does; read-only checks that the
  VoxOS folder, its `.venv`, Ollama and the `qwen2.5:7b` model are present, then the backend's own checks from
  `voxos doctor --json` (microphone input, the planner model and whether its digest matches the pin, router model,
  mlx-whisper, Vosk, `say`, the Claude key source), each with the command to fix it and a
  Copy button (the app never installs or pulls anything); the Microphone, Accessibility, Screen Recording and
  Automation permissions with live status dots, an Allow button for the macOS prompt and a button that opens the
  right System Settings pane.
- **Menu**: Start / Stop listening, the current status (Idle, Starting, Listening, Ready, Thinking, Acting, Waiting
  for your OK / answer), the current step with a Cancel button, the last thing you said and the last reply, and Log,
  Settings, Setup and Quit. When a risky step waits for a yes / no, the menu shows the question with **Confirm** and
  **Cancel** (saying yes or no still works; whichever comes first counts). A question ("Which Alex?") gets a text
  field. While listening, a **Type a request** field sends `text <request>` (handled like a heard request, no wake
  word, same policy and confirmations); it is disabled while a confirmation or question waits. If the backend's
  planner check failed (D92: the local model isn't the pinned one, or doesn't answer with a
  valid plan), the menu says why and that VoxOS runs on the rules planner.
- **Log viewer**: the backend's output, live, with filter, follow, copy and "reveal the log file"
  (`~/Library/Logs/VoxOS/backend.log`: readable by you only (0600 in a 0700 folder), rotated at 5 MB, log files
  older than 30 days removed when the app starts).
- **Settings**:
  - **General**: VoxOS folder, planner (auto / rules / ollama / claude), Ollama model, the Keychain item holding
    the Claude API key (optional), push-to-talk, wake word, global hotkey.
    Leave the Ollama model at `qwen2.5:7b` to use the pin in `~/.voxos/planner.json`; any other name is passed as
    `VOXOS_OLLAMA_MODEL`, which overrides the pin.
  - **Safety**: a read-only view of the policy, from the backend's own `voxos policy --json --policy normal` (the
    mode and what it confirms, the capabilities granted, the tools always confirmed, the step budget and the rules in
    effect), or a built-in summary when the backend can't say (an older backend). The app always passes
    `--policy normal` and has no switch that turns confirmations off (never `yolo`).
  - **Permissions**: the same live list as onboarding.
  - **Data**: how much is stored in the app log, `logs/sessions` and `logs/audit`, with a confirmed Clear for each.
    Clearing session logs also drops what the local model would retrain from; the current model stays.
    **Clear my data** runs the backend's own `voxos privacy`: "Show what's stored" (`voxos privacy show`: each
    store, its size and retention), and "Clear all my data..." which first runs `voxos privacy clear --all` (lists,
    deletes nothing), asks, then `voxos privacy clear --all --yes` and clears the app log. Disabled while listening.
- **Process management**: Stop sends SIGINT (Python's Ctrl-C path, so session logs flush), then SIGTERM after 3 s,
  then SIGKILL after 2 s more. Quitting the app does the same and waits for the child to exit. The child's pid is
  kept in `~/Library/Application Support/VoxOS/backend.pid` (0600). The backend gets `--parent-pid <app pid>` and
  exits by itself within a second if the app dies (SIGKILL included), and also when its stdin closes. If it still
  survives, the next launch stops it, but only if that pid is still the checkout's `.venv` Python.
- **Older backends**: if the backend rejects `--events` (argparse "unrecognized arguments"), the app restarts it
  once without the new flags and parses its human-readable lines (`StatusParser`, the fallback), as before.

## Hotkey

Default `ctrl+option+space` (written as text in Settings: `cmd`, `ctrl`, `option`/`alt`, `shift` plus a letter,
digit, `space`, `return`, `tab`, `esc`, punctuation or `f1`-`f20`). It is a Carbon global hotkey, so it needs no
Input Monitoring permission.
- Push-to-talk off: the hotkey starts and stops listening.
- Push-to-talk on: the backend runs with `--ptt`. Holding the hotkey starts recording and releasing it stops: the
  app writes `start` on press and `stop` on release to the backend's stdin (exact, so a lost line can't invert
  it). With an older backend (no event stream) it writes a newline each time, which toggles. If the backend isn't
  running, the first press starts it.

## Build

Requirements: macOS 14+, Xcode 15+ (Swift 5.9+). Apple silicon, because the backend uses MLX.

```bash
cd macos-app
swift build                  # debug build
swift test                   # unit tests (non-UI logic)
./scripts/build_app.sh       # tests, release build, dist/VoxOS.app, dist/VoxOS-<version>.zip and .dmg, .sha256
```

`build_app.sh` options (environment variables): `VERSION` (default: the latest git tag without the `v`, else
0.1.0), `BUNDLE_ID` (default `com.voxos.menubar`), `ARCHS` (default `arm64`; `"arm64 x86_64"` for universal),
`NO_DMG=1`, `SKIP_TESTS=1`, and the signing variables below. It only builds and packages, and never opens the app.

Layout:

| Path | What |
|---|---|
| `Sources/VoxOSCore/` | Non-UI logic, all unit tested: `BackendCommand` (the exact `voxos listen` command and environment), `EventDecoder` (schema-v1 events into state; `BackendState.consume` picks events or the fallback), `StatusParser` / `BackendState` (human-readable lines into status, transcript, reply; confirm / question state), `Settings` (persistence and backend auto-detection), `EnvironmentChecks` (setup checks, permission panes), `Hotkey`, `Logs` (log buffer, line splitting, private files, the app log file, data retention), `Privacy` (`voxos privacy` commands), `BackendReports` (`voxos doctor --json` / `voxos policy --json`: the commands, one-shot runs with stdout kept apart, decoding), `BackendProcess` (child process, stdin commands, stop escalation, pid file), `Policy` |
| `Sources/VoxOSApp/` | SwiftUI and AppKit: the MenuBarExtra, onboarding, settings, log window, permission checks (`AXIsProcessTrusted`, `AVCaptureDevice`, `CGPreflightScreenCaptureAccess`, `AEDeterminePermissionToAutomateTarget` for System Events), Carbon hotkey |
| `Tests/VoxOSCoreTests/` | XCTest. The process tests use small `/bin/sh` scripts, not the backend. |
| `Resources/` | `Info.plist` template (LSUIElement, microphone and Apple Events usage strings) and the hardened-runtime entitlements |
| `scripts/build_app.sh` | Release build, bundle, signing, zip, dmg, optional notarization |
| `../.github/workflows/release-macos.yml` | CI: on a `v*` tag push, test, build and attach the zip, dmg and checksums to the GitHub release |

There is no app icon yet. Put an `AppIcon.icns` in `Resources/` and the build script picks it up. The menu-bar
icon is an SF Symbol that changes with the status.

## First run (what the owner or user must do)

1. Have a working VoxOS checkout: `uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -e '.[dev]'`
   in the VoxOS folder, and for the local planner `ollama pull qwen2.5:7b`. Onboarding shows these commands.
2. Open the app. An ad-hoc signed build from another Mac is blocked by Gatekeeper the first time: right-click >
   Open, or System Settings > Privacy & Security > Open Anyway. Builds from this Mac open normally.
3. Grant the permissions in onboarding to **VoxOS** (not to Terminal). The backend runs as the app's child, so
   macOS attributes its microphone, accessibility and screen access to VoxOS.app. Accessibility and Screen
   Recording can need an app restart after you enable them. Automation is asked once per controlled app (System
   Events, Notes, Mail, Safari...) the first time VoxOS uses it.
4. **Ad-hoc signatures change with every build, and macOS ties privacy grants to the signature.** After a rebuild
   the old Accessibility entry can stay in the list but no longer apply: remove VoxOS from the list with "-" and
   add it again. Builds signed with a Developer ID keep their grants across updates.
5. The Claude planner needs an API key. Apps opened from Finder don't inherit your shell's environment, so store the
   key in your login Keychain once (`security add-generic-password -s voxos-anthropic -a "$USER" -w`, it asks for
   the key) and enter `voxos-anthropic` in Settings > General. The backend reads it with `security
   find-generic-password` (read only); neither the app nor the backend ever writes a Keychain item. Alternatives:
   `~/.voxos/config.json` `{"anthropic_api_key_file": "~/.anthropic_key"}` (a chmod 600 file), or
   `launchctl setenv ANTHROPIC_API_KEY ...` (lasts until logout).

## Signing and notarization (needs the owner's Apple Developer ID)

Unsigned (ad-hoc) builds are fine for your own Mac. To distribute:

1. In an Apple Developer account, create a **Developer ID Application** certificate and install it in your
   keychain. `security find-identity -v -p codesigning` shows its name.
2. Store notarization credentials once:
   `xcrun notarytool store-credentials voxos-notary --apple-id you@example.com --team-id TEAMID`
   (it asks for an app-specific password from appleid.apple.com).
3. Build:
   ```bash
   DEVELOPER_ID="Developer ID Application: Your Name (TEAMID)" NOTARY_PROFILE=voxos-notary \
     VERSION=1.0.0 ./scripts/build_app.sh
   ```
   This signs with the hardened runtime and the entitlements in `Resources/VoxOS.entitlements` (audio input,
   Apple Events), submits the zip to the notary service and waits, staples the ticket to the app, re-zips, then
   signs, notarizes and staples the dmg.
4. Check: `spctl -a -vv dist/VoxOS.app` should say `source=Notarized Developer ID`.
5. Consider changing `BUNDLE_ID` to a reverse-DNS name you own before the first public release. Changing it later
   resets every user's permission grants.

For CI, add the repository secrets listed at the top of `.github/workflows/release-macos.yml`:
`MACOS_CERT_P12_BASE64`, `MACOS_CERT_PASSWORD`, `MACOS_DEVELOPER_ID`, `NOTARY_APPLE_ID`, `NOTARY_TEAM_ID` and
`NOTARY_PASSWORD`. Without them the workflow still builds and releases an ad-hoc signed app.

## Releases

Push a tag and the workflow builds and attaches the artifacts to a GitHub release:

```bash
git tag v0.1.0 && git push origin v0.1.0
```

The app's version is the tag without the `v`; keep it equal to `version` in `pyproject.toml` and `__version__` in
`src/voxos/__init__.py` (the backend's version, shown by `voxos doctor --json`). The full first-release steps are in
`../docs/RELEASE_CHECKLIST.md`.

It can also be run by hand from the Actions tab. That builds and uploads the artifacts to the run, without a
release.

## Backend hooks

The backend side of hooks 1-7 is in place (hooks 1-5: worker 51, docs/EVENTS.md; 6-7: worker 59,
docs/CLI_JSON.md); the app uses them and keeps the line parser
(formats pinned in `Tests/VoxOSCoreTests`) as the fallback for an older backend.

1. Done: **`voxos listen --events jsonl`**, one schema-v1 JSON object per line on stdout (`hello`, `state`,
   `planner`, `ptt`, `transcript`, `ignored`, `plan`, `step`, `confirm`, `confirm_answer`, `ask`, `answer`, `reply`,
   `cancel`, `queued`, `note`, `error`, `exit`); the human-readable lines go to stderr.
2. Done: **`--parent-pid N`** (exits when the app is gone) and exit on stdin EOF in events mode.
3. Done: **`start` / `stop` on stdin** for push-to-talk (a newline still toggles).
4. Done: **`confirm` events and `confirm [id] yes|no` / `answer <text>` on stdin**; also `text <request>` (the menu's
   Type a request field), `cancel`, `quit`.
5. Done: **API key from a file or the Keychain** (`--api-key-file`, `--api-key-keychain`, or
   `~/.voxos/config.json`; Keychain read only).
6. Done: **`voxos doctor --json`**, one `voxos.doctor` object: checks (id, kind, ok, required, detail, fix),
   permission states read without prompting, the input device's name (never opened), Ollama and the planner pin
   (model, digest, digest_ok), paths. Onboarding's Setup page lists its non-permission checks under "The backend's
   checks"; an older backend (no `--json`) just leaves that list out, with a note.
7. Done: **`voxos policy --json`**, one `voxos.policy` object built from a real `SafetyPolicy`: mode, which risk levels
   are confirmed, capabilities, every tool's base risk and capability, the rules in effect. The Safety pane shows it
   and falls back to the built-in `PolicySummary.normal`.

## What is verified, and what isn't

Verified by compiling and by `swift test`: command building (always `--policy normal`, the event and fallback
forms), event decoding and the fallback line parser, the status machine with confirmations and questions, the
planner-check reason, private log / pid files and log pruning, the `voxos privacy` commands (run against a stand-in
launcher, nothing deleted), stdin commands reaching the child, the typed-request command, settings
persistence and migration, setup checks, hotkey parsing, log buffering and line splitting, data retention (only
`logs/sessions`, `logs/audit` and the app log folder are ever cleared), the pid-file safety check, and the child
process (line delivery, stdin newlines, stop escalation to SIGKILL, no double start).

Compiled (2026-12-21, at f169026): `swift build` completes and `swift test` runs 58 XCTests with 0 failures,
including worker 59's `BackendReportTests`.

Not verified: the app has not been launched during development. The UI (including the Confirm / Cancel box and Clear
my data), the permission prompts, the hotkey, the Keychain lookup and a real `voxos listen --events jsonl` session
need a first manual run on the owner's Mac. The backend's events mode is tested on the simulator with fake audio
and typed requests (`tests/test_voice_events.py`).
