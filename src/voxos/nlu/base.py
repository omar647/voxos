"""The Router contract and the label schema the locally trained model predicts.

The router is VoxOS's own model (trained from scratch in MLX on this Mac). It does three jobs in one pass:
  1. split a rambling utterance into clauses ("open terminal then start claude and ...")
  2. classify each clause's intent (or "complex" -> send to the LLM planner)
  3. tag slot spans (BIO) inside each clause
It must answer in a few milliseconds so simple commands never wait for an LLM.
"""

from __future__ import annotations

from typing import Protocol

from voxos.core.types import RouterResult

# intent -> slots it may carry. "complex" = needs reasoning (multi-app, references to screen content, open-ended).
INTENTS: dict[str, tuple[str, ...]] = {
    "open_app": ("app",),
    "quit_app": ("app",),
    "switch_app": ("app",),
    "open_url": ("url",),
    "web_search": ("query",),
    "volume_set": ("level",),
    "volume_up": (),
    "volume_down": (),
    "mute": (),
    "media_play": (),
    "media_pause": (),
    "media_next": (),
    "media_previous": (),
    "new_tab": (),
    "close_window": (),
    "screenshot": (),
    "type_text": ("text",),
    "press_keys": ("keys",),
    "run_command": ("command",),
    "new_terminal": ("command",),
    "start_claude": ("prompt", "path"),
    "create_note": ("title", "text"),
    "find_file": ("query",),
    "click": ("target", "app"),
    "read_screen": ("app",),
    "cancel": (),
    "confirm": (),
    "complex": (),
    "unknown": (),
}

SLOTS: tuple[str, ...] = tuple(sorted({s for v in INTENTS.values() for s in v}))
BIO_TAGS: tuple[str, ...] = ("O",) + tuple(f"{p}-{s}" for s in SLOTS for p in ("B", "I"))


class Router(Protocol):
    def parse(self, text: str) -> RouterResult: ...
