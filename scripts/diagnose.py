#!/usr/bin/env python3
"""
AURA-PI System Diagnostic
Run on the Raspberry Pi to check all subsystems before starting AURA.

Usage:
    source venv/bin/activate
    python scripts/diagnose.py
"""

import json
import os
import sys
import subprocess
from pathlib import Path

# Add project root to path
ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

PASS = "\033[92m✓\033[0m"
FAIL = "\033[91m✗\033[0m"
WARN = "\033[93m⚠\033[0m"
INFO = "\033[94mℹ\033[0m"

def _run(cmd):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
        return r.returncode == 0, r.stdout.strip()
    except Exception as e:
        return False, str(e)


def check(label, ok, detail=""):
    icon = PASS if ok else FAIL
    print(f"  {icon} {label}", end="")
    if detail:
        print(f"  [{detail}]", end="")
    print()
    return ok


def section(title):
    print(f"\n{'─'*50}")
    print(f"  {title}")
    print(f"{'─'*50}")


def main():
    print("\n╔══════════════════════════════════════════════════════╗")
    print("║   AURA-PI System Diagnostic                         ║")
    print("╚══════════════════════════════════════════════════════╝")

    # ── GPIO ──────────────────────────────────────────────────────
    section("GPIO")
    REAL_GPIO = False
    try:
        from hardware.gpio_controller import GPIOController, GPIO_BACKEND, REAL_GPIO
        ctrl = GPIOController()
        check("GPIO controller initialized", True, f"backend={GPIO_BACKEND}, real={REAL_GPIO}")
        devs = ctrl.get_all_states()
        check(f"Devices loaded ({len(devs)} devices)", len(devs) > 0)
        for did, d in devs.items():
            pin = d["gpio_pin"]
            print(f"      Pin {pin:2d} → {d['name']:<25} [{'ON ' if d['state'] else 'off'}]")
    except Exception as e:
        check("GPIO controller", False, str(e))

    # Test real GPIO if available
    if REAL_GPIO:
        section("GPIO Pin Test")
        try:
            from hardware.gpio_controller import GPIO
            GPIO.setmode(GPIO.BCM)
            GPIO.setup(17, GPIO.OUT)
            GPIO.output(17, GPIO.HIGH)
            import time; time.sleep(0.1)
            GPIO.output(17, GPIO.LOW)
            GPIO.cleanup(17)
            check("GPIO pin 17 HIGH/LOW test", True)
        except Exception as e:
            check("GPIO pin test", False, str(e))

    # ── Audio ─────────────────────────────────────────────────────
    section("Audio")
    from core.audio_devices import bluetooth_cards, choose_mic, list_mics, mic_profiles, output_sink
    ok, out = _run(["pactl", "info"])
    check("Sound server running", ok, "" if ok else "run: bash scripts/setup_audio.sh")
    cards = bluetooth_cards()
    check("Earbuds connected", bool(cards),
          ", ".join(c["label"] for c in cards) or "run: bash scripts/setup_bluetooth.sh")
    for c in cards:
        check(f"{c['label']} offers a microphone", bool(mic_profiles(c)),
              ", ".join(mic_profiles(c)) or "music profile only")
    for m in list_mics():
        print(f"      mic: {m['label']}")
    mic = choose_mic()
    check("Microphone that AURA will use", mic is not None, mic["label"] if mic else "none")
    print(f"      speaker: {output_sink() or 'system default'}")
    print("      record a test: venv/bin/python scripts/test_mic.py")

    # ── Speech ────────────────────────────────────────────────────
    section("Speech")
    from core.voice_input import VoiceInput
    from core.voice_output import VoiceOutput
    with open("config/aura_config.json", encoding="utf-8") as f:
        stt = VoiceInput(json.load(f).get("voice", {}))
    fix = "run: bash models/download_models.sh"
    check("Wake word model (Vosk)", stt.enabled, "" if stt.enabled else fix)
    stt.wait_ready(120)
    good = stt.engine not in ("none", "loading") and not stt.warning
    check("Accurate speech to text", good, stt.engine if good else f"{stt.engine} — {fix}")
    check("Speech detector", Path(stt.vad_path).is_file(),
          "" if Path(stt.vad_path).is_file() else fix)
    tts = VoiceOutput()
    check("Text to speech", tts.enabled, tts.engine or "run: sudo apt install espeak-ng")

    # ── Bluetooth ─────────────────────────────────────────────────
    section("Bluetooth")

    ok, _ = _run(["bluetoothctl", "show"])
    check("Bluetooth adapter", ok)

    ok, out = _run(["bluetoothctl", "devices"])
    paired = [l for l in out.splitlines() if l.strip()]
    check(f"Paired BT devices ({len(paired)})", len(paired) > 0,
          "run scripts/setup_bluetooth.sh to pair earbuds" if not paired else "")
    for d in paired:
        print(f"      {d}")

    # Check saved MAC
    mac_file = Path(".bt_device_mac")
    if mac_file.exists():
        mac = mac_file.read_text().strip()
        check("Saved BT MAC", True, mac)

    # ── Ollama / LLM ──────────────────────────────────────────────
    section("Ollama / LLM")

    ok, out = _run(["ollama", "list"])
    check("Ollama installed", ok)
    if ok:
        models = [l.split()[0] for l in out.splitlines()[1:] if l.strip()]
        check(f"Models available ({len(models)})", len(models) > 0)
        for m in models:
            print(f"      {m}")

    try:
        from core.llm_engine import LLMEngine
        llm = LLMEngine()
        avail = llm.is_available()
        check("LLM engine running", avail,
              "start with: ollama serve" if not avail else "")
    except Exception as e:
        check("LLM engine", False, str(e))

    # ── Web server ────────────────────────────────────────────────
    section("Web Server")

    try:
        import flask
        check("Flask installed", True, flask.__version__)
    except ImportError:
        check("Flask installed", False)

    print("\n" + "═"*52)
    print("  Diagnostic complete.")
    print("  Fix any ✗ items above, then run: python main.py")
    print("═"*52 + "\n")


if __name__ == "__main__":
    main()
