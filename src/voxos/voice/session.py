"""The voice loop: mic frames -> VAD -> STT -> agent.handle (worker thread) -> TTS, with barge-in.

Barge-in: when the VAD hears speech start while VoxOS is talking or working, playback stops at once. Once that
utterance is transcribed: "stop" / "cancel" / "never mind" cancels the running turn; anything else is queued and
handled after the current turn. While the agent is waiting on ask_user / a confirmation, the next utterance is the
answer.

Game mode: with a game_listener (voice/game_listener.py), every frame also goes to a streaming recogniser limited to
game words, and moves are dispatched as soon as they are complete. An utterance it handled skips Whisper.

Push-to-talk: pass push_to_talk=callable returning True while the talk key is held; audio is only listened to
while held and the utterance closes on release.
"""

from __future__ import annotations

import queue
import re
import threading
import time
from typing import Any, Callable, Iterable

import numpy as np

from voxos.agent.loop import is_cancel_phrase
from voxos.core.types import Transcript
from voxos.voice.stt import is_junk
from voxos.voice.wake import find_wake, looks_like_request, strip_wake_word  # noqa: F401  (re-exported)
from voxos.voice.vad import EnergyVAD, Utterance, main_speaker

_YES = re.compile(r"\b(yes|yeah|yep|yup|sure|ok|okay|do it|go ahead|confirm|please do|correct|affirmative|send it)\b")
_NO = re.compile(r"\b(no|nope|don'?t|cancel|stop|never ?mind|negative|wait)\b")


def parse_yes(text: str | None) -> bool:
    t = (text or "").lower()
    if _NO.search(t):
        return False
    return bool(_YES.search(t))


class VoiceSession:
    def __init__(self, agent, stt, tts, vad: EnergyVAD | None = None,
                 push_to_talk: Callable[[], bool] | None = None, on_event: Callable[[str, Any], None] | None = None,
                 ask_timeout: float = 20.0, min_confidence: float = 0.3, game_listener=None,
                 full_duplex: bool = False, echo_tail_s: float = 0.4,
                 wake_words: bool = False, follow_up_s: float = 8.0, clock: Callable[[], float] | None = None,
                 trim_speaker: bool = True, unfinished: Callable[[str], bool] | None = None,
                 pause_ms: int = 200, hold_ms: int = 1200, keep_warm_s: float = 0.0,
                 transcribe_at_pause: bool = True):
        self.agent = agent
        # A tiny first-pass inference whenever nothing ran for keep_warm_s keeps the GPU from idling down: after 1-3 s
        # without work, the next transcription took ~250-550 ms instead of ~80 ms, and a command itself lasts that
        # long, so this also runs while someone talks (on the feed thread; frames wait ~65 ms and catch up).
        self.keep_warm_s = keep_warm_s
        # Transcribe at the pause: once the speaker has paused pause_ms, the first-pass recogniser transcribes what
        # was said so far (while the VAD waits out its hangover); if the utterance then ends with nothing more
        # said, that transcript is used, so recognition no longer starts after the VAD closes. If it isn't confident
        # (HybridSTT would ask Whisper) it is not used.
        # Unfinished sentences: if unfinished(text) says the words so far stop mid-sentence ("Open." / "set the
        # volume to"; cli passes Agent.unfinished_command), the VAD keeps the utterance open until the pause lasts
        # hold_ms, so "Open ... Safari" with a half-second pause is one request, not "Open." and "Safari.".
        self.transcribe_at_pause = transcribe_at_pause
        self.unfinished = unfinished
        self.pause_ms = pause_ms
        self.hold_ms = hold_ms
        self._pause_checked = -1
        self._partial: tuple[float, Transcript] | None = None
        self._last_infer = time.monotonic()
        # Before recognition, cut other voices off the ends of the utterance (vad.main_speaker)
        self.trim_speaker = trim_speaker
        self.game_listener = game_listener   # voice/game_listener.py: streams moves in game mode (Vosk)
        # Half duplex by default: on laptop speakers the mic hears VoxOS's own voice ("Should I...?" came back as the
        # answer to its own question). So the mic is ignored while it speaks and for echo_tail_s after. full_duplex
        # (headphones) keeps listening, which allows talking over it (barge-in).
        # Wake word: in a room with other people talking, only requests that start with "Vox" count. For follow_up_s
        # after a reply, and while answering a question, no wake word is needed.
        self.wake_words = wake_words
        self.follow_up_s = follow_up_s
        self._clock = clock or time.monotonic
        self._awake_until = 0.0
        self.wake_pad_s = 0.8           # second listen for a wake word cut off by the speaker trim
        self._maybe_awake_until = 0.0   # after a sound-alike alone ("Box."): only a request counts, no "Yes?"
        self.full_duplex = full_duplex
        self.echo_tail_s = echo_tail_s
        self._mute_left = 0.0
        self.stt = stt
        self.tts = tts
        self.vad = vad or EnergyVAD()
        self.ptt = push_to_talk
        self.on_event = on_event
        self.ask_timeout = ask_timeout
        self.min_confidence = min_confidence
        self.events: list[tuple[str, Any]] = []
        self.results: list = []
        self._worker: threading.Thread | None = None
        self._running = False       # a worker owns the queue; set and cleared only under _lock
        self._pending: "queue.Queue[Transcript]" = queue.Queue()
        self._answers: "queue.Queue[str]" = queue.Queue()
        self._asking = threading.Event()
        self._lock = threading.Lock()
        self._was_in_speech = False
        self._ptt_was_down = False

    # -- audio --------------------------------------------------------------------------------------------------
    def feed(self, frame: np.ndarray) -> None:
        if self.ptt is not None:
            down = bool(self.ptt())
            if not down:
                if self._ptt_was_down:
                    u = self.vad.flush()
                    if u is not None:
                        self.on_utterance(u)
                self._ptt_was_down = False
                return
            self._ptt_was_down = True
        if not self.full_duplex and self._muted(frame):
            return
        done = self.vad.feed(frame)
        if self.vad.in_speech and not self._was_in_speech:
            self._speech_started()
        if self.game_listener is not None:
            for text in self._listen_game(frame):
                self._game_text(text)
        self._was_in_speech = self.vad.in_speech
        for u in done:
            self.on_utterance(u)
            if not self.vad.in_speech:
                self._was_in_speech = False
        if not done and (self.transcribe_at_pause or self.unfinished is not None) and self.vad.in_speech \
                and self.ptt is None:
            self._at_pause()
        if self.keep_warm_s and time.monotonic() - self._last_infer >= self.keep_warm_s:
            self._warm()

    def _warm(self) -> None:
        self._last_infer = time.monotonic()
        quick = getattr(self.stt, "first", self.stt)
        try:
            quick.transcribe(np.zeros(8000, dtype=np.float32), 16000)
        except Exception as e:
            self._emit("error", f"keep warm: {e}")
            self.keep_warm_s = 0.0

    def _at_pause(self) -> None:
        v = self.vad
        if v.pause_ms < self.pause_ms or v.speech_frame == self._pause_checked:
            return
        gl = self.game_listener
        if (gl is not None and gl.active) or self._game_active():
            return
        self._pause_checked = v.speech_frame
        audio = v.pending()
        # the tail the VAD would close with (hangover), so the recogniser hears the same ending either way (a
        # shorter tail changed words: "safari" -> "safery")
        tail = v.hangover_frames * v.frame_len - int(round(v.pause_ms * v.sr / 1000))
        if tail > 0:
            audio = np.concatenate([audio, np.zeros(tail, np.float32)])
        main = main_speaker(audio, v.sr) if self.trim_speaker else audio
        quick = getattr(self.stt, "first", self.stt)        # HybridSTT: Parakeet alone
        self._last_infer = time.monotonic()
        try:
            tr = quick.transcribe(main, v.sr)
        except Exception as e:
            self._emit("error", f"transcribe at pause: {e}")
            return
        self._partial = None
        if self.unfinished is not None and tr.text.strip() and not is_junk(tr.text) and not self._asking.is_set():
            try:
                if self.unfinished(tr.text):
                    v.hold(self.hold_ms)
                    self._emit("hold", tr.text)
                    return
            except Exception as e:
                self._emit("error", f"unfinished: {e}")
        if tr.text.strip() and tr.confidence >= getattr(self.stt, "threshold", 0.0):
            self._partial = ((v.speech_frame + 1) * v.frame_s, tr)
        # unsure: HybridSTT would ask Whisper, so the whole utterance is transcribed when it ends

    def attach_backend(self, backend) -> None:
        """Route the backend's speech (the agent's `say` tool) through this session's TTS. Live bug: `say` played
        through the backend, the mic stayed open, and VoxOS transcribed and answered its own sentences."""
        if backend is not None and hasattr(backend, "speak"):
            backend.speak = lambda text: self.tts.speak(str(text), block=True)

    def _muted(self, frame: np.ndarray) -> bool:
        """True while VoxOS is speaking or just finished (echo). Drops anything the VAD had started hearing."""
        if self.tts.speaking:
            self._mute_left = self.echo_tail_s
        elif self._mute_left > 0:
            self._mute_left -= np.asarray(frame).size / 16000
        else:
            return False
        if self.vad.in_speech:
            self.vad.abort()
            self._emit("echo", None)
        self._was_in_speech = False
        return True

    def run(self, frames: Iterable[np.ndarray], stop: threading.Event | None = None) -> None:
        for f in frames:
            if stop is not None and stop.is_set():
                break
            self.feed(f)
        u = self.vad.flush()
        if u is not None:
            self.on_utterance(u)

    def _speech_started(self) -> None:
        if self.tts.speaking or self.agent_busy:
            self._emit("barge_in", None)
            self.tts.stop()

    # -- text ---------------------------------------------------------------------------------------------------
    def on_utterance(self, u: Utterance | np.ndarray) -> Transcript | None:
        audio = u.audio if isinstance(u, Utterance) else np.asarray(u, dtype=np.float32)
        sr = u.sample_rate if isinstance(u, Utterance) else 16000
        gl = self.game_listener
        if gl is not None and gl.active:
            try:
                texts, handled = gl.end_utterance()
            except Exception as e:
                self._emit("error", f"game listener: {e}")
                texts, handled = [], False
            for text in texts:
                self._game_text(text)
            if handled:
                return None
        tr = self._transcribe(audio, sr, u.end_s if isinstance(u, Utterance) else None)
        if not tr.text.strip() or is_junk(tr.text):
            self._emit("ignored", (tr, "no words / noise"))
            return None
        # a yes/no answer is short and often scores low; anything else needs real confidence
        floor = 0.0 if self._asking.is_set() else self.min_confidence
        if tr.confidence < floor:
            self._emit("ignored", (tr, f"unclear ({tr.confidence:.2f})"))
            return None
        if self.wake_words and not self._asking.is_set() and not self._game_active():
            w, now = find_wake(tr.text), self._clock()
            if (w is None and self.trim_speaker and now > self._awake_until and looks_like_request(tr.text)
                    and audio.size > sr):
                # A request without the wake word, with other people talking: the trim to the loudest speech may
                # have cut a softer "Vox," off the front. Listen again with more of the start kept.
                tr2 = self.stt.transcribe(main_speaker(audio, sr, pad_start_s=self.wake_pad_s), sr)
                w2 = find_wake(tr2.text)
                if w2 is not None and w2.rest and tr2.confidence >= floor:
                    self._emit("wake_retry", (tr, tr2))
                    tr, w = tr2, w2
            if w is None:
                if now > self._awake_until and not (now <= self._maybe_awake_until and looks_like_request(tr.text)):
                    self._emit("ignored", (tr, 'no wake word (start with "Vox" or "Hey Vox")'))
                    return None
            elif not w.rest:
                if w.sure:          # "Vox." alone: answer and listen
                    self._awake_until = now + self.follow_up_s
                    self.tts.speak("Yes?")
                else:               # maybe "Vox" misheard ("Box."): a request may follow, but say nothing
                    self._maybe_awake_until = now + self.follow_up_s
                    self._emit("ignored", (tr, "wake word unsure; listening for a request"))
                return None
            else:
                tr = Transcript(w.rest, confidence=tr.confidence, started_at=tr.started_at, duration_s=tr.duration_s)
            self._maybe_awake_until = 0.0
            self._awake_until = self._clock() + self.follow_up_s
        self._emit("transcript", tr)
        self.on_text(tr)
        return tr

    def _transcribe(self, audio: np.ndarray, sr: int, end_s: float | None = None) -> Transcript:
        partial, self._partial = self._partial, None
        if partial is not None and end_s is not None and abs(partial[0] - end_s) < 1e-6:
            return partial[1]   # transcribed at the pause and nothing was said since: the same words
        self._last_infer = time.monotonic()
        return self.stt.transcribe(main_speaker(audio, sr) if self.trim_speaker else audio, sr)

    def _game_active(self) -> bool:
        return bool(getattr(getattr(self.agent, "game", None), "active", False))

    def on_text(self, tr: Transcript | str) -> None:
        tr = tr if isinstance(tr, Transcript) else Transcript(tr)
        text = tr.text.strip()
        if self._asking.is_set():
            self._answers.put(text)
            return
        if is_cancel_phrase(text):
            self.cancel_turn(text)
            return
        with self._lock:
            if self.agent_busy:
                self._pending.put(tr)
                self._emit("queued", text)
                return
            self.tts.stop()
            self._start(tr)

    def cancel_turn(self, text: str = "cancel") -> bool:
        """Stop speaking; cancel the running turn and drop queued requests (a spoken "stop", or the app's cancel)."""
        self.tts.stop()
        if not self.agent_busy:
            return False
        self.agent.cancel()
        self._emit("cancel", text)
        with self._pending.mutex:
            self._pending.queue.clear()
        return True

    # -- from a front end (voxos listen --events jsonl; voice/events.py) ------------------------------------------
    def typed(self, text: str) -> None:
        """A request typed in the front end: handled like a heard one (no wake word; an answer while asking)."""
        tr = Transcript(text.strip(), confidence=1.0)
        self._emit("transcript", tr)
        self.on_text(tr)

    def answer(self, text: str) -> bool:
        """The answer to the question or confirmation being asked, given in the front end instead of by voice. It is
        the same answer a spoken one would be (confirm() reads "yes" / "no" the same way). False if nothing waits."""
        if not self._asking.is_set():
            return False
        self._answers.put(text)
        self.tts.stop()             # the question needn't finish playing
        return True

    def _listen_game(self, frame: np.ndarray) -> list[str]:
        try:
            return self.game_listener.feed(frame, speaking=self.vad.in_speech)
        except Exception as e:      # a broken recogniser must not kill the voice loop; Whisper still works
            self._emit("error", f"game listener: {e}")
            self.game_listener = None
            return []

    def _game_text(self, text: str) -> None:
        tr = Transcript(text, confidence=1.0)
        self._emit("transcript", tr)
        self.on_text(tr)

    @property
    def agent_busy(self) -> bool:
        return self._running or bool(getattr(self.agent, "busy", False))

    def _start(self, tr: Transcript) -> None:
        self._running = True        # caller holds _lock
        self._worker = threading.Thread(target=self._work, args=(tr,), daemon=True, name="voxos-agent")
        self._worker.start()

    def _work(self, tr: Transcript) -> None:
        while True:
            try:
                res = self.agent.handle(tr)
            except Exception as e:   # never kill the voice loop
                self._emit("error", e)
                res = None
            if res is not None:
                self.results.append(res)
                self._emit("result", res)
                reply = getattr(res, "spoken_reply", "")
                if reply:
                    self.tts.speak(reply)
                self._awake_until = self._clock() + self.follow_up_s
            # under the lock, so on_text can't queue an utterance between "queue empty" and "worker gone"
            with self._lock:
                try:
                    tr = self._pending.get_nowait()
                except queue.Empty:
                    self._running = False
                    return

    def wait_idle(self, timeout: float = 5.0) -> bool:
        w = self._worker
        if w is not None:
            w.join(timeout)
            return not w.is_alive()
        return True

    ACK = "On it."

    def acknowledge(self) -> None:
        """The agent is waiting on its model (a turn the rules couldn't take: seconds): a short spoken acknowledgement,
        so the user isn't left in silence. Not over speech already playing, nor while a question waits for its answer;
        the reply (or a question) cuts it off when it comes."""
        if self.tts.speaking or self._asking.is_set():
            return
        self._emit("ack", self.ACK)
        self.tts.speak(self.ACK)

    # -- callbacks for the agent / registry ---------------------------------------------------------------------
    def ask(self, question: str) -> str | None:
        """Speak a question and return the next utterance (None on timeout). Called from the agent thread."""
        with self._answers.mutex:
            self._answers.queue.clear()
        self._asking.set()
        try:
            from voxos.core.privacy import kept_private     # D112: a question never says a secret read from
            self.tts.speak(kept_private(question), block=True)   # sensitive data (a guard reason quoting it)
            return self._answers.get(timeout=self.ask_timeout)
        except queue.Empty:
            return None
        finally:
            self._asking.clear()

    @staticmethod
    def confirm_question(what: Any = None, *rest: Any) -> str:
        """The question a confirmation asks ("Should I run shell: ...? <reason>.")."""
        desc = getattr(what, "why", None) or (str(what) if what is not None else "do that")
        tool = getattr(what, "tool", None)
        reason = next((str(r) for r in rest if isinstance(r, str) and r), "")
        if "base risk" in reason or (tool and reason.startswith(tool)):
            reason = ""         # internal policy wording ("type_text (base risk)") isn't worth saying out loud
        return f"Should I {tool.replace('_', ' ') + ': ' if tool else ''}{desc}?" + (f" {reason}." if reason else "")

    def confirm(self, what: Any = None, *rest: Any) -> bool:
        """Ask a yes/no confirmation for a risky action (accepts an Action, a prompt string, or both)."""
        prompt = self.confirm_question(what, *rest) + " Say yes or no."
        for _ in range(2):          # an unclear answer ("Text.") gets one more try instead of counting as no
            ans = self.ask(prompt)
            if ans is None:
                return False
            t = ans.lower()
            if _NO.search(t):
                return False
            if _YES.search(t):
                return True
            prompt = "Sorry, was that a yes or a no?"
        return False

    def _emit(self, kind: str, payload: Any) -> None:
        self.events.append((kind, payload))
        if self.on_event is not None:
            try:
                self.on_event(kind, payload)
            except Exception:
                pass
