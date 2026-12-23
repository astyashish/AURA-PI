"""
Voice Input — offline speech-to-text.

  Vosk     streams live text while you talk, and spots the wake word.
  Whisper  re-transcribes the finished sentence for accuracy (optional).

listen() ends by itself after a long pause (voice.silence_seconds).
"""

import json
import re
import threading
from pathlib import Path

import numpy as np

from core.audio_devices import CHUNK_MS, SAMPLE_RATE

# Vosk turns breaths and clicks into these; alone they are not a request.
NOISE_WORDS = {"", "the", "a", "huh", "hmm", "uh", "um", "ah", "oh", "mm"}


def rms(chunk):
    a = np.frombuffer(chunk, dtype=np.int16).astype(np.float32)
    return float(np.sqrt(np.mean(a * a))) if len(a) else 0.0


def is_noise(text):
    return all(w in NOISE_WORDS for w in re.sub(r"[^\w\s]", "", text.lower()).split())


class VoiceInput:
    def __init__(self, config=None):
        c = config or {}
        self.silence_seconds = float(c.get("silence_seconds", 2.0))
        self.no_speech_timeout = float(c.get("listen_timeout", 10))
        self.max_seconds = float(c.get("max_seconds", 30))
        self.energy_floor = float(c.get("energy_floor", 200))
        self.language = c.get("language", "en")
        self.vosk_path = c.get("vosk_model", "models/vosk-model-small-en-us-0.15")
        self.whisper_name = c.get("whisper_model", "base.en")
        self.whisper_dir = c.get("whisper_dir", "models/whisper")
        self.hint = ""              # device names, improves Whisper's spelling
        self._vosk = None
        self._vosk_model = None
        self._whisper = None
        self._load_vosk()
        if self.whisper_name:
            threading.Thread(target=self._load_whisper, daemon=True,
                             name="whisper-load").start()

    @property
    def enabled(self):
        return self._vosk_model is not None

    @property
    def engine(self):
        if not self.enabled:
            return "none"
        return f"vosk + whisper {self.whisper_name}" if self._whisper else "vosk"

    def _load_vosk(self):
        if not Path(self.vosk_path).is_dir():
            print(f"[Voice] Speech model missing: {self.vosk_path}")
            print("[Voice] Fix: bash models/download_models.sh")
            return
        try:
            import vosk
            vosk.SetLogLevel(-1)
            self._vosk = vosk
            self._vosk_model = vosk.Model(self.vosk_path)
            print("[Voice] ✓ Vosk speech-to-text ready")
        except Exception as e:
            print(f"[Voice] Vosk could not start: {e}")

    def _load_whisper(self):
        try:
            from faster_whisper import WhisperModel
            # local_files_only: never touch the network at runtime
            self._whisper = WhisperModel(
                self.whisper_name, device="cpu", compute_type="int8",
                download_root=self.whisper_dir, local_files_only=True)
            print(f"[Voice] ✓ Whisper {self.whisper_name} ready")
        except ImportError:
            print("[Voice] faster-whisper not installed — using Vosk only")
        except Exception:
            print(f"[Voice] Whisper model '{self.whisper_name}' not downloaded — using "
                  "Vosk only (bash models/download_models.sh)")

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
        rec = self._recognizer()
        timeout = no_speech_timeout or self.no_speech_timeout
        dt = CHUNK_MS / 1000
        audio = bytearray()
        segments, shown = [], ""
        noise = self.energy_floor / 3
        now = last_active = last_words = 0.0
        started = False

        def clean(text):
            if not wake:
                return text
            # after the wake word, ignore what was said before it; otherwise only
            # drop a leading "hey aura" ("what does aura mean" must stay whole)
            return wake.after(text) if preroll else wake.strip(text)

        def feed(chunk):
            """Returns the text recognised so far."""
            if rec.AcceptWaveform(chunk):
                seg = json.loads(rec.Result()).get("text", "")
                if seg:
                    segments.append(seg)
                partial = ""
            else:
                partial = json.loads(rec.PartialResult()).get("partial", "")
            text = " ".join(segments + ([partial] if partial else []))
            return clean(text)

        if preroll:
            audio += preroll
            shown = feed(preroll)
            started = not is_noise(shown)

        while now < self.max_seconds:
            if cancelled and cancelled():
                return ""
            if finish and finish():
                break
            chunk = stream.read()
            audio += chunk
            now += dt

            level = rms(chunk)
            noise = level if level < noise else noise * 1.01 + 0.01
            loud = level > max(self.energy_floor, noise * 3)
            if on_level:
                on_level(min(1.0, level / 3000))

            text = feed(chunk)
            if text != shown:
                shown = text
                last_active = last_words = now
                if not is_noise(text):
                    started = True
                    if on_partial:
                        on_partial(text)
            elif loud and now - last_words < 3:
                last_active = now       # still talking, words not recognised yet

            if started and now - last_active >= self.silence_seconds:
                break
            if not started and now >= timeout:
                return ""

        tail = json.loads(rec.FinalResult()).get("text", "")
        text = clean(" ".join(segments + ([tail] if tail else [])))
        if is_noise(text):
            return ""

        if self._whisper:
            if on_transcribing:
                on_transcribing()
            better = clean(self._transcribe(bytes(audio)))
            if better and not is_noise(better):
                text = better
        return text.strip()

    def _transcribe(self, pcm):
        try:
            samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
            segs, _ = self._whisper.transcribe(
                samples, beam_size=1, language=self.language, vad_filter=True,
                initial_prompt=self.hint or None, condition_on_previous_text=False)
            return " ".join(s.text.strip() for s in segs).strip()
        except Exception as e:
            print(f"[Voice] Whisper error: {e}")
            return ""
