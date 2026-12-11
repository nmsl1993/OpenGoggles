# OpenGoggles

**One-click persistent root + analog 5.8 GHz FPV + a proper menu for the DJI Goggles 3.**

Built by **Sluggy** — ☕ [buymeacoffee.com/sluggy](https://buymeacoffee.com/sluggy)

<table>
  <tr>
    <td align="center"><img src="docs/screenshot-gui.png" width="460" alt="OpenGoggles installer GUI"></td>
    <td align="center"><img src="docs/screenshot-channels.png" width="460" alt="OpenGoggles menu — CHANNELS tab"></td>
  </tr>
  <tr>
    <td align="center"><i>The installer GUI</i></td>
    <td align="center"><i>The OpenGoggles menu on the goggles</i></td>
  </tr>
</table>

## Quick start

### Windows

**Before you start:** a Windows PC, Python 3.9+ (`pip install pyusb pywebview`),
DJI Assistant 2 installed (it provides the USB drivers), and goggles on firmware
**v01.00.1600**.

1. **Download everything** — green **Code** button → **Download ZIP**, then extract the folder anywhere.
2. **Run the installer** — double-click **`Start OpenGoggles.bat`**.
3. **Follow the GUI** — plug in and power the goggles, click **Root Goggles**,
   wait for the verify step, then click **Install Analog FPV + OpenGoggles Menu**.
4. **On the goggles** — hold the **BACK** button to open the menu.

### Linux

**Before you start:** Python 3.9+, `adb`, `libusb-1.0`, GTK/WebKit2GTK (or Qt)
for `pywebview`, and goggles already on firmware **v01.00.1600** (DJI Assistant 2
is not needed for USB drivers on Linux, only if you need to update firmware).

1. **Install system packages:**
   - Debian / Ubuntu:
     `sudo apt install adb libusb-1.0-0 python3-venv python3-gi gir1.2-webkit2-4.1`
   - Fedora:
     `sudo dnf install android-tools libusb1 python3-gobject webkit2gtk4.1`
   - Arch:
     `sudo pacman -S android-tools libusb python-gobject webkit2gtk-4.1`
2. **Install the udev rule** (allows non-root USB + ADB access to the goggles):
   ```bash
   sudo cp linux/99-dji-goggles.rules /etc/udev/rules.d/
   sudo udevadm control --reload-rules && sudo udevadm trigger
   ```
   Unplug and replug the goggles afterwards.
3. **Create a virtualenv and install Python deps** (`--system-site-packages` keeps system GTK/WebKit bindings visible):
   ```bash
   python3 -m venv --system-site-packages .venv
   .venv/bin/pip install pyusb pywebview
   ```
4. **Run the installer:**
   ```bash
   ./start_opengoggles.sh
   ```
5. **Follow the GUI** — plug in and power the goggles, click **Root Goggles**,
   wait for the verify step, then click **Install Analog FPV + OpenGoggles Menu**.
6. **On the goggles** — hold the **BACK** button to open the menu.

That's the whole thing. No PC needed afterwards: every power cycle the goggles
re-hook their own modem and re-open the menu automatically.

*For use on hardware you own. No warranty — you are responsible for your own goggles.*

## Using the menu

- **Hold BACK** opens the menu. A tap on BACK closes it again.
- **UP / DOWN** move through rows and zones. On CHANNELS, UP climbs the band strip (A-X), then the tabs.
- **LEFT / RIGHT** switch tabs and tune band, channel and values. The D-PAD L/R setting swaps them.
- **CHANNELS** — pick band (A-X) and channel 1-8 with the MHz readout. AUTO SEARCH scans for an active VTX.
- **SYSTEM** — MODE / BACK TO DIGITAL toggles analog vs digital. Also D-PAD swap, sounds, DVR, stats and mods.
- **RADIO** — antenna, route, gain, standard and fine tune for the receiver chain.
- **PICTURE** — brightness, contrast, saturation, theme, background and presets.

![OpenGoggles menu — tab zone focused](docs/screenshot-tabs.png)

## What each button does

| Button | What it does |
|---|---|
| **Root Goggles** | Session ADB over the DUML diagnostic handshake, SELinux permissive (guarded devmem), deploys the boot payload into the stock `upgrade_test` saved-command path, arms the self-rearming trigger, reboots and verifies. |
| **Install Analog FPV + OpenGoggles Menu** | Checks firmware, pushes the analog runtime, runs the on-device modem bring-up, installs the mods + themes, restarts the UI under the mod loader and arms boot autostart. |
| **Unroot / Restore Stock** | Two-click confirm. Stops analog, deletes every file the installers wrote, restores the stock UI and disarms the boot trigger. Power-cycle once afterwards. |

## How persistence works

- The analog hook runs in the modem's **RAM**, never in its flash: power off and
  the modem is stock again, until the boot payload re-injects the hook
  automatically a few seconds into the next boot. Nothing is ever written to
  modem firmware, so removing the payload always leaves clean stock goggles.
- Every boot the stock `upgrade_test` saved-command path runs `persist.sh`:
  SELinux flip, self re-arm, UI mod swap and the on-device modem bring-up.
- Don't power-cycle within ~8 s of boot — the re-arm subshell writes the trigger
  after that window.
- A factory reset or firmware update wipes `/cache`; run the installer again.
- While the GUI is open it reconnects by itself after every power cycle (DUML
  handshake retry, logged in the console card).

## Firmware

The analog hook and staged modem images are built and verified against
**v01.00.1600 (build 38460)** only. On any other build the GUI disables the
analog button and points you at DJI Assistant 2 to update first.

## Repo layout

| Path | Purpose |
|---|---|
| `Start OpenGoggles.bat` | Double-click launcher (Windows) |
| `start_opengoggles.sh` | Launcher script (Linux) |
| `linux/` | udev rules (`99-dji-goggles.rules`) for non-root USB & ADB access |
| `app/` | GUI, install/unroot pipeline, DUML handshake, boot payload, `libusb0.dll` |
| `analog_bundle/` | Everything the install button pushes: tools, hook, daemon, mods, themes |
| `docs/` | Screenshots |

## Credits

**Original work (this repo).** The persistent root and boot-persistence
mechanism — stock `upgrade_test` saved-command payload, self-rearming trigger,
guarded SELinux flip, M7 modem hook and on-device bring-up for fw v01.00.1600 —
plus the one-click GUI installer and the OpenGoggles menu redesign and themes,
are all original work. The persistent root was developed independently, before
this project was aware of OpenDJI.

**From [OpenDJI](https://github.com/lap87/OpenDJI) by LAP87 (MIT).** The analog
portion builds on their Sparrow2 SDR stack (`die_probe`, `s2_usb3_ctl`,
`s2_sdr_daemon`), the on-device UI mod framework (loader + display / input /
sdr-view mods) and the `analog-menu` mod the OpenGoggles menu builds on. Full
component list and licenses: see `THIRD-PARTY.md`.

## License

MIT — see `LICENSE`. Third-party components are attributed in `THIRD-PARTY.md`.