"""Coordinate systems for screen vision, and the conversions between them.

Four spaces meet here:

1. Screen points (the one every Backend method uses): origin at the top-left of the main display, y grows down,
   units are macOS points. click_at(x, y) and window bounds from CGWindowListCopyWindowInfo are in this space.
2. Capture pixels: a screenshot of a region (the whole screen or one window) is stored in pixels. On a Retina
   display one point is 2 pixels, so a 1512x982 pt screen captures as 3024x1964 px. The scale is measured from the
   image (px_w / region.w), never assumed.
3. Vision-framework normalized boxes: VNRecognizedTextObservation.boundingBox is (x, y, w, h) in 0..1 of the image,
   with the origin at the BOTTOM-left (y grows up).
4. Model pixels: a vision model sees a resized copy of the capture (e.g. 1232x784 px). qwen2.5-VL and Claude answer
   in absolute pixels of the image they were sent, so their boxes are scaled back by sent size -> region points.

Everything returned to callers is in screen points.
"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class Rect:
    """A rectangle in screen points, top-left origin."""
    x: float
    y: float
    w: float
    h: float

    @property
    def cx(self) -> float:
        return self.x + self.w / 2

    @property
    def cy(self) -> float:
        return self.y + self.h / 2

    @property
    def center(self) -> tuple[float, float]:
        return self.cx, self.cy

    def contains(self, x: float, y: float, slack: float = 0.0) -> bool:
        return (self.x - slack <= x <= self.x + self.w + slack) and (self.y - slack <= y <= self.y + self.h + slack)

    def area(self) -> float:
        return max(0.0, self.w) * max(0.0, self.h)


@dataclass(frozen=True)
class Capture:
    """A screenshot of `region` (screen points) stored at `path`, px_w x px_h pixels."""
    path: str
    region: Rect
    px_w: int
    px_h: int

    @property
    def scale_x(self) -> float:        # pixels per point (2.0 on Retina)
        return self.px_w / self.region.w if self.region.w else 1.0

    @property
    def scale_y(self) -> float:
        return self.px_h / self.region.h if self.region.h else 1.0

    def norm_to_points(self, nx: float, ny: float, nw: float, nh: float, bottom_left: bool = True) -> Rect:
        """A normalized (0..1) box of this capture -> screen points. Vision's boxes are bottom-left origin."""
        r = self.region
        top = (1.0 - ny - nh) if bottom_left else ny
        return Rect(r.x + nx * r.w, r.y + top * r.h, nw * r.w, nh * r.h)

    def px_to_points(self, px: float, py: float, sent_w: float | None = None, sent_h: float | None = None
                     ) -> tuple[float, float]:
        """A pixel of the image a model saw (sent_w x sent_h; default: the capture itself) -> screen points."""
        sw = sent_w or self.px_w
        sh = sent_h or self.px_h
        r = self.region
        return r.x + px * r.w / sw, r.y + py * r.h / sh

    def px_rect_to_points(self, x1: float, y1: float, x2: float, y2: float, sent_w: float | None = None,
                          sent_h: float | None = None) -> Rect:
        ax, ay = self.px_to_points(min(x1, x2), min(y1, y2), sent_w, sent_h)
        bx, by = self.px_to_points(max(x1, x2), max(y1, y2), sent_w, sent_h)
        return Rect(ax, ay, bx - ax, by - ay)


def fit_size(w: int, h: int, max_pixels: int | None = None, max_side: int | None = None, multiple: int = 1
             ) -> tuple[int, int]:
    """Largest size with the same aspect ratio within max_pixels / max_side, rounded DOWN to `multiple`
    (qwen2.5-VL's processor works in 28 px patches: an image already sized to multiples of 28 and under its pixel
    budget is not resized again, so the model's pixel coordinates are exactly the sent image's)."""
    if w <= 0 or h <= 0:
        raise ValueError("empty image")
    f = 1.0
    if max_pixels and w * h > max_pixels:
        f = min(f, math.sqrt(max_pixels / (w * h)))
    if max_side and max(w, h) * f > max_side:
        f = min(f, max_side / max(w, h))
    nw, nh = w * f, h * f
    m = max(1, int(multiple))
    nw = max(m, int(nw // m) * m)
    nh = max(m, int(nh // m) * m)
    return nw, nh
