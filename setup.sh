#!/bin/bash
# =============================================================================
#  AURA-PI — complete setup for Raspberry Pi 4 / 5. Safe to run again.
#  Internet is needed only while this runs.
# =============================================================================
if [ "$(id -u)" = "0" ]; then echo "Run as your normal user, without sudo."; exit 1; fi
AURA_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$AURA_DIR"
PROBLEMS=()
echo "AURA-PI setup — $(tr -d '\0' < /proc/device-tree/model 2>/dev/null || echo 'unknown board')"

echo ""; echo "[1/6] System packages"
sudo apt-get update -qq
# One by one: a package missing from this OS release must not block the others
for p in python3-venv python3-pip git curl wget unzip python3-lgpio python3-rpi-lgpio \
         python3-opencv libopenblas0; do
    dpkg -s "$p" >/dev/null 2>&1 || sudo apt-get install -y -qq "$p" >/dev/null \
        || echo "  ⚠ $p not available"
done

echo ""; echo "[2/6] Audio and Bluetooth"
bash scripts/setup_audio.sh || PROBLEMS+=("audio: bash scripts/setup_audio.sh")

echo ""; echo "[3/6] Python packages"
# --system-site-packages: the GPIO libraries come from apt
if ! grep -qi "include-system-site-packages *= *true" venv/pyvenv.cfg 2>/dev/null \
        || [ ! -x venv/bin/python ]; then
    rm -rf venv
    python3 -m venv venv --system-site-packages
fi
venv/bin/pip uninstall -y -q RPi.GPIO >/dev/null 2>&1    # shadows rpi-lgpio, fails on Pi 5
venv/bin/pip install -q -r requirements.txt || PROBLEMS+=("Python packages: venv/bin/pip install -r requirements.txt")

echo ""; echo "[4/6] Ollama and Piper"
if [ -z "$SKIP_OLLAMA" ] && ! command -v ollama >/dev/null; then
    curl -fsSL https://ollama.com/install.sh | sh || PROBLEMS+=("Ollama did not install")
fi
# Piper needs the libraries and data next to its binary, so keep the folder together
if ! echo ok | piper --model models/voices/en_US-lessac-medium.onnx --output_file /dev/null >/dev/null 2>&1 \
        && [ ! -x /opt/piper/piper ]; then
    case "$(uname -m)" in aarch64) A=aarch64;; armv7l) A=armv7l;; *) A=x86_64;; esac
    T=$(mktemp -d)
    if wget -q "https://github.com/rhasspy/piper/releases/download/2023.11.14-2/piper_linux_$A.tar.gz" -O "$T/p.tgz" \
            && tar -xzf "$T/p.tgz" -C "$T"; then
        sudo cp -r "$T/piper" /opt/piper && sudo ln -sfn /opt/piper/piper /usr/local/bin/piper
    else
        echo "  ⚠ Piper download failed — the simpler espeak-ng voice will be used"
    fi
    rm -rf "$T"
fi

echo ""; echo "[5/6] Offline models"
if [ -z "$SKIP_OLLAMA" ]; then EXTRA=llava:7b; fi
bash models/download_models.sh $EXTRA || PROBLEMS+=("models: bash models/download_models.sh")

echo ""; echo "[6/6] Start at boot"
[ -f .env ] || cp .env.example .env
sed -e "s|@USER@|$USER|g" -e "s|@UID@|$(id -u)|g" -e "s|@DIR@|$AURA_DIR|g" aura.service \
    | sudo tee /etc/systemd/system/aura-pi.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable aura-pi.service

echo ""
if [ "${#PROBLEMS[@]}" = 0 ]; then echo "✓ Setup complete"; else
    echo "⚠ Setup finished with problems:"; printf '   - %s\n' "${PROBLEMS[@]}"; fi
echo "  1. Pair the earbuds:  bash scripts/setup_bluetooth.sh"
echo "  2. Start AURA:        bash start.sh"
echo "  3. Open:              http://localhost:5000  or  http://$(hostname -I | awk '{print $1}'):5000"
