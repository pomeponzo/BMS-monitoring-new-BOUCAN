# Boucan battery monitor — Raspberry Pi v0.2.0 (reconstructed)

For Raspberry Pi 4, Raspberry Pi OS Desktop, integrated Bluetooth hci0.
This edition is a reconstruction, not the unavailable original v0.1.0 ZIP.

## Install
Clone this repository or download its source archive from GitHub, then enter the `raspberry-pi` directory and run:
    bash install.sh --autostart

Without --autostart the application is available in the desktop menu. F11 toggles fullscreen. Escape leaves fullscreen.
Close any other application connected to the battery, including the Android app.
The BLE target is D0:18:08:01:02:C8. The default BlueZ backend waits for a fresh advertisement, then reconnects on failure.

Use `bash install.sh --autostart --direct-ble` on a Pi 4 using the integrated controller if its BlueZ link is unstable. Boucan takes exclusive control of `hci0` while open and hands it back to BlueZ on close. USB input devices and the MPPT serial connection continue to work. In this mode, use **Sync history** in the History view to request an onboard history download.

Live data is saved under ~/.local/share/boucan-battery-monitor/data/monitor-v2.sqlite.
Both discharge plots are smoothed between measured points, with gaps for missing observations. 24-hour values are minute averages; 60-second values are individual readings. Positive plotted current means discharge. No invented offline data.
Journal records are read-only and saved persistently; export is from the History view.
Alarm mapping uses D2 register 0x3A-0x3D byte order documented in https://github.com/fl4p/batmon-ha/blob/master/doc/dev/DALY_PROTOCOL.md. Unknown bits are explicitly identified. Journal parsing follows the Android edition.
MOS control is manual, confirmed and checked by status readback; no automatic writes. This protocol is not verified on every firmware.

## Tableau de bord énergie

Le tableau de bord s’ouvre en plein écran et se lance au démarrage de la session graphique avec `bash install.sh --autostart`. Les détails BMS et le journal restent accessibles depuis la barre du haut.

Le MP3749 est lu à 115200 bauds, adresse 1, via un adaptateur USB–RS485. L’application privilégie un adaptateur FTDI unique. Pour choisir un port précis, lancer `BOUCAN_MPPT_PORT=/dev/serial/by-id/<identifiant> ~/.local/bin/boucan-monitor`. Le compte doit avoir accès au port série, généralement via le groupe `dialout`.

Le tableau de bord suit le trajet Solar → MPPT → Battery. Entre les appareils, il affiche l'écart puissance de sortie MPPT moins puissance photovoltaïque, puis l'écart tension MPPT moins tension BMS et sa moyenne glissante sur dix minutes. Les deux tensions sont comparées lorsque leurs relevés sont espacés de quatre secondes au maximum. L'historique du SOC couvre les trois derniers jours, avec des interruptions quand les mesures manquent.

Les réglages du régulateur sont lus et relus selon le protocole utilisé dans l’application Windows. Toute écriture demande une confirmation.
