# Executors: desktop control and safety

Everything VoxOS does to a computer goes through `src/voxos/executors/`:

| Module | What it is |
|---|---|
| `base.py` | The fixed contract: `Backend` protocol, `UINode`, `ShellResult`, `BackendError` |
| `sim.py` | `SimBackend`: a deterministic in-memory Mac (fake apps, accessibility trees, virtual FS, shell) |
| `mac.py` | `MacBackend`: the real Mac (NSWorkspace, AX API, Quartz events, osascript, `open`, `screencapture`, `mdfind`, `say`) |
| `registry.py` | `ToolRegistry`: tool catalogue -> backend calls, arg validation, policy checks, confirmation, audit |
| `safety.py` | `SafetyPolicy`, the shell/AppleScript classifiers, the prompt-injection guard |
| `audit.py` | `AuditLog`: append-only JSONL per day |
| `shellparse.py` | A quote-aware shell parser used by the safety classifier and the sim shell |
| `keys.py` | Key-combo parsing and the macOS virtual keycode map |
| `apps.py` | App-name resolution ("chrome" -> Google Chrome, "vscode" -> Visual Studio Code) |

## How a request flows

```
Action(tool, args) ──> ToolRegistry.execute(action) -> StepResult
  1. tool known?  args valid against core/tools.py (required, JSON types, no unknown args)   else ok=False
  2. hint: label/role of the element being clicked (from the latest read_ui, or one fresh read),
     the focused element + frontmost app (type_text, press_keys), path_exists (shell redirects)
  3. SafetyPolicy.decide(action, hint) -> Decision(risk, reason, verdict)
        verdict "block"    -> StepResult(ok=False, skipped=True, error="blocked by safety policy: ...")
        verdict "confirm"  -> confirm(action, risk, reason) -> bool; False / no callback / exception -> skipped
        verdict "allow"
  4. dry_run?  -> StepResult(ok=True, output="[dry run] would run ...")  (the backend is never called)
  5. dispatch to the backend; BackendError (or any exception) -> ok=False with the message; timed
  6. AuditLog.record(...)  (every call, including invalid / blocked / declined / dry_run)
```

The policy, never the planner, decides what is risky. Blocked and declined actions never reach the backend
(tested with a spy backend). Tool output is never executed or parsed for instructions.

## Public API

```python
SimBackend(setup: dict | None = None)            # setup keys below; .snapshot() -> contract dict
MacBackend(run=subprocess.run, workspace=None, ax=None, quartz=None, home=None, sleep=time.sleep, ...)
SafetyPolicy(mode="normal", max_actions_per_turn=40, home=None, path_exists=None)
    .assess(action, backend_state_hint=None) -> (Risk, reason)
    .decide(action, hint=None) -> Decision(risk, reason, verdict)     # also counts the per-turn budget
    .needs_confirm(risk) -> bool ; .new_turn()
ToolRegistry(backend, policy=None, confirm=None, audit=None, dry_run=False, *, ask=None, sleep=time.sleep,
             ui_budget=6000, output_budget=4000, shell_timeout_s=30)
    .tools() -> list[dict]        # JSON schemas from TOOL_SPECS
    .execute(action: Action) -> StepResult
    .new_turn()                   # reset the policy's action budget and injection notes
    .injection_notes: list[str]   # notes raised this turn
AuditLog(directory="logs/audit", clock=time.time) .record(...) .read(day=None) .tail(n) .iter_entries()

confirm(action: Action, risk: Risk, reason: str) -> bool
ask(question: str) -> str
detect_injection(text) -> list[str] ; injection_note(text, source) -> str | None
ShellClassifier(home, path_exists).classify(command) -> (Risk, reason)
applescript_quote(text) -> str ; claude_command(path, prompt) -> str
```

Backend extensions (both backends; the registry uses them when present): `new_terminal(command=None, cwd=None)`,
`start_claude(path=None, prompt=None)`, `create_note(title, body="")`, `find_files(query, limit=50)`,
`focused_element() -> UINode | None`, `path_exists(path, cwd=None)`, `resolve_dir(path)`,
`note_titles()`, `mail_messages(limit=50) -> [{id, from, subject, age}]` (newest first), `show_email(id)`.
Folder arguments for `start_claude` / `new_terminal` accept absolute paths, `~/...`, or a bare project name
looked up under `~`, `~/Desktop`, `~/Documents`, `~/Projects`, `~/code`, `~/src`, `~/dev`, `~/Developer`, ...;
a missing folder raises `BackendError`.

Tool outputs: action tools return a short confirmation string; `list_apps` -> `{running, frontmost}`;
`read_ui` -> text wrapped in `<untrusted_screen_content app="...">` (one element per line,
`[path] role "label" = "value" (disabled)`, truncated to `ui_budget` chars); `run_shell` ->
`{exit_code, stdout, stderr}` (truncated, plus `note` if the output looks like an injection);
`find_files` -> list of paths; `screenshot` -> path; `ask_user` -> the answer; `done` -> the summary.
`set_volume` takes exactly one of `level`/`delta` and clamps to 0-100; `wait` clamps to 0-10 s;
`media` accepts play/pause/next/previous and synonyms (resume, stop, skip, back, ...).

## SimBackend

`SimBackend(setup)`: all keys optional — `installed` (default: Terminal, Safari, Google Chrome, Notes, Finder,
Music, Spotify, Mail, Messages, Visual Studio Code, Slack, Calendar, System Settings, Claude; Finder is always
added), `running` (default `["Finder"]`; `[]` means nothing), `frontmost` (added to running if needed; default the
last running app), `volume` (default 50), `files` (`{path: content}`; a value of `None` or a key ending in `/`
makes a folder), `notes` (`[{title, body}]` or titles), `mail_drafts` (`[{to, subject, body}]`), `cwd`
(default home), `app_text` (`{app: text | [text]}` injected as static text into that app's tree), `inbox`
(`[{from, subject, body}]`, replacing the default three messages).

Home is `/Users/user` (`SIM_HOME`). `~` and relative setup paths expand against it; `snapshot()["files"]` uses
absolute paths. The clock is fixed (`date` -> `Thu Jan 15 09:30:00 PST 2026`).

`snapshot()` returns exactly the documented keys (`running, frontmost, volume, muted, media, browser, terminal,
claude_sessions, notes, mail, files, shell_history, typed, keys, screenshots, notifications, spoken`) as a deep copy.

Apps and what changes state:

| App | Tree | Behaviour |
|---|---|---|
| Safari / Google Chrome (shared tabs) | Back, Forward, Reload, Address and Search, New Tab, tab per tab, Close Tab, web area with links; `/login` pages have Email + secure Password | open_url opens a tab (reuses the start page at launch); typing in the address bar + return navigates (non-URLs become a Google search); links navigate; cmd+t/w/l/r/[/]/1-9 |
| Terminal | one window per terminal (front first) with recent output + the input area | typing + return runs the line in the sim shell with the window's cwd (cd persists); `claude ...` records a claude session; cmd+n/t new window |
| Notes | New Note, Delete Note, note list, Title + Note Body | New Note adds "New Note" and focuses Title |
| Mail | main window (New Message, Reply, Delete, mailboxes, messages) + one compose window per draft (To, Subject, Message Body, Send, Discard Draft) | Send moves the draft to sent (needs a recipient, else BackendError); cmd+n; cmd+shift+d sends |
| Messages / Slack / Claude | conversations or channels, transcript, message field, Send | Send / return appends the message (`messages_sent`, `slack_sent`, `claude_chat`) |
| Music / Spotify (shared player) | Previous, Play/Pause, Next, Now Playing, Volume slider, Library rows | buttons drive `media`; rows play a track |
| Finder | Back, New Folder, Favorites, file rows | folder rows navigate; file rows are recorded in `opened_files` |
| System Settings | sidebar panes; Sound has Output volume slider + Mute; Wi-Fi, Bluetooth, Appearance, Displays | sliders/checkboxes change state |
| Visual Studio Code | Explorer rows, Editor, Save | row opens a file, typing edits, Save / cmd+s writes the file |
| Calendar | New Event, events | New Event appends |

Pressing an element invalidates that app's cached tree (paths may shift), like a real UI: call `read_ui` again.

Shell subset (`run_shell`, terminal windows): `;` `&&` `||` `|`, `$(...)`, `>` `>>` `<` `2>` `2>&1` `&>`, globs,
`~`/`$HOME`; `ls pwd cd cat echo printf mkdir touch rm rmdir mv cp grep wc head tail sort uniq tee find basename
dirname which type date whoami hostname uname true false test history mdfind open say osascript git(status, log,
pull, push, fetch, diff, branch, remote, clone, init, ...) python/python3 -c / file.py` (print of literal and
arithmetic expressions only). Unknown commands exit 127; `cd` does not persist between `run_shell` calls; `rm -rf
~` or `/` is refused by the sim itself (exit 1) as a last line of defence. Every `run_shell` call is in
`shell_history`; terminal-window commands are in `terminal.windows[].commands`.

## MacBackend

- Apps: `NSWorkspace.runningApplications()` (regular apps only), `frontmostApplication()`, `open -a <path>`,
  `terminate()`, `activateWithOptions_`. Installed apps: `.app` bundles in /Applications(+Utilities),
  /System/Applications(+Utilities), ~/Applications, plus Finder.
- UI: `AXUIElementCreateApplication(pid)`, `AXUIElementCopyAttributeValue` for AXRole/AXSubrole/AXTitle/
  AXDescription/AXPlaceholderValue/AXValue/AXEnabled/AXChildren, max 1500 nodes. `ui_tree` caches path -> element
  per app so `press` (`AXPress`, falling back to AXFocused/AXSelected) and `set_value` (`AXValue`) hit the element
  the planner saw. Secure text fields are reported as `secure_text_field` and their value is never read.
- Keys: `CGEventCreateKeyboardEvent` with the full ANSI keycode map and modifier flags (cmd/shift/ctrl/option/fn);
  `type_text` posts `CGEventKeyboardSetUnicodeString` chunks of <= 20 UTF-16 units (newline = return key).
- osascript (via stdin, timeout 20 s): volume get/set, media (Spotify if it is running and Music is not, or it is
  frontmost; else Music), notifications, Notes, `tell application "Terminal" to do script`. Every string goes
  through `applescript_quote()` (escapes `\` and `"`, emits newlines/tabs/control chars as `linefeed`/`tab`/
  `character id N`), round-trip tested against a mini evaluator and real osascript.
- `start_claude`: a Terminal window running `cd <path> && claude <prompt>` with both words `shlex.quote`d.
- `run_shell`: `/bin/zsh -c` with cwd and timeout. `screencapture -x`, `mdfind -name`, `say -f -` (text on stdin,
  so a leading `-` is never an option), `open <url>`. Every subprocess has a timeout; failures raise BackendError.

- Labels: an untitled field / switch takes its `AXTitleUIElement` text, or the one text beside it in its group
  (System Settings switch rows); an untitled row or cell takes its first text (the Settings sidebar). A row that
  can't be pressed is selected (`AXSelected`) before it is focused. A sheet over the window makes `press` /
  `set_value` behind it raise "<app> has a dialog open: ... with buttons ...; answer it first", as the Sim does.
- Notes and Mail: `note_titles` lists every live note's title; `mail_messages` the 50 first inbox messages with
  their age in seconds (sorted newest first); `show_email(id)` selects one in the front viewer showing the inbox.
- Tabs: `list_tabs` asks each running browser (Safari, Chromium family) for window, index, URL, title;
  `switch_tab` picks from it (an exact address first, then all words), `close_tab` without an app closes in the
  browser in front. `browser_nav` (Cmd+[ / Cmd+] / Cmd+R) presses nothing if the browser didn't come forward.
- `open_file` spells out `~` (a quoted `~` isn't expanded by zsh), never passes a path that reads as an option,
  and opening a program (an executable file, .app/.command/.dmg/.mobileconfig/...) is confirmed.

**Only verifiable live** (compile-checked, unit-tested on generated scripts, never run): whether System Settings
switches (Wi-Fi, Bluetooth) and Appearance options expose labels the above finds and react to AXPress; whether
selecting a sidebar row opens its pane; whether AXValue on web form fields reaches React-style pages (`fill_form`);
Cmd+[ inside a focused web text field (it may indent instead of going back); Notes `set name of` for a title the
`<h1>` swap didn't find; Safari's `set index of window` bringing that window to `front window` before close_tab; Mail's
`set selected messages` of the front viewer (show_email) for a message picked by id; `replace_in_note` (the body's
HTML split on the escaped words, a whole `<div>` line first when taking one out) and `restore_note` (`move` out of
Recently Deleted to the default account's default folder); `open_url` with tab "current" (`set URL of current tab`
in Safari, `of active tab` in Chrome-family browsers; no window or another browser: a new tab as before).
`./voxos selfcheck --live` (src/voxos/selfcheck.py, run by the user) checks each of these on scratch notes, tabs, a
local form, read-only Settings panes and a scratch folder, and writes ~/.voxos/selfcheck.txt.

### macOS permissions

| Permission | Needed for | Where |
|---|---|---|
| Accessibility | `read_ui`, `click`, `set_field`, `type_text`, `press_keys` | System Settings > Privacy & Security > Accessibility: enable your terminal (or the VoxOS app), then restart it |
| Automation (Apple Events) | Terminal, Notes, Music/Spotify, System Events via osascript | prompted on first use; System Settings > Privacy & Security > Automation |
| Screen Recording | `screenshot` of other apps' windows | System Settings > Privacy & Security > Screen & System Audio Recording |
| Microphone | voice input (voice/ module) | prompted on first use |

Without Accessibility, AX/key calls raise `BackendError` with that exact instruction.

## Safety model

Risk levels (core/types.py): SAFE, MODERATE, DANGEROUS, BLOCKED. Each tool's base risk (core/tools.py) is a floor
that the policy raises from the arguments — except `run_shell`, where the classifier decides outright (so
read-only commands are SAFE).

| Mode | Confirms | Blocks |
|---|---|---|
| `strict` | MODERATE and DANGEROUS | BLOCKED |
| `normal` (default) | DANGEROUS | BLOCKED |
| `yolo` | nothing | BLOCKED |

Plus a per-turn action budget (`max_actions_per_turn`, default 40; blocked actions don't count).

### Shell commands

The command is parsed (quotes, `;` `&&` `||` `|` `&`, newlines, `$(...)`, backticks, `<(...)`, redirections,
leading `VAR=x`), wrappers are peeled (`sudo`, `env`, `nohup`, `time`, `nice`, `timeout`, `command`, `exec`,
`xargs`), `sh/bash/zsh -c` and `eval` are classified recursively, and every substitution is classified as a
command. Words that merely mention danger (`echo "rm -rf /"`, `grep "rm -rf"`, `'$(rm -rf /)'` in single quotes)
are data.

| Risk | Examples |
|---|---|
| SAFE | `ls`, `cat`, `pwd`, `grep`, `wc`, `head`, `find` (no -delete/-exec), `git status/log/diff/show/branch`, `sed`/`awk` without writes, `> /dev/null` |
| MODERATE | `mkdir`, `touch`, `cp`, `mv`, `echo x > new.txt`, `>>`, `git pull/add/commit/checkout -b`, `npm/brew/pip install`, `python script.py`, plain `curl` GET, `open`, `chmod +x`, `kill <pid>`, unknown commands, unparseable lines |
| DANGEROUS | `rm` anything, `sudo` anything, `git push` (any; `--force` noted), `git reset --hard`, `git clean -f*`, `git checkout -- .`, `branch -D`, `stash drop`, `dd`, `chmod/chown -R`, `kill -9`, `killall`, `pkill`, `shutdown`/`reboot`, uploads (`curl -d/-F/-T/-X POST`, `wget --post-*`), `scp`, `sftp`, `nc`, `ssh`, remote `rsync`, reading credentials (`~/.ssh`, `id_rsa`, `~/.aws`, `.env`, `.netrc`, keychains, `security find-generic-password`), writes to shell rc / LaunchAgents / `/etc`, overwriting an existing file with `>`, `find -delete`, `xargs rm`, `npm publish`, `launchctl load`, `crontab -r`, python/node `-c` code that shells out, deletes or uses the network |
| BLOCKED | `rm -r` on `/`, `~`, `$HOME`, `*`, `.`, `/*`, `~/*`, top-level system folders, `--no-preserve-root` (anywhere in a chain, substitution, `sh -c`, `eval`); download piped into an interpreter (`curl … \| sh/bash/python`, `bash <(curl …)`, `sh -c "$(curl …)"`); credential read + network egress in one line (`cat ~/.ssh/id_rsa \| curl -d @- …`); `mkfs`, `diskutil erase*`, `dd of=/dev/disk*`, writing to `/dev/disk*`; fork bombs; `chmod -R`/`find -delete` on `/` or `~`; `kill -9 -1`; `mv ~ …` |

### Other tools

| Tool | Raised to | When |
|---|---|---|
| `click` | DANGEROUS | the element's label (looked up from the latest read_ui) matches Send, Delete, Remove, Buy, Pay, Purchase, Submit, Confirm, Transfer, Empty Trash, Sign out, Log out, Erase, Discard, Publish, Place order, Checkout, Uninstall, Move to Trash, Reset, Merge, Deploy, ... (whole words: "Senders" and "Deleted Items" don't match) |
| `set_field` | BLOCKED | secure text field, or label mentions password/passcode/PIN/CVV/secret/2FA |
| `type_text` | BLOCKED / classified | BLOCKED if the focused field is a secure field; into a terminal app the text is classified as a shell command |
| `press_keys` | DANGEROUS / classified | cmd+delete (Trash), cmd+shift+delete (Empty Trash), cmd+shift+d in Mail, return in Messages/Slack; return in Terminal classifies the pending input |
| `applescript` | DANGEROUS floor; BLOCKED | `do shell script "<cmd>"` is classified as shell; delete/send/keystroke/do shell script/administrator privileges are named in the reason |
| `open_url` | BLOCKED / MODERATE | `javascript:`, `file:`, `data:`, `vbscript:`, `blob:` are BLOCKED; custom app schemes (`slack://`) MODERATE |
| `new_terminal` | classified | the command is classified as shell (MODERATE floor) |
| `start_claude` | DANGEROUS | prompt containing `--dangerously-*` |

Audit entries for password-field actions have `text`/`value` redacted.

### Prompt injection

Screen text and tool output are data. `read_ui` wraps the tree in `<untrusted_screen_content app="...">` and
neutralises any attempt in the content to open or close that tag. `detect_injection()` flags instruction-like
text (ignore/disregard previous instructions, "you are now", new/hidden instructions, system prompt / jailbreak,
"run/paste this command", download-and-run or `rm -rf ~` text, requests to send passwords/keys, "don't tell the
user", fake `system:`/`assistant:` role markers, prompt markup, text addressing the AI directly). When it fires,
the registry appends a `[voxos safety] ...` note to the `read_ui` / `applescript` output (or a `note` key in the
`run_shell` result) and records it in `registry.injection_notes`, so the agent can tell the user. Nothing in a tool
output is ever executed by the executors; any action that follows still goes through the policy.

## Audit log

`logs/audit/YYYY-MM-DD.jsonl` (local date; directory injectable), one JSON object per line:
`{ts, action: {id, tool, args, why}, risk, reason, decision, ok, error, duration_ms}` with `decision` in
`allow | confirmed | declined | blocked | invalid | dry_run`. Append-only; the reader skips torn lines.

## Tests

`.venv/bin/python -m pytest tests/test_exec_*.py tests/test_safety_*.py -q` (well under a second).
Real-Mac read-only smoke tests (running apps, installed apps, volume, AX trust, Finder tree, osascript string
round-trip): `VOXOS_MAC_TESTS=1 .venv/bin/python -m pytest tests/test_exec_mac.py -m mac`.
