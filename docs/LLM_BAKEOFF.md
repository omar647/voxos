# Local planner bake-off (16 GB M5)

The LLM forced to plan every task (`--planner ollama`) on the 61 benchmark tasks that need reasoning (chain,
reference, recovery, ui). Run on 2026-12-05 with the speech models also loaded, as in a live session.

| Model | Size | Passed | Mean latency | p95 | chain | reference | recovery | ui |
|---|---|---|---|---|---|---|---|---|
| **qwen2.5:7b (default)** | 4.7 GB | **84%** | **3.3 s** | 7.4 s | 73% | 88% | 100% | 89% |
| qwen3:8b (thinking off) | 5.2 GB | 72% | 8.1 s | 31 s | 69% | 81% | 70% | 67% |
| qwen2.5:14b | 9.0 GB | 74% | 16.2 s | 41 s | 85% | 69% | 70% | 56% |

On 16 GB the 14B model, next to VoxOS's speech models, pushes memory into swap. The full run took 2.8 hours,
against 4.5 minutes for the 7B, and many turns hit the 25 s planner timeout. It planned multi-step chains best
(85%) but lost elsewhere. qwen3:8b was slower and less accurate in this JSON tool-planning format. The 7B stays the
default. A larger local model needs 32 GB or more; for planning quality on this Mac, set ANTHROPIC_API_KEY to use
Claude. Reproduce: `VOXOS_OLLAMA_MODEL=<model> ./voxos bench --planner ollama --tags chain reference recovery ui`.

Update 2026-12-06: after plan coverage against the router's clauses, terminal commands run in the terminal,
references resolved in the context, refused guessed click paths and a 45 s timeout, qwen2.5:7b passes 61/61 on the
same tasks (chain 26/26, reference 16/16, recovery 10/10, ui 9/9; mean 6.1 s, p95 14.7 s per turn). Before:
52/61 on 2026-12-06 (chain 20/26).

## Judging a change (bench --repeat)

The planner runs at temperature 0 with seed 0. One run can still differ from another when a planning call times
out under memory pressure, so judge LLM changes on per-task pass counts, not one total:

    ./voxos bench --planner ollama --file data/benchmark_hard.jsonl --repeat 3 --no-write --json before.json
    # ... the change ...
    ./voxos bench --planner ollama --file data/benchmark_hard.jsonl --repeat 3 --no-write --baseline before.json

`--repeat N` reports the passes per run and the tasks passed every run / never / in some runs; `--baseline`
lists the tasks whose pass rate moved. With seed 0 the hard set at fc95e31 passed 34, 34, 34 (the same five tasks
failed in every run), so the earlier ~3-task spread came from timeouts, not sampling. After the clarify fixes (2209491, da108f5):
37/39 in 2 of 2 runs, then 39/39; `--baseline` named the five tasks that moved, and nothing else.

Update 2026-12-07: the 61 LLM-only tasks at 09d3570 were 59/61 (chain-flagship: a planning timeout under memory
pressure; ref-close-it: close_tab for "close it" after "open safari"); at 024860f 61/61 (mean 4.8 s, p95 13.6 s
per turn).

Update 2026-12-07 (hard set 2): the second hard set (data/benchmark_hard2.jsonl, 41 tasks) went from 24/41 to
39/41 in 2 of 2 runs at c425b72 (all turns median 2.9 s, p95 25.6 s; 1.8 model calls per LLM turn). The hard set
there was 38/39 (the one failure was a 47 s Ollama timeout under memory pressure, with no plan returned; 39/39 at
6db8d4c, p95 17.6 s). The 61 LLM-only tasks were 61/61 at 926a895 (mean 4.5 s, p95 13.4 s).

Update 2026-12-07 (at 72df18d -> after the missing-part re-ask and the "which one?" question): the 61 LLM-only
tasks 61/61 -> 61/61 (all turns median 2.6 -> 2.8 s, p95 10.6 -> 7.8 s), the hard set 39/39 -> 39/39 (median
2.4 -> 2.5 s, p95 12.5 -> 18.4 s: one single-call turn took 14 s instead of 7 under load), hard set 2 40/41 -> 41/41
(median 2.8 -> 2.9 s, p95 27.2 -> 12.9 s). A missing clause is now asked for on its own (output tokens of those
re-asks 471 -> 267 on the 61 set, 445 -> 295 on the hard set); "show that file in a terminal" passes at 72df18d.


Update 2026-12-07 (at 3bd76e9, after the show_email tool and the notes / emails "which one?"): the 61 LLM-only
tasks 61/61 (qwen2.5:7b; mean 3.9 s per turn, p95 9.5 s).
