"""Vision models: grounding JSON/bbox parsing edge cases, Ollama over a mocked httpx transport, Claude with a mocked
client, image encoding, and one slow test that grounds a drawn START button with the real local model."""

import base64
import json
import os
import tempfile
import time
from types import SimpleNamespace

import httpx
import pytest

from voxos.vision.geometry import Capture, Rect
from voxos.vision.vlm import (QWEN_MAX_PIXELS, ClaudeVision, EncodedImage, OllamaVision, VisionError,
                              default_vision_model, encode_image, parse_grounding, to_grounding)

W, H = 1232, 784


# ------------------------------------------------------------------ parsing
@pytest.mark.parametrize("text,want", [
    ('{"bbox_2d": [100, 200, 300, 260], "label": "start"}', (100, 200, 300, 260)),
    ('```json\n[{"bbox_2d": [10, 20, 30, 40], "label": "a"}, {"bbox_2d": [1, 2, 3, 4]}]\n```', (10, 20, 30, 40)),
    ("Sure! Here it is:\n```json\n{\"bbox\": [5, 6, 50, 60]}\n```\nHope that helps.", (5, 6, 50, 60)),
    ('{"point_2d": [600, 400]}', (600, 400, 600, 400)),
    ('{"x": 10, "y": 20, "width": 30, "height": 40}', (10, 20, 40, 60)),
    ('{"x1": 300, "y1": 260, "x2": 100, "y2": 200}', (100, 200, 300, 260)),        # corners swapped
    ('{"bbox_2d": [[100, 200], [300, 260]]}', (100, 200, 300, 260)),
    ("{'bbox_2d': [100, 200, 300, 260],}", (100, 200, 300, 260)),                   # single quotes, trailing comma
    ('{"result": {"box": [100, 200, 300, 260]}}', (100, 200, 300, 260)),            # nested
    ("The button is at [100, 200, 300, 260].", (100, 200, 300, 260)),               # loose text
    ("It is centred around (616, 392).", (616, 392, 616, 392)),
])
def test_parse_pixel_boxes(text, want):
    assert parse_grounding(text, W, H) == pytest.approx(want)


def test_parse_normalized_0_1():
    assert parse_grounding('{"bbox_2d": [0.1, 0.2, 0.3, 0.4]}', W, H) == pytest.approx(
        (0.1 * W, 0.2 * H, 0.3 * W, 0.4 * H))


def test_parse_0_1000_when_beyond_the_image():
    # 900 > 784 px tall: these are thousandths
    assert parse_grounding('{"bbox_2d": [500, 850, 600, 900]}', W, H) == pytest.approx(
        (500 * W / 1000, 850 * H / 1000, 600 * W / 1000, 900 * H / 1000))


def test_parse_xywh_list():
    assert parse_grounding('{"bbox": [400, 300, 80, 40]}', W, H) == pytest.approx((400, 300, 480, 340))


def test_parse_clamps_to_image():
    assert parse_grounding('{"bbox_2d": [1200, 700, 1240, 790]}', W, H) == pytest.approx((1200, 700, W, H))


@pytest.mark.parametrize("text", [
    "", '{"bbox_2d": null}', "I cannot find a start button on this screen.", '{"label": "start"}',
    '{"bbox_2d": [5000, 5000, 6000, 6000]}', "not visible (0, 0)", "[1, 2, 3]",
])
def test_parse_not_found(text):
    assert parse_grounding(text, W, H) is None


def test_to_grounding_maps_sent_pixels_to_points():
    cap = Capture("/x.png", Rect(100, 50, 800, 600), 1600, 1200)
    img = EncodedImage("", "image/png", 400, 300, 1600, 1200)
    g = to_grounding((180, 130, 220, 170), cap, img, "raw")
    assert (g.x, g.y) == (500.0, 350.0) and g.rect.w == pytest.approx(80.0)
    assert to_grounding(None, cap, img, "") is None
    p = to_grounding((200, 150, 200, 150), cap, img, "")
    assert p.rect is None and (p.x, p.y) == (500.0, 350.0)


# ------------------------------------------------------------------ Ollama over a mocked transport
def fake_encoder(path, max_pixels=None, max_side=None, multiple=1):
    fake_encoder.calls.append((path, max_pixels, max_side, multiple))
    return EncodedImage(base64.b64encode(b"png").decode(), "image/png", 616, 392, 3024, 1964)


fake_encoder.calls = []


def ollama(reply, status=200, seen=None):
    def handler(req: httpx.Request):
        if req.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen2.5vl:3b"}]})
        body = json.loads(req.content)
        if seen is not None:
            seen.append(body)
        if status != 200:
            return httpx.Response(status, text="model not found")
        return httpx.Response(200, json={"message": {"role": "assistant", "content": reply}})
    return OllamaVision(model="qwen2.5vl:3b", transport=httpx.MockTransport(handler), encoder=fake_encoder)


SCREEN = Capture("/tmp/s.png", Rect(0, 0, 1512, 982), 3024, 1964)


def test_ollama_ground_scales_back_to_points():
    seen = []
    vm = ollama('```json\n[{"bbox_2d": [300, 180, 320, 200], "label": "PLAY"}]\n```', seen=seen)
    g = vm.ground(SCREEN, "the play button")
    # sent 616x392 for a 1512x982 pt screen: x scale 1512/616
    assert g.x == pytest.approx(310 * 1512 / 616, abs=0.1) and g.y == pytest.approx(190 * 982 / 392, abs=0.1)
    body = seen[0]
    assert body["model"] == "qwen2.5vl:3b" and body["stream"] is False
    msg = body["messages"][0]
    assert msg["images"] == [base64.b64encode(b"png").decode()] and "the play button" in msg["content"]
    assert "616x392" in msg["content"]
    assert fake_encoder.calls[-1][1] == QWEN_MAX_PIXELS and fake_encoder.calls[-1][3] == 28


def test_ollama_ask_and_not_found():
    vm = ollama("The score is 12.")
    assert vm.ask(SCREEN, "what's the score?") == "The score is 12."
    assert ollama('{"bbox_2d": null}').ground(SCREEN, "a unicorn") is None


def test_ollama_http_error_and_transport_error():
    with pytest.raises(VisionError, match="HTTP 404"):
        ollama("", status=404).ask(SCREEN, "?")

    def boom(req):
        raise httpx.ConnectError("refused")
    vm = OllamaVision(transport=httpx.MockTransport(boom), encoder=fake_encoder)
    with pytest.raises(VisionError, match="ConnectError"):
        vm.ground(SCREEN, "x")
    assert vm.available() is False


def test_ollama_available_and_env_override(monkeypatch):
    assert ollama("x").available()
    monkeypatch.setenv("VOXOS_VISION_MODEL", "llava:7b")
    assert OllamaVision(encoder=fake_encoder).model == "llava:7b"


# ------------------------------------------------------------------ Claude with a mocked client
class FakeMessages:
    def __init__(self, text, stop="end_turn"):
        self.text, self.stop, self.calls = text, stop, []

    def create(self, **kw):
        self.calls.append(kw)
        return SimpleNamespace(stop_reason=self.stop,
                               content=[SimpleNamespace(type="thinking", thinking=""),
                                        SimpleNamespace(type="text", text=self.text)])


def claude(text, stop="end_turn", fallbacks=True):
    msgs = FakeMessages(text, stop)
    client = SimpleNamespace(messages=msgs, beta=SimpleNamespace(messages=msgs))
    return ClaudeVision(client=client, encoder=fake_encoder, use_fallbacks=fallbacks), msgs


def test_claude_ground_request_shape():
    vm, msgs = claude('{"bbox_2d": [300, 180, 320, 200]}')
    g = vm.ground(SCREEN, "the red start button")
    assert g.confidence == 0.75 and g.x == pytest.approx(310 * 1512 / 616, abs=0.1)
    kw = msgs.calls[0]
    assert kw["model"] == "claude-opus-5-5" and kw["fallbacks"] == "default" and kw["betas"]
    img, text = kw["messages"][0]["content"]
    assert img["type"] == "image" and img["source"]["type"] == "base64" and img["source"]["media_type"] == "image/png"
    assert "the red start button" in text["text"]
    assert fake_encoder.calls[-1][2] == 1920


def test_claude_ask_without_fallbacks_and_refusal():
    vm, msgs = claude("A game menu with PLAY and Settings.", fallbacks=False)
    assert vm.ask(SCREEN, "what is this?").startswith("A game menu")
    assert "betas" not in msgs.calls[0]
    vm, _ = claude("", stop="refusal")
    with pytest.raises(VisionError):
        vm.ask(SCREEN, "?")


def test_claude_needs_a_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    with pytest.raises(VisionError):
        ClaudeVision()


def test_default_vision_model_choice(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("VOXOS_VISION", "auto")
    assert isinstance(default_vision_model(), OllamaVision)
    monkeypatch.setenv("VOXOS_VISION", "none")
    assert default_vision_model() is None
    monkeypatch.setenv("VOXOS_VISION", "auto")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    assert isinstance(default_vision_model(), ClaudeVision)


# ------------------------------------------------------------------ image rendering + encoding (CoreGraphics)
def render_button(text="START", colour=(0.85, 0.1, 0.1), size=(1200, 800), rect=(500, 350, 200, 90),
                  bg=(0.12, 0.12, 0.16), path=None) -> str:
    """Draw a rounded button with centred text into a PNG with AppKit. rect is (x, y, w, h) in PIXELS, top-left
    origin. Returns the path."""
    AppKit = pytest.importorskip("AppKit")
    w, h = size
    rep = AppKit.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(  # noqa: E501
        None, w, h, 8, 4, True, False, AppKit.NSDeviceRGBColorSpace, 0, 0)
    ctx = AppKit.NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep)
    AppKit.NSGraphicsContext.saveGraphicsState()
    AppKit.NSGraphicsContext.setCurrentContext_(ctx)
    try:
        AppKit.NSColor.colorWithDeviceRed_green_blue_alpha_(*bg, 1.0).set()
        AppKit.NSBezierPath.fillRect_(AppKit.NSMakeRect(0, 0, w, h))
        x, y, rw, rh = rect
        fy = h - y - rh                                 # AppKit's origin is bottom-left
        AppKit.NSColor.colorWithDeviceRed_green_blue_alpha_(*colour, 1.0).set()
        AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(AppKit.NSMakeRect(x, fy, rw, rh), 14, 14).fill()
        ink = AppKit.NSColor.blackColor() if sum(colour) > 2 else AppKit.NSColor.whiteColor()
        attrs = {AppKit.NSFontAttributeName: AppKit.NSFont.boldSystemFontOfSize_(rh * 0.42),
                 AppKit.NSForegroundColorAttributeName: ink}
        s = AppKit.NSString.stringWithString_(text)
        ts = s.sizeWithAttributes_(attrs)
        s.drawAtPoint_withAttributes_((x + (rw - ts.width) / 2, fy + (rh - ts.height) / 2), attrs)
    finally:
        AppKit.NSGraphicsContext.restoreGraphicsState()
    data = rep.representationUsingType_properties_(AppKit.NSPNGFileType, None)
    if path is None:
        fd, path = tempfile.mkstemp(prefix="voxos-test-", suffix=".png")
        os.close(fd)
    data.writeToFile_atomically_(path, True)
    return path


def test_encode_image_resizes_to_qwen_patches():
    pytest.importorskip("Quartz")
    path = render_button(size=(3024, 1964))
    try:
        img = encode_image(path, max_pixels=QWEN_MAX_PIXELS, multiple=28)
        assert (img.orig_w, img.orig_h) == (3024, 1964)
        assert img.sent_w % 28 == 0 and img.sent_h % 28 == 0 and img.sent_w * img.sent_h <= QWEN_MAX_PIXELS
        assert base64.b64decode(img.b64)[:4] == b"\x89PNG"
        small = encode_image(path, max_side=500)
        assert max(small.sent_w, small.sent_h) <= 500
        same = encode_image(render_button(size=(560, 280), path=path))
        assert (same.sent_w, same.sent_h) == (560, 280)
    finally:
        os.remove(path)


def test_encode_image_missing_file():
    pytest.importorskip("Quartz")
    with pytest.raises(VisionError):
        encode_image("/nonexistent/x.png")


# ------------------------------------------------------------------ the real local model (slow)
@pytest.mark.slow
def test_real_vlm_grounds_a_drawn_start_button():
    """A red START button drawn at a known spot on a 2x 'screen'; the local model's point must land inside it."""
    rect_px = (1700, 1100, 360, 140)                     # x, y, w, h in pixels of a 3024x1964 (2x) image
    path = render_button(size=(3024, 1964), rect=rect_px)
    vm = OllamaVision()
    if not vm.available():
        pytest.skip(f"ollama model {vm.model} not available")
    cap = Capture(path, Rect(0, 0, 1512, 982), 3024, 1964)
    try:
        t0 = time.perf_counter()
        g = vm.ground(cap, "the red START button")
        dt = time.perf_counter() - t0
    finally:
        os.remove(path)
    print(f"\nreal VLM grounding: {dt:.2f}s, point=({g and g.x}, {g and g.y})")
    assert g is not None
    x, y, w, h = (v / 2 for v in rect_px)                # button in points
    assert x - 4 <= g.x <= x + w + 4 and y - 4 <= g.y <= y + h + 4
