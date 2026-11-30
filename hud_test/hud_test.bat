@echo off
chcp 65001 >nul 2>&1
title HUD Teszt

:: A projekt gyökeréből indítjuk (a .bat a hud_test\ mappában van)
cd /d "%~dp0.."

:: Check venv exists
if not exist ".venv\Scripts\python.exe" (
    echo [HIBA] Virtualis kornyezet nem talalhato!
    echo        Futtasd eloszor: setup_windows.bat
    pause
    exit /b 1
)

:: A venv Pythonjat kozvetlenul hivjuk - nem kell activate.bat
".venv\Scripts\python.exe" hud_test\run_hud_test.py %*
if errorlevel 1 pause
