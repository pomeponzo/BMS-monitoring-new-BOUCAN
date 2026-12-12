#!/usr/bin/env bash
set -euo pipefail

account=$(id -un)
uid=$(id -u)
unit="boucan-direct-ble-$uid.service"
app="$HOME/.local/share/boucan-battery-monitor/app"
launcher="$HOME/.local/bin/boucan-monitor"
display=${DISPLAY:-:0}
xauthority=${XAUTHORITY:-$HOME/.Xauthority}

# This installation takes exclusive control of hci0 only while Boucan runs.
[[ $uid != 0 && $account =~ ^[a-zA-Z0-9_-]+$ && -x "$app/.venv/bin/python" ]]
[[ $HOME =~ ^/[a-zA-Z0-9_/.@-]+$ && $xauthority =~ ^/[a-zA-Z0-9_/.@-]+$ && $display =~ ^:[0-9]+(\.[0-9]+)?$ ]]
"$app/.venv/bin/python" -c 'import bumble'
if systemctl is-enabled bluetooth.service 2>/dev/null | grep -q '^masked'; then
    echo 'Bluetooth is already masked. Restore the service before enabling direct BLE.' >&2
    exit 1
fi

tmp=$(mktemp -d)
trap 'unlink "$tmp/$unit" 2>/dev/null || true; unlink "$tmp/launcher" 2>/dev/null || true; unlink "$tmp/policy.rules" 2>/dev/null || true; rmdir "$tmp"' EXIT
cat > "$tmp/$unit" <<EOF
[Unit]
Description=Boucan monitor with direct BLE

[Service]
Type=exec
User=$account
WorkingDirectory=$app
Environment=DISPLAY=$display
Environment=XAUTHORITY=$xauthority
Environment=XDG_RUNTIME_DIR=/run/user/$uid
Environment=DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$uid/bus
Environment=BOUCAN_BUMBLE_TRANSPORT=hci-socket:0
AmbientCapabilities=CAP_NET_ADMIN CAP_NET_RAW
CapabilityBoundingSet=CAP_NET_ADMIN CAP_NET_RAW
NoNewPrivileges=yes
ExecStartPre=+/usr/bin/systemctl mask --runtime --now bluetooth.service
ExecStartPre=+/usr/bin/hciconfig hci0 down
ExecStart=$app/.venv/bin/python -u $app/app.py
ExecStopPost=+/usr/bin/systemctl unmask --runtime bluetooth.service
ExecStopPost=+/usr/bin/systemctl --no-block start bluetooth.service
EOF

cat > "$tmp/policy.rules" <<EOF
polkit.addRule(function(action, subject) {
    if (action.id == "org.freedesktop.systemd1.manage-units" &&
        action.lookup("unit") == "$unit" && action.lookup("verb") == "start" &&
        subject.user == "$account" && subject.local && subject.active) {
        return polkit.Result.YES;
    }
});
EOF

cat > "$tmp/launcher" <<EOF
#!/bin/sh
exec /usr/bin/systemctl start $unit
EOF

systemd-analyze verify "$tmp/$unit"
sudo install -m 0644 "$tmp/$unit" "/etc/systemd/system/$unit"
sudo install -m 0644 "$tmp/policy.rules" "/etc/polkit-1/rules.d/49-boucan-direct-ble-$uid.rules"
sudo systemctl daemon-reload
install -m 0755 "$tmp/launcher" "$launcher"
