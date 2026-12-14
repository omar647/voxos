# Fine-tuning data for VoxOS's planner (data/sft)

Goal: a small model (Qwen2.5-1.5B-Instruct first, 3B-Instruct second) that writes the same plan JSON as the
qwen2.5:7b planner, faster. These files train it: they hold no model output, only plans that passed the bench.

## What is here

| file | what | in git |
|---|---|---|
| `train.jsonl`, `valid.jsonl` | `{"messages": [system, user, assistant]}` per line (HF / TRL / Unsloth / mlx-lm chat format), **compact prompt** (`VOXOS_PROMPT=compact`): the main variant | no (built) |
| `train_meta.jsonl`, `valid_meta.jsonl` | line by line: task, family, source, teacher, call (plan / replan), turn, tags, tools, hard, recovery | no |
| `long/` | the same examples with the default long prompt (k=0), what the 7B gets minus its examples | no |
| `k3/` | the default prompt with VoxOS's 3 retrieved examples (`VOXOS_PLAN_EXAMPLES=3`; `--examples 3`) | no |
| `teacher/hard_tasks.jsonl` | the dev tasks (and synthetic variants) the rules / plan_examples teacher can't pass | yes |
| `teacher/runs.jsonl` | the 7B teacher's runs on them, one line per sample, with every planner call of a passing run | no |
| `valid_tasks.jsonl` | the valid split's tasks in benchmark format (setup + checks), for executed-pass eval | yes |
| `valid_hard_tasks.jsonl` | the valid split's hard dev tasks (solved by the 7B or not): `eval_sft.py --compare` | yes |
| `baseline_7b_hard.json` | the 7B baseline (production config) on `valid_hard_tasks.jsonl`, reused by `--compare` | yes |
| `stats.json` | counts by source / teacher / call / tool / tag, hard examples, token percentiles (Qwen2.5 tokenizer), prompt hashes | yes |

Each example is one call of the real `OllamaPlanner` (agent/ollama.py) inside the agent loop on SimBackend: the
messages are what VoxOS sends at inference (system prompt, then the context with the conversation so far, the
request and the router's hints; for a replan the steps run and their outputs). The answer is a plan in the
`schema-why` format (`{"actions": [{"tool", "args"}], "done"}`, no per-step "why"). A task's examples are kept only
if the whole task passes its bench checks with those plans executed.

Teachers (`stats.json` `by_teacher`):
- `rules` / `plan_examples` / `replan_done`: RulePlanner's plan, or the stored plan of a passed 7B run
  (data/plan_examples.jsonl), answered through the planner's real prompt (scripts/build_sft.py, no model, ~7 min);
- `qwen2.5:7b`: the hard cases. scripts/teach_sft.py runs VoxOS's production planner (qwen2.5:7b, `schema` output,
  k=3 examples, the default prompt, auto mode) on the dev tasks the rules can't pass, all data/benchmark_*.jsonl
  including data/benchmark_val2_retired.jsonl, plus 2 synthetic variants of each; temperature 0 first, then up to 2
  samples at 0.7 for a task that failed. A run's calls are kept only when the whole task passes; the target is the
  plan the planner returned (VoxOS's own repairs folded in), re-rendered into the compact input (same user message,
  without the k=3 examples block). Replans after a failed step are kept (recovery); replans that repeat a step
  that already ran are dropped. Nothing under ~/.voxos/locked is ever read (val3 and the big locked set stay unseen).

Split: by task family (shared checks / words / first plan), never across train and valid; families holding a hard
task go to valid at 15% (others 10%), so the valid split has hard cases. An input that is in train too never counts
in valid. Exact duplicates are dropped.

Rebuild (on the Mac, the repo's venv):

    PYTHONPATH=src .venv/bin/python scripts/teach_sft.py select      # hard tasks (no model, ~2 min)
    PYTHONPATH=src .venv/bin/python scripts/teach_sft.py run         # the 7B on them (hours; resumable; ONE model job)
    PYTHONPATH=src .venv/bin/python scripts/build_sft.py --examples 3   # everything (no model, ~10 min)

**Rebuild whenever the planner prompt changes** (`stats.json` `system_prompt_sha256` for the compact prompt,
`default_system_prompt_sha256` for the long one): training has to see what inference sends.

At inference the fine-tuned model must get the same prompt:
`VOXOS_OLLAMA_MODEL=voxos-planner VOXOS_PROMPT=compact VOXOS_OLLAMA_FORMAT=schema-why VOXOS_PLAN_EXAMPLES=0`.
(A model trained on `long/` takes `VOXOS_PROMPT=default`; on `k3/`, also `VOXOS_PLAN_EXAMPLES=3`.)

2026-12-14 build (`stats.json`):

| | train | valid |
|---|---|---|
| examples (unique) | 7339 (6459; the 7B's repeated x3) | 833 |
| teacher rules / plan_examples / replan "done" | 5370 / 372 / 277 | 624 / 52 / 48 |
| teacher qwen2.5:7b (unique) | 440: 308 plans, 55 replans, 77 recoveries | 109: 81 plans, 12 replans, 16 recoveries |
| tasks / families | 5429 / 1140 | 718 / 162 |
| tokens per example, compact (p50 / p95 / p99 / max) | 686 / 823 / 1020 / 1482 | 675 / 821 / 1034 / 1364 |
| tokens per example, long (p50 / max) | 3477 / 4273 | 3466 / 4155 |
| tokens per epoch, compact / long | 5.1M / 25.6M | |

The compact system prompt is ~475 tokens (the default one ~3.3k); answers p50 34, max 260 tokens.
The 7B teacher (scripts/teach_sft.py, 2.5 h on this Mac): 780 hard tasks tried (260 dev tasks, 520 variants);
540 passed (182 dev tasks, 358 variants): 511 at temperature 0, 20 at the first 0.7 sample, 9 at the second. Of the
dev tasks, 56 were decided by the rules under auto with no model call (no model case: left out of the hard list);
43 replans that repeated a step already run were dropped. `valid_hard_tasks.jsonl`: 40 hard dev tasks (34 solved by
the 7B on some sample). The 7B baseline on them (production config, auto, temperature 0): 33/40, turn latency mean 6.7 s / p95 26.9 s, 62 model calls (`baseline_7b_hard.json`).

## Training on the Windows PC (RTX 3070 8 GB, 32 GB RAM)

Nothing of this runs on the Mac. Times and VRAM below are estimates for this data (7.3k train examples of ~700
tokens with the compact prompt, ~5.1M tokens per epoch; the old long-prompt data was ~22M). The first 20 logged
steps give the real speed: `s/it` x steps per epoch (= examples / 16 = ~460).

### 1. One-time setup (PowerShell)

1. NVIDIA driver: a current Game Ready / Studio driver. Check: `nvidia-smi` shows the 3070 and "CUDA Version: 12.x".
2. Python 3.11 from python.org (tick "Add python.exe to PATH"). Also the Microsoft Visual C++ Redistributable (x64)
   and Git for Windows.
3. A folder and a virtual environment:

       mkdir C:\voxos-train; cd C:\voxos-train
       py -3.11 -m venv .venv
       .\.venv\Scripts\Activate.ps1          # if blocked: Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
       python -m pip install --upgrade pip

4. PyTorch with CUDA (pick the cu12x wheel that pytorch.org lists for your driver; cu124 works on any 12.4+ driver):

       pip install torch --index-url https://download.pytorch.org/whl/cu124
       python -c "import torch; print(torch.cuda.is_available(), torch.cuda.get_device_name(0), torch.cuda.is_bf16_supported())"

   Expect `True NVIDIA GeForce RTX 3070 True` (Ampere has bf16).
5. Training packages. Unsloth (recommended: about half the VRAM and twice the speed of plain TRL; needed for 3B):

       pip install unsloth triton-windows
       python -c "import unsloth"            # must import without errors

   Fallback (no Unsloth): `pip install transformers peft trl datasets accelerate bitsandbytes` and add
   `--backend trl` to the commands below (1.5B only on 8 GB).
6. For the GGUF export: `git clone https://github.com/ggml-org/llama.cpp C:\src\llama.cpp` and
   `pip install gguf sentencepiece protobuf safetensors`. Don't `pip install -r` llama.cpp's requirements file into
   this venv: it can replace the CUDA torch with a CPU one.

### 2. Copy the data over

From the Mac, copy into `C:\voxos-train` (USB stick, network share or `scp`):

    scripts/train_sft.py           -> C:\voxos-train\train_sft.py
    data/sft/train.jsonl           -> C:\voxos-train\data\sft\train.jsonl      (~16 MB)
    data/sft/valid.jsonl           -> C:\voxos-train\data\sft\valid.jsonl
    data/sft/stats.json            -> C:\voxos-train\data\sft\stats.json

### 3. Train

The base models download from Hugging Face on first use (1.5B ~3 GB, 3B ~6 GB; no login needed). Qwen2.5-1.5B is
Apache-2.0; Qwen2.5-3B is under the Qwen Research licence (non-commercial).

    $env:PYTHONUTF8 = "1"
    python train_sft.py --data data\sft --out runs\qwen15                     # 1.5B, 2 epochs
    python train_sft.py --data data\sft --out runs\qwen15 --resume            # after a stop / crash / reboot
    python train_sft.py --data data\sft --out runs\qwen3b --model 3b --epochs 2 --batch 2 --grad-accum 8   # second option

Defaults: QLoRA (4-bit NF4 base), LoRA r=16, alpha=32 on q/k/v/o/gate/up/down, lr 2e-4 cosine, warmup 3%,
batch 4 x 4 gradient accumulation (effective 16), max length 2048 (longest example 1.5k tokens), bf16, gradient
checkpointing, loss on the plan only, a checkpoint every 100 steps (3 kept), eval loss on 300 valid examples every
200 steps. The long-prompt data (`data\sft\long`) needs `--max-len 4096 --batch 1 --grad-accum 16` and ~5x the time.

| model | backend | VRAM (est.) | time per epoch on the 3070 (est.) | recommended |
|---|---|---|---|---|
| Qwen2.5-1.5B-Instruct | Unsloth | ~4-5 GB | ~45-60 min | 2 epochs (~1.5-2 h) |
| Qwen2.5-1.5B-Instruct | TRL + PEFT | ~6-7 GB | ~1.5-2 h | only if Unsloth won't install |
| Qwen2.5-3B-Instruct | Unsloth | ~6-7 GB (close other GPU apps) | ~1.5-2 h | 2 epochs (~3-4 h) |

(Scaled from the long-prompt estimate, 3-4 h for 22M tokens, by tokens per epoch; batch 4 should only help.)
If it runs out of memory: close browsers / games using the GPU, then `--batch 2 --grad-accum 8`, then `--batch 1
--grad-accum 16`, then `--rank 8`.

### 4. Export and bring it back

Training ends by merging the adapter into the 16-bit base and converting it (q8_0 by default):

    python train_sft.py --out runs\qwen15 --export-only --llama-cpp C:\src\llama.cpp            # q8_0 (~1.6 GB for 1.5B)
    python train_sft.py --out runs\qwen15 --export-only --llama-cpp C:\src\llama.cpp --quant f16   # for q4_K_M below

(Pass `--llama-cpp` on the training command too and the export happens right after training; or set
`$env:LLAMA_CPP_DIR`.) Copy `runs\qwen15\gguf\` (the .gguf and the `Modelfile`) to the Mac, then there:

    cd <that folder>
    ollama create voxos-planner -f Modelfile                  # q8_0 as is
    ollama create voxos-planner -q q4_K_M -f Modelfile        # from the f16 file: Ollama quantizes to q4_K_M

Only when no other model job is running on the Mac (memory).

### 5. Evaluate on the Mac

Only when no other model job is running on the Mac.

    # the real test of the model's job: the candidate vs the 7B baseline on the 40 hard valid tasks (the rules can't
    # pass them), both as VoxOS's planner in auto mode on SimBackend: executed-pass rate and latency. The baseline's
    # results are in data/sft/baseline_7b_hard.json (reused; delete it to run the 7B again)
    PYTHONPATH=src .venv/bin/python scripts/eval_sft.py --model voxos-planner --compare --json runs/compare.json
    # exact-plan and executed-pass rates on the whole valid split (the compact prompt: the default --prompt)
    PYTHONPATH=src .venv/bin/python scripts/eval_sft.py --model voxos-planner --json runs/sft_eval.json
    # VoxOS's normal bench path with the new model (no code change)
    VOXOS_OLLAMA_MODEL=voxos-planner VOXOS_PROMPT=compact VOXOS_PLAN_EXAMPLES=0 VOXOS_OLLAMA_FORMAT=schema-why \
        ./voxos bench --planner auto --file data/sft/valid_hard_tasks.jsonl --no-write

`eval_sft.py --api openai --endpoint http://<pc>:8080 --model x --compare` evaluates a model served by llama.cpp's
`llama-server` (or vLLM / LM Studio) on the PC without copying it back (the baseline still runs, or is read, on
the Mac). The benchmark dev sets are in the training data, so dev bench scores will be inflated: the real test is
the locked val3 run by the supervisor.
