# VoxOS benchmarks: what has been measured, how, and what has not

An outside reviewer asked for *independent real-world macOS task results, including end-to-end latency
distributions*. This page separates three kinds of numbers, because they mean very different things:

1. **Simulated task success** (SimBackend): tasks run through the real agent (router, rule planner, LLM planner,
   ToolRegistry, SafetyPolicy) against an in-memory Mac, judged by predicates on its final state. Reproducible and
   cheap, but the "Mac" is a model of one.
2. **Simulated latency**: the agent's own time on those tasks. On SimBackend an action takes microseconds, so this is
   planning and model time only; it says nothing about how long AppleScript, the Accessibility API or a real app
   takes.
3. **Real-Mac results**: the same pipeline driving the owner's actual Mac through MacBackend, checked by reading the
   machine's state back. **None have been published yet**; the kit to produce them is `scripts/real_mac_bench.py`
   and the section at the end says exactly how to run it.

Nothing on this page was produced by running anything on a real Mac.

## 1. Simulated task success

| Set | Tasks | Result | Planner | Notes |
|---|---:|---|---|---|
| val3 (hidden) | 400 | **352 / 400 (88.0%)** | auto | Locked set; scored only by the owner with `scripts/score_locked.py`, aggregate reported here. Nobody working on the agent reads its tasks. |
| benchmark_big, hidden half | 565 | **477 / 565 (84.4%)** | auto | Locked half of the blind-written big set (docs/BENCHMARK_BIG.md), scored on an **earlier commit**; not re-scored for this page. |
| benchmark_blind4 (dev) | 469 | 421 / 469 (89.8%) at first sight; **469 / 469** now | auto | Written blind (authors never read the agent code), then **used as a dev set**: its failures were fixed as general behaviours (worker 47, docs/BACKLOG.md). Today's 469/469 is therefore a training-set number, not a generalization estimate. The 421 is the first-sight score. |

Placeholders the owner fills from his own locked scoring runs (aggregates only; the task files stay locked):

| Hidden set | Commit | Planner | Passed | Date |
|---|---|---|---:|---|
| val3 (hidden, 400 tasks) | _owner_ | auto | 352/400 | _owner_ |
| benchmark_big hidden half (565) | _earlier commit, owner_ | auto | 477/565 | _owner_ |

Caveats that apply to every row:
- SimBackend is deterministic and forgiving in ways a Mac is not: no permission dialogs, no slow app launches, no
  focus stolen by a notification, pages that load instantly, Accessibility trees that are always complete.
- The checks judge the final state only (plus replies, confirmations asked, questions asked); a task can pass by an
  odd route.
- The LLM planner (Ollama `qwen2.5:7b`, temperature 0) still varies run to run by a few tasks on the hard sets
  (docs/RESULTS.md, `voxos bench --repeat`). Single runs are reported.

## 2. Simulated latency distribution

Run for this page (2026-12-18, commit `e1c9fc4`, this MacBook, Ollama `qwen2.5:7b` local, no Claude API key set so
`auto` = rules + Ollama):

    PYTHONPATH=src .venv/bin/python -m voxos.cli bench --planner auto --file data/benchmark_blind4.jsonl \
        --no-write --no-log --json /tmp/blind4_auto.json

469 tasks, 530 turns, 469 passed. 10 turns (1.9%) called the model (13 calls: 8 plans, 5 replans); every other turn
was planned by the rule planner.

| Per turn, ms | n | mean | p50 | p90 | p95 | p99 | max |
|---|---:|---:|---:|---:|---:|---:|---:|
| all turns | 530 | 379 | 5 | 1012 | 1025 | 6965 | 29314 |
| turns planned by rules (no model call) | 520 | 154 | 5 | 1007 | 1015 | 2022 | 2036 |
| turns with a model call | 10 | 12095 | 6965 | 24171 | 29314 | 29314 | 29314 |
| model time in those turns | 10 | 10997 | 6896 | 17454 | 29118 | 29118 | 29118 |
| routing (local router) | 530 | 2 | 0 | 3 | 8 | 20 | 28 |
| planning (incl. model) | 530 | 228 | 0 | 1 | 1 | 6919 | 29240 |
| actions (simulated) | 530 | 125 | 0 | 1002 | 1011 | 2010 | 2027 |

Histogram of all 530 turns (log-spaced bins):

```
        1 -         2 ms | #####################                    102
        2 -         6 ms | ######################################## 197
        6 -        13 ms | #######################                  113
       13 -        31 ms | ########                                 37
       31 -        73 ms | #                                        6
       73 -       171 ms |                                          0
      171 -       403 ms | #                                        2
      403 -       951 ms | #                                        2
      951 -      2240 ms | ############                             61
     2240 -      5279 ms | #                                        2
     5279 -     12440 ms | #                                        5
    12440 -     29314 ms | #                                        3
```

How to read it:
- The bump at 1-2 s is not compute: it is the `wait` step a plan puts after opening an app (System Settings, a
  browser), which the registry really sleeps even on SimBackend.
- The tail is the model. A turn that reaches Ollama costs 3.6-29 s here, versus single-digit milliseconds for a
  turn the rules plan. Which side a real request lands on is what decides the user's wait; on this dev set it is
  2% of turns, on the harder hidden sets it is more.
- No speech: these are typed turns. Speech-to-text latency on synthetic audio is in docs/VOICE_E2E.md.
- Percentiles are nearest-rank. `scripts/latency_report.py` gives the same breakdown for any `--json` report.

### The real-Mac kit, dry run (SimBackend)

The kit below, run without `--live` (SimBackend, same 60 tasks, planner auto, typed input):

    PYTHONPATH=src .venv/bin/python scripts/real_mac_bench.py --planner auto

58 of the 59 tasks that ran passed; 1 refused. `file-move` was **refused by the kit's runtime guard**: the model
planned `open_file` on `~/code/voxos/hello.txt`, outside the throwaway folder, and the guard cancelled the turn
before it ran. That is the guard doing its job on a real misplan, and it counts against VoxOS. `clip-file` ("copy the
contents of hello.txt in VoxOSBench to the clipboard") failed: the clipboard stayed empty. 4 of 60 turns called the
model.

| Per turn, ms | n | mean | p50 | p90 | p95 | p99 | max |
|---|---:|---:|---:|---:|---:|---:|---:|
| end to end | 60 | 633 | 5 | 1013 | 2953 | 16831 | 16831 |
| planning (incl. model) | 60 | 565 | 0 | 3 | 2944 | 16804 | 16804 |
| model calls | 60 | 561 | 0 | 0 | 2934 | 16760 | 16760 |
| actions (simulated) | 60 | 60 | 0 | 7 | 511 | 1012 | 1012 |

Same caveats as above. These tasks are easy and mostly rule-planned, so treat this as a check that the kit works,
not as a result. While the kit was being built, one check was made more lenient: the two "read the window" tasks
accept `look` (a screenshot read) as well as `read_ui`, because both read the screen. One earlier run had failed
`read-calculator` on that check alone.

## 3. Real-Mac results

**Status: not yet run.** The kit is ready; the owner runs it on his Mac and pastes the report below.

### What the kit does

`scripts/real_mac_bench.py` runs the 60 tasks in `data/real_mac_tasks.jsonl` through the real pipeline
(`voxos.cli.make_agent` with MacBackend): apps (open, quit, switch), system (volume, mute, dark/light mode,
brightness), browser (navigate, new tab, search, back, reload, close/switch tab, read the page), notes, files,
clipboard, window management and reading the screen. For every task it

1. reads the relevant real state (running apps, front app, volume, mute, appearance, brightness, clipboard text,
   every browser tab with its window id, notes titled `VoxOSBench...`, the files in `~/VoxOSBench`);
2. sets up what the task needs (opens an app, writes a file into `~/VoxOSBench`, makes a `VoxOSBench...` note,
   opens a tab in a scratch window);
3. sends the utterance (typed text by default; with `--audio` the words are spoken into a file with `say -o`,
   nothing plays, and transcribed by the configured speech model);
4. checks the outcome by reading the real state back with the backend's read methods;
5. puts everything back: closes tabs it opened, sends a navigated tab back, quits apps that were not open before
   the run, deletes its notes, empties `~/VoxOSBench`, restores clipboard text, volume, mute, appearance and
   brightness.

Per turn it records STT, routing, planning, model calls (count, time, prompt/eval/load split), actions, the agent's
total, its own verification time, and end to end (STT + the agent's handle() wall time). The report gives pass rate
per category and p50/p90/p95/p99 for every stage, a text histogram and an SVG histogram.

### Safety

- Dry run (SimBackend) is the default. A live run needs `--live --i-am-at-the-mac` **and** typing `yes` after the
  list of everything it will touch.
- The task file is checked before anything runs: no utterance may ask to send, text, email, post, buy, install,
  sudo, restart, or touch Wi-Fi/Bluetooth; prep steps may only write inside `~/VoxOSBench` and only make notes titled
  `VoxOSBench...`.
- Preflight: every task is first planned and run on SimBackend; a task whose plan breaks the allowlist is refused
  before the live run.
- Runtime guard in front of `ToolRegistry.execute`: every action the live agent tries is checked (only the
  benchmark's apps; quit only apps the run opened; keys and clicks only into an app the run opened or a browser tab
  that is not yours; shell commands only inside `~/VoxOSBench` or the clipboard; URLs only public http/https;
  notes only `VoxOSBench...`; no sending, mail, AppleScript, terminals, blind clicks, Spotlight over your files). A
  refusal cancels the turn and the task is reported as `refused`. A guarded backend proxy refuses `send_message`
  outright and checks shell, quit and URL calls again.
- Tasks that would need to quit an app you already had open are skipped; dark/light tasks are skipped when
  appearance is on Auto; the brightness task is skipped when the slider can't be read.
- Ctrl-C stops the turn and restores everything (a second Ctrl-C during the restore is ignored so it can finish).
- It refuses to start if `~/VoxOSBench` exists or if notes titled `VoxOSBench...` already exist.

Known limits: a non-text clipboard (an image, copied files) is not kept; deleted `VoxOSBench` notes go to Notes'
Recently Deleted; window-management tasks are checked by their steps only (the kit does not read window state);
learned skills (`~/.voxos/skills`) are not used, so results don't depend on what this Mac has learned.

### How to run it (owner, at the Mac)

1. Close anything you are typing in. Grant the Terminal you run from Accessibility and Automation access (the same
   as `voxos listen`); allow Notes, Safari, System Events and Finder when macOS asks. Make sure Ollama is running
   with `qwen2.5:7b`.
2. Try it on the simulator first (touches nothing):

       cd ~/Desktop/voxos
       PYTHONPATH=src .venv/bin/python scripts/real_mac_bench.py --planner auto

3. The live run, typed input, three passes for more latency samples (about 60 tasks x 3; roughly 15-30 minutes):

       PYTHONPATH=src .venv/bin/python scripts/real_mac_bench.py --live --i-am-at-the-mac --planner auto --repeat 3

   With speech (adds `say -o` synthesis and the speech model to every turn; STT time is reported separately and
   included in end to end):

       PYTHONPATH=src .venv/bin/python scripts/real_mac_bench.py --live --i-am-at-the-mac --planner auto --audio

   A single category while trying it out: `--categories apps` (or `--ids sys-volume-30 web-go-wikipedia`).
4. Read the list it prints, type `yes`, and keep hands off the keyboard and mouse. Ctrl-C at any time stops and
   restores.
5. The results are in `logs/real_mac_bench/<time>-live/`: `report.md`, `results.json`, `latency.svg`. Paste
   `report.md` (and the svg) below, with the commit, and note anything the kit's "Restore notes" list mentions.

### Results

_Paste `logs/real_mac_bench/<time>-live/report.md` here._

| Run | Commit | Input | Tasks ran | Passed | e2e p50 | p90 | p95 | p99 |
|---|---|---|---:|---:|---:|---:|---:|---:|
| _owner_ | | text | | | | | | |
| _owner_ | | audio | | | | | | |
