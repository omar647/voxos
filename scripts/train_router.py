#!/usr/bin/env python
"""Train the VoxOS router from scratch (MLX) and save it to models/router/.

    .venv/bin/python scripts/train_router.py                       # full run (~40k synthetic utterances)
    .venv/bin/python scripts/train_router.py --extra logs/sessions/*.jsonl   # mix in distilled session logs
    .venv/bin/python scripts/train_router.py --n-train 2000 --epochs 2 --out /tmp/router   # smoke test
"""

from __future__ import annotations

import argparse
import glob
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from voxos.nlu.train import TrainConfig, train  # noqa: E402


def main(argv=None) -> int:
    d = TrainConfig()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=d.out_dir)
    ap.add_argument("--n-train", type=int, default=d.n_train)
    ap.add_argument("--n-dev", type=int, default=d.n_dev)
    ap.add_argument("--n-gen", type=int, default=d.n_gen)
    ap.add_argument("--epochs", type=int, default=d.epochs)
    ap.add_argument("--batch-size", type=int, default=d.batch_size)
    ap.add_argument("--lr", type=float, default=d.lr)
    ap.add_argument("--dims", type=int, default=d.dims)
    ap.add_argument("--layers", type=int, default=d.layers)
    ap.add_argument("--heads", type=int, default=d.heads)
    ap.add_argument("--mlp-dims", type=int, default=d.mlp_dims)
    ap.add_argument("--seed", type=int, default=d.seed)
    ap.add_argument("--patience", type=int, default=d.patience)
    ap.add_argument("--extra", nargs="*", default=[], help="session-log JSONL files (globs ok) to distill and mix in")
    ap.add_argument("--extra-repeat", type=int, default=d.extra_repeat)
    ap.add_argument("--no-write-data", action="store_true", help="do not rewrite data/nlu_dev.jsonl, nlu_gen.jsonl")
    ap.add_argument("--report-only", action="store_true", help="re-score the model in --out, no training")
    a = ap.parse_args(argv)
    if a.report_only:
        from voxos.nlu.train import report
        report(a.out)
        return 0
    extra = sorted({p for pat in a.extra for p in (glob.glob(pat) or [pat]) if Path(p).exists()})
    cfg = TrainConfig(out_dir=a.out, n_train=a.n_train, n_dev=a.n_dev, n_gen=a.n_gen, epochs=a.epochs,
                      batch_size=a.batch_size, lr=a.lr, dims=a.dims, layers=a.layers, heads=a.heads,
                      mlp_dims=a.mlp_dims, seed=a.seed, patience=a.patience, extra=extra,
                      extra_repeat=a.extra_repeat, write_data=not a.no_write_data)
    res = train(cfg)
    print(json.dumps({"params": res["params"], "train_secs": res["train_secs"], "out": cfg.out_dir}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
