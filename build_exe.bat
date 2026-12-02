@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
echo ==== Hotspot Monitor - build EXE ====

where py >nul 2>nul && (set PY=py -3) || (where python >nul 2>nul && (set PY=python) || (set PY=))
if "%PY%"=="" (
  echo Python 3 is not installed. Install it from https://www.python.org/downloads/ and tick "Add Python to PATH", then run this file again.
  pause & exit /b 1
)

%PY% -m pip install --upgrade pip pyinstaller pillow pywebview
if errorlevel 1 ( echo pip failed - check the internet connection. & pause & exit /b 1 )

%PY% -m PyInstaller --noconfirm --clean --noconsole --onefile --name HotspotMonitor --hidden-import qrmini --hidden-import wgkeys --hidden-import rossetup --hidden-import wa_web --hidden-import webview --hidden-import PIL.ImageTk hotspot_monitor.py
if errorlevel 1 ( echo Build failed. & pause & exit /b 1 )

echo.
echo Done: %~dp0dist\HotspotMonitor.exe
explorer "%~dp0dist"
pause
