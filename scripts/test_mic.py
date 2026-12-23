#!/usr/bin/env python3
"""Record 5 seconds, play them back and show the recognised text.
Exit code: 0 = works, 1 = cannot open the mic, 2 = mic is silent."""

import os
import sys
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from core.audio_devices import SAMPLE_RATE, MicError, MicStream
from core.voice_input import VoiceInput, rms
from core.voice_output import VoiceOutput


def main():
    try:
        stream = MicStream(sys.argv[1] if len(sys.argv) > 1 else "auto")
        print("\n>>> SPEAK NOW for 5 seconds, e.g. \"turn on the bedroom light\"")
        chunks = [stream.read() for _ in range(50)]
        stream.close()
    except MicError as e:
        print(f"✗ {e}")
        return 1

    peak = max(rms(c) for c in chunks)
    print(f"  Loudest level: {peak:.0f}")
    if peak < 20:
        print("✗ The microphone is open but delivers only silence.")
        return 2

    wav = VoiceOutput._temp()
    with wave.open(wav, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(b"".join(chunks))
    print("  Playing it back...")
    tts = VoiceOutput()
    tts._play(wav)
    Path(wav).unlink(missing_ok=True)

    stt = VoiceInput({"whisper_model": ""})
    if stt.enabled:
        class Replay:
            left = chunks + [b"\0" * len(chunks[0])] * 40

            def read(self):
                return self.left.pop(0)
        print(f"  Recognised: \"{stt.listen(Replay(), no_speech_timeout=6)}\"")
    print("✓ Microphone works")
    return 0


if __name__ == "__main__":
    sys.exit(main())
