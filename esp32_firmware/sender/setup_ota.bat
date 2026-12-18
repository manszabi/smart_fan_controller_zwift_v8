@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
set "RESULT=1"
set "PY=..\.venv\Scripts\python.exe"
if exist "%PY%" goto check
if exist "..\.venv" (
    echo A letezo .venv mappa nem hasznalhato. Ellenorizd az eleresi utat.
    goto finish
)
echo Helyi Python-kornyezet letrehozasa a firmware mappajaban...
py -3 -c "import sys; sys.exit(sys.version_info < (3,10))" >nul 2>&1
if not errorlevel 1 (
    py -3 -m venv "..\.venv"
) else (
    python -c "import sys; sys.exit(sys.version_info < (3,10))" >nul 2>&1
    if errorlevel 1 goto python_error
    python -m venv "..\.venv"
)
if errorlevel 1 goto python_error

:check
"%PY%" -c "import sys; print(sys.executable); sys.exit(sys.version_info < (3,10))"
if errorlevel 1 goto python_error
"%PY%" -c "from bleak import BleakClient, BleakScanner" >nul 2>&1
if not errorlevel 1 goto ready
echo A bleak telepitese a helyi kornyezetbe...
"%PY%" -m pip install "bleak>=3.1.0"
if errorlevel 1 goto finish
"%PY%" -c "from bleak import BleakClient, BleakScanner"
if errorlevel 1 goto finish

:ready
echo OK - bleak. A telepites kesz. Feltoltes nem indult.
set "RESULT=0"
goto finish

:python_error
echo Mukodo Python 3.10 vagy ujabb es venv szukseges.
:finish
if not "%RESULT%"=="0" echo A telepites sikertelen. Ellenorizd a fenti hibauzenetet.
popd
pause
endlocal & exit /b %RESULT%
