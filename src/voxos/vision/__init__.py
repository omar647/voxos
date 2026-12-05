"""Screen vision for apps whose accessibility tree is empty (games, canvas apps, images): on-device OCR (Apple
Vision), a vision-language model (local Ollama qwen2.5-VL, or Claude), and ScreenReader, which combines them.
See docs/VISION.md."""

from voxos.vision.geometry import Capture, Rect, fit_size
from voxos.vision.match import MatchResult, best_match, parse_target, score_text
from voxos.vision.ocr import AppleVisionOCR, OCREngine, TextBox, parse_observations
from voxos.vision.screen import Location, Observation, ScreenReader, format_observation
from voxos.vision.vlm import ClaudeVision, Grounding, OllamaVision, VisionModel, parse_grounding

__all__ = ["Capture", "Rect", "fit_size", "MatchResult", "best_match", "parse_target", "score_text",
           "AppleVisionOCR", "OCREngine", "TextBox", "parse_observations", "Location", "Observation",
           "ScreenReader", "format_observation", "ClaudeVision", "Grounding", "OllamaVision", "VisionModel",
           "parse_grounding"]
