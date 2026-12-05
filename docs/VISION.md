# Screen vision

VoxOS drives apps through the macOS Accessibility (AX) tree. Browser games, canvas apps, video players and images
put nothing in that tree, so screen vision fills the gap. It lets VoxOS see the screen, read it, and click what
it sees. A request like "click play", "click the red start button" or "what's on the screen" then works in any
app or web page, including a game in Safari.

```
look(app?, question?)     SAFE, observes   text on screen with ids and positions, plus a vision-model answer
click_text(target, app?)  MODERATE         click the text or thing described (AX first, then OCR, then the VLM)
click_at(x, y, double?)   MODERATE         click at screen points (e.g. from look)
```

## Pieces

| File | What |
|---|---|
| `vision/geometry.py` | `Rect`, `Capture` (a screenshot plus the screen region it shows), every coordinate conversion, `fit_size` |
| `vision/ocr.py` | `AppleVisionOCR`: `VNRecognizeTextRequest` at the accurate level, through pyobjc. `parse_observations` turns observations into `TextBox(text, confidence, x, y, w, h)` in screen points |
| `vision/match.py` | `parse_target` and `best_match`: fast fuzzy matching of a spoken target to OCR boxes, with tie-breaking and ambiguity detection |
| `vision/vlm.py` | The `VisionModel` protocol. `OllamaVision` (local `qwen2.5vl:3b`, override with `VOXOS_VISION_MODEL`), `ClaudeVision` (`claude-opus-5-5`, only when `ANTHROPIC_API_KEY` is set), `parse_grounding`, `encode_image` |
| `vision/screen.py` | `ScreenReader(backend, ocr, vlm)` with `look`, `observe`, `locate` and `text_at` |
| `vision/sim.py` | `SimOCR` and `SimVision`: fakes that read SimBackend's simulated screen. No model is called in tests or the benchmark |

Which vision model: `VOXOS_VISION=auto` (the default) uses Claude when `ANTHROPIC_API_KEY` is set, otherwise local
Ollama. Set it to `claude`, `ollama` or `none` to choose one explicitly.

The backends provide `screen_size()` and `click_at(x, y, double)` (part of the Backend protocol), plus two
extensions the vision code uses when they exist:
- `window_bounds(app)`: `CGWindowListCopyWindowInfo` on the Mac. It returns the front window at layer 0, ignoring
  windows smaller than 50 pt.
- `capture(rect)`: `screencapture -x -R x,y,w,h` to a temporary PNG, deleted after use.

On the Mac, `click_at` posts Quartz mouse events: a move, then down and up. A double-click sends a second down/up
pair with `kCGMouseEventClickState` = 2, so apps see a real double-click. Clicks outside the main display are
refused.

## Coordinate systems

Every API returns **screen points**: origin at the top-left of the main display, y grows downward. This is what
`click_at` takes and what window bounds report. Four spaces meet in the conversions:

| Space | Origin | Units | Converted by |
|---|---|---|---|
| Screen points | top-left of the main display | points | (the target space) |
| Capture pixels | top-left of the captured region | pixels; 2 per point on Retina | `Capture.scale_x/y = px_w / region.w`, measured from the image, never assumed |
| Vision boxes | **bottom-left** of the image | 0..1 normalized | `Capture.norm_to_points(nx, ny, nw, nh)`: `x = rx + nx·rw`, `y = ry + (1 − ny − nh)·rh` |
| Model pixels | top-left of the **resized** image sent to the model | pixels of that image | `Capture.px_to_points(px, py, sent_w, sent_h)`: `x = rx + px·rw/sent_w` |

Notes:
- Vision's normalized boxes don't depend on the pixel scale, so OCR needs only the captured region. Retina scale
  matters only for model pixels, which go through the sent size.
- A window capture's region starts at the window's origin, so the offset is added in both conversions.
- `tests/test_vision_geometry.py` covers each case: flipped origin, 2x, window offset, resized model image.

**Sizing images for the model:**
- qwen2.5-VL's processor works in 28 px patches with a budget of 1,003,520 pixels (28·28·1280). `encode_image`
  resizes the capture itself to multiples of 28 within that budget. A 3024×1964 Retina capture becomes 1232×784.
  Ollama then doesn't resize again, so the model's absolute pixel coordinates refer to exactly the image we sent.
- Claude gets the screenshot at up to 1920 px on the long edge. Its limit is 2576 px / 3.75 MP, and its
  coordinates are 1:1 with the sent image.

**Parsing model answers (`parse_grounding`):**
- Formats accepted:
  - JSON, fenced or bare, as an object or a list.
  - The keys `bbox_2d`, `bbox`, `box`, `point_2d`, `{x, y, width, height}` and `{x1, y1, x2, y2}`.
  - Nested objects, single quotes, trailing commas, `[[x1, y1], [x2, y2]]`.
  - Four or two loose numbers in plain text.
- The coordinate space is inferred from the numbers:
  - all values ≤ 1: normalized
  - values beyond the sent image but ≤ 1000: Qwen2-VL-style thousandths
  - otherwise absolute pixels
- Clean-ups:
  - Swapped corners are sorted.
  - An unnamed list whose second pair is smaller than the first is treated as `x, y, w, h`.
  - Boxes are clamped to the image.
  - `null`, "not visible" or a box entirely off the image means not found.

## Finding a target: accessibility first, then OCR, then the VLM

`click_text` resolves its target **before** the safety policy decides, so the policy judges what will actually be
clicked:

1. **Accessibility tree.** If the app (or the frontmost app) has a pressable, enabled element whose label matches
   with a score of 0.9 or more, and only one does, VoxOS presses it with AX. This is exact and fast, and it is why
   the rules planner can now send every "click X" to `click_text`.
2. **OCR** (`ScreenReader.locate`). Capture the app's front window, or the whole display, run Apple Vision, and
   fuzzy-match:
   - Score 1.0 for exact text, 0.97 for the same letters, 0.93 after folding OCR look-alikes (l/I/1, O/0, S/5,
     rn/m). Containment and fuzzy similarity score lower.
   - Ties are broken by text length closest to the target, then OCR confidence, then the taller box (buttons beat
     body text), then top-most and left-most.
   - A clear hit with a score of 0.75 or more is clicked at the box centre.
3. **Vision model.** The model grounds the description when:
   - OCR finds nothing,
   - several different places match about equally well ("Delete" twice), or
   - the target has a colour, size or shape word OCR can't check ("the **red** start button" when two START
     labels are visible).

   The model's point must land inside the capture. The OCR text under that point (if any) becomes the label the
   safety policy checks.
4. If OCR was ambiguous and no model is available, VoxOS uses the best OCR candidate, marked `ocr-ambiguous` with
   a lower confidence. Position words ("the top continue", "on the right") settle ties without a model.

Other behaviour:
- If the planner names an app that isn't running (the 7B model sometimes invents `SystemUIServer`), `click_text`
  searches the whole screen and says so instead of failing.
- `look` lists OCR items in reading order as `[id] "text" @ (x,y)`, using the centre point in screen points. It adds
  `vision model: …` when a question is given, or when there are fewer than 3 OCR items (a game with no text gets a
  description).
- The text is wrapped in `<untrusted_screen_content app="…" source="screen vision" region="…">`. Wrapper tags inside
  screen text are neutralized. Everything (OCR text and the model's answer) goes through the same injection
  flagging as `read_ui`.
- `look` counts as read-only and observing for the provenance guard (`learn/guard.py`). "What's on the screen" can
  never click, and an action that copies screen text needs confirmation.

## Safety

- **Same labels as `click`.** `click_text` and `click_at` reuse the policy's dangerous-label logic
  (`safety.label_risk`: Send, Delete, Buy, Pay, Submit, …).
  - `click_text` is DANGEROUS if either the resolved label (AX label or OCR text) or the spoken target matches. So
    "click buy now" needs confirmation even if OCR misreads the button, and "the big green button" needs it when
    the button says "Pay $20".
  - `click_at`'s label is the OCR text under the point. A point with no readable text stays MODERATE.
- **Dry runs** resolve nothing and touch nothing.

## Planners

- **Rules planner.**
  - The `click` intent becomes one `click_text(target, app)` step. The target comes from the clause text, because
    the tagger sometimes stops early ("new" from "click the new note button"). A miss fails the step and the agent
    escalates to the LLM.
  - "Click play" / "tap play" is routed by the router as `media_play`. The rules planner treats it as an on-screen
    click unless a music app is in front.
  - `read_screen` uses `look` when no app is named, or when `screen_probe(app)` reports a thin tree.
    `ToolRegistry.ui_is_thin` provides the probe; `cli.make_agent` and the benchmark wire it in.
- **LLM planners.** The prompt says to use `look` when `read_ui` shows an empty or web-area-only tree, and to use
  `look` and `click_text` directly for games. `read_ui` appends a hint when the tree is thin.

## The simulated screen (tests and benchmark)

The `SimBackend` setup key `screen` lists boxes: `{"text", "x", "y", "w", "h", "label"?, "on_click"?, "state"?,
"app"?}`. `docs/ARCHITECTURE.md` has the full contract. In short:
- **Game state and effects.** Effects switch a small game state machine (`menu`, `playing`, `paused`, `settings`,
  or `state:<name>`) and can add score, hide a box, or navigate the browser.
- **Player movement.** While the game is `playing`, arrow keys in the game's app move a player shown as
  `Player at ({player_x},{player_y})`: 1 unit per key press, 5 per second held. The position is computed from
  `snapshot["keys"]`, so `hold_keys` works without changes.
- **Captures.** The sim captures at 2x, so `SimVision` answers in pixels through the same conversion as the real
  models.
- **Snapshot keys.** `clicks: [{x, y, target}]` records every click. `screen` lists the visible texts.
- **Canvas apps.** An app with screen boxes has an empty accessibility web area, like a real canvas.

## Latency on this Mac

Apple M5, 1512×982 pt display (3024×1964 px Retina), qwen2.5vl:3b on Ollama, measured 2026-12-04.

| Step | Time |
|---|---|
| `screencapture -R` of the whole display | ~160 ms |
| Apple Vision OCR, accurate level, whole Retina screen | ~190 ms (sparse screen) to ~700 ms median, up to ~1.5 s with 220+ text items |
| Resize + PNG encode to 1232×784 for qwen | ~90 ms |
| `qwen2.5vl:3b` grounding, warm | ~0.9 s (0.88, 0.91, 0.94 s) |
| `qwen2.5vl:3b` answering a question, warm | 0.7–3.2 s |
| `qwen2.5vl:3b` first call after load (cold) | ~8.4 s |

The slow test (`VOXOS_SLOW_TESTS=1`) draws a red START button at a known spot on a 2x image. The model's point was
(942, 584) pt, inside the button at 850–1030 × 550–620 pt and within 2 pt of its centre. So an OCR-resolved click
costs about 0.4–1 s end to end. A VLM-grounded click costs about 1.5–2.5 s warm.

## Tests

| File | Covers |
|---|---|
| `test_vision_geometry.py` | conversions |
| `test_vision_ocr.py` | observation parsing with fake `VNRecognizedTextObservation`s; `AppleVisionOCR` with a fake Vision module; real OCR (`mac`) |
| `test_vision_match.py` | fuzzy matching, ties, ambiguity |
| `test_vision_vlm.py` | grounding parsing edge cases; Ollama over `httpx.MockTransport`; Claude with a mocked client; CoreGraphics encoding; the real VLM (`slow`) |
| `test_vision_screen.py` | ScreenReader: OCR hit, miss → VLM, ambiguous, window capture, look formatting |
| `test_vision_exec.py` | simulated screen effects, registry tools, safety, guard, rules planner, MacBackend mouse events with a mocked Quartz |

The real-machine tests never click.

## Limits

- Only the main display is captured and clicked.
- Screen Recording permission is required. Without it, other apps' windows capture blank and OCR finds nothing.
- The 3B model can miss small or low-contrast targets. Claude (`VOXOS_VISION=claude`) grounds better but sends the
  screenshot off the machine.
- The local 7B planner sometimes follows the router's `media_play` hint for "click play". The rules path handles it.
