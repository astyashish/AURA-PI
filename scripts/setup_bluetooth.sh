#!/bin/bash
# =============================================================================
#  AURA-PI — pair Bluetooth earbuds and prove that their microphone works.
# =============================================================================
AURA_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$AURA_DIR"
bash scripts/setup_audio.sh || exit 1
PY="$AURA_DIR/venv/bin/python"; [ -x "$PY" ] || PY=python3

# An older version installed this; AURA now reconnects the earbuds itself.
if [ -f /etc/systemd/system/bt-autoconnect.service ]; then
    sudo systemctl disable --now bt-autoconnect.service 2>/dev/null
fi
# A running AURA holds the microphone and would disturb the test below.
if systemctl is-active --quiet aura-pi; then
    echo "Stopping AURA during setup..."
    sudo systemctl stop aura-pi
    trap 'sudo systemctl start aura-pi' EXIT
fi

bluetoothctl power on >/dev/null
echo ""
echo "Put the earbuds in PAIRING MODE (disconnect them from your phone first)."
read -rp "Press ENTER when their light is blinking... "
echo "Scanning for 15 seconds..."
bluetoothctl --timeout 15 scan on >/dev/null 2>&1
mapfile -t FOUND < <(bluetoothctl devices | sed 's/^Device //' \
    | grep -vE '^([0-9A-F:]{17}) ([0-9A-F]{2}-){5}')      # hide nameless devices
if [ "${#FOUND[@]}" = 0 ]; then
    echo "✗ Nothing found. Put the earbuds in pairing mode and run this again."
    exit 1
fi
for i in "${!FOUND[@]}"; do echo "  $((i+1))) ${FOUND[$i]#* }   [${FOUND[$i]%% *}]"; done
read -rp "Number of your earbuds: " N
if ! [[ "$N" =~ ^[0-9]+$ ]] || [ "$N" -lt 1 ] || [ "$N" -gt "${#FOUND[@]}" ]; then
    echo "✗ Not a valid number."; exit 1
fi
MAC="${FOUND[$((N-1))]%% *}"

if ! bluetoothctl info "$MAC" | grep -q "Paired: yes"; then
    bluetoothctl --timeout 25 scan on >/dev/null 2>&1 &    # must stay discoverable
    sleep 3
    bluetoothctl --agent NoInputNoOutput --timeout 20 pair "$MAC"
fi
bluetoothctl trust "$MAC" >/dev/null
for _ in 1 2 3; do
    bluetoothctl --timeout 15 connect "$MAC" >/dev/null 2>&1
    bluetoothctl info "$MAC" | grep -q "Connected: yes" && break
    sleep 2
done
if ! bluetoothctl info "$MAC" | grep -q "Connected: yes"; then
    echo "✗ Could not connect. Forget the Pi's pairing and retry: bluetoothctl remove $MAC"
    exit 1
fi
echo "✓ Connected"
echo "$MAC" > .bt_device_mac        # AURA reconnects this device automatically
sleep 3

# ── microphone test ──────────────────────────────────────────────────────────
"$PY" scripts/test_mic.py; RESULT=$?
if [ "$RESULT" = 2 ] && ! grep -q "Pi 5" /proc/device-tree/model 2>/dev/null; then
    # On some Pi 3/4/Zero boards the Bluetooth chip sends call audio to pins instead
    # of to Linux, so the mic is silent. This tells the chip to send it to Linux.
    echo "Mic is silent — switching the Bluetooth chip's call-audio routing..."
    sudo tee /etc/systemd/system/aura-bt-sco.service >/dev/null << 'UNIT'
[Unit]
Description=Route Bluetooth headset audio to Linux (AURA-PI)
After=bluetooth.service
Requires=bluetooth.service

[Service]
Type=oneshot
ExecStartPre=/bin/sleep 3
ExecStart=/usr/bin/hcitool cmd 0x3F 0x01C 0x01 0x02 0x00 0x01 0x01

[Install]
WantedBy=multi-user.target
UNIT
    sudo systemctl daemon-reload
    sudo systemctl enable --now aura-bt-sco.service
    bluetoothctl disconnect "$MAC" >/dev/null; sleep 3
    bluetoothctl --timeout 15 connect "$MAC" >/dev/null; sleep 3
    "$PY" scripts/test_mic.py; RESULT=$?
fi
echo ""
if [ "$RESULT" = 0 ]; then
    echo "✓ Earbuds are ready. Start AURA with: bash start.sh"
else
    echo "✗ The earbuds are connected but the microphone test failed (see above)."
fi
exit $RESULT
