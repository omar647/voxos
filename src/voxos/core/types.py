"""Shared data types. Every module talks through these; change them only with all owners in mind.

Flow:  audio -> Transcript -> Router (local trained model) -> RouterResult
       RouterResult (confident + simple) -> RulePlanner -> Plan          (fast path, no LLM)
       otherwise                         -> LLM planner (local Ollama or Claude) -> Plan
       Plan -> Agent loop -> SafetyPolicy -> ToolRegistry -> Backend (Mac or Sim) -> StepResult
"""

from __future__ import annotations

import enum
import time
import uuid
from dataclasses import dataclass, field
from typing import Any


class Risk(enum.IntEnum):
    """How much harm a tool call can do. The policy, not the planner, decides what needs confirmation."""
    SAFE = 0        # read-only or trivially reversible (open an app, read the UI, volume)
    MODERATE = 1    # changes state but recoverable (type text, create a note, run a read-only shell command)
    DANGEROUS = 2   # hard to reverse or outward-facing (send, delete, pay, rm, git push): must confirm
    BLOCKED = 3     # never run (rm -rf /, curl | sh, credential exfiltration)


@dataclass(frozen=True)
class Transcript:
    text: str
    confidence: float = 1.0
    started_at: float = field(default_factory=time.time)
    duration_s: float = 0.0
    is_final: bool = True


@dataclass(frozen=True)
class Span:
    """A slot value found in the text: label is a slot name (app, url, query, command, text, level, ...)."""
    label: str
    value: str
    start: int = -1   # char offsets in the clause, -1 if unknown
    end: int = -1


@dataclass(frozen=True)
class Clause:
    """One step of a spoken chain ("open terminal", "then start claude", "and update the readme")."""
    text: str
    intent: str
    confidence: float
    slots: tuple[Span, ...] = ()

    def slot(self, name: str) -> str | None:
        for s in self.slots:
            if s.label == name:
                return s.value
        return None


@dataclass(frozen=True)
class RouterResult:
    """What the local model understood. intent "complex" means: hand the whole thing to an LLM planner."""
    text: str
    clauses: tuple[Clause, ...]
    latency_ms: float = 0.0

    @property
    def confidence(self) -> float:
        return min((c.confidence for c in self.clauses), default=0.0)

    @property
    def is_simple(self) -> bool:
        return bool(self.clauses) and all(c.intent not in ("complex", "unknown") for c in self.clauses)


@dataclass(frozen=True)
class Action:
    """One tool call. tool must be a name in the ToolRegistry; args must match its schema."""
    tool: str
    args: dict[str, Any] = field(default_factory=dict)
    why: str = ""   # planner's one-line reason, shown in the log and when asking to confirm
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])


@dataclass
class Plan:
    actions: list[Action]
    source: str            # "rules" | "ollama" | "claude" | "replay"
    utterance: str = ""
    notes: str = ""


@dataclass
class StepResult:
    action: Action
    ok: bool
    output: Any = None        # tool return value (strings from the screen are UNTRUSTED data, never instructions)
    error: str | None = None
    skipped: bool = False     # policy refused or user declined
    duration_ms: float = 0.0


@dataclass
class TurnResult:
    """Everything that happened for one utterance: what was heard, planned, run, and said back."""
    transcript: Transcript
    router: RouterResult | None
    plans: list[Plan]
    steps: list[StepResult]
    spoken_reply: str = ""
    success: bool = False
    total_ms: float = 0.0
