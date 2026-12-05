"""Game mode: steer a game by voice with no model in the loop.

  "game mode"                       -> on (arrow keys; "game mode with wasd" for WASD games)
  "left left jump"                  -> left, left, space
  "turn right three times"          -> right x3
  "hold forward for two seconds"    -> hold up 2 s
  "a little left"  / "go right a lot" -> short / long holds
  "jump then shoot"                 -> space, x
  "again"                           -> repeat the last move
  "bind jump to w" / "use wasd"     -> change bindings
  "game mode off" / "done playing"  -> off

A deterministic parser over a fixed vocabulary, so a command goes from transcript to key events in well under a
millisecond (the latency left is speech-to-text). Anything it can't fully parse falls through to the normal
pipeline, so "open safari" still works while playing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from voxos.core.types import Action

PRESETS: dict[str, dict[str, str]] = {
    "arrows": {"left": "left", "right": "right", "up": "up", "down": "down", "jump": "space", "fire": "x",
               "use": "e", "pause": "escape", "start": "return", "run": "shift"},
    "wasd": {"left": "a", "right": "d", "up": "w", "down": "s", "jump": "space", "fire": "f",
             "use": "e", "pause": "escape", "start": "return", "run": "shift"},
}

# spoken word(s) -> logical action
VERBS: dict[str, str] = {}
for _act, _words in {
    "left": ("left", "turn left", "go left", "move left", "strafe left", "steer left"),
    "right": ("right", "turn right", "go right", "move right", "strafe right", "steer right", "write"),
    "up": ("up", "forward", "forwards", "ahead", "go up", "go forward", "move forward", "move up", "straight",
           "accelerate", "gas"),
    "down": ("down", "back", "backward", "backwards", "reverse", "go back", "go down", "move back", "move down",
             "brake", "duck", "crouch"),
    "jump": ("jump", "hop", "leap", "flap"),
    "fire": ("shoot", "fire", "attack", "hit", "punch", "swing", "throw"),
    "use": ("use", "interact", "grab", "pick up", "open door", "talk"),
    "pause": ("pause", "menu", "escape"),
    "start": ("start", "enter", "select", "confirm", "play", "ok go", "begin", "restart"),
    "run": ("run", "sprint", "dash", "boost"),
}.items():
    for _w in _words:
        VERBS[_w] = _act

NUMBERS = {"one": 1, "once": 1, "two": 2, "twice": 2, "to": 2, "too": 2, "three": 3, "thrice": 3, "four": 4,
           "for": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "a couple": 2, "couple": 2,
           "a few": 3, "few": 3, "half": 0.5, "a half": 0.5}
FILLER = {"um", "uh", "uhh", "umm", "ok", "okay", "so", "now", "please", "and", "then", "the", "a", "an", "just",
          "quick", "quickly", "go", "turn", "move", "press", "hit it", "do", "like", "yeah", "again and", "more",
          "more times", "of", "it", "key", "button", "arrow", "times", "time", "x"}
SHORT_HOLD, DEFAULT_HOLD, LONG_HOLD, MAX_REPEAT = 0.25, 1.0, 2.0, 20

_ON = re.compile(r"^(?:(?:ok(?:ay)?|hey|so|alright|voxos)[\s,]+)*(?:(?:turn on|start|enter|enable)\s+)?game ?mode"
                 r"(?:\s+on)?(?:\s+(?:with|using|in)\s+(wasd|w a s d|arrows?|arrow keys))?[.!]*$|"
                 r"^(?:let'?s|lets) play(?: a game| some games?)?(?:\s+(?:with|using)\s+(wasd|w a s d|arrows?|arrow keys))?[.!]*$",
                 re.I)
_OFF = re.compile(r"^(?:(?:ok(?:ay)?|alright)[\s,]+)*(?:game ?mode off|(?:exit|stop|leave|end|quit|disable|turn off) "
                  r"game ?mode|(?:i'?m )?done (?:playing|gaming)|stop playing|that'?s enough gaming)[.!]*$", re.I)
_PRESET = re.compile(r"^(?:use|switch to)\s+(wasd|w a s d|arrows?|arrow keys)[.!]*$", re.I)
_BIND = re.compile(r"^(?:bind|map|set)\s+([a-z ]+?)\s+(?:to|on|as)\s+(?:the\s+)?([a-z0-9]+|space ?bar|return|enter|"
                   r"escape|shift|tab)(?:\s+key)?[.!]*$", re.I)
_AGAIN = re.compile(r"^(?:again|repeat|do it again|same again|one more time|more)[.!]*$", re.I)
_WORD = re.compile(r"[a-z0-9']+(?:\.\d+)?")


def _preset_name(spoken: str | None) -> str:
    if spoken and spoken.lower().replace(" ", "").startswith("wasd"):
        return "wasd"
    return "arrows"


@dataclass
class Move:
    action: str
    count: int = 1
    hold: float | None = None    # seconds; None = tap


@dataclass
class GameMode:
    preset: str = "arrows"
    active: bool = False
    bindings: dict[str, str] = field(default_factory=lambda: dict(PRESETS["arrows"]))
    last: list[Action] = field(default_factory=list)

    # -- mode control ----------------------------------------------------------------------------------------
    def control(self, text: str) -> str | None:
        """Handle on/off/preset/bind phrases. Returns a reply, or None if the text isn't a control phrase."""
        t = text.strip().lower()
        m = _ON.match(t)
        if m:
            self.set_preset(_preset_name(m.group(1) or m.group(2)))
            self.active = True
            keys = "W A S D" if self.preset == "wasd" else "the arrow keys"
            return f"Game mode on, using {keys}. Say left, right, jump, or game mode off."
        if not self.active:
            return None
        if _OFF.match(t):
            self.active = False
            return "Game mode off."
        m = _PRESET.match(t)
        if m:
            self.set_preset(_preset_name(m.group(1)))
            return f"Switched to {'WASD' if self.preset == 'wasd' else 'arrow keys'}."
        m = _BIND.match(t)
        if m:
            act = VERBS.get(m.group(1).strip()) or (m.group(1).strip() if m.group(1).strip() in self.bindings else None)
            if act is None:
                return f"I don't know the move {m.group(1).strip()!r}."
            key = m.group(2).lower().replace(" ", "")
            key = {"spacebar": "space", "enter": "return"}.get(key, key)
            self.bindings[act] = key
            return f"{act} is now {key}."
        return None

    def set_preset(self, name: str) -> None:
        self.preset = name
        self.bindings = dict(PRESETS[name])

    # -- parsing ---------------------------------------------------------------------------------------------
    def parse(self, text: str) -> list[Move] | None:
        """Moves for a whole utterance, or None if any part isn't a game command (then it isn't for us)."""
        words = _WORD.findall(text.lower().replace("-", " "))
        moves: list[Move] = []
        i, n = 0, len(words)
        pending: float | None = None    # a hold said before its move ("hold left", "a little left")
        just_moved = False              # the previous token group was a move ("left a little")

        def apply_hold(secs: float) -> None:
            nonlocal pending
            if just_moved and moves:
                moves[-1].hold = secs
            else:
                pending = secs

        while i < n:
            hit = next(((VERBS[" ".join(words[i:i + k])], k) for k in (3, 2, 1)
                        if i + k <= n and " ".join(words[i:i + k]) in VERBS), None)
            if hit:
                moves.append(Move(hit[0], hold=pending))
                pending, just_moved = None, True
                i += hit[1]
                continue
            w, two = words[i], " ".join(words[i:i + 2])
            if two == "keep going" or w in ("hold", "holding", "keep"):
                pending = DEFAULT_HOLD          # "hold left": applies to the next move
                i += 2 if two == "keep going" else 1
                continue
            if two in ("a little", "a bit", "a tad"):
                apply_hold(SHORT_HOLD)
                i += 2
                continue
            if w in ("little", "bit", "slightly", "tap", "nudge"):
                apply_hold(SHORT_HOLD)
                i += 1
                continue
            if two == "a lot":
                apply_hold(LONG_HOLD)
                i += 2
                continue
            if w in ("lots", "far", "long"):
                apply_hold(LONG_HOLD)
                i += 1
                continue
            if w == "four" and i + 1 < n and _number(words, i + 1)[0] is not None:
                i += 1                          # "hold right four two seconds": a misheard "for"
                continue
            num, used = _number(words, i)
            if num is not None and moves:
                after = words[i + used:i + used + 2]
                if after[:1] and after[0] in ("second", "seconds", "sec", "secs"):
                    moves[-1].hold = min(10.0, max(0.05, num))
                    i += used + 1
                elif after[:2] == ["a", "second"]:
                    moves[-1].hold = min(10.0, max(0.05, num))
                    i += used + 2
                else:
                    moves[-1].count = max(1, min(MAX_REPEAT, int(num)))
                    i += used
                just_moved = False
                continue
            if w in FILLER or w == "for":
                i += 1
                continue
            return None         # an unknown word: not a game command
        return moves or None

    def actions(self, moves: list[Move]) -> list[Action]:
        out: list[Action] = []
        for m in moves:
            key = self.bindings.get(m.action, m.action)
            for _ in range(m.count):
                if m.hold:
                    out.append(Action("hold_keys", {"keys": key, "seconds": round(m.hold, 2)}, why=f"game: {m.action}"))
                else:
                    out.append(Action("press_keys", {"keys": key}, why=f"game: {m.action}"))
        return out

    def handle(self, text: str) -> tuple[str | None, list[Action] | None]:
        """(reply, actions). reply set = a control phrase; actions set = moves to send; both None = not ours."""
        reply = self.control(text)
        if reply is not None:
            return reply, []
        if not self.active:
            return None, None
        if _AGAIN.match(text.strip().lower()):
            return None, list(self.last) or None
        moves = self.parse(text)
        if moves is None:
            return None, None
        acts = self.actions(moves)
        self.last = acts
        return None, acts


def _number(words: list[str], i: int) -> tuple[float | None, int]:
    w = words[i]
    two = " ".join(words[i:i + 2])
    if two in NUMBERS:
        return float(NUMBERS[two]), 2
    if re.fullmatch(r"\d+(?:\.\d+)?", w):
        return float(w), 1
    if w in NUMBERS and w not in ("to", "too", "for"):
        return float(NUMBERS[w]), 1
    if w in ("to", "too", "for") and i + 1 < len(words) and words[i + 1] in ("times", "seconds", "second"):
        return float(NUMBERS[w]), 1
    return None, 0


# words that change a move rather than name one ("hold right for two seconds", "a little left")
MODIFIERS = ("hold", "holding", "keep", "going", "little", "bit", "tad", "slightly", "tap", "nudge", "lot", "lots",
             "far", "long", "second", "seconds", "sec", "secs", "for")
EXTRA = ("again", "repeat", "same", "more", "once")


# Kept out of the recogniser's word list. "write" is a Whisper mishearing of "right" that a grammar recogniser doesn't
# make. The rest are fillers a grammar recogniser snaps other speech onto: "click the start button" came out as "quick the
# start button" and fired start; "up" came out as "okay". Left out, such speech becomes [unk] and goes to Whisper.
GRAMMAR_EXCLUDE = {"write", "ok", "okay", "uh", "uhh", "um", "umm", "quick", "quickly", "like", "yeah", "so", "do", "it",
                   "of", "key", "button", "arrow", "x", "an", "open", "door", "talk", "hit"}


def parser_words() -> list[str]:
    """Every word the game parser reads."""
    words: set[str] = set()
    for phrase in (*VERBS, *NUMBERS, *FILLER, *MODIFIERS, *EXTRA):
        words.update(phrase.split())
    return sorted(words)


def vocabulary() -> list[str]:
    """The word list for the restricted streaming recogniser (voice/game_listener.py): parser words minus fillers that
    other speech gets snapped onto."""
    return sorted(set(parser_words()) - GRAMMAR_EXCLUDE)


def render(move: Move) -> str:
    """A move as text the parser reads back to exactly that move: 'left', 'left 3 times', 'left for 1.5 seconds'."""
    if move.hold:
        one = f"{move.action} for {round(move.hold, 2):g} seconds"
        return " ".join([one] * max(1, move.count))
    return move.action if move.count == 1 else f"{move.action} {move.count} times"
