@echo off
title SwitchHub Daemon (http://127.0.0.1:18765)
cd /d "%~dp0"
start "" "http://127.0.0.1:18765/"
python "%~dp0switchctl.py" serve
pause
