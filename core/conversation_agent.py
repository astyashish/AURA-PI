"""
Voice Agent — owns the microphone and runs spoken conversations.

One thread, one microphone, one state:

    idle ──wake word / mic button──▶ listening ──long pause──▶ transcribing
      ▲                                                             │
      └──────────── speaking ◀──────── thinking ◀───────────────────┘

The dashboard follows along through the emit(event, data) callback.
"""

import threading
import time
from pathlib import Path

from core.audio_devices import MicError, MicStream, bluetooth_connect, choose_mic, list_mics
from core.wake_word import WakeWord

SLEEP_PHRASES = {"goodbye", "good bye", "bye", "bye bye", "stop listening", "go to sleep",
                 "stop", "cancel", "never mind", "nevermind", "thats all"}


class VoiceAgent:
    def __init__(self, stt, tts, assistant, gpio, config=None, emit=None,
                 open_stream=MicStream, bt_mac_file=".bt_device_mac"):
        c = config or {}
        self.stt = stt
        self.tts = tts
        self.assistant = assistant
        self.gpio = gpio
        self.wake = WakeWord(c.get("wake_word", "aura"), c.get("wake_aliases"))
        self.wake_enabled = bool(c.get("wake_word_enabled", True))
        self.mic = c.get("mic", "auto")
        self.follow_up_seconds = float(c.get("follow_up_seconds", 6))
        self.state = "idle"
        self.error = ""
        self._emit = emit or (lambda event, data: None)
        self._open_stream = open_stream
        self._stream = None
        self._bt_mac_file = Path(bt_mac_file)
        self._request = None            # pending button press
        self._lock = threading.Lock()
        self._poke = threading.Event()  # wakes the idle loop
        self._finish = threading.Event()
        self._cancel = threading.Event()
        self._reopen = threading.Event()
        self._running = False

    # ── control (called from the web server) ─────────────────────────────────

    def start(self):
        self._running = True
        self.stt.on_ready = self.publish        # the speech model loads in the background
        threading.Thread(target=self._loop, daemon=True, name="voice-agent").start()
        threading.Thread(target=self._keep_bluetooth, daemon=True, name="bt-connect").start()

    def shutdown(self):
        self._running = False
        self.cancel()

    def listen_now(self, continuous=False, speak=True):
        """Mic button pressed."""
        if not self.stt.enabled:
            return self._fail("Speech model missing. Run: bash models/download_models.sh")
        if self.state in ("listening", "transcribing", "thinking"):
            return
        self.tts.stop()                 # pressing the button interrupts speech
        with self._lock:
            self._request = {"continuous": continuous, "speak": speak}
        self._poke.set()

    def finish(self):
        """Mic button pressed again: answer now, don't wait for the pause."""
        self._finish.set()

    def cancel(self):
        """Stop everything and go back to idle."""
        with self._lock:
            self._request = None
        self._cancel.set()
        self.tts.stop()
        self._poke.set()

    def set_wake_enabled(self, on):
        self.wake_enabled = bool(on)
        self._poke.set()
        self.publish()

    def set_mic(self, mic_id):
        self.mic = mic_id
        self.error = ""
        self._reopen.set()
        self._poke.set()
        self.publish()

    def status(self):
        mics = list_mics()
        active = choose_mic(self.mic, mics)
        return {"state": self.state, "error": self.error, "enabled": self.stt.enabled,
                "warning": getattr(self.stt, "warning", ""),
                "stt": self.stt.engine, "tts": self.tts.engine or "none",
                "wake_word": self.wake.word, "wake_enabled": self.wake_enabled,
                "mics": mics, "mic": self.mic,
                "active_mic": active["label"] if active else ""}

    def publish(self):
        self._emit("voice_status", self.status())

    # ── state ────────────────────────────────────────────────────────────────

    def _set_state(self, state):
        if state == self.state:
            return
        self.state = state
        self._emit("voice_state", {"state": state})
        self.gpio.set_status_led("thinking", state in ("transcribing", "thinking"))
        self.gpio.set_status_led("speaking", state == "speaking")

    def _fail(self, message):
        if message != self.error:
            print(f"[Voice] {message}")
        self.error = message
        self._emit("voice_error", {"message": message})

    # ── main loop ────────────────────────────────────────────────────────────

    def _loop(self):
        while self._running:
            with self._lock:
                request, self._request = self._request, None
            try:
                if request:
                    self._get_stream().flush()
                    self._converse(**request)
                elif self.wake_enabled and self.stt.enabled:
                    self._wait_for_wake()
                else:
                    self._close_stream()    # lets the earbuds rest
                    self._wait_poke(60)
            except MicError as e:
                self._close_stream()
                self._set_state("idle")
                if request or str(e) != self.error:
                    self._fail(str(e))
                self._wait_poke(5)
            except Exception as e:
                self._close_stream()
                self._set_state("idle")
                self._fail(f"Voice error: {e}")
                self._wait_poke(3)
        self._close_stream()

    def _wait_poke(self, seconds):
        self._poke.wait(seconds)
        self._poke.clear()

    def _get_stream(self):
        if self._reopen.is_set():
            self._reopen.clear()
            self._close_stream()
        if self._stream is None:
            self._stream = self._open_stream(self.mic)
            self.error = ""
            self.publish()
        return self._stream

    def _close_stream(self):
        if self._stream:
            self._stream.close()
            self._stream = None

    def _wait_for_wake(self):
        stream = self._get_stream()
        self._poke.clear()
        heard = self.stt.wait_for_wake(
            stream, self.wake,
            interrupted=lambda: (self._request is not None or self._reopen.is_set()
                                 or not self.wake_enabled or not self._running),
            muted=lambda: self.tts.speaking)
        if heard is not None:
            print("[Voice] Wake word heard")
            self.tts.chime()
            self._converse(preroll=heard, follow_up=True)

    # ── conversation ─────────────────────────────────────────────────────────

    def _converse(self, continuous=False, speak=True, preroll=b"", follow_up=False):
        self._cancel.clear()
        first = True
        try:
            while not self._cancel.is_set() and self._request is None:
                text = self._hear(preroll, None if first else self.follow_up_seconds)
                if self._cancel.is_set():
                    return
                if not text:
                    if first:
                        self._emit("voice_nothing", {})
                    return
                if self._is_sleep(text):
                    self._emit("voice_final", {"text": text})
                    self._emit("response_complete",
                               {"text": "Okay.", "spoken": "Okay.", "actions": []})
                    if speak:
                        self._say("Okay.")
                    return
                self._respond(text, speak)
                first, preroll = False, b""
                if not (continuous or follow_up):
                    return
                self._get_stream().flush()      # drop our own voice
        finally:
            self._emit("thinking", {"state": False})
            self._set_state("idle")

    def _hear(self, preroll, no_speech_timeout):
        self._finish.clear()
        stream = self._get_stream()
        self._set_state("listening")
        last = [0.0]

        def level(v):
            if time.monotonic() - last[0] > 0.15:
                last[0] = time.monotonic()
                self._emit("voice_level", {"level": round(v, 3)})

        return self.stt.listen(
            stream, preroll=preroll, wake=self.wake, no_speech_timeout=no_speech_timeout,
            on_partial=lambda t: self._emit("voice_partial", {"text": t}),
            on_level=level, finish=self._finish.is_set, cancelled=self._cancel.is_set,
            on_transcribing=lambda: self._set_state("transcribing"))

    @staticmethod
    def _is_sleep(text):
        t = "".join(ch for ch in text.lower() if ch.isalnum() or ch == " ")
        return " ".join(t.split()) in SLEEP_PHRASES

    def _respond(self, text, speak):
        print(f"[Voice] You: {text}")
        self._emit("voice_final", {"text": text})
        self._set_state("thinking")
        self._emit("thinking", {"state": True})
        result = self.assistant.handle(
            text, on_token=lambda t: self._emit("token", {"token": t}),
            cancelled=self._cancel.is_set)
        self._emit("thinking", {"state": False})
        if self._cancel.is_set():
            self._emit("response_complete", {"text": "(cancelled)", "spoken": "", "actions": []})
            return
        print(f"[Voice] Aura: {result['spoken']}")
        if result.get("frame"):
            self._emit("camera_frame", {"frame": result["frame"], "caption": result["spoken"][:100]})
        self._emit("response_complete", {
            "text": result["text"], "spoken": result["spoken"], "actions": result["actions"]})
        if speak:
            self._say(result["spoken"])

    def _say(self, text):
        self._set_state("speaking")
        self.tts.speak(text)

    # ── earbuds ──────────────────────────────────────────────────────────────

    def _keep_bluetooth(self):
        """Reconnect the paired earbuds whenever they are switched on again."""
        while self._running:
            try:
                if self._bt_mac_file.exists():
                    mac = self._bt_mac_file.read_text().strip()
                    before = any(m["bluetooth"] for m in list_mics())
                    if mac and not before and bluetooth_connect(mac):
                        time.sleep(3)
                        if any(m["bluetooth"] for m in list_mics()):
                            print("[Voice] Earbuds connected")
                            self.error = ""
                            self._reopen.set()
                            self._poke.set()
                            self.publish()
            except Exception as e:
                print(f"[Voice] Bluetooth check failed: {e}")
            time.sleep(20)
