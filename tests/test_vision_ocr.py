"""OCR parsing with fake VNRecognizedTextObservations, AppleVisionOCR with a fake Vision module, and a real
read-only OCR smoke test on this Mac's screen (mac marker)."""

import os
import subprocess
import tempfile
from types import SimpleNamespace

import pytest

from voxos.vision.geometry import Capture, Rect
from voxos.vision.ocr import AppleVisionOCR, OCRError, TextBox, parse_observations, sort_reading_order

from test_vision_geometry import Cand, Obs


def cap():
    return Capture("/tmp/x.png", Rect(0, 0, 1000, 1000), 2000, 2000)


def cgrect(x, y, w, h):
    return SimpleNamespace(origin=SimpleNamespace(x=x, y=y), size=SimpleNamespace(width=w, height=h))


def test_parse_accepts_cgrect_and_tuple_boxes():
    out = parse_observations([Obs("A", cgrect(0.1, 0.8, 0.1, 0.05)), Obs("B", ((0.5, 0.8), (0.1, 0.05)))], cap())
    assert [b.text for b in out] == ["A", "B"]
    assert out[0].y == pytest.approx(150.0) and out[1].x == pytest.approx(500.0)


def test_parse_drops_blank_low_confidence_and_candidate_less():
    obs = [Obs("  ", ((0, 0), (0.1, 0.1))), Obs("faint", ((0, 0), (0.1, 0.1)), conf=0.1),
           Obs(None, ((0, 0), (0.1, 0.1))), Obs(" ok ", ((0, 0), (0.1, 0.1)))]
    out = parse_observations(obs, cap())
    assert [b.text for b in out] == ["ok"]
    assert out[0].confidence == pytest.approx(0.9)


def test_parse_survives_broken_observations():
    class Broken:
        def topCandidates_(self, n):
            raise RuntimeError("boom")
    assert parse_observations([Broken(), Obs("x", ((0, 0), (0.1, 0.1)))], cap())[0].text == "x"


def test_reading_order_rows_then_columns():
    boxes = [TextBox("right", 1, 500, 102, 50, 20), TextBox("left", 1, 10, 100, 50, 20),
             TextBox("below", 1, 10, 200, 50, 20), TextBox("top", 1, 300, 10, 50, 20)]
    assert [b.text for b in sort_reading_order(boxes)] == ["top", "left", "right", "below"]


class FakeReq:
    def __init__(self, results):
        self._results = results
        self.level = self.correction = self.langs = None

    def setRecognitionLevel_(self, v):
        self.level = v

    def setUsesLanguageCorrection_(self, v):
        self.correction = v

    def setRecognitionLanguages_(self, v):
        self.langs = v

    def results(self):
        return self._results


class FakeVision:
    VNRequestTextRecognitionLevelAccurate = 0

    def __init__(self, results, ok=True):
        self.req = FakeReq(results)
        self.ok = ok
        outer = self

        class Handler:
            @staticmethod
            def alloc():
                return Handler()

            def initWithCGImage_options_(self, img, opts):
                outer.image = img
                return self

            def performRequests_error_(self, reqs, err):
                outer.performed = reqs
                return (outer.ok, None if outer.ok else "bad image")

        class Req:
            @staticmethod
            def alloc():
                return Req()

            def init(self):
                return outer.req
        self.VNImageRequestHandler = Handler
        self.VNRecognizeTextRequest = Req


class FakeQuartz:
    def CGImageSourceCreateWithURL(self, url, opts):
        return None if "missing" in url else ("src", url)

    def CGImageSourceCreateImageAtIndex(self, src, i, opts):
        return ("img", src)


class FakeFoundation:
    class NSURL:
        @staticmethod
        def fileURLWithPath_(p):
            return p


def test_apple_ocr_uses_accurate_level_and_converts():
    v = FakeVision([Obs("Settings", ((0.25, 0.5), (0.5, 0.1)))])
    ocr = AppleVisionOCR(vision=v, quartz=FakeQuartz(), foundation=FakeFoundation(), languages=["en-US"])
    out = ocr.recognize(Capture("/tmp/s.png", Rect(0, 0, 1000, 1000), 2000, 2000))
    assert v.req.level == 0 and v.req.correction is True and v.req.langs == ["en-US"]
    assert out == [TextBox("Settings", 0.9, 250.0, 400.0, 500.0, 100.0)]


def test_apple_ocr_errors():
    ocr = AppleVisionOCR(vision=FakeVision([]), quartz=FakeQuartz(), foundation=FakeFoundation())
    with pytest.raises(OCRError):
        ocr.recognize(Capture("/tmp/missing.png", Rect(0, 0, 10, 10), 20, 20))
    bad = AppleVisionOCR(vision=FakeVision([], ok=False), quartz=FakeQuartz(), foundation=FakeFoundation())
    with pytest.raises(OCRError):
        bad.recognize(Capture("/tmp/s.png", Rect(0, 0, 10, 10), 20, 20))


# ------------------------------------------------------------------ real Mac (read-only)
@pytest.mark.mac
def test_real_screen_size():
    from voxos.executors.mac import MacBackend
    w, h = MacBackend().screen_size()
    assert 600 <= w <= 8000 and 400 <= h <= 5000


@pytest.mark.mac
def test_real_ocr_on_a_screenshot_of_this_screen():
    from voxos.executors.mac import MacBackend
    m = MacBackend()
    c = m.capture()
    try:
        assert c.px_w >= c.region.w and os.path.getsize(c.path) > 1000
        boxes = AppleVisionOCR().recognize(c)
    finally:
        os.remove(c.path)
    assert boxes, "no text recognised on the current screen (Screen Recording permission?)"
    assert all(-1 <= b.x <= c.region.w + 1 and -1 <= b.y <= c.region.h + 1 for b in boxes)


@pytest.mark.mac
def test_real_ocr_reads_known_text():
    """Render known text into an image with AppKit and check OCR reads it at the right place."""
    from test_vision_vlm import render_button
    path = render_button(text="VOXOS VISION 42", colour=(1, 1, 1), size=(800, 400), rect=(100, 150, 600, 100))
    try:
        boxes = AppleVisionOCR().recognize(Capture(path, Rect(0, 0, 400, 200), 800, 400))   # a 2x image
    finally:
        os.remove(path)
    hit = [b for b in boxes if "VISION" in b.text.upper()]
    assert hit
    cx, cy = hit[0].center
    assert 50 <= cx <= 350 and 75 <= cy <= 125          # inside the drawn rect, in points
