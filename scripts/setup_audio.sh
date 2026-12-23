#!/bin/bash
# =============================================================================
#  AURA-PI — make PipeWire handle Bluetooth earbuds *with their microphone*.
#  Safe to run again at any time. Works on Raspberry Pi OS Bookworm and Trixie.
# =============================================================================
if [ "$(id -u)" = "0" ]; then
    echo "Run this as your normal user, not with sudo (audio belongs to your user)."
    exit 1
fi
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=$XDG_RUNTIME_DIR/bus}"
FAILED=0

echo "[audio 1/4] Packages..."
MISSING=""
# libspa-0.2-bluetooth is what lets PipeWire see Bluetooth audio at all
for p in pipewire pipewire-pulse pipewire-alsa wireplumber libspa-0.2-bluetooth \
         pulseaudio-utils alsa-utils bluez espeak-ng; do
    dpkg -s "$p" >/dev/null 2>&1 || MISSING="$MISSING $p"
done
if [ -n "$MISSING" ]; then
    echo "  Installing:$MISSING"
    sudo apt-get update -qq
    sudo apt-get install -y $MISSING || { echo "  ✗ Install failed (internet needed once)"; FAILED=1; }
fi

echo "[audio 2/4] Configuration..."
# Older AURA versions wrote these two files. The first loads a PipeWire module that
# does not exist, which stops PipeWire from starting; the second breaks some headsets.
rm -f "$HOME/.config/pipewire/pipewire.conf.d/51-bluetooth-policy.conf"
rm -f "$HOME/.config/wireplumber/bluetooth.lua.d/51-bluez-config.lua"

# "seat monitoring" switches Bluetooth audio off unless someone is logged in on the
# Pi's own screen, so it must be disabled for SSH / headless / boot-time use.
if dpkg --compare-versions "$(dpkg-query -W -f='${Version}' wireplumber 2>/dev/null)" ge 0.5; then
    mkdir -p "$HOME/.config/wireplumber/wireplumber.conf.d"
    cat > "$HOME/.config/wireplumber/wireplumber.conf.d/51-aura.conf" << 'CONF'
wireplumber.profiles = {
  main = { monitor.bluez.seat-monitoring = disabled }
}
wireplumber.settings = {
  # AURA selects the headset profile itself
  bluetooth.autoswitch-to-headset-profile = false
}
CONF
else
    mkdir -p "$HOME/.config/wireplumber/bluetooth.lua.d"
    echo 'bluez_monitor.properties["with-logind"] = false' \
        > "$HOME/.config/wireplumber/bluetooth.lua.d/51-aura.lua"
fi

echo "[audio 3/4] Services..."
sudo systemctl enable --now bluetooth 2>/dev/null || true
rfkill unblock bluetooth 2>/dev/null || sudo rfkill unblock bluetooth 2>/dev/null || true
sudo loginctl enable-linger "$USER" || true      # keep audio running without a login
# the old PulseAudio daemon and PipeWire cannot both own the sound server
systemctl --user disable --now pulseaudio.service pulseaudio.socket 2>/dev/null || true
systemctl --user mask pulseaudio.service pulseaudio.socket 2>/dev/null || true
systemctl --user unmask pipewire.service pipewire.socket pipewire-pulse.service \
    pipewire-pulse.socket wireplumber.service 2>/dev/null || true
systemctl --user enable pipewire.socket pipewire-pulse.socket wireplumber.service 2>/dev/null || true
systemctl --user restart pipewire pipewire-pulse wireplumber

echo "[audio 4/4] Check..."
for _ in $(seq 1 10); do pactl info >/dev/null 2>&1 && break; sleep 1; done
if pactl info 2>/dev/null | grep -q PipeWire; then
    echo "  ✓ PipeWire sound server is running"
else
    echo "  ✗ Sound server is not running. See: systemctl --user status pipewire wireplumber"
    FAILED=1
fi
exit $FAILED
