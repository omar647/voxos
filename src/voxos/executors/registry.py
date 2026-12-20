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

Screen text and tool output are UNTRUSTED: read_ui and look are wrapped in <untrusted_screen_content app="...">, and
any instruction-like text found by the injection guard is flagged with a note. Nothing returned is ever executed.

Vision tools (look, click_text, click_at) go through a ScreenReader (vision/screen.py), passed in or built lazily from
the backend (SimBackend: fake OCR/VLM over its simulated screen; Mac: Apple Vision OCR + the default vision model).
click_text resolves its target BEFORE the policy decides, so the policy judges the real thing being clicked:
    1. a pressable, enabled element of the app's accessibility tree whose label matches the target -> AX press
    2. otherwise ScreenReader.locate(): OCR text match, then vision-model grounding -> click_at(x, y)
click_at's label hint is the OCR text under the point. Either way a Send / Delete / Buy / Pay label is DANGEROUS.

Optional backend extensions used when present (both SimBackend and MacBackend implement them):
    new_terminal(command, cwd), start_claude(path, prompt), create_note(title, body), find_files(query),
    focused_element() -> UINode | None, path_exists(path, cwd) -> bool,
    window_bounds(app) -> (x, y, w, h) | None, capture(rect) -> vision.geometry.Capture,
    front_tab_url(browser), front_tab_title(browser) (D103: who a web chat is with),
    read_text(path, cwd) -> str | None (D103: a saved script read, never run, before osascript runs it; None for a
    compiled .scpt), abs_path(path, cwd) (SimBackend only: where its filesystem puts a path)
"""

from __future__ import annotations

import os
import re
import shlex
import time
from typing import Any, Callable
from urllib.parse import quote_plus

from voxos.core.tools import TOOL_SPECS, TOOLS, ToolSpec
from voxos.core.types import Action, Risk, StepResult
from voxos.executors.audit import AuditLog
from voxos.executors.base import Backend, BackendError, UINode
from voxos.executors.safety import Decision, SafetyPolicy, injection_note
from voxos.executors.sends import script_of, web_chat, web_mail

BROWSER_APPS = ("Safari", "Google Chrome", "Arc", "Firefox", "Brave Browser", "Microsoft Edge", "Chromium", "Vivaldi")

ConfirmFn = Callable[[Action, Risk, str], bool]
AskFn = Callable[[str], str]

MEDIA_SYNONYMS = {"play": "play", "resume": "play", "start": "play", "unpause": "play",
                  "pause": "pause", "stop": "pause",
                  "next": "next", "skip": "next", "forward": "next", "next track": "next",
                  "previous": "previous", "prev": "previous", "back": "previous", "previous track": "previous",
                  "last": "previous"}
# words that name the kind of element, not its text ("the h100 index tab", "the markets link")
_ROLE_WORDS = {"the", "a", "an", "tab", "page", "link", "button", "section", "menu", "card", "item", "option", "on",
               "in", "of", "to", "entry", "row", "tile", "email", "result"}


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", (text or "").lower())


def _target_words(target: str) -> list[str]:
    """The words a label has to contain to be what was named: the target minus words for the element's kind."""
    ws = _words(target)
    return [w for w in ws if w not in _ROLE_WORDS] or ws


def _has_word(word: str, label_words: list[str]) -> bool:
    """`word` is one of the label's words, or its plural / singular ("tab" ~ "tabs", "box" ~ "boxes")."""
    return any(lw == word or lw == word + "s" or word == lw + "s" or lw == word + "es" for lw in label_words)


def _shared_words(target_words: list[str], label: str) -> int:
    lw = _words(label)
    return sum(1 for w in target_words if _has_word(w, lw))


def _containing_labels(target: str, labels: list[str]) -> list[str]:
    """Distinct labels that contain every word of the target (in any order, however long the label is), fewest
    extra words first: "h100 index" -> "H100 80GB SXM5 NEOCLOUD ... index"."""
    tw = _target_words(target)
    out: dict[str, str] = {}
    for lab in labels:
        if lab and lab.strip() and _shared_words(tw, lab) == len(tw):
            out.setdefault(" ".join(_words(lab)), lab.strip())
    return sorted(out.values(), key=lambda l: (len(_words(l)), len(l)))


def _short(label: str, n: int = 60) -> str:
    return label if len(label) <= n else label[: n - 3] + "..."


def _closest_labels(target: str, labels: list[str], n: int = 3) -> list[str]:
    """Up to n distinct labels ranked by how many of the target's words they contain (all of them first, however
    long the label), then by fewest extra words. Labels sharing no word with the target aren't offered."""
    tw = _target_words(target)
    scored: dict[str, tuple[int, int, int, str]] = {}
    for lab in labels:
        if not lab or not lab.strip():
            continue
        k = _shared_words(tw, lab)
        if k == 0 or 2 * k < len(tw):
            continue
        key = " ".join(_words(lab))
        scored.setdefault(key, (-k, len(_words(lab)), len(lab), lab.strip()))
    return [_short(v[3]) for v in sorted(scored.values())[:n]]


# words that describe how something looks: only then may the vision model pick what to click
_VISUAL = re.compile(r"\b(?:button|icon|coin|logo|image|picture|photo|arrow|star|heart|avatar|symbol|thumbnail|"
                     r"red|green|blue|yellow|orange|purple|pink|black|white|gr[ae]y|gold|silver|big|small|large|tiny|"
                     r"round|square|circle|triangle|shaped|character|player|enemy|thing|box|"
                     r"gear|cog|bell|trash|bin|magnif\w*|hamburger|kebab|dots|plus|minus|cross|checkmark|tick|flag|"
                     r"pin|lock|shield|camera|mic|microphone|speaker|cart|basket|envelope|globe|clock|avatar)\b", re.I)
PRESSABLE_ROLES = {"button", "link", "menu_item", "menu_bar_item", "tab", "checkbox", "radio", "popup", "menu_button",
                   "cell", "row", "disclosure", "combo_box", "layout_item"}



_FILE_KINDS = {
    "spreadsheet": ("xlsx", "xls", "numbers", "csv"), "spreadsheets": ("xlsx", "xls", "numbers", "csv"),
    "sheet": ("xlsx", "xls", "numbers", "csv"), "excel": ("xlsx", "xls"),
    "document": ("docx", "doc", "pages", "pdf", "txt", "md", "rtf"), "doc": ("docx", "doc", "pages"),
    "pdf": ("pdf",), "pdfs": ("pdf",), "photo": ("jpg", "jpeg", "png", "heic"), "picture": ("jpg", "jpeg", "png", "heic"),
    "image": ("jpg", "jpeg", "png", "heic", "gif"), "presentation": ("key", "pptx", "ppt"), "slides": ("key", "pptx", "ppt"),
    "deck": ("key", "pptx", "ppt"), "video": ("mp4", "mov", "m4v"), "zip": ("zip",),
}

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


CONTAINER_ROLES = {"application", "window", "group", "scroll_area", "split_group", "layout_area", "unknown", "sheet"}
_WEB_BROWSERS = ("Safari", "Google Chrome", "Firefox", "Arc", "Microsoft Edge", "Brave Browser", "Chromium", "Opera")
CHROME_ROLES = {"menu_bar", "menu_bar_item", "menu", "menu_item", "toolbar", "tab_group", "tab", "scroll_bar"}


def tree_is_thin(root: UINode, min_content: int = 2) -> bool:
    """True when an app's accessibility tree shows (almost) nothing: a game, canvas app or video. With a web area
    (browsers, Electron), only what is inside it counts; otherwise everything outside menus and toolbars does."""
    webs = [n for n in root.walk() if n.role == "web_area"]
    if webs:
        content = [d for w in webs for d in w.walk() if d is not w and (d.label or d.value)
                   and d.role not in CONTAINER_ROLES]
        return len(content) < min_content

    def walk(n: UINode):
        if n.role in CHROME_ROLES:
            return
        if n is not root and n.role not in CONTAINER_ROLES and (n.label or n.value):
            yield n
        for c in n.children:
            yield from walk(c)
    return len(list(walk(root))) < min_content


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
                 shell_timeout_s: float = 30.0, screen: Any = None):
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
        self.said: str | None = None             # the user's words in this request (D14: a Sign up they named)
        self.preapproved: tuple | None = None    # (step, reason): the guard's question about that step (D101)
        self._trees: dict[str, dict[str, UINode]] = {}
        self._screen = screen                    # vision.screen.ScreenReader, built lazily
        self._resolved: dict[tuple, dict] = {}   # click_text / click_at targets resolved in _hint, used at dispatch
        self._written: set[str] = set()          # files this request's shell steps wrote (D103: the planner's script)

    @property
    def screen(self):
        if self._screen is None:
            from voxos.vision.screen import ScreenReader
            self._screen = ScreenReader.for_backend(self.backend)
        return self._screen

    # ------------------------------------------------------------------ public API
    def tools(self) -> list[dict]:
        return [s.schema() for s in TOOL_SPECS if s.planner]

    def new_turn(self) -> None:
        self.policy.new_turn()
        self.injection_notes.clear()
        self._turn_app = None
        self._written = set()

    def new_request(self) -> None:
        """A new request starts: the files its steps write are counted afresh (D103)."""
        self._written = set()

    def execute(self, action: Action) -> StepResult:
        spec = TOOLS.get(action.tool)
        if spec is None:
            return self._finish(action, None, "unknown tool", "invalid", False,
                                f"unknown tool {action.tool!r}; available: {', '.join(TOOLS)}")
        try:
            args = validate_args(spec, action.args)
        except ArgError as e:
            return self._finish(action, None, "invalid arguments", "invalid", False, str(e))
        if action.tool == "set_volume" and ("level" in args) == ("delta" in args) and \
                not ("muted" in args and "level" not in args and "delta" not in args):
            return self._finish(action, None, "invalid arguments", "invalid", False,
                                "set_volume: give exactly one of level or delta (or muted alone)")
        if action.tool == "media" and args["action"].strip().lower() not in MEDIA_SYNONYMS:
            return self._finish(action, None, "invalid arguments", "invalid", False,
                                f"media: action must be play, pause, next or previous (got {args['action']!r})")

        if action.tool in ("click", "set_field") and not re.fullmatch(r"\d+(?:/\d+)*", str(args["path"]).strip()) \
                and not self.dry_run:
            try:
                args = {**args, "path": self._path_for_label(args["app"], str(args["path"]),
                                                              fields=action.tool == "set_field")}
            except BackendError as e:
                return self._finish(action, None, "invalid arguments", "invalid", False, str(e))
        hint = self._hint(action.tool, args)
        redact = ("text", "value") if hint.get("secret") else ()
        decision: Decision = self.policy.decide(Action(action.tool, args, action.why, action.id), hint)
        self._capability = getattr(decision, "capability", None)
        if decision.blocked:
            return self._finish(action, decision.risk, decision.reason, "blocked", False,
                                f"blocked by safety policy: {decision.reason}", skipped=True, redact=redact)
        verdict = "allow"
        guard_ask = self.preapproved[1] if self.preapproved is not None and self.preapproved[0] is action else None
        if (decision.needs_confirm or guard_ask) and not self.dry_run:
            # guard_ask: the injection guard's question about this very step (an unasked send, D101), asked here in
            # place of the policy's own, in every mode: one question, and only for a step the policy didn't block
            approved = False
            risk, reason = (max(decision.risk, Risk.DANGEROUS), guard_ask) if guard_ask else \
                (decision.risk, decision.reason)
            decision = Decision(risk, reason, "confirm", getattr(decision, "capability", None))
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
            self._why = action.why or ""        # the words behind the step ("click the gear icon")
            output = getattr(self, "_t_" + action.tool)(**args)
            ok, err = True, None
        except BackendError as e:
            output, ok, err = None, False, str(e)
        except Exception as e:     # never let a tool crash the agent loop
            output, ok, err = None, False, f"{type(e).__name__}: {e}"
        dt = (time.perf_counter() - t0) * 1000
        if action.tool in ("run_shell", "new_terminal") and args.get("command"):
            from voxos.executors.sends import written_paths
            self._written |= {self._file_abs(p, args.get("cwd")) for p in written_paths(str(args["command"]))}
        return self._finish(action, decision.risk, decision.reason, verdict, ok, err, output=output,
                            duration_ms=dt, redact=redact)

    # ------------------------------------------------------------------ internals
    def _finish(self, action: Action, risk: Risk | None, reason: str, decision: str, ok: bool, error: str | None,
                output: Any = None, skipped: bool = False, duration_ms: float = 0.0,
                redact: tuple[str, ...] = ()) -> StepResult:
        cap, self._capability = getattr(self, "_capability", None), None
        if self.audit is not None:
            try:
                try:
                    self.audit.record(action, risk, reason, decision, ok, error, duration_ms, redact=redact,
                                      extra={"capability": cap} if cap else None)
                except TypeError:       # an audit log without the optional keys
                    self.audit.record(action, risk, reason, decision, ok, error, duration_ms, redact=redact)
            except OSError:
                pass
        return StepResult(action=action, ok=ok, output=output, error=error, skipped=skipped,
                          duration_ms=duration_ms)

    def _path_for_label(self, app: str, label: str, fields: bool) -> str:
        """A label where a path was expected ("To", "the subject field", "Send"): the one element of the app whose
        label has every word of it (a text field for set_field, a pressable element for click). Small models pass
        labels; people name fields by their labels."""
        root = self.backend.ui_tree(app)
        self._remember(app, root)
        want = [w for w in _words(label) if w not in ("the", "a", "an", "field", "box", "text", "input")] or \
            _words(label)
        inputs = {"text_field", "text_area", "search_field", "combo_box", "secure_text_field", "slider"}
        nodes = [n for n in root.walk() if n.path and n.enabled and
                 ((n.role in inputs) if fields else (n.role not in CONTAINER_ROLES and n.role != "static_text"))]
        exact = [n for n in nodes if _words(n.label) == want]
        hits = exact or [n for n in nodes if want and all(_has_word(w, _words(n.label)) for w in want)]
        if len({n.path for n in hits}) == 1:
            return hits[0].path
        fresh = [n for n in hits if str(n.value).lower() != "selected"]
        if len(hits) > 1 and len({n.path for n in fresh}) == 1:
            return fresh[0].path        # Settings' "Wi-Fi" pane row is already selected: the Wi-Fi switch is meant
        kind = "text field" if fields else "element"
        if not hits:
            names = ", ".join(repr(n.label) for n in nodes if n.label)[:300]
            raise BackendError(f"no {kind} labelled {label!r} in {app}" + (f" (there is {names})" if names else ""))
        raise BackendError(f"several {kind}s match {label!r} in {app}: "
                           + ", ".join(repr(n.label) for n in hits[:5]))

    def field_label(self, app: str, path: str) -> str | None:
        """The label of the element at a path (from the latest read of the app), or the path when it is a label."""
        if not re.fullmatch(r"\d+(?:/\d+)*", str(path).strip()):
            return str(path)
        node = self._cached_node(app, path)
        return node.label if node is not None else None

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

    def _front(self) -> str | None:
        try:
            return self.backend.frontmost_app()
        except Exception:
            return None

    def _hint(self, tool: str, args: dict) -> dict:
        hint: dict = {"said": self.said} if self.said is not None else {}
        b = self.backend
        if isinstance(getattr(b, "home", None), str):
            hint["home"] = b.home       # the filesystem scope is the home folder of the desktop driven
        if tool in ("click", "set_field"):
            node = self._cached_node(args["app"], args["path"])
            if node is not None:
                hint.update(label=node.label, role=node.role, value=node.value, app=args["app"])
                if tool == "set_field" and node.role == "secure_text_field":
                    hint["secret"] = True
                if tool == "click" and re.fullmatch(r"\s*send(?:\s+(?:message|email|now))?\s*", node.label or "", re.I):
                    hint["outgoing"] = self._compose_words(args["app"])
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
            keys = str(args.get("keys") or "").lower().replace(" ", "")
            front = hint.get("frontmost")
            if tool == "press_keys" and keys in ("return", "enter") and fe is not None and \
                    fe.role in self._INPUTS and not re.search(r"search|\burl\b", fe.label or "", re.I) and \
                    front in ("Safari", "Google Chrome", "Firefox", "Arc", "Microsoft Edge", "Brave Browser"):
                # Return in a web form's field sends the form: its button is what is pressed ("Place order")
                button = self._page_submit(front)
                if button:
                    hint["form_submit"] = button
        elif tool == "open_file" and not self.dry_run:
            check = getattr(b, "is_executable", None)
            if check is not None:
                try:
                    hint["executable"] = bool(check(self._home_path(args["path"])))
                except Exception:
                    pass
        elif tool == "click_text":
            hint.update(label=args["target"], role="screen target", app=args.get("app") or self._front())
            if not self.dry_run:
                try:
                    res = self._resolve_click_text(args["target"], args.get("app"))
                except BackendError as e:
                    res = {"kind": "error", "error": str(e)}
                self._resolved[("click_text", args["target"], args.get("app"))] = res
                if res.get("label") is not None:
                    hint.update(label=res["label"], role=res.get("role") or "screen text", target=args["target"])
        elif tool == "click_at" and not self.dry_run:
            try:
                label = self.screen.text_at(float(args["x"]), float(args["y"]))
            except Exception:
                label = None
            self._resolved[("click_at", args["x"], args["y"])] = {"label": label}
            if label:
                hint.update(label=label, role="screen text", app=self._front())
        if tool in ("press_keys", "hold_keys", "type_text", "click", "click_text", "click_at", "set_toggle") and \
                not self.dry_run:
            # the page in front: Return / Post on a public compose page never publishes (D32 on every planner)
            app = str(hint.get("app") or hint.get("frontmost") or self._front() or "")
            if app in self._BROWSER_APPS:
                url = self._page_url(app)
                if url:
                    hint["page_url"] = url
                    if web_chat(url) and tool in ("press_keys", "hold_keys", "type_text", "click", "click_text"):
                        title = self.page_title()       # who the chat is with, said in the question (D103)
                        if title:
                            hint["page_title"] = title
        elif tool in ("set_field", "applescript", "run_shell", "new_terminal") and not self.dry_run:
            # D102: an upload field on a page, AppleScript that keystrokes Return or clicks Post / Send: where it goes
            files = self.script_files(tool, args) if tool != "set_field" else {}
            if files:
                # D103: the saved scripts it runs, read when they can be, and which of them this request wrote
                hint["script_files"] = files
                hint["script_written"] = self.script_written(files, args.get("cwd"))
            script = script_of(tool, args, files) if tool != "set_field" else None
            if tool == "set_field" or (script and re.search(r"(?i)keystroke|key\s*code|\bclick\b", script)):
                front = self._front()
                app = str(args.get("app") or front or "") if tool == "set_field" else str(front or "")
                if tool != "set_field":
                    hint["frontmost"] = front
                    fe = self.focused_field()
                    if fe is not None:
                        hint.update(focused_role=fe[0], focused_label=fe[1], pending_input=fe[2])
                if app in self._BROWSER_APPS:
                    url = self._page_url(app)
                    if url:
                        hint["page_url"] = url
        if tool in ("click", "click_text", "click_at") and hint.get("page_url") and "outgoing" not in hint and \
                (web_chat(hint["page_url"]) or web_mail(hint["page_url"])) and \
                re.fullmatch(r"\s*send(?:\s+(?:message|email|now))?\s*", str(hint.get("label") or
                                                                              args.get("target") or ""), re.I):
            fe = self.focused_field()        # a web chat's Send: what is in its box goes (D102)
            if fe is not None and fe[2]:
                hint["outgoing"] = fe[2]
        if tool in ("run_shell", "new_terminal", "press_keys") and hasattr(b, "path_exists"):
            # "> notes.txt" over a file that is there is confirmed (decision D8); typed: when Return runs it
            cwd = args.get("cwd")

            def exists(p: str, _cwd=cwd) -> bool:
                return bool(b.path_exists(p, _cwd))
            hint["path_exists"] = exists
        if tool in ("run_shell", "new_terminal") and args.get("cwd"):
            hint["cwd"] = self._home_path(str(args["cwd"])) if hasattr(self, "_home_path") else args["cwd"]
        return hint

    _BROWSER_APPS = ("Safari", "Google Chrome", "Firefox", "Arc", "Microsoft Edge", "Brave Browser", "Chromium", "Opera",
                     "Vivaldi")

    def _page_url(self, app: str) -> str | None:
        """The address of the front tab of `app` (None when the backend can't say)."""
        fn = getattr(self.backend, "front_tab_url", None)
        if fn is None:
            return None
        for call in (lambda: fn(app), lambda: fn()):
            try:
                url = call()
            except TypeError:
                continue
            except Exception:
                return None
            return str(url) if url else None
        return None

    def draft_parts(self, app: str) -> tuple[str, str]:
        """(To, words) of the message being written in `app` (Mail's compose window): what a Send would send, for
        the guard's unasked-send check (D101)."""
        try:
            root = self.backend.ui_tree(app)
        except Exception:
            return "", ""
        to = [str(n.value) for n in root.walk() if n.role in self._INPUTS and str(n.value or "").strip() and
              re.fullmatch(r"\s*(?:to|cc|bcc)\s*", n.label or "", re.I)]
        return " ".join(to), " ".join(self._compose_words(app))

    def focused_text(self) -> str | None:
        """What is typed in the focused field of the app in front (a chat's message box), or None."""
        fn = getattr(self.backend, "focused_element", None)
        if fn is None:
            return None
        try:
            fe = fn()
        except Exception:
            return None
        return str(fe.value) if fe is not None and fe.role in self._INPUTS and fe.value else None

    def focused_field(self) -> tuple[str, str, str] | None:
        """(role, label, text) of the focused field of the app in front, or None (D102: a search box's Return isn't a
        send)."""
        fn = getattr(self.backend, "focused_element", None)
        if fn is None:
            return None
        try:
            fe = fn()
        except Exception:
            return None
        if fe is None:
            return None
        return str(fe.role or ""), str(fe.label or ""), str(fe.value or "") if fe.role in self._INPUTS else ""

    def page_url(self) -> str | None:
        """The address of the front tab when a browser is in front (D102), else None."""
        front = self._front()
        return self._page_url(front) if front in self._BROWSER_APPS else None

    def page_title(self) -> str | None:
        """The title of the front tab when a browser is in front (D103: who a web chat's open conversation is with),
        else None (also when the backend can't say)."""
        front = self._front()
        fn = getattr(self.backend, "front_tab_title", None)
        if fn is None or front not in self._BROWSER_APPS:
            return None
        try:
            title = fn(front)
        except TypeError:
            try:
                title = fn()
            except Exception:
                return None
        except Exception:
            return None
        return str(title) if title else None

    def _file_abs(self, path: str, cwd: str | None = None) -> str:
        """A path as the backend's filesystem has it (the sim's home and working folder; the Mac's)."""
        fn = getattr(self.backend, "abs_path", None)
        if fn is not None:
            try:
                return str(fn(path, cwd))
            except Exception:
                pass
        home = getattr(self.backend, "home", None)
        home = home if isinstance(home, str) else os.path.expanduser("~")
        p = str(path or "")
        p = home + p[1:] if p == "~" or p.startswith("~/") else p
        if not p.startswith("/"):
            p = os.path.join(str(cwd) if cwd and str(cwd).startswith("/") else home, p)
        return os.path.normpath(p)

    def script_files(self, tool: str, args: dict) -> dict[str, str | None]:
        """D103: {path: its text, or None when it can't be read} for each saved script the step runs (`osascript
        send.scpt`, `run script file ...`): a plain-text one is read from the backend's filesystem, a compiled one
        (or one that isn't there) is None."""
        from voxos.executors.sends import script_files
        paths = script_files(tool, args or {})
        if not paths:
            return {}
        fn = getattr(self.backend, "read_text", None)
        out: dict[str, str | None] = {}
        for p in paths:
            text = None
            if fn is not None:
                try:
                    text = fn(p, (args or {}).get("cwd"))
                except Exception:
                    text = None
            out[p] = text
        return out

    def script_written(self, files: dict, cwd: str | None = None) -> list[str]:
        """The saved scripts in `files` that a step of this request wrote (D103)."""
        return [p for p in files if self._file_abs(p, cwd) in self._written]

    def _compose_words(self, app: str) -> list[str]:
        """The words of the message a Send in `app` would send: its text fields' values but the address ones (the
        policy refuses a send whose words hold a secret, D99)."""
        try:
            root = self.backend.ui_tree(app)
        except Exception:
            return []
        return [str(n.value) for n in root.walk() if n.role in self._INPUTS and str(n.value or "").strip() and
                not re.fullmatch(r"\s*(?:to|cc|bcc|from|search)\s*", n.label or "", re.I)]

    def _page_submit(self, app: str) -> str | None:
        """The label of the button on the page in front that a Return in its form presses: the first button after
        the page's text fields (None if the page has no form)."""
        try:
            root = self.backend.ui_tree(app, 30)
        except Exception:
            return None
        nodes = list(root.walk())
        pages = [n.path for n in nodes if n.role == "web_area" and n.path]
        seen_input = False
        for n in nodes:
            if pages and not any((n.path or "").startswith(p + "/") for p in pages):
                continue
            if n.role in self._INPUTS:
                seen_input = True
            elif seen_input and n.role == "button" and n.label:
                return n.label
        return None

    def _need(self, method: str):
        fn = getattr(self.backend, method, None)
        if fn is None:
            raise BackendError(f"the {self.backend.name} backend does not support {method}")
        return fn

    def ui_is_thin(self, app: str) -> bool:
        """For RulePlanner(screen_probe=...): is this app's accessibility tree empty / web-area-only?"""
        try:
            return tree_is_thin(self.backend.ui_tree(app, 12))
        except BackendError:
            return False

    def _resolve_click_text(self, target: str, app: str | None) -> dict:
        """Find what click_text should click: an accessibility element first, then the screen (OCR, then VLM)."""
        from voxos.vision.match import best_match
        from voxos.vision.ocr import TextBox
        b = self.backend
        note, near, having = "", [], []
        if app and app not in (b.running_apps() or []):
            try:
                b.ui_tree(app, 1)               # resolves aliases ("chrome"); raises if not running / unknown
            except BackendError:
                note, app = f"{app} isn't running, so I looked at the whole screen", None
        # the app this request just switched to (switch_tab / focus_app / open_app), else the one in front. Live: the
        # tab switch hadn't landed yet, the editor was in front, and the search ran on the editor.
        app_name = app or getattr(self, "_turn_app", None) or b.frontmost_app()
        if app_name:
            try:
                root = b.ui_tree(app_name, 30)      # web pages nest deep: the default depth of 8 missed every link
            except BackendError:
                root = None
            if root is not None:
                self._remember(app_name, root)
                nodes = [n for n in root.walk() if n.role in PRESSABLE_ROLES and n.enabled and n.label]
                boxes = [TextBox(n.label, 1.0, float(i * 100), 0.0, 10.0, 10.0) for i, n in enumerate(nodes)]
                m = best_match(target, boxes, threshold=0.9)
                if m.best is not None and not m.ambiguous:
                    node = nodes[int(m.best.box.x // 100)]
                    return {"kind": "ax", "app": app_name, "path": node.path, "label": node.label, "role": node.role}
                labels = [n.label for n in nodes]
                near = _closest_labels(target, labels)
                if m.best is None:
                    having = [(lab, next(n for n in nodes if " ".join(_words(n.label)) == " ".join(_words(lab))))
                              for lab in _containing_labels(target, labels)]
        loc = self.screen.locate(target, app or app_name)
        tw = _target_words(target)
        if having and not (loc is not None and loc.method == "ocr" and _shared_words(tw, loc.text or "") == len(tw)):
            # No label matches the words closely, and the screen shows no text with all of them. A label that contains
            # every word that was said is what a person would click ("h100 index" -> the "H100 80GB SXM5 NEOCLOUD ...
            # index" card), but only when exactly one does; with several, say which and let the user pick.
            if len(having) == 1:
                node = having[0][1]
                return {"kind": "ax", "app": app_name, "path": node.path, "label": node.label, "role": node.role}
            return {"kind": "none", "label": None,
                    "error": f"{len(having)} things on the page match {target!r}: "
                             f"{'; '.join(_short(h) for h, _ in having[:3])}. Which one? I didn't click"}
        if loc is None:
            return {"kind": "none", "label": None,
                    "error": f"couldn't find {target!r} on the screen" + (f" in {app}" if app else "") +
                             (f". Closest on the page: {'; '.join(near)}" if near else "")}
        if loc.method == "vlm" and not _VISUAL.search(f"{target} {getattr(self, '_why', '')}"):
            # A named label ("markets", "h100 index") must be found as text, in the page's accessibility tree or by
            # OCR. The vision model is for things described by how they look ("the red start button"). Live: no text
            # matched, the vision model guessed, and VoxOS clicked the editor twice.
            return {"kind": "none", "label": None,
                    "error": f"couldn't find {target!r}" + (f" in {app_name}" if app_name else "") +
                             (f". Closest on the page: {'; '.join(near)}" if near else "") + ". I didn't click"}
        return {"kind": "screen", "x": loc.x, "y": loc.y, "method": loc.method, "confidence": loc.confidence,
                "label": loc.text or target, "note": "; ".join(x for x in (note, loc.note) if x)}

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
        if self.backend.quit_app(name) is False:
            return f"{name} isn't running"      # nothing to quit: said, not "Quit X" (it wasn't open)
        self._trees.pop(name.lower(), None)
        return f"quit {name}"

    def _t_focus_app(self, name: str) -> str:
        self.backend.focus_app(name)
        self._turn_app = name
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
        if tree_is_thin(root):
            text += ("\n[voxos] This accessibility tree is thin (nothing to read or press in the app's content: "
                     "probably a game or canvas). Use look to see the screen, then click_text or click_at.")
        return text + ("\n" + note if note else "")

    def _t_click(self, app: str, path: str) -> str:
        node = self._trees.get(app.lower(), {}).get(path)
        self.backend.press(app, path)
        self._trees.pop(app.lower(), None)      # paths may have changed; force a fresh read
        return f"pressed {node.role} {node.label!r}" if node is not None else f"pressed {path}"

    def _t_set_field(self, app: str, path: str, value: str) -> str:
        node = self._cached_node(app, path)
        v = str(value).strip()
        if node is not None and node.role == "slider" and re.fullmatch(r"[+-]\d+(?:\.\d+)?", v):
            # a step on a slider ("dim the screen a bit": -15): from where it is now
            try:
                now = float(str(node.value).strip())
            except ValueError:
                raise BackendError(f"can't read where {node.label or 'the slider'} is now") from None
            new = max(0.0, min(100.0, now + float(v)))
            value = str(int(new)) if new.is_integer() else str(new)
        self.backend.set_value(app, path, value)
        return f"set {path} in {app}" + (f" to {value}" if node is not None and node.role == "slider" else "")

    _INPUTS = {"text_field", "text_area", "search_field", "combo_box"}

    def _t_fill_form(self, fields: str, app: str | None = None) -> str:
        """The user's words split over the form's own labels (executors/forms.py), one field each. On a web page
        only the page's fields count (not the address bar). Password fields are never filled."""
        from voxos.executors.forms import cleared_fields, match_fields
        b = self.backend
        app = app or getattr(self, "_turn_app", None) or b.frontmost_app()
        if not app:
            raise BackendError("fill_form: no app is in front")
        root = b.ui_tree(app, 30)
        self._remember(app, root)
        nodes = list(root.walk())
        pages = [n.path for n in nodes if n.role == "web_area" and n.path]
        inputs = [n for n in nodes if n.path and n.enabled and n.label and n.role in self._INPUTS
                  and (not pages or any(n.path.startswith(p + "/") for p in pages))]
        if not inputs:
            raise BackendError(f"no form fields in {app}")
        from voxos.executors.forms import button_verbs
        buttons = [n.label for n in nodes if n.role == "button" and n.label and pages and
                   any((n.path or "").startswith(p + "/") for p in pages)]   # a web form's own buttons only
        values = match_fields(fields, [n.label for n in inputs], button_verbs(buttons))
        for lab in cleared_fields(fields, [n.label for n in inputs]):
            values.setdefault(lab, "")              # "leave the company empty"
        if not values:
            raise BackendError(f"fill_form: the words name none of the fields in {app} ("
                               + ", ".join(repr(n.label) for n in inputs[:8]) + "). Pass each value with its "
                               "field's label (e.g. 'Name: Ana Lopez'); values in a note, file or email: read it "
                               "first, then pass what it says. Values the user never gave: ask_user")
        done = []
        for n in inputs:
            if n.label in values and n.label not in done:
                b.set_value(app, n.path, values[n.label])
                done.append(n.label)
        self._trees.pop(app.lower(), None)
        empty = [n.label for n in inputs if not values.get(n.label)]
        return (f"filled {', '.join(done)} in {app}" + (f"; left empty: {', '.join(empty)}" if empty else ""))

    _TOGGLES = {"checkbox", "switch", "radio", "toggle"}
    _ON = {"1", "true", "on", "yes", "selected", "checked"}

    def _toggles(self, app: str, label: str) -> list[UINode]:
        root = self.backend.ui_tree(app, 30)
        self._remember(app, root)
        want = [w for w in _words(label) if w not in ("the", "a", "an", "switch", "toggle", "checkbox", "box",
                                                      "option", "mode")] or _words(label)
        nodes = [n for n in root.walk() if n.path and n.enabled and n.role in self._TOGGLES and n.label]
        exact = [n for n in nodes if _words(n.label) == want or "".join(_words(n.label)) == "".join(want)]
        return exact or [n for n in nodes if all(_has_word(w, _words(n.label)) for w in want)]

    def _t_set_toggle(self, app: str, label: str, on: bool, section: str | None = None) -> str:
        """A switch set the way it was asked: read it, press it only if it isn't that way already ('turn off
        wi-fi' when it is already off must not turn it on). Not showing: go to its pane first (the section, else a
        sidebar row with the switch's own name, as System Settings has)."""
        if isinstance(on, str):
            on = on.strip().lower() in ("true", "on", "1", "yes")
        hits = self._toggles(app, label)
        if not hits:
            pane = section or label
            root = self.backend.ui_tree(app, 30)
            rows = [n for n in root.walk() if n.path and n.enabled and n.role in ("row", "cell", "tab", "button",
                                                                                   "link", "layout_item")
                    and n.label and "".join(_words(n.label)) == "".join(_words(pane))]
            if len({n.path for n in rows}) != 1:
                raise BackendError(f"no switch labelled {label!r} in {app}" + (
                    f" and no {pane!r} pane to open" if not rows else f"; several {pane!r} items"))
            self.backend.press(app, rows[0].path)
            self._trees.pop(app.lower(), None)
            hits = self._toggles(app, label)
        if not hits:
            raise BackendError(f"no switch labelled {label!r} in {app}")
        if len({n.path for n in hits}) > 1:
            raise BackendError(f"several switches match {label!r} in {app}: "
                               + ", ".join(repr(n.label) for n in hits[:5]))
        node = hits[0]
        now = str(node.value).strip().lower() in self._ON
        if node.role == "radio" and not on:
            raise BackendError(f"{node.label!r} is one of several options: pick the one wanted instead")
        if now == bool(on):
            return f"{node.label} was already {'on' if on else 'off'}"
        self.backend.press(app, node.path)
        self._trees.pop(app.lower(), None)
        return f"turned {node.label} {'on' if on else 'off'}"

    def _t_type_text(self, text: str) -> str:
        self.backend.type_text(text)
        return f"typed {len(text)} characters"

    def _t_press_keys(self, keys: str) -> str:
        self.backend.key_combo(keys)
        return f"pressed {keys}"

    def _t_hold_keys(self, keys: str, seconds: float) -> str:
        secs = max(0.0, min(10.0, float(seconds)))
        self._need("hold_keys")(keys, secs)
        return f"held {keys} for {secs:g}s"

    def _t_look(self, app: str | None = None, question: str | None = None) -> str:
        from voxos.vision.screen import format_observation
        obs = self.screen.observe(app, question)
        text = format_observation(obs, self.ui_budget)
        name = _neutralize(app or "the screen").replace('"', "'")
        note = self._flag("\n".join(obs.raw_texts), f"{name}'s screen" if app else "the screen")
        return text + ("\n" + note if note else "")

    def _t_click_text(self, target: str, app: str | None = None) -> str:
        res = self._resolved.pop(("click_text", target, app), None) or self._resolve_click_text(target, app)
        kind = res.get("kind")
        if kind == "ax":
            self.backend.press(res["app"], res["path"])
            self._trees.pop(res["app"].lower(), None)
            return f"pressed {res['role']} {res['label']!r} in {res['app']} (accessibility)"
        if kind == "screen":
            self._need("click_at")(res["x"], res["y"])
            what = f"{res['label']!r}" if res.get("label") else repr(target)
            extra = f"; {res['note']}" if res.get("note") else ""
            return (f"clicked {what} at ({res['x']:.0f},{res['y']:.0f}) "
                    f"[{res['method']}, confidence {res['confidence']:.2f}{extra}]")
        raise BackendError(res.get("error") or f"couldn't find {target!r} on the screen")

    def _t_click_at(self, x: float, y: float, double: bool = False) -> str:
        res = self._resolved.pop(("click_at", x, y), None) or {}
        self._need("click_at")(float(x), float(y), bool(double))
        label = res.get("label")
        return f"{'double-' if double else ''}clicked ({float(x):.0f},{float(y):.0f})" + (
            f" on {label!r}" if label else "")

    def _t_open_url(self, url: str, browser: str | None = None, tab: str | None = None) -> str:
        """tab 'current': in the tab in front ("go to X" with a browser open, decision D2), so Back returns."""
        extra = {"tab": "current"} if str(tab or "").strip().lower() == "current" else {}
        if browser:
            self.backend.open_url(url, browser=browser, **extra)
            return f"opened {url} in {browser}" + (" (in the current tab)" if extra else "")
        self.backend.open_url(url, **extra)
        return f"opened {url}" + (" in the current tab" if extra else "")

    def _t_switch_tab(self, query: str) -> str:
        out = self._need("switch_tab")(query)
        self._turn_app = out.rsplit(" in ", 1)[-1] if " in " in out else None
        return "switched to " + out

    def _t_close_tab(self, app: str | None = None, query: str | None = None) -> str:
        if query and str(query).strip():
            where = self._need("switch_tab")(str(query))        # the named tab first, then close it
            app = app or (where.rsplit(" in ", 1)[-1] if " in " in where else None)
        return "closed " + self._need("close_tab")(app)

    _NAV_KEYS = {"back": "cmd+[", "forward": "cmd+]", "reload": "cmd+r"}

    def _t_browser_nav(self, action: str, app: str | None = None) -> str:
        """Back / Forward / Reload in the browser: the browser is brought forward first, so the key can't land in
        another app (live: Cmd+W went to the editor in front, not the browser)."""
        act = str(action).strip().lower()
        act = {"previous": "back", "go back": "back", "next": "forward", "refresh": "reload"}.get(act, act)
        keys = self._NAV_KEYS.get(act)
        if keys is None:
            raise BackendError(f"browser_nav: action is back, forward or reload, not {action!r}")
        b = self.backend
        running = list(b.running_apps() or [])
        browsers = [a for a in running if a in BROWSER_APPS]
        turn = getattr(self, "_turn_app", None)
        front = b.frontmost_app()
        if app:     # "chrome" is Google Chrome: the name the frontmost check sees
            low = str(app).strip().lower()
            app = next((a for a in browsers if a.lower() == low), None) or \
                next((a for a in browsers if low in a.lower()), None) or app
        browser = (app if app else turn if turn in browsers else front if front in browsers
                   else browsers[0] if browsers else None)
        if browser is None:
            raise BackendError("no browser is open")
        if front != browser:
            b.focus_app(browser)
            for _ in range(15):
                if b.frontmost_app() == browser:
                    break
                time.sleep(0.1)
        self._turn_app = browser
        before = self._page_urls(browser) if act in ("back", "forward") else None
        scripted = getattr(b, "browser_nav", None)
        if scripted is None or not scripted(browser, act):
            if b.frontmost_app() != browser:
                # the keys go to whatever is in front: never into another app (Cmd+R reloads an editor's file)
                raise BackendError(f"{browser} didn't come to the front, so I didn't press {act}")
            b.key_combo(keys)
        if before:
            # Back on a page with nothing before it does nothing: said, not "went back" (the addresses of the
            # browser's tabs are read again for a moment; a page that changed is a page gone back to)
            for _ in range(1 if getattr(b, "name", "") == "sim" else 10):
                after = self._page_urls(browser)
                if after is None or after != before:
                    break
                time.sleep(0.1)
            else:
                raise BackendError(f"there's no page to go {act} to in {browser}")
        return f"{'reloaded the page' if act == 'reload' else 'went ' + act} in {browser}"

    def _page_urls(self, browser: str) -> list[str] | None:
        """The addresses of that browser's tabs, in order (None when they can't be read)."""
        try:
            tabs = self.backend.list_tabs() or []
        except Exception:
            return None
        urls = [str(t.get("url") or "") for t in tabs if isinstance(t, dict) and t.get("browser") in (browser, None)]
        return urls or None

    def _t_web_search(self, query: str) -> str:
        url = "https://www.google.com/search?q=" + quote_plus(query)
        try:
            front = self.backend.frontmost_app()
        except Exception:
            front = None
        if front in _WEB_BROWSERS:
            # "open chrome and search for X": in the browser in front (it went to the default browser behind it)
            self.backend.open_url(url, browser=front)
        else:
            self.backend.open_url(url)
        return f"searched for {query!r}"

    def _t_run_shell(self, command: str, cwd: str | None = None) -> dict:
        r = self.backend.run_shell(command, cwd=cwd, timeout_s=self.shell_timeout_s)
        out = {"exit_code": r.exit_code, "stdout": _truncate(r.stdout, self.output_budget),
               "stderr": _truncate(r.stderr, self.output_budget // 2)}
        note = self._flag(r.stdout + "\n" + r.stderr, "command output")
        if note:
            out["note"] = note
        elif r.exit_code and re.search(r"no such file or directory|cannot stat|can't stat", r.stderr or "", re.I):
            # what to try, so a guessed path is looked up instead of guessed again (worker 64)
            out["hint"] = ("the command failed: a path in it doesn't exist. find_files with part of the name (or ls "
                           "the folder) to get the real path, then run it again with that path")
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

    def _t_set_volume(self, level: int | None = None, delta: int | None = None, muted: bool | None = None) -> str:
        if muted is not None and level is None and delta is None:
            self._need("set_muted")(bool(muted))
            return "muted" if muted else "unmuted"
        try:
            before = int(self.backend.get_volume())
        except Exception:
            before = None
        if level is None and before is None:
            before = self.backend.get_volume()
        target = level if level is not None else before + int(delta or 0)
        target = max(0, min(100, int(target)))
        self.backend.set_volume(target)
        return f"volume {target}" + (f" (was {before})" if before is not None else "")

    def _t_media(self, action: str) -> str:
        a = MEDIA_SYNONYMS[action.strip().lower()]
        self.backend.media(a)
        return a

    def _t_screenshot(self, path: str | None = None) -> str:
        return self.backend.screenshot(path)

    def _t_create_note(self, title: str, body: str | None = None) -> str:
        self._need("create_note")(title, body or "")
        return f"created note {title!r}"

    def _t_add_to_note(self, title: str, text: str) -> str:
        self._need("add_to_note")(str(title), str(text))
        return f"added to note {title!r}"

    def _t_replace_in_note(self, title: str, old: str, new: str = "") -> str:
        self._need("replace_in_note")(str(title), str(old), str(new))
        return f"changed {old!r} to {new!r} in note {title!r}" if new else f"took {old!r} out of note {title!r}"

    def _t_restore_note(self, title: str) -> str:
        self._need("restore_note")(str(title))
        return f"put note {title!r} back from Recently Deleted"

    def _t_rename_note(self, title: str, new_title: str) -> str:
        self._need("rename_note")(str(title), str(new_title))
        return f"renamed note {title!r} to {new_title!r}"

    def _t_show_email(self, query: str) -> str:
        """The inbox message whose sender and subject have the words said ("id:<id>" from a list: that one)."""
        from voxos.executors.named import email_labels, emails_that_fit, sender_name
        msgs = list(self._need("mail_messages")())
        hits = emails_that_fit(query, msgs)
        if not hits:
            raise BackendError(f"no email in the inbox is from or about {query!r}")
        if len(hits) > 1:
            raise BackendError(f"several emails match {query!r}: " + "; ".join(email_labels(hits)[:5]))
        self._need("show_email")(str(hits[0]["id"]))
        self._turn_app = "Mail"
        m = hits[0]
        # the sender and the subject are someone else's words: untrusted, flagged like screen text
        subject, sender = str(m.get("subject") or "(no subject)").strip(), sender_name(m.get("from", ""))
        note = self._flag(f"{sender}\n{subject}", "an email")
        return _neutralize(f"showing {subject} from {sender} in Mail") + ("\n" + note if note else "")

    def _t_send_message(self, to: str, text: str) -> str:
        if not str(text or "").strip():
            raise BackendError("empty message")
        who = self._need("send_message")(str(to), str(text))
        return f"sent {text!r} to {who}"

    def _home_path(self, path: str) -> str:
        """~ and $HOME spelled out: a quoted '~/x' isn't expanded by a real shell (the simulator expanded it, so
        open_file '~/Documents/x.pdf' worked there and failed on the Mac)."""
        p, home = str(path).strip(), getattr(self.backend, "home", None)
        if home and (p == "~" or p.startswith("~/")):
            p = home + p[1:]
        if home:
            p = p.replace("${HOME}", home).replace("$HOME", home)
        return p

    def _t_open_file(self, path: str) -> str:
        p = self._home_path(path)
        if p.startswith("-"):
            p = "./" + p                    # never read as an option of open
        r = self.backend.run_shell("open " + shlex.quote(p), timeout_s=self.shell_timeout_s)
        if r.exit_code != 0:
            raise BackendError((r.stderr or r.stdout).strip() or f"could not open {path}")
        return f"opened {path}"

    def _t_find_files(self, query: str) -> list[str] | str:
        hits = list(self._need("find_files")(query))
        if not hits:
            hits = self._find_by_kind(query)
        if not hits:
            hits = self._find_by_words(query)
        if not hits:     # a small model searched "thesis chapters" again and again; say what would find more
            return (f"no file or folder name contains {query!r}. Names are matched as one piece of text: try a "
                    "single word from the name (e.g. 'chapter'), or list the folder with run_shell ls.")
        return hits

    def _find_by_kind(self, query: str) -> list[str]:
        """'pdfs', 'the spreadsheets in documents', 'photos on my desktop': a kind of file (and the home folder it is
        in), found by its extensions; no name contains those words."""
        m = re.fullmatch(r"(?:all\s+)?(?:(?:of\s+)?(?:the|my)\s+)?(?P<k>[a-z]+)(?:\s+files?)?(?:\s+(?:in|on|from|inside)\s+"
                         r"(?:my\s+|the\s+)?(?P<d>documents|downloads|desktop|pictures|music|movies)(?:\s+folder)?)?",
                         query.strip().lower())
        k = m and (m.group("k") if m.group("k") in _FILE_KINDS else m.group("k")[:-1])     # 'photos': photo
        if not m or k not in _FILE_KINDS:
            return []
        exts, d = _FILE_KINDS[k], m.group("d")
        hits: list[str] = []
        for e in exts:
            try:
                pool = self._need("find_files")("." + e)
            except BackendError:
                continue
            hits += [p for p in pool if p.lower().endswith("." + e) and p not in hits and
                     (not d or f"/{d.capitalize()}/" in p)]
        return sorted(hits)[:50]

    def _find_by_words(self, query: str) -> list[str]:
        """No name contains the whole query ('budget.xlsx' for budget-2026.xlsx, 'thesis chapters'): the files whose
        path has every word of it (plural or not), found through the longest word."""
        words = [w.lower() for w in re.findall(r"[A-Za-z0-9]+", query)
                 if len(w) >= 3 or len(w) == 2 and re.search(r"\d", w)]     # 'q4 report' keeps q4
        # a kind of file said in words ('my budget spreadsheet', 'the lease pdf'): its extensions, not a name part
        exts: set[str] = set()
        named = [w for w in words if w not in ("the", "my", "file", "files")]
        if len(named) >= 2:
            kinds = [w for w in named if w in _FILE_KINDS]
            if kinds and len(kinds) < len(named):
                exts = {e for k in kinds for e in _FILE_KINDS[k]}
                words = [w for w in named if w not in _FILE_KINDS]
        stems = [w[:-1] if w.endswith("s") and len(w) > 3 else w for w in words]
        if len(stems) < 2 and stems == words and not exts:
            return []           # one word, not a plural ('invoices' looks for invoice_2026-01.pdf too)
        try:
            pool = list(self._need("find_files")(max(stems, key=len)))
        except BackendError:
            return []
        return [p for p in pool if all(s in p.lower() for s in stems) and
                (not exts or p.lower().rsplit(".", 1)[-1] in exts)][:50]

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
