# AURA-PI

A voice assistant that runs entirely on a Raspberry Pi: talk through Bluetooth earbuds,
control GPIO devices, ask questions. No internet needed after setup.

```
earbud mic → PipeWire → Parakeet (live text and final text) → long pause
           → clear command?  yes → GPIO     no → local LLM (Ollama) → GPIO if asked
           → Piper / espeak-ng → earbuds
```

## Setup (internet needed once)

```bash
bash setup.sh                      # packages, audio, models, start at boot
bash scripts/setup_bluetooth.sh    # pair the earbuds and test their mic
bash start.sh                      # or: sudo systemctl start aura-pi
```

Open `http://localhost:5000` on the Pi, or `http://<pi-ip>:5000` from another device.
Already installed an older version? Run `bash scripts/fix_all.sh`, then pair again.

## Talking to AURA

- **Mic button** (chat): press, speak, pause. After 2 seconds of silence AURA answers.
  Press again to send immediately, or *Cancel* to discard.
- **Voice tab**: a continuous conversation until you say "goodbye" or press Stop.
- **Wake word**: "Aura, turn on the bedroom light". Can be switched off next to the mic.
- **Mic menu**: choose the earbuds, a USB mic, or automatic (earbuds first).

The microphone is always the one connected to the **Pi**, also when the dashboard is open
on another device.

Examples: "turn off all lights" · "dim the desk light to 40 percent" · "turn on the bedroom" ·
"turn off the fan and turn on the kitchen light" · "is the kitchen light on?" · "what time is it?"

## Settings: `config/aura_config.json` → `voice`

| Setting | Meaning |
|---|---|
| `silence_seconds` | Length of the pause that ends a request (2.0) |
| `listen_timeout` | Give up if nothing is said (10) |
| `follow_up_seconds` | After an answer, how long to wait for another request (6) |
| `stt_engine` | `auto` (best one installed), `parakeet` (most accurate), `whisper` (less memory), `vosk` (basic) |
| `whisper_model` | Model used by `whisper`: `base.en` or `tiny.en`. Download other models first |

The language model is `models.default`.

## If something does not work

| Problem | Do this |
|---|---|
| Anything | `venv/bin/python scripts/diagnose.py` |
| Is the mic working? | `venv/bin/python scripts/test_mic.py` (stop AURA first) |
| Wrong words are recognised | Run the same test and listen to the playback. If it sounds clear, check that it says "Recognised by Parakeet"; if not, run `bash models/download_models.sh`. If it sounds broken, move the earbuds closer to the Pi and use 5 GHz Wi-Fi or a cable |
| Earbuds connect but have no mic | `bash scripts/setup_audio.sh`, then reconnect them |
| Earbuds do not connect | Disconnect them from your phone, run `setup_bluetooth.sh` again |
| Logs | `journalctl -u aura-pi -f` |

Bluetooth can only use the microphone in "headset" mode, so music-quality stereo is not
available while AURA is listening. Switch the wake word off to use the mic only on demand.

## GPIO (BCM numbers)

17 living room light · 4 living room lamp · 27 bedroom light · 18 night light · 5 desk light ·
19 kitchen light · 6 ceiling fan · 13 bedroom fan · 22/23/24 status LEDs (thinking, speaking, camera).
Use a 330 Ω resistor per LED and a common ground.

## Development

`pip install -r requirements.txt pytest`, then `pytest`. On a PC the GPIO is simulated.
