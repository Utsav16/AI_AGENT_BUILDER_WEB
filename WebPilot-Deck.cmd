@echo off
rem Double-click to open the WebPilot Deck (installed by get.ps1 or scripts\install.ps1).
cd /d "%~dp0"
".venv\Scripts\webpilot.exe" up %*
if errorlevel 1 pause
