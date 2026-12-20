"""voxos command line.

  voxos text                 REPL: type utterances, see router, plan, steps and reply
  voxos say "<utterance>"    one shot
  voxos listen [--ptt]       voice loop (mic -> VAD -> Whisper -> agent -> say)
  voxos bench                run data/benchmark.jsonl on SimBackend, write docs/RESULTS.md
  voxos doctor [--json]      check permissions, mic, Ollama, API key source, router model
  voxos policy [--json]      the safety policy: mode, capabilities, what is confirmed or blocked
  voxos selfcheck [--live]   walk through the Mac-only paths one by one (live: on this Mac, asks first)

Common flags: --backend sim|mac (default sim), --planner auto|rules|ollama|claude, --policy strict|normal|yolo,
--dry-run. Real components (LocalRouter, SimBackend/MacBackend, ToolRegistry, SafetyPolicy, AuditLog) are imported
lazily inside the make_* functions, so this module imports before they exist and tests can monkeypatch them.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import os
import shutil
import sys
import threading
from typing import Any, Callable

# -- output ---------------------------------------------------------------------------------------------------------
_COLORS = {"dim": "2", "red": "31", "green": "32", "yellow": "33", "blue": "34", "magenta": "35", "cyan": "36",
           "bold": "1"}


def _color_on(stream=None) -> bool:
    stream = stream or sys.stdout
    return hasattr(stream, "isatty") and stream.isatty() and not os.environ.get("NO_COLOR")


def c(text: str, color: str, on: bool | None = None) -> str:
    if on is None:
        on = _color_on()
    return f"\033[{_COLORS[color]}m{text}\033[0m" if on else text


# -- component factories (monkeypatch these in tests) ---------------------------------------------------------------
def _try_construct(factories: list[Callable[[], Any]]) -> Any:
    last: Exception | None = None
    for f in factories:
        try:
            return f()
        except TypeError as e:
            last = e
    raise last or RuntimeError("could not construct")


def make_router():
    """The trained local router, or None (agent then routes everything to an LLM planner)."""
    try:
        from voxos.nlu.router import LocalRouter
    except ImportError as e:
        print(c(f"[router unavailable: {e}; using LLM planners only]", "yellow"), file=sys.stderr)
        return None
    try:
        load = getattr(LocalRouter, "load", None)
        return load() if callable(load) else LocalRouter()
    except Exception as e:
        print(c(f"[router failed to load: {e}; using LLM planners only]", "yellow"), file=sys.stderr)
        return None


def make_backend(name: str = "sim", setup: dict | None = None):
    if name == "sim":
        from voxos.executors.sim import SimBackend
        return SimBackend(setup)
    if name == "mac":
        from voxos.executors.mac import MacBackend
        return MacBackend()
    raise ValueError(f"unknown backend {name!r}")


def make_registry(backend, policy: str = "normal", confirm: Callable[..., bool] | None = None, dry_run: bool = False,
                  audit_path: str | None = None, audit: bool = True, capabilities: str | None = None):
    from voxos.executors.registry import ToolRegistry
    from voxos.executors.safety import SafetyPolicy
    if capabilities:
        pol = SafetyPolicy(mode=policy, capabilities=capabilities)     # what this session may do at all
    else:
        pol = _try_construct([lambda: SafetyPolicy(mode=policy), lambda: SafetyPolicy(level=policy),
                              lambda: SafetyPolicy(policy), lambda: SafetyPolicy()])
    log = None
    if audit:
        try:
            from voxos.executors.audit import AuditLog
            log = _try_construct([lambda: AuditLog(audit_path), lambda: AuditLog()]) if audit_path else AuditLog()
        except Exception:
            log = None
    return ToolRegistry(backend, policy=pol, confirm=confirm, audit=log, dry_run=dry_run)


def make_llm_planners(mode: str = "auto", ollama_model: str | None = None, api_key: str | None = None) -> dict:
    planners: dict = {}
    if mode in ("auto", "claude"):
        try:
            from voxos.agent.claude import ClaudePlanner
            # api_key: from a key file or the Keychain (core/apikey.py); else the planner reads the environment
            planners["claude"] = ClaudePlanner(api_key=api_key) if api_key else ClaudePlanner()
        except Exception as e:
            if mode == "claude":
                print(c(f"[claude unavailable: {e}]", "red"), file=sys.stderr)
    if mode in ("auto", "ollama"):
        from voxos.agent.ollama import OllamaPlanner
        from voxos.agent.examples import ExampleLibrary
        from voxos.agent.model_pin import planner_settings
        # explicit env first, then the pinned planner (~/.voxos/planner.json), then the defaults (agent/model_pin.py)
        ps = planner_settings()
        k = int(ps["examples"] or 0)     # worked examples per plan (0: none; val1 k=3 best)
        planners["ollama"] = OllamaPlanner(model=ollama_model or ps["model"],
                                           digest=None if ollama_model and ollama_model != ps["model"] else ps["digest"],
                                           examples=ExampleLibrary.load() if k > 0 else None, n_examples=k,
                                           output_format=ps["output_format"],
                                           # "compact": the short prompt for a fine-tuned planner (data/sft)
                                           prompt=ps["prompt"] or "default",
                                           examples_mmr=float(os.environ["VOXOS_PLAN_MMR"])
                                           if os.environ.get("VOXOS_PLAN_MMR") else None)
    return planners


def make_agent(args, confirm: Callable[..., bool] | None = None, ask: Callable[[str], str | None] | None = None,
               on_event: Callable[[str, Any], None] | None = None, setup: dict | None = None):
    from voxos.agent.loop import Agent
    from voxos.agent.rules import RulePlanner, discover_folders
    from voxos.agent.session_log import SessionLog
    from voxos.core.context import Context

    if args.backend == "sim":
        # the simulated desktop has its own filesystem: use (and create) the benchmark project folders
        from voxos.eval.benchmark import BENCH_FOLDERS, sim_setup
        folders, setup = list(BENCH_FOLDERS), sim_setup(setup)
    else:
        folders = discover_folders()
    backend = make_backend(args.backend, setup)
    caps = getattr(args, "capabilities", None)
    registry = make_registry(backend, args.policy, confirm=confirm, dry_run=args.dry_run,
                             **({"capabilities": caps} if caps else {}))
    key = api_key_for(args) if args.planner in ("auto", "claude") else None
    planners = make_llm_planners(args.planner, **({"api_key": key} if key else {}))
    planners["rules"] = RulePlanner(folders=folders, screen_probe=getattr(registry, "ui_is_thin", None))
    ctx = Context(known_folders=[f for f in folders if f.count("/") <= 4][:40])
    logger = None
    if not getattr(args, "no_log", False):
        import atexit

        from voxos.learn.feedback import LabelledSessionLog
        logger = LabelledSessionLog(SessionLog(getattr(args, "log_dir", "logs/sessions")))
        atexit.register(logger.flush)
    from voxos.learn.demo import Replayer, SkillLibrary
    from voxos.learn.verify import Verifier
    from voxos.learn.watch import WatchMe
    skills_dir = os.environ.get("VOXOS_SKILLS", "~/.voxos/skills" if args.backend == "mac" else "logs/sim_skills")
    if args.backend == "mac":
        _auto_prune(getattr(args, "log_dir", "logs/sessions"), skills_dir)
    if logger is not None and getattr(args, "command", "") in ("text", "listen") and not getattr(args, "no_retrain", False):
        logger = _with_auto_retrain(logger, args)
    if "ollama" in planners and getattr(args, "command", "") in ("text", "listen") and \
            os.environ.get("VOXOS_PLANNER_CHECK", "1") != "0":
        check_planner(planners)
    agent = Agent(router=make_router(), planners=planners, registry=registry, context=ctx, logger=logger,
                  mode=args.planner, max_steps=args.max_steps, confirm=confirm, ask=ask, on_event=on_event,
                  verifier=Verifier(backend), skills=SkillLibrary(skills_dir), replayer=Replayer(registry, backend),
                  watcher=WatchMe.for_mac() if args.backend == "mac" else WatchMe())
    if hasattr(logger, "auto"):
        def swap():
            r = make_router()
            if r is not None:
                agent.router = r
        logger.auto.on_promote = swap
    return agent, backend


def api_key_for(args) -> str | None:
    """The Claude key from --api-key-file / --api-key-keychain / ~/.voxos/config.json (core/apikey.py); None when
    none is configured (then the planner reads ANTHROPIC_API_KEY itself, as before). Problems are said once."""
    from voxos.core.apikey import resolve_api_key
    try:
        res = resolve_api_key(getattr(args, "api_key_file", None), getattr(args, "api_key_keychain", None))
    except Exception as e:
        print(c(f"[api key: {e}]", "yellow"), file=sys.stderr)
        return None
    if res.problem:
        print(c(f"[api key: {res.problem}]", "yellow"), file=sys.stderr)
    return res.key


# the last planner check of this process (ok, reason): `listen --events jsonl` reports it to the app
LAST_PLANNER_CHECK: tuple[bool, str] | None = None


def check_planner(planners: dict, probe: bool = True) -> bool:
    """Before a session: the Ollama planner's model is there, is the pinned one, and answers with a valid plan.
    If not, it is left out (the rules plan, and Claude when configured) and the reason is said."""
    from voxos.agent.model_pin import verify_planner
    p = planners.get("ollama")
    if p is None:
        return True
    res = verify_planner(p, getattr(p, "digest", None), probe=probe)
    global LAST_PLANNER_CHECK
    LAST_PLANNER_CHECK = (bool(res.ok), str(res.reason))
    if not res.ok:
        planners.pop("ollama", None)
        print(c(f"[planner check failed: {res.reason}. Using the rules planner"
                f"{' and Claude' if 'claude' in planners else ''} until it is fixed.]", "yellow"), file=sys.stderr)
    return res.ok


def cmd_model(args) -> int:
    """voxos model [status|check|rollback]: the pinned planner model (agent/model_pin.py)."""
    from voxos.agent import model_pin as mp
    pr = Printer()
    if args.action == "status":
        d = mp.load()
        s = mp.planner_settings()
        pr.p(json.dumps({"in_use": s, "pinned": d["current"], "earlier_pins": len(d["history"]),
                         "pin_file": str(mp.pin_path())}, indent=2, default=str))
        return 0
    if args.action == "rollback":
        back = mp.rollback()
        if back is None:
            pr.p("nothing pinned, nothing to roll back")
            return 1
        pr.p(f"planner rolled back to {back.model} ({back.digest or 'no digest'}; prompt {back.prompt}, "
             f"format {back.output_format}, k={back.examples})")
        return 0
    planners = make_llm_planners("ollama")
    p = planners.get("ollama")
    res = mp.verify_planner(p, getattr(p, "digest", None), probe=not args.no_probe)
    pr.p(f"{'ok' if res.ok else 'FAIL'} {p.model}: {res.reason}")
    return 0 if res.ok else 1


def _auto_prune(sessions_dir: str, skills_dir: str) -> None:
    """A real session starts: apply the retention policy (core/retention.py). Never fails the start."""
    try:
        from voxos.core.retention import default_stores, prune
        prune(default_stores(sessions_dir=sessions_dir, skills_dir=skills_dir))
    except Exception as e:
        print(c(f"[retention: {e}]", "dim"), file=sys.stderr)


def cmd_privacy(args) -> int:
    """voxos privacy [show|prune|clear]: what VoxOS keeps on disk, the retention policy, and clearing it."""
    from voxos.core.retention import clear, default_stores, human, prune, report
    pr = Printer()
    stores = default_stores(sessions_dir=args.log_dir, skills_dir=os.environ.get("VOXOS_SKILLS"))
    if args.action == "show":
        for r in report(stores):
            keep = "until cleared" if r["days"] is None else f"{r['days']:g} days"
            cap = f", cap {r['max_mb']:g} MB" if r["max_mb"] else ""
            old = f", oldest {r['oldest_days']:g} days" if r["oldest_days"] is not None else ""
            pr.p(f"{r['name']:<12} {r['files']:>5} files {human(r['bytes']):>9}  kept {keep}{cap}{old}")
            pr.p(f"{'':<12} {r['path']}: {r['what']}")
        pr.p("Secrets (passwords, keys, tokens, card numbers) are redacted before anything is written; files are "
             "readable by you only. ~/.voxos/locked is never touched.")
        return 0
    if args.action == "prune":
        gone = prune(stores)
        pr.p(f"removed {len(gone)} file(s) past the retention policy")
        return 0
    names = None if args.all else list(args.stores)
    if not names and not args.all:
        pr.p("name the stores to clear (" + ", ".join(s.name for s in stores) + ") or --all")
        return 2
    unknown = [n for n in names or [] if n not in {s.name for s in stores}]
    if unknown:
        pr.p("unknown store(s): " + ", ".join(unknown))
        return 2
    if not args.yes:
        would = clear(stores, names, remove=lambda f: None)
        pr.p(f"would remove {len(would)} file(s); run again with --yes to remove them")
        for f in would[:20]:
            pr.p("  " + f)
        return 0
    gone = clear(stores, names)
    pr.p(f"removed {len(gone)} file(s)")
    return 0


def _retrainer(args):
    from pathlib import Path

    from voxos.learn.retrain import Retrainer
    from voxos.nlu.router import DEFAULT_MODEL_DIR
    log_dir = Path(getattr(args, "log_dir", "logs/sessions")).resolve()
    return Retrainer(DEFAULT_MODEL_DIR, str(log_dir / "*.jsonl"), min_new=getattr(args, "min_new", 50))


def _with_auto_retrain(logger, args):
    """After every turn, maybe retrain in the background (the gate decides whether the new model goes live)."""
    from voxos.learn.retrain import AutoRetrain
    auto = AutoRetrain(_retrainer(args), notify=lambda m: print(c(f"[retrain] {m}", "dim"), file=sys.stderr))

    class Logged:
        def __init__(self):
            self.auto = auto

        def __call__(self, tr):
            out = logger(tr)
            auto.after_turn()
            return out

        def flush(self):
            return logger.flush()
    return Logged()


def cmd_retrain(args) -> int:
    pr = Printer()
    r = _retrainer(args)
    if args.install_schedule:
        from pathlib import Path

        from voxos.learn.retrain import REPO, launch_agent_plist
        dest = Path("~/Library/LaunchAgents/com.voxos.retrain.plist").expanduser()
        dest.parent.mkdir(parents=True, exist_ok=True)
        (REPO / "logs").mkdir(exist_ok=True)
        dest.write_text(launch_agent_plist(str(REPO / ".venv" / "bin" / "python"), REPO, args.hour))
        pr.p(f"wrote {dest}; load it with: launchctl load {dest}")
        return 0
    if args.rollback:
        got = r.rollback()
        pr.p(f"restored the previous model into {got}" if got else "no previous version to roll back to")
        return 0 if got else 1
    if args.status:
        st = r.state()
        pr.p(json.dumps({"pending_examples": r.pending(), "min_new": r.min_new,
                         "versions": [v.name for v in r.versions()], "history": st.get("history", [])[-5:]},
                        indent=2))
        return 0
    rep = r.run(force=args.force)
    pr.p(rep.reason)
    if rep.trained:
        pr.p(json.dumps({"live": rep.live, "candidate": rep.candidate, "seconds": round(rep.seconds, 1)}, indent=2))
    return 0


# -- printing -------------------------------------------------------------------------------------------------------
class Printer:
    def __init__(self, out=None, color: bool | None = None, verbose: bool = True):
        self.out = out or sys.stdout
        self.color = _color_on(self.out) if color is None else color
        self.verbose = verbose

    def p(self, s: str = "") -> None:
        from voxos.core.privacy import kept_private     # D112: no secret read from sensitive data is printed
        print(kept_private(s), file=self.out, flush=True)

    def event(self, kind: str, payload: Any) -> None:
        col = self.color
        if kind == "router" and payload is not None and self.verbose:
            parts = [f"{cl.intent}({cl.confidence:.2f})" + (" " + ",".join(f"{s.label}={s.value!r}" for s in cl.slots)
                                                           if cl.slots else "") for cl in payload.clauses]
            self.p(c(f"  router {payload.latency_ms:.1f}ms: " + " | ".join(parts), "dim", col))
        elif kind == "plan":
            self.p(c(f"  plan [{payload.source}]", "magenta", col) +
                   (c(f" {payload.notes}", "dim", col) if payload.notes and self.verbose else ""))
            for a in payload.actions:
                self.p(c(f"    - {a.tool} {json.dumps(a.args, ensure_ascii=False)}", "cyan", col))
        elif kind == "step":
            s = payload
            mark = c("skip", "yellow", col) if s.skipped else (c("ok", "green", col) if s.ok else c("FAIL", "red", col))
            extra = f" {s.error}" if s.error else ""
            out = ""
            if s.output is not None and self.verbose:
                out = " -> " + str(s.output).replace("\n", " ")[:120]
            self.p(f"    {mark} {s.action.tool} ({s.duration_ms:.0f}ms){extra}{c(out, 'dim', col)}")
        elif kind in ("escalate", "error") and self.verbose:
            self.p(c(f"  {kind}: {payload}", "yellow", col))

    def reply(self, tr) -> None:
        col = self.color
        status = c("done", "green", col) if tr.success else c("not done", "red", col)
        t = getattr(tr, "timings", {})
        timing = " ".join(f"{k[:-3]}={v:.0f}ms" for k, v in t.items()) if t else f"total={tr.total_ms:.0f}ms"
        self.p(c(f"  > {tr.spoken_reply}", "bold", col) + f"  [{status}; {timing}]")


def tty_confirm(printer: Printer, interactive: bool = True) -> Callable[..., bool]:
    def confirm(what: Any = None, *rest: Any) -> bool:
        desc = getattr(what, "tool", None)
        args = getattr(what, "args", None)
        msg = f"{desc} {json.dumps(args)}" if desc else str(what)
        reason = " ".join(str(r) for r in rest if isinstance(r, str))
        from voxos.core.privacy import kept_private     # D112: the question never shows a secret read from
        msg, reason = kept_private(msg), kept_private(reason)    # sensitive data
        if not interactive:
            printer.p(c(f"  [declined (non-interactive): {msg}]", "yellow", printer.color))
            return False
        try:
            ans = input(c(f"  confirm: {msg} {reason} [y/N] ", "yellow", printer.color))
        except EOFError:
            return False
        return ans.strip().lower() in ("y", "yes")
    return confirm


def tty_ask(printer: Printer) -> Callable[[str], str | None]:
    def ask(q: str) -> str | None:
        try:
            from voxos.core.privacy import kept_private
            return input(c(f"  ? {kept_private(q)} ", "yellow", printer.color))
        except EOFError:
            return None
    return ask


# -- commands -------------------------------------------------------------------------------------------------------
def cmd_text(args) -> int:
    pr = Printer()
    agent, _ = make_agent(args, confirm=tty_confirm(pr), ask=tty_ask(pr), on_event=pr.event)
    pr.p(c(f"VoxOS text mode (backend={args.backend}, planner={args.planner}, policy={args.policy}"
           f"{', dry-run' if args.dry_run else ''}). Ctrl-D to quit.", "bold", pr.color))
    while True:
        try:
            line = input(c("you> ", "blue", pr.color))
        except (EOFError, KeyboardInterrupt):
            pr.p()
            return 0
        if not line.strip():
            continue
        if line.strip() in (":q", "quit", "exit"):
            return 0
        pr.reply(agent.handle(line))


def cmd_say(args) -> int:
    pr = Printer(verbose=args.verbose)
    interactive = sys.stdin.isatty() and not args.yes
    confirm = (lambda *a, **k: True) if args.yes else tty_confirm(pr, interactive)
    agent, backend = make_agent(args, confirm=confirm, ask=tty_ask(pr) if interactive else None, on_event=pr.event)
    # One-shot commands on the real Mac share memory for 10 minutes, like one conversation: "close tab" right after
    # "look up bitcoin" knows which browser. (Live: a fresh process had none and pressed Cmd+W into the editor.)
    ctx_path = Path.home() / ".voxos" / "last_context.json"
    shared = args.backend == "mac" and not args.dry_run
    if shared:
        agent.context.load(ctx_path)
    tr = agent.handle(" ".join(args.utterance))
    if shared:
        agent.context.save(ctx_path)
    flush = getattr(agent.logger, "flush", None)
    if callable(flush):     # one-shot: no next turn will come to judge this one
        flush()
    pr.reply(tr)
    if args.snapshot and hasattr(backend, "snapshot"):
        pr.p(json.dumps(backend.snapshot(), indent=2, default=str))
    return 0 if tr.success else 1


def make_game_listener(game, log=print):
    """Streaming Vosk recogniser for game mode, or None (then game mode uses Whisper, as before)."""
    try:
        import vosk  # noqa: F401
    except ImportError:
        log("vosk not installed: game mode will use Whisper (uv pip install vosk for faster moves).")
        return None
    from voxos.voice.game_listener import StreamingGameListener, VoskRecognizer, ensure_model, vocabulary
    path = ensure_model(log=log)
    if path is None:
        return None
    listener = StreamingGameListener(game, lambda: VoskRecognizer(vocabulary(), path),
                                     check_factory=lambda: VoskRecognizer(None, path))
    listener.warmup()
    return listener


def cmd_listen(args) -> int:
    """The voice loop. With --events jsonl, stdout carries only schema events (voice/events.py, docs/EVENTS.md) and
    every human-readable line goes to stderr; stdin takes commands. Without it, the output is as it always was."""
    if getattr(args, "events", "text") != "jsonl":
        return _listen(args, None)
    from voxos.voice.events import EventWriter
    events = EventWriter(sys.stdout, ptt=args.ptt)
    real_stdout, sys.stdout = sys.stdout, sys.stderr     # a stray print() can't break the event stream
    try:
        return _listen(args, events)
    finally:
        sys.stdout = real_stdout


def _listen(args, events) -> int:
    from voxos.voice.audio import MicStream
    from voxos.voice.session import VoiceSession
    from voxos.voice.stt import MlxWhisperSTT  # noqa: F401
    from voxos.voice.tts import SayTTS
    from voxos.voice.vad import EnergyVAD

    pr = Printer()
    stop = threading.Event()
    reason: dict[str, Any] = {"why": None}

    def end(why: str) -> None:
        if reason["why"] is None:
            reason["why"] = why
        stop.set()

    if events is not None:
        events.hello(backend=args.backend, planner=args.planner, ptt=bool(args.ptt), wake=not args.no_wake,
                     policy=args.policy)
        events.loading("agent")
    if getattr(args, "parent_pid", None):
        from voxos.voice.events import watch_parent

        def parent_gone() -> None:
            end("parent gone")
            # the loop stops within a frame; if a turn holds on, don't outlive the app for long
            t = threading.Timer(5.0, lambda: os._exit(0))
            t.daemon = True
            t.start()
            reason["timer"] = t
        watch_parent(args.parent_pid, parent_gone, stop=stop)

    holder: dict[str, Any] = {}
    def agent_event(kind: str, payload: Any) -> None:
        if kind == "thinking" and "s" in holder and not args.no_ack:
            holder["s"].acknowledge()   # the turn waits on the model: "On it." instead of seconds of silence
        pr.event(kind, payload)
        if events is not None:
            events.agent(kind, payload)

    confirm: Callable[..., bool] = lambda *a: holder["s"].confirm(*a)
    ask: Callable[[str], str | None] = lambda q: holder["s"].ask(q)
    if events is not None:
        confirm = events.wrap_confirm(confirm, VoiceSession.confirm_question)
        ask = events.wrap_ask(ask)
    if events is not None:
        global LAST_PLANNER_CHECK
        LAST_PLANNER_CHECK = None
    agent, _ = make_agent(args, confirm=confirm, ask=ask, on_event=agent_event)
    if events is not None:
        chk = LAST_PLANNER_CHECK
        if chk is not None:
            events.planner_check(chk[0], chk[1], sorted(getattr(agent, "planners", {}) or {}))
    ptt = None
    held = threading.Event()
    if args.ptt or events is not None:
        from voxos.voice.events import Control

        def said_ptt(on: bool) -> None:
            pr.p(c("  [listening]" if on else "  [stopped]", "dim", pr.color))
        ctl = Control(held if args.ptt else None, lambda: holder.get("s"), events, stop,
                      exit_on_eof=events is not None, on_ptt=said_ptt, lenient=events is None, on_end=end)

        def keys() -> None:
            if args.ptt:
                pr.p("Push-to-talk: press Enter to start talking, Enter again to stop.")
            ctl.run(sys.stdin)
        threading.Thread(target=keys, daemon=True).start()
        if args.ptt:
            ptt = held.is_set

    def on_event(kind: str, payload: Any) -> None:
        if kind == "transcript" and payload.text:
            pr.p(c(f"heard> {payload.text}", "blue", pr.color) + c(f" ({payload.confidence:.2f})", "dim", pr.color))
        elif kind == "result":
            pr.reply(payload)
        elif kind == "ignored":
            tr, why = payload
            pr.p(c(f"  (ignored {tr.text!r}: {why})", "dim", pr.color))
        elif kind in ("cancel", "queued", "error"):
            pr.p(c(f"  [{kind}] {payload or ''}", "yellow", pr.color))
        if events is not None:
            events.session(kind, payload)

    from voxos.voice.stt import DEFAULT_VOCAB
    folders = [os.path.basename(f.rstrip("/")) for f in agent.context.known_folders or []]
    names_fn = getattr(getattr(agent.registry, "backend", None), "contact_names", None)
    if callable(names_fn):
        pr.p("Reading contact names (to match misheard names)...")
        if events is not None:
            events.loading("contact names")
        names_fn()      # cached; a Whisper prompt can't hold hundreds of names, so names are matched afterwards
    from voxos.voice.mictest import configured_model
    stt_model = args.stt_model or configured_model("hybrid")
    pr.p(c(f"Speech model: {stt_model.split('/')[-1]}" + (" (Parakeet, Whisper turbo when unsure)"
                                                            if stt_model == "hybrid" else ""), "dim", pr.color))
    from voxos.voice.stt import make_stt
    stt = make_stt(stt_model, vocabulary=list(dict.fromkeys([*DEFAULT_VOCAB, *folders[:15]])))
    pr.p("Loading speech model...")
    if events is not None:
        events.loading("speech model")
    stt.warmup()
    ollama = getattr(agent, "planners", {}).get("ollama")
    if ollama is not None and hasattr(ollama, "warm"):
        # load the LLM now: a model load stalls speech recognition for its whole duration (8-30 s measured), so it
        # must not happen while someone is talking (docs/VOICE_E2E.md)
        pr.p(f"Loading {getattr(ollama, 'model', 'the Ollama model')}...")
        if events is not None:
            events.loading("planner model")
        ollama.warm()
    # Keep the speech models resident: on a busy 16 GB Mac, macOS compressed/paged their memory between utterances
    # and a transcription then took 3-36 s instead of 0.4 s (harness: 16/193 clips over 5 s before, 0 after).
    from voxos.voice.stt import keep_resident
    keep_resident()
    vad = EnergyVAD()
    listener = None
    if getattr(agent, "game", None) is not None and not args.no_vosk:
        listener = make_game_listener(agent.game, log=pr.p)
    session = VoiceSession(agent, stt, SayTTS(voice=args.voice), vad=vad, push_to_talk=ptt, on_event=on_event,
                           game_listener=listener, full_duplex=args.barge_in, wake_words=not args.no_wake,
                           unfinished=agent.unfinished_command, keep_warm_s=1.0)
    if getattr(agent, "game", None) is not None:
        # in game mode, end an utterance after a short pause so "left" fires fast
        normal, quick = vad.hangover_frames, max(1, round(150 / (vad.frame_s * 1000)))
        control = agent.game.control

        def control_and_tune(text, _control=control):
            out = _control(text)
            vad.hangover_frames = quick if agent.game.active else normal
            return out
        agent.game.control = control_and_tune
    session.attach_backend(getattr(agent.registry, "backend", None))
    holder["s"] = session
    pr.p(c("Listening. Ctrl-C to quit." + ("" if args.no_wake else ' Start each request with "Vox", e.g. "Vox, open Safari".'),
           "bold", pr.color))
    if events is not None:
        events.ready()
    try:
        with MicStream() as mic:
            session.run(mic.frames(stop), stop)
    except KeyboardInterrupt:
        end("interrupt")
        stop.set()
    except Exception as e:
        if events is None:
            raise
        events.emit("error", message=f"microphone: {e}")     # e.g. no microphone permission
        end("error")
    if reason.get("timer") is not None:
        reason["timer"].cancel()        # the loop ended in time: return normally
    if events is not None:
        if reason["why"] is None:
            session.wait_idle(2.0)
        events.exit(reason["why"] or "ended")
    return 0


def cmd_bench(args) -> int:
    from voxos.eval.benchmark import format_table, load_tasks, run, sim_agent_factory, write_results

    tasks = load_tasks(args.file, tags=args.tags or None, ids=args.ids or None)
    if args.limit:
        tasks = tasks[: args.limit]
    pr = Printer()

    def progress(task, r) -> None:
        mark = c("pass", "green", pr.color) if r["passed"] else c("FAIL", "red", pr.color)
        why = "" if r["passed"] else " " + (r["error"] or "; ".join(r["failed_checks"]))[:160]
        pr.p(f"{mark} {task.id}{c(why, 'dim', pr.color)}")

    factory = sim_agent_factory(args.planner, args.policy, max_steps=args.max_steps)
    repeat = max(1, getattr(args, "repeat", 1) or 1)
    reports = []
    for i in range(repeat):
        if repeat > 1:
            pr.p(c(f"-- run {i + 1}/{repeat}", "dim", pr.color))
        reports.append(run(factory, tasks, progress))
    report = reports[-1]
    pr.p()
    out: dict = report
    if repeat == 1:
        pr.p(format_table(report, f"Planner: {args.planner}"))
    else:
        from voxos.eval.benchmark import combine_runs, format_repeat
        out = combine_runs(reports)
        out["reports"] = reports
        pr.p(format_repeat(out))
    if getattr(args, "baseline", None):
        from voxos.eval.benchmark import compare_runs
        with open(args.baseline, encoding="utf-8") as f:
            moved = compare_runs(json.load(f), out)
        pr.p(f"against {args.baseline}: " + ("no task moved" if not moved else
             ", ".join(f"{i} {a:.0%}->{b:.0%}" for i, a, b in moved)))
    if not args.no_write and repeat == 1:
        p = write_results(report, args.planner, args.results)
        pr.p(f"wrote {p}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(out, f, indent=2, default=str)
    return 0


def api_key_check(args=None, env: dict | None = None, config: dict | None = None,
                  run=None) -> tuple[str, bool, str]:
    """Where the Claude key would come from (core/apikey.py order, the same flags): the source only, never the key."""
    import subprocess
    from voxos.core.apikey import resolve_api_key
    kf, kc = getattr(args, "api_key_file", None), getattr(args, "api_key_keychain", None)
    try:
        res = resolve_api_key(kf, kc, env=env, config=config, run=run or subprocess.run)
    except Exception as e:
        return ("Claude API key", False, f"couldn't check: {type(e).__name__}")
    if config is None:
        from voxos.core.apikey import _config
        config = _config()
    where = {"file": f"from the key file {kf}" if kf else "from a key file",
             "keychain": f"from the Keychain ({kc})" if kc else "from the Keychain",
             "environment": "from the environment (ANTHROPIC_API_KEY)",
             "config file": f"from the key file {config.get('anthropic_api_key_file')} (~/.voxos/config.json)",
             "config keychain": f"from the Keychain ({config.get('anthropic_api_key_keychain')}) "
                                "(~/.voxos/config.json)"}
    ok = bool(res.source)
    detail = where.get(res.source, res.source) if ok else \
        "not set (Claude planner disabled; Ollama is used): --api-key-file, --api-key-keychain, ANTHROPIC_API_KEY " \
        "or ~/.voxos/config.json"
    if res.problem:
        detail += f"; {res.problem}"
    return ("Claude API key", ok, detail)


def doctor_checks(args=None) -> list[tuple[str, bool, str]]:
    out: list[tuple[str, bool, str]] = []
    try:
        from ApplicationServices import AXIsProcessTrusted
        ok = bool(AXIsProcessTrusted())
        out.append(("Accessibility permission", ok, "granted" if ok else
                    "System Settings > Privacy & Security > Accessibility: enable your terminal"))
    except Exception as e:
        out.append(("Accessibility permission", False, f"pyobjc unavailable: {e}"))
    try:
        import sounddevice as sd
        dev = sd.query_devices(kind="input")
        out.append(("Microphone", True, str(dev.get("name", dev))))
    except Exception as e:
        out.append(("Microphone", False, str(e)))
    try:
        import httpx
        r = httpx.get("http://localhost:11434/api/tags", timeout=1.5)
        names = [m.get("name") for m in r.json().get("models", [])]
        want = os.environ.get("VOXOS_OLLAMA_MODEL", "qwen2.5:7b")
        out.append(("Ollama", want in names, f"models: {', '.join(names) or 'none'}" +
                    ("" if want in names else f" (run: ollama pull {want})")))
    except Exception as e:
        out.append(("Ollama", False, f"not reachable ({type(e).__name__}); start with: ollama serve"))
    out.append(api_key_check(args))
    try:
        import voxos.nlu.router  # noqa: F401
        from pathlib import Path
        root = Path(__file__).resolve().parents[2] / "models" / "router"
        present = root.exists() and any(root.iterdir())
        out.append(("Router model", present, str(root) if present else f"missing {root} (train: scripts/train_router.py)"))
    except Exception as e:
        out.append(("Router model", False, f"voxos.nlu.router not importable: {e}"))
    try:
        import importlib.util
        ok = importlib.util.find_spec("mlx_whisper") is not None
        out.append(("mlx-whisper", ok, "installed" if ok else "uv pip install mlx-whisper"))
    except Exception as e:
        out.append(("mlx-whisper", False, str(e)))
    try:
        import importlib.util
        from voxos.voice.game_listener import default_model_path
        has = importlib.util.find_spec("vosk") is not None
        model = (default_model_path() / "am").exists()
        out.append(("Vosk (game mode)", has and model,
                    "installed, model present" if has and model else
                    ("uv pip install vosk" if not has else f"model downloads on first listen to {default_model_path()}")))
    except Exception as e:
        out.append(("Vosk (game mode)", False, str(e)))
    out.append(("say (TTS)", shutil.which("say") is not None, shutil.which("say") or "not found"))
    return out


def cmd_mic_test(args) -> int:
    from voxos.voice import mictest
    from voxos.voice.stt import DEFAULT_VOCAB, MlxWhisperSTT
    pr = Printer()
    contact = None
    try:
        from voxos.executors.mac import MacBackend
        names = MacBackend().contact_names()
        contact = names[0].split()[0] if names else None
    except Exception:
        pass
    prompts = mictest.phrases(contact)
    pr.p(c("Mic test: read each line aloud, at your normal volume and speed. Pause when you're done.", "bold", pr.color))
    clips = []
    for i, text in enumerate(prompts, 1):
        audio = mictest.record_one(lambda: pr.p(c(f"\n  [{i}/{len(prompts)}] say:  {text}", "blue", pr.color)))
        if audio is None:
            pr.p(c("    (heard nothing, skipping)", "yellow", pr.color))
            continue
        mictest.save_wav(mictest.OUT_DIR / f"{i:02d}.wav", audio)
        (mictest.OUT_DIR / f"{i:02d}.txt").write_text(text + "\n")
        clips.append((text, audio))
        pr.p(c(f"    got {len(audio) / 16000:.1f} s", "dim", pr.color))
    if not clips:
        pr.p("No audio recorded: check the Microphone permission for your terminal.")
        return 1
    pr.p("\nComparing speech models on your recordings...")
    vocab = list(DEFAULT_VOCAB) + ([contact] if contact else [])
    from voxos.voice.stt import make_stt
    results = mictest.evaluate(clips, lambda m: make_stt(m, vocabulary=vocab), log=pr.p)
    keep = mictest.valid_clips(clips, results)
    dropped = [clips[i][0] for i in range(len(clips)) if i not in keep]
    results = mictest.restrict(clips, results, keep)
    pr.p("")
    for r in results:
        pr.p(f"  {r['model'].split('/')[-1]:26s} word error {r['wer']:6.1%}   median {r['median_s'] * 1000:5.0f} ms")
    if dropped:
        pr.p(c(f"\n  {len(dropped)} recording(s) didn't match the line at all (someone else talking, or a different "
               f"phrase), so they weren't scored:", "yellow", pr.color))
        for d in dropped:
            pr.p(c(f"    - {d}", "yellow", pr.color))
    for (ref, _), *heard in zip(clips, *[r["heard"] for r in results]):
        pr.p(c(f"    said:  {ref}", "dim", pr.color))
        for r, h in zip(results, heard):
            pr.p(c(f"      {r['model'].split('/')[-1][:20]:20s} {h}", "dim", pr.color))
    if len(keep) < mictest.MIN_VALID:
        pr.p(c(f"\nOnly {len(keep)} usable recordings: not enough to choose a model, so nothing was changed. Try "
               "again somewhere quieter, reading each line right after it appears.", "yellow", pr.color))
        return 1
    best = mictest.choose(results)
    mictest.write_choice(best)
    pr.p(c(f"\nUsing {best.split('/')[-1]} from now on (saved to {mictest.CONFIG}).", "green", pr.color))
    return 0


def cmd_selfcheck(args) -> int:
    from voxos.selfcheck import main
    return main(args.live, browser=args.browser, report=args.report, only=args.only, each_step=args.each_step)


def cmd_doctor(args) -> int:
    if getattr(args, "json", False):
        return cmd_doctor_json(args)
    pr = Printer()
    bad = 0
    for name, ok, detail in doctor_checks(args):
        bad += not ok
        pr.p(f"{c('ok  ', 'green', pr.color) if ok else c('FAIL', 'red', pr.color)} {name}: {detail}")
    return 0 if bad == 0 else 1


def doctor_probes(args=None):
    """The real probes for `doctor --json` (voxos/doctor.py; tests monkeypatch this)."""
    from voxos.doctor import Probes
    return Probes(api_key=lambda: api_key_check(args))


def cmd_doctor_json(args) -> int:
    """voxos doctor --json: one JSON object on stdout (schema voxos.doctor v1, docs/CLI_JSON.md). Exit 0 when every
    required check passes, else 1; the object is written either way. Never prompts, never opens the microphone."""
    from voxos.doctor import report
    rep = report(doctor_probes(args))
    sys.stdout.write(json.dumps(rep, sort_keys=False) + "\n")
    return 0 if rep["ok"] else 1


def cmd_policy(args) -> int:
    """voxos policy [--json]: the safety policy a session with these --policy / --capabilities would run under
    (schema voxos.policy v1, docs/CLI_JSON.md)."""
    from voxos.executors.policy_info import describe, text_summary
    try:
        d = describe(args.policy, args.capabilities)
    except ValueError as e:
        print(f"voxos policy: {e}", file=sys.stderr)
        return 2
    if args.json:
        sys.stdout.write(json.dumps(d) + "\n")
    else:
        pr = Printer()
        for line in text_summary(d):
            pr.p(line)
    return 0


# -- argument parsing -----------------------------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--backend", choices=("sim", "mac"), default="sim", help="desktop to drive (default sim)")
    common.add_argument("--planner", choices=("auto", "rules", "ollama", "claude"), default="auto")
    common.add_argument("--policy", choices=("strict", "normal", "yolo"), default="normal")
    common.add_argument("--dry-run", action="store_true", help="plan and check policy, but don't execute")
    common.add_argument("--capabilities", default=None,
                        help="what the session may do at all: comma list of read, local, external, code (default all); "
                             "e.g. read,local never sends, opens pages or runs code")
    common.add_argument("--api-key-file", default=None,
                        help="read the Claude API key from this file (chmod 600; first line)")
    common.add_argument("--api-key-keychain", default=None, metavar="SERVICE[:ACCOUNT]",
                        help="read the Claude API key from a Keychain generic password (read only)")
    common.add_argument("--max-steps", type=int, default=25)
    common.add_argument("--no-log", action="store_true", help="don't write logs/sessions")
    common.add_argument("--log-dir", default="logs/sessions")

    ap = argparse.ArgumentParser(prog="voxos", description="Voice-native control layer for macOS.")
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("text", parents=[common], help="type utterances in a REPL")
    s = sub.add_parser("say", parents=[common], help="run one utterance")
    s.add_argument("utterance", nargs="+")
    s.add_argument("-y", "--yes", action="store_true", help="auto-confirm dangerous steps")
    s.add_argument("-q", "--quiet", dest="verbose", action="store_false")
    s.add_argument("--snapshot", action="store_true", help="print the backend snapshot afterwards (sim)")
    li = sub.add_parser("listen", parents=[common], help="voice loop")
    li.add_argument("--ptt", action="store_true", help="push-to-talk (Enter toggles)")
    li.add_argument("--stt-model", default=None, help="'hybrid' (Parakeet + Whisper turbo when unsure), a Parakeet "
                    "or Whisper model id (default: what `voxos mic-test` chose, else hybrid)")
    li.add_argument("--no-wake", action="store_true",
                    help='act on everything heard (default: only requests starting with "Vox", for rooms with other '
                         'people talking)')
    li.add_argument("--barge-in", action="store_true",
                    help="keep listening while VoxOS talks so you can interrupt it (use headphones, or it hears itself)")
    li.add_argument("--no-vosk", action="store_true", help="game mode: use Whisper instead of streaming Vosk")
    li.add_argument("--voice", default=None, help="say -v voice")
    li.add_argument("--events", choices=("text", "jsonl"), default="text",
                    help="jsonl: one JSON event per line on stdout for a front end (docs/EVENTS.md); human-readable "
                         "lines go to stderr. stdin takes commands: start, stop, confirm [id] yes|no, answer <text>, "
                         "text <request>, cancel, quit; stdin closing ends the session")
    li.add_argument("--parent-pid", type=int, default=None,
                    help="exit when this process (the app that started voxos) is gone")
    li.add_argument("--no-ack", action="store_true",
                    help='don\'t say "On it." when a request goes to the LLM planner (a wait of seconds)')
    b = sub.add_parser("bench", parents=[common], help="run the benchmark on SimBackend")
    b.add_argument("--file", default=None)
    b.add_argument("--tags", nargs="*")
    b.add_argument("--ids", nargs="*")
    b.add_argument("--limit", type=int, default=0)
    b.add_argument("--results", default="docs/RESULTS.md")
    b.add_argument("--no-write", action="store_true")
    b.add_argument("--json", default=None, help="write the full report as JSON")
    b.add_argument("--repeat", type=int, default=1,
                   help="run the tasks N times and report per-task pass counts (the LLM varies between runs)")
    b.add_argument("--baseline", default=None,
                   help="a --json report from before a change: list the tasks whose pass rate moved")
    sc = sub.add_parser("selfcheck", help="check the Mac-only paths one by one (--live: on this Mac, asks first)")
    sc.add_argument("--live", action="store_true",
                    help="on this Mac: test notes, a scratch browser window, a local form, System Settings panes and "
                         "a scratch folder, each asked about first and cleaned up (default: on SimBackend)")
    sc.add_argument("--browser", default="Safari", help="Safari (default) or Google Chrome")
    sc.add_argument("--report", default=None, help="where to write the report (live default ~/.voxos/selfcheck.txt)")
    sc.add_argument("--only", nargs="*", help="check keys: notes notes-fallback tabs nav form settings-read mail-read "
                                              "settings-appearance finder program")
    sc.add_argument("--each-step", action="store_true", help="also ask before every single action")
    dr = sub.add_parser("doctor", help="check the environment")
    dr.add_argument("--api-key-file", default=None, help="check this Claude key file too (as on text / say / listen)")
    dr.add_argument("--api-key-keychain", default=None, metavar="SERVICE[:ACCOUNT]",
                    help="check this Keychain item too (read only)")
    dr.add_argument("--json", action="store_true",
                    help="one JSON object on stdout for a front end (docs/CLI_JSON.md); never prompts for permissions")
    po = sub.add_parser("policy", help="show the safety policy: mode, capabilities, what is confirmed or blocked")
    po.add_argument("--policy", choices=("strict", "normal", "yolo"), default="normal")
    po.add_argument("--capabilities", default=None, help="as on text / say / listen (default all)")
    po.add_argument("--json", action="store_true", help="one JSON object on stdout (docs/CLI_JSON.md)")
    sub.add_parser("mic-test", help="read a few commands aloud; picks the most accurate speech model for your voice")
    rt = sub.add_parser("retrain", help="retrain the local model from your usage (gated; keeps versions)")
    rt.add_argument("--force", action="store_true", help="train even with few new examples")
    rt.add_argument("--rollback", action="store_true", help="restore the previous model")
    rt.add_argument("--status", action="store_true")
    rt.add_argument("--install-schedule", action="store_true", help="write a nightly LaunchAgent")
    rt.add_argument("--hour", type=int, default=3)
    rt.add_argument("--min-new", type=int, default=50)
    rt.add_argument("--log-dir", default="logs/sessions")
    md = sub.add_parser("model", help="the pinned planner model: status, check (installed, pinned digest, a test "
                                      "request), rollback to the previous pin. Switch it with scripts/model_gate.py")
    md.add_argument("action", nargs="?", choices=("status", "check", "rollback"), default="status")
    md.add_argument("--no-probe", action="store_true", help="check: skip the test request (no model call)")
    pv = sub.add_parser("privacy", help="show what VoxOS keeps on disk, prune it to the retention policy, or clear it")
    pv.add_argument("action", nargs="?", choices=("show", "prune", "clear"), default="show")
    pv.add_argument("stores", nargs="*", help="clear: the stores to clear (sessions, audit, context, mic_test, ...)")
    pv.add_argument("--all", action="store_true", help="clear: every store")
    pv.add_argument("--yes", action="store_true", help="clear: really delete (without it: only list)")
    pv.add_argument("--log-dir", default="logs/sessions")
    for name in ("text", "listen"):
        sub.choices[name].add_argument("--no-retrain", action="store_true", help="don't retrain in the background")
    return ap


COMMANDS = {"text": cmd_text, "say": cmd_say, "listen": cmd_listen, "bench": cmd_bench, "doctor": cmd_doctor,
            "selfcheck": cmd_selfcheck,
            "mic-test": cmd_mic_test,
            "retrain": cmd_retrain, "privacy": cmd_privacy, "model": cmd_model, "policy": cmd_policy}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "bench" and args.file is None:
        from voxos.eval.benchmark import DEFAULT_PATH
        args.file = str(DEFAULT_PATH)
    return COMMANDS[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
