@echo off
setlocal EnableExtensions
chcp 65001 >nul 2>&1
cd /d "%~dp0"
title Smart Fan Controller - Windows Setup

echo ========================================
echo  Smart Fan Controller - Windows Setup
echo ========================================
echo.

:: ---------------------------------------------------------------------
:: Python kivalasztasa
::   1. py launcher, Python 3.15 (ajanlott)
::   2. py launcher, a legfrissebb telepitett 3.x
::   3. "python" a PATH-on
:: A "python" a Microsoft Store alias-stubra is mutathat (ami csak a
:: Store-t nyitja meg) - ezert mindegyik jeloltet tenyleges futtatassal
:: ellenorizzuk, nem eleg a "where python".
:: ---------------------------------------------------------------------
set "PY="
py -3.15 -c "import sys" >nul 2>&1 && set "PY=py -3.15"
if not defined PY py -3 -c "import sys" >nul 2>&1 && set "PY=py -3"
if not defined PY python -c "import sys" >nul 2>&1 && set "PY=python"

if not defined PY (
    echo [HIBA] Python nem talalhato!
    echo        Ajanlott: Python 3.15 - telepites Windows 11-en:
    echo          winget install 9NQ7512CXL7T
    echo          py install 3.15
    echo        vagy: https://www.python.org/downloads/windows/
    goto :fail
)

for /f "delims=" %%v in ('%PY% -c "import platform; print(platform.python_version())"') do set "PYVER=%%v"
for /f "delims=" %%v in ('%PY% -c "import sys; print(*sys.version_info[:2], sep=chr(46))"') do set "PYMM=%%v"
echo [OK] Python: %PYVER%  [%PY%]

%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)"
if errorlevel 1 (
    echo [HIBA] Legalabb Python 3.11 szukseges, ajanlott a 3.15.
    echo        Telepites: winget install 9NQ7512CXL7T
    echo                   py install 3.15
    goto :fail
)
%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 15) else 1)"
if errorlevel 1 (
    echo [INFO] Mukodik, de ajanlott a Python 3.15: py install 3.15
)
%PY% -c "import sys; sys.exit(0 if sys.version_info < (3, 16) else 1)"
if errorlevel 1 (
    echo [FIGYELEM] A PySide6 HUD es a PyInstaller jelenleg legfeljebb a
    echo            Python 3.15-ot tamogatja - ajanlott: py -3.15
)

:: ---------------------------------------------------------------------
:: Virtualis kornyezet
:: Egy mas Python-verzioval keszult - vagy a Python frissitese/eltavolitasa
:: miatt mar nem futo - .venv csendben rossz csomagokat adna, ezert ilyenkor
:: ujraepitjuk. A .venv csak generalt tartalom, a beallitasokat nem erinti.
:: (A VENV_PY szandekosan relativ es idezojel nelkuli: a for /f parancsban
:: az idezojellel kezdodo parancsot a cmd /c hibasan csonkitana.)
:: ---------------------------------------------------------------------
set "VENV_PY=.venv\Scripts\python.exe"
if exist "%VENV_PY%" call :check_venv

if not exist "%VENV_PY%" (
    echo.
    echo Virtualis kornyezet letrehozasa...
    %PY% -m venv .venv
    if errorlevel 1 (
        echo [HIBA] Virtualis kornyezet letrehozasa sikertelen!
        goto :fail
    )
    echo [OK] .venv letrehozva
) else (
    echo [OK] .venv mar letezik
)

:: ---------------------------------------------------------------------
:: Fuggosegek - mindig a legfrissebb kompatibilis verziok (--upgrade)
:: ---------------------------------------------------------------------
echo.
echo pip frissitese...
%VENV_PY% -m pip install --upgrade pip
if errorlevel 1 (
    echo [FIGYELEM] pip frissitese sikertelen - folytatas a meglevo pip-pel
)

echo.
echo Fuggosegek telepitese/frissitese: bleak, openant, requests, pywinauto, PySide6...
%VENV_PY% -m pip install --upgrade -r requirements.txt
if errorlevel 1 (
    echo [HIBA] Fuggosegek telepitese sikertelen!
    echo        Ellenorizd az internetkapcsolatot, es hogy a Python verzio
    echo        tamogatott-e - PySide6: legfeljebb Python 3.15.
    goto :fail
)
echo [OK] Fuggosegek telepitve

echo.
echo PyInstaller telepitese/frissitese - exe buildhez...
%VENV_PY% -m pip install --upgrade "pyinstaller>=6.22" "pyinstaller-hooks-contrib>=2026.10"
if errorlevel 1 (
    echo [FIGYELEM] PyInstaller telepitese sikertelen - az exe build nem lesz elerheto
) else (
    echo [OK] PyInstaller telepitve
)

:: ---------------------------------------------------------------------
:: settings.json
:: ---------------------------------------------------------------------
echo.
if exist "settings.json" (
    echo [OK] settings.json mar letezik
    goto :done
)
echo [INFO] settings.json nem talalhato, a settings.example.json masolasa...
copy /y settings.example.json settings.json >nul 2>&1
if not exist "settings.json" (
    echo [FIGYELEM] Nem sikerult masolni. Hozd letre manualisan a settings.json-t!
    goto :done
)
echo [OK] settings.json letrehozva - szerkeszd a sajat beallitasaiddal!
echo      Zwift forrashoz: "power_source": "zwiftudp" es a "zwift_api"
echo      szekcioban a Zwift felhasznalonev/jelszo.
echo      Kommentezett referencia: settings.example.jsonc

:done
echo.
echo ========================================
echo  Telepites kesz!
echo ========================================
echo.
echo Inditas:        run.bat
echo EXE buildelese: build_exe.bat
echo.
pause
endlocal
exit /b 0

:fail
echo.
pause
endlocal
exit /b 1

:: ---------------------------------------------------------------------
:: A meglevo .venv ellenorzese: ha nem futtathato, vagy mas Python
:: minor-verzioval keszult, mint a kivalasztott, ujraepitjuk.
:: ---------------------------------------------------------------------
:check_venv
set "VENVMM="
for /f "delims=" %%v in ('%VENV_PY% -c "import sys; print(*sys.version_info[:2], sep=chr(46))" 2^>nul') do set "VENVMM=%%v"
if not defined VENVMM (
    echo [INFO] A meglevo .venv nem futtathato - ujraepites...
    rmdir /s /q .venv
    exit /b 0
)
if not "%VENVMM%"=="%PYMM%" (
    echo [INFO] A .venv Python %VENVMM% verzioval keszult, a kivalasztott: %PYMM%
    echo        - a .venv ujraepitese...
    rmdir /s /q .venv
)
exit /b 0
