@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
"SmartFan-Go.exe" --dry-run --settings settings.json
if errorlevel 1 pause
