@echo off
setlocal EnableExtensions DisableDelayedExpansion
:: MODE=ota (feltoltes), debug (kereses es feltoltes), scan (csak kereses)
set "MODE=ota"
set "ADDRESS=d4:f9:8d:03:6d:6a"
set "IMAGE=firmware.bin"
set "PIN=123456"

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
if not "%~2"=="" goto invalid
if /i "%~1"=="--scan" goto scan
if /i "%~1"=="--debug" goto debug
if not "%~1"=="" goto invalid
if /i "%MODE%"=="scan" goto scan
if /i "%MODE%"=="debug" goto debug
if /i not "%MODE%"=="ota" goto invalid
%PY% ota.py "%ADDRESS%" "%IMAGE%" --pin "%PIN%"
goto result
:debug
%PY% ota.py --debug "%ADDRESS%" "%IMAGE%" --pin "%PIN%"
goto result
:scan
if not defined ADDRESS goto scan_all
%PY% ota.py --scan "%ADDRESS%"
goto result
:scan_all
%PY% ota.py --scan
goto result
:invalid
echo Hasznalat: run.bat [--scan vagy --debug]. MODE: ota, debug vagy scan.
set "OTA_RESULT=2"
goto finish
:result
set "OTA_RESULT=%ERRORLEVEL%"
:finish
popd
pause
endlocal & exit /b %OTA_RESULT%
