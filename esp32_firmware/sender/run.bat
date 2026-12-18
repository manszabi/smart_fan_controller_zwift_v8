@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
set "OTA_RESULT=1"
set "PY=..\.venv\Scripts\python.exe"
if exist "%PY%" goto launch
if exist "..\..\smart_fan_controller\__init__.py" if exist "..\..\.venv\Scripts\python.exe" set "PY=..\..\.venv\Scripts\python.exe"
if exist "%PY%" goto launch
set "PY=py -3"
py -3 -c "import sys" >nul 2>&1
if errorlevel 1 set "PY=python"
:launch
%PY% -c "import sys; print(sys.executable); from bleak import BleakClient, BleakScanner" 2>nul
if errorlevel 1 (
    echo A Python vagy a bleak nem elerheto. Futtasd a setup_ota.bat fajlt.
    goto finish
)
:: Allitsd at a sajat eszkozod BLE cimere (lasd: python discover.py)
:: es a firmware BLE_AUTH_PIN-jere (firmware 7.19.0+ PIN nelkul nem fogad OTA-t)
set "PIN=123456"
%PY% ota.py "d4:f9:8d:03:6d:6a" "firmware.bin" --pin "%PIN%"
set "OTA_RESULT=%ERRORLEVEL%"
:finish
popd
pause
endlocal & exit /b %OTA_RESULT%
