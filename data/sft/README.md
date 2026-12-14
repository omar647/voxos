# Fine-tuning data for VoxOS's planner (data/sft)

Goal: a small model (Qwen2.5-1.5B-Instruct first, 3B-Instruct second) that writes the same plan JSON as the
qwen2.5:7b planner, faster. These files train it: they hold no model output, only plans that passed the bench.

## What is here

| file | what | in git |
|---|---|---|
| `train.jsonl`, `valid.jsonl` | `{"messages": [system, user, assistant]}` per line: HF / TRL / Unsloth / mlx-lm chat format | no (built, ~90 MB) |
| `train_meta.jsonl`, `valid_meta.jsonl` | line by line: task, family, source, teacher, call (plan / replan), turn, tags, tools | no |
| `k3/` | the same examples with VoxOS's 3 retrieved examples in the prompt (`VOXOS_PLAN_EXAMPLES=3`) | no |
| `valid_tasks.jsonl` | the valid split's tasks in benchmark format (setup + checks), for executed-pass eval | yes |
| `stats.json` | counts by source / teacher / tool / tag, token-length percentiles (Qwen2.5 tokenizer), system prompt hash | yes |

Build them on the Mac (needs the repo's venv: the router is an MLX model; no LLM is called, ~7 minutes):

    PYTHONPATH=src .venv/bin/python scripts/build_sft.py --examples 3

Each example is one call of the real `OllamaPlanner` (agent/ollama.py) inside the agent loop on SimBackend: the
messages are what VoxOS sends at inference (system prompt with the tool catalogue and output format, context with
the conversation so far, the router's hints; for a replan the steps run and their outputs). The answer is a plan in
the `schema-why` format (`{"actions": [{"tool", "args"}], "done"}`, no per-step "why"). A task's examples are kept
only if the whole task passes its bench checks with those plans executed. **Rebuild whenever the planner prompt
changes** (`stats.json` `system_prompt_sha256`): training has to see what inference sends.

At inference the fine-tuned model must get the same prompt: `VOXOS_OLLAMA_FORMAT=schema-why VOXOS_PLAN_EXAMPLES=0`
(or `=3` with a model trained on `k3/`).

## Training on the Windows PC (RTX 3070 8 GB, 32 GB RAM)

Nothing of this runs on the Mac. Times and VRAM below are estimates for this data (about 6k train examples of
~3.5k tokens each, ~22M tokens per epoch; almost all of it the fixed 3.1k-token system prompt). The first 20 logged
steps give the real speed: `s/it` x steps per epoch (= examples / 16).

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
    data/sft/train.jsonl           -> C:\voxos-train\data\sft\train.jsonl
    data/sft/valid.jsonl           -> C:\voxos-train\data\sft\valid.jsonl
    data/sft/stats.json            -> C:\voxos-train\data\sft\stats.json

### 3. Train

The base models download from Hugging Face on first use (1.5B ~3 GB, 3B ~6 GB; no login needed). Qwen2.5-1.5B is
Apache-2.0; Qwen2.5-3B is under the Qwen Research licence (non-commercial).

    $env:PYTHONUTF8 = "1"
    python train_sft.py --data data\sft --out runs\qwen15                     # 1.5B, 2 epochs
    python train_sft.py --data data\sft --out runs\qwen15 --resume            # after a stop / crash / reboot
    python train_sft.py --data data\sft --out runs\qwen3b --model 3b --epochs 1   # second option

Defaults: QLoRA (4-bit NF4 base), LoRA r=16, alpha=32 on q/k/v/o/gate/up/down, lr 2e-4 cosine, warmup 3%,
batch 1 x 16 gradient accumulation, max length 4096 (longest example 3.9k tokens), bf16, gradient checkpointing,
loss on the plan only, a checkpoint every 100 steps (3 kept), eval loss on 300 valid examples every 200 steps.
`--max-train 3000` trains on a random half to halve the time.

| model | backend | VRAM (est.) | time per epoch on the 3070 (est.) | recommended |
|---|---|---|---|---|
| Qwen2.5-1.5B-Instruct | Unsloth | ~4-5 GB | ~3-4 h | 2 epochs (~7 h, overnight) |
| Qwen2.5-1.5B-Instruct | TRL + PEFT | ~7-7.5 GB (tight) | ~6-8 h | only if Unsloth won't install |
| Qwen2.5-3B-Instruct | Unsloth | ~6.5-7.5 GB (close other GPU apps) | ~7-9 h | 1 epoch |

If it runs out of memory: close browsers / games using the GPU, then `--max-len 3968`, then `--rank 8`.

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

    # exact-plan and executed-pass rates on the valid split
    PYTHONPATH=src .venv/bin/python scripts/eval_sft.py --model voxos-planner --json runs/sft_eval.json
    # the 7B baseline on the same split (same flags; it gets k=3 examples at inference)
    PYTHONPATH=src .venv/bin/python scripts/eval_sft.py --model qwen2.5:7b --examples 3 --split data/sft/k3/valid.jsonl
    # VoxOS's normal bench path with the new model (no code change)
    VOXOS_OLLAMA_MODEL=voxos-planner VOXOS_PLAN_EXAMPLES=0 VOXOS_OLLAMA_FORMAT=schema-why \
        ./voxos bench --planner auto --file data/sft/valid_tasks.jsonl --no-write

`eval_sft.py --api openai --endpoint http://<pc>:8080 --model x` evaluates a model served by llama.cpp's
`llama-server` (or vLLM / LM Studio) on the PC without copying it back. The benchmark dev sets are in the training
data, so dev bench scores will be inflated: the real test is the locked val3 run by the supervisor.
