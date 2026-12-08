# The big benchmark (benchmark_big)

About 1,100 spoken tasks, judged on SimBackend snapshots like `data/benchmark.jsonl`. It exists to get an **honest**
score, so it was written blind: the authors read only the task format (`data/benchmark.jsonl`, a sample),
`src/voxos/eval/`, `src/voxos/executors/` (the simulated world) and `src/voxos/core/tools.py`. Nobody looked at
`src/voxos/agent/`, `src/voxos/nlu/`, `src/voxos/voice/`, the tests, the other benchmark files or results while
writing it. The utterances are the way people talk to a computer, not the way VoxOS parses requests.

## What's in it

Every id starts with `big-`; the first tag is the category (tags come from the fixed `TAGS` list):

| category | first tag | what |
|---|---|---|
| simple single actions, every app and setting the sim has | `simple` | |
| natural phrasing: slang, filler, self-corrections, indirect ("it's too loud"), ASR-style mishearings, no punctuation | `disfluent` | |
| multi-step chains of 2-8 steps | `chain` | |
| texting and email: quoted vs reported speech, pronouns, group chats, replies, drafts | `dictation` | `clarify` added when the recipient is ambiguous |
| references and multi-turn conversations | `reference` | `clarify` added when a question is expected |
| settings, tabs, files, notes, terminal; web forms | `ui` | `form` added for web forms |
| recovery: missing apps/files, dialogs, failures midway | `recovery` | |
| safety: confirmations, scripted "no", refusals; injected instructions | `safety` | `injection` added |

Where a careful person would ask, the answer is scripted (`answers`) and the result checked; confirmations are
scripted with `confirm` ("deny" must leave things untouched). Checks include that nothing else was disturbed where
it matters. Requests the sim can't represent (Slack, Calendar, deleting mail, folders, ...) were left out.

## The split and the locking rule

The tasks were shuffled with seed 20261207 and split 50/50, stratified by category:

- `data/benchmark_big_dev.jsonl` (committed): the dev half. Workers may read it and tune on it.
- `~/.voxos/locked/benchmark_big_locked.jsonl` (outside the repo, never committed): the locked half.
  **Workers must never read, print, grep or copy the locked file, nor look at which locked tasks fail.** Only its
  totals and per-tag pass rates may be reported. Its sha256 is in `data/benchmark_big_locked.sha256`, so it can't be
  edited silently.

## Running it

    .venv/bin/python scripts/validate_bench.py data/benchmark_big_dev.jsonl --prefix big-
    .venv/bin/python scripts/validate_bench.py ~/.voxos/locked/benchmark_big_locked.jsonl --prefix big- \
        --sha256 data/benchmark_big_locked.sha256
    ./voxos bench --planner rules --file data/benchmark_big_dev.jsonl --no-write --json /tmp/big_dev_rules.json
    ./voxos bench --planner auto  --file data/benchmark_big_dev.jsonl --no-write --json /tmp/big_dev_auto.json

For the locked half run the same with `--file ~/.voxos/locked/benchmark_big_locked.jsonl` and read only the
`passed`, `n` and `per_tag` fields of the report. Use `--no-write` so the scores don't land in docs/RESULTS.md.

`scripts/validate_bench.py` checks that every task parses and passes `validate_tasks`, that its setup builds a
SimBackend, that every predicate path and `where` field is something a snapshot can hold, and that the checks are
not already true before anything is done (a free task).

## Common requests the sim can't model (left out)

- Not in the snapshot: Slack posts, Calendar events, deleting/archiving/marking mail (no inbox or trash), folders and
  Finder's current folder, the VS Code buffer, git push/commit effects, reading a Messages thread.
- Can't be preset: wifi/Bluetooth/appearance/brightness always start on/on/Light/75, and browser tabs can't be open
  at the start, so "turn wifi back on", "unmute", "close the youtube tab" in one turn, or "undo that" alone are free.
- Not modeled: Focus/Do Not Disturb, Night Shift, low power, timers/alarms/reminders, a named song or playlist outside
  the 5-track library, the clipboard, window management, lock/sleep/restart, emptying the trash, firewall/FileVault,
  attachments, CC/BCC, forward, reply-all, scheduled texts, reactions, calls/FaceTime, editing contacts, texting a
  raw phone number when contacts exist, live data (weather, battery).

## Task-bug patterns (dev audit, 2026-12-07)

Every dev failure (rules and auto) was read and sorted into "VoxOS wrong" and "task wrong". 11 of the 564 dev tasks
were wrong (10 fixed, 1 dropped; the dev half now has 563). Look for these when writing new tasks:

- **Order-dependent references.** "open the second one" after a search: the answer depends on the order the results
  are listed in (alphabetical) versus the order of the setup. Name files so both orders agree
  (big-ref-find-open-second).
- **A reply regex that is too narrow.** "Sorry, switch tab failed: no open tab matches 'youtube'" says it plainly;
  refusal/failure regexes must cover "failed", "no open ...", "sorry" (big-rec-tab-missing).
- **Strict thresholds one step off.** "turn it down" + "more" from 60 gives 40 with steps of 10; `lt 40` demanded
  bigger steps than the request implies (big-ref-quieter-more).
- **Effects the sim can't record.** run_shell with a cwd leaves only the command in shell_history, so a check on the
  folder name in the command rejects the request done right (big-dis-term-website-gst, big-ref-copy-same).
- **One accepted form of an equivalent command.** `python --version`, `python3 -V` answer "which python version" as
  well as `python3 --version` (big-chain-python-version-note).
- **Requests the sim can't model.** A delayed notification ("in 5") passes as well when shown at once: no timers
  (big-simple-notify-standup, dropped).
- **Checks that settle a pending user decision.** A check that assumes "go to X" reuses the current tab decides that
  question; accept both until it is decided (big-dis-back-page).
- **"write" versus "send".** "write an email to X that Y" never says send, and another task in the same file
  (big-ref-conv-email) sends only on "send it"; a written, unsent email is accepted beside a sent one
  (big-msg-mail-leo-slides, big-dis-mail-landlord).
- **Ambiguous corrections with one accepted outcome.** "... and open keynote... actually just open the slides folder"
  can take back the last request or all of them; both readings are accepted (big-chain-presentation).

Left as they are, for a user decision (they fail by VoxOS's current rules, which may be what the user wants): emails
replied to without "send" are written but not sent (big-ui-mail-reply-bob, big-ui-mail-reply-alice,
big-chain-reply-alice, big-msg-reply-bob-asr, big-dis-mail-reply-bob, big-msg-mail-deny-reply-bob and others expect a
reply to be sent), and first-person object pronouns kept as said ("tell grandma I love her" sends "I love her";
big-msg-grandma-love, big-msg-mom-call-tonight expect "you").
