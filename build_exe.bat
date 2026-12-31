@echo off
setlocal EnableExtensions
chcp 65001 >nul 2>&1
cd /d "%~dp0"
title Smart Fan Controller - Build EXE

echo ========================================
echo  Smart Fan Controller - Build EXE
echo ========================================
echo.

:: A venv Pythonjat kozvetlenul hivjuk (nem activate.bat): igy a build
:: biztosan a .venv csomagjaival fut, akkor is, ha a PATH-on mas Python van.
set "VENV_PY=.venv\Scripts\python.exe"
if not exist "%VENV_PY%" (
    echo [HIBA] Virtualis kornyezet nem talalhato!
    echo        Futtasd eloszor: setup_windows.bat
    goto :fail
)

for /f "delims=" %%v in ('%VENV_PY% -c "import platform; print(platform.python_version())"') do set "PYVER=%%v"
echo [OK] Python a .venv-ben: %PYVER%

:: Build-eszkozok mindig a legfrissebb kompatibilis verzioval: a
:: pyinstaller-hooks-contrib hozza a PySide6 / bleak / pywin32 hookokat,
:: egy regi hooks-csomag a friss PySide6-tal hianyos exe-t epithet.
echo.
echo PyInstaller es hookok frissitese...
%VENV_PY% -m pip install --upgrade "pyinstaller>=6.22" "pyinstaller-hooks-contrib>=2026.10"
if errorlevel 1 (
    echo [HIBA] PyInstaller telepitese sikertelen!
    goto :fail
)

:: A futasidoju fuggosegek megletenek ellenorzese - a hianyzo csomag nem
:: buktatja a buildet, csak csendben kimarad az exe-bol (pl. HUD nelkul).
%VENV_PY% -c "import bleak, openant, requests, PySide6, pywinauto" >nul 2>&1
if errorlevel 1 (
    echo.
    echo Hianyzo fuggoseg - requirements.txt telepitese...
    %VENV_PY% -m pip install --upgrade -r requirements.txt
    if errorlevel 1 (
        echo [HIBA] Fuggosegek telepitese sikertelen! Futtasd: setup_windows.bat
        goto :fail
    )
)

echo.
echo Build inditas...
echo.
:: --clean: a korabbi build cache eldobasa - Python- vagy csomagfrissites
:: utan a regi cache hibas/vegyes exe-t eredmenyezhet.
%VENV_PY% -m PyInstaller smart_fan_controller.spec --noconfirm --clean
if errorlevel 1 (
    echo.
    echo [HIBA] Build sikertelen!
    goto :fail
)

if not exist "dist\SmartFanController\SmartFanController.exe" (
    echo [HIBA] A SmartFanController.exe nem jott letre!
    goto :fail
)
if not exist "dist\SmartFanController\zwift_api_polling.exe" (
    echo [HIBA] A zwift_api_polling.exe nem jott letre!
    goto :fail
)

:: Settings masolasa a dist-be (a Zwift API beallitasok is ebben a fajlban
:: vannak, a "zwift_api" szekcioban). Egy mar meglevo dist\...\settings.json
:: NEM irodik felul.
echo.
echo Settings fajl masolasa...
if exist "dist\SmartFanController\settings.json" (
    echo [OK] dist\SmartFanController\settings.json mar letezik - nem irtam felul
) else if exist "settings.json" (
    copy /y settings.json "dist\SmartFanController\settings.json" >nul
    echo [OK] settings.json masolva
    echo [FIGYELEM] A sajat PIN-kodod es Zwift jelszavad is benne lehet.
    echo            Ha a mappat masnak adod, elotte torold belole a settings.json-t.
) else (
    copy /y settings.example.json "dist\SmartFanController\settings.json" >nul
    echo [OK] settings.example.json masolva settings.json neven
)

echo.
echo ========================================
echo  Build kesz!
echo ========================================
echo.
echo Az exe-k itt talalhatok:
echo   dist\SmartFanController\SmartFanController.exe
echo   dist\SmartFanController\zwift_api_polling.exe
echo.
echo A teljes dist\SmartFanController mappat masold oda,
echo ahol hasznalni szeretned. A settings.json-t szerkeszd
echo a sajat beallitasaiddal.
echo.
echo Megjegyzes: az alairatlan exe-nel a SmartScreen elso inditaskor
echo figyelmeztethet - "Tovabbi informacio" - "Futtatas mindenkeppen".
echo Bekapcsolt Smart App Control mellett a Windows 11 az alairatlan exe-t
echo teljesen blokkolhatja - ilyenkor futtasd forrasbol: run.bat
echo.
pause
endlocal
exit /b 0

:fail
echo.
pause
endlocal
exit /b 1
