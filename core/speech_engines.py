"""
Speech engines — turn a finished piece of audio into text, fully offline.

All engines have the same shape: transcribe(float32 samples at 16 kHz) -> text.
load_engine() returns the most accurate one that is installed:

  Parakeet   most accurate, copes with accents and Bluetooth sound (needs ~1 GB RAM)
  Whisper    lighter
  Vosk       last resort only: often writes the wrong words
"""

import json
import os
from pathlib import Path

import numpy as np

from core.audio_devices import SAMPLE_RATE

THREADS = min(4, os.cpu_count() or 4)


class Parakeet:
    accurate = True

    def __init__(self, folder):
        import sherpa_onnx
        d = Path(folder)
        self.name = "Parakeet"
        self._rec = sherpa_onnx.OfflineRecognizer.from_transducer(
            encoder=str(d / "encoder.int8.onnx"), decoder=str(d / "decoder.int8.onnx"),
            joiner=str(d / "joiner.int8.onnx"), tokens=str(d / "tokens.txt"),
            num_threads=THREADS, model_type="nemo_transducer")

    def transcribe(self, samples, hint=""):
        stream = self._rec.create_stream()
        stream.accept_waveform(SAMPLE_RATE, samples)
        self._rec.decode_stream(stream)
        return stream.result.text.strip()


class Whisper:
    accurate = True

    def __init__(self, model, folder, language="en"):
        from faster_whisper import WhisperModel
        self.name = f"Whisper {model}"
        self._language = language
        # local_files_only: never touch the network at runtime
        self._model = WhisperModel(model, device="cpu", compute_type="int8", cpu_threads=THREADS,
                                   download_root=folder, local_files_only=True)

    def transcribe(self, samples, hint=""):
        segments, _ = self._model.transcribe(
            samples, beam_size=1, language=self._language, vad_filter=True,
            initial_prompt=hint or None, condition_on_previous_text=False)
        return " ".join(s.text.strip() for s in segments).strip()


class Vosk:
    accurate = False
    name = "Vosk (basic)"

    def __init__(self, recognizer):
        self._recognizer = recognizer       # makes a new KaldiRecognizer

    def transcribe(self, samples, hint=""):
        rec = self._recognizer()
        pcm = (np.clip(samples, -1, 1) * 32767).astype(np.int16).tobytes()
        parts = []
        for i in range(0, len(pcm), 8000):
            if rec.AcceptWaveform(pcm[i:i + 8000]):
                parts.append(json.loads(rec.Result()).get("text", ""))
        parts.append(json.loads(rec.FinalResult()).get("text", ""))
        return " ".join(p for p in parts if p)


def load_engine(config, vosk_recognizer=None):
    """
    The best installed engine, or None. voice.stt_engine can force "parakeet",
    "whisper" or "vosk"; "auto" tries them in that order.
    """
    wanted = config.get("stt_engine", "auto")
    parakeet_dir = config.get("parakeet_model", "models/parakeet")
    makers = {
        "parakeet": lambda: Parakeet(parakeet_dir),
        "whisper": lambda: Whisper(config.get("whisper_model", "base.en"),
                                   config.get("whisper_dir", "models/whisper"),
                                   config.get("language", "en")),
    }
    for kind, make in makers.items():
        if wanted not in ("auto", kind):
            continue
        # a missing file would make sherpa-onnx end the whole program
        if kind == "parakeet" and not all(
                (Path(parakeet_dir) / f).is_file() for f in
                ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt")):
            continue
        if kind == "whisper" and not config.get("whisper_model", "base.en"):
            continue
        try:
            engine = make()
            engine.transcribe(np.zeros(SAMPLE_RATE, np.float32))    # proves it works; warms up
            return engine
        except Exception as e:
            print(f"[Voice] {kind} speech recognition is not usable: {e}")
    return Vosk(vosk_recognizer) if vosk_recognizer else None


class SpeechDetector:
    """Is someone speaking right now? Silero if installed, otherwise loudness."""

    def __init__(self, model="models/silero_vad.onnx", energy_floor=200):
        self._floor = energy_floor
        self._noise = energy_floor / 3
        self._vad = None
        if Path(model).is_file():
            try:
                import sherpa_onnx
                c = sherpa_onnx.VadModelConfig()
                c.silero_vad.model = str(model)
                c.silero_vad.threshold = 0.4
                c.silero_vad.min_silence_duration = 0.25
                c.silero_vad.min_speech_duration = 0.2
                c.silero_vad.max_speech_duration = 60
                c.sample_rate = SAMPLE_RATE
                self._vad = sherpa_onnx.VoiceActivityDetector(c, buffer_size_in_seconds=60)
            except Exception as e:
                print(f"[Voice] Speech detector not usable, using loudness: {e}")

    def speaking(self, samples):
        if self._vad:
            self._vad.accept_waveform(samples)
            while not self._vad.empty():        # finished segments are not needed
                self._vad.pop()
            return self._vad.is_speech_detected()
        level = float(np.sqrt(np.mean(samples * samples))) * 32768 if len(samples) else 0.0
        self._noise = level if level < self._noise else self._noise * 1.01 + 0.01
        return level > max(self._floor, self._noise * 3)
