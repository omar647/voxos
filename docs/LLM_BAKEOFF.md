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
