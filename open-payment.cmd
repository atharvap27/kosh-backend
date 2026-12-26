@echo off
rem For trying payments and table codes on the laptop: copy the QR code with Windows + Shift + S, then open this file.
cd /d "%~dp0"
uv run --quiet --no-project --with opencv-python-headless==4.* --with pillow==12.* python tools\open_payment.py || pause
