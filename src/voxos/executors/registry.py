"""ToolRegistry: binds the tool catalogue (core/tools.py) to a Backend, behind the SafetyPolicy.

    reg = ToolRegistry(backend, policy=SafetyPolicy("normal"), confirm=my_confirm, audit=AuditLog(), ask=my_ask)
    reg.tools()                 -> [tool JSON schemas]  (for Claude tool use / the Ollama prompt)
    reg.execute(action)         -> StepResult           (never raises for tool/backend failures)
    reg.new_turn()              -> reset the per-turn action budget

execute(): validate args against the spec -> gather a state hint (label of the element being clicked, the focused
field, the frontmost app, whether a redirect target exists) -> policy.decide() -> BLOCKED: skipped; needs confirm:
confirm(action, risk, reason) -> bool, declined: skipped -> dispatch to the backend (unless dry_run) -> StepResult.
BackendError becomes StepResult(ok=False, error=...). Every call is timed and written to the audit log.

Callbacks:
    confirm(action: Action, risk: Risk, reason: str) -> bool       (None: anything needing confirmation is declined)
    ask(question: str) -> str                                       (for the ask_user tool)
    sleep(seconds: float) -> None                                   (for the wait tool; injectable for tests)

Screen text and tool output are UNTRUSTED: read_ui is wrapped in <untrusted_screen_content app="...">, and any
instruction-like text found by the injection guard is flagged with a note. Nothing returned is ever executed.

Optional backend extensions used when present (both SimBackend and MacBackend implement them):
    new_terminal(command, cwd), start_claude(path, prompt), create_note(title, body), find_files(query),
    focused_element() -> UINode | None, path_exists(path, cwd) -> bool
"""

from __future__ import annotations

import time
from typing import Any, Callable
from urllib.parse import quote_plus

from voxos.core.tools import TOOL_SPECS, TOOLS, ToolSpec
from voxos.core.types import Action, Risk, StepResult
from voxos.executors.audit import AuditLog
from voxos.executors.base import Backend, BackendError, UINode
from voxos.executors.safety import Decision, SafetyPolicy, injection_note

ConfirmFn = Callable[[Action, Risk, str], bool]
AskFn = Callable[[str], str]

MEDIA_SYNONYMS = {"play": "play", "resume": "play", "start": "play", "unpause": "play",
                  "pause": "pause", "stop": "pause",
                  "next": "next", "skip": "next", "forward": "next", "next track": "next",
                  "previous": "previous", "prev": "previous", "back": "previous", "previous track": "previous",
                  "last": "previous"}


class ArgError(ValueError):
    pass


def validate_args(spec: ToolSpec, args: Any) -> dict:
    """Check args against the spec: no unknown args, required present, JSON types right. Returns cleaned args
    (None values dropped, integral floats -> int for integer params). Raises ArgError."""
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise ArgError(f"{spec.name}: args must be an object, got {type(args).__name__}")
    clean: dict = {}
    for k, v in args.items():
        if k not in spec.params:
            allowed = ", ".join(spec.params) or "none"
            raise ArgError(f"{spec.name}: unknown argument {k!r} (allowed: {allowed})")
        if v is None:
            continue
        typ = spec.params[k].get("type")
        if typ == "string":
            if not isinstance(v, str):
                raise ArgError(f"{spec.name}: {k} must be a string, got {type(v).__name__}")
        elif typ == "integer":
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise ArgError(f"{spec.name}: {k} must be an integer, got {type(v).__name__}")
            if isinstance(v, float):
                if not v.is_integer():
                    raise ArgError(f"{spec.name}: {k} must be an integer, got {v}")
                v = int(v)
        elif typ == "number":
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise ArgError(f"{spec.name}: {k} must be a number, got {type(v).__name__}")
        clean[k] = v
    for r in spec.required:
        if r not in clean:
            raise ArgError(f"{spec.name}: missing required argument {r!r}")
        if isinstance(clean[r], str) and not clean[r].strip():
            raise ArgError(f"{spec.name}: {r} must not be empty")
    return clean


def _clip(s: str, n: int) -> str:
    s = s.replace("\n", "\\n")
    return s if len(s) <= n else s[: n - 1] + "…"


def _neutralize(s: str) -> str:
    """Untrusted text must not be able to close (or fake) the wrapper tag."""
    return s.replace("<untrusted_screen_content", "&lt;untrusted_screen_content").replace(
        "</untrusted_screen_content", "&lt;/untrusted_screen_content")


def format_tree(root: UINode, budget: int = 6000, max_text: int = 120) -> str:
    """Compact indented text, one element per line: [path] role "label" = "value" (disabled)."""
    lines: list[str] = []
    used = 0
    total = 0
    shown = 0

    def walk(n: UINode, depth: int):
        nonlocal used, total, shown
        total += 1
        line = "  " * depth + f"[{n.path or 'app'}] {n.role}"
        if n.label:
            line += f' "{_clip(n.label, max_text)}"'
        if n.value:
            line += f' = "{_clip(n.value, max_text)}"'
        if not n.enabled:
            line += " (disabled)"
        line = _neutralize(line)
        if used + len(line) + 1 <= budget:
            lines.append(line)
            used += len(line) + 1
            shown += 1
        for c in n.children:
            walk(c, depth + 1)

    walk(root, 0)
    if shown < total:
        lines.append(f"... ({total - shown} more elements not shown; budget {budget} chars)")
    return "\n".join(lines)


def _truncate(s: str, n: int) -> str:
    if len(s) <= n:
        return s
    head = int(n * 0.7)
    tail = n - head
    return s[:head] + f"\n... [{len(s) - n} chars truncated] ...\n" + s[-tail:]


class ToolRegistry:
    def __init__(self, backend: Backend, policy: SafetyPolicy | None = None, confirm: ConfirmFn | None = None,
                 audit: AuditLog | None = None, dry_run: bool = False, *, ask: AskFn | None = None,
                 sleep: Callable[[float], None] = time.sleep, ui_budget: int = 6000, output_budget: int = 4000,
                 shell_timeout_s: float = 30.0):
        self.backend = backend
        self.policy = policy or SafetyPolicy()
        self.confirm = confirm
        self.audit = audit
        self.dry_run = dry_run
        self.ask = ask
        self.sleep = sleep
        self.ui_budget = ui_budget
        self.output_budget = output_budget
        self.shell_timeout_s = shell_timeout_s
        self.injection_notes: list[str] = []
        self._trees: dict[str, dict[str, UINode]] = {}

    # ------------------------------------------------------------------ public API
    def tools(self) -> list[dict]:
        return [s.schema() for s in TOOL_SPECS]

    def new_turn(self) -> None:
        self.policy.new_turn()
        self.injection_notes.clear()

    def execute(self, action: Action) -> StepResult:
        spec = TOOLS.get(action.tool)
        if spec is None:
            return self._finish(action, None, "unknown tool", "invalid", False,
                                f"unknown tool {action.tool!r}; available: {', '.join(TOOLS)}")
        try:
            args = validate_args(spec, action.args)
        except ArgError as e:
            return self._finish(action, None, "invalid arguments", "invalid", False, str(e))
        if action.tool == "set_volume" and ("level" in args) == ("delta" in args):
            return self._finish(action, None, "invalid arguments", "invalid", False,
                                "set_volume: give exactly one of level or delta")
        if action.tool == "media" and args["action"].strip().lower() not in MEDIA_SYNONYMS:
            return self._finish(action, None, "invalid arguments", "invalid", False,
                                f"media: action must be play, pause, next or previous (got {args['action']!r})")

        hint = self._hint(action.tool, args)
        redact = ("text", "value") if hint.get("secret") else ()
        decision: Decision = self.policy.decide(Action(action.tool, args, action.why, action.id), hint)
        if decision.blocked:
            return self._finish(action, decision.risk, decision.reason, "blocked", False,
                                f"blocked by safety policy: {decision.reason}", skipped=True, redact=redact)
        verdict = "allow"
        if decision.needs_confirm and not self.dry_run:
            approved = False
            if self.confirm is not None:
                try:
                    approved = bool(self.confirm(action, decision.risk, decision.reason))
                except Exception:   # a broken confirm UI must never mean "yes"
                    approved = False
            if not approved:
                why = "user declined" if self.confirm is not None else "needs confirmation but no confirm callback"
                return self._finish(action, decision.risk, decision.reason, "declined", False,
                                    f"{why}: {decision.reason}", skipped=True, redact=redact)
            verdict = "confirmed"
        if self.dry_run:
            return self._finish(action, decision.risk, decision.reason, "dry_run", True, None,
                                output=f"[dry run] would run {action.tool}({args}) — {Risk(decision.risk).name}: "
                                       f"{decision.reason}", redact=redact)

        t0 = time.perf_counter()
        try:
            output = getattr(self, "_t_" + action.tool)(**args)
            ok, err = True, None
        except BackendError as e:
            output, ok, err = None, False, str(e)
        except Exception as e:     # never let a tool crash the agent loop
            output, ok, err = None, False, f"{type(e).__name__}: {e}"
        dt = (time.perf_counter() - t0) * 1000
        return self._finish(action, decision.risk, decision.reason, verdict, ok, err, output=output,
                            duration_ms=dt, redact=redact)

    # ------------------------------------------------------------------ internals
    def _finish(self, action: Action, risk: Risk | None, reason: str, decision: str, ok: bool, error: str | None,
                output: Any = None, skipped: bool = False, duration_ms: float = 0.0,
                redact: tuple[str, ...] = ()) -> StepResult:
        if self.audit is not None:
            try:
                self.audit.record(action, risk, reason, decision, ok, error, duration_ms, redact=redact)
            except OSError:
                pass
        return StepResult(action=action, ok=ok, output=output, error=error, skipped=skipped,
                          duration_ms=duration_ms)

    def _cached_node(self, app: str, path: str) -> UINode | None:
        tree = self._trees.get(app.lower())
        if tree is None and not self.dry_run:
            try:
                self._remember(app, self.backend.ui_tree(app))
            except BackendError:
                return None
            tree = self._trees.get(app.lower())
        return (tree or {}).get(str(path))

    def _remember(self, app: str, root: UINode) -> None:
        index = {n.path: n for n in root.walk()}
        self._trees[app.lower()] = index
        if root.label:
            self._trees[root.label.lower()] = index

    def _hint(self, tool: str, args: dict) -> dict:
        hint: dict = {}
        b = self.backend
        if tool in ("click", "set_field"):
            node = self._cached_node(args["app"], args["path"])
            if node is not None:
                hint.update(label=node.label, role=node.role, value=node.value, app=args["app"])
                if tool == "set_field" and node.role == "secure_text_field":
                    hint["secret"] = True
        elif tool in ("type_text", "press_keys") and not self.dry_run:
            try:
                hint["frontmost"] = b.frontmost_app()
                fe = b.focused_element() if hasattr(b, "focused_element") else None
            except BackendError:
                fe = None
            if fe is not None:
                hint.update(focused_role=fe.role, focused_label=fe.label, pending_input=fe.value)
                if fe.role == "secure_text_field":
                    hint["secret"] = True
        elif tool in ("run_shell", "new_terminal") and hasattr(b, "path_exists"):
            cwd = args.get("cwd")

            def exists(p: str, _cwd=cwd) -> bool:
                return bool(b.path_exists(p, _cwd))
            hint["path_exists"] = exists
        return hint

    def _need(self, method: str):
        fn = getattr(self.backend, method, None)
        if fn is None:
            raise BackendError(f"the {self.backend.name} backend does not support {method}")
        return fn

    def _flag(self, text: str, source: str) -> str | None:
        note = injection_note(text, source)
        if note:
            self.injection_notes.append(note)
        return note

    # ------------------------------------------------------------------ tools (one method per tool name)
    def _t_open_app(self, name: str) -> str:
        self.backend.open_app(name)
        return f"opened {name}"

    def _t_quit_app(self, name: str) -> str:
        self.backend.quit_app(name)
        self._trees.pop(name.lower(), None)
        return f"quit {name}"

    def _t_focus_app(self, name: str) -> str:
        self.backend.focus_app(name)
        return f"{name} is frontmost"

    def _t_list_apps(self) -> dict:
        return {"running": self.backend.running_apps(), "frontmost": self.backend.frontmost_app()}

    def _t_read_ui(self, app: str, max_depth: int = 8) -> str:
        depth = max(1, min(int(max_depth), 25))
        root = self.backend.ui_tree(app, depth)
        self._remember(app, root)
        body = format_tree(root, self.ui_budget)
        name = _neutralize(root.label or app).replace('"', "'")
        text = f'<untrusted_screen_content app="{name}">\n{body}\n</untrusted_screen_content>'
        note = self._flag("\n".join(f"{n.label}\n{n.value}" for n in root.walk()), f"{name}'s screen")
        return text + ("\n" + note if note else "")

    def _t_click(self, app: str, path: str) -> str:
        node = self._trees.get(app.lower(), {}).get(path)
        self.backend.press(app, path)
        self._trees.pop(app.lower(), None)      # paths may have changed; force a fresh read
        return f"pressed {node.role} {node.label!r}" if node is not None else f"pressed {path}"

    def _t_set_field(self, app: str, path: str, value: str) -> str:
        self.backend.set_value(app, path, value)
        return f"set {path} in {app}"

    def _t_type_text(self, text: str) -> str:
        self.backend.type_text(text)
        return f"typed {len(text)} characters"

    def _t_press_keys(self, keys: str) -> str:
        self.backend.key_combo(keys)
        return f"pressed {keys}"

    def _t_open_url(self, url: str) -> str:
        self.backend.open_url(url)
        return f"opened {url}"

    def _t_web_search(self, query: str) -> str:
        url = "https://www.google.com/search?q=" + quote_plus(query)
        self.backend.open_url(url)
        return f"searched for {query!r}"

    def _t_run_shell(self, command: str, cwd: str | None = None) -> dict:
        r = self.backend.run_shell(command, cwd=cwd, timeout_s=self.shell_timeout_s)
        out = {"exit_code": r.exit_code, "stdout": _truncate(r.stdout, self.output_budget),
               "stderr": _truncate(r.stderr, self.output_budget // 2)}
        note = self._flag(r.stdout + "\n" + r.stderr, "command output")
        if note:
            out["note"] = note
        return out

    def _t_new_terminal(self, command: str | None = None, cwd: str | None = None) -> str:
        self._need("new_terminal")(command=command, cwd=cwd)
        return "opened a new Terminal window" + (f" running {command!r}" if command else "")

    def _t_start_claude(self, prompt: str | None = None, path: str | None = None) -> str:
        self._need("start_claude")(path=path, prompt=prompt)
        return "started a Claude Code session" + (f" in {path}" if path else "")

    def _t_applescript(self, script: str) -> str:
        out = self.backend.run_applescript(script)
        note = self._flag(out, "AppleScript output")
        return out + ("\n" + note if note else "")

    def _t_set_volume(self, level: int | None = None, delta: int | None = None) -> str:
        target = level if level is not None else self.backend.get_volume() + int(delta or 0)
        target = max(0, min(100, int(target)))
        self.backend.set_volume(target)
        return f"volume {target}"

    def _t_media(self, action: str) -> str:
        a = MEDIA_SYNONYMS[action.strip().lower()]
        self.backend.media(a)
        return a

    def _t_screenshot(self, path: str | None = None) -> str:
        return self.backend.screenshot(path)

    def _t_create_note(self, title: str, body: str | None = None) -> str:
        self._need("create_note")(title, body or "")
        return f"created note {title!r}"

    def _t_find_files(self, query: str) -> list[str]:
        return list(self._need("find_files")(query))

    def _t_notify(self, title: str, body: str | None = None) -> str:
        self.backend.notify(title, body or "")
        return "notified"

    def _t_say(self, text: str) -> str:
        self.backend.speak(text)
        return "said it"

    def _t_wait(self, seconds: float) -> str:
        s = max(0.0, min(10.0, float(seconds)))
        self.sleep(s)
        return f"waited {s:g}s"

    def _t_ask_user(self, question: str) -> str:
        if self.ask is None:
            raise BackendError("cannot ask the user: no ask callback configured")
        answer = self.ask(question)
        return "" if answer is None else str(answer)

    def _t_done(self, summary: str) -> str:
        return summary
