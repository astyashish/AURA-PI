#!/bin/bash
# AURA-PI — start in this terminal (works without internet)
cd "$(dirname "${BASH_SOURCE[0]}")" || exit 1
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export PYTHONFAULTHANDLER=1

if systemctl is-active --quiet aura-pi; then
    echo "AURA is already running in the background: http://localhost:5000"
    echo "  logs: journalctl -u aura-pi -f      stop: sudo systemctl stop aura-pi"
    exit 0
fi
if [ ! -x venv/bin/python ]; then
    echo "Not set up yet. Run: bash setup.sh"; exit 1
fi
systemctl --user start pipewire pipewire-pulse wireplumber 2>/dev/null
pactl info >/dev/null 2>&1 || echo "⚠ Sound server not running. Fix: bash scripts/setup_audio.sh"

if ! curl -sf http://localhost:11434/api/tags >/dev/null; then
    echo "Starting Ollama..."
    ollama serve > /tmp/ollama.log 2>&1 &
    for _ in $(seq 1 20); do
        curl -sf http://localhost:11434/api/tags >/dev/null && break
        sleep 1
    done
fi
exec venv/bin/python main.py
