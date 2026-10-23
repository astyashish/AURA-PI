"""
Voice Input — 100% offline, local STT.
Engines (priority order):
  1. Vosk (fast, keyword-perfect, wake-word)
  2. faster-whisper tiny (multilingual, conversational turns)

Audio device handling:
  - Tries PulseAudio BT source → PyAudio BT device → ALSA → system default
  - Sets PULSE_SOURCE env var so PyAudio streams from BT mic automatically
  - Auto-switches BT profile to HFP/HSP for microphone access
  - Falls back to 8000 Hz for HFP mics (Bluetooth spec limitation)
  - Never crashes on missing mic — gracefully disables
  - Suppresses all ALSA spam to stderr
  - BT hot-plug monitor: auto-reinits when earbuds connect/disconnect
"""

import os
import sys
import json
import time
import threading
import subprocess
from pathlib import Path
from contextlib import contextmanager

# ── Safe ALSA / PortAudio error suppression ──────────────────────────────────
# Temporarily redirect C-level stderr (fd 2) during PyAudio calls to prevent ALSA
# log spam. This avoids ctypes C-callbacks which cause Segmentation Faults.
@contextmanager
def _suppress_c_stderr():
    """Safely suppress C-level stderr without risky ctypes callbacks."""
    try:
        if sys.platform.startswith("linux"):
            null_fd = os.open(os.devnull, os.O_WRONLY)
            orig_stderr = os.dup(2)
            sys.stderr.flush()
            os.dup2(null_fd, 2)
            os.close(null_fd)
            try:
                yield
            finally:
                os.dup2(orig_stderr, 2)
                os.close(orig_stderr)
        else:
            yield
    except Exception:
        yield


# ── Bluetooth source / profile helpers ───────────────────────────────────────

def _find_bt_source() -> str | None:
    """
    Return the PulseAudio/PipeWire *source* (input) name for any connected
    Bluetooth device. Prefers HFP/HSP (has mic) over A2DP (output only).
    """
    try:
        r = subprocess.run(
            ["pactl", "list", "sources", "short"],
            capture_output=True, text=True, timeout=5
        )
        lines = r.stdout.splitlines()
        # Prefer HFP/HSP source (has microphone)
        for kw in ["hfp", "hsp", "headset", "handsfree"]:
            for line in lines:
                if kw in line.lower() and "monitor" not in line.lower():
                    parts = line.split("\t")
                    if len(parts) >= 2:
                        return parts[1].strip()
        # Fall back to any bluez/bluetooth source
        for kw in ["bluez", "bluetooth"]:
            for line in lines:
                if kw in line.lower() and "monitor" not in line.lower():
                    parts = line.split("\t")
                    if len(parts) >= 2:
                        return parts[1].strip()
    except Exception:
        pass
    return None


def _find_bt_card() -> str | None:
    """Return the bluez PulseAudio card name (e.g. bluez_card.AA_BB_CC_DD_EE_FF)."""
    try:
        r = subprocess.run(
            ["pactl", "list", "cards", "short"],
            capture_output=True, text=True, timeout=5
        )
        for line in r.stdout.splitlines():
            if "bluez" in line.lower():
                parts = line.split("\t")
                if len(parts) >= 2:
                    return parts[1].strip()
    except Exception:
        pass
    return None


def _switch_bt_to_hfp(card: str) -> bool:
    """
    Switch BT card to HFP (headset-head-unit) profile so the mic is accessible.
    HFP gives bidirectional audio (speaker + mic) at 8 kHz / 16 kHz (mSBC).
    Returns True on success.
    """
    profiles = [
        "headset-head-unit",          # HFP (PipeWire naming)
        "headset_head_unit",
        "hfp_hf_headset_head_unit",
        "headset-head-unit-cvsd",
        "hsp_hs",
        "hsp",
    ]
    for profile in profiles:
        try:
            r = subprocess.run(
                ["pactl", "set-card-profile", card, profile],
                capture_output=True, text=True, timeout=5
            )
            if r.returncode == 0:
                print(f"[Voice] BT profile switched → {profile}")
                time.sleep(1.0)   # give PipeWire time to expose the new source
                return True
        except Exception:
            continue
    return False


def _set_default_source(source: str) -> bool:
    """Set PulseAudio/PipeWire default input source."""
    try:
        subprocess.run(
            ["pactl", "set-default-source", source],
            timeout=3, check=True, capture_output=True
        )
        return True
    except Exception:
        return False


def _probe_bt_sample_rate(source: str) -> int:
    """
    Return the sample rate advertised by the BT source.
    HFP = 8000 or 16000; A2DP = 44100/48000 (no mic).
    """
    try:
        r = subprocess.run(
            ["pactl", "list", "sources"],
            capture_output=True, text=True, timeout=5
        )
        in_source = False
        for line in r.stdout.splitlines():
            if source in line:
                in_source = True
            if in_source and "Sample Specification" in line:
                for part in line.split():
                    if part.endswith("Hz"):
                        try:
                            return int(part[:-2])
                        except ValueError:
                            pass
    except Exception:
        pass
    return 16000


# ── Device probe helpers ──────────────────────────────────────────────────────

def _list_input_devices(pa):
    """Return list of (index, name, sample_rate) for all input devices."""
    devices = []
    try:
        count = pa.get_device_count()
    except Exception:
        return devices

    for i in range(count):
        try:
            info = pa.get_device_info_by_index(i)
            if info.get("maxInputChannels", 0) > 0:
                devices.append({
                    "index": i,
                    "name": str(info.get("name", "")),
                    "channels": int(info.get("maxInputChannels", 1)),
                    "sample_rate": int(info.get("defaultSampleRate", 16000)),
                })
        except Exception:
            continue
    return devices


def _pick_best_input_device(pa):
    """
    Return (device_index_or_None, chosen_name, sample_rate).
    Prefers Bluetooth HFP mic → USB mic → system default.
    Returns (None, 'default', 16000) to let PyAudio use the system default.
    """
    bt_kw  = ["bluetooth", "bluez", "a2dp", "hsp", "hfp", "headset",
               "earbuds", "airpod", "headphones", "handsfree"]
    usb_kw = ["usb", "webcam", "c920", "c925", "c922", "logitech", "jabra",
               "rode", "blue", "snowball"]

    devs = _list_input_devices(pa)
    if not devs:
        return None, "none", 16000

    bt_dev  = next((d for d in devs if any(k in d["name"].lower() for k in bt_kw)), None)
    usb_dev = next((d for d in devs if any(k in d["name"].lower() for k in usb_kw)), None)

    try:
        default_info = pa.get_default_input_device_info()
        default_idx  = int(default_info["index"])
        default_name = str(default_info.get("name", "default"))
        default_rate = int(default_info.get("defaultSampleRate", 16000))
    except Exception:
        default_idx  = None
        default_name = "none"
        default_rate = 16000

    chosen = bt_dev or usb_dev
    if chosen:
        return chosen["index"], chosen["name"], chosen["sample_rate"]
    if default_idx is not None:
        return default_idx, default_name, default_rate
    if devs:
        return devs[0]["index"], devs[0]["name"], devs[0]["sample_rate"]
    return None, "none", 16000


def _can_open_stream(pa, device_index, sample_rate=16000):
    """Return True if we can actually open a recording stream on this device."""
    try:
        import pyaudio
    except Exception:
        return False

    kwargs = dict(
        format=pyaudio.paInt16,
        channels=1,
        rate=sample_rate,
        input=True,
        frames_per_buffer=4096,
    )
    if device_index is not None:
        kwargs["input_device_index"] = device_index

    for attempt_kwargs in [kwargs,
                            {k: v for k, v in kwargs.items() if k != "input_device_index"}]:
        try:
            stream = pa.open(**attempt_kwargs)
            stream.close()
            return True
        except Exception:
            continue
    return False


_PROBE_CODE = r'''
import json, sys, os, time
sys.path.insert(0, os.getcwd())
from core.voice_input import (
    _pick_best_input_device, _can_open_stream, _list_input_devices,
    _suppress_c_stderr, _find_bt_source, _switch_bt_to_hfp, _find_bt_card,
    _set_default_source, _probe_bt_sample_rate
)
import pyaudio

# Step 1: Try to activate BT HFP profile so the mic is available
bt_source = _find_bt_source()
if not bt_source:
    card = _find_bt_card()
    if card:
        _switch_bt_to_hfp(card)
        time.sleep(1.5)
        bt_source = _find_bt_source()

# Step 2: If BT source found, set it as default and probe via PyAudio
if bt_source:
    _set_default_source(bt_source)
    sr = _probe_bt_sample_rate(bt_source)
    os.environ["PULSE_SOURCE"] = bt_source
    with _suppress_c_stderr():
        pa = pyaudio.PyAudio()
    try:
        idx, name, _ = _pick_best_input_device(pa)
        for rate in sorted({sr, 16000, 8000}, reverse=True):
            if _can_open_stream(pa, idx, rate):
                print(json.dumps({"ok": True, "index": -1 if idx is None else idx,
                                  "name": name, "rate": rate, "bt_source": bt_source}))
                raise SystemExit(0)
    finally:
        try:
            pa.terminate()
        except Exception:
            pass

# Step 3: Standard probe (no BT or BT probe failed)
req_rate = int(sys.argv[1]) if len(sys.argv) > 1 else 16000
with _suppress_c_stderr():
    pa = pyaudio.PyAudio()
try:
    idx, name, dev_rate = _pick_best_input_device(pa)
    for try_rate in sorted({req_rate, dev_rate, 16000, 8000}, reverse=True):
        if _can_open_stream(pa, idx, try_rate):
            print(json.dumps({"ok": True, "index": -1 if idx is None else idx,
                              "name": name, "rate": try_rate, "bt_source": None}))
            raise SystemExit(0)
    for d in _list_input_devices(pa):
        for try_rate in [d["sample_rate"], 16000, 8000]:
            if _can_open_stream(pa, d["index"], try_rate):
                print(json.dumps({"ok": True, "index": d["index"],
                                  "name": d["name"], "rate": try_rate, "bt_source": None}))
                raise SystemExit(0)
    print(json.dumps({"ok": False, "index": -1, "name": "none",
                      "rate": req_rate, "bt_source": None}))
finally:
    try:
        pa.terminate()
    except Exception:
        pass
'''


def _probe_audio_subprocess(sample_rate):
    """Run the PyAudio probe in a child process. Returns dict or None on crash."""
    import subprocess
    try:
        r = subprocess.run(
            [sys.executable, "-c", _PROBE_CODE, str(sample_rate)],
            capture_output=True, text=True, timeout=25,
            cwd=str(Path(__file__).resolve().parent.parent),
        )
        if r.returncode != 0:
            return None
        lines = [l for l in r.stdout.splitlines() if l.strip().startswith("{")]
        return json.loads(lines[-1]) if lines else None
    except Exception:
        return None


# ── Main class ───────────────────────────────────────────────────────────────

# ── BT hot-plug monitor ───────────────────────────────────────────────────────

class _BTMonitor:
    """Background thread that watches for BT source appearing/disappearing."""
    def __init__(self, on_change):
        self._on_change  = on_change
        self._last_source = None
        self._running     = False
        self._thread      = None

    def start(self):
        self._running = True
        self._thread  = threading.Thread(
            target=self._loop, daemon=True, name="bt-monitor"
        )
        self._thread.start()

    def stop(self):
        self._running = False

    def _loop(self):
        while self._running:
            try:
                source = _find_bt_source()
                if source != self._last_source:
                    self._last_source = source
                    if source:
                        print(f"[Voice] BT mic connected: {source}")
                    else:
                        print("[Voice] BT mic disconnected")
                    try:
                        self._on_change(source)
                    except Exception as e:
                        print(f"[Voice] BT monitor callback error: {e}")
            except Exception:
                pass
            time.sleep(5)


# ── Main class ────────────────────────────────────────────────────────────────

class VoiceInput:
    def __init__(
        self,
        model_path="models/vosk-model-small-en-us-0.15",
        sample_rate=16000,
    ):
        self.model_path      = model_path
        self.sample_rate     = sample_rate   # may be overridden by BT probe
        self.enabled         = False         # Vosk ready
        self.whisper_enabled = False         # Whisper ready
        self.last_language   = "en"

        self._vosk          = None
        self._model         = None
        self._pa_lib        = None           # pyaudio module
        self._dev_idx       = None           # chosen input device index
        self._dev_name      = "none"
        self._bt_source     = None           # PulseAudio BT source name
        self._whisper_model = None

        self._setup_vosk()
        self._setup_whisper()

        # BT hot-plug monitor
        self._bt_monitor = _BTMonitor(self._on_bt_change)
        self._bt_monitor.start()

    # ── BT hot-plug ──────────────────────────────────────────────────────────

    def _on_bt_change(self, new_source: str | None):
        """Called by _BTMonitor when BT source appears or disappears."""
        if new_source and not self.enabled:
            print("[Voice] BT mic appeared — reinitialising voice input...")
            self._setup_vosk()
        elif new_source and self.enabled:
            probe = _probe_audio_subprocess(self.sample_rate)
            if probe and probe.get("ok"):
                idx = probe.get("index")
                self._dev_idx   = None if idx in (None, -1) else int(idx)
                self._dev_name  = probe.get("name", "default")
                self._bt_source = probe.get("bt_source")
                rate            = probe.get("rate", 16000)
                if rate and rate != self.sample_rate:
                    self.sample_rate = rate
                    print(f"[Voice] Sample rate updated → {rate} Hz")
                if self._bt_source:
                    _set_default_source(self._bt_source)
                    os.environ["PULSE_SOURCE"] = self._bt_source

    # ── Setup ────────────────────────────────────────────────────────────────

    def _setup_vosk(self):
        # Import PyAudio
        try:
            import pyaudio
            self._pa_lib = pyaudio
        except ImportError:
            print("[Voice] PyAudio not installed.")
            print("[Voice] Fix: sudo apt-get install portaudio19-dev && pip install pyaudio")
            return

        # ── Step 1: Ensure BT card is on HFP (mic-capable) profile ──────────
        card = _find_bt_card()
        if card:
            bt_source_before = _find_bt_source()
            if not bt_source_before:
                print(f"[Voice] BT card found: {card}  — switching to HFP for mic access...")
                _switch_bt_to_hfp(card)

        # Probe audio devices in a SUBPROCESS: PortAudio can segfault on some
        # Pi setups, and a crash there must not take down the whole app.
        probe = _probe_audio_subprocess(self.sample_rate)
        if probe is None:
            print("[Voice] Audio probe crashed or failed — voice input disabled.")
            print("[Voice] Fix: bash scripts/fix_all.sh  (then reboot)")
            print("[Voice] Text commands via web UI still work.")
            return
        if probe.get("index", -1) == -1 and not probe.get("ok"):
            print("[Voice] No working microphone found.")
            print("[Voice] → Connect a USB mic or pair Bluetooth earbuds.")
            print("[Voice] → Run: bash scripts/setup_bluetooth.sh")
            print("[Voice] → Text commands via web UI still work.")
            return
        dev_idx = probe.get("index")
        self._dev_idx   = None if dev_idx in (None, -1) else int(dev_idx)
        self._dev_name  = probe.get("name", "default")
        self._bt_source = probe.get("bt_source")

        # Update sample rate to whatever the BT mic actually supports
        probed_rate = probe.get("rate", self.sample_rate)
        if probed_rate and probed_rate != self.sample_rate:
            print(f"[Voice] BT mic sample rate: {probed_rate} Hz (adjusted from {self.sample_rate})")
            self.sample_rate = probed_rate

        # Set PULSE_SOURCE so PyAudio streams from the BT mic
        if self._bt_source:
            _set_default_source(self._bt_source)
            os.environ["PULSE_SOURCE"] = self._bt_source
            print(f"[Voice] BT mic source: {self._bt_source}")

        # ── Step 3: Load Vosk model ───────────────────────────────────────────
        try:
            import vosk
            if not Path(self.model_path).exists():
                print(f"[Voice] Vosk model missing: {self.model_path}")
                print("[Voice] Run: bash setup.sh   (it downloads the model)")
                return
            vosk.SetLogLevel(-1)           # suppress Vosk log spam
            self._vosk  = vosk
            self._model = vosk.Model(self.model_path)
            self.enabled = True
            print(f"[Voice] ✓ Vosk STT ready  |  mic: {self._dev_name} "
                  f"(idx={self._dev_idx}, {self.sample_rate} Hz)")
        except ImportError:
            print("[Voice] Vosk not installed: pip install vosk")
        except Exception as e:
            print(f"[Voice] Vosk init error: {e}")

    def _setup_whisper(self):
        try:
            import faster_whisper
            self.whisper_enabled = True
            print("[Voice] ✓ Whisper STT available (lazy loaded)")
        except ImportError:
            print("[Voice] faster-whisper not installed — English-only mode")
        except Exception as e:
            print(f"[Voice] Whisper check: {e}")

    # ── Stream helpers ───────────────────────────────────────────────────────

    def _open_stream(self):
        """
        Open a PyAudio input stream with BT PULSE_SOURCE env routing.
        Returns (pa_instance, stream) or (None, None).
        Never raises — always returns safely.
        """
        # Ensure PULSE_SOURCE is set so PyAudio captures from BT mic
        if self._bt_source:
            os.environ["PULSE_SOURCE"] = self._bt_source

        try:
            with _suppress_c_stderr():
                pa = self._pa_lib.PyAudio()
        except Exception:
            return None, None

        kwargs = dict(
            format=self._pa_lib.paInt16,
            channels=1,
            rate=self.sample_rate,
            input=True,
            frames_per_buffer=4096,
        )
        if self._dev_idx is not None:
            kwargs["input_device_index"] = self._dev_idx

        # Build fallback attempts:
        # 1. Specified device + current rate
        # 2. System default + current rate
        # 3. Specified device + 8kHz (HFP fallback)
        # 4. System default + 8kHz
        attempts = [kwargs]
        if self._dev_idx is not None:
            attempts.append({k: v for k, v in kwargs.items() if k != "input_device_index"})
        if self.sample_rate != 8000:
            fb8 = dict(kwargs); fb8["rate"] = 8000
            attempts.append(fb8)
            if self._dev_idx is not None:
                attempts.append({k: v for k, v in fb8.items() if k != "input_device_index"})

        for attempt_kwargs in attempts:
            try:
                stream = pa.open(**attempt_kwargs)
                return pa, stream
            except Exception:
                continue

        pa.terminate()
        return None, None

    # ── Public API ───────────────────────────────────────────────────────────

    def listen_once(self, timeout=10, use_whisper=False) -> str:
        """
        Listen until speech detected or timeout.
        Returns transcribed text string (may be empty on silence/error).
        """
        if not self.enabled:
            return ""

        pa, stream = self._open_stream()
        if stream is None:
            print("[Voice] ⚠ Could not open mic stream — retrying BT profile...")
            self._on_bt_change(_find_bt_source())
            return ""

        rec = self._vosk.KaldiRecognizer(self._model, self.sample_rate)
        stream.start_stream()
        print("[Voice] 🎤 Listening...")

        result_text  = ""
        silence_frames = 0
        max_silence  = int(timeout * self.sample_rate / 4096)
        audio_buf    = bytearray()

        try:
            while silence_frames < max_silence:
                try:
                    data = stream.read(4096, exception_on_overflow=False)
                except OSError:
                    break
                audio_buf.extend(data)

                if rec.AcceptWaveform(data):
                    if use_whisper and self.whisper_enabled:
                        break                          # hand off to Whisper
                    result = json.loads(rec.Result())
                    text   = result.get("text", "").strip()
                    if text:
                        result_text = text
                        break
                    silence_frames += 1
                else:
                    partial = json.loads(rec.PartialResult()).get("partial", "")
                    silence_frames = 0 if partial else silence_frames + 1

        finally:
            try:
                stream.stop_stream()
                stream.close()
            except Exception:
                pass
            pa.terminate()

        # Whisper pass
        if use_whisper and self.whisper_enabled and len(audio_buf) > 2048:
            try:
                if self._whisper_model is None:
                    from faster_whisper import WhisperModel
                    print("[Voice] Loading Whisper model (tiny, int8)...")
                    self._whisper_model = WhisperModel(
                        "tiny", device="cpu", compute_type="int8",
                        download_root="models/whisper"
                    )
                import numpy as np
                print("[Voice] Transcribing with Whisper...")
                audio_np = (
                    np.frombuffer(audio_buf, dtype=np.int16).astype(np.float32) / 32768.0
                )
                segs, info = self._whisper_model.transcribe(audio_np, beam_size=1)
                result_text = " ".join(s.text for s in segs).strip()
                self.last_language = info.language
                print(f"[Voice] Whisper → lang={info.language}  '{result_text}'")
            except Exception as e:
                print(f"[Voice] Whisper error: {e}")

        if result_text:
            print(f"[Voice] Heard: '{result_text}'")
        return result_text

    def wait_for_wake_word(self, wake_word="aura"):
        """
        Block until the wake word is detected (or mic not available → sleep 2s).
        Safe to call in a loop indefinitely.
        """
        if not self.enabled:
            time.sleep(2)
            return

        pa, stream = self._open_stream()
        if stream is None:
            print("[Voice] Mic unavailable — retrying in 10s")
            time.sleep(10)
            return

        rec = self._vosk.KaldiRecognizer(self._model, self.sample_rate)
        stream.start_stream()
        print(f"[Voice] 👂 Waiting for wake word: '{wake_word}'")

        try:
            while True:
                try:
                    data = stream.read(4096, exception_on_overflow=False)
                except OSError:
                    break
                if rec.AcceptWaveform(data):
                    text = json.loads(rec.Result()).get("text", "").lower()
                    if wake_word.lower() in text:
                        print(f"[Voice] ✓ Wake word detected!")
                        break
        finally:
            try:
                stream.stop_stream()
                stream.close()
            except Exception:
                pass
            pa.terminate()

    def detect_wake_word(self, wake_word="aura", callback=None):
        """Start wake-word detection loop in a background daemon thread."""
        def _loop():
            while True:
                self.wait_for_wake_word(wake_word)
                if callback:
                    try:
                        callback()
                    except Exception as e:
                        print(f"[Voice] Wake callback error: {e}")

        t = threading.Thread(target=_loop, daemon=True, name="wake-word")
        t.start()
        print(f"[Voice] Wake word listener active — say '{wake_word}'")
        return t

    def list_devices(self):
        """Return list of available audio input devices (for diagnostics)."""
        if not self._pa_lib:
            return []
        try:
            with _suppress_c_stderr():
                pa = self._pa_lib.PyAudio()
            try:
                return _list_input_devices(pa)
            finally:
                pa.terminate()
        except Exception:
            return []

    def list_audio_devices(self):
        """Alias for list_devices() — backward compatible with diagnose.py."""
        return self.list_devices()

    def get_bt_status(self) -> dict:
        """Return current Bluetooth audio status dict (for diagnostics/web UI)."""
        card   = _find_bt_card()
        source = _find_bt_source()
        return {
            "bt_card":     card,
            "bt_source":   source,
            "dev_name":    self._dev_name,
            "dev_idx":     self._dev_idx,
            "sample_rate": self.sample_rate,
            "enabled":     self.enabled,
        }

    def force_bt_reconnect(self):
        """
        Manually trigger BT HFP profile switch and re-probe audio.
        Call this if mic stops working after BT reconnects.
        """
        print("[Voice] Forcing BT reconnect and re-probe...")
        card = _find_bt_card()
        if card:
            _switch_bt_to_hfp(card)
        self.enabled = False
        self._setup_vosk()
