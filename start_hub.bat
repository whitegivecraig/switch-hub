@echo off
setlocal
title SwitchHub Daemon (http://127.0.0.1:18765)
cd /d "%~dp0"

if "%SWITCH_HUB_TOKEN%"=="" (
    if exist "%~dp0.env" (
        for /f "usebackq tokens=1,* delims==" %%A in ("%~dp0.env") do (
            if /i "%%A"=="SWITCH_HUB_TOKEN" if not "%%B"=="" set "SWITCH_HUB_TOKEN=%%B"
        )
    )
)
if "%SWITCH_HUB_TOKEN%"=="" (
    for /f %%i in ('python -c "import secrets; print(secrets.token_urlsafe(18))"') do set "SWITCH_HUB_TOKEN=%%i"
    echo [SwitchHub] Generated temporary SWITCH_HUB_TOKEN: %SWITCH_HUB_TOKEN%
)

start "" "http://127.0.0.1:18765/"
python "%~dp0switchctl.py" serve
pause
