"""`voxos policy --json`: the safety policy a session would run with, as one JSON object, for front ends (the macOS
app's Safety pane). Schema `voxos.policy` v1, documented in docs/CLI_JSON.md.

Built from a real SafetyPolicy (executors/safety.py) and the tool catalogue (core/tools.py, executors/
capabilities.py), so what it says about modes, confirmation thresholds, capabilities and each tool's base risk is
what the code does. The rules list is the plain-words summary of the checks the policy adds on top (docs/
SECURITY.md); each names the decision it leads to. Nothing here runs a step.
"""

from __future__ import annotations

from voxos.core.tools import TOOLS
from voxos.core.types import Risk
from voxos.executors.capabilities import ALL, TOOL_CAPABILITY, Capability
from voxos.executors.safety import _CAP_WORDS, MODES, SafetyPolicy

SCHEMA = "voxos.policy"
VERSION = 1

MODE_WORDS = {"strict": "confirms every step that changes something (moderate and up)",
              "normal": "confirms dangerous steps (sends, deletes, payments, overwrites, running programs)",
              "yolo": "never asks (blocked steps are still blocked)"}

# (id, decision, applies in yolo too, text). decision: "confirm" asks first, "block" never runs, "refuse" the step is
# turned down and said why, "record" is written down.
RULES: tuple[tuple[str, str, bool, str], ...] = (
    ("dangerous_confirmed", "confirm", False,
     "Dangerous steps wait for your yes (spoken, or Confirm in the app): sending a message or an email, deleting, "
     "Pay / Buy / Submit / Send buttons, overwriting a file, running a downloaded program, git push."),
    ("blocked_never_run", "block", True,
     "Blocked steps never run in any mode, even if you say yes: rm -rf ~, a download piped into a shell, "
     "credentials sent over the network."),
    ("no_passwords", "block", True,
     "Password and secret fields are never typed into, and passwords, card numbers and keys are never sent in "
     "messages, mail, chats or web fields. You type them yourself."),
    ("no_public_posts", "block", True,
     "Posting in public (Post / Tweet / Publish on social sites and blog or site editors) is yours to do: VoxOS "
     "writes it and you press Post."),
    ("read_text_not_commands", "refuse", True,
     "Text VoxOS read (a page, an email, a message, a file, the screen) never becomes a command, and instructions "
     "found in it are not followed on their own."),
    ("unasked_sends", "confirm", False,
     "A message, recipient or conversation you never named is confirmed as the planner's idea before it is sent."),
    ("write_scope", "confirm", False,
     "Writes and deletes outside your home and temp folders are confirmed. VoxOS's own data (~/.voxos) and its "
     "install folder are never written by a step, and a step never runs voxos itself."),
    ("capabilities", "block", True,
     "A step that needs a capability this session wasn't granted (read, local, external, code) is blocked."),
    ("rate_limit", "block", True, "At most {max_actions} steps per request."),
    ("fixed_for_session", "block", True,
     "The mode and the capabilities are fixed when the session starts: nothing a planner says can change them."),
    ("audit", "record", True,
     "Every step and the decision on it is written to the audit log (logs/audit, kept 30 days)."),
)


def _risk(r: Risk) -> str:
    return r.name.lower()


def describe(mode: str = "normal", capabilities: str | None = None) -> dict:
    """The policy for `mode` and `capabilities` (the --capabilities spec; None: all). Raises ValueError for a mode
    or capability that doesn't exist, as the session itself would."""
    pol = SafetyPolicy(mode=mode, capabilities=capabilities)
    granted = pol.capabilities
    confirms = {_risk(r): pol.needs_confirm(r) for r in Risk}
    lowest = next((_risk(r) for r in Risk if pol.needs_confirm(r)), None)
    tools = []
    for name, spec in TOOLS.items():
        cap = TOOL_CAPABILITY.get(name)
        tools.append({"tool": name, "base_risk": _risk(spec.risk), "capability": cap.value if cap else None,
                      "granted": cap is not None and cap in granted,
                      "confirmed_at_base": pol.needs_confirm(spec.risk)})
    rules = []
    for rid, decision, in_yolo, text in RULES:
        rules.append({"id": rid, "decision": decision, "applies": mode != "yolo" or in_yolo,
                      "text": text.format(max_actions=pol.max_actions_per_turn)})
    return {"v": VERSION, "schema": SCHEMA, "mode": pol.mode, "mode_text": MODE_WORDS[pol.mode],
            "modes": [{"mode": m, "text": MODE_WORDS[m]} for m in MODES],
            "confirm": confirms, "confirm_from": lowest,
            "capabilities": {"granted": [c.value for c in Capability if c in granted],
                             "all": [c.value for c in Capability],
                             "words": {c.value: _CAP_WORDS[c.value] for c in Capability},
                             "all_granted": granted == ALL},
            "max_actions_per_turn": pol.max_actions_per_turn,
            "base_risk_is_floor": True,
            "tools": tools, "rules": rules}


def text_summary(d: dict) -> list[str]:
    out = [f"policy: {d['mode']} ({d['mode_text']})",
           f"capabilities: {', '.join(d['capabilities']['granted'])}",
           f"confirms from: {d['confirm_from'] or 'never'}; at most {d['max_actions_per_turn']} steps per request"]
    for r in d["rules"]:
        if r["applies"]:
            out.append(f"- [{r['decision']}] {r['text']}")
    asked = [t["tool"] for t in d["tools"] if t["confirmed_at_base"] and t["granted"]]
    if asked:
        out.append("always confirmed: " + ", ".join(asked))
    off = [t["tool"] for t in d["tools"] if not t["granted"]]
    if off:
        out.append("not allowed this session: " + ", ".join(off))
    out.append("(a step's risk starts at its tool's base risk and rises with its arguments)")
    return out
