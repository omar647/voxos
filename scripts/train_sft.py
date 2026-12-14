"""QLoRA fine-tune of a small Qwen2.5 Instruct model on data/sft (VoxOS's planner), then GGUF + an Ollama Modelfile.

Runs on the training PC (an NVIDIA GPU with CUDA; written for an RTX 3070 8 GB), NOT on the Mac. Setup and the full
walk-through: data/sft/README.md. Self-contained: needs only this file and data/sft/{train,valid}.jsonl.

    python train_sft.py --data data/sft --out runs/qwen15                       # Qwen2.5-1.5B-Instruct (default)
    python train_sft.py --data data/sft --out runs/qwen3b --model 3b            # Qwen2.5-3B-Instruct
    python train_sft.py --data data/sft --out runs/qwen15 --resume              # go on from the last checkpoint
    python train_sft.py --out runs/qwen15 --export-only --llama-cpp C:/src/llama.cpp   # GGUF from the saved adapter

Backends: Unsloth (default when installed: fastest, least VRAM, needed for 3B on 8 GB) or plain TRL + PEFT +
bitsandbytes (--backend trl). Both: 4-bit NF4 base, LoRA on all attention and MLP projections, bf16 (fp16 when the GPU
has no bf16), gradient checkpointing, batch 4 x 4 gradient accumulation, loss on the assistant answer only,
checkpoints every --save-steps (the last --keep kept), --resume picks the newest.

Export: the adapter is merged into the 16-bit base and saved (out/merged), then converted with llama.cpp's
convert_hf_to_gguf.py (pure Python: no compiler) to out/gguf/voxos-planner-<type>.gguf (q8_0 default, or f16 / bf16),
and out/gguf/Modelfile is written. q4_K_M: let Ollama quantize from the f16 file (`ollama create -q q4_K_M`), or pass
--gguf-via unsloth (Unsloth builds llama.cpp itself; on Windows that needs CMake and the VS C++ build tools).
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import subprocess
import sys
from pathlib import Path

MODELS = {"1.5b": ("unsloth/Qwen2.5-1.5B-Instruct", "Qwen/Qwen2.5-1.5B-Instruct"),
          "3b": ("unsloth/Qwen2.5-3B-Instruct", "Qwen/Qwen2.5-3B-Instruct"),
          "0.5b": ("unsloth/Qwen2.5-0.5B-Instruct", "Qwen/Qwen2.5-0.5B-Instruct")}
MAX_LEN = 2048       # data/sft (compact prompt): longest example ~1.5k tokens (stats.json); data/sft/long needs 4096
TARGETS = ["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"]
RESPONSE_PART = "<|im_start|>assistant\n"
INSTRUCTION_PART = "<|im_start|>user\n"

# Qwen's ChatML for Ollama (what the HF chat template renders for system / user / assistant turns)
MODELFILE = '''FROM ./{gguf}
TEMPLATE """{{{{- range .Messages }}}}<|im_start|>{{{{ .Role }}}}
{{{{ .Content }}}}<|im_end|>
{{{{ end }}}}<|im_start|>assistant
"""
PARAMETER stop "<|im_end|>"
PARAMETER stop "<|endoftext|>"
PARAMETER temperature 0
PARAMETER num_ctx 8192
'''


def read_jsonl(path: Path, limit: int = 0, seed: int = 13) -> list[dict]:
    """The examples; with a limit, a seeded random sample (the file is in task order, so its head is one source)."""
    rows = [json.loads(x) for x in Path(path).read_text(encoding="utf-8").splitlines() if x.strip()]
    for r in rows:
        roles = [m["role"] for m in r["messages"]]
        if not roles or roles[-1] != "assistant":
            raise ValueError(f"{path}: an example must end with the assistant's answer")
    if limit and limit < len(rows):
        import random
        rows = random.Random(seed).sample(rows, limit)
    return rows


def as_prompt_completion(rows: list[dict]) -> list[dict]:
    """TRL's prompt / completion form: the loss is on the completion (the plan) only."""
    return [{"prompt": r["messages"][:-1], "completion": r["messages"][-1:]} for r in rows]


def last_checkpoint(out: Path) -> str | None:
    cks = sorted(glob.glob(str(out / "checkpoints" / "checkpoint-*")), key=lambda p: int(p.rsplit("-", 1)[-1]))
    return cks[-1] if cks else None


def full_precision(name: str) -> str:
    """The 16-bit HF weights for a base the adapter names (Unsloth records its pre-quantized '...-bnb-4bit' copy)."""
    low = name.lower()
    if low.startswith("unsloth/") or "bnb-4bit" in low:
        for size in ("0.5b", "1.5b", "3b"):
            if f"-{size}-" in low.replace("qwen2.5-", "-") + "-":
                return MODELS[size][1]
    return name


def write_modelfile(gguf: Path) -> Path:
    mf = gguf.parent / "Modelfile"
    mf.write_text(MODELFILE.format(gguf=gguf.name), encoding="utf-8")
    return mf


def _bf16() -> bool:
    import torch
    return torch.cuda.is_available() and torch.cuda.is_bf16_supported()


def _sft_config(a, out: Path, **extra):
    import inspect

    from trl import SFTConfig
    bf16 = _bf16()
    kw = dict(output_dir=str(out / "checkpoints"), per_device_train_batch_size=a.batch,
              per_device_eval_batch_size=a.batch,
              gradient_accumulation_steps=a.grad_accum, num_train_epochs=a.epochs, learning_rate=a.lr,
              lr_scheduler_type="cosine", warmup_ratio=0.03, weight_decay=0.0, logging_steps=10,
              save_strategy="steps", save_steps=a.save_steps, save_total_limit=a.keep,
              eval_strategy="steps" if a.eval_steps else "no", eval_steps=a.eval_steps or None,
              bf16=bf16, fp16=not bf16, optim="adamw_8bit", seed=a.seed, report_to="none",
              gradient_checkpointing=True, dataloader_num_workers=0)   # workers 0: Windows spawns processes
    kw.update(extra)
    if "completion_only_loss" in extra and "completion_only_loss" not in inspect.signature(SFTConfig.__init__).parameters:
        print("WARNING: this TRL has no completion_only_loss: the loss covers the prompt too. Install a newer trl "
              "(pip install -U trl) or use the Unsloth backend.")
    # the max length argument was renamed in TRL (max_seq_length -> max_length)
    names = inspect.signature(SFTConfig.__init__).parameters
    kw["max_length" if "max_length" in names else "max_seq_length"] = a.max_len
    return SFTConfig(**{k: v for k, v in kw.items() if k in names})


def train_unsloth(a, out: Path, train_rows: list[dict], valid_rows: list[dict]):
    from unsloth import FastLanguageModel   # import first: it patches transformers / trl
    from unsloth.chat_templates import train_on_responses_only
    from datasets import Dataset
    from trl import SFTTrainer

    model, tok = FastLanguageModel.from_pretrained(model_name=a.base, max_seq_length=a.max_len, load_in_4bit=True,
                                                   dtype=None)
    model = FastLanguageModel.get_peft_model(model, r=a.rank, lora_alpha=a.alpha, lora_dropout=0.0,
                                             target_modules=TARGETS, bias="none",
                                             use_gradient_checkpointing="unsloth", random_state=a.seed)

    def render(rows):
        return Dataset.from_list([{"text": tok.apply_chat_template(r["messages"], tokenize=False)} for r in rows])
    cfg = _sft_config(a, out, dataset_text_field="text", packing=False)
    import inspect
    tk = "processing_class" if "processing_class" in inspect.signature(SFTTrainer.__init__).parameters else "tokenizer"
    trainer = SFTTrainer(model=model, train_dataset=render(train_rows),
                         eval_dataset=render(valid_rows) if valid_rows and a.eval_steps else None,
                         args=cfg, **{tk: tok})
    trainer = train_on_responses_only(trainer, instruction_part=INSTRUCTION_PART, response_part=RESPONSE_PART)
    return model, tok, trainer


def train_trl(a, out: Path, train_rows: list[dict], valid_rows: list[dict]):
    import torch
    from datasets import Dataset
    from peft import LoraConfig, prepare_model_for_kbit_training
    from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig
    from trl import SFTTrainer

    dtype = torch.bfloat16 if _bf16() else torch.float16
    q = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_use_double_quant=True,
                           bnb_4bit_compute_dtype=dtype)
    tok = AutoTokenizer.from_pretrained(a.base)
    model = AutoModelForCausalLM.from_pretrained(a.base, quantization_config=q, torch_dtype=dtype,
                                                 device_map={"": 0}, attn_implementation="sdpa")
    model = prepare_model_for_kbit_training(model, use_gradient_checkpointing=True)
    lora = LoraConfig(r=a.rank, lora_alpha=a.alpha, lora_dropout=0.05, target_modules=TARGETS, bias="none",
                      task_type="CAUSAL_LM")
    cfg = _sft_config(a, out, completion_only_loss=True, packing=False,
                      gradient_checkpointing_kwargs={"use_reentrant": False})
    import inspect
    tk = "processing_class" if "processing_class" in inspect.signature(SFTTrainer.__init__).parameters else "tokenizer"
    trainer = SFTTrainer(model=model, train_dataset=Dataset.from_list(as_prompt_completion(train_rows)),
                         eval_dataset=Dataset.from_list(as_prompt_completion(valid_rows))
                         if valid_rows and a.eval_steps else None,
                         args=cfg, peft_config=lora, **{tk: tok})
    return model, tok, trainer


def export(a, out: Path) -> None:
    """Merge the adapter into the 16-bit base, then GGUF + Modelfile."""
    adapter = out / "adapter"
    merged = out / "merged"
    gdir = out / "gguf"
    gdir.mkdir(parents=True, exist_ok=True)
    if a.gguf_via == "unsloth":
        from unsloth import FastLanguageModel
        model, tok = FastLanguageModel.from_pretrained(model_name=str(adapter), max_seq_length=a.max_len,
                                                       load_in_4bit=False)
        model.save_pretrained_gguf(str(gdir / "voxos-planner"), tok, quantization_method=a.quant)
        found = sorted(gdir.rglob("*.gguf"))
        if found:
            print(f"GGUF: {found[-1]}\nModelfile: {write_modelfile(found[-1])}")
        return
    if not (merged / "config.json").exists():
        import torch
        from peft import PeftModel
        from transformers import AutoModelForCausalLM, AutoTokenizer
        base_name = json.loads((adapter / "adapter_config.json").read_text())["base_model_name_or_path"]
        base_name = full_precision(base_name)
        base = AutoModelForCausalLM.from_pretrained(base_name, torch_dtype=torch.float16, device_map={"": "cpu"})
        model = PeftModel.from_pretrained(base, str(adapter)).merge_and_unload()
        model.save_pretrained(str(merged), safe_serialization=True)
        AutoTokenizer.from_pretrained(str(adapter)).save_pretrained(str(merged))
        print(f"merged model: {merged}")
    if not a.llama_cpp:
        print("no --llama-cpp given: GGUF not made. Clone https://github.com/ggml-org/llama.cpp, "
              "`pip install -r llama.cpp/requirements/requirements-convert_hf_to_gguf.txt`, then run --export-only "
              "--llama-cpp <that folder>.")
        return
    outtype = a.quant if a.quant in ("q8_0", "f16", "bf16") else "f16"
    gguf = gdir / f"voxos-planner-{outtype}.gguf"
    conv = Path(a.llama_cpp) / "convert_hf_to_gguf.py"
    subprocess.run([sys.executable, str(conv), str(merged), "--outfile", str(gguf), "--outtype", outtype], check=True)
    print(f"GGUF: {gguf}\nModelfile: {write_modelfile(gguf)}")
    if a.quant not in ("q8_0", "f16", "bf16"):
        print(f"for {a.quant}: `ollama create voxos-planner -q {a.quant} -f Modelfile` quantizes the f16 file")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--data", type=Path, default=Path("data/sft"))
    ap.add_argument("--out", type=Path, default=Path("runs/voxos-planner"))
    ap.add_argument("--model", default="1.5b", help="1.5b | 3b | 0.5b, or any HF model id")
    ap.add_argument("--backend", choices=("auto", "unsloth", "trl"), default="auto")
    ap.add_argument("--max-len", type=int, default=MAX_LEN,
                    help="tokens per example (data/sft/stats.json: the compact prompt's longest example fits; "
                         "4096 for data/sft/long)")
    ap.add_argument("--rank", type=int, default=16)
    ap.add_argument("--alpha", type=int, default=32)
    ap.add_argument("--epochs", type=float, default=2.0)
    ap.add_argument("--lr", type=float, default=2e-4)
    ap.add_argument("--batch", type=int, default=4,
                    help="examples per step on the GPU (short compact-prompt examples: 4 fits 8 GB for 1.5B; "
                         "2 for 3B, 1 for data/sft/long)")
    ap.add_argument("--grad-accum", type=int, default=4, help="steps per update (effective batch: batch x this)")
    ap.add_argument("--save-steps", type=int, default=100)
    ap.add_argument("--keep", type=int, default=3, help="checkpoints kept")
    ap.add_argument("--eval-steps", type=int, default=200, help="0: no eval loss during training")
    ap.add_argument("--max-train", type=int, default=0, help="use only the first N train examples (0: all)")
    ap.add_argument("--max-valid", type=int, default=300, help="valid examples for the eval loss")
    ap.add_argument("--seed", type=int, default=13)
    ap.add_argument("--resume", action="store_true", help="continue from the newest checkpoint in --out")
    ap.add_argument("--export-only", action="store_true", help="skip training: merge + GGUF from --out/adapter")
    ap.add_argument("--no-export", action="store_true")
    ap.add_argument("--quant", default="q8_0", help="q8_0 | f16 | bf16 (convert_hf_to_gguf.py), or q4_k_m (via "
                                                     "Ollama -q from f16, or --gguf-via unsloth)")
    ap.add_argument("--gguf-via", choices=("llama-cpp", "unsloth"), default="llama-cpp")
    ap.add_argument("--llama-cpp", default=os.environ.get("LLAMA_CPP_DIR", ""),
                    help="a llama.cpp checkout (for convert_hf_to_gguf.py); env LLAMA_CPP_DIR")
    a = ap.parse_args(argv)
    a.out.mkdir(parents=True, exist_ok=True)
    unsloth_id, hf_id = MODELS.get(a.model.lower(), (a.model, a.model))
    backend = a.backend
    if backend == "auto":
        try:
            import unsloth  # noqa: F401
            backend = "unsloth"
        except Exception:
            backend = "trl"
    a.base = unsloth_id if backend == "unsloth" else hf_id

    if not a.export_only:
        train_rows = read_jsonl(a.data / "train.jsonl", a.max_train, a.seed)
        valid_rows = read_jsonl(a.data / "valid.jsonl", a.max_valid, a.seed)
        print(f"{backend}: {a.base}, {len(train_rows)} train / {len(valid_rows)} valid examples, max_len {a.max_len}, "
              f"LoRA r{a.rank}, {a.epochs} epochs, batch {a.batch} x {a.grad_accum}")
        fn = train_unsloth if backend == "unsloth" else train_trl
        model, tok, trainer = fn(a, a.out, train_rows, valid_rows)
        resume = last_checkpoint(a.out) if a.resume else None
        if a.resume and resume is None:
            print("no checkpoint yet: starting from the beginning")
        trainer.train(resume_from_checkpoint=resume)
        trainer.model.save_pretrained(str(a.out / "adapter"))
        tok.save_pretrained(str(a.out / "adapter"))
        (a.out / "train_args.json").write_text(json.dumps({k: str(v) for k, v in vars(a).items()}, indent=1))
        print(f"adapter: {a.out / 'adapter'}")
        del model, trainer
    if not a.no_export:
        export(a, a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
