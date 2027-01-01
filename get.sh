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

# Prefer the versions WebPilot is tested on (3.11 to 3.13: every optional part has wheels for them),
# then any Python 3.11 or newer.
PY=""
for c in python3.12 python3.13 python3.11 python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if (3, 11) <= sys.version_info[:2] <= (3, 13) else 1)' 2>/dev/null; then PY="$c"; break; fi
done
if [ -z "$PY" ]; then
  for c in python3 python; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then PY="$c"; break; fi
  done
fi
[ -n "$PY" ] || { echo "Python 3.11 or newer is needed: https://www.python.org/downloads/"; exit 1; }
echo "Using $("$PY" --version 2>&1) ($PY)"

if command -v git >/dev/null 2>&1; then
  if [ -d "$DIR/.git" ]; then
    git -C "$DIR" pull --ff-only --quiet || echo "Note: could not update $DIR (changed files there?). Using the copy you have."
  else
    git clone --depth 1 --quiet "$REPO" "$DIR"
  fi
else
  mkdir -p "$DIR"
  curl -fsSL "$REPO/archive/refs/heads/main.tar.gz" | tar -xz -C "$DIR" --strip-components 1
fi
cd "$DIR"

# Reuse the environment if it works; otherwise rebuild it (--clear).
if ! { [ -x .venv/bin/python ] && .venv/bin/python -c 'import sys' >/dev/null 2>&1; }; then
  echo "Making the Python environment in $DIR/.venv"
  "$PY" -m venv --clear .venv || {
    echo "Could not make a Python environment. On Debian or Ubuntu: sudo apt install python3-venv, then run this again."
    exit 1
  }
fi

echo "Installing (the first time takes a few minutes)..."
.venv/bin/python -m pip install --upgrade pip --quiet --disable-pip-version-check || true
.venv/bin/python -m pip install -e . --quiet --disable-pip-version-check || {
  echo "Installing WebPilot failed. The lines above say why."
  exit 1
}
# Optional parts, one at a time: if one has no build for this Python, the rest still install.
.venv/bin/python -m pip install -e ".[anthropic,demo,pdf]" --quiet --disable-pip-version-check ||
  echo "Note: optional Claude, GIF recording and PDF reading could not be installed; WebPilot works without them."
.venv/bin/python -m pip install -e ".[voice]" --quiet --disable-pip-version-check ||
  echo "Note: optional private voice input could not be installed; WebPilot works without it."

echo
echo "Next time, open it with:  $DIR/.venv/bin/webpilot up"
echo
# shellcheck disable=SC2086
.venv/bin/webpilot up ${WEBPILOT_UP_ARGS:-}
