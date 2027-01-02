@echo off
setlocal
cd /d "%~dp0" || exit /b 1
cargo build --release --locked || goto :failed
copy /Y "target\release\smart-fan.exe" "SmartFan-Rust.exe" >nul || goto :failed
if not exist "settings.json" (
    copy "settings.example.json" "settings.json" >nul || goto :failed
)
echo SmartFan-Rust.exe OK
echo Demo.bat
exit /b 0
:failed
echo Build failed.
pause
exit /b 1
