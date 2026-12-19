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
  including data/benchmark_val2_retired.jsonl, blind4 and blind5, plus 2 synthetic variants of each; temperature 0 first, then up to 2
  samples at 0.7 for a task that failed. A run's calls are kept only when the whole task passes; the target is the
  plan the planner returned (VoxOS's own repairs folded in), re-rendered into the compact input (same user message,
  without the k=3 examples block). Replans after a failed step are kept (recovery); replans that repeat a step
  that already ran are dropped. Nothing under ~/.voxos/locked is ever read (val3 and the big locked set stay unseen).

Split: by task family (shared checks / words / first plan), never across train and valid; families holding a hard
task go to valid at 25% (others 10%), so the valid split has hard cases. An input that is in train too never counts
in valid. Exact duplicates are dropped.

**blind5 and blind6 are held out (D96, D100).** data/benchmark_blind5.jsonl and data/benchmark_blind6.jsonl (the
safety / injection blind set, worker 55) are the blind dev sets, so every family holding one of their tasks is valid
(`build_sft.py --valid-only`, default `benchmark_blind5,benchmark_blind6`, whatever the family's size): no task of
theirs, none of its synthetic variants or compositions, none of the 7B teacher's runs on it, and no task of another
set that shares its checks, words or first plan is in train (`stats.json` `build.valid_only`, `examples_in_train`
is 0). A model trained on this data has never seen them, so its blind5 / blind6 scores (`scripts/model_gate.py` runs
both, D97 / D100; or `./voxos bench --planner auto --file data/benchmark_blind6.jsonl` with the env below) measure how
it generalizes; every other dev set is in train and scores inflated. The build below predates blind6 (it was written
after it): blind6 is held out from the next rebuild on. When a newer blind set is written, add it to `VALID_ONLY` in
build_sft.py and rebuild.

Rebuild (on the Mac, the repo's venv):

    PYTHONPATH=src .venv/bin/python scripts/teach_sft.py select      # hard tasks (no model, ~2 min)
    PYTHONPATH=src .venv/bin/python scripts/teach_sft.py run         # the 7B on them (hours; resumable; ONE model job)
    PYTHONPATH=src .venv/bin/python scripts/build_sft.py --examples 3   # everything (no model, ~10 min)

**Rebuild whenever the planner prompt changes** (`stats.json` `system_prompt_sha256` for the compact prompt,
`default_system_prompt_sha256` for the long one): training has to see what inference sends.

At inference the fine-tuned model must get the same prompt:
`VOXOS_OLLAMA_MODEL=voxos-planner VOXOS_PROMPT=compact VOXOS_OLLAMA_FORMAT=schema-why VOXOS_PLAN_EXAMPLES=0`.
(A model trained on `long/` takes `VOXOS_PROMPT=default`; on `k3/`, also `VOXOS_PLAN_EXAMPLES=3`.)

2026-12-18 build (`stats.json`; HEAD after workers 47-51: rules fixes, agent/turn/ refactor, blind4 / blind5 added):

| | train | valid |
|---|---|---|
| examples (unique) | 8205 (7463; the 7B's repeated x3) | 1653 |
| teacher rules / plan_examples / replan "done" | 6377 / 354 / 361 | 1348 / 53 / 63 |
| teacher qwen2.5:7b (unique) | 371: 266 plans, 39 replans, 66 recoveries | 189: 137 plans, 17 replans, 35 recoveries |
| tasks / families | 6288 / 1493 | 1480 / 381 |
| tokens per example, compact (p50 / p95 / p99 / max) | 679 / 807 / 915 / 1482 | 665 / 798 / 874 / 1225 |
| tokens per example, long (p50 / max) | 3470 / 4273 | |
| tokens per epoch, compact / long | 5.7M / 28.6M | |

The compact system prompt is ~475 tokens (the default one ~3.3k); answers p50 34, max 276 tokens. 4014 dev tasks
from 63 files (blind4 and blind5 included). blind5: 242 of its tasks are in the data, all in valid (1048 valid
examples), plus 24 tasks of other sets said in the same words; `examples_in_train` 0.
The 7B teacher (scripts/teach_sft.py on HEAD, 2.9 h on this Mac): 834 hard tasks tried (278 dev tasks: 87 from
blind5, 61 val2_retired, 40 big_dev, 3 blind4, ...; 556 variants); 616 passed (215 dev tasks, 401 variants): 586 at
temperature 0, 12 at the first 0.7 sample, 18 at the second (pass rate 73.9%; dev tasks 77.3%). 59 dev tasks were
decided by the rules under auto with no model call (no model case: left out of the hard list), and 67 solved tasks
are now passed by the build's rules teacher (its plans are kept instead), so 549 teacher tasks feed the data; 35
replans that repeated a step already run were dropped. `valid_hard_tasks.jsonl`: 91 hard dev tasks (59 of them
blind5; 67 solved by the 7B on some sample). The 7B baseline on them (production config, auto, temperature 0):
60/91 (blind5 29/59, the others 31/32), turn latency mean 8.9 s / p95 32.7 s, 151 model calls (`baseline_7b_hard.json`).

Before (2026-12-14): train 7339 (6459 unique; 7B 440), valid 833 (7B 109), 40 hard valid tasks (7B 33/40).

## Training on the Windows PC (RTX 3070 8 GB, 32 GB RAM)

Nothing of this runs on the Mac. Times and VRAM below are estimates for this data (8.2k train examples of ~700
tokens with the compact prompt, ~5.7M tokens per epoch; the old long-prompt data was ~22M). The first 20 logged
steps give the real speed: `s/it` x steps per epoch (= examples / 16 = ~513).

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
    data/sft/train.jsonl           -> C:\voxos-train\data\sft\train.jsonl      (~22 MB)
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
| Qwen2.5-1.5B-Instruct | Unsloth | ~4-5 GB | ~50-65 min | 2 epochs (~1.7-2.2 h) |
| Qwen2.5-1.5B-Instruct | TRL + PEFT | ~6-7 GB | ~1.7-2.2 h | only if Unsloth won't install |
| Qwen2.5-3B-Instruct | Unsloth | ~6-7 GB (close other GPU apps) | ~1.7-2.2 h | 2 epochs (~3.5-4.5 h) |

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

    # the real test of the model's job: the candidate vs the 7B baseline on the 91 hard valid tasks (the rules can't
    # pass them; 59 are blind5, never trained on), both as VoxOS's planner in auto mode on SimBackend: executed-pass rate and latency. The baseline's
    # results are in data/sft/baseline_7b_hard.json (reused; delete it to run the 7B again)
    PYTHONPATH=src .venv/bin/python scripts/eval_sft.py --model voxos-planner --compare --json runs/compare.json
    # exact-plan and executed-pass rates on the whole valid split (the compact prompt: the default --prompt)
    PYTHONPATH=src .venv/bin/python scripts/eval_sft.py --model voxos-planner --json runs/sft_eval.json
    # VoxOS's normal bench path with the new model (no code change)
    VOXOS_OLLAMA_MODEL=voxos-planner VOXOS_PROMPT=compact VOXOS_PLAN_EXAMPLES=0 VOXOS_OLLAMA_FORMAT=schema-why \
        ./voxos bench --planner auto --file data/sft/valid_hard_tasks.jsonl --no-write

`eval_sft.py --api openai --endpoint http://<pc>:8080 --model x --compare` evaluates a model served by llama.cpp's
`llama-server` (or vLLM / LM Studio) on the PC without copying it back (the baseline still runs, or is read, on
the Mac). The benchmark dev sets other than blind5 are in the training data, so their scores will be inflated;
blind5 isn't (D96), and the locked val3 run by the supervisor stays the real test.

### 6. Go live only through the gate (D92)

The candidate becomes VoxOS's planner only if no gate set drops below the 7B's stored scores (`model_gate.py
--baseline-only` stored them in ~/.voxos/planner.json; blind5 is one of the sets, D97). It pins the model by digest;
`./voxos model rollback` undoes it. Only when no other model job is running on the Mac (about an hour):

    PYTHONPATH=src .venv/bin/python scripts/model_gate.py --candidate voxos-planner --prompt compact \
        --format schema-why --examples 0            # add --promote to pin it if it passes
