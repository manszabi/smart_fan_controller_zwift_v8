@echo off
setlocal EnableExtensions
cd /d "%~dp0"
:: A projekt .venv-jet hasznaljuk (abban van a bleak), ha letezik;
:: kulonben a py launcher legfrissebb Pythonjat.
set "PY=py -3"
if exist "..\..\.venv\Scripts\python.exe" set "PY=..\..\.venv\Scripts\python.exe"
:: Allitsd at a sajat eszkozod BLE cimere (lasd: python discover.py)
%PY% ota.py "d4:f9:8d:03:6d:6a" "firmware.bin"
pause
endlocal
