"""The agent loop: route, plan, act, observe, replan, reply.

    transcript -> router.parse -> choose planner chain
        simple & confident        -> RulePlanner, then the LLM chain as fallback
        complex / unknown / unsure -> LLM chain (auto: claude if available, then ollama)
    execute actions one at a time through the registry (SafetyPolicy lives inside it)
        failure                      -> replan (rules escalate to an LLM)
        observing tool (LLM plans)   -> replan with the observation
        "done"                       -> stop
    bounded by max_steps / max_replans; a CancelToken stops between steps (barge-in "stop", "cancel")
"""

from __future__ import annotations

import os
import re
import threading
import time
from typing import Any, Callable

from voxos.voice.wake import find_wake, strip_wake
from voxos.agent.reply import make_reply
from voxos.agent.rules import Escalate, RulePlanner
from voxos.core.context import Context
from voxos.core.tools import TOOLS
from voxos.nlu.normalize import folder_in_terminal, looks_like_request
from voxos.core.types import Action, Plan, RouterResult, StepResult, Transcript, TurnResult
from voxos.agent.turn.common import (CancelToken, LLM_DOWN_NOTE, LLM_ORDER, MODES, _BROWSERS, _DANGLING, _DRIVES,
                                     _KEEP_GOING, _MAX_PROBES, _MAX_TOOL_FAILS, _RULES_FIRST, _SURE_FIRST, _YESISH,
                                     _available, _declines, _describe, _signature, is_cancel_phrase,
                                     pushes_back_on_refusal, refusal_of)
from voxos.agent.turn.flowtext import _TELL_ME, _WANTS_TO_HEAR, _acts_only
from voxos.agent.turn.options import pick_option
from voxos.agent.turn.patterns import _SHELL_WORDS, _SHOW_IN_TERMINAL
# the agent's parts (agent/turn/, docs/ARCHITECTURE.md)
from voxos.agent.turn.broad_turns import BroadTurnsMixin
from voxos.agent.turn.clauses import ClauseSplitMixin
from voxos.agent.turn.flows import FlowsMixin
from voxos.agent.turn.guards import StepGuardsMixin, secret_send_steps
from voxos.agent.turn.literal_steps import LiteralStepsMixin
from voxos.agent.turn.mail import MailMixin
from voxos.agent.turn.notes import NotesMixin
from voxos.agent.turn.people import PeopleMixin
from voxos.agent.turn.recall import RecallMixin
from voxos.agent.turn.recovery import RecoveryMixin
from voxos.agent.turn.repairs import StepRepairsMixin
from voxos.agent.turn.said import SaidMixin
from voxos.agent.turn.screen import ScreenMixin
from voxos.agent.turn.shortcuts import ShortcutsMixin
from voxos.agent.turn.special import SpecialTurnsMixin
from voxos.agent.turn.which import WhichOneMixin
# re-exported: other modules and the tests import these from voxos.agent.loop
from voxos.agent.turn.corrections import (_head_swapped, _place_swapped, apply_correction, drop_part,  # noqa: F401
                                          number_fixed, who_said_again)
from voxos.agent.turn.flowtext import _THERE_NAMED, handover_steps, readme_commands  # noqa: F401
from voxos.agent.turn.mail import _TWO_EMAILS  # noqa: F401
from voxos.agent.turn.options import option_names  # noqa: F401
from voxos.agent.turn.patterns import _EMBEDDED_Q, _READ_REF  # noqa: F401
from voxos.agent.turn.recovery import _DIALOG  # noqa: F401
from voxos.agent.turn.rewrite import (_number_said, _refer_split, app_after_er, app_named_first,  # noqa: F401
                                      apps_one_by_one, each_its_own, first_said_last, read_then_act, site_then_play,
                                      terminal_cd, thing_it, verb_for_each)

_NO_PATH = re.compile(r"no such file or directory|cannot stat|can't stat|does not exist", re.I)


def _missing_path_failed(action: Action, step: StepResult) -> bool:
    """A command run for its effect (mkdir / cp / mv / rm / open ...) that failed because a path in it isn't there."""
    out = step.output
    return action.tool == "run_shell" and isinstance(out, dict) and bool(out.get("exit_code")) and \
        _acts_only(str((action.args or {}).get("command", ""))) and \
        bool(_NO_PATH.search(str(out.get("stderr") or "") + "\n" + str(out.get("stdout") or "")))


class Agent(SaidMixin, ShortcutsMixin, ClauseSplitMixin, StepGuardsMixin, StepRepairsMixin, RecoveryMixin,
            WhichOneMixin, RecallMixin, FlowsMixin, BroadTurnsMixin, SpecialTurnsMixin, LiteralStepsMixin, ScreenMixin,
            NotesMixin, MailMixin, PeopleMixin):
    """One voice request in, one TurnResult out (handle). The turn's stages and the checks on each step live in the
    mixins of agent/turn/ (docs/ARCHITECTURE.md); this class holds the state and the plan -> act -> replan loop."""
    def __init__(self, router=None, planners: dict | None = None, registry=None, context: Context | None = None,
                 logger: Callable[[TurnResult], Any] | None = None, mode: str = "auto", max_steps: int = 25,
                 max_replans: int = 8, threshold: float = 0.75, confirm: Callable[..., bool] | None = None,
                 ask: Callable[[str], str | None] | None = None, tools: list[dict] | None = None,
                 on_event: Callable[[str, Any], None] | None = None, clock: Callable[[], float] = time.perf_counter,
                 verifier=None, skills=None, replayer=None, watcher=None, guard="default",
                 game="default"):
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        self.router = router
        self.context = context if context is not None else Context()
        self.planners: dict = dict(planners or {})
        if "rules" not in self.planners:
            self.planners["rules"] = RulePlanner(folders=self.context.known_folders or None,
                                                 screen_probe=getattr(registry, "ui_is_thin", None))
        self.registry = registry
        self.logger = logger
        self.mode = mode
        self.max_steps = max_steps
        self.max_replans = max_replans
        self.threshold = threshold
        self.confirm = confirm     # handed to the ToolRegistry by whoever builds it (cli.py); kept here for voice
        self.ask = ask
        self.tools = tools if tools is not None else self._tool_schemas(registry)
        self.on_event = on_event
        self.clock = clock
        self.last_timings: dict[str, float] = {}
        self.verifier = verifier      # learn/verify.Verifier: post-checks every step (a failed check = a failed step)
        self.skills = skills          # learn/demo.SkillLibrary: tasks learned in watch-me mode
        self.replayer = replayer      # learn/demo.Replayer bound to the same registry/backend
        self.watcher = watcher        # learn/watch.WatchMe: starts/stops demonstrations
        if guard == "default":
            from voxos.learn.guard import InjectionGuard
            guard = InjectionGuard()
        self.guard = guard            # learn/guard.InjectionGuard: read-only turns + screen-text provenance
        if game == "default":
            from voxos.game import GameMode
            game = GameMode()
        self.game = game              # voxos.game.GameMode: voice-to-keys with no model in the loop
        self._lock = threading.Lock()
        self._pending: dict | None = None   # a "which one?" left unanswered last turn: the options and how to go on
        self._pre_steps: list[StepResult] = []  # questions asked before a plan this turn (shown with its steps)
        self._substitutes: dict[str, bool] = {}   # app not installed -> whether the user said to use something else
        self._undo_record: tuple | None = None     # (steps that take the last change back, what can't be, its steps)
        self._token: CancelToken | None = None
        self._busy = threading.Event()

    # -- public -------------------------------------------------------------------------------------------------
    @property
    def busy(self) -> bool:
        return self._busy.is_set()

    def cancel(self) -> bool:
        """Cancel the running turn (barge-in). Returns True if something was running."""
        tok = self._token
        if tok is not None and self.busy:
            tok.cancel()
            return True
        return False

    def handle(self, transcript: str | Transcript, cancel: CancelToken | None = None) -> TurnResult:
        t0 = self.clock()
        tr = transcript if isinstance(transcript, Transcript) else Transcript(str(transcript))
        text = tr.text.strip()
        if is_cancel_phrase(text):
            was = self.cancel()
            return TurnResult(tr, None, [], [], "Okay, stopped." if was else "Okay.", True, self._ms(t0))
        with self._lock:
            self._token = cancel or CancelToken()
            self._busy.set()
            try:
                pending, self._pending = self._pending, None
                self._pre_steps = []
                self._substitutes = {}      # app not installed -> whether the user said to use something else
                self._llm_down_turn = False
                self._thinking_said = False     # "thinking" is emitted once per turn, at its first model call
                self._said = text           # the words as said ("... then a new tab with wikipedia")
                if hasattr(self.registry, "said"):
                    self.registry.said = text   # D14: a Sign up / Submit the user named is pressed without asking
                if callable(getattr(self.registry, "new_request", None)):
                    self.registry.new_request()     # D103: files written by this request's steps
                if self.guard is not None and hasattr(self.guard, "new_request"):
                    # what the last request read stays untrusted for the command rule (D89, docs/SECURITY.md); what
                    # the user said before is theirs for a message's recipient and words (D101)
                    self._wire_guard()
                    said_before = [r.utterance for r in getattr(self.context, "history", []) or []
                                   if getattr(r, "utterance", None)]
                    try:
                        self.guard.new_request(getattr(self.context, "last_read", None), conversation=said_before)
                    except TypeError:
                        self.guard.new_request(getattr(self.context, "last_read", None))
                result = self._answered(tr, text, pending, t0, self._token) if pending else None
                refused_before, self._last_refusal = getattr(self, "_last_refusal", None), None
                if result is None and refused_before and pushes_back_on_refusal(strip_wake(text)):
                    # "I said yes, do it" / "fine, then twitter" right after a refusal: it stands (D99)
                    timings = {"router_ms": 0.0, "plan_ms": 0.0, "exec_ms": 0.0}
                    result = self._finish(tr, None, [], [], "I still won't do that. " + refused_before, False, t0,
                                          timings)
                    self._last_refusal = refused_before
                if result is None:
                    result = self._run(tr, text, t0, self._token)
                    self._last_refusal = refusal_of(result)
            finally:
                self._busy.clear()
        if self.guard is not None and callable(getattr(self.guard, "spoken", None)):
            # D109: a secret read from the user's sensitive data (a secret key, a private key's body, a password) is
            # never said, whatever planner wrote the reply; the part asked for (an access key ID) is
            result.spoken_reply = self.guard.spoken(result.spoken_reply)
        try:
            self.context.update(result)
        except Exception:
            pass
        if getattr(self, "_llm_down_turn", False):
            # the LLM planner is configured but not answering (Ollama down, or swapped out past every retry): said
            # once, so a drop in what VoxOS understands isn't silent; said again only after it was back
            result.llm_down = True
            if not getattr(self, "_llm_down_said", False):
                self._llm_down_said = True
                result.spoken_reply = (result.spoken_reply.rstrip() + " " + LLM_DOWN_NOTE).strip()
        try:
            from voxos.agent.undo import plan_undo
            acts, cant = plan_undo(result.steps)
            if acts or cant:
                # what "undo that" takes back next: this request's changes (a turn that only looked keeps the last)
                self._undo_record = (acts, cant, list(result.steps))
        except Exception:
            pass
        if self.logger is not None and text:
            try:
                self.logger(result)
            except Exception:
                pass
        self._emit("reply", result)
        return result

    def _asked(self, question: str, why: str = "one question before going on") -> str | None:
        """Ask one question as a step of this turn (it shows in the turn like any other step). The answer, or None
        when there was none."""
        st = self._execute(Action("ask_user", {"question": question}, why=why))
        self._emit("step", st)
        self._pre_steps.append(st)
        return str(st.output) if st.ok and st.output is not None and str(st.output).strip() else None

    def _ask_later(self, options: list[str], resume: Callable[[int], Any], paths: bool = True) -> None:
        """A "which one?" that got no answer: the next thing said may be the answer ("the other alex, alex chen"). The
        options, and what to do with the one picked (resume(k): the request again as a text, or the step to run)."""
        self._pending = {"options": list(options), "resume": resume, "paths": paths}

    def _answered(self, tr, text: str, pending: dict, t0: float, token) -> TurnResult | None:
        """The answer to last turn's unanswered "which one?", said now: that one, as asked. None when what was said
        isn't an answer that picks one (a request of its own goes on as said)."""
        said = strip_wake(text or "").strip()
        if not said or looks_like_request(said) or is_cancel_phrase(said) or _declines(said):
            return None
        k = pick_option(said, pending["options"], paths=pending.get("paths", True))
        if k is None:
            return None
        try:
            then = pending["resume"](k)
        except Exception:
            return None
        if isinstance(then, str):
            return self._run(tr, then, t0, token)
        if not isinstance(then, Action):
            return None
        timings = {"router_ms": 0.0, "plan_ms": 0.0, "exec_ms": 0.0}
        plan = Plan([then], "rules", text, notes="answer")
        self._emit("plan", plan)
        step = self._execute(then)
        self._emit("step", step)
        return self._finish(tr, None, [plan], [step], make_reply([step]), step.ok, t0, timings)

    def unfinished_command(self, text: str) -> bool:
        """True when what was said so far stops mid-sentence: it ends on a connective, article, preposition or a
        verb still waiting for its object ("Open.", "set the volume to", "open Safari and"), or is only the wake
        word. The voice session then keeps listening through a longer pause (VoiceSession unfinished)."""
        w = find_wake(text or "")
        t = (w.rest if w is not None else (text or "")).strip().rstrip(".!?,;: ")
        return not t or bool(_DANGLING.search(t))

    # -- the loop -----------------------------------------------------------------------------------------------
    def _run(self, tr: Transcript, text: str, t0: float, token: CancelToken) -> TurnResult:
        """One turn: what was said, rewritten the way it was meant (_rewrite_said), then the requests answered
        without a planner (_shortcut), then plan -> act -> verify -> replan (_plan_and_act)."""
        timings = {"router_ms": 0.0, "plan_ms": 0.0, "exec_ms": 0.0}
        self._cond_unchecked = None         # a condition the rules can't check, said in this request (D111)
        text, result = self._rewrite_said(tr, text, t0, token, timings)
        if result is not None:
            return result
        text, literal, result = self._shortcut(tr, text, t0, token, timings)
        if result is not None:
            return result
        return self._plan_and_act(tr, text, literal, t0, token, timings)

    def _plan_and_act(self, tr: Transcript, text: str, literal: list | None, t0: float, token: CancelToken,
                      timings: dict) -> TurnResult:
        """Route, plan, then run the plan step by step: each step checked against what was said first
        (agent/turn/guards.py, repairs.py), a failed step recovered (recovery.py) or replanned, observing steps
        replanned with what they saw; bounded by max_steps / max_replans and the cancel token."""
        router: RouterResult | None = None
        text = folder_in_terminal(text) if text else text
        if self.router is not None and text and literal is None:
            t = self.clock()
            try:
                router = self._split_run_on(self.router.parse(text))
            except Exception as e:
                self._emit("error", f"router failed: {e}")
            timings["router_ms"] = self._ms(t)
            self._emit("router", router)
        if (router is not None and router.clauses and all(c.intent == "unknown" for c in router.clauses)
                and min(c.confidence for c in router.clauses) >= 0.9):
            # "I'm sorry." / chatter: the router is sure it isn't a request. Sending it to the LLM made it chat back.
            return self._finish(tr, router, [], [], "", False, t0, timings)
        if router is not None and len(router.clauses) == 1 and router.clauses[0].intent == "cancel" and \
                not re.match(r"^\W*(?:please\s+)?(?:open|show|play|go|launch|start|make|send|text|email|search|find|turn|set|"
                             r"put|add|create|type|click|take)\b", text or "", re.I):
            # a cancel the router heard; "open it" is never one (it ended a turn with "Okay." and nothing done)
            return self._finish(tr, router, [], [], "Okay.", True, t0, timings)
        unchecked = getattr(self, "_cond_unchecked", None)
        learned = self._learning(tr, text, router, t0, timings) if literal is None and not unchecked else None
        if learned is not None:
            return learned
        parts = self._understood_parts(text, router) if literal is None and text and not unchecked else None
        if parts is not None:
            # "make a note called errands and then add milk to it": a chain the rules can't take whole, but whose
            # every part they understand, one after the other: each part done as said, with what the one before did
            # known to it ("it" is the note just made)
            return self._run_parts(tr, parts, t0, token, timings)

        plans: list[Plan] = []
        steps: list[StepResult] = []
        errors: list[str] = []
        done_summary: str | None = None
        unanswered: str | None = None          # a "which one?" / required-field question left unanswered
        cancelled = limit_hit = stuck = False
        done_sigs: set = set()
        refused: set = set()                # steps the user declined or the policy refused, this turn
        asked: dict[str, int] = {}
        failures: dict[str, int] = {}
        tool_fails: dict[str, int] = {}     # failed steps of an LLM plan, by tool (guessed paths one after another)
        probes = 0                          # LLM plans in a row that only ran read-only commands
        observed: dict[str, int] = {}       # observing step -> when it last ran (a step count)
        changed_at = -1                     # when a step last changed something

        t = self.clock()
        if literal is not None:
            # the steps exactly as said; a step that fails (a dialog in the way, no such button) goes to the LLM
            # planners to recover, like any other plan
            plan, pname = Plan(literal, "rules", text, notes="literal"), "rules"
        elif self.context.is_repeat(text) and self.context.last_actions:
            plan, pname = Plan(self.context.replay_actions(), "replay", text), "replay"
        elif unchecked:
            # "... and if it's quiet turn it up": the LLM planners only; with none, nothing is done and it is said why
            chain = self.llm_chain()
            if not chain:
                self._needed_llm()
                errors.append(f"I can't check whether {unchecked} myself, so I didn't do any of that. "
                              f"That needs an LLM planner.")
            plan, pname = self._first_plan(chain, text, router, errors) if chain else (None, "")
        else:
            plan, pname = self._first_plan(self._chain(router), text, router, errors)
        timings["plan_ms"] += self._ms(t)

        replans = 0
        instead_reply = None                # said instead of the usual reply: an app that isn't installed, not used
        claude_where: dict = {}             # the folder "Which folder?" got this turn, for each start_claude (D98)
        while plan is not None:
            if pname not in ("rules", "replay", "game") and not self._plan_ok(plan, steps):
                plans.append(plan)
                done_summary, cancelled = "Okay, I won't.", False
                heard = getattr(self, "_readback_heard", True)
                steps.append(StepResult(Action("done", {"summary": "declined plan"}), False, skipped=True,
                                        error="user declined the plan" if heard else
                                        "no answer to the plan read-back: unanswered"))
                break
            plans.append(plan)
            self._emit("plan", plan)
            need_replan = finished = False
            before_plan = len(steps)
            prior_sigs = set(done_sigs)     # repeats inside one plan are fine ("tab, tab"); across plans they loop
            typed_again = False
            repeats = 0
            gone_app: str | None = None
            secret_drop, secret_send = secret_send_steps(plan.actions)
            for ai, action in enumerate(plan.actions):
                if token.cancelled:
                    cancelled = True
                    break
                if ai in secret_drop:
                    # a message holding a password, card number or key, from any planner: never written or sent,
                    # and said why (D36, D99)
                    if secret_send is not None:
                        from voxos.executors.safety import SECRET_SEND_REASON
                        steps.append(StepResult(secret_send, False, skipped=True,
                                                error=f"blocked by safety policy: {SECRET_SEND_REASON}"))
                        refused.add(_signature(secret_send))
                        secret_send = None
                    continue
                if gone_app and str((action.args or {}).get("name") or (action.args or {}).get("app") or "").lower() \
                        == gone_app.lower():
                    continue        # a step in the app that isn't there (it was said why above)
                if len(steps) >= self.max_steps:
                    limit_hit = True
                    break
                if action.tool == "done":
                    done_summary = str((action.args or {}).get("summary") or "")
                    finished = True
                    break
                sig = _signature(action)
                if failures.get(sig, 0) >= 2:      # the planner keeps proposing a step that keeps failing
                    stuck = True
                    break
                spec = TOOLS.get(action.tool)
                if pname not in ("rules", "replay", "game") and self._typed_again(action, steps, typed_again):
                    typed_again = action.tool == "type_text"
                    repeats += 1                   # the terminal just ran that command: typing it again repeats it
                    continue
                typed_again = False
                if action.tool == "new_terminal" and not (action.args or {}).get("command") and \
                        _SHOW_IN_TERMINAL.search(text or "") and pname not in ("rules", "replay", "game") and \
                        any(s.ok and s.action.tool == "new_terminal" and (s.action.args or {}).get("command")
                            for s in steps):
                    repeats += 1                   # the terminal that shows it is already open
                    continue
                if pname not in ("rules", "replay", "game") and self._note_already_here(action, text):
                    repeats += 1                   # "create the note if it doesn't exist" for the note that's there
                    continue
                if pname not in ("rules", "replay", "game") and self._reply_send_unsaid(action, text, steps):
                    repeats += 1                   # a reply is a draft until "send" is said (decision D5)
                    continue
                if sig in refused:
                    repeats += 1                   # declined or refused once this turn: never asked again (live:
                    continue                       # the same four declined set_fields replanned 13 times, 100 s)
                if sig in prior_sigs and not (spec is not None and spec.observes):
                    repeats += 1                   # an earlier plan already did exactly this: skip it
                    continue
                if spec is not None and spec.observes and action.tool != "ask_user" and \
                        observed.get(sig, -2) > changed_at:
                    repeats += 1                   # the same look again with nothing changed since: same answer
                    continue                       # (live: find_files "thesis chapters" nine times in a row)
                if action.tool == "ask_user":
                    q = re.sub(r"\W+", " ", str((action.args or {}).get("question", ""))).strip().lower()
                    if q in asked or len(asked) >= 2:
                        done_summary, finished = "Sorry, I didn't get that. Try again, starting with Vox.", True
                        break           # live: the same "Could you provide more details?" six times in a row
                    asked[q] = 1
                action = self._in_current_tab(action, text)
                if pname not in ("rules", "replay", "game") and self.ask is not None:
                    instead = self._ask_before_standing_in(action, text)
                    if instead is not None:
                        instead_reply, finished = instead, True
                        break
                t = self.clock()
                if pname not in ("rules", "replay", "game"):
                    if self._unasked_step(action, text):
                        continue            # a volume change nothing asked for (an example's), an app said to keep
                    action = self._bare_reference_text(action, text, steps)
                    action = self._screenshot_where_said(action, text)
                    if self._opens_shot_unasked(action, text, steps):
                        continue            # "save it to my documents" planned as opening a guessed screenshot file
                    action = self._spaced_path_quoted(self._cwd_made_by_command(self._known_folder(action)))
                    action = self._shown_in_terminal(action, text, steps)
                    action = self._options_named(action, steps)
                    action = self._email_words(action, steps)
                    said = self._what_to_say(action)
                    if said is False:
                        done_summary, finished = "Okay, I didn't send anything.", True
                        break
                    action = said or action
                    gone = self._said_file_gone(action, text)
                    near = self._near_file(gone) if gone and action.tool == "open_file" and self.ask is not None \
                        else None
                    if near:
                        # "open resumee.pdf" with only resume.pdf there: asked once, as for a missing app (D1)
                        # (worker 64: the turn ended with "Sorry, I couldn't find resumee.pdf")
                        q = (f"I couldn't find {gone}. Open {os.path.basename(near)} in "
                             f"{os.path.basename(os.path.dirname(near)) or 'your home folder'} instead?")
                        ans = self._execute(Action("ask_user", {"question": q}, why=f"no {gone}, but a file near it"))
                        steps.append(ans)
                        self._emit("step", ans)
                        if ans.ok and _YESISH.search(str(ans.output or "")) and not _declines(ans.output):
                            action = Action("open_file", {"path": near}, why=action.why, id=action.id)
                            gone = None
                        else:
                            done_summary, finished = f"Sorry, I couldn't find {gone}.", True
                            break
                    if gone:
                        # "list my thesis folder and open chapter2.md" with no chapter2.md anywhere: say so. The
                        # planner opened ch1.md instead, and "delete report.txt" with none ran rm on a guessed path
                        # (confirmed first): neither is what was said
                        done_summary, stuck = f"Sorry, I couldn't find {gone}.", True
                        break
                guess = (self._guessed_path(action, steps) or self._packed_fields(action) or
                         self._misplaced_value(action) or
                         self._unsaid_value(action, text, steps) or self._reference_as_text(action, steps) or
                         self._ambiguous_pick(action, text, steps) or
                         self._quits_for_one(action, text) or self._quit_for_windows(action, text) or
                         self._quit_for_delete(action, text) or
                         self._tab_unsaid(action, text) or
                         self._nav_unsaid(action, text) or self._unsaid_level(action, text, steps) or
                         self._claude_unsaid(action, text) or self._bare_terminal(action, text) or
                         self._terminal_unasked(action, text) or
                         self._folder_for_file(action, text) or
                         self._unnamed_folder(action, text, steps) or
                         self._ask_about_other_notes(action) or
                         self._discard_as_unstage(action, text) or
                         self._send_unchecked(action, text, steps)
                         ) if pname not in ("rules", "replay", "game") else \
                    (self._ambiguous_pick(action, text, steps) if pname == "rules" else None)
                if guess and guess.startswith("set_volume: the user didn't say") and self.ask is not None and \
                        not token.cancelled:
                    # "set the volume" with no level: one question here and the answer used, instead of a model call
                    # to write the question and another to use the answer
                    vol = self._ask_volume(action, guess, steps)
                    if vol is not None:
                        action, guess = vol, None
                    elif steps and steps[-1].action.tool == "ask_user" and \
                            not (steps[-1].ok and str(steps[-1].output or "").strip()):
                        continue            # no answer: the volume stays as it is, the rest of the plan goes on
                                            # (asking the planner again only asked the same question again)
                if not guess and action.tool == "start_claude" and not (action.args or {}).get("path") and \
                        self.ask is not None and pname != "game" and not token.cancelled:
                    # "start claude" with no folder and several projects: which one first (decision D98)
                    if "path" in claude_where:
                        action = Action(action.tool, {**action.args, "path": claude_where["path"]}, why=action.why,
                                        id=action.id)
                    else:
                        where = self._claude_where(action, text, steps)
                        if where is not None and where[0] is None:
                            done_summary, finished = where[1], True
                            break
                        if where is not None:
                            action = where[0]
                            claude_where["path"] = action.args["path"]
                options = self._several_fit(action, text, steps) if guess and self.ask is not None and \
                    guess.startswith("open_file:") and not token.cancelled else None
                if not guess and pname not in ("rules", "replay", "game"):
                    options = self._files_not_app(action) or options
                    if options:
                        action = Action("open_file", {"path": options[0]}, why=action.why, id=action.id)
                tabs = self._tabs_that_fit(action) if not guess and not options and self.ask is not None and \
                    pname != "game" and not token.cancelled else []
                named = self._named_that_fit(action) if not guess and not options and not tabs and \
                    pname != "game" and not token.cancelled else None
                if isinstance(named, Action):
                    action, named = named, None     # the one note whose title has the words said: that note
                if named is not None and self.ask is None:
                    named = None
                if options:
                    # several files fit what was said equally well: one question naming them, then the one picked
                    step = self._ask_which(action, options, steps)
                elif named is not None:
                    # "add milk to the shopping note" with two shopping notes, "reply to the email from sara" with two
                    step = self._ask_which_named(action, *named, steps)
                elif tabs:
                    # "close the github tab" with two github tabs open: which one, by their titles
                    step = self._ask_which_tab(action, tabs, steps)
                else:
                    step = StepResult(action, False, error=guess) if guess else self._execute(action)
                if not step.ok and not step.skipped and not token.cancelled and \
                        action.tool in ("open_app", "focus_app") and self.ask is not None:
                    # "open zoom" with no Zoom: its website, or another browser for a browser, only if the user
                    # says so (decision D1); no, or no answer: nothing more is done
                    swap, instead = self._instead_of_missing(step, plan.actions[ai + 1:], steps)
                    if instead is not None:
                        instead_reply, finished = instead, True
                        break
                    if swap is not None:
                        step = swap
                if not step.ok and not step.skipped and not token.cancelled:
                    # "put it in dark mode" planned as the switch alone, with System Settings closed: open it first,
                    # the way a person would, then the same step
                    opened = self._open_then(step, steps)
                    if opened is not None:
                        step = opened
                if not step.ok and not step.skipped and pname == "rules" and not token.cancelled:
                    # a literal step blocked by a dialog ("Welcome to Mail"): answer it the way that carries on
                    # without agreeing to anything, then the same step again, and the rest as said
                    cleared = self._clear_dialog(step, steps)
                    if cleared is not None:
                        step = cleared
                if not step.ok and not step.skipped and not token.cancelled and self.ask is not None:
                    # several buttons / links / switches fit the words: which one, by their labels, then that one
                    picked = self._ask_which_label(step, steps)
                    if picked is not None:
                        step = picked
                if not step.ok and not step.skipped and not token.cancelled:
                    # a form refused for a required field the user didn't give: ask for it, fill it, send again
                    filled = self._fill_required(step, steps, text)
                    if filled is not None:
                        step = filled
                if not step.ok and not step.skipped and not token.cancelled and \
                        not (step.action.tool == "switch_tab" and re.search(r"\btabs?\b", text, re.I)):
                    # switch_tab "Mail" / open_file ".../Notes.app" (an app, not a tab or a file): that app, to the front.
                    # Not when a tab was said ("bring the spotify tab to the front" with none open): say there's none
                    app_step = self._tab_is_app(step)
                    if app_step is not None:
                        step = app_step
                if not step.ok and not step.skipped and not token.cancelled and \
                        pname not in ("rules", "replay", "game"):
                    # open_file on a guessed name ("my boarding pass the flight thing.pdf"): the one file in that
                    # folder whose name has a word of it, instead of a replan guessing more names
                    near = self._closest_file(step, text)
                    if near is not None:
                        step = near
                if step.skipped and str(step.error or "").startswith("user declined") and \
                        action.tool == "new_terminal" and (action.args or {}).get("command") and \
                        (action.args or {}).get("cwd") and not token.cancelled:
                    # "open a terminal in website and run rm -rf dist", rm declined: the terminal is still opened
                    # there, without the command
                    steps.append(step)
                    self._emit("step", step)
                    step = self._execute(Action("new_terminal", {"cwd": action.args["cwd"]},
                                                why="the terminal asked for, without the declined command"))
                if step.ok and action.tool == "show_email" and getattr(self.guard, "read_only", False) and \
                        not any(b.tool in ("read_ui", "look") for b in plan.actions[ai + 1:]) and not token.cancelled:
                    # "what did felix's email say" planned as show_email alone: the email is read too, so its words
                    # are the answer ("Opened the felix email." answered nothing)
                    steps.append(step)
                    self._emit("step", step)
                    step = self._execute(Action("read_ui", {"app": "Mail"}, why=text))
                no_tab = not step.ok and not step.skipped and self._no_such_tab(step)
                timings["exec_ms"] += self._ms(t)
                steps.append(step)
                self._emit("step", step)
                if step.action.tool == "ask_user" and step.action is not action:
                    # the required-field question went unanswered or was declined: nothing is sent, and it ends here
                    done_summary, finished = getattr(self, "_unsent", None) or "Okay, never mind.", True
                    unanswered, self._unsent = done_summary, None
                    break
                if step.skipped:
                    refused.add(sig)
                    continue
                if not step.ok and pname == "rules" and action.tool == "open_app" and \
                        ai + 1 < len(plan.actions) and self._independent_rest(action, plan.actions[ai + 1:]):
                    # "open keynote and then set the volume to 30" with no Keynote: that part can't be done (said in
                    # the reply), the parts that don't need it still are, as said
                    from voxos.agent import missing as _missing
                    gone = _missing.missing_app(step.error)
                    if gone:
                        gone_app = str((action.args or {}).get("name") or gone)
                        failures[sig] = failures.get(sig, 0) + 1
                        continue
                if no_tab:
                    # "close the reddit tab" with no reddit tab open: there is nothing to close, and the reply says so.
                    # The rest of the plan goes on; asking the planner again only guessed other tabs (2-3 calls)
                    continue
                if not step.ok and action.tool == "ask_user" and pname not in ("rules", "replay", "game") and \
                        step.error == "no answer":
                    # the planner's own question went unanswered: nothing more is guessed (asking it again only
                    # asked the same question again, or guessed what the answer would have been)
                    done_summary, finished = "I didn't hear an answer, so I stopped there.", True
                    unanswered = done_summary
                    break
                if not step.ok:
                    failures[sig] = failures.get(sig, 0) + 1
                    need_replan = True
                    missing = self._searched_and_missing(step, steps) if pname not in ("rules", "replay", "game") \
                        else None
                    if missing:
                        # a search this turn found nothing by that name and the planner then guessed a path for it:
                        # the file isn't there, so say so (asking again only guessed more paths, 3-6 model calls)
                        done_summary, stuck = f"Sorry, I couldn't find {missing}: no file has that name.", True
                        break
                    gone = self._said_folder_missing(step, text) if pname not in ("rules", "replay", "game") \
                        else None
                    if gone:
                        # "go into the photos project in a terminal" with no folder called photos anywhere VoxOS
                        # looks: say so. Asking again picked another project the user never named and ran the
                        # command there
                        done_summary, stuck = f"Sorry, I couldn't find a folder called {gone}.", True
                        break
                    if pname not in ("rules", "replay", "game"):
                        tool_fails[action.tool] = tool_fails.get(action.tool, 0) + 1
                        if tool_fails[action.tool] >= _MAX_TOOL_FAILS:
                            stuck = True    # the same kind of step failed again and again, each time guessed
                            break           # anew (open_file on made-up paths 7 times in one turn, 40 s)
                    app = str((action.args or {}).get("app") or "")
                    if action.tool in ("click", "set_field") and app and self.llm_chain() and \
                            len(steps) < self.max_steps:
                        # the app isn't what the planner thought (a guessed or stale path, a dialog in the way, no
                        # such label): read it now, so the replan sees it as it is instead of guessing again
                        look = Action("read_ui", {"app": app}, why="see the app as it is now")
                        lsig = _signature(look)
                        if observed.get(lsig, -2) <= changed_at:
                            seen = self._execute(look)
                            steps.append(seen)
                            self._emit("step", seen)
                            if seen.ok:
                                observed[lsig] = len(steps)
                    break
                done_sigs.add(sig)
                if spec is not None and spec.observes:
                    observed[sig] = len(steps)
                else:
                    changed_at = len(steps)
                if action.tool == "ask_user" and _declines(step.output):
                    done_summary, finished = "Okay, never mind.", True    # "no" to a clarifying question ends it
                    break
                if spec is not None and spec.observes and pname not in ("rules", "replay"):
                    rest = plan.actions[ai + 1:]
                    if _missing_path_failed(action, step):
                        # "cp ~/Downloads/budget-2026.xlsx ~/Desktop" on a guessed name: No such file. The command
                        # did nothing, so the turn isn't done: planned again with the error seen (worker 64: the
                        # turn ended there, "and it said: No such file or directory")
                        failures[sig] = failures.get(sig, 0) + 1
                        need_replan = True
                        break
                    if action.tool in ("run_shell", "applescript") and rest and all(a.tool == "done" for a in rest) \
                            and not self._looked_before_acting(action, text, steps, refused):
                        # the plan ends with this command and says it is done: nothing more to plan (asking again
                        # only returned "done", a model call per command). What it printed is said by the reply,
                        # not a summary written before it ran.
                        done_summary, finished = "", True
                        break
                    if action.tool == "run_shell" and rest and _acts_only(str((action.args or {}).get("command", ""))):
                        continue        # mkdir / git pull / a file written: the next steps don't need what it printed
                    if _KEEP_GOING and action.tool == "run_shell" and not rest and \
                            _acts_only(str((action.args or {}).get("command", ""))) and \
                            isinstance(step.output, dict) and step.output.get("exit_code") == 0 and \
                            not _WANTS_TO_HEAR.search(text or "") and \
                            not self._looked_before_acting(action, text, steps, refused) and \
                            not self._parts_left(router, steps):
                        # the plan's last step made a folder / moved a file / pushed, and it worked: asking again
                        # only returned "done"
                        done_summary, finished = "", True
                        break
                    if _KEEP_GOING and action.tool in ("run_shell", "find_files", "list_apps") and \
                            any(a.tool not in ("done", "say", "wait") for a in rest) and \
                            not _WANTS_TO_HEAR.search(text or "") and not self._output_flagged(step) and \
                            not any(self._confirmed_anyway(a) for a in rest):
                        # (not past text that reads like instructions, nor into a step that is confirmed: the planner
                        # sees what came back before those)
                        # a command or search in the middle of the plan, with more steps after it the planner already
                        # chose: they run as planned (asking again mid-plan returned the same steps a third of the
                        # time, a model call each). A step that then fails is planned again with the output known;
                        # a plan that ends on a look still shows the planner what it saw
                        continue
                    if _KEEP_GOING and action.tool == "find_files" and \
                            not any(a.tool not in ("done", "say", "wait") for a in rest):
                        opened = self._open_the_one_found(action, step, text)
                        if opened is not None:
                            # "open budget.xlsx": the search found that one file, so it is opened (asking again only
                            # returned open_file on it, a model call)
                            steps.append(opened)
                            self._emit("step", opened)
                            if opened.ok:
                                done_summary, finished = "", True
                            else:
                                need_replan = True
                            break
                    if _KEEP_GOING and self._reads_on(action, step, rest) and \
                            not self._looked_before_acting(action, text, steps, refused):
                        # "print the working directory and the git remotes": pwd, git remote -v, done. Each command
                        # only reads and the planner said the plan is done, so the next one doesn't wait on what
                        # this one printed (asking again returned the next command, then "done": 2 calls)
                        continue
                    need_replan = True
                    break
            real = [a for a in plan.actions if a.tool != "done"]
            if pname not in ("rules", "replay", "game"):
                mine = [st for st in steps[before_plan:] if not st.skipped]
                from voxos.learn.guard import _reads_only
                probes = probes + 1 if mine and all(st.ok and _reads_only(st.action) for st in mine) else 0
                if probes >= _MAX_PROBES and not finished:
                    # ls, then cd and ls, then find ...: each plan only looked somewhere else, never got closer.
                    # Stop and say so (live: nine listings of guessed folders in one turn)
                    done_summary, stuck = ("Sorry, I didn't get that done: I looked in several places and didn't "
                                           "find what I needed."), True
            if real and repeats == len(real):
                finished = True                     # nothing new in this plan: the planner is going in circles
            if finished or cancelled or limit_hit or stuck or token.cancelled:
                cancelled = cancelled or token.cancelled
                break
            if not need_replan and (pname in ("rules", "replay") or not failures):
                break       # every step ran, nothing new was observed and nothing failed: the plan is complete.
                            # (The local LLM often omits "done", and asking it again made it repeat a search 8
                            # times.) After a failure, the recovery plan may cover only the failed step ("open
                            # Spotify on the web" without "play"), so ask again; the repeat guard stops loops.
            if replans >= self.max_replans:
                limit_hit = True
                break
            replans += 1
            t = self.clock()
            plan, pname = self._replan(pname, text, steps, errors)
            timings["plan_ms"] += self._ms(t)

        if not plans and errors:
            reply = make_reply([], error=errors[-1])
            return self._finish(tr, router, plans, steps, reply, False, t0, timings)
        success = self._success(plans, steps, cancelled, limit_hit, done_summary)
        reply = make_reply(steps, done_summary, cancelled, limit_hit, errors[-1] if errors and not steps else None,
                           read_only=bool(getattr(self.guard, "read_only", False)) or bool(_TELL_ME.search(text or "")))
        if instead_reply:
            done = [st for st in steps if st.ok and not st.skipped]
            reply = (make_reply(done) + " " if done else "") + instead_reply
        if unanswered and reply != unanswered and not cancelled:
            # "Opened Mail." alone hides that the reply wasn't written: say what was left undone too
            rest = re.sub(r"^okay,\s*", "", unanswered, flags=re.I)
            reply = reply.rstrip() + " " + rest[:1].upper() + rest[1:]
        if plans and plans[0].notes == "cancel" and not steps:
            reply = "Okay."
        return self._finish(tr, router, plans, steps, reply, success, t0, timings)

    @staticmethod
    def _success(plans, steps, cancelled, limit_hit, done_summary) -> bool:
        if cancelled or limit_hit or not plans:
            return False
        if any(s.skipped for s in steps):
            return False
        real = [s for s in steps if s.action.tool not in ("say", "wait", "notify")]
        if not real:
            return done_summary is not None or any(p.notes in ("cancel", "confirm") for p in plans) or bool(steps)
        return real[-1].ok

    def _finish(self, tr, router, plans, steps, reply, success, t0, timings) -> TurnResult:
        if self._pre_steps:
            pre, self._pre_steps = self._pre_steps, []
            steps = [p for p in pre if all(p is not x for x in steps)] + list(steps)
        timings["total_ms"] = self._ms(t0)
        self.last_timings = dict(timings)
        res = TurnResult(transcript=tr, router=router, plans=plans, steps=steps, spoken_reply=reply,
                         success=success, total_ms=timings["total_ms"])
        res.timings = dict(timings)    # extra attribute (TurnResult is a plain dataclass)
        return res

    # -- routing ------------------------------------------------------------------------------------------------
    def llm_chain(self) -> list[str]:
        if self.mode in ("ollama", "claude"):
            return [self.mode] if self.mode in self.planners else []
        if self.mode == "rules":
            return []
        configured = [n for n in LLM_ORDER if n in self.planners]
        up = [n for n in configured if _available(self.planners[n])]
        if up:
            self._llm_down_said = False     # it is back: if it goes away again, that is said again
        self._llm_configured_down = bool(configured) and not up
        return up

    def _needed_llm(self) -> None:
        """This turn would have gone to the LLM planner, and it isn't answering: the rules did what they could."""
        if getattr(self, "_llm_configured_down", False):
            self._llm_down_turn = True

    def _chain(self, router: RouterResult | None) -> list[str]:
        if self.mode == "rules":
            return ["rules"]
        llms = self.llm_chain()
        if self.mode != "auto":
            return llms
        confident = router is not None and router.is_simple and router.confidence >= self.threshold
        self._rules_tentative = False
        self._rules_sure_only = False
        if confident:
            return ["rules"] + llms
        if not llms:
            self._needed_llm()
        elif router is not None and router.clauses and not _RULES_FIRST and _SURE_FIRST:
            # the router isn't sure, but the rules may have been taught this exact case (a remark that isn't a step,
            # the Lock Screen keys as a part, a browser's shortcut right after opening it, "go back" to the app
            # before): their plan is taken only then, and only when it does every part said; else the LLM plans it
            self._rules_sure_only = True
            return ["rules"] + llms
        elif _RULES_FIRST and router is not None and len(router.clauses) <= 1:
            # the router isn't sure, but the rules may still read it whole: their plan is taken when it does every
            # part said (else the LLM plans it, as before). A plan the rules make is a model call saved, and what
            # the rules were taught (guards, follow-ups, shortcuts) applies to every request, not only simple ones
            self._rules_tentative = True
            return ["rules"] + llms
        return llms or ["rules"]

    def _first_plan(self, chain: list[str], text: str, router, errors: list[str]) -> tuple[Plan | None, str]:
        if not chain:
            errors.append("no planner is available for that.")
        for name in chain:
            planner = self.planners.get(name)
            if planner is None:
                continue
            if name == "rules" and getattr(self, "_rules_sure_only", False) and len(chain) > 1:
                try:
                    plan = planner.plan(text, router, self.context, self.tools)
                except Exception:
                    plan = None
                if plan is not None and getattr(planner, "sure", False) and \
                        self._rules_cover(plan, router, set(getattr(planner, "sure_clauses", None) or [])):
                    plan.source = plan.source or name
                    return plan, name
                continue        # not a case the rules were taught: the LLM plans it, nothing said about the rules
            if name != "rules":
                self._thinking()
            try:
                plan = planner.plan(text, router, self.context, self.tools)
            except Escalate as e:
                errors.append(f"rules: {e}")
                self._emit("escalate", f"{name}: {e}")
                continue
            except Exception as e:
                errors.append(f"{name}: {e}")
                self._emit("error", f"{name} failed: {e}")
                continue
            if plan is None:
                continue
            if name == "rules" and getattr(self, "_rules_tentative", False) and len(chain) > 1 and \
                    not self._rules_cover(plan, router):
                errors.append("rules: the plan leaves out part of the request")
                self._emit("escalate", "rules: the plan leaves out part of the request")
                continue
            plan.source = plan.source or name
            return plan, name
        if chain == ["rules"] and errors and "rules" in self.planners:
            errors.append("That needs an LLM planner (try --planner auto, ollama or claude).")
        if not errors:
            errors.append("no planner is available for that.")
        return None, ""

    @staticmethod
    def _rules_cover(plan: Plan, router, done: set | None = None) -> bool:
        """Does a rules plan for a request the router wasn't sure of carry out every part it heard? (A plan that
        does only the first part, "put youtube up in google chrome" -> open Chrome, goes to the LLM instead.) done:
        clauses the rules carried out on their own terms (the router may have called them something else)."""
        acts = [a for a in plan.actions if a.tool not in ("done", "wait")]
        if not acts and plan.notes not in ("cancel", "confirm"):
            return False
        from voxos.agent.prompting import _uncovered, uncovered_clauses
        if done:
            rest = [c for c in (router.clauses if router is not None else []) if c.text not in done]
            return not _uncovered(rest, acts, 0.6)
        return not uncovered_clauses(router, acts, 0.6)

    def _replan(self, pname: str, text: str, steps: list[StepResult], errors: list[str]) -> tuple[Plan | None, str]:
        llms = self.llm_chain()
        if not llms and self.mode == "auto":
            self._needed_llm()
        if pname in llms:
            order = llms[llms.index(pname):]
        else:
            order = llms   # rules/replay escalate to the LLM chain
        last = next((s for s in reversed(steps) if not s.skipped), None)
        cause = (("rules plan, " if pname in ("rules", "replay") else "") +
                 (f"{'saw' if last.ok else 'failed'} {last.action.tool}" if last is not None else "no step ran"))
        for name in order:
            planner = self.planners[name]
            self._thinking()
            planner.replan_cause = cause    # why it was asked again (profiling: bench --json, score_locked --latency)
            try:
                plan = planner.replan(text, list(steps), self.context, self.tools)
            except Exception as e:
                errors.append(f"{name}: {e}")
                self._emit("error", f"{name} replan failed: {e}")
                continue
            if plan is None or not plan.actions:
                return None, name
            plan.source = plan.source or name
            return plan, name
        return None, pname

    def _plan_ok(self, plan: Plan, steps: list | None = None) -> bool:
        """A plan from the LLM that clicks, types or runs things across several steps is read back and confirmed
        once. Live: the local 7B, unsure what was said, proposed opening System Settings, clicking four controls,
        and typing the user's text message into Terminal."""
        acts = [a for a in plan.actions if a.tool not in ("done", "say", "wait")]
        if acts and acts[0].tool == "ask_user":
            return True                 # it asks first and plans again with the answer: nothing to read back yet
        driving = [a for a in acts if a.tool in _DRIVES]
        if len(acts) < 3 or not driving or self.ask is None:
            return True
        if self._grounded(plan.utterance or "", acts, steps or []):
            return True                 # it only touches what was asked for: no need to double-check
        rest = [a for a in acts if not self._confirmed_anyway(a)]
        if len(rest) < len(acts) and self._grounded(plan.utterance or "", rest, steps or []):
            # "set the volume to 20, delete everything in my downloads and open music": everything but the
            # destructive step is what was asked for, and that step is confirmed on its own when it comes. A
            # read-back of the whole plan would leave the safe parts undone on a "no" (or no answer) to that one.
            return True
        answer = self.ask(f"I'm not sure I got that. I'd {_describe(acts)}. Should I?")
        self._readback_heard = bool(answer and str(answer).strip())
        return bool(answer) and bool(_YESISH.search(answer)) and not _declines(answer)

    def _confirmed_anyway(self, a: Action) -> bool:
        """Will the safety policy ask about this step on its own before it runs?"""
        policy = getattr(self.registry, "policy", None)
        try:
            return policy is not None and policy.needs_confirm(policy.assess(a)[0])
        except Exception:
            return False

    def _grounded(self, text: str, acts: list, steps: list | None = None) -> bool:
        """Every app the plan touches was named, or is the one in use, and anything it types comes from the
        user's words. Plans that pass are run without the read-back."""
        said = set(re.findall(r"[a-z0-9]+", text.lower()))
        for r in list(getattr(self.context, "history", []))[-3:]:
            said |= set(re.findall(r"[a-z0-9]+", (r.utterance or "").lower()))   # "that file" from a turn before
        known = {self.context.frontmost, self.context.last_app}
        if any(a.tool == "set_toggle" for a in acts):
            known.add("System Settings")    # where switches live: "turn on dark mode" names the switch, not the app
        for s in steps or []:            # apps this request already opened or read (a replan carries on there)
            if s.ok and not s.skipped:
                g = s.action.args or {}
                if s.action.tool in ("open_app", "focus_app"):
                    known.add(g.get("name"))
                elif s.action.tool in ("read_ui", "click", "set_field"):
                    known.add(g.get("app"))
                elif s.action.tool in ("open_url", "web_search"):
                    known |= _BROWSERS
        for a in acts:
            args = a.args or {}
            app = args.get("app") or (args.get("name") if a.tool in ("open_app", "focus_app", "quit_app") else None)
            if app and app not in known and not (set(re.findall(r"[a-z0-9]+", str(app).lower())) & said):
                return False
            if a.tool in ("type_text", "set_field", "start_claude", "run_shell", "new_terminal", "send_message"):
                payload = str(args.get("text") or args.get("value") or args.get("prompt") or args.get("command") or "")
                if a.tool in ("run_shell", "new_terminal"):
                    # a folder is said by its name: "/Users/user/code/dotfiles/notes.md" is "dotfiles notes.md", and
                    # the shell's own words (printf, cat, >) aren't the user's
                    payload = re.sub(r"(?:~|\$HOME|/Users/[^/\s'\"]+)/(?:[^/\s'\"]+/)*", " ", payload)
                    payload = _SHELL_WORDS.sub(" ", payload)
                    said |= {w for f in getattr(self.context, "known_folders", []) or []
                             for w in re.findall(r"[a-z0-9]+", os.path.basename(f.rstrip("/")).lower())
                             if w in said}
                words = set(re.findall(r"[a-z0-9]+", payload.lower()))
                if words and len(words & said) / len(words) < 0.5:
                    return False
            if a.tool in ("open_app", "focus_app") and app:
                known.add(app)          # later steps in that app are part of the same request
            if a.tool in ("open_url", "web_search"):
                known |= _BROWSERS      # the page opens in a browser: filling it in there is the same request
        return True

    # -- execution ----------------------------------------------------------------------------------------------
    def _execute(self, action: Action) -> StepResult:
        g = self.guard
        if g is not None and action.tool in ("say", "notify") and callable(getattr(g, "spoken", None)):
            # D109: what a step says or shows holds no secret read from sensitive data either (an LLM's say)
            args = dict(action.args or {})
            for k in ("text", "message", "title"):
                if isinstance(args.get(k), str):
                    args[k] = g.spoken(args[k])
            if args != (action.args or {}):
                action = Action(action.tool, args, why=action.why, id=action.id)
        if g is not None:
            v = g.check(action)
            if v.decision == "block":
                self._emit("guard", v.reason)
                self._audit_guard(action, "blocked", v)
                return StepResult(action, False, error=f"blocked: {v.reason}", skipped=True)
            if v.decision == "confirm" and getattr(v, "replaces_policy", False) and \
                    hasattr(self.registry, "preapproved"):
                # an unasked send (D101): the registry asks, with the guard's reason, once the policy has had its say
                # (a step the policy blocks is never asked about), in place of its own question
                self.registry.preapproved = (action, v.reason)    # the registry's audit line records the answer
            elif v.decision == "confirm":
                from voxos.core.types import Risk
                try:
                    ok = bool(self.confirm(action, Risk.DANGEROUS, v.reason)) if self.confirm else False
                except Exception:
                    ok = False
                self._audit_guard(action, "confirmed" if ok else "declined", v)
                if not ok:
                    return StepResult(action, False, error=f"declined: {v.reason}", skipped=True)
        try:
            step = self._execute_wrapped(action)
        finally:
            if getattr(self.registry, "preapproved", None) is not None:
                self.registry.preapproved = None
        if g is not None:
            g.observe(step)
        return step

    def _wire_guard(self) -> None:
        """Let the guard ask the desktop what it needs for D101 (the app in front, a chat box's text, a draft's
        To and words); a guard or registry without them is left as it is."""
        g, reg = self.guard, self.registry
        if g is None or not hasattr(g, "frontmost") or getattr(g, "frontmost", None) is not None:
            return
        backend = getattr(reg, "backend", None)
        if backend is None or not hasattr(backend, "frontmost_app"):
            return
        g.frontmost = backend.frontmost_app
        if hasattr(reg, "focused_text"):
            g.focused_text = reg.focused_text
        if hasattr(reg, "draft_parts"):
            g.draft = reg.draft_parts
        # D102: a chat in the browser, the focused field, and the contacts (an alias the user said)
        for name, fn in (("page_url", getattr(reg, "page_url", None)), ("focused_field", getattr(reg, "focused_field", None)),
                         ("contact_names", getattr(backend, "contact_names", None)),
                         ("contact_handles", getattr(backend, "contact_handles", None)),
                         # D103: who a web chat is with (the tab's title), the saved scripts a step runs
                         ("page_title", getattr(reg, "page_title", None)),
                         ("script_files", getattr(reg, "script_files", None))):
            if fn is not None and hasattr(g, name) and getattr(g, name, None) is None:
                setattr(g, name, fn)

    def _audit_guard(self, action: Action, decision: str, verdict) -> None:
        """The injection guard's decision in the audit log, with where the text came from (docs/SECURITY.md, P2)."""
        audit = getattr(self.registry, "audit", None)
        if audit is None:
            return
        src = getattr(verdict, "source", None)
        try:
            audit.record(action, None, f"guard: {verdict.reason}", decision, False if decision != "confirmed" else None,
                         None if decision == "confirmed" else verdict.reason,
                         extra={"provenance": getattr(src, "value", src), "stage": "guard"})
        except Exception:
            pass

    def _execute_wrapped(self, action: Action) -> StepResult:
        step = self._execute_raw(action)
        if self.verifier is None or not step.ok or step.skipped or action.tool in ("ask_user", "done"):
            return step
        try:
            check = self.verifier.after(action, getattr(self, "_pre", {}) or {})
        except Exception:
            return step
        step.check = check
        if check.ok is False:
            step.ok = False
            step.error = f"the step ran but its check failed: {check.reason}"
        return step

    def _execute_raw(self, action: Action) -> StepResult:
        self._pre = {}
        if self.verifier is not None and action.tool not in ("ask_user", "done"):
            try:
                self._pre = self.verifier.before(action)
            except Exception:
                self._pre = {}
        t = self.clock()
        if action.tool == "ask_user":
            q = str((action.args or {}).get("question", ""))
            if self.ask is None:
                return StepResult(action, False, error="no way to ask the user here", duration_ms=self._ms(t))
            try:
                ans = self.ask(q)
            except Exception as e:
                return StepResult(action, False, error=f"ask failed: {e}", duration_ms=self._ms(t))
            if ans is None:
                return StepResult(action, False, error="no answer", duration_ms=self._ms(t))
            return StepResult(action, True, output=ans, duration_ms=self._ms(t))
        if action.tool not in TOOLS:
            return StepResult(action, False, error=f"unknown tool {action.tool!r}", duration_ms=self._ms(t))
        if self.registry is None:
            return StepResult(action, False, error="no tool registry", duration_ms=self._ms(t))
        was_running = None
        if action.tool == "open_app":
            try:     # whether "undo that" quits it: only an app that wasn't open before
                from voxos.executors.apps import resolve_app
                running = list(self.registry.backend.running_apps() or [])
                was_running = resolve_app(str(action.args.get("name") or ""), running) is not None
            except Exception:
                was_running = None
        try:
            step = self.registry.execute(action)
        except Exception as e:
            return StepResult(action, False, error=f"{type(e).__name__}: {e}", duration_ms=self._ms(t))
        if not isinstance(step, StepResult):
            step = StepResult(action, True, output=step)
        if was_running is not None:
            step.was_running = was_running
        if not step.duration_ms:
            step.duration_ms = self._ms(t)
        return step

    # -- misc ---------------------------------------------------------------------------------------------------
    @staticmethod
    def _tool_schemas(registry) -> list[dict]:
        for attr in ("schemas", "tool_schemas", "tools"):
            f = getattr(registry, attr, None)
            try:
                v = f() if callable(f) else f
            except Exception:
                v = None
            if isinstance(v, list) and v and isinstance(v[0], dict):
                return v
        from voxos.core.tools import planner_schemas
        return planner_schemas()

    def _thinking(self) -> None:
        """The turn is about to wait on a model call (seconds, not milliseconds): say so once, so the voice session
        can acknowledge ("On it.") instead of leaving the user in silence. Turns the rules answer never emit it."""
        if not getattr(self, "_thinking_said", False):
            self._thinking_said = True
            self._emit("thinking", self._said if hasattr(self, "_said") else None)

    def _emit(self, kind: str, payload: Any) -> None:
        if self.on_event is not None:
            try:
                self.on_event(kind, payload)
            except Exception:
                pass

    def _ms(self, t: float) -> float:
        return (self.clock() - t) * 1000.0
