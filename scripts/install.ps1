# WebPilot installer for Windows (PowerShell):  powershell -ExecutionPolicy Bypass -File scripts\install.ps1
# Creates .venv, installs WebPilot with its extras, makes sure a Chromium-based browser is available,
# and runs `webpilot doctor`. It installs nothing outside this folder (Playwright's browser cache aside).
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
if (-not (Get-Command python -ErrorAction SilentlyContinue)) { throw "Python 3.11+ is needed: https://www.python.org/downloads/" }
python -m venv .venv
& .\.venv\Scripts\python.exe -m pip install --upgrade pip --quiet
& .\.venv\Scripts\python.exe -m pip install -e ".[all]" --quiet
$edge = Test-Path "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe"
if (-not $edge) { & .\.venv\Scripts\python.exe -m playwright install chromium }
& .\.venv\Scripts\webpilot.exe doctor
Write-Host ""
Write-Host "Done. Start the Deck:  .\.venv\Scripts\webpilot deck    (or double-click WebPilot-Deck.cmd)"
Write-Host "For a free local model:  install Ollama from https://ollama.com/download, then run  .\.venv\Scripts\webpilot setup-ollama"
