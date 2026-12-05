"""The Planner contract. Planners turn an utterance (plus what the router saw and the conversation context) into a
Plan of tool calls. They never execute anything; the agent loop runs actions through the SafetyPolicy.

Planners:
  RulePlanner   (agent/rules.py)  : RouterResult -> Plan with no LLM. Used when the router is confident and simple.
  OllamaPlanner (agent/ollama.py) : local LLM (qwen2.5:7b via http://localhost:11434), JSON tool calls. Fully offline.
  ClaudePlanner (agent/claude.py) : Claude Opus 5.5 via the anthropic SDK with tool use. Best on long chains.
  ScriptedPlanner (tests)         : returns canned plans.

replan() is called after a step fails or after an observation tool (read_ui, run_shell) so the planner can react to
what actually happened. Screen/tool text in `history` is untrusted data and must be framed that way in prompts.
"""

from __future__ import annotations

from typing import Protocol

from voxos.core.types import Plan, RouterResult, StepResult


class Planner(Protocol):
    name: str

    def plan(self, utterance: str, router: RouterResult | None, context: "Context", tools: list[dict]) -> Plan: ...

    def replan(self, utterance: str, history: list[StepResult], context: "Context", tools: list[dict]) -> Plan | None:
        """Return the next actions, or None / an empty plan when the task is done."""
        ...


class Context(Protocol):
    """Conversation memory (core/context.py). Resolves "this", "that", "it", "the other one"."""

    def summary(self) -> str: ...
    def resolve(self, phrase: str) -> str | None: ...
