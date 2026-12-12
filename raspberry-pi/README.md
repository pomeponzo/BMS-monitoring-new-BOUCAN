# Boucan battery monitor — Raspberry Pi v0.2.0 (reconstructed)

For Raspberry Pi 4, Raspberry Pi OS Desktop, integrated Bluetooth hci0.
This edition is a reconstruction, not the unavailable original v0.1.0 ZIP.

## Install
Clone this repository or download its source archive from GitHub, then enter the `raspberry-pi` directory and run:
    bash install.sh --autostart

Without --autostart the application is available in the desktop menu. The **Full screen** button and F11 switch between windowed and full-screen modes. Escape leaves full screen.
Close any other application connected to the battery, including the Android app.
The BLE target is D0:18:08:01:02:C8. The default BlueZ backend waits for a fresh advertisement, then reconnects on failure.

Use `bash install.sh --autostart --direct-ble` on a Pi 4 using the integrated controller if its BlueZ link is unstable. Boucan takes exclusive control of `hci0` while open and hands it back to BlueZ on close. USB input devices and the MPPT serial connection continue to work. In this mode, use **Sync history** in the History view to request an onboard history download.

Live data is saved under ~/.local/share/boucan-battery-monitor/data/monitor-v2.sqlite.
Both discharge plots are smoothed between measured points, with gaps for missing observations. 24-hour values are minute averages; 60-second values are individual readings. Positive plotted current means discharge. No invented offline data.
Journal records are read-only and saved persistently; export is from the History view.
Alarm mapping uses D2 register 0x3A-0x3D byte order documented in https://github.com/fl4p/batmon-ha/blob/master/doc/dev/DALY_PROTOCOL.md. Unknown bits are explicitly identified. Journal parsing follows the Android edition.
MOS control is manual, confirmed and checked by status readback; no automatic writes. This protocol is not verified on every firmware.

## Energy dashboard

The dashboard opens in a window and starts with the desktop session when installed with `bash install.sh --autostart`. The bottom of the **Battery** tab opens the BMS details, MPPT data and settings, and history. **Quit** closes Boucan.

Boucan polls the MP3749 at 115200 baud, address 1, over a USB–RS485 adapter. It prefers a single FTDI adapter. To select a specific port, run `BOUCAN_MPPT_PORT=/dev/serial/by-id/<identifier> ~/.local/bin/boucan-monitor`. The account needs access to the serial port, typically through the `dialout` group.

The dashboard follows Solar → MPPT → Battery. It highlights MPPT charge current, battery net current and battery state of charge. Between the devices it shows MPPT output power minus PV input power, then MPPT voltage minus BMS voltage with a ten-minute rolling average. The voltage comparison uses readings at most four seconds apart. A warning appears when the average rises above 0.15 V. Solar power on the left and charge history on the right each cover the last three days. The solar chart uses recorded PV power averaged into five-minute intervals. Both charts show gaps when readings are missing.

Controller settings use the same reads and readback checks as the Windows app. All writes require confirmation.

## Navigation

On Raspberry Pi OS with the native OpenCPN package available, install both apps with `bash install.sh --autostart --navigation`. **Navigation** opens OpenCPN within Boucan and keeps the Solar, Battery and Net current readings in a compact strip. OpenCPN uses its existing charts, routes and connection settings. Complete its first-launch dialogs if prompted.

The Linux touchscreen bridge uses a direct multitouch device accessible to the desktop session. It sends scroll zoom only while the Navigation tab is visible and the pointer and two contacts are over the chart area. A two-finger gesture suppresses long-press right clicks over the chart until its contacts clear. A single-finger long press still opens the context menu. Set `BOUCAN_TOUCH_DEVICE` if a particular input device needs to be selected. Set `BOUCAN_PINCH_SCROLL=0` if OpenCPN already handles the device's pinch gesture.

**Anchor** puts live solar and battery readings beside the same OpenCPN chart. Set a radius in metres and select **Arm Anchor Watch** to start OpenCPN's native watch around the current boat GPS position. Arming requires a valid GPS fix and a free native watch. **Stop Anchor Watch** stops the watch created from Boucan. It leaves the anchor mark on the chart. Boucan brings the Anchor tab forward if the native alarm trips. The quick controls are available with the Debian OpenCPN 5.10.2 package.
