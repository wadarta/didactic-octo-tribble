@echo off
cd /d "%~dp0"
where pythonw >nul 2>nul && (start "" pythonw hotspot_monitor.py) || (py -3w hotspot_monitor.py)
