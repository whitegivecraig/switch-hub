@echo off
setlocal
set "PATH=C:\Python312;C:\Python312\Scripts;C:\Python312\Lib\site-packages\pywin32_system32;C:\host_roaming\Python\Python312\Scripts;C:\magpie;%PATH%"
set "PYTHONPATH=C:\switch;C:\host_roaming\Python\Python312\site-packages"
set "PYTHONUTF8=1"
set "MAGPIE_CLI=C:\magpie\magpie-cli.exe"
set "SWITCH_HUB_HOST=0.0.0.0"
if "%SWITCH_WORKDIR_MAP%"=="" (
    set "SWITCH_WORKDIR_MAP=d:\switch=C:\switch"
    if exist "C:\host_d" set "SWITCH_WORKDIR_MAP=d:\switch=C:\switch;D:\=C:\host_d"
)

for %%D in (WorkBuddy Qoder com.qoder.app.stable com.qodercn.app.stable "Trae CN" Trae "TRAE SOLO CN" codearts "CodeBuddy CN" @deepseek-ai MiniMax kimi-desktop ZCode CherryStudio) do (
    if exist "C:\host_roaming\%%~D" if not exist "%APPDATA%\%%~D" (
        mklink /J "%APPDATA%\%%~D" "C:\host_roaming\%%~D" >nul 2>&1
    )
)

for /f %%i in ('C:\Python312\python.exe -c "import socket; s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); s.connect(('8.8.8.8',80)); print(s.getsockname()[0]); s.close()" 2^>nul') do set "SANDBOX_IP=%%i"
if not "%SANDBOX_IP%"=="" set "SWITCH_ALLOWED_HOSTS=%SANDBOX_IP%"

if "%SWITCH_HUB_TOKEN%"=="" (
    for /f %%i in ('C:\Python312\python.exe -c "import secrets; print(secrets.token_urlsafe(18))"') do set "SWITCH_HUB_TOKEN=%%i"
)

C:\Python312\python.exe -c "import json, os, pathlib; p=pathlib.Path(r'C:\switch\data\sandbox_info.json'); p.parent.mkdir(parents=True, exist_ok=True); ip=os.environ.get('SANDBOX_IP',''); p.write_text(json.dumps({'ip': ip, 'host_url': f'http://{ip}:18765' if ip else '', 'token': os.environ['SWITCH_HUB_TOKEN']}, indent=2), encoding='utf-8')"

netsh advfirewall firewall add rule name="SwitchHub" dir=in action=allow protocol=TCP localport=18765 >nul 2>&1
start "" /min C:\magpie\magpie-cli.exe web --no-open --gateway
timeout /t 2 /nobreak >nul

echo ==================================================
echo SwitchHub Sandbox Daemon
echo Local UI : http://127.0.0.1:18765
if not "%SANDBOX_IP%"=="" echo Host URL : http://%SANDBOX_IP%:18765
echo Token    : %SWITCH_HUB_TOKEN%
echo ==================================================

cd /d C:\switch
if exist "C:\switch\gui.py" (
    C:\Python312\python.exe C:\switch\gui.py
) else (
    "C:\switch\gui.exe"
)
pause
