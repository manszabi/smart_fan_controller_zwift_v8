@echo off
setlocal
cd /d "%~dp0" || exit /b 1
go build -trimpath -ldflags="-s -w" -o SmartFan-Go.exe . || goto :failed
if not exist "settings.json" (
    copy "settings.example.json" "settings.json" >nul || goto :failed
)
echo SmartFan-Go.exe OK
echo Demo.bat
exit /b 0
:failed
echo Build failed.
pause
exit /b 1
