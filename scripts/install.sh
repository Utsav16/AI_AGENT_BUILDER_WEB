#!/usr/bin/env sh
# WebPilot installer for macOS and Linux:  sh scripts/install.sh
# Creates .venv, installs WebPilot with its extras and Playwright's Chromium, and runs `webpilot doctor`.
set -e
cd "$(dirname "$0")/.."
command -v python3 >/dev/null 2>&1 || { echo "Python 3.11+ is needed: https://www.python.org/downloads/"; exit 1; }
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip --quiet
.venv/bin/python -m pip install -e ".[all]" --quiet
.venv/bin/python -m playwright install chromium
.venv/bin/webpilot doctor || true
echo
echo "Done. Start the Deck:  .venv/bin/webpilot deck"
echo "For a free local model: install Ollama from https://ollama.com/download, then run  .venv/bin/webpilot setup-ollama"
