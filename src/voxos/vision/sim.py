"""Fakes for the simulated desktop: OCR and a vision model that read SimBackend's screen boxes directly.

SimBackend's `screen` setup lists boxes {"text", "x", "y", "w", "h", "label"?, "on_click"?}. SimOCR "reads" the
boxes that have text; SimVision also sees "label" (a visual description such as "red circle enemy" for things
with no text) and grounds descriptions against text + label. SimVision answers in capture PIXELS (the sim captures
at 2x, like a Retina Mac) and goes through the same pixel -> point conversion as the real models.
No model is ever called.
"""

from __future__ import annotations

from typing import Any

from voxos.vision.geometry import Capture
from voxos.vision.match import normalize, parse_target, score_text
from voxos.vision.ocr import TextBox, sort_reading_order
from voxos.vision.vlm import EncodedImage, Grounding, to_grounding

_STOP = {"the", "a", "an", "on", "of", "in", "at", "to", "button", "link", "icon", "thing", "one", "click", "that",
         "says", "with", "is", "screen"}


def _visible(backend: Any, capture: Capture) -> list[dict]:
    r = capture.region
    out = []
    for b in backend.screen_boxes():
        cx, cy = b["x"] + b["w"] / 2, b["y"] + b["h"] / 2
        if r.contains(cx, cy):
            out.append(b)
    return out


class SimOCR:
    def __init__(self, backend: Any):
        self.backend = backend
        self.calls = 0

    def recognize(self, capture: Capture) -> list[TextBox]:
        self.calls += 1
        return sort_reading_order([TextBox(str(b["text"]), 0.99, float(b["x"]), float(b["y"]), float(b["w"]),
                                           float(b["h"])) for b in _visible(self.backend, capture) if b.get("text")])


class SimVision:
    name = "sim"

    def __init__(self, backend: Any):
        self.backend = backend
        self.asked: list[str] = []
        self.grounded: list[str] = []

    def ask(self, capture: Capture, question: str) -> str:
        self.asked.append(question)
        seen = [f'"{b["text"]}"' if b.get("text") else b.get("label", "") for b in _visible(self.backend, capture)]
        seen = [s for s in seen if s]
        return ("The screen shows " + ", ".join(seen) + ".") if seen else "The screen is empty."

    def ground(self, capture: Capture, description: str) -> Grounding | None:
        self.grounded.append(description)
        t = parse_target(description)
        want = {w for w in normalize(description).split() if w not in _STOP}
        best, best_s = None, 0.0
        for b in _visible(self.backend, capture):
            s = score_text(t.core, b.get("text", "")) if t.core else 0.0
            label = set(normalize(b.get("label", "") + " " + b.get("text", "")).split())
            if want:
                s = max(s, len(want & label) / len(want))
                if t.descriptors and not set(t.descriptors) <= label:
                    s *= 0.5                          # it says START, but it isn't the red one
            if s > best_s:
                best, best_s = b, s
        if best is None or best_s < 0.5:
            return None
        r, sx, sy = capture.region, capture.scale_x, capture.scale_y
        x1, y1 = (best["x"] - r.x) * sx, (best["y"] - r.y) * sy
        img = EncodedImage("", "image/png", capture.px_w, capture.px_h, capture.px_w, capture.px_h)
        return to_grounding((x1, y1, x1 + best["w"] * sx, y1 + best["h"] * sy), capture, img, "sim", 0.7)
