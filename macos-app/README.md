# VoxOS for macOS (menu-bar app)

A native SwiftUI front end for VoxOS. It lives in the menu bar, walks a new user through setup and permissions,
and runs the Python backend (`./voxos listen --backend mac`) as a child process. It does not replace the backend
or the CLI; everything the app does, you can also do from a terminal.

- **Onboarding** (first launch, and later from **Setup** in the menu): what VoxOS does; read-only checks that the
  VoxOS folder, its `.venv`, Ollama and the `qwen2.5:7b` model are present, each with the command to fix it and a
  Copy button (the app never installs or pulls anything); the Microphone, Accessibility, Screen Recording and
  Automation permissions with live status dots, an Allow button for the macOS prompt and a button that opens the
  right System Settings pane.
- **Menu**: Start / Stop listening, the current status (Idle, Starting, Listening, Thinking, Acting), the current
  step, the last thing you said and the last reply, and Log, Settings, Setup and Quit.
- **Log viewer**: the backend's output, live, with filter, follow, copy and "reveal the log file"
  (`~/Library/Logs/VoxOS/backend.log`, rotated at 5 MB).
- **Settings**:
  - **General**: VoxOS folder, planner (auto / rules / ollama / claude), Ollama model, push-to-talk, wake word,
    global hotkey.
  - **Safety**: a read-only view of the policy. The app always runs the backend's default `normal` policy and has
    no switch that turns confirmations off.
  - **Permissions**: the same live list as onboarding.
  - **Data**: how much is stored in the app log, `logs/sessions` and `logs/audit`, with a confirmed Clear for each.
    Clearing session logs also drops what the local model would retrain from; the current model stays.
- **Process management**: Stop sends SIGINT (Python's Ctrl-C path, so session logs flush), then SIGTERM after 3 s,
  then SIGKILL after 2 s more. Quitting the app does the same and waits for the child to exit. The child's pid is
  kept in `~/Library/Application Support/VoxOS/backend.pid`. If the app is force-quit and the backend survives,
  the next launch stops it, but only if that pid is still the checkout's `.venv` Python.

## Hotkey

Default `ctrl+option+space` (written as text in Settings: `cmd`, `ctrl`, `option`/`alt`, `shift` plus a letter,
digit, `space`, `return`, `tab`, `esc`, punctuation or `f1`-`f20`). It is a Carbon global hotkey, so it needs no
Input Monitoring permission.
- Push-to-talk off: the hotkey starts and stops listening.
- Push-to-talk on: the backend runs with `--ptt`. Holding the hotkey starts recording and releasing it stops. This
  works because the backend's `--ptt` toggles on each newline on stdin, and the app writes one on press and one
  on release. If the backend isn't running, the first press starts it.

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
| `Sources/VoxOSCore/` | Non-UI logic, all unit tested: `BackendCommand` (the exact `voxos listen` command and environment), `StatusParser` / `BackendState` (output lines into status, transcript, reply), `Settings` (persistence and backend auto-detection), `EnvironmentChecks` (setup checks, permission panes), `Hotkey`, `Logs` (log buffer, line splitting, data retention), `BackendProcess` (child process, stop escalation, pid file), `Policy` |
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
5. The Claude planner needs `ANTHROPIC_API_KEY`. Apps opened from Finder don't inherit your shell's environment, so
   either run `launchctl setenv ANTHROPIC_API_KEY ...` (lasts until logout), or use the auto / ollama planners. See
   the hooks below for a better way.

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

It can also be run by hand from the Actions tab. That builds and uploads the artifacts to the run, without a
release.

## Backend hooks needed

The app works with the backend as it is today, by parsing `voxos listen`'s human-readable output (the formats are
pinned in `Tests/VoxOSCoreTests`). These backend changes would make it sturdier. They are proposals only; nothing
under `src/` was changed.

1. **Machine-readable events: `voxos listen --events jsonl`.** One JSON object per line on stdout (or on fd 3), for
   example `{"type":"state","state":"listening"}`, `{"type":"transcript","text":"...","confidence":0.93}`,
   `{"type":"thinking"}`, `{"type":"plan","source":"rules","actions":[...]}`,
   `{"type":"step","tool":"open_app","ok":true,"ms":12,"output":"..."}`, `{"type":"reply","text":"...","success":true}`,
   `{"type":"confirm","question":"..."}`, `{"type":"error","message":"..."}`. Today the agent's `thinking` event isn't
   printed, so the app shows Thinking from the transcript until the plan arrives, and any rewording of a printed line
   would silently break the status display.
2. **Exit when the parent goes away.** If the app is killed with SIGKILL, the child keeps running until the next app
   launch reaps it. A `--parent-pid N` flag (exit when `os.getppid()` changes), or exiting on stdin EOF, would close
   that gap.
3. **Push-to-talk over stdin with explicit commands.** `--ptt` toggles on any newline, so the app and the backend can
   disagree if a line is lost. Accepting `start` / `stop` lines (and printing the state, as `[listening]` /
   `[stopped]` already do) would make hold-to-talk exact.
4. **Confirmations in the UI.** Confirmations are spoken and answered by voice. A `{"type":"confirm"}` event plus a
   `confirm yes|no` stdin command would let the app show a Confirm / Cancel dialog as well.
5. **API key from a file or the Keychain.** For example `~/.voxos/config.json` `anthropic_api_key_cmd` or a Keychain
   lookup, so the Claude planner works when VoxOS is started from Finder.
6. **`voxos doctor --json`.** The app's setup checks duplicate part of `doctor`. A JSON form would let onboarding
   show the backend's own checks (router model, mlx-whisper, Vosk) without the app reimplementing them.
7. **Policy query: `voxos policy --json`.** The Safety pane describes the `normal` policy from text in
   `Sources/VoxOSCore/Policy.swift`. A query would keep it in step with `executors/safety.py`.

## What is verified, and what isn't

Verified by compiling and by `swift test`: command building, output parsing and the status machine, settings
persistence and migration, setup checks, hotkey parsing, log buffering and line splitting, data retention (only
`logs/sessions`, `logs/audit` and the app log folder are ever cleared), the pid-file safety check, and the child
process (line delivery, stdin newlines, stop escalation to SIGKILL, no double start).

Not verified: the app has not been launched during development. The UI, the permission prompts, the hotkey and a
real `voxos listen` session need a first manual run on the owner's Mac.
