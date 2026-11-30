@echo off
setlocal EnableExtensions
chcp 65001 >nul 2>&1
cd /d "%~dp0"
title Smart Fan Controller

:: Check venv exists
if not exist ".venv\Scripts\python.exe" (
    echo [HIBA] Virtualis kornyezet nem talalhato!
    echo        Futtasd eloszor: setup_windows.bat
    pause
    exit /b 1
)

:: A venv Pythonjat kozvetlenul hivjuk - nem kell activate.bat
".venv\Scripts\python.exe" zwift_fan_controller.py %*
set "RC=%errorlevel%"
if not "%RC%"=="0" pause
endlocal & exit /b %RC%
