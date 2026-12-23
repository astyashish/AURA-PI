#!/usr/bin/env python3
"""Record 6 seconds, play them back and show the recognised text.
The recording is kept in mic_test.wav, so sound problems can be told apart from
recognition problems by listening to it.
Exit code: 0 = works, 1 = cannot open the mic, 2 = mic is silent."""

import json
import os
import sys
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from core.audio_devices import SAMPLE_RATE, MicError, MicStream
from core.voice_input import VoiceInput, rms
from core.voice_output import VoiceOutput

SECONDS = 6


def main():
    config = json.loads(Path("config/aura_config.json").read_text(encoding="utf-8"))["voice"]
    try:
        stream = MicStream(sys.argv[1] if len(sys.argv) > 1 else "auto")
        for _ in range(10):             # a headset needs a moment to switch its mic on
            stream.read()
        print(f"\n>>> SPEAK NOW for {SECONDS} seconds, e.g. \"turn on the bedroom light\"", flush=True)
        chunks = [stream.read() for _ in range(SECONDS * 10)]
        stream.close()
    except MicError as e:
        print(f"✗ {e}")
        return 1

    levels = sorted(rms(c) for c in chunks)
    print(f"  Loudest level: {levels[-1]:.0f}   background: {levels[len(levels) // 10]:.0f}")
    with wave.open("mic_test.wav", "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(b"".join(chunks))
    if levels[-1] < 20:
        print("✗ The microphone is open but delivers only silence.")
        return 2
    if levels[-1] < 300:
        print("⚠ Very quiet. Speak closer, or check that the earbuds are in your ears.")
    if any(c.count(b"\0" * 320) for c in chunks[5:]) and levels[len(levels) // 10] > 5:
        print("⚠ The sound has gaps. Bring the earbuds closer to the Pi; use 5 GHz Wi-Fi or a cable.")
    print("  Playing it back — it should sound like you...")
    VoiceOutput()._play("mic_test.wav")

    print("  Recognising...")
    stt = VoiceInput(config)
    stt.wait_ready()
    began = time.monotonic()
    text = stt._transcribe(b"".join(chunks))
    print(f"  Recognised by {stt.engine} in {time.monotonic() - began:.1f} s: \"{text}\"")
    if stt.warning:
        print(f"⚠ {stt.warning}")
    print("✓ Microphone works")
    return 0


if __name__ == "__main__":
    sys.exit(main())
