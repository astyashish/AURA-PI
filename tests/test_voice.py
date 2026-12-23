import json
import threading
import time

import numpy as np
import pytest

from core import audio_devices as ad
from core.conversation_agent import VoiceAgent
from core.voice_input import LiveText, VoiceInput
from core.voice_output import clean_for_speech, split_sentences
from core.wake_word import WakeWord

CARDS = """Card #45
\tName: alsa_card.platform-hdmi
\tProfiles:
\t\toutput:hdmi: HDMI (sinks: 1, sources: 0, priority: 100, available: yes)
\tActive Profile: output:hdmi
Card #60
\tName: bluez_card.AA_BB_CC_DD_EE_FF
\tProperties:
\t\tdevice.description = "My Buds"
\tProfiles:
\t\toff: Off (sinks: 0, sources: 0, priority: 0, available: yes)
\t\ta2dp-sink: High Fidelity Playback (A2DP Sink, codec AAC) (sinks: 1, sources: 0, priority: 134, available: yes)
\t\theadset-head-unit-cvsd: Headset Head Unit (HSP/HFP, codec CVSD) (sinks: 1, sources: 1, priority: 5, available: yes)
\t\theadset-head-unit: Headset Head Unit (HSP/HFP, codec mSBC) (sinks: 1, sources: 1, priority: 6, available: yes)
\tActive Profile: a2dp-sink
"""


def test_earbuds_in_music_mode_are_switched_to_mic_mode(monkeypatch):
    calls = []

    def run(cmd, timeout=5):
        calls.append(cmd)
        if cmd[1] == "set-card-profile":
            return ""
        if cmd[1:] == ["list", "short", "sources"]:
            return "1\tbluez_output.AA_BB_CC_DD_EE_FF.1.monitor\tx\n2\tbluez_input.AA:BB:CC:DD:EE:FF\tx\n"
        return ""
    monkeypatch.setattr(ad, "_run", run)
    [card] = ad.parse_cards(CARDS)
    assert card["label"] == "My Buds" and card["mac"] == "AA_BB_CC_DD_EE_FF"
    assert ad._open_bt_source(card) == "bluez_input.AA:BB:CC:DD:EE:FF"
    assert calls[0][-1] == "headset-head-unit"       # best mic codec first


def test_mic_choice():
    buds = {"id": "bt:X", "bluetooth": True}
    usb = {"id": "alsa_input.usb-cam", "bluetooth": False}
    other = {"id": "alsa_input.pci", "bluetooth": False}
    assert ad.choose_mic("auto", [other, usb, buds]) is buds
    assert ad.choose_mic("auto", [other, usb]) is usb
    assert ad.choose_mic(other["id"], [buds, other]) is other
    assert ad.choose_mic("bt:gone", [other]) is other
    assert ad.choose_mic("auto", []) is None


def test_wake_word():
    w = WakeWord("aura")
    assert w.heard_in("hey ora turn on") and not w.heard_in("restaurant laura")
    assert w.strip("Hey, Aura, turn on the light.") == "turn on the light."
    assert w.strip("what does aura mean") == "what does aura mean"
    assert w.after("so anyway aura lights off") == "lights off"
    assert w.after("horror turn on the light") == "turn on the light"
    assert w.after("4. Or a, Turn on the light") == "Turn on the light"
    assert w.after("hey horror") == ""
    assert w.after("All right, turn on the light") == "turn on the light"


def test_speech_text_cleanup():
    assert clean_for_speech("**Hi** 💡 see https://x.y `now`") == "Hi see now"
    assert split_sentences("One. Two!\n\n- Three") == ["One.", "Two!", "- Three"]


# ── end of speech ────────────────────────────────────────────────────────────

LOUD = (np.sin(np.arange(1600) / 5) * 6000).astype(np.int16).tobytes()
QUIET = b"\0" * 3200


class CountingEngine:
    """"Hears" one word per loud chunk."""
    name, accurate = "fake", True

    def __init__(self):
        self.calls = 0

    def transcribe(self, samples, hint=""):
        self.calls += 1
        loud = sum(bool(np.abs(samples[i:i + 1600]).max() > .1) for i in range(0, len(samples), 1600))
        return " ".join(f"w{i}" for i in range(loud))


class Tape:
    def __init__(self, chunks):
        self.chunks, self.used = list(chunks), 0

    def read(self):
        self.used += 1
        return self.chunks[self.used - 1] if self.used <= len(self.chunks) else QUIET

    def flush(self):
        pass

    def close(self):
        pass


@pytest.fixture
def stt(monkeypatch):
    s = VoiceInput({"vosk_model": "missing", "stt_engine": "none", "vad_model": "missing",
                    "silence_seconds": 2, "listen_timeout": 5})
    s.wait_ready(5)
    s._engine = CountingEngine()
    return s


def test_short_pause_continues_long_pause_ends(stt):
    tape = Tape([QUIET] * 10 + [LOUD] * 3 + [QUIET] * 15 + [LOUD] * 2)
    assert stt.listen(tape) == "w0 w1 w2 w3 w4"      # 1.5 s pause did not cut it off
    assert tape.used == pytest.approx(10 + 3 + 15 + 2 + 20, abs=1)


def test_silence_times_out(stt):
    tape = Tape([])
    assert stt.listen(tape) == "" and tape.used == pytest.approx(50, abs=1)
    assert stt._engine.calls == 0


def test_finish_and_cancel(stt):
    tape = Tape([LOUD] * 5)
    assert stt.listen(tape, finish=lambda: tape.used >= 5) == "w0 w1 w2 w3 w4"
    assert stt.listen(Tape([LOUD] * 5), cancelled=lambda: True) == ""


def test_live_text_is_from_the_accurate_engine_and_final_is_complete(stt):
    class Slow(Tape):
        def read(self):
            time.sleep(0.005)
            return super().read()
    shown = []
    assert stt.listen(Slow([LOUD] * 8), on_partial=shown.append) == " ".join(f"w{i}" for i in range(8))
    assert shown and all("w0 w1 w2 w3 w4 w5 w6 w7".startswith(t) for t in shown)


def test_final_text_never_misses_the_end_when_live_text_is_slow():
    """A live pass that started before the last word must not be used as the result."""
    release = threading.Event()
    seen = []

    def transcribe(pcm):
        seen.append(len(pcm))
        release.wait(2)
        return f"{len(pcm)} bytes"
    live = LiveText(transcribe, lambda t: None)
    assert live.update(b"12") and not live.update(b"1234")
    release.set()
    assert live.final(b"123456", speech_end=5) == "6 bytes" and seen == [2, 6]


def test_wake_word_alone_waits_for_the_command(stt):
    texts = iter(["Aura.", "turn on the light"])
    stt._transcribe = lambda pcm: next(texts)
    stt._engine = None                               # no live passes, just final ones
    tape = Tape([QUIET] * 30 + [LOUD] * 5)
    assert stt.listen(tape, preroll=LOUD * 5, wake=WakeWord("aura")) == "turn on the light"


def test_warns_when_only_the_basic_engine_is_there(stt):
    assert stt.warning == ""
    stt._engine.accurate = False
    assert "download_models" in stt.warning


# ── agent ────────────────────────────────────────────────────────────────────

class FakeSTT:
    enabled, engine = True, "fake"

    def __init__(self, heard):
        self.heard = list(heard)

    def listen(self, stream, **kw):
        return self.heard.pop(0) if self.heard else ""

    def wait_for_wake(self, stream, wake, interrupted, muted):
        while not interrupted():
            time.sleep(0.01)


class FakeTTS:
    engine, speaking = "fake", False

    def __init__(self):
        self.said = []

    def speak(self, text, blocking=True):
        self.said.append(text)

    def stop(self):
        pass

    chime = stop


class FakeAssistant:
    def handle(self, text, on_token=None, cancelled=None):
        return {"text": text.upper(), "spoken": text.upper(), "actions": []}


def make_agent(gpio, tmp_path, heard, open_stream=lambda mic: Tape([])):
    events, idle = [], threading.Event()

    def emit(name, data):
        events.append((name, data))
        if (name == "voice_state" and data["state"] == "idle") or name == "voice_error":
            idle.set()
    agent = VoiceAgent(FakeSTT(heard), FakeTTS(), FakeAssistant(), gpio, emit=emit,
                       open_stream=open_stream, bt_mac_file=tmp_path / "none")
    agent.start()
    return agent, events, idle


def test_mic_button_runs_one_turn(gpio, tmp_path):
    agent, events, idle = make_agent(gpio, tmp_path, ["hello", "not reached"])
    agent.listen_now()
    assert idle.wait(3)
    assert agent.tts.said == ["HELLO"]
    assert [d["state"] for n, d in events if n == "voice_state"] == [
        "listening", "thinking", "speaking", "idle"]
    agent.shutdown()


def test_continuous_until_goodbye(gpio, tmp_path):
    agent, _, idle = make_agent(gpio, tmp_path, ["one", "two", "Goodbye.", "three"])
    agent.listen_now(continuous=True)
    assert idle.wait(3)
    assert agent.tts.said == ["ONE", "TWO", "Okay."]
    agent.shutdown()


def test_missing_mic_is_reported_and_recovers(gpio, tmp_path):
    broken = [True]

    def open_stream(mic):
        if broken[0]:
            raise ad.MicError("No microphone found.")
        return Tape([])
    agent, events, idle = make_agent(gpio, tmp_path, ["hi"], open_stream)
    agent.listen_now()
    assert idle.wait(3)
    assert ("voice_error", {"message": "No microphone found."}) in events
    time.sleep(0.1)
    broken[0] = False
    idle.clear()
    agent.listen_now()
    assert idle.wait(3) and agent.tts.said == ["HI"]
    agent.shutdown()


def test_parec_stream_delivers_audio_then_reports_disconnect(monkeypatch):
    import subprocess
    import sys
    real = subprocess.Popen
    started = []

    def popen(cmd, **kw):
        started.append(cmd)
        return real([sys.executable, "-c",
                     "import sys; sys.stdout.buffer.write(b'\\x01\\x02' * 3200)"], **kw)
    monkeypatch.setattr(ad, "list_mics", lambda: [{"id": "usbmic", "label": "USB", "bluetooth": False}])
    monkeypatch.setattr(ad.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(ad.subprocess, "Popen", popen)
    stream = ad.MicStream()
    assert "--device=usbmic" in started[0] and "--rate=16000" in started[0]
    assert len(stream.read()) == len(stream.read()) == ad.CHUNK_BYTES
    with pytest.raises(ad.MicError, match="disconnected"):
        stream.read()
    stream.close()
