#!/bin/bash
# Double-click to run Hotspot Monitor on macOS (needs Python 3 with Tk: python.org installer recommended).
cd "$(dirname "$0")"
if ! command -v python3 >/dev/null 2>&1; then
  osascript -e 'display dialog "Python 3 غير مثبت. نزّله من python.org ثم أعد التشغيل." buttons {"OK"}' >/dev/null 2>&1
  echo "Python 3 not found. Install it from https://www.python.org/downloads/macos/"; exit 1
fi
python3 -c "import tkinter" 2>/dev/null || { echo "tkinter missing. Install Python from python.org (it includes Tk), or: brew install python-tk"; read -n1 -p "Press any key..."; exit 1; }
python3 hotspot_monitor.py
