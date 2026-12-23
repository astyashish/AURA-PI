"""
Audio devices — finds microphones/speakers and captures audio.

On the Pi everything goes through PipeWire/PulseAudio (`pactl`, `parec`, `paplay`):
the sound server resamples for us, so Bluetooth headsets (8/16 kHz) and USB mics
(44.1/48 kHz) all arrive as 16 kHz mono without per-device sample-rate handling.

Bluetooth microphones only exist while the headset is in its HFP/HSP "headset"
profile. In the music profile (A2DP) there is no mic at all, so a Bluetooth mic is
identified by its MAC address and switched to the headset profile when opened.
"""

import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time

SAMPLE_RATE = 16000
CHUNK_MS = 100
CHUNK_BYTES = SAMPLE_RATE * 2 * CHUNK_MS // 1000   # 16-bit mono

_MAC = re.compile(r"([0-9A-Fa-f]{2}(?:[_:][0-9A-Fa-f]{2}){5})")


class MicError(RuntimeError):
    """The microphone could not be opened, or stopped delivering audio."""


# ── pactl helpers ────────────────────────────────────────────────────────────

def _run(cmd, timeout=5):
    """Run a command and return stdout, or None if it failed / is missing."""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace",
                           env={**os.environ, "LC_ALL": "C.UTF-8"})
        return r.stdout if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def _mac_of(name):
    m = _MAC.search(name or "")
    return m.group(1).replace(":", "_").upper() if m else None


def _short_list(kind):
    """Names from `pactl list short sinks|sources`."""
    out = _run(["pactl", "list", "short", kind]) or ""
    return [p[1] for p in (l.split("\t") for l in out.splitlines()) if len(p) > 1]


def parse_cards(text):
    """Parse `pactl list cards` and return the Bluetooth cards only."""
    cards = []
    for block in re.split(r"(?m)^Card #", text or ""):
        name = re.search(r"(?m)^\s*Name:\s*(bluez_card\S+)", block)
        if not name:
            continue
        label = re.search(r'device\.description = "([^"]*)"', block)
        active = re.search(r"(?m)^\s*Active Profile:\s*(\S+)", block)
        profiles = []
        for m in re.finditer(
                r"(?m)^\s+([\w.+-]+): .*\(sinks: (\d+), sources: (\d+), "
                r"priority: (\d+)(?:, available: (\w+))?\)", block):
            profiles.append({"name": m[1], "sources": int(m[3]),
                             "priority": int(m[4]), "available": m[5] != "no"})
        cards.append({
            "name": name[1],
            "mac": _mac_of(name[1]),
            "label": label[1] if label else "Bluetooth headset",
            "active": active[1] if active else "",
            "profiles": profiles,
        })
    return cards


def bluetooth_cards():
    return parse_cards(_run(["pactl", "list", "cards"]))


def mic_profiles(card):
    """Profiles of a card that provide a microphone, best first."""
    usable = [p for p in card["profiles"] if p["sources"] > 0 and p["available"]]
    return [p["name"] for p in sorted(usable, key=lambda p: -p["priority"])]


def _bt_source(mac):
    names = [s for s in _short_list("sources")
             if _mac_of(s) == mac and not s.endswith(".monitor")]
    return names[0] if names else None


def _open_bt_source(card):
    """Put a headset into its microphone profile and return the source name."""
    options = mic_profiles(card)
    if not options:
        raise MicError(
            f"{card['label']} is connected for music only (no headset profile). "
            "Run: bash scripts/setup_audio.sh, then reconnect the earbuds.")
    if card["active"] in options:
        options = [card["active"]]
    for profile in options:
        if profile != card["active"]:
            if _run(["pactl", "set-card-profile", card["name"], profile]) is None:
                continue
            print(f"[Audio] {card['label']} → profile {profile} (mic on)")
        for _ in range(20):                      # the source appears asynchronously
            source = _bt_source(card["mac"])
            if source:
                return source
            time.sleep(0.25)
    raise MicError(f"{card['label']} did not expose a microphone.")


# ── public device API ────────────────────────────────────────────────────────

def list_mics():
    """All selectable microphones: [{id, label, bluetooth}]."""
    if not shutil.which("pactl"):
        return _list_sounddevice_mics()
    cards = bluetooth_cards()
    mics = [{"id": "bt:" + c["mac"], "label": "🎧 " + c["label"], "bluetooth": True}
            for c in cards]
    text = _run(["pactl", "list", "sources"]) or ""
    for block in re.split(r"(?m)^Source #", text):
        name = re.search(r"(?m)^\s*Name:\s*(\S+)", block)
        if not name or name[1].endswith(".monitor") or name[1].startswith("bluez"):
            continue
        label = re.search(r"(?m)^\s*Description:\s*(.+)$", block)
        mics.append({"id": name[1], "label": label[1].strip() if label else name[1],
                     "bluetooth": False})
    return mics


def choose_mic(preferred="auto", mics=None):
    """Pick the mic to use: the preferred one, else Bluetooth, USB, first found."""
    mics = list_mics() if mics is None else mics
    for m in mics:
        if m["id"] == preferred:
            return m
    for wanted in (lambda m: m["bluetooth"], lambda m: "usb" in m["id"].lower()):
        for m in mics:
            if wanted(m):
                return m
    return mics[0] if mics else None


def output_sink():
    """The Bluetooth speaker sink if earbuds are connected, else None (default)."""
    return next((s for s in _short_list("sinks") if s.startswith("bluez")), None)


def _list_sounddevice_mics():
    """Development fallback for Windows/macOS."""
    try:
        import sounddevice as sd
        default = sd.default.device[0]
        api = sd.query_devices(default)["hostapi"] if default >= 0 else 0
        mics = [{"id": f"sd:{i}", "label": d["name"], "bluetooth": False}
                for i, d in enumerate(sd.query_devices())
                if d["max_input_channels"] > 0 and d["hostapi"] == api]
        mics.sort(key=lambda m: m["id"] != f"sd:{default}")
        return mics
    except Exception:
        return []


# ── capture ──────────────────────────────────────────────────────────────────

class MicStream:
    """16 kHz mono PCM stream. read() returns 100 ms chunks or raises MicError."""

    def __init__(self, preferred="auto"):
        self._q = queue.Queue(maxsize=600)
        self._proc = None
        self._sd = None
        self._closed = False
        mic = choose_mic(preferred)
        if mic is None:
            raise MicError("No microphone found. Connect your earbuds: "
                           "bash scripts/setup_bluetooth.sh")
        self.mic = mic
        if mic["id"].startswith("sd:"):
            self._open_sounddevice(int(mic["id"][3:]))
        else:
            self._open_pulse(mic)

    def _open_pulse(self, mic):
        source = mic["id"]
        if mic["bluetooth"]:
            card = next((c for c in bluetooth_cards()
                         if "bt:" + c["mac"] == mic["id"]), None)
            if card is None:
                raise MicError("The earbuds disconnected.")
            source = _open_bt_source(card)
            # The sound server remembers a low or muted level from an earlier connection
            _run(["pactl", "set-source-mute", source, "0"])
            _run(["pactl", "set-source-volume", source, "100%"])
        if not shutil.which("parec"):
            raise MicError("parec is missing. Install: sudo apt install pulseaudio-utils")
        self._proc = subprocess.Popen(
            ["parec", f"--device={source}", "--format=s16le", f"--rate={SAMPLE_RATE}",
             "--channels=1", "--latency-msec=60", "--client-name=AURA"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        threading.Thread(target=self._pump, daemon=True, name="mic-reader").start()
        print(f"[Audio] Mic open: {mic['label']} ({source})")

    def _pump(self):
        while True:
            data = self._proc.stdout.read(CHUNK_BYTES)
            if not data:
                break
            self._put(data)
        self._put(None)

    def _open_sounddevice(self, index):
        import sounddevice as sd
        try:
            self._sd = sd.RawInputStream(
                samplerate=SAMPLE_RATE, channels=1, dtype="int16", device=index,
                blocksize=CHUNK_BYTES // 2,
                callback=lambda data, *_: self._put(bytes(data)))
            self._sd.start()
        except Exception as e:
            raise MicError(f"Could not open microphone: {e}") from e

    def _put(self, item):
        while True:
            try:
                return self._q.put_nowait(item)
            except queue.Full:          # nobody is reading: drop the oldest audio
                try:
                    self._q.get_nowait()
                except queue.Empty:
                    pass

    def read(self, timeout=5.0):
        try:
            data = self._q.get(timeout=timeout)
        except queue.Empty:
            raise MicError("The microphone stopped sending audio.") from None
        if data is None:
            raise MicError("The microphone disconnected.")
        return data

    def flush(self):
        """Throw away buffered audio (e.g. what was captured while speaking)."""
        while True:
            try:
                if self._q.get_nowait() is None:
                    self._put(None)
                    return
            except queue.Empty:
                return

    def close(self):
        if self._closed:
            return
        self._closed = True
        if self._proc:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        if self._sd:
            self._sd.stop()
            self._sd.close()


# ── Bluetooth connection ─────────────────────────────────────────────────────

def bluetooth_connect(mac, timeout=20):
    """Connect a paired headset. True if it is connected afterwards."""
    if not sys.platform.startswith("linux") or not shutil.which("bluetoothctl"):
        return False
    info = _run(["bluetoothctl", "info", mac]) or ""
    if "Connected: yes" in info:
        return True
    _run(["bluetoothctl", "connect", mac], timeout=timeout)
    return "Connected: yes" in (_run(["bluetoothctl", "info", mac]) or "")
