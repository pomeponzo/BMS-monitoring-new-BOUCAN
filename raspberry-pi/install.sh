#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
sudo apt-get update
sudo apt-get install -y python3 python3-venv python3-tk bluez
sudo systemctl enable --now bluetooth
dest="$HOME/.local/share/boucan-battery-monitor/app"
mkdir -p "$dest" "$HOME/.local/bin" "$HOME/.local/share/applications"
cp app.py protocol.py transport.py requirements.txt "$dest/"
python3 -m venv "$dest/.venv"
"$dest/.venv/bin/pip" install -r "$dest/requirements.txt"
cat > "$HOME/.local/bin/boucan-monitor" <<'EOF'
#!/bin/sh
cd "$HOME/.local/share/boucan-battery-monitor/app" || exit 1
exec .venv/bin/python -u app.py
EOF
chmod +x "$HOME/.local/bin/boucan-monitor"
cat > "$HOME/.local/share/applications/boucan-monitor.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Boucan battery monitor
Exec=$HOME/.local/bin/boucan-monitor
Terminal=false
Categories=Utility;
EOF
if [[ "${1:-}" == "--autostart" ]]; then
    mkdir -p "$HOME/.config/autostart"
    cp "$HOME/.local/share/applications/boucan-monitor.desktop" "$HOME/.config/autostart/boucan-monitor.desktop"
fi
echo "Installed. Launch Boucan battery monitor from the desktop menu or run ~/.local/bin/boucan-monitor in a graphical terminal."
