"""Learn what an unrestricted Vosk recogniser hears when someone says a game word.

In game mode a second, unrestricted recogniser runs next to the word-list-restricted one, as a check that the speech
really was a game command. "click the start button" comes out as "click the start button", so "click" shows it isn't.
But the unrestricted recogniser also mishears game words on their own: "jump" -> "john", "pause" -> "cause", "duck" ->
"doc". This script speaks every game word and many game phrases in several macOS voices, and records which non-game
words come back for them. Those become allowed aliases, so the check still lets those game words through.

Train voices and test voices are disjoint. tests/test_voice_game_listener.py and the numbers in the README use only
the test voices: Samantha, Daniel, Karen, Moira, Fred.

    PYTHONPATH=src .venv/bin/python scripts/learn_game_aliases.py
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import wave
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from voxos.game import parser_words, vocabulary  # noqa: E402
from voxos.voice.game_listener import ALIASES_PATH, default_model_path  # noqa: E402

TRAIN_VOICES = ["Aman", "Eddy", "Flo", "Grandma", "Grandpa", "Kathy", "Ralph", "Reed", "Rishi", "Rocko", "Sandy",
                "Shelley", "Tara", "Tessa", "Junior"]
PHRASES = ["left left jump", "turn right three times", "hold right for two seconds", "jump then shoot",
           "go left a little", "up up down down", "left twice", "hold forward for three seconds", "go right a lot",
           "jump jump jump", "shoot shoot", "right right", "turn left", "move back", "go forward", "fire twice",
           "hold left for one second", "run right", "jump and shoot", "down a bit", "left three times", "pause",
           "start", "again", "right a little", "hold up for five seconds", "brake", "accelerate", "duck", "sprint"]
MIN_COUNT = 7          # chosen on held-out voices: 2, 4 and 7 score the same; 7 admits the fewest generic words


def speak(text: str, voice: str, path: Path) -> bytes:
    subprocess.run(["say", "-v", voice, "-o", str(path), "--data-format=LEI16@16000", text], check=True, timeout=60)
    w = wave.open(str(path))
    return b"\0" * 9600 + w.readframes(w.getnframes()) + b"\0" * 9600


def main() -> int:
    import vosk
    vosk.SetLogLevel(-1)
    model = vosk.Model(str(default_model_path()))
    known = set(parser_words())
    utterances = sorted(set(vocabulary()) - {"a", "the", "and", "then", "for", "now", "please", "just"}) + PHRASES
    seen: Counter[str] = Counter()
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "u.wav"
        for vi, voice in enumerate(TRAIN_VOICES):
            for text in utterances:
                pcm = speak(text, voice, wav)
                rec = vosk.KaldiRecognizer(model, 16000)
                for i in range(0, len(pcm), 640):
                    rec.AcceptWaveform(pcm[i:i + 640])
                heard = json.loads(rec.FinalResult()).get("text", "").split()
                seen.update(w for w in heard if w not in known)
            print(f"{vi + 1}/{len(TRAIN_VOICES)} {voice}: {len(seen)} distinct aliases so far", flush=True)
    aliases = sorted(w for w, n in seen.items() if n >= MIN_COUNT)
    ALIASES_PATH.write_text(json.dumps({"voices": TRAIN_VOICES, "min_count": MIN_COUNT, "aliases": aliases,
                                        "counts": {w: seen[w] for w in aliases}}, indent=1) + "\n")
    print(f"wrote {len(aliases)} aliases to {ALIASES_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
