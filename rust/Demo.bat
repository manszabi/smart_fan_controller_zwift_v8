@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
"SmartFan-Rust.exe" --demo
if errorlevel 1 pause
