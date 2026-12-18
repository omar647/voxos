"""Auto-retraining: only successes are trained on, the personal holdout is never trained on, a worse candidate is
never promoted, promotion keeps versions, rollback restores. Training itself is faked (the real one is the slow
test in test_nlu_*); one slow test here runs the real cycle end to end."""

import json

import pytest

from voxos.learn.retrain import (AutoRetrain, Retrainer, is_personal_holdout, launch_agent_plist, usable)

LIVE = {"real": {"model": {"full_em": 0.95, "wrong_exec_rate": 0.01}},
        "real_holdout": {"model": {"full_em": 0.90, "wrong_exec_rate": 0.02}}}


def rec(u, src="ollama", ok=True, label="probable_ok", weight=0.5, app="Spotify"):
    return {"utterance": u, "plan_source": src, "actions": [{"tool": "open_app", "args": {"name": app}}],
            "success": ok, "latency_ms": 1.0, "feedback": {"label": label, "weight": weight, "reason": ""}}


def write_logs(d, recs):
    d.mkdir(parents=True, exist_ok=True)
    (d / "2026-12-04.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recs))


def model(d, metrics=LIVE, tag="live"):
    d.mkdir(parents=True, exist_ok=True)
    (d / "metrics.json").write_text(json.dumps(metrics))
    (d / "weights.safetensors").write_text(tag)


def make(tmp_path, cand=LIVE, personal=(0.8, 0.9), min_new=3):
    model(tmp_path / "models" / "router")
    calls = {"train": [], "eval": []}

    def trainer(out, extra):
        calls["train"].append(extra.read_text() if extra else "")
        model(out, cand, tag="candidate")
        return cand

    def peval(d, exs):
        calls["eval"].append((d.name, sorted(e.text for e in exs)))
        return personal[0] if d.name == "router" else personal[1]

    r = Retrainer(tmp_path / "models" / "router", str(tmp_path / "logs" / "*.jsonl"), min_new=min_new,
                  trainer=trainer, personal_eval=peval, clock=lambda: 1764806400.0)
    return r, calls


UTTS = [f"fire up spotify number {i} for me" for i in range(30)]


@pytest.mark.parametrize("r,ok", [
    (rec("x"), True),
    (rec("x", ok=False), False),
    (rec("x", label="probable_fail", weight=0.0), False),
    (rec("x", src="rules"), False),                       # router's own guess, not confirmed
    (rec("x", src="rules", label="ok", weight=1.0), True),
    (rec("x", src="rules+ollama"), True),
    (rec("", src="ollama"), False),
])
def test_usable(r, ok):
    assert usable(r) is ok


def test_holdout_split_is_deterministic_and_about_a_fifth():
    hs = [is_personal_holdout(f"open app {i}") for i in range(1000)]
    assert hs == [is_personal_holdout(f"open app {i}") for i in range(1000)] and 150 < sum(hs) < 250
    assert is_personal_holdout("Open  Spotify") == is_personal_holdout("open spotify")


def test_waits_for_enough_examples(tmp_path):
    r, calls = make(tmp_path, min_new=100)
    write_logs(tmp_path / "logs", [rec(u) for u in UTTS])
    rep = r.run()
    assert not rep.trained and "waiting for 100" in rep.reason and calls["train"] == []


def test_promotes_better_candidate_keeps_version_and_never_trains_on_holdout(tmp_path):
    r, calls = make(tmp_path)
    write_logs(tmp_path / "logs", [rec(u) for u in UTTS] + [rec("open notes now", ok=False)])
    pending = r.pending()
    assert pending > 0
    rep = r.run()
    assert rep.trained and rep.promoted, rep.reason
    assert (tmp_path / "models" / "router" / "weights.safetensors").read_text() == "candidate"
    vs = r.versions()
    assert len(vs) == 1 and (vs[0] / "weights.safetensors").read_text() == "live"
    trained_text = calls["train"][0]
    holdout = [u for u in UTTS if is_personal_holdout(u)]
    assert holdout and not any(u in trained_text for u in holdout)      # personal holdout never trained on
    assert "open notes now" not in trained_text                          # failures never trained on
    assert calls["eval"][0][1] == calls["eval"][1][1] == sorted(holdout)  # both models judged on the same holdout
    assert r.pending() == 0                                              # nothing new until new usage arrives
    assert r.state()["history"][-1]["promoted"] is True
    import os
    assert os.stat(r.state_path).st_mode & 0o777 == 0o600                # private file (core/privacy.py) ...
    assert os.stat(r.state_path.parent).st_mode & 0o777 == 0o755        # ... the models/ folder is left alone


@pytest.mark.parametrize("cand,personal,why", [
    ({"real": {"model": {"full_em": 0.90, "wrong_exec_rate": 0.01}}, "real_holdout": LIVE["real_holdout"]}, (0.8, 0.9),
     "real-set accuracy fell"),
    ({"real": {"model": {"full_em": 0.95, "wrong_exec_rate": 0.05}}, "real_holdout": LIVE["real_holdout"]}, (0.8, 0.9),
     "wrong-command rate rose"),
    (LIVE, (0.9, 0.8), "worse on your own phrasing"),
])
def test_gate_rejects_worse_candidates(tmp_path, cand, personal, why):
    r, _ = make(tmp_path, cand=cand, personal=personal)
    write_logs(tmp_path / "logs", [rec(u) for u in UTTS])
    rep = r.run()
    assert rep.trained and not rep.promoted and why in rep.reason
    assert (tmp_path / "models" / "router" / "weights.safetensors").read_text() == "live"
    assert not r.candidate_dir.exists() and r.versions() == []
    assert r.pending() > 0          # rejected examples stay pending for the next attempt


def test_rollback_and_version_cap(tmp_path):
    r, _ = make(tmp_path)
    for i in range(7):
        write_logs(tmp_path / "logs", [rec(f"{u} round {i}") for u in UTTS])
        assert r.run(force=True).promoted
    assert len(r.versions()) == 5
    newest_prev = r.versions()[-1]
    assert r.rollback() == r.model_dir
    assert not newest_prev.exists() and len(r.versions()) == 4
    assert "rollback_to" in r.state()["history"][-1]


def test_rollback_with_no_versions(tmp_path):
    r, _ = make(tmp_path)
    assert r.rollback() is None


def test_auto_retrain_runs_in_background_and_hot_swaps(tmp_path):
    r, _ = make(tmp_path)
    write_logs(tmp_path / "logs", [rec(u) for u in UTTS])
    swapped, said = [], []
    auto = AutoRetrain(r, on_promote=lambda: swapped.append(1), check_every=2, notify=said.append)
    auto.after_turn()
    assert auto.thread is None                      # only checks every 2 turns
    auto.after_turn()
    auto.thread.join(5)
    assert swapped == [1] and auto.last.promoted and "promoted" in said[0]


def test_auto_retrain_survives_trainer_crash(tmp_path):
    r, _ = make(tmp_path)
    r.trainer = lambda out, extra: (_ for _ in ()).throw(RuntimeError("GPU on fire"))
    write_logs(tmp_path / "logs", [rec(u) for u in UTTS])
    said = []
    auto = AutoRetrain(r, check_every=1, notify=said.append)
    auto.after_turn()
    auto.thread.join(5)
    assert "GPU on fire" in said[0]
    assert (tmp_path / "models" / "router" / "weights.safetensors").read_text() == "live"


def test_launch_agent_plist():
    p = launch_agent_plist("/x/.venv/bin/python", "/x", hour=4)
    assert "<integer>4</integer>" in p and "voxos.cli" in p and "/x/src" in p


@pytest.mark.slow
def test_real_retrain_cycle(tmp_path):
    """Actually trains a small candidate with MLX from distilled usage and runs the real gate."""
    import shutil

    from voxos.learn.retrain import default_personal_eval
    from voxos.nlu.router import DEFAULT_MODEL_DIR
    from voxos.nlu.train import TrainConfig, train

    live = tmp_path / "router"
    shutil.copytree(DEFAULT_MODEL_DIR, live)

    def small_trainer(out, extra):
        train(TrainConfig(out_dir=str(out), n_train=3000, n_dev=300, n_gen=200, epochs=2,
                          extra=[str(extra)] if extra else [], write_data=False, verbose=False))
        return json.loads((out / "metrics.json").read_text())

    write_logs(tmp_path / "logs", [rec(f"yo crank open {a} real quick", app=a) for a in
                                   ("Spotify", "Safari", "Notes", "Slack", "Calendar", "Mail", "Finder")])
    r = Retrainer(live, str(tmp_path / "logs" / "*.jsonl"), min_new=1, trainer=small_trainer,
                  personal_eval=default_personal_eval)
    rep = r.run()
    assert rep.trained and not rep.promoted    # a 2-epoch model must lose to the shipped one: the gate holds
    assert (live / "weights.safetensors").read_bytes() == (DEFAULT_MODEL_DIR / "weights.safetensors").read_bytes()
