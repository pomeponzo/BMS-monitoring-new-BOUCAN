#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
direct_unit="boucan-direct-ble-$(id -u).service"
direct_ble=false
autostart=false
navigation=false
if grep -Fq "start $direct_unit" "$HOME/.local/bin/boucan-monitor" 2>/dev/null; then
    direct_ble=true
fi
for option in "$@"; do
    case "$option" in
        --direct-ble) direct_ble=true ;;
        --autostart) autostart=true ;;
        --navigation) navigation=true ;;
    esac
done
sudo apt-get update
sudo apt-get install -y python3 python3-venv python3-tk bluez
if $navigation; then
    sudo apt-get install -y opencpn gcc
fi
if systemctl is-active --quiet "$direct_unit"; then
    sudo systemctl stop "$direct_unit"
fi
sudo systemctl enable --now bluetooth
dest="$HOME/.local/share/boucan-battery-monitor/app"
mkdir -p "$dest" "$HOME/.local/bin" "$HOME/.local/share/applications"
cp app.py protocol.py transport.py bumble_transport.py overview.py visuals.py mppt.py solar_transport.py navigation.py requirements.txt "$dest/"
python3 -m venv "$dest/.venv"
"$dest/.venv/bin/pip" install -r "$dest/requirements.txt"
if $navigation && ! "$dest/.venv/bin/pip" install --only-binary=:all: 'evdev>=1.9,<2'; then
    sudo apt-get install -y gcc python3-dev linux-libc-dev
    "$dest/.venv/bin/pip" install 'evdev>=1.9,<2'
fi
if $navigation || [[ -f "$dest/opencpn_touch_filter.so" ]]; then
    cc -O2 -Wall -Wextra -Werror -shared -fPIC -o "$dest/opencpn_touch_filter.so.new" opencpn_touch_filter.c -ldl
    mv -f "$dest/opencpn_touch_filter.so.new" "$dest/opencpn_touch_filter.so"
fi
cat > "$HOME/.local/bin/boucan-monitor" <<'EOF'
#!/bin/sh
cd "$HOME/.local/share/boucan-battery-monitor/app" || exit 1
exec .venv/bin/python -u app.py
EOF
chmod +x "$HOME/.local/bin/boucan-monitor"
if $direct_ble; then
    bash enable-direct-ble.sh
fi
cat > "$HOME/.local/share/applications/boucan-monitor.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Boucan
Exec=$HOME/.local/bin/boucan-monitor
Terminal=false
Categories=Utility;
EOF
if $autostart; then
    mkdir -p "$HOME/.config/autostart"
    cp "$HOME/.local/share/applications/boucan-monitor.desktop" "$HOME/.config/autostart/boucan-monitor.desktop"
fi
echo "Installed. Launch Boucan battery monitor from the desktop menu or run ~/.local/bin/boucan-monitor in a graphical terminal."
