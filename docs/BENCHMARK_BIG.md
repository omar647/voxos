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
