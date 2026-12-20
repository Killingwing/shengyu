@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" -B studio.py
) else if exist "..\apps\AstrBot\.venv\Scripts\pythonw.exe" (
    start "" "..\apps\AstrBot\.venv\Scripts\pythonw.exe" -B studio.py
) else (
    echo Set up the Python environment as described in README.md.
    pause
)
