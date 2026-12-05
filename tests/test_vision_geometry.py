"""Coordinate systems: Vision's normalized bottom-left boxes, Retina pixels, window offsets -> screen points."""

import pytest

from voxos.vision.geometry import Capture, Rect, fit_size
from voxos.vision.ocr import parse_observations


def cap(region=(0, 0, 1512, 982), scale=2.0):
    r = Rect(*map(float, region))
    return Capture("/tmp/x.png", r, int(r.w * scale), int(r.h * scale))


def test_capture_scale_is_measured_from_the_image():
    c = cap(scale=2.0)
    assert (c.px_w, c.px_h) == (3024, 1964)
    assert c.scale_x == pytest.approx(2.0) and c.scale_y == pytest.approx(2.0)
    assert cap(scale=1.0).scale_x == 1.0


def test_norm_bottom_left_flips_y():
    c = cap((0, 0, 1000, 500))
    # a box at the very bottom-left of the image, 10% wide, 20% tall
    r = c.norm_to_points(0.0, 0.0, 0.1, 0.2)
    assert (r.x, r.y, r.w, r.h) == (0.0, pytest.approx(400.0), 100.0, 100.0)
    # the top-left corner in Vision space has y = 1 - h
    r = c.norm_to_points(0.0, 0.8, 0.1, 0.2)
    assert r.y == pytest.approx(0.0)


def test_norm_top_left_option():
    r = cap((0, 0, 1000, 500)).norm_to_points(0.5, 0.5, 0.1, 0.1, bottom_left=False)
    assert (r.x, r.y) == (500.0, 250.0)


def test_norm_is_independent_of_retina_scale():
    a = cap((0, 0, 1000, 500), scale=1.0).norm_to_points(0.25, 0.5, 0.1, 0.1)
    b = cap((0, 0, 1000, 500), scale=2.0).norm_to_points(0.25, 0.5, 0.1, 0.1)
    assert a == b


def test_window_offset_is_added():
    c = cap((200, 100, 800, 600))       # a window at (200,100) in screen points
    r = c.norm_to_points(0.5, 0.5, 0.0, 0.0)
    assert (r.x, r.y) == (600.0, 400.0)


def test_px_to_points_retina():
    c = cap((0, 0, 1512, 982), scale=2.0)
    assert c.px_to_points(3024, 1964) == (1512.0, 982.0)
    assert c.px_to_points(1000, 500) == (500.0, 250.0)


def test_px_to_points_with_window_offset_and_resized_model_image():
    c = cap((100, 50, 800, 600), scale=2.0)    # 1600x1200 px capture
    # the model saw it resized to 400x300: pixel (200,150) is the centre of the window
    assert c.px_to_points(200, 150, sent_w=400, sent_h=300) == (500.0, 350.0)
    r = c.px_rect_to_points(40, 30, 0, 0, 400, 300)        # corners in either order
    assert (r.x, r.y, r.w, r.h) == (100.0, 50.0, 80.0, 60.0)


def test_rect_helpers():
    r = Rect(10, 20, 30, 40)
    assert r.center == (25, 40) and r.contains(10, 20) and not r.contains(9, 20) and r.contains(9, 20, slack=1)
    assert r.area() == 1200


@pytest.mark.parametrize("w,h,maxp,side,mult,want", [
    (3024, 1964, 28 * 28 * 1280, None, 28, None),
    (800, 600, 28 * 28 * 1280, None, 28, (784, 588)),        # under budget: only rounded to multiples
    (3024, 1964, None, 1920, 1, (1920, 1246)),
    (100, 100, None, None, 1, (100, 100)),
])
def test_fit_size(w, h, maxp, side, mult, want):
    nw, nh = fit_size(w, h, maxp, side, mult)
    if want:
        assert (nw, nh) == want
    if maxp:
        assert nw * nh <= maxp
    if side:
        assert max(nw, nh) <= side
    assert nw % mult == 0 and nh % mult == 0
    assert abs(nw / nh - w / h) < 0.05


def test_fit_size_rejects_empty():
    with pytest.raises(ValueError):
        fit_size(0, 10)


class Cand:
    def __init__(self, s, c):
        self.s, self.c = s, c

    def string(self):
        return self.s

    def confidence(self):
        return self.c


class Obs:
    def __init__(self, text, bbox, conf=0.9):
        self.text, self.bbox, self.conf = text, bbox, conf

    def topCandidates_(self, n):
        return [Cand(self.text, self.conf)] if self.text is not None else []

    def boundingBox(self):
        return self.bbox


def test_ocr_box_lands_in_points_on_a_retina_window():
    # a window at (300, 200), 1000x500 points, captured at 2x; text in its top-left quarter
    c = cap((300, 200, 1000, 500), scale=2.0)
    [b] = parse_observations([Obs("PLAY", ((0.1, 0.7), (0.2, 0.1)))], c)
    assert (b.x, b.y, b.w, b.h) == (400.0, 300.0, 200.0, 50.0)
    assert b.center == (500.0, 325.0)
