"""Automatic retraining of the local router from your own usage, with a promotion gate and rollback.

  logs/sessions/*.jsonl (labelled by learn/feedback.LabelledSessionLog)
     -> keep turns that worked (failures and "probable failures" are never trained on)
     -> split deterministically: 80% train, 20% your PERSONAL holdout (never trained on, ever)
     -> train a candidate from scratch (synthetic data + your examples) into models/router.candidate/
     -> GATE: the candidate replaces the live model only if it is at least as good everywhere:
          real-set full EM        >= live - 0.01
          real holdout full EM    >= live - 0.02
          wrong-execution rate    <= live + 0.01      (running the wrong command is the costly error)
          personal holdout full EM >= live            (it must be better or equal on how YOU talk)
     -> promote: the live model moves to models/router.versions/<timestamp>/ (last 5 kept), candidate goes live
     -> `voxos retrain --rollback` restores the previous version

Triggers: `voxos retrain` (manual), AutoRetrain (in-session, background thread, after `min_new` new examples), or a
nightly LaunchAgent written by `voxos retrain --install-schedule`.
"""

from __future__ import annotations

import datetime as _dt
import glob
import hashlib
import json
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

REPO = Path(__file__).resolve().parents[3]
GATE = {"real_full_em": -0.01, "real_holdout_full_em": -0.02, "wrong_exec": 0.01}
KEEP_VERSIONS = 5


def _key(utterance: str) -> str:
    return hashlib.sha1(" ".join(utterance.lower().split()).encode()).hexdigest()


def is_personal_holdout(utterance: str) -> bool:
    return int(_key(utterance)[:8], 16) % 5 == 0


def usable(rec: dict) -> bool:
    """A session record worth learning from."""
    if not rec.get("success") or not rec.get("utterance"):
        return False
    fb = rec.get("feedback")
    if fb is not None and float(fb.get("weight", 0)) <= 0:
        return False
    src = str(rec.get("plan_source", ""))
    # a turn the router already handled alone only counts when the user explicitly confirmed it worked;
    # otherwise the model would just be re-learning its own guesses
    if src == "rules" and (fb is None or fb.get("label") != "ok"):
        return False
    return True


@dataclass
class RetrainReport:
    trained: bool
    promoted: bool
    reason: str
    new_examples: int = 0
    live: dict = field(default_factory=dict)
    candidate: dict = field(default_factory=dict)
    seconds: float = 0.0


def _headline(metrics: dict) -> dict:
    def g(split, k):
        return float(metrics.get(split, {}).get("model", {}).get(k, 0.0))
    return {"real_full_em": g("real", "full_em"), "real_holdout_full_em": g("real_holdout", "full_em"),
            "wrong_exec": g("real", "wrong_exec_rate")}


_TRAIN_SNIPPET = """
import sys
from voxos.nlu.train import TrainConfig, train
out, extra = sys.argv[1], sys.argv[2]
train(TrainConfig(out_dir=out, extra=[extra] if extra else [], write_data=False, verbose=False))
"""


def default_trainer(out_dir: Path, extra_log: Path | None) -> dict:
    """Train in a child process. In-session retraining runs while you talk: inside the voice process, minutes of MLX
    training would hold the GIL and make the voice loop stutter, and MLX streams are per thread."""
    import os
    import subprocess
    import sys
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(filter(None, [str(REPO / "src"), os.environ.get("PYTHONPATH")])))
    proc = subprocess.run([sys.executable, "-c", _TRAIN_SNIPPET, str(out_dir), str(extra_log or "")], env=env,
                          capture_output=True, text=True, timeout=3600)
    if proc.returncode != 0:
        raise RuntimeError(f"training failed: {proc.stderr.strip()[-500:]}")
    return json.loads((out_dir / "metrics.json").read_text())


def default_personal_eval(model_dir: Path, examples: list) -> float | None:
    if not examples:
        return None
    from voxos.nlu.metrics import evaluate
    from voxos.nlu.router import LocalRouter
    r = LocalRouter(model_dir=str(model_dir), warmup=False)
    return float(evaluate([r.parse(e.text) for e in examples], examples)["full_em"])


class Retrainer:
    def __init__(self, model_dir: str | Path = REPO / "models" / "router", log_glob: str = str(REPO / "logs" /
                 "sessions" / "*.jsonl"), min_new: int = 50, trainer: Callable[[Path, Path | None], dict] = default_trainer,
                 personal_eval: Callable[[Path, list], float | None] = default_personal_eval,
                 distill: Callable[[list[dict]], list] | None = None, clock: Callable[[], float] = time.time):
        self.model_dir = Path(model_dir)
        self.candidate_dir = self.model_dir.with_name(self.model_dir.name + ".candidate")
        self.versions_dir = self.model_dir.with_name(self.model_dir.name + ".versions")
        self.state_path = self.model_dir.with_name(self.model_dir.name + ".state.json")
        self.log_glob, self.min_new = log_glob, min_new
        self.trainer, self.personal_eval, self.clock = trainer, personal_eval, clock
        if distill is None:
            from voxos.nlu.distill import distill_records
            distill = distill_records
        self.distill = distill
        self._lock = threading.Lock()

    # -- state ----------------------------------------------------------------------------------------------------
    def state(self) -> dict:
        try:
            return json.loads(self.state_path.read_text())
        except (OSError, ValueError):
            return {"trained_on": [], "history": []}

    def _save_state(self, st: dict) -> None:
        # atomic, readable by the user only (core/privacy.py): the history names what was trained on
        from voxos.core.privacy import write_private
        write_private(self.state_path, json.dumps(st, indent=1), private_folder=False)

    def records(self) -> list[dict]:
        out = []
        for p in sorted(glob.glob(self.log_glob)):
            for line in Path(p).read_text(encoding="utf-8").splitlines():
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict) and usable(rec):
                    out.append(rec)
        return out

    def split(self) -> tuple[list[dict], list[dict]]:
        """Deduplicated (by normalized utterance; the latest record wins) train / personal-holdout records."""
        latest: dict[str, dict] = {}
        for rec in self.records():
            latest[_key(rec["utterance"])] = rec
        train = [r for r in latest.values() if not is_personal_holdout(r["utterance"])]
        hold = [r for r in latest.values() if is_personal_holdout(r["utterance"])]
        return train, hold

    def pending(self) -> int:
        """Usable training examples not yet seen by any training run."""
        seen = set(self.state().get("trained_on", []))
        train, _ = self.split()
        exs = self.distill(train)
        return sum(1 for e in exs if _key(e.text) not in seen)

    # -- the cycle ------------------------------------------------------------------------------------------------
    def run(self, force: bool = False) -> RetrainReport:
        if not self._lock.acquire(blocking=False):
            return RetrainReport(False, False, "a retrain is already running")
        try:
            return self._run(force)
        finally:
            self._lock.release()

    def _run(self, force: bool) -> RetrainReport:
        t0 = self.clock()
        st = self.state()
        train_recs, hold_recs = self.split()
        train_ex = self.distill(train_recs)
        hold_ex = self.distill(hold_recs)
        seen = set(st.get("trained_on", []))
        new = [e for e in train_ex if _key(e.text) not in seen]
        if not force and len(new) < self.min_new:
            return RetrainReport(False, False, f"{len(new)} new examples; waiting for {self.min_new}", len(new))
        if not (self.model_dir / "metrics.json").exists():
            return RetrainReport(False, False, f"no live model in {self.model_dir}", len(new))

        if self.candidate_dir.exists():
            shutil.rmtree(self.candidate_dir)
        self.candidate_dir.mkdir(parents=True)
        extra = None
        if train_recs:
            extra = self.candidate_dir / "personal_train.jsonl"
            from voxos.core.privacy import write_private      # the user's own utterances: 0600
            write_private(extra, "".join(json.dumps(r, default=str) + "\n" for r in train_recs),
                          private_folder=False)
        cand_metrics = self.trainer(self.candidate_dir, extra)
        live_metrics = json.loads((self.model_dir / "metrics.json").read_text())
        live, cand = _headline(live_metrics), _headline(cand_metrics)
        live["personal_full_em"] = self.personal_eval(self.model_dir, hold_ex)
        cand["personal_full_em"] = self.personal_eval(self.candidate_dir, hold_ex)

        ok, why = self.gate(live, cand)
        report = RetrainReport(True, ok, why, len(new), live, cand, self.clock() - t0)
        st.setdefault("history", []).append({"at": _dt.datetime.fromtimestamp(self.clock()).isoformat(timespec="seconds"),
                                             "promoted": ok, "reason": why, "new_examples": len(new),
                                             "live": live, "candidate": cand})
        st["history"] = st["history"][-50:]
        if ok:
            self._promote()
            st["trained_on"] = sorted(seen | {_key(e.text) for e in train_ex})
        else:
            shutil.rmtree(self.candidate_dir, ignore_errors=True)
        self._save_state(st)
        return report

    @staticmethod
    def gate(live: dict, cand: dict) -> tuple[bool, str]:
        fails = []
        if cand["real_full_em"] < live["real_full_em"] + GATE["real_full_em"]:
            fails.append(f"real-set accuracy fell {live['real_full_em']:.3f} -> {cand['real_full_em']:.3f}")
        if cand["real_holdout_full_em"] < live["real_holdout_full_em"] + GATE["real_holdout_full_em"]:
            fails.append(f"holdout accuracy fell {live['real_holdout_full_em']:.3f} -> {cand['real_holdout_full_em']:.3f}")
        if cand["wrong_exec"] > live["wrong_exec"] + GATE["wrong_exec"]:
            fails.append(f"wrong-command rate rose {live['wrong_exec']:.3f} -> {cand['wrong_exec']:.3f}")
        lp, cp = live.get("personal_full_em"), cand.get("personal_full_em")
        if lp is not None and cp is not None and cp < lp:
            fails.append(f"worse on your own phrasing {lp:.3f} -> {cp:.3f}")
        if fails:
            return False, "kept the current model: " + "; ".join(fails)
        gain = "" if lp is None or cp is None else f" (your phrasing {lp:.3f} -> {cp:.3f})"
        return True, "promoted the new model" + gain

    def _promote(self) -> None:
        self.versions_dir.mkdir(parents=True, exist_ok=True)
        stamp = _dt.datetime.fromtimestamp(self.clock()).strftime("%Y%m%d-%H%M%S")
        dest = self.versions_dir / stamp
        n = 1
        while dest.exists():
            dest = self.versions_dir / f"{stamp}-{n}"
            n += 1
        shutil.move(str(self.model_dir), str(dest))
        shutil.move(str(self.candidate_dir), str(self.model_dir))
        for old in self.versions()[:-KEEP_VERSIONS]:
            shutil.rmtree(old, ignore_errors=True)

    def versions(self) -> list[Path]:
        if not self.versions_dir.exists():
            return []
        return sorted(p for p in self.versions_dir.iterdir() if p.is_dir())

    def rollback(self) -> Path | None:
        """Restore the most recent previous version; the current one is discarded. Returns the restored path."""
        vs = self.versions()
        if not vs:
            return None
        prev = vs[-1]
        trash = self.model_dir.with_name(self.model_dir.name + ".rolledback")
        if trash.exists():
            shutil.rmtree(trash)
        if self.model_dir.exists():
            shutil.move(str(self.model_dir), str(trash))
        shutil.move(str(prev), str(self.model_dir))
        st = self.state()
        st.setdefault("history", []).append({"at": _dt.datetime.fromtimestamp(self.clock()).isoformat(timespec="seconds"),
                                             "rollback_to": prev.name})
        self._save_state(st)
        return self.model_dir


class AutoRetrain:
    """In-session trigger: after each turn, if enough new examples have built up, retrain in a background thread
    and hot-swap the router when (and only when) the candidate passes the gate."""

    def __init__(self, retrainer: Retrainer, on_promote: Callable[[], None] | None = None,
                 check_every: int = 10, notify: Callable[[str], None] | None = None):
        self.r, self.on_promote, self.check_every, self.notify = retrainer, on_promote, check_every, notify
        self._turns = 0
        self.thread: threading.Thread | None = None
        self.last: RetrainReport | None = None

    def after_turn(self, *_):
        self._turns += 1
        if self._turns % self.check_every or (self.thread and self.thread.is_alive()):
            return
        try:
            if self.r.pending() < self.r.min_new:
                return
        except Exception:
            return
        self.thread = threading.Thread(target=self._go, name="voxos-retrain", daemon=True)
        self.thread.start()

    def _go(self):
        try:
            self.last = rep = self.r.run()
        except Exception as e:  # training must never take the assistant down
            if self.notify:
                self.notify(f"retraining failed: {e}")
            return
        if rep.promoted and self.on_promote:
            self.on_promote()
        if rep.trained and self.notify:
            self.notify(rep.reason)


LAUNCH_AGENT = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.voxos.retrain</string>
  <key>ProgramArguments</key><array><string>{python}</string><string>-m</string><string>voxos.cli</string>
    <string>retrain</string></array>
  <key>WorkingDirectory</key><string>{repo}</string>
  <key>EnvironmentVariables</key><dict><key>PYTHONPATH</key><string>{repo}/src</string></dict>
  <key>StartCalendarInterval</key><dict><key>Hour</key><integer>{hour}</integer><key>Minute</key><integer>0</integer></dict>
  <key>LowPriorityIO</key><true/><key>Nice</key><integer>10</integer>
  <key>StandardOutPath</key><string>{repo}/logs/retrain.log</string>
  <key>StandardErrorPath</key><string>{repo}/logs/retrain.log</string>
</dict></plist>
"""


def launch_agent_plist(python: str, repo: str | Path = REPO, hour: int = 3) -> str:
    return LAUNCH_AGENT.format(python=python, repo=str(repo), hour=int(hour))
