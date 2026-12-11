# Boucan battery monitor — Raspberry Pi v0.2.0 (reconstructed)

For Raspberry Pi 4, Raspberry Pi OS Desktop, integrated Bluetooth hci0.
This edition is a reconstruction, not the unavailable original v0.1.0 ZIP.

## Install
Unzip the archive, enter the raspberry-pi directory and run:
    bash install.sh --autostart

Without --autostart the application is available in the desktop menu. F11 toggles fullscreen. Escape leaves fullscreen.
Close any other application connected to the battery, including the Android app.
The BLE target is D0:18:08:01:02:C8. The scanner waits for a fresh advertisement, then reconnects on failure.
No pairing or changes to Bluetooth/Wi-Fi system configuration other than enabling the Bluetooth service.

Live data is saved under ~/.local/share/boucan-battery-monitor/data/monitor-v2.sqlite.
Both discharge plots are smoothed between measured points, with gaps for missing observations. 24-hour values are minute averages; 60-second values are individual readings. Positive plotted current means discharge. No invented offline data.
Journal records are read-only and saved persistently; export is from the History view.
Alarm mapping uses D2 register 0x3A-0x3D byte order documented in https://github.com/fl4p/batmon-ha/blob/master/doc/dev/DALY_PROTOCOL.md. Unknown bits are explicitly identified. Journal parsing follows the Android edition.
MOS control is manual, confirmed and checked by status readback; no automatic writes. This protocol is not verified on every firmware.

The previous integrated-radio connection timeout may remain. The code cannot fix physical RF or controller faults. No hardware or display test has been performed on this release.
