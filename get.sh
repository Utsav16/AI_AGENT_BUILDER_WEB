#!/usr/bin/env sh
# WebPilot: install and open it with one command (macOS, Linux):
#   curl -fsSL https://raw.githubusercontent.com/Utsav16/AI_AGENT_BUILDER_WEB/main/get.sh | sh
# It puts WebPilot in ~/WebPilot (set WEBPILOT_DIR to change it), makes a Python virtual environment
# there, installs WebPilot, and runs `webpilot up` (browser check, local model if Ollama is installed,
# then the Deck). Run it again at any time to update.
set -e
REPO="https://github.com/Utsav16/AI_AGENT_BUILDER_WEB"
DIR="${WEBPILOT_DIR:-$HOME/WebPilot}"
echo "WebPilot installer -> $DIR"
PY=""
for c in python3.13 python3.12 python3.11 python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'; then PY="$c"; break; fi
done
[ -n "$PY" ] || { echo "Python 3.11 or newer is needed: https://www.python.org/downloads/"; exit 1; }
if command -v git >/dev/null 2>&1; then
  if [ -d "$DIR/.git" ]; then git -C "$DIR" pull --ff-only --quiet; else git clone --depth 1 --quiet "$REPO" "$DIR"; fi
else
  mkdir -p "$DIR"
  curl -fsSL "$REPO/archive/refs/heads/main.tar.gz" | tar -xz -C "$DIR" --strip-components 1
fi
cd "$DIR"
[ -x .venv/bin/python ] || "$PY" -m venv .venv
echo "Installing (the first time takes a few minutes)..."
.venv/bin/python -m pip install --upgrade pip --quiet --disable-pip-version-check
.venv/bin/python -m pip install -e ".[all]" --quiet --disable-pip-version-check
.venv/bin/webpilot up ${WEBPILOT_UP_ARGS:-}
echo
echo "Next time, open it with:  $DIR/.venv/bin/webpilot up"
