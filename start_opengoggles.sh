#!/usr/bin/env bash
# OpenGoggles launcher for Linux.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$REPO_DIR"

# Prefer a local virtualenv if present (recommended on PEP 668 distros).
if [ -x "$REPO_DIR/.venv/bin/python3" ]; then
  PYEXE="$REPO_DIR/.venv/bin/python3"
elif command -v python3 >/dev/null 2>&1; then
  PYEXE="$(command -v python3)"
else
  echo "Python 3 was not found. Install python3 and try again." >&2
  exit 1
fi

if [ -z "${ADB:-}" ] && ! command -v adb >/dev/null 2>&1; then
  echo "adb was not found on PATH (and \$ADB is not set)." >&2
  echo "Install Android platform-tools first, e.g.:" >&2
  echo "  Debian/Ubuntu: sudo apt install adb" >&2
  echo "  Fedora:        sudo dnf install android-tools" >&2
  echo "  Arch:          sudo pacman -S android-tools" >&2
  exit 1
fi

if ! "$PYEXE" -c "import usb.core, webview" >/dev/null 2>&1; then
  echo "Missing Python dependencies (pyusb and/or pywebview) for $PYEXE." >&2
  echo "Set up a local virtualenv with system GTK/WebKit bindings:" >&2
  echo "  python3 -m venv --system-site-packages .venv" >&2
  echo "  .venv/bin/pip install pyusb pywebview" >&2
  exit 1
fi

if [ ! -f /etc/udev/rules.d/99-dji-goggles.rules ]; then
  echo "Note: /etc/udev/rules.d/99-dji-goggles.rules is not installed." >&2
  echo "If USB permission is denied, install it once:" >&2
  echo "  sudo cp linux/99-dji-goggles.rules /etc/udev/rules.d/" >&2
  echo "  sudo udevadm control --reload-rules && sudo udevadm trigger" >&2
fi

# Work around WebKit2GTK DMA-BUF/GBM rendering failures on NVIDIA / xrdp / VMs
# (blank window with "Failed to create GBM buffer" / "nv_gbm_create_device_native").
export WEBKIT_DISABLE_DMABUF_RENDERER="${WEBKIT_DISABLE_DMABUF_RENDERER:-1}"

exec "$PYEXE" app/goggles_gui.py "$@"
