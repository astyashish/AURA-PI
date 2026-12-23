"""
Voice Input — offline speech-to-text.

  wake word   Vosk, limited to a handful of words (light enough to run all day)
  requests    the best engine from speech_engines.py, for the live text and the final
              text alike: while you talk, the sentence so far is re-read again and again

listen() ends by itself after a long pause (voice.silence_seconds).
"""

import json
import re
import threading
from pathlib import Path

import numpy as np

from core.audio_devices import CHUNK_MS, SAMPLE_RATE
from core.speech_engines import SpeechDetector, load_engine

# Breaths and clicks can come out as these; alone they are not a request.
NOISE_WORDS = {"", "the", "a", "huh", "hmm", "uh", "um", "ah", "oh", "mm", "mhm", "hm"}
LEAD_IN = 0.6           # seconds of audio kept from before the first word


def rms(chunk):
    a = np.frombuffer(chunk, dtype=np.int16).astype(np.float32)
    return float(np.sqrt(np.mean(a * a))) if len(a) else 0.0


def to_float(pcm):
    return np.frombuffer(bytes(pcm), dtype=np.int16).astype(np.float32) / 32768.0


def is_noise(text):
    return all(w in NOISE_WORDS for w in re.sub(r"[^\w\s]", "", text.lower()).split())


class LiveText:
    """Transcribes the growing recording in the background, one pass at a time."""

    def __init__(self, transcribe, on_text):
        self._transcribe = transcribe
        self._on_text = on_text
        self._thread = None
        self._result = (0, "")          # (bytes covered, text)
        self._closed = False

    def update(self, audio):
        """Start a pass over the audio so far, unless one is still running."""
        if self._thread and self._thread.is_alive():
            return False
        pcm = bytes(audio)
        self._thread = threading.Thread(target=self._run, args=(pcm,), daemon=True,
                                        name="live-text")
        self._thread.start()
        return True

    def _run(self, pcm):
        text = self._transcribe(pcm)
        self._result = (len(pcm), text)
        if text and not self._closed:
            self._on_text(text)

    def final(self, audio, speech_end):
        """The finished text; reuses the last pass if it already heard everything."""
        self._closed = True
        if self._thread:
            self._thread.join()
        covered, text = self._result
        return text if covered > speech_end else self._transcribe(bytes(audio))

    def close(self):
        self._closed = True


class VoiceInput:
    def __init__(self, config=None):
        c = config or {}
        self.config = c
        self.silence_seconds = float(c.get("silence_seconds", 2.0))
        self.no_speech_timeout = float(c.get("listen_timeout", 10))
        self.max_seconds = float(c.get("max_seconds", 30))
        self.energy_floor = float(c.get("energy_floor", 200))
        self.vosk_path = c.get("vosk_model", "models/vosk-model-small-en-us-0.15")
        self.vad_path = c.get("vad_model", "models/silero_vad.onnx")
        self.hint = ""              # device names, improves Whisper's spelling
        self.on_ready = lambda: None
        self._vosk = None
        self._vosk_model = None
        self._engine = None
        self._loaded = threading.Event()
        self._load_vosk()
        threading.Thread(target=self._load_engine, daemon=True, name="stt-load").start()

    @property
    def enabled(self):
        return self._vosk_model is not None

    @property
    def engine(self):
        if not self._loaded.is_set():
            return "loading"
        return self._engine.name if self._engine else "none"

    @property
    def warning(self):
        """Shown on the dashboard when only the inaccurate engine is available."""
        if self._loaded.is_set() and self._engine and not self._engine.accurate:
            return ("Accurate speech recognition is not installed, so words will often be "
                    "wrong. Run: bash models/download_models.sh")
        return ""

    def _load_vosk(self):
        if not Path(self.vosk_path).is_dir():
            print(f"[Voice] Speech model missing: {self.vosk_path}")
            print("[Voice] Fix: bash models/download_models.sh")
            return
        try:
            import vosk
            vosk.SetLogLevel(-1)
            self._vosk_model = vosk.Model(self.vosk_path)
            self._vosk = vosk
        except Exception as e:
            print(f"[Voice] Vosk could not start: {e}")

    def _load_engine(self):
        try:
            self._engine = load_engine(self.config, self._recognizer if self.enabled else None)
        finally:
            self._loaded.set()
        print(f"[Voice] Speech-to-text: {self.engine}")
        if self.warning:
            print(f"[Voice] WARNING: {self.warning}")
        self.on_ready()

    def wait_ready(self, timeout=None):
        return self._loaded.wait(timeout)

    def _recognizer(self):
        return self._vosk.KaldiRecognizer(self._vosk_model, SAMPLE_RATE)

    def _wake_recognizer(self, wake):
        """Limited to the wake word plus decoys: far more reliable in noise, and lighter."""
        if any(self._vosk_model.vosk_model_find_word(w) < 0 for w in wake.word.split()):
            return self._recognizer()       # not a dictionary word: match full text
        return self._vosk.KaldiRecognizer(self._vosk_model, SAMPLE_RATE, json.dumps(wake.grammar))

    # ── wake word ────────────────────────────────────────────────────────────

    def wait_for_wake(self, stream, wake, interrupted, muted=lambda: False):
        """
        Block until the wake word is heard. Returns the audio of that utterance (so
        "Aura, turn on the light" works in one breath), or None when interrupted().
        """
        rec = self._wake_recognizer(wake)
        recent = []                     # the last 2 seconds
        while not interrupted():
            chunk = stream.read()
            if muted():                 # don't react to our own voice
                rec.Reset()
                recent.clear()
                continue
            recent = recent[-19:] + [chunk]
            if rec.AcceptWaveform(chunk):
                text = json.loads(rec.Result()).get("text", "")
                if wake.heard_in(text):
                    return b"".join(recent)
            elif wake.heard_in(json.loads(rec.PartialResult()).get("partial", "")):
                return b"".join(recent)
        return None

    # ── one spoken request ───────────────────────────────────────────────────

    def listen(self, stream, on_partial=None, on_level=None, finish=None,
               cancelled=None, preroll=b"", wake=None, no_speech_timeout=None,
               on_transcribing=None):
        """
        Record one request and return its text ("" if nothing was said).
        Stops after `silence_seconds` of quiet, when finish() is true (the user
        pressed the mic button again), or when cancelled().
        """
        timeout = no_speech_timeout or self.no_speech_timeout
        detector = self._detector()
        dt = CHUNK_MS / 1000
        lead_in = int(LEAD_IN / dt) * 2 * SAMPLE_RATE * CHUNK_MS // 1000
        now = 0.0

        while now < self.max_seconds:
            audio = bytearray(preroll)      # from the wake word on, or empty
            after_wake = bool(preroll)
            preroll = b""
            started = after_wake            # "Aura, turn on…" may already be under way
            if after_wake:
                detector.speaking(to_float(audio))
            speech_end = len(audio)         # position in `audio` where speech was last heard
            last_active, seen = now, 0

            def clean(text):
                if not wake:
                    return text
                # after the wake word, ignore what was said before it; otherwise only
                # drop a leading "hey aura" ("what does aura mean" must stay whole)
                return wake.after(text) if after_wake else wake.strip(text)

            def show(text):
                text = clean(text)
                if on_partial and not is_noise(text):
                    on_partial(text)

            live = LiveText(self._transcribe, show)
            finished = False
            while now < self.max_seconds:
                if cancelled and cancelled():
                    live.close()
                    return ""
                if finish and finish():
                    finished = True
                    break
                chunk = stream.read()
                audio += chunk
                now += dt
                if on_level:
                    on_level(min(1.0, rms(chunk) / 3000))

                if detector.speaking(to_float(chunk)):
                    started, last_active, speech_end = True, now, len(audio)
                elif not started:
                    if now >= timeout:
                        return ""
                    if len(audio) > lead_in:
                        del audio[:-lead_in]
                # Re-read while there is something new, including once after the last word
                if started and seen <= speech_end and self._engine and live.update(audio):
                    seen = len(audio)
                if started and now - last_active >= self.silence_seconds:
                    break

            if not started:                 # button pressed again without a word
                return ""
            if on_transcribing:
                on_transcribing()
            text = clean(live.final(audio, speech_end)).strip()
            if cancelled and cancelled():
                return ""
            if not is_noise(text):
                return text
            if finished or now >= timeout:
                return ""
            # only a cough, or the wake word on its own: keep listening
        return ""

    def _detector(self):
        return SpeechDetector(self.vad_path, self.energy_floor)

    def _transcribe(self, pcm):
        self._loaded.wait(90)               # just after start-up the model is still loading
        if not self._engine:
            return ""
        try:
            return self._engine.transcribe(to_float(pcm), self.hint)
        except Exception as e:
            print(f"[Voice] Speech recognition error: {e}")
            return ""
