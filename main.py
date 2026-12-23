"""
AURA-PI — Main Entry Point
100% local / offline on Raspberry Pi.
  - GPIO via lgpio (Pi 5) or RPi.GPIO (Pi 4)
  - STT via Parakeet or Whisper, wake word via Vosk
  - TTS via Piper → espeak-ng → espeak
  - LLM via Ollama (local)
  - BT earbuds auto-routed via PipeWire/PulseAudio
"""

import os
import sys
import json

if sys.stdout.encoding != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8")

import threading
from dotenv import load_dotenv

load_dotenv()


# ── Helpers ──────────────────────────────────────────────────────────────────

def load_config():
    with open("config/aura_config.json", encoding="utf-8") as f:
        return json.load(f)


def print_banner():
    print("""
╔══════════════════════════════════════════════════════╗
║         A U R A - P I  v2.0                        ║
║   Local AI Assistant — Raspberry Pi + Ollama         ║
║   100% Offline — No Cloud — No API Keys              ║
╚══════════════════════════════════════════════════════╝""")


def check_ollama():
    from core.llm_engine import LLMEngine
    llm = LLMEngine()
    if not llm.is_available():
        print("  ⚠  Ollama not running — start: ollama serve &")
        print("     LLM features disabled until Ollama is started.")
        return False
    models = llm.list_models()
    names  = ", ".join(models) if models else "none"
    print(f"  ✓  Ollama ready  |  models: {names}")
    if not models:
        print("     Pull a model: ollama pull qwen2.5:3b")
    return True


def check_gpio():
    try:
        from hardware.gpio_controller import GPIO_BACKEND, REAL_GPIO
        status = "real hardware pins" if REAL_GPIO else "mock (dev mode)"
        print(f"  {'✓' if REAL_GPIO else 'ℹ'}  GPIO [{GPIO_BACKEND}] — {status}")
    except Exception as e:
        print(f"  ⚠  GPIO error: {e}")


def check_audio():
    from core.audio_devices import choose_mic, output_sink
    mic = choose_mic()
    if mic:
        print(f"  ✓  Microphone: {mic['label']}")
    else:
        print("  ⚠  No microphone — pair your earbuds: bash scripts/setup_bluetooth.sh")
    print(f"  ℹ  Speaker: {output_sink() or 'system default'}")


# ── Main ─────────────────────────────────────────────────────────────────────

def main():
    print_banner()
    config = load_config()

    print("\nSystem status:")
    ollama_ok = check_ollama()
    check_gpio()
    check_audio()

    from web import app as server

    if ollama_ok:
        threading.Thread(target=server.llm.warm_up, daemon=True, name="llm-warm-up").start()

    voice_cfg = config.get("voice", {})
    if voice_cfg.get("enabled", True) and os.getenv("ENABLE_VOICE", "true").lower() != "false":
        voice = server.init_voice(voice_cfg)
        if voice.stt.enabled and voice.wake_enabled:
            print(f"  ✓  Say '{voice.wake.word}' or press the mic button in the dashboard")
    else:
        print("  ℹ  Voice disabled in config")

    host = os.getenv("FLASK_HOST", config.get("web", {}).get("host", "0.0.0.0"))
    port = int(os.getenv("FLASK_PORT", config.get("web", {}).get("port", 5000)))
    print(f"\n  Web dashboard: http://localhost:{port}   (or http://<this-pi's-ip>:{port})")
    print("  Press Ctrl+C to stop\n")
    server.run_server(host=host, port=port)


if __name__ == "__main__":
    main()
