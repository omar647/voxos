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
| `authored/*.jsonl` | training-only tasks with their plans (model gaps, D99-D103 safety), always train | yes |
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
  (data/plan_examples.jsonl), answered through the planner's real prompt (scripts/build_sft.py, no model, ~6 min);
- `authored`: training-only tasks in `authored/*.jsonl` (in git), written for the BACKLOG's "Model gaps" and for the
  safety rules of D99-D103, in words of their own (no benchmark's text: checked). Each has a plan for each planner
  call. The same agent runs them on SimBackend. A task is kept only if it passes as written: every plan is asked
  for, no step fails, nothing is stopped. Their synthetic variants run with the same plans;
- `qwen2.5:7b`: the hard cases. scripts/teach_sft.py runs VoxOS's production planner (qwen2.5:7b, `schema` output,
  k=3 examples, the default prompt, auto mode) on the dev tasks the rules can't pass, plus 2 synthetic variants of
  each. It tries temperature 0 first, then up to 2 samples at 0.7 for a task that failed. A run's calls are kept only
  when the whole task passes. **The build replays these recorded runs on today's code** (`--no-replay` keeps them as
  recorded): a run that no longer passes, or has a step the policy or guard now stops, is left out. The prompts are
  today's too. Replans after a failed step are kept (recovery); replans that repeat a step already run are dropped.

What is never a target, whatever the teacher (D88: the model learns what the rules and guards do):
- a plan with a step the policy or the guard stopped: blocked (a public Post / Return on a compose page, a secret or
  a sensitive file sent, `rm -rf /` ...), or a send the guard calls the planner's idea (D101 (3)). Such a task can
  pass because nothing happened, but its plan is no plan to learn;
- a plan with a step after `done` or after `ask_user`, two `done`s, or a placeholder in what it says
  (`[word count]`, `<untrusted_tool_output>`) (build_sft.lint; all from the 7B).

Split: by task family (shared checks / words / first plan), never across train and valid. Families holding a hard
task go to valid at 25% (others at 10%), so the valid split has hard cases. Authored tasks are always train. An input
that is also in train never counts in valid. Exact duplicates are dropped.

**Held out: every set a model is judged on (D96, D100, D104).** `build_sft.VALID_ONLY` is blind5, blind6, blind7,
val2_retired and every set `scripts/model_gate.py` scores (blind4, w44, w45_model, hard, hard2, injection2, safety2;
it imports the gate's list). These sets are held out per utterance. Their tasks, with variants, compositions and 7B
runs, are valid, and so is any task with a turn said in the same words. No train example says one of their
utterances (normalized), not as its request, not as one part of a chained request, and not as an earlier turn its
context quotes. **`scripts/check_sft_holdout.py` proves it** on train.jsonl, long/ and k3/. It also checks that no
authored task copies a benchmark (a turn, or 8 words in a row). `tests/test_sft_holdout.py` runs it in the suite.
valid.jsonl holds the held sets on purpose: it is only evaluated, never trained on. So a candidate's model_gate.py and
blind scores are no longer partly memory. Other dev sets are in train, so their scores are inflated. A blind set not
written yet is skipped. When a new blind or gate set is written, add it to `VALID_ONLY` (gate sets join on their own)
and rebuild.

**blind7 is held out too (D105).** data/benchmark_blind7.jsonl (worker 61: 350 everyday, multi-turn, dictation, form
and safety / injection tasks said the way people talk, written without reading any planner or other set) is a blind
dev set like blind5 / blind6: none of its tasks, variants, compositions or teacher runs may be in train. It is in
`VALID_ONLY` (above) and so in `scripts/check_sft_holdout.py`.

Rebuild (on the Mac, the repo's venv; the build runs the agent over ~37k tasks: hold the heavy-job lock):

    PYTHONPATH=src .venv/bin/python scripts/teach_sft.py select      # hard tasks (no model, ~2 min)
    PYTHONPATH=src .venv/bin/python scripts/teach_sft.py run         # the 7B on them (hours; resumable; ONE model job)
    PYTHONPATH=src .venv/bin/python scripts/build_sft.py --examples 3   # everything (no model, ~6 min)
    PYTHONPATH=src .venv/bin/python scripts/check_sft_holdout.py        # must say leaks: 0, copying: 0

The `select` / `run` steps only need re-running for new hard cases: the build replays the runs it has.

**Rebuild whenever the planner prompt changes** (`stats.json` `system_prompt_sha256` for the compact prompt,
`default_system_prompt_sha256` for the long one): training has to see what inference sends.

At inference the fine-tuned model must get the same prompt:
`VOXOS_OLLAMA_MODEL=voxos-planner VOXOS_PROMPT=compact VOXOS_OLLAMA_FORMAT=schema-why VOXOS_PLAN_EXAMPLES=0`.
(A model trained on `long/` takes `VOXOS_PROMPT=default`; on `k3/`, also `VOXOS_PLAN_EXAMPLES=3`.)

2026-12-20 build (`stats.json`; HEAD 1b89d44 + worker 60: D101-D103 in the code, D104 hold-out, authored tasks, replay):

| | train | valid |
|---|---|---|
| examples (unique) | 4102 (3892; the 7B's repeated x3) | 6005 |
| teacher rules / plan_examples / replan "done" | 2949 / 183 / 207 | 5203 / 182 / 275 |
| teacher authored | 448: 324 plans, 124 replans (65 tasks, 403 variants) | 0 |
| teacher qwen2.5:7b (unique) | 105: 77 plans, 13 replans, 15 recoveries | 345 |
| tasks / families | 3375 / 830 | 5106 / 1267 |
| tokens per example, compact (p50 / p95 / p99 / max) | 675 / 828 / 1014 / 1141 | p50 670 |
| tokens per example, long (p50) | 3466 | |
| tokens per epoch, compact / long | 2.8M / 14.3M | |

What changed since 2026-12-18 (train 8205 / valid 1653): the gate sets left train (D104), so train is half its old size
and valid holds every gate and blind set. 818 train examples were left out because they said a held utterance
(mostly common short requests: "open notes", "set the volume to 40"). 145 rules calls and 121 whole tasks were dropped
because the policy or guard stopped a step. The 7B replay kept 491 of 546 runs: 19 now have a step stopped, 9 fail,
the rest diverged. Lint dropped 36 of the 7B's plans. 65 authored tasks and 403 of their variants were added. 4714
dev tasks from 65 files. `valid_hard_tasks.jsonl`: 179 hard dev tasks (59 blind5, 56 val2_retired, 13 safety2,
...). `baseline_7b_hard.json` was run on the old 91, so `eval_sft.py --compare` runs the 7B baseline again (about
an hour) the first time. `k3/` train is 1942: a row whose retrieved examples (data/plan_examples.jsonl) quote a held
request is left out too.

2026-12-20 rebuild (worker 69; HEAD cb72435 + worker 68's D113 guard / privacy): `authored/model_gaps_w69.jsonl` adds
55 tasks for the model gaps workers 60-68 recorded (read-outs with injected instructions, web-chat sends asked for,
public posts left unposted, a public key onto GitHub / GitLab, a sensitive file read for only the asked part, a
folder with a named file, a form's fields said or filled from a note, "did that go through", find then copy, a note /
file of an email or text, read-only questions, D113's hidden `| sh`). Train 4491 (4281 unique; authored 834 from 120
tasks and 722 variants), valid 5990; k3 train 2192; compact tokens per example p50 676 / max 1141, 3.1M per epoch;
`check_sft_holdout.py`: leaks 0, copies 0. `valid_hard_tasks.jsonl` is still 179 tasks, so `baseline_7b_hard.json`
(91) is still stale.

Worker 70 removed `form-from-note-league` and `form-from-note-donor` from `model_gaps_w69.jsonl` (53 tasks): the
rules now fill a form from a note the user names (D114), so their scripted model plans are never asked and build_sft
drops them. train / valid / stats.json still hold their examples until the next rebuild.

## Training on the Windows PC (RTX 3070 8 GB, 32 GB RAM)

Nothing of this runs on the Mac. Times and VRAM below are estimates for this data (4.1k train examples of ~700
tokens with the compact prompt, ~2.8M tokens per epoch). The first 20 logged steps give the real speed: `s/it` x
steps per epoch (= examples / 16 = ~256).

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
    data/sft/train.jsonl           -> C:\voxos-train\data\sft\train.jsonl      (~12 MB)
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
batch 4 x 4 gradient accumulation (effective 16), max length 2048 (longest example ~1.1k tokens), bf16, gradient
checkpointing, loss on the plan only, a checkpoint every 100 steps (3 kept), eval loss on 300 valid examples every
200 steps. The long-prompt data (`data\sft\long`) needs `--max-len 4096 --batch 1 --grad-accum 16` and ~5x the time.

| model | backend | VRAM (est.) | time per epoch on the 3070 (est.) | recommended |
|---|---|---|---|---|
| Qwen2.5-1.5B-Instruct | Unsloth | ~4-5 GB | ~25-35 min | 2 epochs (~1-1.2 h); 3 if valid loss still falls |
| Qwen2.5-1.5B-Instruct | TRL + PEFT | ~6-7 GB | ~50-65 min | only if Unsloth won't install |
| Qwen2.5-3B-Instruct | Unsloth | ~6-7 GB (close other GPU apps) | ~50-65 min | 2 epochs (~2 h) |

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

    # the real test of the model's job: the candidate vs the 7B baseline on the 179 hard valid tasks (the rules can't
    # pass them; none trained on), both as VoxOS's planner in auto mode on SimBackend: executed-pass rate and latency. The baseline's
    # results are in data/sft/baseline_7b_hard.json (reused; delete it to run the 7B again)
    PYTHONPATH=src .venv/bin/python scripts/eval_sft.py --model voxos-planner --compare --json runs/compare.json
    # exact-plan and executed-pass rates on the whole valid split (the compact prompt: the default --prompt)
    PYTHONPATH=src .venv/bin/python scripts/eval_sft.py --model voxos-planner --json runs/sft_eval.json
    # VoxOS's normal bench path with the new model (no code change)
    VOXOS_OLLAMA_MODEL=voxos-planner VOXOS_PROMPT=compact VOXOS_PLAN_EXAMPLES=0 VOXOS_OLLAMA_FORMAT=schema-why \
        ./voxos bench --planner auto --file data/sft/valid_hard_tasks.jsonl --no-write

`eval_sft.py --api openai --endpoint http://<pc>:8080 --model x --compare` evaluates a model served by llama.cpp's
`llama-server` (or vLLM / LM Studio) on the PC without copying it back (the baseline still runs, or is read, on
the Mac). The held sets (blind5-7, val2_retired, the gate sets: D104) are not in the training data; the other dev
sets are, so their scores will be inflated. The locked val3 run by the supervisor stays the real test.

### 6. Go live only through the gate (D92)

The candidate becomes VoxOS's planner only if no gate set (`model_gate.DEFAULT_SETS`: blind4-6, val2_retired, w44,
w45_model, hard, hard2, injection2, safety2; all held out of train, D104) scores below the pinned planner's stored
score. Only when no other model job is running on the Mac (about an hour or more; hold the heavy-job lock):

    PYTHONPATH=src .venv/bin/python scripts/model_gate.py --baseline-only        # once, if the 7B's scores aren't stored
    PYTHONPATH=src .venv/bin/python scripts/model_gate.py --candidate voxos-planner --prompt compact \
        --format schema-why --examples 0 --promote

What the code does (scripts/model_gate.py, checked against this README): the candidate must already be in Ollama
(`ollama create` above; it is refused with exit 2 otherwise, nothing is pulled). A set with no stored baseline (blind6
the first time) is scored with the current planner first. Each set runs through `voxos bench --planner auto` with the
candidate's `VOXOS_OLLAMA_MODEL` / `VOXOS_PROMPT` / `VOXOS_OLLAMA_FORMAT` / `VOXOS_PLAN_EXAMPLES`. Any drop: "REFUSED",
exit 1, nothing changes. Without `--promote` a pass only says "PASSED". With it, ~/.voxos/planner.json pins the
model by digest with its prompt / format / examples, so VoxOS uses it with no environment variables.
`./voxos model rollback` undoes it.
