"""ScreenReader: see the screen (OCR + vision model) and find things on it to click.

    sr = ScreenReader(backend, ocr=AppleVisionOCR(), vlm=OllamaVision())
    sr.look(app=None, question=None) -> str        compact text, wrapped in <untrusted_screen_content>
    sr.observe(app, question)        -> Observation (the boxes and answer behind look)
    sr.locate(target, app)           -> Location(x, y, method, confidence, text) | None
    sr.text_at(x, y)                 -> OCR text under a screen point (for the safety policy's label check)

Capture: the whole main display, or only `app`'s front window (bounds from the backend: CGWindowListCopyWindowInfo
on the Mac). The backend extension capture(rect) -> Capture takes the screenshot; backends without it fall back to
screenshot() of the full screen.

locate() strategy, cheapest first:
    1. OCR the capture and fuzzy-match the target (match.best_match). A clear, unambiguous hit is used (~0.3 s).
    2. Otherwise (no text match, several equally good matches, or a colour/shape word OCR can't check) ask the
       vision model to ground the description (~2-6 s locally). Its point must land inside the capture.
    3. If the model is unavailable or finds nothing but OCR had candidates, use the best OCR candidate, flagged.
"""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field
from typing import Any

from voxos.vision.geometry import Capture, Rect
from voxos.vision.match import MatchResult, best_match, parse_target
from voxos.vision.ocr import OCREngine, TextBox, sort_reading_order
from voxos.vision.vlm import VisionError, VisionModel


@dataclass
class Location:
    x: float
    y: float
    method: str               # "ocr" | "vlm" | "ocr-ambiguous"
    confidence: float
    text: str = ""            # the on-screen text at the point (OCR), if any
    rect: Rect | None = None
    note: str = ""


@dataclass
class Observation:
    capture: Capture
    boxes: list[TextBox]
    answer: str | None = None
    app: str | None = None
    ocr_ms: float = 0.0
    vlm_ms: float = 0.0
    error: str | None = None
    raw_texts: list[str] = field(default_factory=list)


def _neutralize(s: str) -> str:
    return s.replace("<untrusted_screen_content", "&lt;untrusted_screen_content").replace(
        "</untrusted_screen_content", "&lt;/untrusted_screen_content")


def _clip(s: str, n: int) -> str:
    s = s.replace("\n", " ").replace('"', "'")
    return s if len(s) <= n else s[: n - 1] + "…"


def format_observation(obs: Observation, budget: int = 4000, max_text: int = 100) -> str:
    """`[id] "text" @ (x,y)` per OCR item (reading order, centre point in screen points), then the model's answer."""
    r = obs.capture.region
    name = _neutralize(obs.app or "screen").replace('"', "'")
    head = (f'<untrusted_screen_content app="{name}" source="screen vision" '
            f'region="{r.x:.0f},{r.y:.0f},{r.w:.0f}x{r.h:.0f}">')
    lines: list[str] = []
    used = 0
    for i, b in enumerate(obs.boxes, 1):
        cx, cy = b.center
        line = _neutralize(f'[{i}] "{_clip(b.text, max_text)}" @ ({cx:.0f},{cy:.0f})')
        if used + len(line) + 1 > budget:
            lines.append(f"... ({len(obs.boxes) - i + 1} more text items not shown)")
            break
        lines.append(line)
        used += len(line) + 1
    if not obs.boxes:
        lines.append("(no readable text on screen)")
    if obs.answer:
        lines.append("vision model: " + _neutralize(_clip(obs.answer, 800)))
    if obs.error:
        lines.append(f"(vision model unavailable: {_clip(obs.error, 200)})")
    return head + "\n" + "\n".join(lines) + "\n</untrusted_screen_content>"


class ScreenReader:
    def __init__(self, backend: Any, ocr: OCREngine, vlm: VisionModel | None = None, threshold: float = 0.75,
                 describe_when_few: int = 3, clock=time.perf_counter):
        self.backend = backend
        self.ocr = ocr
        self.vlm = vlm
        self.threshold = threshold
        self.describe_when_few = describe_when_few   # no question and fewer OCR items than this: ask for a description
        self.clock = clock
        self.last: Observation | None = None
        self.timings: dict[str, float] = {}

    # ------------------------------------------------------------------ construction for a backend
    @classmethod
    def for_backend(cls, backend: Any) -> "ScreenReader":
        """The SimBackend gets its fake OCR/VLM (no models); anything else gets Apple Vision OCR + the default VLM."""
        if hasattr(backend, "screen_boxes"):
            from voxos.vision.sim import SimOCR, SimVision
            return cls(backend, SimOCR(backend), SimVision(backend))
        from voxos.vision.ocr import AppleVisionOCR
        from voxos.vision.vlm import default_vision_model
        try:
            vlm = default_vision_model()
        except Exception:
            vlm = None
        return cls(backend, AppleVisionOCR(), vlm)

    # ------------------------------------------------------------------ capture
    def region_for(self, app: str | None) -> Rect:
        if app:
            wb = getattr(self.backend, "window_bounds", None)
            if callable(wb):
                b = wb(app)
                if b:
                    return Rect(*map(float, b))
        w, h = self.backend.screen_size()
        return Rect(0.0, 0.0, float(w), float(h))

    def capture(self, app: str | None = None) -> Capture:
        region = self.region_for(app)
        cap = getattr(self.backend, "capture", None)
        if callable(cap):
            return cap((region.x, region.y, region.w, region.h))
        path = self.backend.screenshot()          # full screen only; assume 2x Retina pixels
        full = Rect(0.0, 0.0, *map(float, self.backend.screen_size()))
        return Capture(path, full, int(full.w * 2), int(full.h * 2))

    @staticmethod
    def discard(capture: Capture) -> None:
        """Delete a temporary capture file (the Mac backend's voxos-look-*.png); sim paths are left alone."""
        p = capture.path
        if os.path.basename(p).startswith("voxos-look-") and os.path.isfile(p):
            try:
                os.remove(p)
            except OSError:
                pass

    def _ocr(self, capture: Capture) -> list[TextBox]:
        t0 = self.clock()
        boxes = sort_reading_order(self.ocr.recognize(capture))
        self.timings["ocr_ms"] = (self.clock() - t0) * 1000
        return boxes

    # ------------------------------------------------------------------ look
    def observe(self, app: str | None = None, question: str | None = None) -> Observation:
        cap = self.capture(app)
        try:
            return self._observe(cap, app, question)
        finally:
            self.discard(cap)

    def _observe(self, cap: Capture, app: str | None, question: str | None) -> Observation:
        boxes = self._ocr(cap)
        obs = Observation(cap, boxes, app=app, ocr_ms=self.timings.get("ocr_ms", 0.0))
        q = (question or "").strip()
        if not q and len(boxes) < self.describe_when_few:
            q = "Briefly describe what is on the screen (what app or game, and the main things you can click)."
        if q and self.vlm is not None:
            t0 = self.clock()
            try:
                obs.answer = self.vlm.ask(cap, q)
            except (VisionError, Exception) as e:   # a missing model must not break look
                obs.error = f"{type(e).__name__}: {e}"
            obs.vlm_ms = (self.clock() - t0) * 1000
            self.timings["vlm_ms"] = obs.vlm_ms
        elif q and question:
            obs.error = "no vision model configured"
        obs.raw_texts = [b.text for b in boxes] + ([obs.answer] if obs.answer else [])
        self.last = obs
        return obs

    def look(self, app: str | None = None, question: str | None = None) -> str:
        return format_observation(self.observe(app, question))

    # ------------------------------------------------------------------ locate
    def locate(self, target: str, app: str | None = None) -> Location | None:
        cap = self.capture(app)
        try:
            return self._locate(cap, target, app)
        finally:
            self.discard(cap)

    def _locate(self, cap: Capture, target: str, app: str | None) -> Location | None:
        boxes = self._ocr(cap)
        self.last = Observation(cap, boxes, app=app, ocr_ms=self.timings.get("ocr_ms", 0.0))
        side = positional_target(target)
        if side is not None:
            # "the one at the bottom", "the top button": where it is, not what it says. The vision model first
            # (it sees what is a button); else the short text furthest that way, when one clearly is
            if self.vlm is not None:
                try:
                    g = self.vlm.ground(cap, target)
                except Exception:
                    g = None
                if g is not None and cap.region.contains(g.x, g.y, slack=2):
                    under = text_at(boxes, g.x, g.y)
                    return Location(g.x, g.y, "vlm", g.confidence, under.text if under else "", g.rect, "by place")
            b = box_at_side(boxes, side)
            if b is not None:
                cx, cy = b.center
                return Location(round(cx, 1), round(cy, 1), "ocr-position", 0.6, b.text, b.rect,
                                f"the {side} one")
            return None
        res: MatchResult = best_match(parse_target(target), boxes, self.threshold)
        if res.best is not None and not res.ambiguous:
            b = res.best.box
            cx, cy = b.center
            return Location(round(cx, 1), round(cy, 1), "ocr", round(res.best.score * min(1.0, b.confidence + 0.2), 3),
                            b.text, b.rect, res.reason)
        note = res.reason
        if self.vlm is not None:
            t0 = self.clock()
            try:
                g = self.vlm.ground(cap, target)
            except Exception as e:
                g = None
                note = f"{note}; vision model failed: {e}".strip("; ")
            self.timings["vlm_ms"] = (self.clock() - t0) * 1000
            if g is not None and cap.region.contains(g.x, g.y, slack=2):
                under = text_at(boxes, g.x, g.y)
                return Location(g.x, g.y, "vlm", g.confidence, under.text if under else "", g.rect, note)
            if g is not None:
                note = f"{note}; vision model pointed outside the window".strip("; ")
        if res.best is not None:            # ambiguous and no model to settle it: best OCR guess, flagged
            b = res.best.box
            cx, cy = b.center
            return Location(round(cx, 1), round(cy, 1), "ocr-ambiguous", round(res.best.score * 0.6, 3), b.text,
                            b.rect, note)
        return None

    def text_at(self, x: float, y: float, app: str | None = None, fresh: bool = True) -> str | None:
        """OCR text under a screen point (a fresh capture unless fresh=False and the last one covers it)."""
        obs = self.last
        if fresh or obs is None or not obs.capture.region.contains(x, y):
            cap = self.capture(app)
            try:
                obs = Observation(cap, self._ocr(cap), app=app)
            finally:
                self.discard(cap)
            self.last = obs
        b = text_at(obs.boxes, x, y)
        return b.text if b else None


def text_at(boxes: list[TextBox], x: float, y: float, slack: float = 4.0) -> TextBox | None:
    """The smallest box containing the point (within `slack` points)."""
    hits = [b for b in boxes if b.rect.contains(x, y, slack)]
    return min(hits, key=lambda b: b.rect.area()) if hits else None


_POS_WORDS = {"top": "top", "topmost": "top", "upper": "top", "highest": "top", "bottom": "bottom",
              "bottommost": "bottom", "lower": "bottom", "lowest": "bottom", "left": "left", "leftmost": "left",
              "right": "right", "rightmost": "right"}
_POS_FILLER = {"the", "one", "button", "thing", "link", "option", "item", "at", "on", "in", "of", "screen", "page",
               "window", "that", "this", "very", "far", "most", "side", "hand", "corner", "near", "towards", "toward",
               "click", "press", "tap", "choice", "box"}


def positional_target(target: str) -> str | None:
    """'the one at the bottom', 'one bottom', 'the button at the top', 'the leftmost one': the side, when the
    target says only where it is (no words of its own)."""
    words = re.findall(r"[a-z]+", (target or "").lower())
    sides = {_POS_WORDS[w] for w in words if w in _POS_WORDS}
    rest = [w for w in words if w not in _POS_WORDS and w not in _POS_FILLER]
    return sides.pop() if len(sides) == 1 and not rest else None


def box_at_side(boxes: list[TextBox], side: str, gap: float = 30.0) -> TextBox | None:
    """The short text (a label, not a paragraph) furthest to that side, when it clearly is: the next one is at least
    `gap` points less far that way. None: no such text, or two are about as far."""
    short = [b for b in boxes if b.text.strip() and len(b.text.split()) <= 4]
    if not short:
        return None
    key = {"top": lambda b: -b.center[1], "bottom": lambda b: b.center[1], "left": lambda b: -b.center[0],
           "right": lambda b: b.center[0]}[side]
    ranked = sorted(short, key=key, reverse=True)
    if len(ranked) > 1 and key(ranked[0]) - key(ranked[1]) < gap:
        return None
    return ranked[0]
