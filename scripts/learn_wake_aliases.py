"""Learn what the speech model hears when someone says the wake word "Vox" before a command.

Parakeet hears "Vox" as "Box", "Fox", "Boss", "Vosk"... most often with other people talking. This script speaks
"Vox, <command>" in many macOS voices, alone and with two background voices, trims and transcribes it the way
VoiceSession does (vad.main_speaker, then HybridSTT), and counts the first word heard in place of "Vox". Words heard
for "Vox" in at least MIN_VOICES different voices, and that sound like it (wake.sounds_like_vox: not "right" or
"what's", which also came back first when the wake word was dropped), become sound-alikes (voice/wake_aliases.json). The wake gate accepts
a sound-alike only at the start of an utterance and only when the rest starts like a request (voice/wake.py).

Train voices, training commands and the background voices are all disjoint from the harness's (scripts/voice_e2e.py:
test voices Samantha, Daniel, Karen, Moira; background Tessa, Rishi, Reed; benchmark commands).

    PYTHONPATH=src .venv/bin/python scripts/learn_wake_aliases.py
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from voxos.eval.benchmark import BENCH_FOLDERS  # noqa: E402
from voxos.eval.voice import SR, make_conditions, say_to_array  # noqa: E402
from voxos.voice.stt import DEFAULT_VOCAB, make_stt  # noqa: E402
from voxos.voice.vad import main_speaker  # noqa: E402
from voxos.voice.wake import ALIASES_PATH, STRICT, sounds_like_vox  # noqa: E402

TRAIN_VOICES = ["Albert", "Aman (English (India))", "Eddy (English (US))", "Eddy (English (UK))", "Flo (English (US))",
                "Flo (English (UK))", "Grandma (English (US))", "Grandpa (English (UK))", "Junior", "Kathy", "Ralph",
                "Rocko (English (US))", "Sandy (English (UK))", "Shelley (English (US))", "Tara (English (India))",
                "Fred"]
TRAIN_BABBLE = [("Rocko (English (UK))", "So we drove all the way out there and the place was closed, can you believe "
                                         "that, after two hours in the car with the kids yelling the whole time"),
                ("Shelley (English (UK))", "Honestly the new office is fine but the coffee is awful and the lifts are "
                                           "always broken so everyone just takes the stairs now"),
                ("Grandma (English (UK))", "My sister called again this morning about the party, she wants everyone "
                                           "there by noon and she still hasn't decided on the cake")]
COMMANDS = ["open calendar", "quit music", "launch photos", "close the window", "switch to mail",
            "go to wikipedia.org", "search for weather tomorrow", "set the volume to sixty", "turn it down a bit",
            "unmute", "pause the music", "play something", "next song", "take a screenshot", "open a new tab",
            "close this tab", "create a note called groceries", "type see you soon", "press command s",
            "start claude in my projects folder", "run ls in the terminal", "text mom I'm on my way",
            "open messages and text Sam hello", "show me the downloads folder", "find my resume", "what time is it",
            "can you open the calculator", "please open safari", "make it louder", "go back", "reload the page",
            "scroll down", "click sign in", "read the screen", "open preview then quit it", "turn on do not disturb"]
MIN_VOICES = 3


def main() -> int:
    stt = make_stt("hybrid", vocabulary=list(dict.fromkeys([*DEFAULT_VOCAB, *(f.rsplit("/", 1)[-1] for f in BENCH_FOLDERS)])))
    stt.warmup()
    rng = np.random.default_rng(11)
    heard: dict[str, set[str]] = defaultdict(set)
    total: Counter[str] = Counter()
    dropped = n = 0
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        babble = [say_to_array(text, v, t / f"b{i}.wav") for i, (v, text) in enumerate(TRAIN_BABBLE)]
        pad = np.zeros(int(SR * 0.4), np.float32)
        for vi, voice in enumerate(TRAIN_VOICES):
            for ci, cmd in enumerate(COMMANDS):
                x = np.concatenate([pad, say_to_array("Vox, " + cmd, voice, t / "s.wav"), pad])
                conds = make_conditions(x, babble, rng, offset=ci)
                for cond in ("clean", "chatter"):
                    text = stt.transcribe(main_speaker(conds[cond], SR), SR).text
                    words = re.findall(r"[a-z0-9']+", text.lower())
                    first = re.findall(r"[a-z0-9']+", cmd)[0]
                    n += 1
                    if not words or words[0] == first or words[0] in ("can", "please"):
                        dropped += 1            # "Vox" not heard at all: nothing to learn
                        continue
                    w = words[0].strip("'")
                    total[w] += 1
                    heard[w].add(voice)
            print(f"{vi + 1}/{len(TRAIN_VOICES)} {voice}: {len(total)} distinct first words, "
                  f"top {total.most_common(8)}", flush=True)
    aliases = sorted(w for w, vs in heard.items()
                     if len(vs) >= MIN_VOICES and not STRICT.fullmatch(w) and sounds_like_vox(w))
    ALIASES_PATH.write_text(json.dumps({
        "voices": TRAIN_VOICES, "min_voices": MIN_VOICES, "utterances": n, "wake_word_not_heard": dropped,
        "aliases": aliases, "counts": {w: [total[w], len(heard[w])] for w in aliases},
        "rejected": {w: [total[w], len(heard[w])] for w, _ in total.most_common() if w not in aliases}}, indent=1) + "\n")
    print(f"wrote {len(aliases)} aliases to {ALIASES_PATH}: {aliases}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
