#!/bin/bash
# Double-click to build HotspotMonitor.app (macOS). Needs Python 3 + internet once (pip).
cd "$(dirname "$0")"
PY=python3
command -v $PY >/dev/null 2>&1 || { echo "Python 3 not found. Install it from https://www.python.org/downloads/macos/"; read -n1 -p "Press any key..."; exit 1; }
$PY -m pip install --upgrade pip pyinstaller pillow pywebview || { echo "pip failed - check the internet connection."; read -n1 -p "Press any key..."; exit 1; }
$PY -m PyInstaller --noconfirm --clean --windowed --name HotspotMonitor \
  --hidden-import qrmini --hidden-import wgkeys --hidden-import rossetup --hidden-import wa_web --hidden-import webview --hidden-import PIL.ImageTk hotspot_monitor.py || { echo "Build failed."; read -n1 -p "Press any key..."; exit 1; }
# remove quarantine flag so the app opens on this Mac
xattr -cr dist/HotspotMonitor.app 2>/dev/null
echo; echo "Done: $(pwd)/dist/HotspotMonitor.app  (drag it to Applications)"
open dist
read -n1 -p "Press any key..."
