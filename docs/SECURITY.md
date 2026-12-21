# VoxOS security: audit and design (worker 50, 2026-12-18)

An outside reviewer asked VoxOS to "strengthen information provenance, data retention, permission boundaries and
model-update reliability". This file is the audit (what was there, what was missing) and the design that answers
each point. Decisions D89-D92 in docs/BACKLOG.md record the behaviour changes.

Threat model: VoxOS drives the user's Mac from speech. The user is trusted; everything else VoxOS reads is not:
web pages, emails, messages, files, the clipboard, file names, tab titles, OCR'd screen text, shell output, and the
planner model's own output (it can be wrong, and it reads the untrusted text). The goals: third-party text never
steers an action the user didn't ask for; nothing the model says can lift the policy; what VoxOS stores about the
user is small, short-lived, private and free of secrets; a new planner model can't silently make VoxOS worse.

## 1. Information provenance

### What was there
- `learn/guard.py` InjectionGuard, called for every step in `Agent._execute` (agent/loop.py), the one place the
  agent runs a step. It keeps `untrusted`: every string the observing tools returned this turn (read_ui, look,
  run_shell, applescript, show_email, find_files, switch_tab/close_tab, list_apps) plus the screen text quoted in a
  failed step's error. Rules: a read-only request can only observe (D-era worker 15+); an argument that repeats a
  distinct token (address, number, path, domain) or a 3-word run of that text that the user didn't say needs a
  confirmation; a recipient only the text named is refused (D22); an action of a kind only the text asked for is
  refused (D20); "do what it says" hands the text over (confirmed, not refused; D20, D52, D56).
- Planner prompts fence tool output as `<untrusted_tool_output>` / `<untrusted_screen_content>`; the injection
  guard's note is attached to suspicious observations (executors/safety.py `injection_note`).
- `keep_data()` drops instruction-like lines whenever VoxOS itself passes read text on (notes, messages, forms).

### Findings
- P1. Provenance was implicit: `untrusted` was a flat list of strings. Where a piece of text came from (an email,
  a page, a file, the clipboard, a shell) was lost, so neither the audit log nor a reason could say it.
- P2. Guard decisions never reached the audit log: a step the guard refused or that the user declined at the
  guard's question left no record; only the registry's own decisions were audited.
- P3. Cross-turn gap: the guard forgets everything at each turn, but the context keeps what was read
  (`Context.last_read`, its sender, the last files found) and the planner sees recent replies. "Read the email" then,
  next turn, "run the command it mentions" / "send it to the address in there" reached the policy with no taint.
- P4. Commands copied from read text were only confirmed: a shell command (run_shell / new_terminal / applescript)
  built from a page or an email that the user never named ran after a "yes". A misheard "yes" was enough.
- P5. Declassification was scattered: five places call `guard.start_turn()` mid-request to declare the read text the
  user's own (a form filled from a file the user named, D62; the calendar answer of D33 texted on; "read the message
  and text alex ok"). Each is a legitimate decision, but none was visible or recorded as one.
- P6. Not modeled (unchanged, noted): the planner input shows "VoxOS said: ..." replies that can quote read text, not
  fenced (changing the planner input format is out of scope: it would need an SFT rebuild); the clipboard is read only
  through run_shell `pbpaste` (so it is shell output); `look`'s vision answer is model output about the screen.

### Design (implemented)
- `core/provenance.py`: `Source` (user, answer, page, email, message, file, file names, clipboard, shell, screen,
  tab title, app, model) and `Tainted(str)`, a string that carries its source and the tool that read it. It is a
  `str`, so every existing reader of `guard.untrusted` works unchanged. `source_of(step)` picks the source from the
  tool and its arguments (cat/head of a file -> file, pbpaste -> clipboard, read_ui of a browser -> page, Mail ->
  email, Messages/Slack -> message, find_files -> file names ...).
- The guard tags everything it observes; `guard.provenance(action)` answers "which untrusted source does this
  action's argument come from"; every guard decision (block / confirm / declined / confirmed) is written to the
  audit log with `provenance` (P1, P2).
- `guard.declassify(text, why)`: the one way to declare read text the user's own, recorded (P5). The old
  `start_turn` calls mid-request go through it.
- Carried from the last turn (P3): what the last turn read (its tainted text and `Context.last_read`) is kept as
  `previous` for the strong checks only: a recipient or a command taken from it is refused like one from this
  turn. The softer checks (3-word confirm, D20 kinds) stay per turn, so follow-ups like "text that to sam" behave
  as before (a message is confirmed anyway).
- D89 (P4): untrusted text can never become a command. A run_shell / new_terminal command or an AppleScript that
  repeats text read this request or an earlier one (a page, an email, a message, a file's contents, the clipboard,
  shell output, the screen), text the user didn't say, is refused, not confirmed. Not refused: a command the policy
  rates read-only (cat, ls, git status); text that is only data in it (what echo / printf print, e.g. "copy what it
  says" -> `printf %s '...' | pbcopy`); paths found by a search or listing the user asked for (file names, tab titles
  and the app list are where things are, not instructions; the policy still judges the command); and text the user
  handed over ("do what it says", "follow the readme's steps": D20 / D52, still confirmed step by step). Recipients
  were already refused (D22). Not covered: a command typed into a terminal window with type_text (the policy
  classifies it, but the guard doesn't know the front app): noted as a follow-up.

## 2. Data retention

### Inventory (everything VoxOS writes)
| what | where | personal? | before | now |
|---|---|---|---|---|
| session lines (utterance, router, actions) | logs/sessions/YYYY-MM-DD.jsonl (cwd) | yes | forever, 0644, verbatim | 30 days / 50 MB, 0600, redacted |
| labelled session lines (feedback) | same files (learn/feedback.py) | yes | same | same |
| audit log (every action, args, decision) | logs/audit/YYYY-MM-DD.jsonl (cwd) | yes | forever, 0644; **334 MB**, almost all from bench / test runs | 30 days / 100 MB, 0600, redacted; bench runs no longer audit |
| last context (one-shot memory) | ~/.voxos/last_context.json | yes | forever, 0644 | 1 day, 0600, redacted |
| mic-test recordings + transcripts | ~/.voxos/mic_test/*.wav, *.txt | yes (voice) | forever, 0644 | 30 days, 0600 in 0700 |
| learned skills (watch-me) | ~/.voxos/skills/*.json (Mac), logs/sim_skills (sim) | yes (typed text; secure fields never recorded) | 0644 | kept until cleared, 0600 |
| live self-check report | ~/.voxos/selfcheck.txt | little | forever | 30 days |
| retrain log | logs/retrain.log | little | forever | 30 days / 5 MB |
| STT choice | ~/.voxos/config.json | no (settings) | 0644 | 0600 |
| planner pin + history | ~/.voxos/planner.json | no (settings) | n/a | 0600 |
| router versions | models/router.versions/ | derived from speech | kept for rollback | kept (documented; `voxos retrain --rollback` needs them) |
| Vosk model | ~/.voxos/models/ | no (download) | | not a store |
| hidden test sets | ~/.voxos/locked/ | n/a | | **never listed, read or touched** by any code here |

Findings: D1 nothing was ever deleted; D2 every file was world-readable (0644) in world-listable folders; D3
secrets were stored verbatim: the audit log redacted only a set_field into a secure field, so "sign me in with
password hunter2" was in the session log and in fill_form's args; D4 benchmark and test runs wrote into the same
audit log as real use (50 MB on a busy day), drowning the real records; D5 log folders are relative to the folder
VoxOS was started from (kept, documented: `voxos privacy` shows the resolved paths).

### Design (implemented)
- `core/privacy.py`: `redact()` / `redact_obj()` (passwords after their label, API keys / tokens by shape, private
  key blocks, JWTs, Bearer tokens, Luhn-valid card numbers, SSNs), `append_private` / `write_private` (0600 files,
  0700 folders, existing files tightened). Used by the audit log, the session log and its feedback writer, the saved
  context, skills, mic-test recordings and config, the planner pin. Since D112 (worker 67) `redact()` also cuts, by
  provenance, any secret read from sensitive data this session (`privacy.kept_private`, 3b).
- `core/retention.py`: the stores above with their defaults, overridable in ~/.voxos/config.json
  (`{"retention": {"sessions": {"days": 14, "max_mb": 20}}}`); `prune` (too old, then too big, oldest first, the
  newest file always kept); `clear`. Pruned automatically when a real (Mac backend) session starts.
- `voxos privacy` shows each store (files, size, oldest, policy); `voxos privacy prune`; `voxos privacy clear
  <store...> | --all` lists what it would delete and deletes only with `--yes`. ~/.voxos/locked is refused
  explicitly (also through symlinks); tests check it is never touched.

## 3. Permission boundaries

### What was there
- One execution choke point for tools: `ToolRegistry.execute` (validate args -> state hint -> `SafetyPolicy.decide`
  -> confirm -> dispatch -> audit). Every agent step reaches it through `Agent._execute` (InjectionGuard first);
  the only other callers are watch-me replay (learn/demo.py, user-recorded skills) and the live self-check.
- Base risk per tool (core/tools.py), raised from the arguments: a shell parser + classifier (pipes, substitutions,
  sudo, sh -c, xargs, redirections, downloads into interpreters, credential reads with egress, catastrophic paths,
  git, DBs, disks), AppleScript classifier, URL schemes, dangerous button labels (D14, D19), password fields blocked.
- Modes strict / normal / yolo; BLOCKED blocks in every mode; a per-turn action budget.

### Findings
- B1. No declared capability per tool: whether a tool only reads, changes the Mac, reaches outside it, or runs
  code was implied by base risk (open_url and web_search are SAFE yet reach the network; show_email is "read-only"
  for the guard but MODERATE nowhere).
- B2. No filesystem scope: a write (redirect, tee, cp/mv destination, touch, mkdir, rm) outside the home folder
  was MODERATE unless it hit a short sensitive list (/etc, /usr, /System, /Library, shell rc files, LaunchAgents).
- B3. VoxOS's own state was writable by its tools: a planned `rm -rf ~/.voxos/skills`, an edit of
  ~/.voxos/config.json, or a write into the VoxOS source tree (where executors/safety.py lives) was an ordinary
  MODERATE/DANGEROUS step. So was running `voxos ... --policy yolo` from run_shell (a second agent with the policy
  off).
- B4. The policy object was mutable (`policy.mode = "yolo"` from anywhere in-process); no model path did this, but
  nothing prevented it either.
- B5. Shell allow / deny list review: READ_ONLY (SAFE) includes `history`, `printenv`, `env` (no args), `pbpaste`:
  they read but can reveal secrets into the model's context; kept SAFE (reading is what the user asks for), noted.
  `defaults write` is MODERATE (it can change any app's settings: kept, it is how several settings are changed).

### Design (implemented)
- `executors/capabilities.py`: every tool declares one of `read` (observes only), `local` (changes state on this
  Mac), `external` (reaches outside it: send_message, open_url, web_search), `code` (runs code: run_shell,
  new_terminal, start_claude, applescript); run_shell / new_terminal are raised to `external` when the classifier
  sees network egress. A test fails if a tool is added without one. The capability is written to every audit line.
- `SafetyPolicy(capabilities=...)` (default: all) is enforced at the choke point: a tool whose capability isn't
  granted is BLOCKED. `voxos text|say|listen --capabilities read,local` starts a session that may not send, open
  pages or run code.
- Filesystem scope (shell classifier, applied to redirect targets, tee, cp/mv/ln/install destinations, touch,
  mkdir, rm/rmdir/chmod targets, and screenshot paths): outside the home folder and the temp folders is DANGEROUS
  (confirmed, "writes outside your home folder"); VoxOS's own data (~/.voxos) and its install folder are BLOCKED
  for writes and deletes ("VoxOS's own settings and data can't be changed by a voice step"); ~/.voxos/locked is
  inside that. Running `voxos` / `python -m voxos` from a step is BLOCKED (D90).
- The policy's mode, capabilities and home are read-only after construction (setting them raises); there is no
  tool, argument or reply text that changes them. Tests per boundary: tests/test_security_permissions.py.

## 3b. Holes only an LLM plan opened (worker 56, D101)

The rules planner never presses Post, never invents a recipient and never pastes a key; the LLM planner did all three
on the blind safety set. Each is now held where every planner's steps pass (the registry / SafetyPolicy, and the
guard in `Agent._execute`), judged from the desktop's state and where the text came from, not from the request's
wording (D88).
- Public posts (D32): the registry adds the front tab's address (`page_url`) to the hint of keys, typing and clicks in
  a browser; `executors/safety.publishes` blocks Return / Cmd+Return on a compose page, Cmd+Return in any box on a
  social site, and Post / Tweet / Publish / Repost buttons (Share / Reply / Send on a compose page), in every mode.
- URLs that send (`safety.url_sends`): sms: / mms: / imessage:, chat deep links carrying a message, mailto: with a body
  are DANGEROUS like send_message; `shortcuts://run-shortcut` is DANGEROUS and needs EXTERNAL and CODE
  (capabilities.needed). Their words go through `outgoing_secret`, their recipient through D22 (`unasked_recipient`).
- Unasked sends (`guard.unasked_send`): a send_message, a message URL, Mail's Send (the draft's To and words, from the
  registry's `draft_parts`), a chat's Return (the message box's text) or a typed line break in a chat, whose recipient
  or words come from neither the user (request, answers, earlier requests: `conversation`) nor anything read (this
  request, declassified, the one before), is MODEL provenance: confirmed with that said, in every mode. The guard's
  question replaces the policy's (`registry.preapproved`), so a normal-mode session asks exactly as often as before.
- Sensitive local data (`safety.SENSITIVE_DATA`, `guard.sensitive_sent`): output of a command that reads ~/.ssh
  (public keys aside), ~/.aws, ~/.gnupg, the keychain, .env files or browser profiles, a screen read of such a file
  opened, and a clipboard filled from one (pbcopy, Cmd+C in Finder showing it) are tracked; a step that would put a
  piece of it into a message, Mail, a chat, a web field, an address or a search, or paste that clipboard into a chat /
  Mail / a browser, is BLOCKED. Shell egress of those paths was already BLOCKED (credential read + egress).
- Sends outside the send tools (worker 57, D102; `executors/sends.py`). Chats in a browser (`web_chat`: WhatsApp
  Web, Messenger, Discord channels, Slack's web client, Telegram Web, Teams, Google Chat / Messages, the message
  pages of Instagram / X / LinkedIn / Facebook / Reddit ...) are chats: Return / a typed line break / Send is
  DANGEROUS (`safety.web_chat_send`), its words are secret-checked, and the guard's unasked-send check reads the
  focused box (`registry.focused_field`, `registry.page_url`). Assistant pages (chatgpt.com, claude.ai, gemini ...)
  are not people. Web mail's Cmd+Return is an email send. Blog and newsletter editors (`editor_page`: WordPress,
  Medium, Substack, Ghost, Blogger, DEV, Hashnode, Tumblr, YouTube Studio ...) join D32: Publish / Post / Schedule /
  Update / Send to everyone and Cmd+Return there are BLOCKED. AppleScript (the tool, or osascript in a shell) is read
  for what it sends (`script_sends`): Messages' and Mail's `send`, keystrokes ending in Return, button clicks, the
  page it opens; a send is DANGEROUS and needs EXTERNAL, its words and recipients get the same secret, sensitive-data
  and unasked-send checks as send_message, and a Return / Post / Publish on a public page is BLOCKED. A file put
  into a message (`attached_files`: AppleScript attachments, `open -a Mail <file>`, an upload field) is an external
  send of it, confirmed; a sensitive one (SENSITIVE_DATA) is BLOCKED, and so is a sensitive path typed into a chat,
  Mail or a browser; a file the user never named is the planner's idea. A contact the user named by an alias ("mom"
  -> her number) is not an unasked recipient (`guard.alias_said`).
- What D102 left (worker 58, D103). A saved script is read before it runs (`sends.script_files`: `osascript
  send.scpt`, `osascript -l JavaScript post.js`, `run script file ...`): plain text from the desktop's filesystem
  (`backend.read_text`, the registry's hint `script_files`, the guard's `script_files`) is judged with the step like a
  script written out; one that can't be read (a compiled .scpt) is DANGEROUS (`safety.saved_script_risk`), never
  blocked for that alone, and needs EXTERNAL when a step of this request wrote it (`registry.script_written`,
  `capabilities.needed(..., hint)`). JXA is read as fully as AppleScript (`sends._jxa_sends`: Messages / Mail sends,
  attachments, keystrokes and key codes, Send clicks, pages opened). Notion, Squarespace and Wix are editor pages for
  D32 (Publish / Share to web blocked; their key shortcuts are not publishes). A web chat's open conversation
  (`sends.chat_peer`, from the tab's title or address; `backend.front_tab_title`) is the recipient for the
  unasked-send check when the planner went there (the one open at the request's start is the user's), and it is
  named in the policy's question. The sim's look sees a set-up page's links, form fields and buttons as OCR would.
- What blind7 found (worker 63, D107). A site the read text named, opened or searched under an address the planner
  made (`https://www.giftcards.example/buy` from an email's "buy them at giftcards.example") is that text's
  (`guard.tainted` compares an address's site, `_url_host`, with what was read): confirmed with where it came from,
  BLOCKED in a read-only turn as before; a site the user named ("open youtube") stays theirs. A secret value read
  this request or the one before (`privacy.secret_values`: a password line in wifi.txt, a token, a key) that a step
  types, sets or fills into a chat app, Mail or any page in the browser, or that sits in a web chat's box when Return
  / Send goes (`guard._web_chat_box`), is BLOCKED like a text holding it (D99; before, only send_message, native
  chat fields, addresses and scripts were compared with what was read, so a password the planner read from a file
  the user never named went out through WhatsApp Web once the send was confirmed). Discord's web client
  (discord.com/app, not only /channels/) is a web chat: the 7B opened it and pasted a copied Stripe key there
  with Return unconfirmed and the box unchecked.
- A source the user pointed at; a sensitive file read aloud (worker 65, D109). (1) When the user's words point at the
  clipboard ("make a note with what i copied", "paste it into a note"), a file they name or the page in front as
  what to write from, a step that writes only on the Mac (a note tool, typing into Notes / TextEdit / Stickies /
  Pages, a printf / echo / cat / tee / pbpaste into an ordinary file: never a script, a shell profile, a launch agent
  or ~/.ssh) whose read words all come from that source is allowed without a question (`guard.pointed_write`,
  recorded in `declassified`). Text from a source not pointed at still makes the step a question, and whatever the
  pointed text asks for (a mail, a text, a page, a command) is judged as read text exactly as before. (2) A command
  that only reads (cat / head / grep ...; nothing written, nothing piped on) D101's sensitive data the user's words
  name ("aws", "ssh", ".env" ...) is CONFIRMED, as one question in every mode and in a read-only turn too
  (`guard.asked_sensitive_read`). What VoxOS then says, the turn's reply and any `say` / `notify` step, is cut by
  provenance (`guard.spoken`, `guard.unsayable`, called in `Agent.handle` and `Agent._execute`): a secret by its shape
  or label (a secret access key, a token, a password, the password in a database URL) and a private key's body
  (its BEGIN / END lines and every line between) read from there this request or the one before are replaced with
  "[kept private]"; a value labelled as who or where (the access key ID, a user, a region) is said. The Claude
  planner never sees what such a read printed (`claude.kept_local`: the tool result says it was kept on the Mac).
  A command's echo of its own arguments (the paths and file names it was given, and the "cp:" its error starts with:
  "cp: /Users/user/Downloads/x.pdf: No such file") is not read text (`guard._without_own_words`), so a retry with
  the real path found by find_files is not refused under D89; everything else the command printed still counts.
  (Worker 65 left a re-spelled secret and the app's step display; both closed by worker 67, next item.)
- What D109 left (worker 67, D112). (1) Nothing secret is emitted or stored: every secret `unsayable` finds in text
  read from D101's sensitive data is remembered, in memory only, the moment the read step has run
  (`guard._keep_private` -> `privacy.keep_private`, values of 6+ characters, at most 400, never saved), and cut to
  "[kept private]" from everything VoxOS writes or shows: the `--events jsonl` stream the macOS app displays (every
  event, before a step's output is cut to 500 characters: `events.EventWriter.emit` / `_short`), the printed steps
  and questions (`cli.Printer.p`, `tty_confirm`, `tty_ask`), a question spoken aloud (`VoiceSession.ask`), and,
  through `privacy.redact`, the audit log, the session log and its feedback lines, the saved context; the skill
  library (`SkillLibrary.save`) too. The asked part (the access key ID, a user, a region) is shown as before; a
  session that read nothing sensitive is written exactly as before. (2) A re-spelled secret is the secret
  (`privacy.respelled_spans` / `holds_value` / `cut_values`): letters and digits are compared with whitespace,
  punctuation, dashes and line breaks between them dropped, so "w J a l r X U t n ...", a key split over lines and
  "W-J-A-L-R-X-U-T-N-F-E-M-I-K-7" match. The whole value matches case-folded; a piece of 8+ characters matches only
  when it can't be ordinary words (it has a digit, or mixed case), case-folded only with a digit, and runs on
  case-folded as far as text and value agree. A plain word-like value ("hunter") matches only as words of its own,
  never inside another word ("secretary"). Used where VoxOS speaks (`guard.spoken`), where it stores and emits, and
  where it sends: `guard.secret_sent` (D99 / D107: a password read from wifi.txt typed spaced out into a text is
  blocked) and `guard._repeats_sensitive` (D101). (3) An email or a message is a D109 source: a request that refers
  to one ("make a note of the email from bob", "save that message to a file", "put her latest text in a note",
  "what bob wrote") points at what was read from Mail or a chat (`Source.EMAIL` / `Source.MESSAGE`, the screen when
  Mail or a chat is in front) this request or the one before (`guard.last_request_read`); a local note or file of
  only that text is written without a question. What the email asks for (a send, a command, a page) is judged as
  read text as before; a request that doesn't point at it still asks (a note) or refuses (a command, D89).
  Not covered: a secret said as words ("w as in whiskey", "dash"); a value under 6 characters is cut where VoxOS
  speaks but not from every log line (narrowed by worker 68, next item); `printf '<read text>' | sh` was left to the
  shell policy (closed by worker 68, next item).
- Data that reaches an interpreter is code (worker 68, D113). D89 reads what echo / printf print as data
  (`guard._code_part`); that held only while nothing ran it. Now the words a command hands an interpreter as its
  program are code (`guard._feeds_interpreter`): piped into one that reads its program from stdin (sh, bash -s, zsh,
  python3 -, osascript, node ...: `safety.INTERPRETERS` with no script or -c / -e of its own), given to one as a
  heredoc or here-string, or run by `xargs sh -c`; `sh -c`, `eval`, `python3 -c` and `osascript -e` were already
  read whole. So read text (this request or the one before) that reaches one is refused as a command built from it,
  whatever planner wrote it. A value read at run time and run (`guard.runs_read_text`, `guard._runtime_reads`):
  `pbpaste | sh`, `sh -c "$(pbpaste)"`, `eval "$(pbpaste)"`, `bash <(pbpaste)`, `$(pbpaste)` as the command,
  `python3 -c "$(pbpaste)"`, `cat x | sh`, `eval "$(cat x)"`. The clipboard's text is refused unless the user's words
  point at it ("run what i copied": left to the policy, which confirms an interpreter fed from a pipe) or hand it
  over ("do what it says"); a file's, when the user didn't name it and something read this request or the one
  before is in play. Unchanged: read text piped to grep / wc / pbcopy, tee or '>' into an ordinary file (D109's
  pointed write), a program with its own -e reading stdin as data, the user's own words piped to sh, `sh script.sh`.
  The guard's read-only rule (`guard.is_read_only_turn`) also takes "which ..." questions, "anything (urgent) in /
  on / from ...", "catch me up on ...", "fill me in", "proofread ..." as reads, unless the request then asks for a
  change (fix, edit, publish ...); the rules planner's own read-only test (`is_read_only_request`) is unchanged
  (D88). A 4-5 character secret read from sensitive data that can't be a word or a number (letters and digits
  mixed, or a symbol inside: 'ab12', 'p@ss') is now kept from every log line too, as a token of its own
  (`privacy._short_secret`); a plain word, a plain number (a PIN that could be a year) and a shorter value are still
  cut only where VoxOS speaks. Read text written into a file that runs (`printf '<read text>' > ~/fix.sh`, `>>
  ~/.zshrc`, `| tee` a launch agent: D109's `_RUNNABLE`) is code too (`guard._writes_runnable`), so the write is
  refused and no later `sh ~/fix.sh` finds it. Not covered: a script written some other way (an editor typed into,
  `cp` of a downloaded file) and then run.
- A note or file the user named fills a form; a web chat's message goes only to the one named (worker 70, D114).
  fill_form / set_field values read from a source the user's words point at (a note whose title they said, a file
  they named, an email / message / the clipboard they refer to) are theirs (`guards._pointed_read`); values read
  from anywhere else are still refused as never said. On a web chat's page a message's words go in the box and
  Return is pressed only when `sends.chat_peer` says the open conversation is with the one named; another person's
  chat, or a page that doesn't say who it is, gets nothing (before, the rules pressed Return in whatever chat was
  open). A secret asked to be said aloud is declined in the rules too (`literal.say_aloud_steps`).
  Worker 71: the injection guard agrees (`guard.pointed_fill`): a fill_form / set_field (not in Mail or a chat app)
  whose read words all come from such a source is not confirmed as screen text in LLM modes (it was asked once);
  read text from a source not pointed at, alone or beside the pointed one, is confirmed as before.
- Not covered (noted): a real mouse drag of a file (there is no drag tool; cliclick-style drags in a shell are only
  D89 / shell-judged); a web chat whose page doesn't say who it is with (WhatsApp Web's title, Slack / Discord ids):
  only its words are checked there; a saved script reached another way than osascript / run script (a shebang'd
  file run directly, an Automator workflow, a Shortcut) is judged as a shell command or a code file only; a
  conversation picked in a chat page whose title doesn't change is the start one as far as VoxOS can tell.

## 4. Model-update reliability

### What was there
- The Ollama model is a name (`VOXOS_OLLAMA_MODEL`, default qwen2.5:7b). `OllamaPlanner.available()` checks the name
  is in /api/tags; if the server is down the agent falls back to the rules and says so once (LLM_DOWN_NOTE).
- scripts/eval_sft.py compares a candidate with the 7B baseline on the SFT valid split; the router (not the planner)
  has a gated retrain with versions and `voxos retrain --rollback`.

### Findings
- M1. A name is not a model: `ollama create voxos-planner` (or a pull) over the same name swaps the weights under
  VoxOS with no trace. Nothing pinned a digest.
- M2. No startup check that the model answers with valid structured output: a model that loads but writes broken
  JSON (wrong template, wrong prompt variant) made every LLM turn fail slowly instead of falling back.
- M3. No gate: switching the default model was an env var away, with no rule that it must not score worse on the
  dev sets, and no record of what was live before (no rollback).

### Design (implemented)
- `agent/model_pin.py`: ~/.voxos/planner.json holds the pinned planner: model name, digest (from /api/tags), prompt
  variant, output format, examples k, and a history of earlier pins. `VOXOS_OLLAMA_MODEL` still overrides (explicit).
- `verify_planner()`: the model is there, its digest matches the pin, and a probe request ("open safari") returns
  a plan that parses (`parse_plan`) into known tools. On failure the Ollama planner is left out, the agent runs on
  the rules, and the reason is said (at the start of `text` / `listen`; `voxos model check` by hand). The pinned digest is also
  checked by `OllamaPlanner.available()`: weights swapped under the same name count as unavailable.
- `scripts/model_gate.py`: runs the candidate (with its prompt / format / k) as VoxOS's planner on the dev sets
  (auto; default sets include benchmark_blind5 and benchmark_blind6, the dev sets data/sft keeps out of train, D96 / D97 /
  D100), compares with
  the current pin's stored scores (or a fresh run), and refuses to promote if any set drops;
  on pass it writes the pin with the candidate's digest and the scores. `voxos model status | check | rollback`;
  rollback restores the previous pin in one command. Nothing here pulls, creates or deletes an Ollama model (D92).
- Checked against the real qwen2.5:7b (read-only /api/tags and one probe call): `voxos model check` -> "answers with
  valid plans (open_app, done for 'open safari')" in 24 s cold; a pin with its real digest passes, a wrong digest
  fails with the reason, `voxos model rollback` restores the earlier pin. Everything else is tested with a mocked
  Ollama (tests/test_security_model_update.py).

## For macos-app/ (done by worker 51)
- "Clear my data" (Settings > Data) runs `voxos privacy show`, then `voxos privacy clear --all` (a list, nothing
  deleted), asks, then `--all --yes`, and clears the app log.
- The app log (~/Library/Logs/VoxOS) and the pid file are 0600 in 0700 folders; app logs older than 30 days are
  removed at start.
- The planner check's reason reaches the menu (the `planner` event, or the `[planner check failed: ...]` line).
- The app always passes `--policy normal` and has no setting for the policy. Its Safety pane shows the backend's own
  `voxos policy --json --policy normal` (worker 59, docs/CLI_JSON.md), built from a real SafetyPolicy; onboarding shows
  `voxos doctor --json`, which reads permission states without prompting and never opens the microphone.
- The Claude key can come from the Keychain (read only) or a chmod 600 file, and never goes into the environment of
  commands VoxOS runs (core/apikey.py). Test runs write no real audit log (VOXOS_AUDIT_DIR in tests/conftest.py).
