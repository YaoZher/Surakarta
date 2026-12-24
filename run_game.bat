@echo off
setlocal
cd /d "%~dp0"
set "PYTHONDONTWRITEBYTECODE=1"
set "SURAKARTA_PAPER_OPENING_ORDERING=1"
set "SURAKARTA_DEFENSIVE_EXTENSION_LIMIT=0"
set "SURAKARTA_REPLY_CAPTURE_PENALTY_SCALE=1.0"
set "SURAKARTA_OPENING_BOOK="
set "PY=python"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
"%PY%" -B -c "import pygame, websockets, arabic_reshaper, bidi" >nul 2>&1
if not errorlevel 1 goto play

choice /M "Set up a local .venv and install the dependencies in requirements.txt"
if errorlevel 2 exit /b 1
if not exist ".venv\Scripts\python.exe" py -3.12 -m venv .venv
if not exist ".venv\Scripts\python.exe" py -3 -m venv .venv
if not exist ".venv\Scripts\python.exe" python -m venv .venv
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" goto failed
"%PY%" -m pip install -r requirements.txt
if errorlevel 1 goto failed

:play
"%PY%" -B main.py
if not errorlevel 1 exit /b 0
:failed
echo Check Python 3.10+ and the dependencies in requirements.txt.
pause
exit /b 1
