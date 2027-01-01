@echo off
rem Double-click to open the WebPilot Deck (after scripts\install.ps1).
cd /d "%~dp0"
".venv\Scripts\webpilot.exe" deck %*
if errorlevel 1 pause
