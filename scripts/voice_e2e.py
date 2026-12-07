"""Offline voice end-to-end harness: synthetic speech -> EnergyVAD -> HybridSTT -> Agent(SimBackend), timed per stage.

Each benchmark task that can be said in one breath (data/benchmark.jsonl, see voxos.eval.voice.voice_tasks) is
spoken by a macOS voice into a WAV file (`say -o`, nothing is played), mixed into the rooms clean / chatter / quiet
(plus noise-only clips), and streamed in 30 ms frames at real-time pace through a real VoiceSession wired the way
`voxos listen` wires it (cli.make_agent with the sim backend, make_stt("hybrid"), EnergyVAD), except that TTS is
FakeTTS and confirmations are allowed like `voxos bench`. The final SimBackend snapshot is judged by the task's
benchmark predicates.

Stages, all measured from the moment the speaker stops (end of speech in the clean clip):
  vad         end of speech -> the VAD closes the utterance
  stt         VAD closed -> transcript accepted (HybridSTT; Whisper second pass when Parakeet is unsure)
  plan        transcript -> first plan from the agent (router + planner, on the agent worker thread)
  act         plan -> turn finished (actions done on SimBackend)
  eos->text   end of speech -> transcript;  eos->done  end of speech -> turn finished

Stress options for latency hunts (docs/VOICE_E2E.md, "transcription delay"): --ollama-load keeps qwen2.5:7b
generating on the local Ollama server, --router-load runs the MLX router in another thread, --idle waits between
utterances, --feed-thread feeds the session from a non-main thread, --force-second always runs the Whisper pass.
Voice-loop switches (all on by default, as `voxos listen` runs): --no-trim, --no-pause-transcribe, --no-hold,
--keep-warm 0. --pauses S puts S seconds of silence inside each command; --idle-silence S feeds S seconds of
silence before each one (an idle mic).

    PYTHONPATH=src .venv/bin/python scripts/voice_e2e.py                 # writes docs/VOICE_E2E.md
    PYTHONPATH=src .venv/bin/python scripts/voice_e2e.py --limit 6 --conditions clean --no-write
"""

from __future__ import annotations

import argparse
import json
import resource
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from voxos import cli  # noqa: E402
from voxos.eval.benchmark import BENCH_FOLDERS, load_tasks  # noqa: E402
from voxos.eval.predicates import evaluate, explain  # noqa: E402
from voxos.eval.voice import (BABBLE, ROOM_LINES, SR, fan_noise, make_conditions, pct, say_to_array, speech_span,  # noqa: E402
                              stage_table, stream, voice_tasks, with_pauses)
from voxos.voice.mictest import normalized_wer, wer  # noqa: E402
from voxos.voice.session import VoiceSession  # noqa: E402
from voxos.voice.stt import DEFAULT_VOCAB, keep_resident, make_stt, speech_vocabulary  # noqa: E402
from voxos.voice.tts import FakeTTS  # noqa: E402
from voxos.voice.vad import EnergyVAD  # noqa: E402

VOICES = ["Samantha", "Daniel", "Karen", "Moira"]
STAGES = [("vad_s", "end of speech -> VAD fires"), ("stt_s", "VAD -> transcript"),
          ("eos_text_s", "end of speech -> transcript"), ("plan_s", "transcript -> plan"),
          ("act_s", "plan -> actions done"), ("total_s", "end of speech -> done")]


def agent_args(planner: str) -> SimpleNamespace:
    return SimpleNamespace(backend="sim", policy="normal", dry_run=False, planner=planner, max_steps=25,
                           no_log=True, command="voice-e2e")


class Timeline:
    """Wall-clock marks for the clip being streamed (agent events arrive on the worker thread)."""

    def __init__(self):
        self.marks: dict[str, float] = {}
        self.info: dict = {}
        self.lock = threading.Lock()

    def reset(self) -> None:
        with self.lock:
            self.marks, self.info = {}, {}

    def mark(self, key: str) -> None:
        with self.lock:
            self.marks.setdefault(key, time.perf_counter())


class TimedSTT:
    """Wraps one recogniser (HybridSTT's first or second pass) to record its own time and this process's major
    page faults (weights read back from swap or disk) into the current clip's timeline."""

    def __init__(self, inner, tl: Timeline, name: str):
        self.inner, self.tl, self.name = inner, tl, name

    def __getattr__(self, k):
        return getattr(self.inner, k)

    def transcribe(self, audio, sample_rate: int = SR):
        r0, t0 = resource.getrusage(resource.RUSAGE_SELF), time.perf_counter()
        try:
            return self.inner.transcribe(audio, sample_rate)
        finally:
            r1 = resource.getrusage(resource.RUSAGE_SELF)
            self.tl.info[self.name + "_s"] = time.perf_counter() - t0
            self.tl.info["majflt"] = self.tl.info.get("majflt", 0) + r1.ru_majflt - r0.ru_majflt
            self.tl.info["minflt"] = self.tl.info.get("minflt", 0) + r1.ru_minflt - r0.ru_minflt


def text_passes(task, planner: str) -> bool:
    agent, backend = cli.make_agent(agent_args(planner), confirm=lambda *a, **k: True, ask=lambda q: None,
                                    setup=task.setup)
    agent.handle(task.turns[0])
    snap = backend.snapshot()
    return all(evaluate(p, snap) for p in task.check)


def run_clip(stt, task, audio: np.ndarray, eos_s: float, a, tl: Timeline, room_id: str | None = None) -> dict:
    tl.reset()
    if room_id:
        tl.info["room_id"] = room_id

    def agent_event(kind, payload):
        if kind == "plan":
            tl.mark("plan")

    def session_event(kind, payload):
        if kind == "transcript":
            tl.mark("transcript")
            tl.info.setdefault("hyp", payload.text)      # the first one is the command; later ones are the room
            tl.info.setdefault("conf", payload.confidence)
        elif kind == "result":
            tl.mark("done")
        elif kind == "ignored":
            tl.info["ignored"] = payload[1]
        elif kind == "hold":
            tl.info["held"] = True
        elif kind == "error":
            tl.info.setdefault("errors", []).append(str(payload))

    agent, backend = cli.make_agent(agent_args(a.planner), confirm=lambda *x, **k: True, ask=lambda q: None,
                                    on_event=agent_event, setup=task.setup if task else {})
    session = VoiceSession(agent, stt, FakeTTS(), vad=EnergyVAD(end_drop_db=a.vad_end_drop), on_event=session_event,
                           wake_words=a.wake, trim_speaker=a.trim, unfinished=agent.unfinished_command if a.hold else None,
                           keep_warm_s=a.keep_warm, transcribe_at_pause=a.at_pause)
    session.attach_backend(backend)
    session.wake_pad_s = a.wake_pad
    before = backend.snapshot()
    pos = {"frame": -1, "start": 0.0}
    fs = a.frame_ms / 1000
    orig_utt = session.on_utterance

    def on_utterance(u):
        tl.mark("vad")
        tl.info.setdefault("vad_audio_s", (pos["frame"] + 1) * fs - eos_s)
        return orig_utt(u)
    session.on_utterance = on_utterance
    orig_tr = session._transcribe

    def transcribe(*args, **kw):
        tr = orig_tr(*args, **kw)
        tl.info.setdefault("raw", tr.text)     # what the recogniser heard, before the wake word gate
        return tr
    session._transcribe = transcribe
    passes0 = getattr(stt, "second_passes", 0)

    def on_frame(i):
        pos["frame"] = i
        if i == 0:
            pos["start"] = time.perf_counter()
        if "eos" not in tl.marks and (i + 1) * fs >= eos_s:
            tl.marks["eos"] = time.perf_counter()

    def feed_all():
        stream(session.feed, audio, a.frame_ms, realtime=not a.fast, on_frame=on_frame)
        u = session.vad.flush()
        if u is not None:
            tl.info["flushed"] = True       # the VAD never closed on its own: the room kept it open
            session.on_utterance(u)

    if a.feed_thread:
        th = threading.Thread(target=feed_all, name="voxos-mic")
        th.start()
        th.join()
    else:
        feed_all()
    session.wait_idle(120)
    m = tl.marks
    eos = pos["start"] + eos_s if not a.fast else m.get("eos")

    def d(x, y):
        return (m[y] - x) if (x is not None and y in m) else None
    row = {"id": task.id if task else tl.info.get("room_id", "noise"), "ref": task.turns[0] if task else "", "hyp": tl.info.get("hyp", ""), "raw": tl.info.get("raw", ""),
           "conf": tl.info.get("conf"), "second_pass": getattr(stt, "second_passes", 0) > passes0,
           "flushed": tl.info.get("flushed", False), "ignored": tl.info.get("ignored"), "held": tl.info.get("held", False),
           "errors": tl.info.get("errors", []), "first_s": tl.info.get("first_s"),
           "second_s": tl.info.get("second_s"), "majflt": tl.info.get("majflt", 0),
           "minflt": tl.info.get("minflt", 0)}
    row["vad_s"] = (d(eos, "vad") if not a.fast else tl.info.get("vad_audio_s")) if "vad" in m else None
    row["stt_s"] = d(m.get("vad"), "transcript")
    row["eos_text_s"] = (row["vad_s"] + row["stt_s"]) if row["vad_s"] is not None and row["stt_s"] is not None else None
    row["plan_s"] = d(m.get("transcript"), "plan")
    row["act_s"] = d(m.get("plan"), "done")
    row["total_s"] = (row["eos_text_s"] + d(m.get("transcript"), "done")) if row["eos_text_s"] is not None and "done" in m else None
    snap = backend.snapshot()
    if task is None:
        row["passed"] = "transcript" not in m and snap == before    # nothing invented, nothing done
        row["wer"] = row["nwer"] = None
    else:
        row["passed"] = all(evaluate(p, snap) for p in task.check)
        row["failed"] = [explain(p, snap) for p in task.check if not evaluate(p, snap)]
        row["wer"] = min(1.0, wer(row["ref"], row["hyp"]))
        row["nwer"] = min(1.0, normalized_wer(row["ref"], row["hyp"]))   # "ten" heard as "10" is no error
    return row


class OllamaLoad(threading.Thread):
    """Keeps a local Ollama model generating (localhost only) to load the GPU like an LLM planner turn does."""

    def __init__(self, model: str = "qwen2.5:7b"):
        super().__init__(daemon=True, name="ollama-load")
        self.model, self.stop, self.requests = model, threading.Event(), 0

    def run(self) -> None:
        body = json.dumps({"model": self.model, "stream": False, "keep_alive": "10m", "options": {"num_predict": 300},
                           "prompt": "Write a long, detailed paragraph about the history of the bicycle."}).encode()
        while not self.stop.is_set():
            try:
                req = urllib.request.Request("http://127.0.0.1:11434/api/generate", body,
                                             {"Content-Type": "application/json"})
                urllib.request.urlopen(req, timeout=300).read()
                self.requests += 1
            except Exception as e:      # server down: say so once and stop
                print(f"[ollama load stopped: {e}]", file=sys.stderr)
                return


def unload_ollama(model: str = "qwen2.5:7b") -> None:
    body = json.dumps({"model": model, "keep_alive": 0}).encode()
    try:
        urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:11434/api/generate", body,
                                                      {"Content-Type": "application/json"}), timeout=30).read()
    except Exception as e:
        print(f"[could not unload {model}: {e}]", file=sys.stderr)


class RouterLoad(threading.Thread):
    """The MLX router parsing in another thread, as the agent worker does during a turn."""

    def __init__(self, router, period_s: float = 0.05):
        super().__init__(daemon=True, name="router-load")
        self.router, self.period, self.stop, self.calls = router, period_s, threading.Event(), 0

    def run(self) -> None:
        phrases = ["open safari and search for b200 prices", "turn the volume down to twenty", "quit spotify"]
        while not self.stop.is_set():
            self.router.parse(phrases[self.calls % len(phrases)])
            self.calls += 1
            time.sleep(self.period)


def build_clips(tasks, a, tmp: Path) -> list[tuple]:
    rng = np.random.default_rng(7)
    babble = [say_to_array(t, v, tmp / f"b{i}.wav") for i, (v, t) in enumerate(BABBLE)]
    lead, tail = np.zeros(int(SR * a.lead), np.float32), np.zeros(int(SR * a.tail), np.float32)
    clips = []
    for i, task in enumerate(tasks):
        voice = a.voices[i % len(a.voices)]
        said = (a.wake_phrase + " " if a.wake else "") + task.turns[0]
        speech = say_to_array(with_pauses(said, a.pauses), voice, tmp / "s.wav")
        _, end = speech_span(speech)
        x = np.concatenate([lead, speech, tail])
        eos_s = lead.size / SR + end
        for cond, audio in make_conditions(x, babble, rng, offset=i).items():
            if cond in a.conditions:
                clips.append((task, cond, voice, audio, eos_s, None))
    if "noise" in a.conditions:
        for k in range(a.noise_clips):
            clips.append((None, "noise", "-", fan_noise(SR * 3, rng, 0.004 * (k + 1)), 3.0))
    if "room" in a.conditions:          # someone talking to someone else near the mic, chatter behind: no action
        for k, line in enumerate(ROOM_LINES):
            voice = a.voices[k % len(a.voices)]
            x = np.concatenate([lead, say_to_array(line, voice, tmp / "r.wav"), tail])
            clips.append((None, "room", voice, make_conditions(x, babble, rng, offset=k)["chatter"],
                          x.size / SR, f"room-{k}"))
    return clips


def write_doc(rows: list[dict], a, meta: dict, path: Path) -> None:
    speech = [r for r in rows if r["cond"] not in ("noise", "room")]
    lines = ["# Voice end-to-end (offline harness)", "",
             "Synthetic commands (macOS voices, written to files with `say -o`, never played) streamed in "
             f"{a.frame_ms} ms frames at {'real-time pace' if not a.fast else 'full speed (audio clock for the VAD)'} "
             "through EnergyVAD -> HybridSTT (Parakeet, Whisper large-v3-turbo when unsure) -> the `voxos listen` "
             f"agent wiring on SimBackend (planner: {a.planner}). Each run is judged by the task's benchmark "
             "predicates on the final snapshot. Latencies are measured from the moment the speaker stops. "
             "Synthetic voices are a repeatable stand-in, not a human at a mic. Reproduce: `scripts/voice_e2e.py`.",
             "", f"Run: {meta['when']}; {meta['tasks']} tasks ({meta['excluded']} single-utterance tasks left out "
             f"because they fail in text mode too); voices {', '.join(a.voices)}; {meta['wall_s']:.0f} s wall. "
             f"Load: {meta['load']}.", "", "## Latency per stage (speech clips, all conditions)", ""]
    lines += stage_table(speech, STAGES)
    for cond in [c for c in a.conditions if c not in ("noise", "room")]:
        rs = [r for r in speech if r["cond"] == cond]
        if rs:
            lines += ["", f"### {cond}", ""] + stage_table(rs, STAGES)
    lines += ["", "## Success per condition", "",
              "| Condition | Clips | Task passed | Mean WER | Normalized WER | Whisper 2nd pass | VAD held open | "
              "Held (unfinished) | Ignored |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for cond in a.conditions:
        rs = [r for r in rows if r["cond"] == cond]
        if not rs:
            continue
        ws = [r["wer"] for r in rs if r["wer"] is not None]
        nws = [r["nwer"] for r in rs if r.get("nwer") is not None]
        lines.append(f"| {cond} | {len(rs)} | {sum(r['passed'] for r in rs)}/{len(rs)}"
                     f"{' (nothing invented)' if cond == 'noise' else ' (no action)' if cond == 'room' else ''} | "
                     f"{f'{np.mean(ws):.1%}' if ws else '-'} | {f'{np.mean(nws):.1%}' if nws else '-'} | "
                     f"{sum(r['second_pass'] for r in rs)} | "
                     f"{sum(r['flushed'] for r in rs)} | {sum(r['held'] for r in rs)} | "
                     f"{sum(bool(r['ignored']) for r in rs)} |")
    fails = [r for r in rows if not r["passed"]]
    if fails:
        lines += ["", "<details><summary>Failed clips</summary>", ""]
        for r in fails:
            why = r.get("ignored") or "; ".join(r.get("failed") or [])[:160]
            lines.append(f"- `{r['id']}` ({r['cond']}): heard {r['hyp']!r}; {why}")
        lines += ["", "</details>"]
    old = path.read_text() if path.exists() else ""
    keep = old[old.index("## Transcription delay"):] if "## Transcription delay" in old else ""
    path.write_text("\n".join(lines) + "\n" + ("\n" + keep if keep else ""))


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--conditions", nargs="+", default=["clean", "chatter", "quiet", "noise"])
    p.add_argument("--voices", nargs="+", default=VOICES)
    p.add_argument("--limit", type=int, default=0, help="first N tasks only")
    p.add_argument("--ids", nargs="*", help="only these task ids")
    p.add_argument("--noise-clips", type=int, default=6)
    p.add_argument("--wake", action="store_true", help="say the wake word before each command and run the session "
                   "with wake words on (as `voxos listen` does by default); add the 'room' condition to count false wakes")
    p.add_argument("--wake-phrase", default="Vox,", help="what --wake says before each command")
    p.add_argument("--wake-pad", type=float, default=0.8, help="VoiceSession wake_pad_s: start padding of the second "
                   "listen for a wake word the speaker trim cut off")
    p.add_argument("--planner", default="rules", choices=["rules", "ollama"])
    p.add_argument("--frame-ms", type=int, default=30)
    p.add_argument("--lead", type=float, default=0.6, help="silence before each command (s)")
    p.add_argument("--tail", type=float, default=1.2, help="room audio after each command (s)")
    p.add_argument("--fast", action="store_true", help="feed at full speed (VAD latency on the audio clock)")
    p.add_argument("--idle", type=float, default=0.0, help="seconds of idle between utterances")
    p.add_argument("--idle-silence", type=float, default=0.0, help="seconds of silence fed to the session before "
                   "each command (an idle mic, unlike --idle, which stops feeding)")
    p.add_argument("--keep-warm", type=float, default=1.0, help="VoiceSession keep_warm_s: a tiny inference this "
                   "often while idle (0 = off)")
    p.add_argument("--feed-thread", action="store_true", help="feed the session from a non-main thread")
    p.add_argument("--ollama-load", action="store_true", help="keep qwen2.5:7b generating meanwhile")
    p.add_argument("--ollama-cold", action="store_true", help="with --ollama-load: unload the model first, so it "
                   "loads while the first clips stream")
    p.add_argument("--router-load", action="store_true", help="run the MLX router in another thread meanwhile")
    p.add_argument("--wired", action="store_true", help="keep the speech models resident (stt.keep_resident)")
    p.add_argument("--force-second", action="store_true", help="always run the Whisper second pass")
    p.add_argument("--vad-end-drop", type=lambda v: None if v == "off" else float(v), default=EnergyVAD().end_drop_db,
                   help="EnergyVAD end_drop_db (dB under the speaker that counts as the speaker gone), or 'off'")
    p.add_argument("--no-trim", dest="trim", action="store_false", help="don't cut other voices off the utterance's "
                   "ends (VoiceSession trim_speaker)")
    p.add_argument("--no-hold", dest="hold", action="store_false", help="don't keep listening through a longer "
                   "pause after an unfinished sentence (VoiceSession unfinished off)")
    p.add_argument("--no-pause-transcribe", dest="at_pause", action="store_false", help="don't transcribe at the "
                   "pause; recognition starts when the VAD closes (VoiceSession transcribe_at_pause off)")
    p.add_argument("--pauses", type=float, default=0.0, help="insert this much silence (s) between the phrases of "
                   "each command (at commas, before 'and'/'then', else mid-command), to test that people aren't cut off mid-sentence")
    p.add_argument("--file", help="task file (default data/benchmark.jsonl; data/benchmark_dictation.jsonl for "
                   "names, numbers, spelling and spoken punctuation)")
    p.add_argument("--vocab", choices=["default", "names"], default="default",
                   help="speech-model vocabulary: the default list, or also the tasks' contact names and installed "
                   "apps (as `voxos listen` primes it)")
    p.add_argument("--json", help="write per-clip rows here")
    p.add_argument("--out", default=str(ROOT / "docs" / "VOICE_E2E.md"))
    p.add_argument("--no-write", action="store_true")
    a = p.parse_args(argv)
    t_start = time.time()

    router = cli.make_router()
    cli.make_router = lambda: router            # one router for every per-clip agent (loading it is the slow part)
    tasks = voice_tasks(load_tasks(a.file, ids=a.ids or None) if a.file else load_tasks(ids=a.ids or None))
    ok = [t for t in tasks if text_passes(t, a.planner)]
    excluded = len(tasks) - len(ok)
    if a.limit:
        ok = ok[: a.limit]
    print(f"{len(ok)} tasks ({excluded} fail in text mode, left out)", flush=True)
    with tempfile.TemporaryDirectory() as t:
        clips = build_clips(ok, a, Path(t))
    vocab = [*DEFAULT_VOCAB, *(f.rsplit('/', 1)[-1] for f in BENCH_FOLDERS)]
    if a.vocab == "names":
        vocab = speech_vocabulary(vocab, [n for t in ok for n in (t.setup.get("contacts") or {})],
                                  [x for t in ok for x in (t.setup.get("installed") or [])])
    stt = make_stt("hybrid", vocabulary=list(dict.fromkeys(vocab)))
    stt.warmup()
    if a.wired:
        print(f"wired limit {keep_resident() / 1e9:.1f} GB", flush=True)
    if a.force_second:
        stt.threshold = 1.01
    tl = Timeline()
    if hasattr(stt, "first"):
        stt.first, stt.second = TimedSTT(stt.first, tl, "first"), TimedSTT(stt.second, tl, "second")
    loads = []
    if a.ollama_cold:
        unload_ollama()                         # the first request then loads the model while clips stream
    if a.ollama_load:
        loads.append(OllamaLoad())
    if a.router_load and router is not None:
        loads.append(RouterLoad(router))
    for th in loads:
        th.start()
    if a.ollama_load and not a.ollama_cold:
        time.sleep(3)                           # let the model start generating
    rows = []
    try:
        for n, (task, cond, voice, audio, eos_s, room_id) in enumerate(clips):
            if a.idle and n:
                time.sleep(a.idle)
            if a.idle_silence:
                audio = np.concatenate([np.zeros(int(SR * a.idle_silence), np.float32), audio])
                eos_s += a.idle_silence
            r = run_clip(stt, task, audio, eos_s, a, tl, room_id)
            r.update(cond=cond, voice=voice)
            rows.append(r)
            ms = lambda k: f"{r[k] * 1000:.0f}" if r.get(k) is not None else "-"    # noqa: E731
            print(f"{'pass' if r['passed'] else 'FAIL'} {cond:7s} {r['id']:32s} vad {ms('vad_s')} stt {ms('stt_s')} "
                  f"plan {ms('plan_s')} act {ms('act_s')} total {ms('total_s')} ms"
                  f" (parakeet {ms('first_s')}{' whisper ' + ms('second_s') if r['second_pass'] else ''}, "
                  f"faults {r['majflt']}/{r['minflt']}){' held' if r['flushed'] else ''}{' unfinished' if r['held'] else ''} heard {r['hyp']!r}", flush=True)
    finally:
        for th in loads:
            th.stop.set()
    load = ", ".join(n for n, on in [("Ollama qwen2.5:7b " + ("loading cold, then generating" if a.ollama_cold else "generating"), a.ollama_load), ("MLX router thread", a.router_load),
                                     (f"{a.idle:.0f} s idle between clips", a.idle), ("non-main feed thread", a.feed_thread),
                                     ("Whisper pass forced", a.force_second),
                                     (f"{a.idle_silence:.0f} s of silence before each command", a.idle_silence),
                                     (f"keep-warm every {a.keep_warm:g} s", a.keep_warm),
                                     ("no speaker trim", not a.trim), ("no hold after unfinished sentences", not a.hold),
                                     ("no transcribe-at-pause", not a.at_pause),
                                     (f"{a.pauses:g} s pauses inside commands", a.pauses),
                                     ("relative end-of-speech off", a.vad_end_drop is None),
                                     ("speech models wired", a.wired)] if on) or "none"
    speech = [r for r in rows if r["cond"] not in ("noise", "room")]
    for k, label in STAGES:
        xs = [r[k] for r in speech if r.get(k) is not None]
        print(f"{label:30s} median {pct(xs, .5) * 1000:6.0f} ms  p95 {pct(xs, .95) * 1000:6.0f} ms  max "
              f"{max(xs, default=0) * 1000:6.0f} ms")
    print(f"passed {sum(r['passed'] for r in rows)}/{len(rows)}")
    if a.json:
        Path(a.json).write_text(json.dumps(rows, indent=1, default=str))
    if not a.no_write:
        meta = {"when": time.strftime("%Y-%m-%d %H:%M"), "tasks": len(ok), "excluded": excluded,
                "wall_s": time.time() - t_start, "load": load}
        write_doc(rows, a, meta, Path(a.out))
        print(f"wrote {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
