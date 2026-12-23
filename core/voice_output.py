"""
Voice Output — offline text-to-speech: Piper → espeak-ng → espeak → pyttsx3.

Speech is rendered to WAV and played on the earbuds when they are connected. The
output is looked up for every sentence, because its name changes whenever the
headset reconnects or switches between music and microphone mode.
"""

import math
import os
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from core.audio_devices import output_sink


def clean_for_speech(text):
    """Drop markdown, links and emoji that would be read out literally."""
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"[*_`#>|~]+", " ", text)
    text = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]", "", text)
    text = re.sub(r"\s*\n+\s*", ". ", text.strip())
    return re.sub(r"\s+", " ", re.sub(r"([.!?:,])\s*\.", r"\1", text)).strip()


def split_sentences(text):
    return [s for s in re.split(r"(?<=[.!?])\s+", clean_for_speech(text))
            if re.search(r"\w", s)]


class VoiceOutput:
    def __init__(self, piper_path=None, voice_model="models/voices/en_US-lessac-medium.onnx"):
        self.piper_path = piper_path or shutil.which("piper") or "/usr/local/bin/piper"
        self.voice_model = voice_model
        self.engine = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._player = None
        self._active = 0
        self._active_lock = threading.Lock()
        for engine in ("piper", "espeak-ng", "espeak", "pyttsx3"):
            if self._works(engine):
                self.engine = engine
                print(f"[TTS] ✓ {engine} ready")
                break
        else:
            print("[TTS] ⚠ No speech engine. Fix: sudo apt install espeak-ng")

    @property
    def enabled(self):
        return self.engine is not None

    @property
    def speaking(self):
        return self._active > 0

    def _works(self, engine):
        """Really synthesise something: an installed engine can still be broken."""
        if engine == "piper":
            if not (Path(self.piper_path).exists() and Path(self.voice_model).exists()):
                return False
        elif engine == "pyttsx3":
            try:
                import pyttsx3  # noqa: F401
            except ImportError:
                return False
        elif not shutil.which(engine):
            return False
        try:
            wav = self._synth("ready", engine)
            Path(wav).unlink(missing_ok=True)
            return True
        except Exception as e:
            print(f"[TTS] {engine} is installed but does not work: {e}")
            return False

    # ── public API ───────────────────────────────────────────────────────────

    def speak(self, text, blocking=True):
        if not self.enabled or not text.strip():
            return
        with self._active_lock:
            self._active += 1
        if blocking:
            self._speak(text)
        else:
            threading.Thread(target=self._speak, args=(text,), daemon=True,
                             name="tts").start()

    def stop(self):
        """Interrupt whatever is being said."""
        if self.speaking:
            self._stop.set()
            player = self._player
            if player and player.poll() is None:
                player.terminate()

    def chime(self):
        """Short beep: "I'm listening"."""
        def _do():
            wav = self._temp()
            try:
                rate = 16000
                n = int(rate * 0.12)
                with wave.open(wav, "wb") as w:
                    w.setnchannels(1)
                    w.setsampwidth(2)
                    w.setframerate(rate)
                    w.writeframes(b"".join(
                        struct.pack("<h", int(7000 * math.sin(2 * math.pi * 880 * i / rate)
                                              * math.sin(math.pi * i / n)))
                        for i in range(n)))
                self._play(wav)
            finally:
                Path(wav).unlink(missing_ok=True)
        threading.Thread(target=_do, daemon=True, name="chime").start()

    # ── internals ────────────────────────────────────────────────────────────

    def _speak(self, text):
        try:
            with self._lock:
                self._stop.clear()
                sentences = split_sentences(text)
                # render the next sentence while the current one is playing
                with ThreadPoolExecutor(max_workers=1) as pool:
                    pending = [pool.submit(self._render, s) for s in sentences]
                    for f in pending:
                        wav = f.result()
                        if wav:
                            if not self._stop.is_set():
                                self._play(wav)
                            Path(wav).unlink(missing_ok=True)
        except Exception as e:
            print(f"[TTS] Error: {e}")
        finally:
            with self._active_lock:
                self._active -= 1

    def _render(self, sentence):
        if self._stop.is_set():
            return None
        try:
            return self._synth(sentence, self.engine)
        except Exception as e:
            print(f"[TTS] {self.engine} error: {e}")
            return None

    @staticmethod
    def _temp():
        fd, path = tempfile.mkstemp(suffix=".wav", prefix="aura_")
        os.close(fd)
        return path

    def _synth(self, text, engine):
        wav = self._temp()
        try:
            if engine == "piper":
                subprocess.run([self.piper_path, "--model", self.voice_model,
                                "--output_file", wav],
                               input=text.encode(), check=True, capture_output=True, timeout=60)
            elif engine == "pyttsx3":
                import pyttsx3
                tts = pyttsx3.init()
                tts.save_to_file(text, wav)
                tts.runAndWait()
            else:
                subprocess.run([engine, "-v", "en", "-s", "150", "-w", wav, "--", text],
                               check=True, capture_output=True, timeout=30)
            if Path(wav).stat().st_size <= 44:
                raise RuntimeError("no audio produced")
            return wav
        except Exception:
            Path(wav).unlink(missing_ok=True)
            raise

    def _play(self, wav):
        if os.name == "nt":
            import winsound
            winsound.PlaySound(wav, winsound.SND_FILENAME)
            return
        sink = output_sink()
        commands = [["paplay", *([f"--device={sink}"] if sink else []), wav],
                    ["pw-play", wav],
                    ["aplay", "-q", wav]]
        for cmd in commands:
            if not shutil.which(cmd[0]):
                continue
            self._player = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                            stderr=subprocess.DEVNULL)
            if self._player.wait() == 0 or self._stop.is_set():
                return
        print("[TTS] ⚠ Could not play audio. Fix: bash scripts/setup_audio.sh")
