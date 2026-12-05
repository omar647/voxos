"""On-device OCR with Apple's Vision framework (VNRecognizeTextRequest, accurate level), through pyobjc.

    ocr = AppleVisionOCR()
    boxes = ocr.recognize(capture)      # [TextBox(text, confidence, x, y, w, h)] in screen points, top-left origin

Vision reports each observation's box normalized to the image with a bottom-left origin; parse_observations() turns
that into screen points using the capture's region (geometry.Capture.norm_to_points), so Retina scale and window
offsets are handled in one place. The pure parsing is separate from the pyobjc calls, so it is unit-tested with fake
observations; everything OS-facing (Vision, Quartz, Foundation) is injectable.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Protocol, runtime_checkable

from voxos.vision.geometry import Capture, Rect


@dataclass(frozen=True)
class TextBox:
    text: str
    confidence: float
    x: float          # screen points, top-left of the box
    y: float
    w: float
    h: float

    @property
    def rect(self) -> Rect:
        return Rect(self.x, self.y, self.w, self.h)

    @property
    def center(self) -> tuple[float, float]:
        return self.x + self.w / 2, self.y + self.h / 2


@runtime_checkable
class OCREngine(Protocol):
    def recognize(self, capture: Capture) -> list[TextBox]: ...


class OCRError(RuntimeError):
    pass


def _bbox(obs: Any) -> tuple[float, float, float, float]:
    bb = obs.boundingBox()
    if hasattr(bb, "origin"):                       # CGRect from pyobjc
        return float(bb.origin.x), float(bb.origin.y), float(bb.size.width), float(bb.size.height)
    (x, y), (w, h) = bb                             # ((x, y), (w, h)) tuples
    return float(x), float(y), float(w), float(h)


def parse_observations(observations: Iterable[Any], capture: Capture, min_confidence: float = 0.3) -> list[TextBox]:
    """VNRecognizedTextObservation-like objects -> TextBoxes in screen points, reading order (top-down, left-right).
    Observations without a candidate, with blank text, or below min_confidence are dropped."""
    out: list[TextBox] = []
    for obs in observations or []:
        try:
            cands = obs.topCandidates_(1)
        except Exception:
            continue
        if not cands:
            continue
        cand = cands[0]
        text = str(cand.string() or "").strip()
        conf = float(cand.confidence())
        if not text or conf < min_confidence:
            continue
        nx, ny, nw, nh = _bbox(obs)
        r = capture.norm_to_points(nx, ny, nw, nh, bottom_left=True)
        out.append(TextBox(text, conf, round(r.x, 1), round(r.y, 1), round(r.w, 1), round(r.h, 1)))
    return sort_reading_order(out)


def sort_reading_order(boxes: list[TextBox]) -> list[TextBox]:
    """Rows (boxes whose vertical centres are within half a line of each other), then left to right."""
    rows: list[list[TextBox]] = []
    for b in sorted(boxes, key=lambda b: (b.y + b.h / 2, b.x)):
        cy = b.y + b.h / 2
        if rows:
            last = rows[-1]
            lcy = sum(x.y + x.h / 2 for x in last) / len(last)
            lh = max(x.h for x in last)
            if abs(cy - lcy) <= max(lh, b.h) / 2:
                last.append(b)
                continue
        rows.append([b])
    return [b for row in rows for b in sorted(row, key=lambda b: b.x)]


class AppleVisionOCR:
    """VNRecognizeTextRequest at the accurate level with language correction. ~0.2-0.6 s for a Retina screen."""

    def __init__(self, vision: Any = None, quartz: Any = None, foundation: Any = None, languages: list[str] | None = None,
                 min_confidence: float = 0.3, language_correction: bool = True):
        self._vision, self._quartz, self._foundation = vision, quartz, foundation
        self.languages = languages
        self.min_confidence = min_confidence
        self.language_correction = language_correction

    def _mods(self):
        try:
            if self._vision is None:
                import Vision
                self._vision = Vision
            if self._quartz is None:
                import Quartz
                self._quartz = Quartz
            if self._foundation is None:
                import Foundation
                self._foundation = Foundation
        except ImportError as e:   # pragma: no cover
            raise OCRError(f"Apple Vision OCR needs pyobjc-framework-Vision: {e}") from None
        return self._vision, self._quartz, self._foundation

    def load_image(self, path: str):
        _, Q, F = self._mods()
        url = F.NSURL.fileURLWithPath_(path)
        src = Q.CGImageSourceCreateWithURL(url, None)
        if src is None:
            raise OCRError(f"cannot read image {path}")
        img = Q.CGImageSourceCreateImageAtIndex(src, 0, None)
        if img is None:
            raise OCRError(f"cannot decode image {path}")
        return img

    def observations(self, path: str) -> list:
        V, _, _ = self._mods()
        img = self.load_image(path)
        handler = V.VNImageRequestHandler.alloc().initWithCGImage_options_(img, None)
        req = V.VNRecognizeTextRequest.alloc().init()
        req.setRecognitionLevel_(V.VNRequestTextRecognitionLevelAccurate)
        req.setUsesLanguageCorrection_(bool(self.language_correction))
        if self.languages:
            req.setRecognitionLanguages_(list(self.languages))
        ok, err = handler.performRequests_error_([req], None)
        if not ok:
            raise OCRError(f"Vision text recognition failed: {err}")
        return list(req.results() or [])

    def recognize(self, capture: Capture) -> list[TextBox]:
        return parse_observations(self.observations(capture.path), capture, self.min_confidence)
